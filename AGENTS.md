# Repository guide

FastAPI + SQLite app for multiple meters in one instance. Backend:
`app/main.py` (routes/auth), `app/config.py` (meters config), `app/db.py` (raw
`sqlite3`), `app/content.py` (emergency volume, index and CLI). Frontend:
`app/static/`, served as-is with no build step.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

METERS_CONFIG=data/meters.json DB_PATH=data/readings.db \
  CONTENT_DIR=data/content uvicorn app.main:app --reload
```

- Emergency content CLI (local): `CONTENT_DIR=data/content python -m app.content
  {music|video|photo|link|list|remove} ...`; in Docker prefix it with
  `docker exec -it nahovnost-metr`.
- Tests: `python -m pytest -q`; one test:
  `python -m pytest tests/test_api.py::test_ingest_stores_optional_comment -q`.
- JS syntax only: `node --check app/static/app.js`. No lint, typecheck or CI is configured.
- Docker: `docker compose up -d --build`; UI <http://localhost:8080> → container 8000.
- Docker health check: `/api/health`.

## Configuration

- Meters and their tokens live in `meters.json` (local `data/meters.json`,
  container `/data/meters.json`, override `METERS_CONFIG`). If missing, startup
  creates a `default` meter with a random token, mode `600`.
- Configuration is re-read when its mtime/size changes; a valid edit needs no
  restart. Invalid configuration makes `/api/health` and data endpoints return
  `503`; startup fails if the initial file is invalid.
- Each meter has a unique lowercase `slug`, `name`, optional `description`,
  optional hex `color` (`#rrggbb`), and a unique token of at least 16 characters.
  The color tints the overview card and the detail page background. Tokens must
  never appear in logs, `/api/meters`, or committed files.
- `METERS_CONFIG`, `DB_PATH`, `CONTENT_DIR` and `RETENTION_DAYS` are read at
  module import. Tests must set them before importing `app`.
- Emergency content lives in the `content` volume (`/content` in Docker,
  `data/content` locally, override `CONTENT_DIR`). Media are public under
  `/media/`; `index.json` is not served. Add music/video with
  `python -m app.content music|video URL`, photos with `photo PATH`, links with
  `link URL --title ...` (add `--popup image|video|iframe` to open the target
  in the media dialog; `--thumb URL` sets the tile image). Photos and links can
  also be added from `/emergency` with any valid meter token, and music can be
  queued there by URL; use `list` and `remove ID` for maintenance. Video is
  CLI-only.
- `.env` is optional and only carries `PORT` / `RETENTION_DAYS` / optional
  `METERS_CONFIG` / optional `CONTENT_DIR`; there is no global `API_TOKEN`.

## Backend and data

- One SQLite DB stores all meters in `readings.meter`. Older DBs are migrated at
  startup: missing `meter` gets `DEFAULT 'default'`, so legacy data appears under
  a meter named `default`; config must include that slug to expose it.
- No ORM/migration framework. `db.init_db()` runs in the lifespan. Schema changes
  must be idempotent: add columns via `PRAGMA table_info` + `ALTER TABLE` (see
  `meter` and `comment`).
- Timestamps are Unix seconds UTC. `readings_window` defaults to 24 h, caps chart
  points at `MAX_POINTS = 1500` (bucket average, newest comment per bucket) while
  stats use every sample. Retention is enforced on insert, not on reads.
- `POST /api/readings` stores a reading for the meter resolved by its unique
  token. The per-meter paths remain for clients that know the slug:
  `POST /api/meters/{slug}/readings`,
  `GET /api/meters/{slug}/readings?hours=24`, `GET /api/meters/{slug}/readings/all`.
  Metadata: `GET /api/meters` and `GET /api/meters/{slug}`.
- Emergency: `GET /api/emergency` returns the public tile list and
  `GET /media/{path}` serves files from `CONTENT_DIR`.
  `POST /api/emergency/photos` (multipart) and
  `POST /api/emergency/links` (JSON) add content and require any valid meter
  token. `POST /api/emergency/music` queues a yt-dlp music download (202) and
  `GET /api/emergency/jobs` returns the persisted queue status. The single
  worker starts in the lifespan; `music_jobs.json` lives in the content volume.
  Video stays CLI-only for size reasons. `app/content.py` rejects traversal,
  unknown directories, unsafe extensions and oversized uploads.
- Reads are public; only POST requires a meter token (`X-API-Token` or
  Bearer). `POST /api/readings` resolves the meter from that unique token.
  Comments are public data — never store secrets there. No CORS is configured.
- Keep the custom `RequestValidationError` handler: it prevents reflected input
  and a 500 when NaN/Infinity fails serialization.

## Frontend and design

- `/` is the overview with one small chart per meter; `/m/{slug}` is the detail
  with the full chart; `/emergency` is the mood page. All three views live in
  `index.html` and are switched by the route parsed in `app.js`. The server
  serves the same HTML for all routes.
- Overview cards are sorted by their latest `created_at` descending; meters
  without a reading (or with a fetch error) come last. Keep the config order for
  equal/missing timestamps.
