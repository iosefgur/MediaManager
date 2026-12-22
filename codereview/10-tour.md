# MediaManager backend: a design tour

_Level: tour · Analysis 6 of `D:/proj/MediaManager` · Generated 2026-12-20T14:38:30+00:00_

## The goal: a private photo server for one family

MediaManager's backend is a self-hosted photo server for one family (4 accounts). It indexes an existing Year/Month/Day library on a NAS without changing it, identifies photos by BLAKE3 content hash so outside moves and renames keep tags and faces, and serves the desktop app through a REST API (/api/v1) and a WebSocket event stream. One Python 3.12 process (FastAPI, SQLAlchemy async) hosts the API, a job runner, a folder watcher and a scan schedule; PostgreSQL 16 with pgvector holds all state; a separate AI worker runs ONNX models on the PC.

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

Infrastructure used by all packages: `Settings` (MM_* environment only), the async engine with `run_transaction` (retry on deadlock) and `listen()` (LISTEN connection with reconnect), `JobContext`/`enqueue` as a thin client of the SQL queue functions, `JobRunner` (NAS executor merging handlers from core, sync, ai and editor), `publish`/`Hub`/`Subscriber` for events, `make_previews`, `StatusProvider`, `Wake`, migrations and the CLI.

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

`create_app` builds the FastAPI app: a `BodyLimit` middleware, CORS for the desktop app, ten routers under /api/v1 and the event WebSocket. Every route is a `GuardedRoute` with a required role (public, member, admin, worker); session tokens work everywhere except /worker/*, worker tokens only there. Shared helpers are `AssetFilter` (filter to SQL), `resolve_selection`, and `begin_change` (undo protocol). `createDerivedAsset` is specified but not registered.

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

Scanner (resumable, advisory-locked), `hash_file` (BLAKE3, refuses unstable files), `open_readonly` (the single read gateway), `read_metadata`/`store_metadata` (EXIF/XMP/file-name/folder dates stored as claims), `derive_tags` (season, time of day, event), `LibraryWatcher` (debounced folder scans), and `move_files`/`recover_pending`/`undo_batch` for logged file moves. Moves are off while `library_writable` is false.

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

Runs inside the API process, without model packages. `store_detect_faces`, `store_embed_text` and `store_clusters` validate and store worker results in the `completeJob` transaction; `suggest_people` and `suggest_groups` turn nearest confirmed faces and groups into suggestions via HNSW vector search.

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

A standalone process: `WorkerApi` (httpx client with backoff), `Worker` (search loop with 25 s long poll for `embed_text`; batch loop for `detect_faces`, `embed_image`, `cluster_faces`), `OnnxModels` (InsightFace buffalo_l faces, SigLIP 2 embeddings), `cluster_pages` (Chinese whispers) and `WorkerConfig`. Errors map to retry, give up, or release.

## Surroundings: PostgreSQL, NAS, data directory, desktop app

**PostgreSQL 16 + pgvector database.** Single source of truth.

**NAS photo library (SMB share, read-only).** The family's existing Year/Month/Day folder tree, configured as MM_LIBRARY_ROOT (for example \\nas\photos).

**Data directory on the PC (previews, screen cache).** MM_DATA_DIR (default D:\MediaManagerData\private\data per architecture.md).

**Desktop app (Tauri + React).** frontend/ (Tauri 2, React 19, TypeScript).

## Pattern: Database-backed job queue with leases (competing consumers)

Jobs are rows created by `enqueue_job` with dedupe keys in the causing transaction. The NAS runner and the AI worker claim different job types; claims are leases, `finish_job` checks the lease token, `fail_job` decides retry or give up.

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

Events go out through `pg_notify('mm_events')` inside the changing transaction. `listen()` feeds the `Hub`, which fans out to WebSocket `Subscriber` queues (500 each) with audience filtering. Effectively an outbox with PostgreSQL as broker.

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

Each handlers.py exports `HANDLERS`; `load_handlers` imports them by name, skips missing modules and refuses duplicates. Job types without a handler are never claimed.

## Pattern: Single read-only gateway to originals

`sync/library.py` is the only door to library files: `resolve` validates paths, `open_readonly` opens 'rb' and rechecks identity. Tests compare BLAKE3 before and after.

## Pattern: Claims and winner; people win over AI and rules

Dates and places are claims per source; triggers compute the winner. Machine rows are written only where `decided_by IS NULL`, and `*_protect` triggers abort changes to decided rows.

## Pattern: Trigger-journalled undo (command journal)

`begin_change` starts a savepoint and audit row; `*_journal` triggers record images; `changes_undo` restores matching rows. Parallel journal (`fs_batches`/`fs_operations`) for files.

## Pattern: Write-ahead file operations with recovery

Transaction A logs a pending `fs_operations` row and suppression tokens; transaction B performs the rename and marks it done. `recover_pending` settles leftovers at startup.

## Pattern: Replaceable worker behind the API (no direct DB access)

The worker never connects to PostgreSQL or the NAS. Model identity is negotiated on every claim via `use_ai_model`; offline worker degrades search to text only.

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

A scan (admin request, 6-hourly schedule, folder watcher or CLI) is a `scan_library` job. The Scanner skips files whose size and mtime are unchanged, hashes the rest with BLAKE3 through the read-only gateway, and applies results in chunks of 200 files: new asset, move, duplicate, or replaced content. It then queues `extract_metadata` and `make_previews`; metadata becomes claims, then rule tags are derived.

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

Finished previews enqueue `detect_faces` and `embed_image`. The enqueue notifies `mm_jobs`, the worker long poll wakes, claims the job, downloads the 1600 px preview, runs the ONNX model and posts the result. The server validates and stores it in the same transaction as `finish_job`, then queues `suggest_people` on the NAS runner. Every 6 hours `cluster_faces` groups unnamed faces.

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

`searchAssets` normalises the query, recognises people names, and otherwise asks `semantic_status`: not_ready, used, worker_offline, or enqueue `embed_text` and wait up to 3 s. Text matching always runs; vector search joins only when the query embedding exists. The response carries `semantic_status` so the app can say why meaning was not used.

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

`bulkSetTags` resolves the selection, opens an undoable change (`begin_change`), upserts tag rows while journal triggers record before and after images, publishes events via `pg_notify` in the same transaction, and returns a `change_id`. PostgreSQL delivers the notification to `listen()`, the Hub fans out to WebSocket subscribers, and clients refetch. `undoChange` makes the `changes_undo` trigger restore rows still as the change left them.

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

Designed flow: the desktop app uploads an externally edited image to `POST /assets/{id}/derived`; the server streams and hashes it, logs a pending `create_file` operation, writes and renames it, then registers the asset with `derived_from_id`. At this commit only the body limit and the recovery/registration half exist (`register_created`, `recover_pending`); the route itself and `Settings.output_root` are missing, so the call would get 404.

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
