"""Multi-meter ingest API and dashboard."""

from __future__ import annotations

import hmac
import mimetypes
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import config, content, db, music_queue
from .config import ConfigError, Meter

mimetypes.add_type("font/woff2", ".woff2")
for extension, mime_type in content.MEDIA_TYPES.items():
    mimetypes.add_type(mime_type, extension)

STATIC_DIR = Path(__file__).parent / "static"
MAX_PHOTO_BYTES = 20 * 1024 * 1024


def _validate_config() -> None:
    try:
        config.ensure_config()
        config.load_meters()
    except ConfigError as error:
        raise RuntimeError(str(error)) from error


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_config()
    db.init_db()
    music_queue.start_worker()
    try:
        yield
    finally:
        music_queue.stop_worker()


app = FastAPI(
    title="Nahovnost metr",
    version="2.0.0",
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    _request, exc: RequestValidationError
) -> JSONResponse:
    """Compact 422 response.

    The default handler echoes the offending input, which breaks on non-finite
    JSON numbers (NaN/Infinity) and reflects arbitrary payloads back.
    """
    errors = [
        {
            "loc": list(error.get("loc", ())),
            "msg": error.get("msg", "invalid value"),
            "type": error.get("type", "value_error"),
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


def get_meter(slug: str) -> Meter:
    try:
        meter = config.find_meter(slug)
    except ConfigError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    if meter is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown meter: {slug}",
        )
    return meter


def _header_token(
    x_api_token: str | None,
    authorization: str | None,
) -> str | None:
    supplied = x_api_token
    if not supplied and authorization:
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() == "bearer":
            supplied = credentials.strip()
    return supplied


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid API token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def authorized_meter(
    meter: Meter = Depends(get_meter),
    x_api_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> Meter:
    """Accept `X-API-Token` or `Authorization: Bearer` for this meter."""
    supplied = _header_token(x_api_token, authorization)
    if not supplied or not hmac.compare_digest(supplied, meter.token):
        raise _unauthorized()
    return meter


def authorized_any_meter(
    x_api_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> Meter:
    """Resolve the meter from its unique token."""
    supplied = _header_token(x_api_token, authorization)
    if not supplied:
        raise _unauthorized()
    try:
        meters = config.load_meters()
    except ConfigError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    for meter in meters:
        if hmac.compare_digest(supplied, meter.token):
            return meter
    raise _unauthorized()


class ReadingIn(BaseModel):
    value: float = Field(
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="0.00 = best, 1.00 = worst",
    )
    comment: str | None = Field(
        default=None,
        max_length=500,
        description="Optional free-form note stored with the reading.",
    )

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class ReadingOut(BaseModel):
    id: int
    meter: str
    value: float
    created_at: float
    comment: str | None = None


class LinkIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=200)
    subtitle: str | None = Field(default=None, max_length=200)
    popup: Literal["image", "video", "iframe"] | None = None
    thumb: str | None = Field(default=None, max_length=2000)


class MusicIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=200)
    subtitle: str | None = Field(default=None, max_length=200)


@app.get("/api/health")
def health() -> dict:
    try:
        meters = config.load_meters()
    except ConfigError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    return {"status": "ok", "meters": len(meters), "time": time.time()}


@app.get("/api/meters")
def list_meters(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        meters = config.load_meters()
    except ConfigError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    return {"meters": [meter.public() for meter in meters]}


@app.get("/api/meters/{slug}")
def meter_info(response: Response, meter: Meter = Depends(get_meter)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return meter.public()


@app.post(
    "/api/meters/{slug}/readings",
    response_model=ReadingOut,
    status_code=status.HTTP_201_CREATED,
)
def create_reading(
    payload: ReadingIn,
    meter: Meter = Depends(authorized_meter),
) -> dict:
    return db.add_reading(meter.slug, payload.value, payload.comment)


@app.post(
    "/api/readings",
    response_model=ReadingOut,
    status_code=status.HTTP_201_CREATED,
)
def create_reading_by_token(
    payload: ReadingIn,
    meter: Meter = Depends(authorized_any_meter),
) -> dict:
    """Store a reading for the meter identified by its unique token."""
    return db.add_reading(meter.slug, payload.value, payload.comment)


@app.get("/api/meters/{slug}/readings")
def list_readings(
    response: Response,
    hours: float = Query(default=24.0, gt=0, le=24 * 365),
    meter: Meter = Depends(get_meter),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    latest = db.latest_reading(meter.slug)
    points, stats = db.readings_window(meter.slug, hours)
    now = time.time()
    return {
        "meter": meter.public(),
        "latest": latest,
        "latest_age_seconds": (now - latest["created_at"]) if latest else None,
        "window_hours": hours,
        "points": points,
        "stats": stats,
        "server_time": now,
    }


@app.get("/api/meters/{slug}/readings/all")
def list_all_readings(
    response: Response,
    meter: Meter = Depends(get_meter),
) -> dict:
    """Public export of every retained reading for one meter."""
    response.headers["Cache-Control"] = "no-store"
    readings = db.all_readings(meter.slug)
    return {"meter": meter.public(), "count": len(readings), "readings": readings}


@app.get("/api/emergency")
def emergency_content(response: Response) -> dict:
    """Public list of music, videos, photos and links for /emergency."""
    response.headers["Cache-Control"] = "no-store"
    try:
        items = content.public_items()
    except content.ContentError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    return {"items": items}


@app.post(
    "/api/emergency/photos",
    status_code=status.HTTP_201_CREATED,
)
def add_emergency_photo(
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=200),
    subtitle: str | None = Form(default=None, max_length=200),
    meter: Meter = Depends(authorized_any_meter),
) -> dict:
    """Upload a photo into the emergency content library."""
    filename = file.filename or ""
    suffix = Path(filename).suffix.lower()
    if suffix not in content.IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail="Unsupported photo extension.",
        )
    try:
        data = file.file.read(MAX_PHOTO_BYTES + 1)
    except OSError as error:
        raise HTTPException(
            status_code=400,
            detail="Cannot read uploaded photo.",
        ) from error
    finally:
        file.file.close()
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Photo is too large (max {MAX_PHOTO_BYTES // (1024 * 1024)} MB).",
        )
    try:
        item = content.add_photo_bytes(
            data,
            suffix,
            title=title or Path(filename).stem,
            subtitle=subtitle,
        )
    except content.ContentError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from error
    return {"id": item["id"], "meter": meter.slug}


@app.post(
    "/api/emergency/links",
    status_code=status.HTTP_201_CREATED,
)
def add_emergency_link(
    payload: LinkIn,
    meter: Meter = Depends(authorized_any_meter),
) -> dict:
    """Add a link tile into the emergency content library."""
    try:
        item = content.add_link(
            payload.url,
            payload.title,
            payload.subtitle,
            payload.popup,
            payload.thumb,
        )
    except content.ContentError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from error
    return {"id": item["id"], "meter": meter.slug}


@app.post(
    "/api/emergency/music",
    status_code=status.HTTP_202_ACCEPTED,
)
def add_emergency_music(
    payload: MusicIn,
    meter: Meter = Depends(authorized_any_meter),
) -> dict:
    """Queue a music download for the background worker."""
    if not content.is_http_url(payload.url):
        raise HTTPException(
            status_code=422,
            detail="URL must start with http:// or https://.",
        )
    try:
        job = music_queue.enqueue_music(
            payload.url, payload.title, payload.subtitle
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except music_queue.QueueError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    return {"id": job["id"], "meter": meter.slug, "job": job}


@app.get("/api/emergency/jobs")
def emergency_jobs(response: Response) -> dict:
    """Public queue status for music downloads."""
    response.headers["Cache-Control"] = "no-store"
    return {"jobs": music_queue.list_jobs()}


@app.get("/media/{media_path:path}", include_in_schema=False)
def emergency_media(media_path: str) -> FileResponse:
    """Serve a file from the content volume with range support for video."""
    path = content.resolve_media(media_path)
    if path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown media file.",
        )
    return FileResponse(
        path,
        media_type=content.media_type(path),
        headers={
            "Cache-Control": "public, max-age=86400",
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _dashboard_file() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return _dashboard_file()


@app.get("/m/{slug}", include_in_schema=False)
def meter_dashboard(slug: str) -> FileResponse:
    return _dashboard_file()


@app.get("/emergency", include_in_schema=False)
def emergency_dashboard() -> FileResponse:
    return _dashboard_file()


@app.get("/manifest.json", include_in_schema=False)
def manifest() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
    )


@app.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