- The overview has a large red **EMERGENCY** link (`.emergency-cta`).
  `/emergency` renders tiles from `/api/emergency`: music uses one looping
  `<audio>` with play/pause; photos and videos open in the native
  `<dialog id="media-dialog">`; links open in a new tab, or in the dialog when
  their `popup` field is `image`, `video` or `iframe`. Content is public for
  reads; additions require a valid meter token.
- `/emergency` has a **Přidat** dialog for photo uploads, links, and music URLs.
  Music goes into the background queue; the page renders the queue and polls
  `GET /api/emergency/jobs` every 3 s while a job is queued/running, then
  reloads the tiles when a job finishes. The dialog accepts any valid meter
  token and shares the stored-token / last-meter behavior with the **+**
  reading form; video remains CLI-only.
- Link popup images and iframes use `freshMediaUrl` (a unique `_nm` query
  parameter) on every open so rotating image APIs return a new image. An
  image-popup tile preview whose `thumb` equals its `url` is cache-busted on
  each render too.
- Follow the available design-system reference. It is intentionally implemented
  without Tailwind/npm: Material 3 tokens live in `app/static/style.css` under
  `:root` and `.dark`, theme defaults to the system preference, and the choice
  (light/dark/system) is persisted in `localStorage`. Use tokens, not raw hex
  values, in markup or JS.
- Fonts are self-hosted in `app/static/fonts`; do not add CDN dependencies.
- PWA files live in `app/static/`: `manifest.json`, `sw.js`, and the generated
  icons. `main.py` serves `/manifest.json` and `/sw.js` at the root so the worker
  scope covers `/`, `/m/{slug}` and `/emergency`. The worker is network-first and
  must never cache `/api/` or `/media/`; bump `CACHE_NAME` in `sw.js` when the
  cached shell changes. `logo.png` is the source for the PWA, favicon, and Apple
  touch icons.
- Charts resolve CSS colors at runtime. Define new colors in both themes and keep
  the redraw on theme change. The detail hover-comment strip has fixed `6rem`
  height; its `mouseleave` lives on `#chart-live`, not the canvas.
- Header logo is `app/static/logo.png` in a 40×40 slot. User-facing name is
  “Nahovnost metr”.
- The topbar **+** form posts a reading and has no meter selector: the token
  identifies the meter. On `/` it posts to `POST /api/readings`; on
  `/m/{slug}` it posts to the per-meter path. The token is stored per meter
  under `nahovnost-token:<slug>` and the last-used slug under
  `nahovnost-last-meter`; a stored token disables the token field and exposes
  the delete-token button. If exactly one old per-meter token exists, it is
  used automatically. Keep the mobile panel positioning in `positionAddPanel`
  (fixed within the viewport).
- API examples are duplicated in `README.md` and the topbar help panel
  (`#api-help` in `index.html`); update both for API changes.
- UI changes should be checked at 320/390/1440 px, in both themes, with no
  horizontal overflow or console errors.

## Tests

- `tests/test_api.py` writes a temporary meters config and sets `METERS_CONFIG`,
  `DB_PATH` and `CONTENT_DIR` before importing the app; keep that import order.
  It covers the token-only reading endpoint, web content adds (photo upload and
  link), and the music queue with a fake `content.download`.
- All tests share one temporary SQLite DB. Do not assume an empty table; insert
  data inside the test and use assertions tolerant of earlier rows. Emergency
  tests monkeypatch `content.CONTENT_DIR` to an isolated temporary directory.
- `tests/test_content.py` tests the content library and CLI without importing
  `app.main`; it uses a fake `yt_dlp` module instead of network access.
- Config tests monkeypatch `config.CONFIG_PATH` and call
  `config.reset_cache()`.
- Legacy import: `python -m app.import_legacy --source old.db --meter slug`
  imports one legacy DB idempotently and preserves timestamps/comments. It
  temporarily swaps `db.DB_PATH`; do not run it against a live target if you
  cannot tolerate SQLite write locking.

## Docker

- Runs as non-root uid 10001; `/data` and `/content` must stay writable. `/data`
  holds `meters.json` and the SQLite WAL files; `/content` holds emergency media
  and `index.json`.
- Data and `meters.json` live in the host directory `${NM_HOME}/data`; emergency
  content lives in the `content` volume or a bind-mounted `CONTENT_DIR`. The
  content directory must be writable by uid 10001; photos are copied with
  `copyfile` so metadata preservation cannot fail on NFS bind mounts. The image
  installs `ffmpeg`, `yt-dlp` and `Deno` (the JS runtime used by yt-dlp) for the
  CLI. `docker compose down -v` removes the `content` volume (and all downloaded
  media) but not the host data directory.

## Git workflow

- Commit after each complete, tested logical change. Do not leave finished
  work uncommitted when handing back to the user.
- Messages follow `type: short imperative summary` (`feat`, `fix`,
  `refactor`, `test`, `docs`, `chore`). Add a body only when the reason or
  trade-off is not obvious from the diff.
- One logical change per commit; keep unrelated edits out of the staging
  area.
- Never stage `.env`. Never commit API keys, generated media, or build output.
- Never force-push, never rewrite history on shared branches, and never
  bypass hooks with `--no-verify` unless the user explicitly asks.
- Multi-step tasks get multiple commits as each step completes, not one
  catch-all commit at the end.
