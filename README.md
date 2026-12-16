# MediaManager

A self-hosted family photo manager. It indexes an existing photo library on a NAS without changing it, and gives the family a fast desktop app to browse, tag, search and organise the photos.

## Features

- **Library:** scans a year/month/day folder tree, identifies files by BLAKE3 content hash, follows moves and renames, reports duplicates and missing files.
- **Dates and places:** reads EXIF and XMP, falls back to file and folder names, never trusts a file date that is later than its folder; offline place lookup.
- **Browsing:** folders, timeline, sets, saved views, filters, a viewer with zoom, filmstrip and slideshow, a screensaver mode.
- **Tags:** event tags from folder names, rule tags, manual tags; server-side undo for edits and file operations.
- **Search:** text-to-image search with SigLIP 2 embeddings (pgvector).
- **Faces:** detection and recognition with InsightFace buffalo_l, grouping into people, suggestions to confirm or reject.
- **Roles:** the admin manages files and folders; members manage tags, people, dates, places, sets and ratings.
- **Read-only source:** while the library has no backup, nothing is written to it; everything the app creates is stored locally.

## Architecture

| Part | Path | Technology |
|---|---|---|
| Database | `db/migrations/` | PostgreSQL 16 with pgvector |
| API and job runner | `backend/core`, `backend/api` | Python 3.12, FastAPI, SQLAlchemy (async) |
| Library sync | `backend/sync` | scanner, metadata, safe moves, watcher |
| AI worker | `backend/ai/worker` | ONNX Runtime on the CPU; talks to the API over HTTP only |
| Desktop app | `frontend/` | Tauri 2, React 19, TypeScript |

The API contract is `docs/openapi.yaml` (checked by `python docs/check_openapi.py`), events are in `docs/events.md`, and the design and its decisions are in `docs/architecture.md`.

## Running on Windows

Requirements: Docker Desktop, Python 3.12, Node.js, Rust (for building the app).

0. Copy `config.example.psd1` to `config.local.psd1` and set `LibraryRoot` (the photo library, for example a NAS share `\\nas\photos`) and `DataDir` (a local folder for everything the app creates). Git ignores `config.local.psd1`.
1. `install.bat`: creates the database container, the Python environment and the app (run again after updates).
2. `media_mgr_start.bat`: starts whatever is not running yet (database, server, AI worker) and opens the app. `-NoWorker` leaves the worker out, `-Check` only reports.

Or start the parts one by one:

- `server_start.bat`: starts the database and the API on port 8775.
- `client_start.bat`: opens the desktop app.
- `worker_start.bat` (optional): starts the AI worker for search and faces. The first run registers the worker with the admin account. Models are downloaded with `python -m backend.ai.worker.fetch_models` into a folder outside the repository.

Other scripts are in `tools/app/`: `scan.ps1` (full library scan), `requeue.ps1` (queue failed or missing jobs again; `-DryRun` counts first), `stop.ps1`.

The server itself reads environment variables (`MM_*`, listed in `docs/architecture.md`); the scripts set them from `config.local.psd1`.

## Development

```
# backend tests (needs a PostgreSQL test container, see docs/architecture.md, "Verifying")
python -m pytest -q backend
ruff check backend

# desktop app
cd frontend
npm install
npm run typecheck
npm test
npx tauri build --debug --no-bundle
```

## Models

The models are not part of this repository and are downloaded separately. Their licences are their own:

- SigLIP 2 (`google/siglip2-base-patch16-224`, ONNX export): Apache 2.0.
- InsightFace buffalo_l: the InsightFace pretrained models are released for **non-commercial research use only**.

## Licence

MIT, see [LICENSE](LICENSE). The models have their own licences (above).
