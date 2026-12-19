# MediaManager

**A self-hosted, private photo manager for a family.** It indexes an existing photo library on a NAS without changing it. The family gets a fast, keyboard-friendly desktop app to browse, search, tag and organise their photos. Faces and search by meaning run on local AI models, so no photo leaves the house.

In the app, its window title is **Family Photos**.

## What it does

- **Reads your library as it is.** Scans a `Year/Month/Day` folder tree. Each photo is identified by its BLAKE3 content hash, so moves and renames done outside the app keep its tags, faces and sets. Duplicates and missing files are reported, never deleted.
- **Never writes to the library.** While the library has no backup, the app writes nothing to it. Everything it creates (database, previews, edited versions, logs) stays on the PC.
- **Dates and places you can trust.** Reads EXIF and XMP, then falls back to file and folder names. A file date later than its folder is never used. Looks up place names offline. A date or place set by a person always wins.
- **Browsing.** Folders, a timeline with a date strip, sets, saved views and filters. A viewer with fit modes, zoom, rotation, a filmstrip and an information panel. A slideshow with transitions. Any set can become the Windows screensaver.
- **Search.** One box covers tags, places, file names and people's names ("Anna and Ben", Hebrew too). It also searches by meaning ("snow at the beach") using SigLIP 2 embeddings. Results show up like a folder, with a count. Earlier searches are remembered.
- **People.** Faces are found and grouped with InsightFace. You name a group once. The app then suggests more faces ("Looks like Anna?") for you to accept or reject, one at a time or many at once. Nobody is named without a person confirming it.
- **Tags.** Event tags come from folder names, plus season and time-of-day tags made by rules, and your own tags. You can tag one photo or many. You can reject a tag so rules and AI do not add it back.
- **Editing in other programs.** The admin can open a photo in an external editor on the PC. The result is saved as a new version, and the original is never changed.
- **Undo.** Ctrl+Z and Ctrl+Y work for tags, sets, saved views, ratings and file operations.
- **Roles.** Only the admin changes folders and files. Members change what the database says about photos: tags, people, dates, places, sets, ratings and saved views.
- **Themes.** Six ready-made colour themes, plus your own made with a theme editor.

Not built yet: the map, AI captions and questions, the built-in editor with XMP sidecars, writing to the NAS, videos, and an Android viewer. The API is kept independent of the desktop app so other clients can be added later.

## Documentation

| Document | For |
|---|---|
| [docs/user-guide.md](docs/user-guide.md) | Using the app: browsing, search, people, sets, slideshow, keys, administration |
| [docs/architecture.md](docs/architecture.md) | Design, invariants, jobs, AI worker, undo, verification |
| [docs/openapi.yaml](docs/openapi.yaml) | The API contract (check it with `python docs/check_openapi.py`) |
| [docs/events.md](docs/events.md) | Live events sent over the WebSocket |
| [db/migrations/](db/migrations/) | The database schema, with comments on each column |

## Architecture

| Part | Path | Technology |
|---|---|---|
| Database | `db/migrations/` | PostgreSQL 16 with pgvector |
| API and job runner | `backend/core`, `backend/api` | Python 3.12, FastAPI, SQLAlchemy (async) |
| Library sync | `backend/sync` | scanner, metadata, safe moves, watcher, undo |
| AI worker | `backend/ai/worker` | ONNX Runtime on the CPU; talks to the API over HTTP only |
| Desktop app | `frontend/` | Tauri 2, React 19, TypeScript |

Today everything runs on one Windows PC. The PC reads the library from a NAS share over SMB. The planned setup moves the database and API to the NAS. The AI worker stays on the PC and only talks to the API, so the move changes addresses and nothing else. When the worker is off, the app keeps working: browsing, tags and naming people still work, and search falls back to text.

## Running on Windows

Requirements: Docker Desktop, Python 3.12, Node.js, and Rust (to build the app).

0. Copy `config.example.psd1` to `config.local.psd1`. Set `LibraryRoot` to the photo library (for example a NAS share `\\nas\photos`) and `DataDir` to a local folder for everything the app creates. Git ignores `config.local.psd1`.
1. Run `install.bat`. It creates the database container, the Python environment and the app, and sets up the admin account. Run it again after updates: it backs up the database before applying new migrations.
2. Run `media_mgr_start.bat`. It starts whatever is not running yet (database, server, AI worker) and opens the app. It restarts a server that is older than its program files. Options: `-NoWorker`, `-NoClient`, `-Check` (report only).

You can also start the parts one by one:

- `server_start.bat`: the database and the API on port 8775.
- `client_start.bat`: the desktop app.
- `worker_start.bat` (optional): the AI worker for search and faces. On its first run it registers with the admin account. Download the models first with `python -m backend.ai.worker.fetch_models`. They go into a folder outside the repository.

Other scripts in `tools/app/`:

| Script | Does |
|---|---|
| `scan.ps1` | A full library scan. The server also rescans every 6 hours by itself. |
| `requeue.ps1` | Queues failed or missing previews and AI jobs again. `-DryRun` only counts them. |
| `redate.ps1` | Reads dates again after a change to the date rules. Dates set by people are kept. |
| `stop.ps1` | Stops the server. `-Database` also stops the database container. |

The server reads `MM_*` environment variables, listed in `docs/architecture.md`. The scripts set them from `config.local.psd1`.

## Development

```
# backend tests (need a PostgreSQL test container, see docs/architecture.md, "Verifying")
python -m pytest -q backend
ruff check backend

# desktop app
cd frontend
npm install
npm run typecheck
npm test
npx tauri build --debug --no-bundle
```

Search is the core of the app. The search scenario tests (`backend/api/tests/test_search_scenarios.py`, `frontend/src/test/searchscenarios.test.tsx`) check exact counts and exact files on an invented library. Run them after any change that can affect a search, and never loosen an expected result to make them pass.

Tests and fixtures use only synthetic or public-domain images.

## Models

The models are not part of this repository and are downloaded separately. Each has its own licence:

- SigLIP 2 (`google/siglip2-base-patch16-224`, ONNX export, fp32): Apache 2.0.
- InsightFace buffalo_l: the InsightFace pretrained models are released for **non-commercial research use only**.

## Licence

MIT, see [LICENSE](LICENSE). The models have their own licences (above).
