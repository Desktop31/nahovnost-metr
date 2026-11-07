"""Emergency content library and its yt-dlp command line tool.

Media files live in the ``content`` volume.  A small JSON index keeps titles,
ordering and link entries.  The web app only reads the index; changes are made
from inside the container with ``python -m app.content``.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

logger = logging.getLogger(__name__)

CONTENT_DIR = Path(os.environ.get("CONTENT_DIR") or "data/content")

KINDS = ("music", "video", "photo", "link")
POPUP_KINDS = ("image", "video", "iframe")
SUBDIRS = ("music", "video", "photo", "thumbs")

AUDIO_EXTENSIONS = frozenset(
    {".m4a", ".mp3", ".ogg", ".oga", ".opus", ".wav", ".flac", ".aac"}
)
VIDEO_EXTENSIONS = frozenset({".mp4", ".webm", ".mkv", ".mov", ".m4v"})
IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
)

ALLOWED_EXTENSIONS = {
    "music": AUDIO_EXTENSIONS,
    "video": VIDEO_EXTENSIONS,
    "photo": IMAGE_EXTENSIONS,
    "thumbs": IMAGE_EXTENSIONS,
}

MEDIA_TYPES = {
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
}

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


class ContentError(RuntimeError):
    """Raised when the content library cannot be read or changed."""


def _index_path() -> Path:
    return CONTENT_DIR / "index.json"


def ensure_layout() -> None:
    """Create the media subdirectories if they do not exist yet."""
    try:
        for name in SUBDIRS:
            (CONTENT_DIR / name).mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ContentError(
            f"Cannot prepare content directory {CONTENT_DIR}: {error}"
        ) from error


def _clean_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:limit]


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not value or len(value) > 2000 or "\x00" in value:
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def is_http_url(value: Any) -> bool:
    """Public validator shared with the music download queue."""
    return _is_http_url(value)


def _clean_media_path(value: Any, kind: str) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 255 or "\x00" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or len(path.parts) != 2:
        return None
    directory, name = path.parts
    if directory != kind or not name or name in {".", ".."}:
        return None
    if name.startswith(".") or "\\" in name:
        return None
    if path.suffix.lower() not in ALLOWED_EXTENSIONS[kind]:
        return None
    return path.as_posix()


def _clean_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    item_id = raw.get("id")
    if not isinstance(item_id, str) or not ID_PATTERN.fullmatch(item_id):
        return None
    kind = raw.get("type")
    if kind not in KINDS:
        return None
    title = _clean_text(raw.get("title"), 200)
    if title is None:
        return None
    subtitle = _clean_text(raw.get("subtitle"), 200)
    try:
        added_at = float(raw.get("added_at", 0))
    except (TypeError, ValueError, OverflowError):
        added_at = 0.0
    if not math.isfinite(added_at):
        added_at = 0.0

    if kind == "link":
        url = raw.get("url")
        if not _is_http_url(url):
            return None
        popup = raw.get("popup")
        if popup is not None and popup not in POPUP_KINDS:
            return None
        thumb = raw.get("thumb")
        if thumb is not None:
            if not _is_http_url(thumb):
                return None
            thumb = thumb.strip()
        return {
            "id": item_id,
            "type": kind,
            "title": title,
            "subtitle": subtitle,
            "url": url.strip(),
            "popup": popup,
            "thumb": thumb,
            "added_at": added_at,
        }

    file_path = _clean_media_path(raw.get("file"), kind)
    if file_path is None:
        return None
    thumb_path = None
    if raw.get("thumb"):
        thumb_path = _clean_media_path(raw.get("thumb"), "thumbs")
        if thumb_path is None:
            return None
    return {
        "id": item_id,
        "type": kind,
        "title": title,
        "subtitle": subtitle,
        "file": file_path,
        "thumb": thumb_path,
        "added_at": added_at,
    }


def load_items() -> list[dict[str, Any]]:
    """Read and validate ``index.json``.  A missing file means empty content."""
    path = _index_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise ContentError(f"Cannot read content index {path}: {error}") from error

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ContentError(f"Invalid content index {path}: {error}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ContentError(
            f"Invalid content index {path}: expected an object with an items array."
        )

    items: list[dict[str, Any]] = []
    for raw_item in payload["items"]:
        item = _clean_item(raw_item)
        if item is None:
            logger.warning("Ignoring invalid content item in %s", path)
            continue
        items.append(item)
    return items


def _write_items(items: list[dict[str, Any]]) -> None:
    ensure_layout()
    path = _index_path()
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps({"items": items}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise ContentError(f"Cannot write content index {path}: {error}") from error


def _new_id(existing: set[str]) -> str:
    for _ in range(100):
        candidate = secrets.token_hex(8)
        if candidate not in existing:
            return candidate
    raise ContentError("Could not allocate a unique content id.")


def _append_item(item: dict[str, Any]) -> None:
    """Re-read before writing so a slow download cannot drop other additions."""
    items = load_items()
    items.append(item)
    _write_items(items)


def _media_url(path: Path) -> str | None:
    try:
        relative = (
            path.resolve().relative_to(CONTENT_DIR.resolve()).as_posix()
        )
    except (OSError, ValueError, RuntimeError):
        return None
    return "/media/" + quote(relative, safe="/")


def resolve_media(relative: str) -> Path | None:
    """Resolve a relative media path, rejecting traversal and foreign types."""
    try:
        base = CONTENT_DIR.resolve()
        candidate = (CONTENT_DIR / relative).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if not candidate.is_relative_to(base):
        return None
    resolved_relative = candidate.relative_to(base)
    if not resolved_relative.parts:
        return None
    directory = resolved_relative.parts[0]
    if directory not in ALLOWED_EXTENSIONS:
        return None
    if candidate.suffix.lower() not in ALLOWED_EXTENSIONS[directory]:
        return None
    if not candidate.is_file():
        return None
    return candidate


def media_type(path: Path) -> str:
    guessed = MEDIA_TYPES.get(path.suffix.lower())
    if guessed:
        return guessed
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def public_items() -> list[dict[str, Any]]:
    """Return the payload consumed by the emergency page."""
    public: list[dict[str, Any]] = []
    for item in load_items():
        kind = item["type"]
        if kind == "link":
            public.append(
                {
                    "id": item["id"],
                    "type": kind,
                    "title": item["title"],
                    "subtitle": item.get("subtitle"),
                    "url": item["url"],
                    "popup": item.get("popup"),
                    "thumb": item.get("thumb"),
                    "mime": None,
                }
            )
            continue

        path = resolve_media(item["file"])
        if path is None:
            logger.warning("Content file is missing: %s", item["file"])
            continue
        thumb_path = resolve_media(item["thumb"]) if item.get("thumb") else None
        if kind == "photo" and thumb_path is None:
            thumb_path = path
        url = _media_url(path)
        if url is None:
            logger.warning("Content file is outside the library: %s", item["file"])
            continue
        public.append(
            {
                "id": item["id"],
                "type": kind,
                "title": item["title"],
                "subtitle": item.get("subtitle"),
                "url": url,
                "thumb": _media_url(thumb_path) if thumb_path else None,
                "mime": media_type(path),
            }
        )
    return public


def add_link(
    url: str,
    title: str | None = None,
    subtitle: str | None = None,
    popup: str | None = None,
    thumb: str | None = None,
) -> dict[str, Any]:
    url = url.strip()
    if not _is_http_url(url):
        raise ContentError("URL must start with http:// or https://.")
    if popup is not None and popup not in POPUP_KINDS:
        raise ContentError(
            "popup must be one of: image, video, iframe."
        )
    resolved_thumb = None
    if thumb is not None:
        thumb = thumb.strip()
        if not _is_http_url(thumb):
            raise ContentError(
                "Thumb URL must start with http:// or https://."
            )
        resolved_thumb = thumb
    if popup == "image" and resolved_thumb is None:
        resolved_thumb = url

    items = load_items()
    item_id = _new_id({item["id"] for item in items})
    resolved_title = _clean_text(title, 200) or urlparse(url).netloc or url
    item = {
        "id": item_id,
        "type": "link",
        "title": resolved_title,
        "subtitle": _clean_text(subtitle, 200),
        "url": url,
        "popup": popup,
        "thumb": resolved_thumb,
        "added_at": time.time(),
    }
    _append_item(item)
    return item


def add_photo(
    source: str | Path,
    title: str | None = None,
    subtitle: str | None = None,
) -> dict[str, Any]:
    source_path = Path(source)
    if not source_path.is_file():
        raise ContentError(f"Photo not found: {source_path}")
    extension = source_path.suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        raise ContentError(f"Unsupported photo extension: {extension or '(none)'}")

    ensure_layout()
    items = load_items()
    item_id = _new_id({item["id"] for item in items})
    relative = f"photo/{item_id}{extension}"
    destination = CONTENT_DIR / relative
    try:
        # copyfile copies data only. copystat/copymode fail on some NFS
        # bind mounts (the file is created, then metadata copying raises).
        shutil.copyfile(source_path, destination)
    except OSError as error:
        raise ContentError(f"Cannot copy photo: {error}") from error

    item = {
        "id": item_id,
        "type": "photo",
        "title": (
            _clean_text(title, 200)
            or _clean_text(source_path.stem, 200)
            or "Fotka"
        ),
        "subtitle": _clean_text(subtitle, 200),
        "file": relative,
        "thumb": None,
        "added_at": time.time(),
    }
    try:
        _append_item(item)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return item


def add_photo_bytes(
    data: bytes,
    suffix: str,
    title: str | None = None,
    subtitle: str | None = None,
) -> dict[str, Any]:
    """Add an uploaded photo without using a temporary file."""
    extension = suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        raise ContentError(f"Unsupported photo extension: {extension or '(none)'}")
    if not data:
        raise ContentError("Photo is empty.")

    ensure_layout()
    items = load_items()
    item_id = _new_id({item["id"] for item in items})
    relative = f"photo/{item_id}{extension}"
    destination = CONTENT_DIR / relative
    try:
        destination.write_bytes(data)
    except OSError as error:
        raise ContentError(f"Cannot write photo: {error}") from error

    item = {
        "id": item_id,
        "type": "photo",
        "title": _clean_text(title, 200) or "Fotka",
        "subtitle": _clean_text(subtitle, 200),
        "file": relative,
        "thumb": None,
        "added_at": time.time(),
    }
    try:
        _append_item(item)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return item


def _newest_file(
    directory: Path,
    prefix: str,
    allowed: frozenset[str],
) -> Path | None:
    candidates = [
        path
        for path in directory.glob(f"{prefix}.*")
        if path.is_file() and path.suffix.lower() in allowed
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime_ns)


def _cleanup_partial(item_id: str) -> None:
    for directory in SUBDIRS:
        for path in (CONTENT_DIR / directory).glob(f"{item_id}.*"):
            if path.is_file():
                path.unlink(missing_ok=True)


def download(
    kind: str,
    url: str,
    title: str | None = None,
    subtitle: str | None = None,
) -> dict[str, Any]:
    """Download a song or video with yt-dlp and add it to the index."""
    if kind not in ("music", "video"):
        raise ValueError("kind must be 'music' or 'video'")
    url = url.strip()
    if not _is_http_url(url):
        raise ContentError("URL must start with http:// or https://.")

    try:
        import yt_dlp
    except ImportError as error:
        raise ContentError(
            "yt-dlp is not installed. Install it with: pip install yt-dlp"
        ) from error

    ensure_layout()
    items = load_items()
    item_id = _new_id({item["id"] for item in items})
    target = CONTENT_DIR / kind
    thumbs = CONTENT_DIR / "thumbs"

    options: dict[str, Any] = {
        "outtmpl": {
            "default": str(target / f"{item_id}.%(ext)s"),
            "thumbnail": str(thumbs / f"{item_id}.%(ext)s"),
        },
        "noplaylist": True,
        "playlist_items": "1",
        "writethumbnail": True,
        "cachedir": False,
        "remote_components": {"ejs:github"},
        "retries": 3,
        "fragment_retries": 3,
        "quiet": False,
        "no_warnings": False,
    }
    if kind == "music":
        options["format"] = "bestaudio[ext=m4a]/bestaudio/best"
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}
        ]
    else:
        options["format"] = (
            "bv*[ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
            "/b[ext=mp4]/bv*+ba/b"
        )
        options["merge_output_format"] = "mp4"

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as error:
        _cleanup_partial(item_id)
        raise ContentError(f"Download failed: {error}") from error

    if not isinstance(info, dict):
        _cleanup_partial(item_id)
        raise ContentError("yt-dlp returned no metadata.")
    if info.get("_type") == "playlist":
        entries = list(info.get("entries") or [])
        info = entries[0] if entries else {}

    resolved_title = (
        _clean_text(title, 200)
        or _clean_text(info.get("track"), 200)
        or _clean_text(info.get("title"), 200)
        or url
    )
    resolved_subtitle = _clean_text(subtitle, 200)
    if resolved_subtitle is None:
        resolved_subtitle = (
            _clean_text(info.get("artist"), 200)
            or _clean_text(info.get("uploader"), 200)
            or _clean_text(info.get("channel"), 200)
        )
    if resolved_subtitle == resolved_title:
        resolved_subtitle = None

    media_path = _newest_file(target, item_id, ALLOWED_EXTENSIONS[kind])
    if media_path is None:
        _cleanup_partial(item_id)
        raise ContentError("The download did not produce a supported media file.")
    thumb_path = _newest_file(thumbs, item_id, IMAGE_EXTENSIONS)
    relative_media = media_path.relative_to(CONTENT_DIR).as_posix()
    relative_thumb = (
        thumb_path.relative_to(CONTENT_DIR).as_posix() if thumb_path else None
    )

    item = {
        "id": item_id,
        "type": kind,
        "title": resolved_title,
        "subtitle": resolved_subtitle,
        "file": relative_media,
        "thumb": relative_thumb,
        "added_at": time.time(),
    }
    try:
        _append_item(item)
    except Exception:
        media_path.unlink(missing_ok=True)
        if thumb_path:
            thumb_path.unlink(missing_ok=True)
        raise
    return item


def remove_item(item_id: str) -> dict[str, Any]:
    items = load_items()
    match = next((item for item in items if item["id"] == item_id), None)
    if match is None:
        raise ContentError(f"Content item not found: {item_id}")
    _write_items([item for item in load_items() if item["id"] != item_id])
    if match["type"] != "link":
        for relative in (match.get("file"), match.get("thumb")):
            if not relative:
                continue
            path = resolve_media(relative)
            if path is not None:
                path.unlink(missing_ok=True)
    return match


def _print_item(item: dict[str, Any]) -> None:
    target = item.get("url") or item.get("file") or ""
    if item["type"] == "link" and item.get("popup"):
        target = f"{target} [popup:{item['popup']}]"
    print(f"{item['id']}  {item['type']:<6}  {item['title']}  ({target})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.content",
        description=(
            "Spravuje obsah stránky /emergency. Hudbu a videa stahuje přes "
            "yt-dlp do volume content."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    for kind, help_text in (
        ("music", "Stáhne skladbu a přidá ji mezi hudbu."),
        ("video", "Stáhne video a přidá ho mezi videa."),
    ):
        subparser = subparsers.add_parser(kind, help=help_text)
        subparser.add_argument("url", help="URL stránky s médiem.")
        subparser.add_argument("--title", help="Vlastní název dlaždice.")
        subparser.add_argument("--subtitle", help="Volitelný podtitul.")

    photo_parser = subparsers.add_parser(
        "photo", help="Zkopíruje fotografii do volume content."
    )
    photo_parser.add_argument("path", help="Cesta k fotografii v kontejneru.")
    photo_parser.add_argument("--title", help="Vlastní název dlaždice.")
    photo_parser.add_argument("--subtitle", help="Volitelný podtitul.")

    link_parser = subparsers.add_parser("link", help="Přidá dlaždici s odkazem.")
    link_parser.add_argument("url", help="Cílová adresa odkazu.")
    link_parser.add_argument("--title", help="Vlastní název dlaždice.")
    link_parser.add_argument("--subtitle", help="Volitelný podtitul.")
    link_parser.add_argument(
        "--popup",
        nargs="?",
        const="image",
        choices=POPUP_KINDS,
        help=(
            "Zobrazit cíl v popupu místo nové karty. Bez hodnoty použije "
            "image; možné hodnoty jsou image, video a iframe."
        ),
    )
    link_parser.add_argument(
        "--thumb",
        help=(
            "URL náhledu dlaždice. U --popup image se použije cíl odkazu, "
            "pokud URL náhledu neuvedete."
        ),
    )

    subparsers.add_parser("list", help="Vypíše obsah stránky /emergency.")

    remove_parser = subparsers.add_parser("remove", help="Odebere položku.")
    remove_parser.add_argument("id", help="ID položky z příkazu list.")

    args = parser.parse_args(argv)
    try:
        if args.command == "music":
            item = download("music", args.url, args.title, args.subtitle)
            print(f"Přidána hudba: {item['title']} ({item['id']})")
        elif args.command == "video":
            item = download("video", args.url, args.title, args.subtitle)
            print(f"Přidáno video: {item['title']} ({item['id']})")
        elif args.command == "photo":
            item = add_photo(args.path, args.title, args.subtitle)
            print(f"Přidána fotka: {item['title']} ({item['id']})")
        elif args.command == "link":
            item = add_link(
                args.url, args.title, args.subtitle, args.popup, args.thumb
            )
            print(f"Přidán odkaz: {item['title']} ({item['id']})")
        elif args.command == "list":
            items = load_items()
            if not items:
                print("Obsah je prázdný.")
                return 0
            for item in items:
                _print_item(item)
        elif args.command == "remove":
            item = remove_item(args.id)
            print(f"Odebráno: {item['title']} ({item['id']})")
    except ContentError as error:
        print(f"Chyba: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
