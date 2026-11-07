"""Persistent asynchronous queue for music downloads."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any

from . import content

logger = logging.getLogger(__name__)

JOBS_FILENAME = "music_jobs.json"
MAX_FINISHED_JOBS = 50
MAX_PUBLIC_JOBS = 50
JOB_STATUSES = ("queued", "running", "done", "error")
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,64}$")

_lock = threading.Lock()
_worker_lock = threading.Lock()
_worker_thread: threading.Thread | None = None
_stop_event: threading.Event | None = None
_wake_event: threading.Event | None = None


class QueueError(RuntimeError):
    """Raised when the queue file cannot be read or written."""


def _jobs_path():
    return content.CONTENT_DIR / JOBS_FILENAME


def _clean_text(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def _clean_job(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    job_id = raw.get("id")
    if not isinstance(job_id, str) or not ID_PATTERN.fullmatch(job_id):
        return None
    url = raw.get("url")
    if not content.is_http_url(url):
        return None
    status = raw.get("status")
    if status not in JOB_STATUSES:
        return None
    return {
        "id": job_id,
        "url": url.strip(),
        "title": _clean_text(raw.get("title")),
        "subtitle": _clean_text(raw.get("subtitle")),
        "status": status,
        "created_at": raw.get("created_at") if isinstance(raw.get("created_at"), (int, float)) else 0.0,
        "started_at": raw.get("started_at") if isinstance(raw.get("started_at"), (int, float)) else None,
        "finished_at": raw.get("finished_at") if isinstance(raw.get("finished_at"), (int, float)) else None,
        "error": _clean_text(raw.get("error"), 1000),
        "item_id": _clean_text(raw.get("item_id"), 64),
    }


def _load_jobs() -> list[dict[str, Any]]:
    path = _jobs_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        logger.warning("Cannot read music queue %s: %s", path, error)
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        logger.warning("Invalid music queue %s: %s", path, error)
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        logger.warning("Invalid music queue %s: expected a jobs array", path)
        return []
    jobs: list[dict[str, Any]] = []
    for raw_job in payload["jobs"]:
        job = _clean_job(raw_job)
        if job is not None:
            jobs.append(job)
    return jobs


def _trim_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active = [job for job in jobs if job["status"] in ("queued", "running")]
    finished = [job for job in jobs if job["status"] not in ("queued", "running")]
    keep_ids = {job["id"] for job in active}
    keep_ids.update(job["id"] for job in finished[-MAX_FINISHED_JOBS:])
    return [job for job in jobs if job["id"] in keep_ids]


def _save_jobs(jobs: list[dict[str, Any]]) -> None:
    content.ensure_layout()
    path = _jobs_path()
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(
                {"jobs": _trim_jobs(jobs)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise QueueError(f"Cannot write music queue {path}: {error}") from error


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job["id"],
        "url": job["url"],
        "title": job.get("title"),
        "subtitle": job.get("subtitle"),
        "status": job["status"],
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "error": job.get("error"),
        "item_id": job.get("item_id"),
    }


def list_jobs() -> list[dict[str, Any]]:
    """Return recent jobs, newest first."""
    with _lock:
        jobs = _load_jobs()
    jobs.sort(key=lambda job: job.get("created_at", 0), reverse=True)
    return [_public_job(job) for job in jobs[:MAX_PUBLIC_JOBS]]


def enqueue_music(
    url: str,
    title: str | None = None,
    subtitle: str | None = None,
) -> dict[str, Any]:
    """Add a music download to the queue and return its public state."""
    url = url.strip()
    if not content.is_http_url(url):
        raise ValueError("URL must start with http:// or https://.")
    title = _clean_text(title)
    subtitle = _clean_text(subtitle)

    with _lock:
        jobs = _load_jobs()
        for job in jobs:
            if job["url"] == url and job["status"] in ("queued", "running"):
                return _public_job(job)
        job = {
            "id": secrets.token_hex(8),
            "url": url,
            "title": title,
            "subtitle": subtitle,
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "error": None,
            "item_id": None,
        }
        jobs.append(job)
        _save_jobs(jobs)

    if _wake_event is not None:
        _wake_event.set()
    return _public_job(job)


def _claim_next() -> dict[str, Any] | None:
    with _lock:
        jobs = _load_jobs()
        for job in jobs:
            if job["status"] == "queued":
                job["status"] = "running"
                job["started_at"] = time.time()
                job["error"] = None
                _save_jobs(jobs)
                return dict(job)
    return None


def _finish_job(
    job_id: str,
    status: str,
    *,
    item_id: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    error: str | None = None,
) -> None:
    with _lock:
        jobs = _load_jobs()
        for job in jobs:
            if job["id"] != job_id:
                continue
            job["status"] = status
            job["finished_at"] = time.time()
            if item_id:
                job["item_id"] = item_id
            if title:
                job["title"] = title
            if subtitle is not None:
                job["subtitle"] = subtitle
            if error is not None:
                job["error"] = _clean_text(error, 1000)
            break
        _save_jobs(jobs)


def _requeue_running() -> None:
    try:
        with _lock:
            jobs = _load_jobs()
            changed = False
            for job in jobs:
                if job["status"] == "running":
                    job["status"] = "queued"
                    job["started_at"] = None
                    job["error"] = None
                    changed = True
            if changed:
                _save_jobs(jobs)
    except QueueError as error:
        logger.warning("Cannot requeue interrupted music downloads: %s", error)


def _worker_loop(stop_event: threading.Event, wake_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            job = _claim_next()
        except QueueError as error:
            logger.warning("Cannot claim music download: %s", error)
            job = None
        if job is None:
            wake_event.wait(1.0)
            wake_event.clear()
            continue
        try:
            item = content.download(
                "music",
                job["url"],
                job.get("title"),
                job.get("subtitle"),
            )
            _finish_job(
                job["id"],
                "done",
                item_id=item["id"],
                title=item.get("title"),
                subtitle=item.get("subtitle"),
            )
        except Exception as error:
            logger.warning("Music download failed: %s", error)
            try:
                _finish_job(job["id"], "error", error=str(error))
            except QueueError as queue_error:
                logger.warning("Cannot store music queue error: %s", queue_error)


def start_worker() -> None:
    """Start the single background worker and requeue interrupted jobs."""
    global _worker_thread, _stop_event, _wake_event
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _requeue_running()
        _stop_event = threading.Event()
        _wake_event = threading.Event()
        _worker_thread = threading.Thread(
            target=_worker_loop,
            args=(_stop_event, _wake_event),
            name="music-downloader",
            daemon=True,
        )
        _worker_thread.start()


def stop_worker() -> None:
    global _worker_thread
    with _worker_lock:
        thread = _worker_thread
        if thread is None:
            return
        if _stop_event is not None:
            _stop_event.set()
        if _wake_event is not None:
            _wake_event.set()
        thread.join(timeout=5)
        _worker_thread = None
