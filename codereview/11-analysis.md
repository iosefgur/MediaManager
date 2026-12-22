# MediaManager backend: code analysis

_Level: analysis · Analysis 6 of `D:/proj/MediaManager` · Generated 2026-12-20T14:38:31+00:00_

## The goal: a private photo server for one family

The backend of MediaManager ('Family Photos'), a self-hosted photo manager for one family (4 accounts). It indexes an existing Year/Month/Day photo library on a NAS without changing it (originals are opened 'rb' only, through sync/library.py), identifies every photo by its BLAKE3 content hash so outside moves and renames keep tags, faces and sets, and serves a desktop client (Tauri + React) through a REST API (/api/v1, contract docs/openapi.yaml) and a WebSocket event stream (/api/v1/events, docs/events.md). Everything runs in one Python 3.12 process started by `python -m backend.core.cli serve` (core/cli.py:185): uvicorn + FastAPI app (api/app.py:create_app), the NAS job runner (core/runner.py:JobRunner), the watchdog folder watcher (sync/watcher.py) and a 6-hourly scan schedule. PostgreSQL 16 + pgvector holds all state; much of the rule logic is in SQL (enqueue_job/claim_jobs/finish_job in migration 0003, journal and protect triggers in 0010, use_ai_model in 0013, suggest_face_clusters in 0014). A separate AI worker process (backend/ai/worker) runs ONNX models on the PC CPU and reaches the server only via /api/v1/worker/* with its own revocable token. Today all parts run on the family PC, reading the NAS share over SMB; the target moves DB+API to the NAS and keeps only the worker on the PC (docs/architecture.md 'Shape of the system'). Stage gate: nothing is written to the NAS while MM_LIBRARY_WRITABLE is false; write job types (write_xmp, move_files, undo_file_batch) are not claimed (core/jobs.py WRITE_JOB_TYPES). Known gaps visible in code: backend/editor (saveEdit, previewEdit, createDerivedAsset) is not built, Settings lacks output_root, write_xmp has no handler, the scanner does not walk the local output root.

## Overview: the parts and how they connect

Five parts: **core** (infrastructure and runner), **api** (the only door), **sync** (library to database), **ai server** (store results, suggestions) and **ai worker** (models on the PC). Core runs handlers from sync and ai; api uses all three; the worker reaches the system over HTTP only. All state is in PostgreSQL.

**Goal and high-level parts of the backend**

```mermaid
flowchart TD
  goal["Private family photo server"]
  core["core: config, DB, job queue + runner, events, previews"]
  api["api: REST routes, auth guard, search, tags, people, undo, worker protocol"]
  sync["sync: scan, BLAKE3, metadata, rule tags, watcher, safe moves"]
  aiSrv["ai (server): store results, face suggestions"]
  aiWorker["ai/worker: ONNX models, claim loops"]
  pg[("PostgreSQL + pgvector")]
  goal --> core
  goal --> api
  goal --> sync
  goal --> aiSrv
  goal --> aiWorker
  api --> core
  api --> aiSrv
  api --> sync
  core -->|"runs handlers of"| sync
  core -->|"runs handlers of"| aiSrv
  aiWorker -->|"HTTP only"| api
  core --> pg
  sync --> pg
  aiSrv --> pg
```

## Context diagram: the parts connected by protocol

This is the main map of the system. The desktop app speaks REST (port 8775, Bearer session token) and receives live events on a WebSocket. The AI worker speaks HTTP to `/api/v1/worker/*` with a worker token and receives previews and face embedding pages. The API process talks SQL to PostgreSQL (SQLAlchemy + asyncpg) and listens for `LISTEN/NOTIFY` on `mm_events` and `mm_jobs`. The job runner reads the NAS over SMB, read-only, and writes previews to the data directory; the watcher polls the NAS for changes.

Key point: only the API process touches the database and the NAS. The worker never does.

**Context: the backend and the MediaManager parts it talks to**

```mermaid
flowchart LR
  desktop["Desktop app (Tauri + React)"]
  subgraph server["API process (python -m backend.core.cli serve)"]
    apiSrv["REST API + WebSocket (FastAPI, port 8775)"]
    runner["NAS job runner"]
    watcher["Folder watcher (watchdog)"]
  end
  db[("PostgreSQL 16 + pgvector")]
  nas[("NAS photo library (MM_LIBRARY_ROOT)")]
  dataDir[("Data dir on PC: previews, screen cache")]
  worker["AI worker (ONNX Runtime, PC)"]
  desktop -->|"REST /api/v1, port 8775, Bearer session token"| apiSrv
  apiSrv -.->|"WebSocket /api/v1/events (live events)"| desktop
  worker -->|"worker HTTP /api/v1/worker/* (claim, heartbeat, complete, fail), worker token"| apiSrv
  apiSrv -.->|"1600 px preview WebP, face embedding pages"| worker
  apiSrv -->|"SQL (SQLAlchemy + asyncpg)"| db
  runner -->|"SQL: claim_jobs, finish_job"| db
  db -.->|"LISTEN/NOTIFY mm_events, mm_jobs"| apiSrv
  runner -->|"SMB file reads, read-only"| nas
  watcher -.->|"file change events (polling on SMB)"| nas
  runner -->|"writes WebP previews"| dataDir
  apiSrv -->|"reads previews"| dataDir
```

## Core: configuration, database, job queue, runner and live events

backend/core holds the infrastructure every other package uses. Settings (core/config.py) reads MM_* environment variables only (pydantic-settings, env_file=None, extra='ignore'); the port default is 8080 but the start scripts set MM_PORT=8775 (tools/app/common.ps1:203). core/db.py builds the async engine (asyncpg, pool 5+3, hide_parameters so errors never carry tokens or file names, server timezone UTC, jit off), offers run_transaction (retry on SQLSTATE 40P01/40001, max 3 tries) and listen() (a raw asyncpg LISTEN connection with exponential reconnect, used for channels mm_events and mm_jobs). core/jobs.py is a thin client of the SQL queue functions (enqueue_job, claim_jobs, heartbeat_job, finish_job, fail_job): JobContext.finish() runs finish_job first and yields the connection for results; finish_last() runs it last to avoid lock-order deadlocks with API decisions that lock faces/persons first. core/runner.py JobRunner merges HANDLERS from core, sync, ai and editor (editor missing, skipped by load_handlers), claims up to job_concurrency (default 2) NAS jobs, heartbeats every lease/3, releases jobs on shutdown without using an attempt, cleans old jobs hourly and history daily, and queues cluster_faces every 6 h. core/events.py publishes events with pg_notify inside the changing transaction (payload under 7,500 bytes; job.changed and question.changed travel as id only) and Hub fans them out to WebSocket subscribers with a 500-message queue per client and a 'resync' on overflow. core/handlers.py implements make_previews (one decode at a time via a semaphore; read errors corrupt_image/image_too_large set assets.read_error and are not retried; success enqueues detect_faces, embed_image, describe_image unless the photo is a hidden [Originals] copy). Also: migrate.py (advisory-locked, checksum-verified migrations), status.py (Status object with a 3 s-timeout probe of the library share), wake.py (wakes long-polling worker claims), ai_schedule.py, scans.py, cli.py (migrate, create-admin, scan, requeue, serve).

**Core: job runner, job context and event hub**

```mermaid
classDiagram
  class JobRunner {
    +handlers
    +run()
    +on_notify(payload)
    +claimable_types()
    -_execute(row, lease)
    -_beat(ctx)
    -_maybe_cleanup()
    -_maybe_queue_clustering()
  }
  class JobContext {
    +job_id
    +job_type
    +asset_id
    +payload
    +lease_token
    +heartbeat(progress)
    +finish()
    +finish_last()
  }
  class Hub {
    +subscribe(user, admin)
    +on_notify(payload)
    +run(stop)
    +close_all()
  }
  class Subscriber {
    +user_id
    +is_admin
    +queue
    +push(message)
  }
  class StatusProvider {
    +get()
  }
  class Wake {
    +notify(payload)
    +wait(seconds)
  }
  class Settings {
    +database_url
    +library_root
    +library_writable
    +data_dir
    +job_concurrency
  }
  JobRunner --> JobContext : creates
  JobRunner --> Settings : uses
  Hub o-- Subscriber : fans out to
  JobRunner ..> Hub : events via pg_notify
```

## REST API and WebSocket (FastAPI routes)

backend/api is the only door for clients and for the AI worker. create_app (api/app.py:70) builds the FastAPI app with no generated docs (openapi.yaml is the contract), a BodyLimit middleware (1 MiB default, 8 MiB on /worker/*, 500 MiB on /assets/{id}/derived), CORS for the Tauri origins, and ten routers under /api/v1 plus the WebSocket route /api/v1/events. Every route is a GuardedRoute (api/guard.py) whose x-required-role (public, member, admin, worker) is enforced before the handler runs: session tokens (argon2-hashed passwords, token digests stored, sliding 90-day expiry) work everywhere except /worker/*, worker tokens only there. Route modules: accounts, assets (query, timeline, detail, image variants with immutable caching), changes (undoChange, bulkSetLocation), files (folders, duplicates, moveFiles, createFolder, file batches and undo), people (people, faces, face crops, decideFaces, face clusters), search (searchAssets, listSimilarAssets) with search_names (name recognition), sets (sets and saved views), system (health, status, scans, jobs, the event socket), tags (tags, bulkSetTags), workers (worker admin and the worker lease protocol: claimJobs long poll, heartbeat, fail, complete, getWorkerImage, getFaceEmbeddings). Shared helpers: common.py (audit, begin_change/end_change/abandon_change savepoint protocol for undoable edits, visible/hidden asset SQL, enqueue_for_assets), filters.py (AssetFilter -> SQL WHERE, keyset paging), selection.py (Selection -> asset ids, max 20,000). Not present: createDerivedAsset, saveEdit, previewEdit (backend/editor not built), although limits.py already reserves the 500 MiB limit for the derived route.

**API: routers, guard and shared helpers**

```mermaid
flowchart LR
  app["create_app"]
  guard["GuardedRoute + authorize (public, member, admin, worker)"]
  limit["BodyLimit (1 MiB, 8 MiB worker, 500 MiB derived)"]
  subgraph routers["Routers under /api/v1"]
    accounts
    assets
    changes
    files
    people
    search
    sets
    system
    tags
    workers
  end
  common["common: audit, begin_change, enqueue_for_assets"]
  filters["filters: AssetFilter, build_where, keyset"]
  selection["selection: resolve_selection"]
  names["search_names: recognise"]
  aiStore["backend.ai.store"]
  app --> limit
  app --> routers
  routers --> guard
  tags --> common
  changes --> common
  sets --> common
  assets --> filters
  search --> filters
  search --> names
  tags --> selection
  selection --> filters
  workers --> aiStore
```

## Library sync: scan, hash, metadata, rule tags, watcher, safe moves

backend/sync keeps the database in line with the NAS library. Handlers (sync/handlers.py): scan_library, extract_metadata, derive_tags, move_files, undo_file_batch. Scanner (sync/scanner.py) is resumable (scan_runs.cursor; pre-order walk sorted by code point), idempotent and holds a session advisory lock so only one scan runs. Scope: top-level folders whose name is a year >= first_year (1997). Unchanged files (same byte_size and mtime_ns) are only touched; changed ones are hashed with BLAKE3 outside any transaction (hashing.py, 1 MiB chunks, refuses files modified in the last 2 s or changing during the read), then applied in chunk transactions of 200 files. Reconcile rules: known path + new content -> new asset with replaces_id and carry_forward_user_data; new path + known hash -> a move if a copy is gone from disk, else a duplicate row; new hash -> new asset + extract_metadata + make_previews jobs. finalize() links [Originals] pairs (derived_from_id, 'earlier_edit') and marks missing files, refusing (library_unavailable / too_many_missing > scan_max_missing=1000) unless allow_mass_missing. library.py is the single read gateway (resolve refuses '..', absolute paths, links leaving the root, Windows device names; open_readonly opens 'rb' and re-checks the inode). metadata.py reads EXIF/XMP via Pillow then libvips, plus file-name and folder dates; a file date after its folder's period (+14 days grace) is dropped; store_metadata writes claims (asset_dates, asset_locations) with status 'auto' and never touches decided rows. tags.py derive_tags maintains rule tags (season, time_of_day, event from folder names via event_tags.py) touching only source='rule' and decided_by IS NULL. watcher.py debounces watchdog events per folder, skips paths with unexpired suppression tokens and enqueues folder-scoped scan_library jobs. moves.py/folderops.py/undo.py implement logged two-transaction file moves, folder create/delete and batch undo with startup recovery; they are switched off while library_writable is false. Gaps: the scanner walks only the library root (no local 'files/' scan found), and settings_for_root('local') needs settings.output_root, which Settings does not define.

**Library sync: scanner, gateway and handlers**

```mermaid
classDiagram
  class Scanner {
    +start(folder_path, allow_mass_missing)
    +walk()
    +finalize(conn)
    -_process_files()
    -_reconcile()
    -_new_asset()
    -_mark_missing()
    -_link_earlier_edit_pairs()
  }
  class LibraryWatcher {
    +feed(rel)
    +flush()
    +run(stop)
  }
  class hashing {
    <<module>>
    +hash_file(settings, path)
  }
  class library {
    <<module>>
    +resolve(settings, path)
    +open_readonly(settings, path)
    +settings_for_root(settings, root)
  }
  class metadata {
    <<module>>
    +read_metadata(f, path)
    +store_metadata(conn, asset, md)
  }
  class tags {
    <<module>>
    +derive_tags(conn, asset)
  }
  class moves {
    <<module>>
    +move_files()
    +recover_pending()
  }
  class sync_handlers {
    <<module>>
    +scan_library(ctx)
    +extract_metadata(ctx)
    +derive_tags_job(ctx)
    +move_files_job(ctx)
  }
  sync_handlers --> Scanner
  sync_handlers --> metadata
  sync_handlers --> tags
  sync_handlers --> moves
  Scanner --> hashing
  hashing --> library
  metadata ..> library : files opened via
  LibraryWatcher ..> sync_handlers : enqueues scan_library
```

## AI result storage and suggestions (server side, no models)

backend/ai (outside worker/) runs inside the API process and contains no model packages (pyproject.toml lists no onnxruntime; architecture.md: 'without model packages'). store.py validates and stores worker results inside the completeJob transaction that also calls finish_job: store_detect_faces applies 'Faces again' (match old boxes at IoU >= 0.5 and update them in place so names and rejections stay; insert the rest; delete unmatched undecided faces without rejections), publishes asset.changed(faces) and queues suggest_people asset:<id> when the photo is visible, has undecided faces and the active model has at least one confirmed face; store_embed_image/store_embed_text upsert asset_embeddings/query_embeddings; store_clusters replaces all face_clusters under a transaction advisory lock and calls queue_group_suggestions. vectors.py checks unit length (tolerance 0.01), boxes and scores. suggest.py implements the NAS-side jobs suggest_people (asset:<id>: 20 nearest confirmed faces per undecided face; person:<id>: newest 200 confirmed faces, 50 nearest undecided each; threshold MM_FACE_MATCH_MIN default 0.50; HNSW with iterative_scan relaxed_order and ef_search 100) and suggest_groups (SQL suggest_face_clusters). Both use JobContext.finish_last with retry, because API decisions lock faces/persons before enqueuing these jobs. handlers.py exposes HANDLERS for suggest_people and suggest_groups.

**AI: worker process and server-side storing**

```mermaid
classDiagram
  class Worker {
    +run()
    +search_loop()
    +batch_loop()
    -_image_job()
    -_cluster_job()
    -_finish_job()
  }
  class Api {
    +claim()
    +heartbeat()
    +complete()
    +fail()
    +image(asset_id)
    +face_embeddings(after, limit)
  }
  class OnnxModels {
    +embed_text(text)
    +detect_faces(image)
    +embed_image(image)
    +cluster(pages)
  }
  class FaceEngine {
    +faces(image)
  }
  class Siglip2 {
    +image_vector(image)
    +text_vector(text)
  }
  class store {
    <<server module>>
    +store_detect_faces()
    +store_embed_image()
    +store_embed_text()
    +store_clusters()
  }
  class suggest {
    <<server module>>
    +suggest_people(ctx)
    +suggest_groups(ctx)
  }
  Worker --> Api
  Worker --> OnnxModels
  OnnxModels *-- FaceEngine
  OnnxModels *-- Siglip2
  Api ..> store : HTTP completeJob
  store ..> suggest : enqueues suggest_people
```

## AI worker (separate process on the PC)

backend/ai/worker is a standalone process (`python -m backend.ai.worker`, __main__.py) configured by MM_WORKER_TOKEN, MM_SERVER_URL (default http://127.0.0.1:8775), MM_MODEL_DIR (must be outside the repository) and MM_WORKER_THREADS (default 2). It lowers its process priority and limits onnxruntime/OpenCV threads so the PC stays usable. Api (api.py) is an httpx client with Bearer worker token and retries with backoff (max 30 s) on network errors and 5xx; it never connects to PostgreSQL or the NAS. Worker (runner.py) runs two loops: search_loop claims embed_text one at a time with a 25 s long poll and keeps the text model loaded (this loop is also what marks the worker 'online' for search); batch_loop claims detect_faces (8), embed_image (8) and cluster_faces (1) in turn with wait 0, and when a whole round is empty, one claim of all three with a 25 s wait. Jobs in a batch run one after another with heartbeats at least every 100 s. Errors map to fail actions: preview_not_ready -> retry, image_unreadable -> give_up, model_error -> retry, model_mismatch -> release and stop offering that kind, shutdown -> release. OnnxModels (models.py) wraps FaceEngine (buffalo_l: 640 px detection, score >= 0.6, NMS 0.4, min 24 px, ArcFace 112x112 alignment, 512-d) and Siglip2 (224x224 image, prompt 'this is a photo of {}.', 64 tokens, 768-d), each L2-normalised. clustering.py groups faces from getFaceEmbeddings pages (10 nearest neighbours, similarity >= 0.5, Chinese whispers 20 iterations, groups over 2,000 dropped). fetch_models.py downloads pinned model revisions.

## Surroundings: PostgreSQL, NAS, data directory, desktop app

**PostgreSQL 16 + pgvector database.** Single source of truth. Tables by area (architecture.md 'Tables'): accounts, library (assets, asset_files, folders), sync (scan_runs, scan_issues, fs_batches, fs_operations, suppression_tokens), jobs (job_types, jobs), claims (asset_dates, asset_locations, places), organising (tags, asset_tags, sets, set_items, saved_views, undo journals), people (persons, faces, face_clusters, face_rejections), AI (ai_models, asset_embeddings, query_embeddings ...). Job queue functions enqueue_job (notifies mm_jobs with the executor 'nas' or 'worker'), claim_jobs, heartbeat_job, finish_job, fail_job are in migration 0003 (lines 60-166). Triggers enforce invariants: assets_guard (hash never changes), *_protect (decided rows win), *_journal and changes_undo (undo, 0010), fs_operations_tokens (suppression tokens), use_ai_model (0013), suggest_face_clusters (0014). HNSW halfvec indexes serve vector search. Accessed by the API process via SQLAlchemy+asyncpg and a raw LISTEN connection; never by the AI worker.

**NAS photo library (SMB share, read-only).** The family's existing Year/Month/Day folder tree, configured as MM_LIBRARY_ROOT (for example \\nas\photos). Read over SMB by the API process only (scanner hashing, metadata reading, previews, full/original image variants), always through sync/library.py open_readonly. Watched with the watchdog polling observer when on a network share. While MM_LIBRARY_WRITABLE is false (the current state, until the user approves NAS writes) nothing is written there.

**Data directory on the PC (previews, screen cache).** MM_DATA_DIR (default D:\MediaManagerData\private\data per architecture.md). Holds previews/<ab>/<cd>/<hash>.<320|1600>.webp written by make_previews (preview_path, core/previews.py:59), the on-demand 2560 px screen cache, face crop cache, uploads in progress and the optional map.pmtiles. The 1600 px preview is what getWorkerImage sends to the AI worker.

**Desktop app (Tauri + React).** frontend/ (Tauri 2, React 19, TypeScript). Calls the REST API under /api/v1 with a Bearer session token, opens the WebSocket /api/v1/events (frontend/src/state/events.ts:166) and authenticates with an EventAuth message, refetching whatever is on screen after events and reconnects. Its Rust side starts external editors and uploads the result with edit_upload (editors.rs:740) as multipart POST /api/v1/assets/{id}/derived with kind external_edit; that route is not implemented in backend/api at this commit.

## Pattern: Database-backed job queue with leases (competing consumers)

All background work is a row in jobs, created by enqueue_job with a dedupe key in the transaction of the causing change. Two executors compete for different job types (job_types.executor): the in-process NAS JobRunner via claim_jobs('nas') and the AI worker via claimJobs -> claim_jobs('worker'). A claim leases the job (lease_token, expiry) and uses one attempt; heartbeat_job extends; finish_job checks the token so a late consumer cannot overwrite newer work; fail_job decides retry, give up or release. pg_notify('mm_jobs', executor) wakes consumers; polling covers lost notifications. Participants: core/jobs.py, core/runner.py JobRunner, api/workers.py claimJobs/completeJob, ai/worker Worker, SQL functions in migration 0003.

**Job lifecycle (SQL queue functions)**

```mermaid
stateDiagram-v2
  [*] --> queued: enqueue_job
  queued --> running: claim_jobs (lease, one attempt)
  running --> running: heartbeat_job
  running --> done: finish_job (lease token matches)
  running --> queued: fail_job retry or release, or lease expired
  running --> failed: fail_job give up or max attempts
  running --> queued: finish_job when rerun was set (enqueued again meanwhile)
  done --> [*]: deleted after 7 days
  failed --> [*]: deleted after 90 days
```

## Pattern: Transactional events via pg_notify (publish after commit)

Every change publishes its live event with pg_notify inside the same transaction (core/events.py publish, sync/events.py notify), so a rollback cancels the event and clients only hear about committed data. The API process LISTENs (core/db.py listen) and the Hub fans out to WebSocket subscribers with audience filtering. Events are hints to refetch, never data: nothing is stored or replayed, and overflow or bulk changes send resync. This is effectively an outbox/observer combination using PostgreSQL as the broker.

**Live event path inside the server**

```mermaid
flowchart LR
  change["Route or job handler changes data"] --> pub["publish: pg_notify mm_events in same transaction"]
  pub --> commit{"Commit?"}
  commit -->|rollback| dropped["Event cancelled"]
  commit -->|commit| pgNotify[("PostgreSQL NOTIFY")]
  pgNotify --> listenConn["listen: raw asyncpg connection"]
  listenConn --> hub["Hub inbox (10,000)"]
  hub --> loader["load job row for id-only events"]
  hub --> subs["Subscriber queues (500 each), audience filter"]
  loader --> subs
  subs --> sock["WebSocket send"]
  subs -->|overflow| resync["resync events_lost"]
```

## Pattern: Plugin handler registry

Each package exposes HANDLERS: dict[str, Handler] in its handlers.py (core: make_previews; sync: scan_library, extract_metadata, derive_tags, move_files, undo_file_batch; ai: suggest_people, suggest_groups). core/runner.py load_handlers imports them by name, skips modules not written yet (backend.editor), and refuses duplicate job types. Types without a handler are never claimed. Interface fixed in backend/INTERFACES.md.

## Pattern: Single read-only gateway to originals

sync/library.py resolve/open_readonly is the only way backend code reads library files ('the only door'); it validates paths, refuses escapes via links, opens 'rb' and re-checks identity. Write job types are not claimed while library_writable is false, and moves answer 409 library_read_only. Invariant 'originals are never changed' is enforced in application code (architecture.md), with tests comparing BLAKE3 before and after.

## Pattern: Claims and winner; people win over AI and rules

Dates and places are stored as claims per source (asset_dates, asset_locations) and triggers compute the winner into assets columns for fast filtering; direct writes fail. Machine-produced rows (rule tags, metadata claims, AI faces and suggestions) are only written WHERE decided_by IS NULL; *_protect triggers abort changes to decided rows; rejections (asset_tags rejected, face_rejections) are stored so suggestions never return. Participants: store_metadata, derive_tags, store_detect_faces, suggest_people, bulkSetTags.

## Pattern: Trigger-journalled undo (command journal)

Undoable edits run begin_change (savepoint, audit row, start_change) so *_journal triggers record before/after images of every changed asset_tags and set_items row under the change id; undoChange sets undone_at and the changes_undo trigger restores only rows still exactly as the change left them (optimistic, single undo). File operations use a parallel durable journal (fs_batches/fs_operations) reversed by undo_file_batch. The client keeps one Ctrl+Z stack of change ids and batch ids.

## Pattern: Write-ahead file operations with recovery

Every UI file operation is first logged as a pending fs_operations row (transaction A, path advisory locks, suppression tokens by trigger), then executed and marked done in transaction B; recover_pending settles pending rows at startup from what is on disk. Derived files use .mm-<op>.tmp plus a no-replace rename. The watcher skips suppressed paths and the scanner defers paths with pending operations.

## Pattern: Replaceable worker behind the API (no direct DB access)

The AI worker holds only a revocable worker token and talks to /api/v1/worker/* over HTTP: long-poll claims, heartbeats, completion, preview download and face-embedding pages. It never connects to PostgreSQL or the NAS, so rules and validation stay in the server (complete_job checks lease and model), the database stays off the network, and the worker can move or be replaced. Model identity is negotiated on every claim with use_ai_model. Graceful degradation: when the worker is offline, jobs wait and search reports semantic_status worker_offline and uses text only.

## Data flows at a glance

The five data flows below follow the context diagram: **scan** (NAS to database), **AI jobs** (database to worker and back), **search** (app, API and worker), **tagging and undo** (app to database to live events) and **external edit** (designed). Each is a database job or a transactional change; the live-event path is the common exit to the app.

**Live event path inside the server**

```mermaid
flowchart LR
  change["Route or job handler changes data"] --> pub["publish: pg_notify mm_events in same transaction"]
  pub --> commit{"Commit?"}
  commit -->|rollback| dropped["Event cancelled"]
  commit -->|commit| pgNotify[("PostgreSQL NOTIFY")]
  pgNotify --> listenConn["listen: raw asyncpg connection"]
  listenConn --> hub["Hub inbox (10,000)"]
  hub --> loader["load job row for id-only events"]
  hub --> subs["Subscriber queues (500 each), audience filter"]
  loader --> subs
  subs --> sock["WebSocket send"]
  subs -->|overflow| resync["resync events_lost"]
```

## Data flow: library scan

Triggers: startScan (admin), the scan schedule (every 360 min when enabled), the watcher (folder scans), `cli scan`. JobRunner claims scan_library -> Scanner.start/walk: list year folders over SMB, skip unchanged files by size+mtime, hash changed ones with BLAKE3 via open_readonly, apply per chunk: new asset (enqueue extract_metadata + make_previews), move, duplicate, replaced content (replaces_id + carry_forward_user_data). finalize: [Originals] pairing, missing files with the mass-missing guard, scan.changed and resync events. Follow-up jobs: extract_metadata (read_metadata: Pillow/libvips EXIF, XMP, file-name and folder dates, after-folder rule; store_metadata claims -> triggers set effective date/location) -> derive_tags (season, time of day, event) -> asset.changed; make_previews (thumb + preview in the data dir) -> AI jobs.

**Data flow: library scan (file, BLAKE3, EXIF/XMP/date rules, DB)**

```mermaid
sequenceDiagram
  participant Trigger as startScan / schedule / watcher
  participant DB as PostgreSQL
  participant Runner as JobRunner
  participant Scan as Scanner
  participant NAS as NAS share (SMB)
  participant Meta as extract_metadata
  participant Tags as derive_tags
  participant Prev as make_previews
  Trigger->>DB: enqueue_job scan_library
  DB-->>Runner: NOTIFY mm_jobs nas
  Runner->>DB: claim_jobs nas
  Runner->>Scan: start, walk
  Scan->>NAS: list year folders, stat files
  Scan->>NAS: open_readonly and BLAKE3 hash (changed files only)
  Scan->>DB: chunk transaction - new asset, move, duplicate or replaced content
  Scan->>DB: enqueue extract_metadata and make_previews for new assets
  Scan->>DB: finalize - Originals pairs, missing files, scan.changed, resync
  Runner->>Meta: run job
  Meta->>NAS: read EXIF and XMP (Pillow, then libvips)
  Meta->>Meta: add file-name and folder dates, drop dates after the folder period
  Meta->>DB: store claims, triggers set effective date and place, enqueue derive_tags
  Runner->>Tags: run job
  Tags->>DB: season, time of day, event tags (source rule), asset.changed tags
  Runner->>Prev: run job
  Prev->>NAS: read original
  Prev->>DB: previews_at, asset.changed previews, enqueue AI jobs
```

## Data flow: AI jobs to face suggestions

make_previews success enqueues detect_faces, embed_image (and describe_image, not served yet) with dedupe asset:<id>; enqueue_job notifies mm_jobs 'worker', Wake releases the worker's long poll. Worker batch loop claims (use_ai_model checks the model), downloads the 1600 px preview (getWorkerImage), runs FaceEngine or SigLIP2 vision, posts completeJob. Server: finish_job + model check + store_detect_faces (Faces again, asset.changed faces, suggest_people asset:<id>) or store_embed_image. The NAS runner runs suggest_people (HNSW nearest confirmed faces, threshold 0.50) -> person.changed and asset.changed. Every 6 h the runner queues cluster_faces; the worker reads getFaceEmbeddings pages, clusters, and store_clusters replaces groups and queues suggest_groups -> face_cluster_suggestions.changed. Users then confirm or reject (decideFaces/decideFaceCluster), which queues new suggest_people and suggest_groups jobs.

**Data flow: AI jobs to face suggestions**

```mermaid
sequenceDiagram
  participant Prev as make_previews
  participant DB as PostgreSQL
  participant API as API (workers routes)
  participant W as AI worker
  participant Store as ai.store
  participant Runner as JobRunner
  participant Sug as suggest_people
  Prev->>DB: enqueue detect_faces, embed_image (asset id)
  DB-->>API: NOTIFY mm_jobs worker, Wake releases long poll
  W->>API: POST /worker/jobs/claim with model identities
  API->>DB: use_ai_model, claim_jobs worker
  API-->>W: jobs with lease tokens
  W->>API: GET /worker/assets/ID/image
  API-->>W: 1600 px preview WebP
  W->>W: buffalo_l faces or SigLIP 2 embedding (CPU)
  W->>API: POST /worker/jobs/ID/complete
  API->>DB: finish_job and check active model
  API->>Store: store_detect_faces or store_embed_image
  Store->>DB: faces again (keep names), asset.changed faces
  Store->>DB: enqueue suggest_people asset id
  Runner->>Sug: run job (finish_last)
  Sug->>DB: HNSW nearest confirmed faces, threshold 0.50
  Sug->>DB: faces suggested, person.changed, asset.changed
  Note over Runner,W: every 6 h cluster_faces - worker groups faces, store_clusters, suggest_groups
```

## Data flow: search with text fallback

searchAssets: mm_search_key -> recognise names (persons.search_key, merged people) -> if names, _search_with_people; else _semantic_status: not_ready (no active embedding model / no photo embeddings), used (query_embeddings hit), worker_offline (no worker offering embed_text in 60 s), or enqueue embed_text and wait up to 3 s polling every 100 ms (used / timeout). The search loop of the worker claims embed_text (long poll 25 s), runs SigLIP2 text, completeJob -> store_embed_text. Text matching always runs (newest 1,000 candidates); vector search (HNSW halfvec(768), nearest 1,000) runs only when status is used; meaning-only results need similarity >= 0.10 (0.08 weak). Result includes semantic_status so the app can show why meaning was not used.

**Data flow: search with text fallback**

```mermaid
flowchart TD
  q["POST /search query"] --> key["mm_search_key"]
  key --> names{"People's names recognised?"}
  names -->|yes| people["_search_with_people: groups 1-3, exact or HNSW ranking"]
  names -->|no| model{"Active embedding model with photo embeddings?"}
  model -->|no| notReady["semantic_status not_ready"]
  model -->|yes| cached{"Query embedding stored?"}
  cached -->|yes| used["semantic_status used"]
  cached -->|no| online{"Worker offering embed_text seen in last 60 s?"}
  online -->|no| offline["semantic_status worker_offline"]
  online -->|yes| job["enqueue embed_text, wait up to 3 s"]
  job --> workerSide["Worker search loop: SigLIP 2 text, completeJob, store_embed_text"]
  workerSide --> ready{"Embedding arrived in time?"}
  ready -->|yes| used
  ready -->|no| timeout["semantic_status timeout"]
  used --> vec["Text match + nearest 1,000 by halfvec(768), cut-off 0.10"]
  notReady --> textOnly["Text match only: person, tag, place, description, file name"]
  offline --> textOnly
  timeout --> textOnly
  vec --> result["Ranked items, counts, semantic_status"]
  textOnly --> result
  people --> result
```

## Data flow: tagging, undo and live events

App opens WS /api/v1/events, authenticates, gets 'ready'. bulkSetTags: resolve selection -> begin_change -> upsert confirmed/rejected rows (journal triggers record before/after) -> end_change -> publish_asset_changes(tags) via pg_notify -> enqueue write_xmp -> commit -> returns change_id. Postgres delivers the notification to listen() -> Hub -> each Subscriber -> socket; clients refetch. Ctrl+Z: undoChange(change_id) -> changes_undo trigger restores still-unchanged rows -> same events (asset.changed tags) -> write_xmp. Rule tags (derive_tags) never re-add a rejected tag.

**Data flow: tagging and undo with WebSocket events**

```mermaid
sequenceDiagram
  participant App as Desktop app
  participant WS as events_socket
  participant API as bulkSetTags / undoChange
  participant DB as PostgreSQL
  participant Hub as Hub
  App->>WS: connect /api/v1/events, send auth token
  WS-->>App: ready with Status
  App->>API: POST /assets/bulk-tags (selection, add, remove)
  API->>DB: begin_change - savepoint, audit row, start_change
  API->>DB: upsert asset_tags confirmed or rejected (journal triggers record rows)
  API->>DB: pg_notify asset.changed tags, enqueue write_xmp
  API->>DB: commit
  API-->>App: change_id
  DB-->>Hub: NOTIFY mm_events (after commit)
  Hub-->>WS: queue message per subscriber
  WS-->>App: asset.changed, app refetches
  App->>API: Ctrl+Z - POST /changes/ID/undo
  API->>DB: set undone_at, changes_undo trigger restores unchanged rows
  API->>DB: pg_notify asset.changed tags, commit
  DB-->>Hub: NOTIFY mm_events
  Hub-->>WS: forward
  WS-->>App: asset.changed
```

## Data flow: external edit saved as a new version (designed, route not built)

Designed flow (docs/openapi.yaml createDerivedAsset, docs/architecture.md 'Derived files'): the admin opens a photo in an external editor from the desktop app; frontend/src-tauri/src/editors.rs edit_upload POSTs the result as multipart (file, tool, kind=external_edit) to /api/v1/assets/{id}/derived. The server should check admin before reading the upload, stream it to <data_dir>/uploads while hashing with BLAKE3 (409 already_exists if known), choose <stem>_<tool><ext> with _2, _3 suffixes under lock_paths, insert a pending create_file fs_operation, write .mm-<op>.tmp in the target root (local mirror while the NAS is read-only), rename without replacing, then register the asset with derived_from_id, enqueue extract_metadata + make_previews and publish asset.changed(files) for both photos. Implemented in backend at this commit: BodyLimit's 500 MiB allowance and the recovery/registration half (_recover_create, _register_created in sync/moves.py). Not implemented: the route itself (no router registers /assets/{id}/derived; backend/editor does not exist), and Settings has no output_root, so the 'local' root cannot be resolved. The desktop call would therefore not succeed against this backend (expected 404; not run).

**Data flow: external edit saved as a new version (designed; route not built)**

```mermaid
sequenceDiagram
  participant Admin as Admin in desktop app
  participant Tauri as editors.rs edit_upload
  participant API as createDerivedAsset (specified, not registered)
  participant DB as PostgreSQL
  participant Disk as Output root on PC
  participant Rec as moves._register_created
  Admin->>Tauri: edit in external program, save as version
  Tauri->>API: POST /api/v1/assets/ID/derived multipart, kind external_edit
  Note over API: BodyLimit allows 500 MiB, no router handles this path yet
  API->>Disk: stream upload, BLAKE3 hash (designed)
  API->>DB: lock_paths, pending create_file operation (designed)
  API->>Disk: write .mm-OP.tmp, rename to name_tool.ext without replacing (designed)
  API->>Rec: register the file (implemented for recovery)
  Rec->>DB: insert asset with derived_from_id, asset_files row, operation done
  Rec->>DB: enqueue extract_metadata and make_previews
  Note over Admin,Rec: the original file is never changed
```

## UX example: search for a person and a place

In the desktop app the user types a name and a word such as 'beach'. The app calls `searchAssets`. The server recognises the name, returns three groups (photos of the person matching the text, whole-query text matches, photos of the person that reach the meaning cut-off), and reports `semantic_status`. If the worker is offline the app can show that meaning search was not used, and text results still appear.

## UX example: tag many photos, then press Ctrl+Z

The user selects photos and adds a tag; the app calls `bulkSetTags` and keeps the returned `change_id` on one undo stack. Other open windows hear `asset.changed` over the WebSocket and refetch. Ctrl+Z calls `undoChange`; rows changed by someone else in the meantime are left alone.

## Scenario: a new photo appears on the NAS

The watcher notices a new file in a folder, debounces for 5 s and enqueues a folder-scoped scan. The scanner hashes the file, creates the asset, and queues metadata and preview jobs. When the preview exists, face and embedding jobs go to the worker. The app is told by `asset.changed` events as each step completes, and the photo becomes searchable by content.

## Scenario: the user confirms a face

`decideFaces` runs in `run_transaction` with a savepoint per face, then enqueues `suggest_people` for the person, publishes `person.changed` and queues group suggestions. Suggestions for other photos appear after the NAS runner finishes.

Code: [backend/api/people.py:633-677](vscode://file/D:/proj/MediaManager/backend/api/people.py:633)

## Performance and operating characteristics

Hashing happens outside transactions and in 1 MiB chunks; unchanged files are skipped by size and mtime; chunk transactions of 200 files. Previews are WebP (320 and 1600 px) with one render at a time; full image variants carry immutable caching. The NAS runner runs 2 jobs at once by default; the AI worker lowers its priority and limits threads. HNSW halfvec indexes serve vector search (nearest 1,000 for text search, 20 nearest confirmed faces per face). The DB pool is 5+3; the status probe of the share has a 3 s timeout cached 10 s. Event queues are 500 per client with resync on overflow. Notifications are lost on disconnect, so polling backs them up. 436 test functions exist (not modelled).

## Settings

pydantic-settings model with env prefix MM_ and no env file. Fields fixed by INTERFACES.md: database_url (repr hidden), library_root, library_writable=False, data_dir, first_year=1997, last_year=None, scan_max_missing=1000. Server: host, port (default 8080; scripts set 8775), cors_origins (Tauri origins), session_days=90, max_body_bytes=1 MiB. Runner: job_concurrency=2, job_poll_seconds=5, scan_schedule_enabled=False, scan_interval_minutes=360, watch_enabled, watch_polling. Previews: preview_max_pixels 300 MP (libvips), fallback 64 MP (Pillow), enqueue_ai_jobs. No output_root field, although sync/library.py and core/handlers.py read it with getattr and architecture.md documents MM_OUTPUT_ROOT.

Code: [backend/core/config.py:11-48](vscode://file/D:/proj/MediaManager/backend/core/config.py:11)

## run_transaction

Runs work(conn) in one transaction and retries up to 3 times with a short random pause when PostgreSQL cancels it with a deadlock (40P01) or serialization failure (40001). work must build all state inside, because a retry re-runs it from scratch; events published through conn roll back with it. Used by decideFaces, decideFaceCluster and other people routes.

Code: [backend/core/db.py:41-65](vscode://file/D:/proj/MediaManager/backend/core/db.py:41)

## listen (LISTEN/NOTIFY loop)

Keeps one raw asyncpg connection listening on the given channels (mm_events -> Hub.on_notify, mm_jobs -> Wake.notify and JobRunner.on_notify) and pings it every 30 s; reconnects with a delay doubling to 30 s. Notifications sent while disconnected are lost, so callers also poll (runner every job_poll_seconds, worker claims every 2 s).

Code: [backend/core/db.py:88-125](vscode://file/D:/proj/MediaManager/backend/core/db.py:88)

## JobContext

Per-job handle given to handlers: job_id, job_type, asset_id, payload, settings, engine, lease_token, attempt. heartbeat(progress) calls heartbeat_job and raises LeaseLost if the lease expired. finish() opens a transaction, calls finish_job first (raising LeaseLost unless 'finished') and yields the connection for storing results. finish_last() yields first and calls finish_job last, so handlers that lock faces/face_clusters/persons take locks in the same order as API decisions; a decision that enqueues the same job meanwhile sets rerun and finish_job requeues it. Each handler must call exactly one of them.

Code: [backend/core/jobs.py:36-103](vscode://file/D:/proj/MediaManager/backend/core/jobs.py:36)

## enqueue

Calls SQL enqueue_job(type, dedupe_key, asset_id, payload, priority, created_by) on the caller's connection, so the job is created in the same transaction as the change that causes it. Dedupe keys (asset:<id>, person:<id>, library, folder:<key>, the search key for embed_text) keep one live job per subject; enqueueing a running job makes it run once more. enqueue_job notifies mm_jobs with the executor ('nas' or 'worker').

Code: [backend/core/jobs.py:149-173](vscode://file/D:/proj/MediaManager/backend/core/jobs.py:149)

## JobRunner

The NAS-side executor inside the API process. Handlers come from load_handlers (core/runner.py:40), which merges HANDLERS of backend.core.handlers, backend.sync.handlers, backend.ai.handlers and backend.editor.handlers (skipped when missing) and refuses duplicates. run(): read lease_seconds per type, then loop claim_jobs('nas', claimable types, free slots); claimable_types() drops WRITE_JOB_TYPES while library_writable is false. Each job runs as a task with a parallel heartbeat every lease/3; LeaseLost cancels quietly, JobError -> fail_job(code, retry), other exceptions -> internal_error with the class name only (no file names), handler not finishing -> handler_error. Shutdown drains for job_stop_grace_seconds and releases the rest. Hourly cleanup deletes done jobs after 7 days and failed after 90 and expired sessions; daily clean_history prunes fs_batches (90 d), changes (30 d), deleted sets/views (30 d) and query_embeddings beyond 5,000. Every 6 h it queues cluster_faces if new undecided faces exist. Woken early by mm_jobs 'nas' notifications.

Code: [backend/core/runner.py:58-246](vscode://file/D:/proj/MediaManager/backend/core/runner.py:58)

## publish / publish_asset_changes

publish() builds an Event {type, at, data} (or {type, id} for job.changed and question.changed because of NOTIFY's 8,000-byte limit; refuses payloads over 7,500 bytes), adds an optional audience {users, admin}, and calls pg_notify('mm_events', ...) on the caller's connection, so the event is delivered only if the transaction commits. publish_asset_changes sends asset.changed for up to 200 distinct photos, otherwise one resync(bulk_change).

Code: [backend/core/events.py:36-71](vscode://file/D:/proj/MediaManager/backend/core/events.py:36)

## Hub (event fan-out)

Receives mm_events payloads from listen() into a 10,000-item inbox and dispatches them in order to Subscriber queues (one per WebSocket, max 500 messages; overflow empties the queue and sends resync events_lost). For id-only events a loader (job.changed -> _load_job) fetches the row and derives the audience (job creator + admin). The audience is stripped before sending. close_all() pushes a CLOSE marker so sockets close with 1001 on shutdown.

Code: [backend/core/events.py:106-165](vscode://file/D:/proj/MediaManager/backend/core/events.py:106)

## Subscriber

One connected client: user_id, is_admin and a bounded asyncio.Queue(500). push() replaces a full backlog with a single resync(events_lost) message.

Code: [backend/core/events.py:75-87](vscode://file/D:/proj/MediaManager/backend/core/events.py:75)

## make_previews (job handler)

Renders the 320 px thumb and 1600 px preview WebP (core/previews.py render_previews: libvips with shrink-on-load, Pillow fallback, upright, sRGB, no metadata) from the first readable present copy, one render at a time (module semaphore). Missing files try the next copy; if none is readable and the roots cannot be listed the error becomes library_unavailable (retry). corrupt_image and image_too_large set assets.read_error, publish asset.changed(previews) and fail without retry. On success, in the finish() transaction: previews_at, width/height, read_error cleared, asset.changed(previews), and detect_faces, embed_image, describe_image enqueued unless enqueue_ai_jobs is off or the photo is hidden (all files in [Originals]). Note: it opens paths with open_readonly(settings, relative_path), that is, always against the library root.

Code: [backend/core/handlers.py:45-125](vscode://file/D:/proj/MediaManager/backend/core/handlers.py:45)

## StatusProvider

Builds the Status object: worker_online (any non-revoked worker seen within 60 s), worker_last_seen_at, library_available (os.scandir probe of library_root in a thread, 3 s timeout, cached 10 s so a stalled share does not stall the API), library_writable, map_available, gemini_enabled, open_questions. api/app.py _status_monitor polls it every 30 s and publishes status.changed when it differs.

Code: [backend/core/status.py:37-68](vscode://file/D:/proj/MediaManager/backend/core/status.py:37)

## Wake

Set of asyncio.Events; notify('worker') sets them all, wait(seconds) returns on a notification or timeout. Used by claimJobs long polls so a worker waiting up to 25 s gets a new job immediately after enqueue_job notifies mm_jobs 'worker'.

Code: [backend/core/wake.py:9-26](vscode://file/D:/proj/MediaManager/backend/core/wake.py:9)

## migrate

Applies db/migrations/NNNN_name.sql in name order under pg_advisory_lock(7243001), recording version and SHA-256 (CRLF normalised) in schema_migrations; stops if an applied file is missing or changed or a new file sorts before an applied one; each file runs through the raw driver with its row insert in one transaction. Run by `cli serve` unless --no-migrate.

Code: [backend/core/migrate.py:31-69](vscode://file/D:/proj/MediaManager/backend/core/migrate.py:31)

## cli main (serve, migrate, scan, requeue, create-admin)

Entry point `python -m backend.core.cli`. serve: migrate, then uvicorn.run(create_app(settings)) on settings.host/port with access logs off (URLs stay out of logs), WebSocket ping 30 s and timeout 60 s (two missed pongs). scan --wait runs a full scan and processes scan_library, extract_metadata, derive_tags and make_previews in-process; requeue queues missing previews/metadata/AI jobs; create-admin; migrate.

Code: [backend/core/cli.py:185-237](vscode://file/D:/proj/MediaManager/backend/core/cli.py:185)

## queue_cluster_faces

Called by JobRunner every 6 hours: if no cluster_faces job is live and an undecided face of the active model on a visible photo was created after the newest done cluster_faces job started, enqueue cluster_faces with dedupe key 'library'.

Code: [backend/core/ai_schedule.py:28-48](vscode://file/D:/proj/MediaManager/backend/core/ai_schedule.py:28)

## start_scan

Used by POST /scans (startScan, admin). Refuses (ScanConflict) if a scan_library job with key 'library' is live; resumes a stuck 'running' scan_runs row by enqueuing a job for it; otherwise inserts scan_runs (folder_id, started_by, allow_mass_missing) and enqueues scan_library with payload {scan_run_id}.

Code: [backend/core/scans.py:20-62](vscode://file/D:/proj/MediaManager/backend/core/scans.py:20)

## create_app

FastAPI factory. Lifespan: make_engine, StatusProvider, Hub, Wake, JobRunner (if run_background); recover_pending file operations before any job is claimed; background tasks listen(mm_events, mm_jobs), hub.run, _status_monitor (30 s), runner.run, LibraryWatcher.run (if watch_enabled) and _scan_schedule (if scan_schedule_enabled: enqueue scan_library 'library' every scan_interval_minutes unless one is live). On shutdown: stop runner, close sockets with 1001, dispose engine. Middleware: BodyLimit inside CORS. Registers routers accounts, assets, changes, files, people, search, sets, system, tags, workers under /api/v1 and the WebSocket /api/v1/events. docs_url/openapi_url disabled.

Code: [backend/api/app.py:70-142](vscode://file/D:/proj/MediaManager/backend/api/app.py:70)

## GuardedRoute and authorize

APIRoute subclass that requires an x-required-role in each route's openapi_extra (set by role('member') etc.) and refuses to register a route without a valid role. Its handler wrapper calls authorize(): public passes; worker routes need a non-revoked worker token (token_digest lookup); other routes need a session token whose session is unexpired and whose user is active (session_user slides expiry after 10 min of use); admin routes need role admin (403 otherwise). Session tokens are refused on /worker/* and worker tokens elsewhere.

Code: [backend/api/guard.py:92-132](vscode://file/D:/proj/MediaManager/backend/api/guard.py:92)

## events_socket (WebSocket /api/v1/events)

Accepts the socket, waits up to 5 s for {type: auth, token}; messages over 4 KiB close with 1009; invalid tokens (including worker tokens) close with 4401. Subscribes to the Hub, sends 'ready' with the current Status, then a sender task forwards queued messages and re-checks the session every 30 s of silence (closing with 4401 when it ended). CLOSE marker -> 1001. Pings are configured in uvicorn (30 s).

Code: [backend/api/system.py:240-299](vscode://file/D:/proj/MediaManager/backend/api/system.py:240)

## claimJobs route (worker long poll)

POST /worker/jobs/claim (role worker). Records the offered types (union over the last 60 s across the worker's loops, kept in app.state.offers) into workers.job_types and last_seen_at, calls use_ai_model per model kind in short transactions (409 model_mismatch if another model already has results), then loops: claim_jobs('worker', types, limit, worker_id); on success returns jobs with lease token, expiry and input (asset_id, the embed_text text, or face_count for cluster_faces); otherwise waits on Wake up to 2 s at a time until wait_seconds expires. Only detect_faces, embed_image, embed_text and cluster_faces are served.

Code: [backend/api/workers.py:237-296](vscode://file/D:/proj/MediaManager/backend/api/workers.py:237)

## completeJob route

POST /worker/jobs/{id}/complete. Checks the lease (job owned by this worker with this token, else 409 lease_lost), that the result type matches, then in one transaction: finish_job (already_finished -> 204, safe to repeat), checks result.model equals the active model of the kind (else 409 model_mismatch, rolling back finish_job), and dispatches to backend.ai.store: store_detect_faces, store_embed_image, store_embed_text or store_clusters. ResultInvalid -> 422 and rollback. Results and job completion commit together, so a late worker cannot overwrite newer work.

Code: [backend/api/workers.py:460-516](vscode://file/D:/proj/MediaManager/backend/api/workers.py:460)

## getWorkerImage / getFaceEmbeddings

getWorkerImage sends the stored 1600 px preview WebP from the data dir, only if the worker holds a running image job for that photo (else 403); a missing preview is 404 preview_not_ready. getFaceEmbeddings streams pages of packed records (int64 id + 512 float32, 2,056 bytes, struct '<q512f') of undecided faces of the active model for cluster_faces. The worker never reads originals or the NAS.

Code: [backend/api/workers.py:519-587](vscode://file/D:/proj/MediaManager/backend/api/workers.py:519)

## searchAssets route

POST /search. Normalises the query with SQL mm_search_key (max 500 chars), recognises people's names (_recognise -> search_names.recognise); if any, delegates to _search_with_people (three result groups, exact ranking up to 5,000 photos of the people, HNSW above that with max_scan_tuples 40,000). Otherwise: _semantic_status decides whether meaning can be used, text matching (_text_matches: person, tag, place, description, file name with weights 2.0/1.5/1.0/1.0/0.5, newest 1,000 candidates) always runs, and if a query embedding exists, the nearest 1,000 photos by halfvec(768) cosine distance are merged. A photo found only by meaning needs similarity >= 0.10 (0.08 with include_weak). Score = sum of weights + similarity; top 'limit' then optionally sorted by date. Returns items, matched kinds, total, total_is_minimum, weak_count, semantic_status, people, other_words.

Code: [backend/api/search.py:509-557](vscode://file/D:/proj/MediaManager/backend/api/search.py:509)

## _semantic_status (text fallback decision)

Returns ('not_ready', None) if there is no active embedding model or no photo embeddings yet; ('used', model) if query_embeddings already holds the key (refreshing last_used_at once a minute); ('worker_offline', None) if no non-revoked worker offering embed_text was seen in the last 60 s; otherwise enqueues embed_text (dedupe key = the search key, payload {text}) and polls every 100 ms for up to 3 s, returning 'used' or 'timeout'. In every non-'used' case search continues with text only.

Code: [backend/api/search.py:178-208](vscode://file/D:/proj/MediaManager/backend/api/search.py:178)

## _search_with_people

Search when names were recognised. Group 1: photos showing the people (confirmed faces, merged people resolved) that also match the whole query by text; group 2: whole-query text matches without the people; group 3: photos of the people that reach the meaning cut-off for other_words. Ranking by meaning uses exact distance for up to _EXACT_LIMIT=5,000 photos of the people, else HNSW with hnsw.max_scan_tuples raised to 40,000 plus an exact fallback over the newest 5,000 when the scan ended early. Only other_words is embedded, so names are never sent to the worker.

Code: [backend/api/search.py:378-507](vscode://file/D:/proj/MediaManager/backend/api/search.py:378)

## search_names.recognise

Left-to-right longest-run matching of query tokens against persons.search_key words: a run fits a person if every word is a different whole word of their name, in any order; runs do not cross breaks (, ; & + / |), cannot start or end with connecting words (English and Hebrew), and need a word of 2+ letters. Hebrew prefix vav is tried both ways. At most 20 names. other_words() returns what remains after removing recognised words and adjacent connecting words.

Code: [backend/api/search_names.py:110-160](vscode://file/D:/proj/MediaManager/backend/api/search_names.py:110)

## AssetFilter and build_where

AssetFilter (Pydantic) is the shared filter of queryAssets, getTimeline, searchAssets, Selection and saved views: folder, dates, tags, person_ids / person_any (merged people resolved in one query), face_cluster_id (checked against the active face model, locked FOR SHARE for changing selections), favourite, unreadable, missing (default false hides photos without files), has_location, versions and more. build_where turns it into SQL conditions plus parameters, always excluding hidden [Originals] photos for normal lists. keyset/order_by implement bidirectional cursor paging.

Code: [backend/api/filters.py:23-280](vscode://file/D:/proj/MediaManager/backend/api/filters.py:23)

## resolve_selection

Turns a Selection (explicit asset ids, or a filter with at least one real condition) into asset ids, at most 20,000; used by bulkSetTags, changeSetItems and bulkSetLocation.

Code: [backend/api/selection.py:44-74](vscode://file/D:/proj/MediaManager/backend/api/selection.py:44)

## bulkSetTags route

POST /assets/bulk-tags (member). Resolves the selection, refuses more than 100,000 photo-tag pairs, checks tags exist, then begin_change(kind 'asset_tags'): an upsert per tag sets status confirmed (add) or rejected (remove, stored even when the photo never had the tag so rules and AI cannot bring it back) with decided_by/decided_at, keeping source. Journal triggers record every changed asset_tags row under the change id. If anything changed: end_change, publish_asset_changes(tags) (or resync over 200 photos), enqueue write_xmp per photo, commit, and return change_id for undo; if nothing changed or dry_run: abandon_change. write_xmp has no handler yet and is in WRITE_JOB_TYPES, so these jobs wait in the queue.

Code: [backend/api/tags.py:245-287](vscode://file/D:/proj/MediaManager/backend/api/tags.py:245)

## begin_change / end_change / abandon_change

Undo protocol for edits: SAVEPOINT mm_change, insert an audit_log row, call SQL start_change(audit_id, kind, entity_id) so the *_journal triggers of migration 0010 copy every changed asset_tags/set_items row (before and after) under that id. end_change releases the savepoint; abandon_change rolls back to it, leaving no change and no audit row. The change id equals the audit id.

Code: [backend/api/common.py:118-148](vscode://file/D:/proj/MediaManager/backend/api/common.py:118)

## undoChange route

POST /changes/{id}/undo. Locks the change; set changes may be undone by any member (sets are shared), others only by the author or the admin. UPDATE changes SET undone_at ... WHERE undone_at IS NULL RETURNING undo_matched, undo_changed: the changes_undo trigger restores only rows still exactly as the change left them (a decision returns with its original decided_by/decided_at; a tag that did not exist is deleted). Then publishes the same events as the original change (asset.changed tags/location or set.changed) and enqueues write_xmp (and derive_tags for bulk locations). A second undo is a no-op.

Code: [backend/api/changes.py:44-101](vscode://file/D:/proj/MediaManager/backend/api/changes.py:44)

## getAssetImage route

Serves thumb/preview from the data dir, the on-demand 2560 px screen variant and full/original read from the NAS through open_readonly. With edit_version the answer is Cache-Control private, max-age=31536000, immutable; without it no-cache with an ETag. A missing preview may trigger a high-priority (100) make_previews job. Unreadable photos give 404 image_unreadable.

Code: [backend/api/assets.py:511-591](vscode://file/D:/proj/MediaManager/backend/api/assets.py:511)

## moveFiles / undoFileBatch routes

Admin-only. moveFiles answers 409 library_read_only while library_writable is false; otherwise creates an fs_batches row and a move_files job (dedupe request:<uuid>) and returns 202 with the batch id. undoFileBatch (files.py:480) creates an 'undo' batch and an undo_file_batch job. The actual disk work is in sync/moves.py and sync/undo.py.

Code: [backend/api/files.py:144-216](vscode://file/D:/proj/MediaManager/backend/api/files.py:144)

## BodyLimit middleware

ASGI middleware answering 413 payload_too_large: default 1 MiB client JSON, 8 MiB under /api/v1/worker/, 500 MiB for /api/v1/assets/{id}/derived (createDerivedAsset, streamed to disk by the route). The derived limit exists although the route itself is not registered in this commit.

Code: [backend/api/limits.py:28-83](vscode://file/D:/proj/MediaManager/backend/api/limits.py:28)

## scan_library (job handler)

Payload scan_run_id (from startScan; does nothing if that run is no longer running), folder_path (from the watcher) and allow_mass_missing. Runs Scanner.start (ScanBusy -> JobError scan_busy, retry), walk, then finalize inside ctx.finish() so the run's closing and the job's completion commit together.

Code: [backend/sync/handlers.py:25-64](vscode://file/D:/proj/MediaManager/backend/sync/handlers.py:25)

## Scanner

Phases: start() takes session advisory lock 0x4D4D5343414E and creates or resumes scan_runs; walk() fails with library_unavailable if the root is unreachable or empty (an unmounted share often looks empty), walks year folders in sorted pre-order, skips symlinks/junctions and ignored dirs, and in _process_files touches unchanged files (size+mtime), records path_collision issues, hashes changed files outside transactions, and applies chunks of 200 in a transaction each. _apply takes non-blocking path locks (pg_try_advisory_xact_lock on mm_path_key) and skips paths with pending fs_operations (deferred). _reconcile: known path -> _known_path (same asset: update; new content: new asset with replaces_id + carry_forward_user_data); unknown path + new hash -> _new_asset (enqueue extract_metadata, make_previews) + _insert_file; unknown path + known hash -> move if a copy is gone (then extract_metadata, derive_tags, visibility jobs), else duplicate (derive_tags). finalize() links [Originals] pairs (_link_earlier_edit_pairs), _mark_missing with the mass-missing guard, closes the run, notifies scan.changed and resync(scan). Progress events at most once a second.

Code: [backend/sync/scanner.py:133-905](vscode://file/D:/proj/MediaManager/backend/sync/scanner.py:133)

## hash_file (BLAKE3)

Streams the file through open_readonly in 1 MiB chunks into blake3. Raises FileEmpty for 0 bytes, FileUnstable if modified within quiet_seconds (2 s) or if size/mtime changed during the read or the byte count differs. Returns digest, size and mtime_ns.

Code: [backend/sync/hashing.py:31-56](vscode://file/D:/proj/MediaManager/backend/sync/hashing.py:31)

## resolve / open_readonly (library gateway)

resolve() validates a relative path (no empty/dot segments, no backslash, no absolute path, no Windows device names, ':' or trailing dots/spaces), joins it to the real library root and refuses results whose realpath leaves the root. open_readonly() opens with 'rb' and re-checks samestat between the fd and the path and that it is a regular file. settings_for_root (34-45) redirects to <output_root>/files for root 'local' and raises OSError if output_root is unset.

Code: [backend/sync/library.py:85-116](vscode://file/D:/proj/MediaManager/backend/sync/library.py:85)

## extract_metadata (job handler)

Reads the first readable present copy (library before local, non-[Originals] first) with read_metadata in a thread. If no copy is readable, stores only path dates (store_path_dates), enqueues derive_tags and notifies asset.changed(date), then fails retryable 'unreadable'. On success, in ctx.finish(): store_metadata, enqueue derive_tags, notify asset.changed(metadata, date, location).

Code: [backend/sync/handlers.py:72-119](vscode://file/D:/proj/MediaManager/backend/sync/handlers.py:72)

## read_metadata (EXIF / XMP / date rules)

Never raises for bad content. Opens with Pillow, falls back to libvips; readable=False when neither can. EXIF: date/time with offset, GPS IFD, camera, lens, exposure; rejects dates before 1990 and clock resets. XMP packet parsed for dates and GPS. Width/height swapped for orientations 5-8. Adds file-name and folder-path date claims when plausible. Rule: if a folder date exists, any file claim later than the folder's period plus FOLDER_GRACE (14 days) is dropped (after_folder_period), so a re-save or wrong clock never beats the folder.

Code: [backend/sync/metadata.py:462-518](vscode://file/D:/proj/MediaManager/backend/sync/metadata.py:462)

## store_metadata

Updates assets technical columns and metadata_at; sets read_error corrupt_image if unreadable and no previews yet. Upserts one asset_dates claim per source (exif, xmp, file_name, folder) and asset_locations per source (exif_gps, xmp) with status 'auto', deleting vanished auto claims; decided rows are never touched. Database triggers compute the effective date and location on assets from the claims (direct writes fail).

Code: [backend/sync/metadata.py:647-710](vscode://file/D:/proj/MediaManager/backend/sync/metadata.py:647)

## derive_tags

wanted_tags computes season (meteorological, reversed south of the equator, month precision), time_of_day (minute precision) and event tags (event_tags.py: first meaningful folder name below the year, cleaned of date prefixes, month, camera and generic names). _tag_for reuses a tag of that name in the single namespace. Deletes asset_tags rows with source rule, decided_by NULL and no longer wanted (except tags a person renamed), inserts missing ones with status auto. Returns the number of changes; the handler publishes asset.changed(tags) if > 0.

Code: [backend/sync/tags.py:173-211](vscode://file/D:/proj/MediaManager/backend/sync/tags.py:173)

## LibraryWatcher

watchdog FileSystemEventHandler (polling observer for network shares, 30 s interval). feed() keeps in-scope events (year folders, not ignored dirs) per folder with a 5 s debounce; flush() drops file events covered by unexpired suppression_tokens (paths the app itself is moving) and enqueues scan_library with dedupe key folder:<path key> and payload folder_path. Directory events are never suppressed. A hint only; the scheduled scan is the source of truth.

Code: [backend/sync/watcher.py:39-211](vscode://file/D:/proj/MediaManager/backend/sync/watcher.py:39)

## move_files (two-transaction file moves)

Refused with MoveRefused(library_read_only) while library_writable is false. Per file: transaction A (lock_paths(source, dest), check row and revision, insert pending fs_operations; a trigger creates suppression tokens; commit); transaction B (_transaction_b at 390: lock again, check still pending and unchanged, rename without replacing (renameat2 RENAME_NOREPLACE, link+unlink fallback, os.rename on Windows), sidecar, sync dirs, update asset_files, set done). Each file succeeds or fails on its own with destination_exists, source_missing, source_changed or io_error.

Code: [backend/sync/moves.py:150-411](vscode://file/D:/proj/MediaManager/backend/sync/moves.py:150)

## recover_pending

Called by create_app before the runner claims jobs. For every pending fs_operations row: move_file follows the recovery table (extend tokens 10 min, then decide from what exists at source and destination), folder operations via folderops.recover_folder_operation, create_file via _recover_create.

Code: [backend/sync/moves.py:660-711](vscode://file/D:/proj/MediaManager/backend/sync/moves.py:660)

## _recover_create / _register_created (derived files)

The only backend code of the external-edit flow at this commit. For a pending create_file operation: deletes .mm-<op id>.tmp, hashes the destination in its root (settings_for_root(dest_root)); a matching BLAKE3 registers it, otherwise fails destination_exists or io_error. _register_created inserts the asset (derived_from_id and derivation_kind from fs_operations.detail) if the hash is new, enqueues extract_metadata and make_previews, upserts asset_files with root, and marks the operation done. Without a createDerivedAsset route nothing creates such operations yet.

Code: [backend/sync/moves.py:720-819](vscode://file/D:/proj/MediaManager/backend/sync/moves.py:720)

## undo_batch

Runs an undo batch for undo_file_batch: takes the done operations of the target batch that have no done or pending reversal, newest first; a move is reversed by a new move_file with undoes_id under the same two-transaction protocol (never creating folders; source_changed / folder_missing checks); create_folder is reversed by delete_folder (refused if anything is inside); delete_folder by create_folder.

Code: [backend/sync/undo.py:61-138](vscode://file/D:/proj/MediaManager/backend/sync/undo.py:61)

## visibility.queue_visible_jobs / on_files_changed

When a photo that was hidden (all files in [Originals]) becomes visible through a move or new copy, enqueues the AI jobs (detect_faces, embed_image, describe_image) and suggestion jobs that hidden photos skip.

Code: [backend/sync/visibility.py:43-99](vscode://file/D:/proj/MediaManager/backend/sync/visibility.py:43)

## store_detect_faces

Validates up to 300 faces (box, score, 512-d unit embedding), locks the photo's faces FOR UPDATE, matches old to new boxes (match_faces, IoU >= 0.5, best first), updates matched rows in place (names, suggestions, cluster stay), inserts new ones, deletes unmatched faces that are undecided and have no rejection. Publishes asset.changed(faces) and, via _queue_suggestions, enqueues suggest_people asset:<id> if the photo is visible, has undecided faces of this model, and the model has at least one confirmed face.

Code: [backend/ai/store.py:84-176](vscode://file/D:/proj/MediaManager/backend/ai/store.py:84)

## store_embed_image / store_embed_text

Upsert asset_embeddings (asset_id, model_id) and query_embeddings (model_id, query_key <= 500 chars, last_used_at now) after checking a 768-d unit vector. No event is sent; a waiting search polls query_embeddings every 100 ms.

Code: [backend/ai/store.py:177-210](vscode://file/D:/proj/MediaManager/backend/ai/store.py:177)

## store_clusters

Under pg_advisory_xact_lock('face_clusters'): deletes all face_clusters, inserts one row per returned group with the active model, sets cluster_id on faces that are still undecided and of the active model (in chunks of 20,000), drops groups left with fewer than two faces, calls queue_group_suggestions and publishes face_clusters.changed.

Code: [backend/ai/store.py:231-277](vscode://file/D:/proj/MediaManager/backend/ai/store.py:231)

## suggest_people (job handler)

NAS job. asset:<id> -> suggest_for_asset (95-171): for each undecided face, the 20 nearest confirmed faces via faces_confirmed_hnsw; each person scored by best similarity, excluding people rejected for that face or confirmed on another face of the photo; at >= MM_FACE_MATCH_MIN (0.50) the face becomes 'suggested' with match_score, else back to 'none'; two faces of a photo never get the same person. person:<id> -> suggest_for_person (200-353): follow merged_into_id, clear suggestions where the person is now confirmed on another face, then for their newest 200 confirmed faces the 50 nearest undecided faces at or above the threshold. publish_outcome sends person.changed per affected person and asset.changed(faces) for asset jobs. Runs through finish_last with deadlock retry.

Code: [backend/ai/suggest.py:95-400](vscode://file/D:/proj/MediaManager/backend/ai/suggest.py:95)

## suggest_groups (job handler)

Calls SQL suggest_face_clusters(min) (migration 0014): compares each group's mean undecided face with the nearest confirmed face and stores match_face_id/match_score; publishes face_cluster_suggestions.changed when the count of changed groups > 0. Queued with a 20 s delay by queue_group_suggestions so consecutive decisions share one run.

Code: [backend/ai/suggest.py:403-418](vscode://file/D:/proj/MediaManager/backend/ai/suggest.py:403)

## Worker (claim loops)

run() starts search_loop (158) and batch_loop (191). _claim handles errors (model_mismatch disables a kind; others back off exponentially). _run_batch runs jobs sequentially with a _heartbeats task; _image_job downloads the preview via Api.image and calls models.detect_faces/embed_image in a thread; _cluster_job pages getFaceEmbeddings 5,000 at a time, groups them with cancellation and reports progress; _finish_job posts the result via Api.complete and maps ApiError codes to fail actions (_handle_api_error).

Code: [backend/ai/worker/runner.py:64-376](vscode://file/D:/proj/MediaManager/backend/ai/worker/runner.py:64)

## Api (worker HTTP client)

httpx.AsyncClient with base URL <server>/api/v1, Authorization Bearer <worker token>, 30 s timeout. Methods: claim, heartbeat, complete, fail, image, face_embeddings. _request retries transport errors and 5xx with backoff up to 30 s (completeJob is idempotent) and raises Stopping on shutdown; error bodies become ApiError(status, code).

Code: [backend/ai/worker/api.py:33-152](vscode://file/D:/proj/MediaManager/backend/ai/worker/api.py:33)

## OnnxModels, FaceEngine, Siglip2

FaceEngine (86-150): buffalo_l detection at 640 px with score >= 0.6, NMS IoU 0.4, min face 24 px, at most 300; ArcFace alignment to 112x112 and 512-d L2-normalised embeddings. Siglip2 (153-196): vision model on 224x224 bilinear resize, text model with prompt 'this is a photo of {}.' padded to 64 tokens; pooler_output L2-normalised, 768-d. OnnxModels (198-232) loads/frees sessions per batch kind and delegates clustering to clustering.cluster_pages. CPU onnxruntime with limited threads.

Code: [backend/ai/worker/models.py:86-232](vscode://file/D:/proj/MediaManager/backend/ai/worker/models.py:86)

## clustering.group / cluster_pages

Parses 2,056-byte records, computes the 10 nearest neighbours per face in blocks of 128 rows, keeps edges with cosine >= 0.5, runs Chinese whispers for 20 iterations, drops groups over 2,000 faces and returns groups of two or more.

Code: [backend/ai/worker/clustering.py:52-121](vscode://file/D:/proj/MediaManager/backend/ai/worker/clustering.py:52)

## Config (worker) and amain

Config.from_env reads MM_WORKER_TOKEN (required), MM_SERVER_URL (default http://127.0.0.1:8775), MM_MODEL_DIR (outside the repo), MM_WORKER_THREADS (1-32, default 2), MM_WORKER_LOG. Fixed model identities FACE_MODEL (local/buffalo_l/fp32-det640-1) and EMBEDDING_MODEL (local/siglip2-base-patch16-224/fp32-1) are sent with every claim. __main__.amain (40-72) installs signal handlers (first Ctrl+C finishes the current photo and gives the rest back) and runs Worker(Api, OnnxModels).

Code: [backend/ai/worker/config.py:31-56](vscode://file/D:/proj/MediaManager/backend/ai/worker/config.py:31)

## decide_faces

decideFaces (people.py:652) applies confirm, reject, clear, ignore and not_a_face decisions per face inside run_transaction, each in a savepoint. _follow_up (633) enqueues suggest_people person:<id> for confirmed people and asset:<id> for rejected/cleared faces, publishes person.changed and asset.changed(faces), and calls queue_group_suggestions (one suggest_groups job about 20 s later). decideFaceCluster (people.py:804-928) names or rejects a whole group, locking the face_clusters row and the person FOR NO KEY UPDATE, keeping one face per photo, and storing face_rejections on 'no'.

Code: [backend/api/people.py:633-677](vscode://file/D:/proj/MediaManager/backend/api/people.py:633)

## Known gaps in the code

- `POST /assets/{id}/derived` (createDerivedAsset) is in openapi.yaml but no router registers it; `backend/editor` is not built.
- `Settings` has no `output_root`, so the 'local' root cannot be configured.
- The scanner walks only the library root.
- `write_xmp` jobs are enqueued but no handler exists.
- `describe_image` jobs are queued but not served.

## Summary: how the parts achieve the goal

The backend achieves a safe private photo server by combining: a read-only gateway to the NAS, content hashing, a database-backed job queue shared by the NAS runner and the thin AI worker, transactional events for live clients, claims where people win over machines, and trigger-journalled undo. Everything flows through the API process and PostgreSQL, so rules stay in one place.

**Context: the backend and the MediaManager parts it talks to**

```mermaid
flowchart LR
  desktop["Desktop app (Tauri + React)"]
  subgraph server["API process (python -m backend.core.cli serve)"]
    apiSrv["REST API + WebSocket (FastAPI, port 8775)"]
    runner["NAS job runner"]
    watcher["Folder watcher (watchdog)"]
  end
  db[("PostgreSQL 16 + pgvector")]
  nas[("NAS photo library (MM_LIBRARY_ROOT)")]
  dataDir[("Data dir on PC: previews, screen cache")]
  worker["AI worker (ONNX Runtime, PC)"]
  desktop -->|"REST /api/v1, port 8775, Bearer session token"| apiSrv
  apiSrv -.->|"WebSocket /api/v1/events (live events)"| desktop
  worker -->|"worker HTTP /api/v1/worker/* (claim, heartbeat, complete, fail), worker token"| apiSrv
  apiSrv -.->|"1600 px preview WebP, face embedding pages"| worker
  apiSrv -->|"SQL (SQLAlchemy + asyncpg)"| db
  runner -->|"SQL: claim_jobs, finish_job"| db
  db -.->|"LISTEN/NOTIFY mm_events, mm_jobs"| apiSrv
  runner -->|"SMB file reads, read-only"| nas
  watcher -.->|"file change events (polling on SMB)"| nas
  runner -->|"writes WebP previews"| dataDir
  apiSrv -->|"reads previews"| dataDir
```
