# MediaManager database: a design tour

_Level: tour · Analysis 5 of `D:/proj/MediaManager` · Generated 2026-12-20T14:38:10+00:00_

## What the database is for

The database is the system's contract and its rule engine. Each migration adds one area: base helpers and accounts, the library (folders, assets, files), the job queue and file-operation log, date and place claims, tags and sets, people and AI, edit history, then later refinements (read errors, hidden originals, undo, the local output root, shared sets, the AI worker, group name suggestions). Backend code calls SQL functions rather than re-implementing rules: jobs go through enqueue_job/claim_jobs/finish_job, undoable edits through start_change, moves through lock_paths and fs_operations, AI models through use_ai_model. Triggers keep derived columns right (effective dates and places, revisions, batches, suppression tokens) and refuse writes that would overwrite a person's decision. Live updates leave the database through pg_notify on channels mm_events (to WebSocket clients) and mm_jobs (to wake job runners).

## Overview: the nine schema areas

The schema is split into nine areas, each added by one or more migrations. Foundation and library are the base; jobs and file operations drive background work; claims, organising, undo, people, AI and editing build the photo features on top.

**Goal and schema areas**

```mermaid
flowchart TD
  goal["MediaManager database"]
  foundation["Foundation: functions, accounts (0001)"]
  library["Library: folders, assets, files (0002)"]
  jobs["Job queue (0003)"]
  fileops["File operations log + file undo (0003, 0010, 0011)"]
  claims["Dates and places as claims (0004)"]
  organising["Tags, ratings, sets, views (0005)"]
  undo["Edit undo journal (0010)"]
  people["People and faces (0006, 0013, 0014)"]
  ai["AI results (0006, 0013)"]
  editing["Edit history, carry-forward (0007)"]
  migrations["Migration runner + SQL tests"]
  goal --> foundation & library & jobs & fileops & claims & organising & undo & people & ai & editing & migrations
  library --> foundation
  claims --> library
  organising --> library
  people --> library
  ai --> library
  fileops --> jobs
  fileops --> library
  undo --> organising
  undo --> claims
  editing --> library
```

## Context: how the parts connect, by protocol

Only the API process connects to PostgreSQL (asyncpg/SQL, with LISTEN/NOTIFY on mm_events and mm_jobs). The desktop app uses REST on port 8775 and a WebSocket for events; the AI worker uses worker HTTP routes with its own token and never touches the database; library sync and the job runner run inside the API process and read the NAS over SMB.

The only process that connects to PostgreSQL at run time. It serves the desktop app (REST and WebSocket) and the AI worker (worker HTTP routes) and hosts the background job runner.

The AI split: models run on the PC worker, which never touches the database; checking and storing results happens server side in one transaction with finish_job.

**Context: the database and the MediaManager parts it talks to**

```mermaid
flowchart LR
  desktop["Desktop app (Tauri 2, React)"]
  worker["AI worker on the PC (ONNX Runtime)"]
  subgraph apiProc["API process (FastAPI, Python)"]
    api["REST and WebSocket routes /api/v1"]
    runner["NAS job runner + core handlers"]
    sync["Library sync: scanner, metadata, moves, watcher"]
    aistore["AI result store and suggestions"]
  end
  db[("PostgreSQL 16 + pgvector (db/migrations)")]
  nas[("NAS photo library")]
  migr["Migration runner (backend/core/migrate.py)"]
  desktop -->|"REST HTTP, port 8775"| api
  api -->|"WebSocket events /api/v1/events"| desktop
  worker -->|"worker HTTP /api/v1/worker/*, bearer token"| api
  api -->|"SQL (SQLAlchemy + asyncpg)"| db
  runner -->|"SQL: claim_jobs, finish_job ..."| db
  sync -->|"SQL"| db
  aistore -->|"SQL + vector queries"| db
  db -->|"NOTIFY mm_events, mm_jobs"| api
  sync -->|"SMB file reads"| nas
  runner -->|"SMB reads of originals (previews)"| nas
  migr -->|"SQL scripts under advisory lock"| db
  runner --> sync
  runner --> aistore
```

## Data flow: who produces and who consumes each table group

Each table group has producers (backend modules or triggers) and consumers. This diagram shows which backend code writes and reads which area, and where triggers derive values inside the database.

**Who produces and who consumes each table group**

```mermaid
flowchart LR
  subgraph producers["Producers"]
    scanner["sync: Scanner"]
    meta["sync: extract_metadata"]
    rules["sync: derive_tags"]
    movesP["sync: moves and undo"]
    prev["core: make_previews"]
    apiW["api: edits, people, files, accounts"]
    aiW["ai: store and suggest (results from worker HTTP)"]
  end
  subgraph tables["Table groups"]
    lib[("folders, assets, asset_files, scan_*")]
    clm[("asset_dates, asset_locations")]
    org[("tags, asset_tags, sets, set_items, saved_views, user_asset_state")]
    fso[("fs_operations, fs_batches, suppression_tokens")]
    ppl[("faces, face_clusters, persons, face_rejections")]
    vec[("asset_embeddings, query_embeddings")]
    q[("jobs")]
    und[("audit_log, changes, journals")]
  end
  subgraph consumers["Consumers"]
    apiR["api: lists, filters, folders, search"]
    watcher["sync: watcher"]
    ws["Desktop app via REST and WebSocket"]
  end
  scanner --> lib
  meta --> clm
  clm -->|"triggers"| lib
  rules --> org
  movesP --> fso
  movesP --> lib
  prev --> lib
  apiW --> org
  apiW --> ppl
  apiW --> und
  apiW --> fso
  aiW --> ppl
  aiW --> vec
  scanner --> q
  apiW --> q
  aiW --> q
  lib --> apiR
  org --> apiR
  ppl --> apiR
  vec --> apiR
  fso --> watcher
  apiR --> ws
```

## Entity-relationship diagram: accounts, library, jobs and file operations

The core of the model: assets are content, asset_files are locations, folders form a tree, jobs and fs_operations carry background work.

**ER diagram: accounts, library, jobs and file operations**

```mermaid
erDiagram
  users ||--o{ sessions : "has"
  users ||--o{ workers : "created_by"
  users |o--o{ audit_log : "user_id"
  workers |o--o{ audit_log : "worker_id"
  folders |o--o{ folders : "parent"
  folders ||--o{ asset_files : "contains"
  assets ||--o{ asset_files : "located at"
  assets |o--o{ assets : "derived_from / replaces"
  folders |o--o{ scan_runs : "scope"
  scan_runs ||--o{ scan_issues : "found"
  scan_runs |o--o{ asset_files : "last_scan"
  job_types ||--o{ jobs : "typed by"
  assets |o--o{ jobs : "about"
  workers |o--o{ jobs : "leased by"
  jobs |o--o| fs_batches : "runs"
  fs_batches ||--o{ fs_operations : "groups"
  fs_batches |o--o{ fs_batches : "undoes"
  jobs |o--o{ fs_operations : "job_id"
  asset_files |o--o{ fs_operations : "moved file"
  fs_operations |o--o{ fs_operations : "undoes"
  fs_operations ||--o{ suppression_tokens : "creates"
  users ||--o{ fs_operations : "requested_by"
  assets {
    bytea content_hash UK
    bigint derived_from_id FK
    bigint replaces_id FK
    timestamp taken_at
    int revision
  }
  asset_files {
    text root
    text path_key
    text status
    bool in_originals
  }
  jobs {
    text dedupe_key
    text status
    uuid lease_token
  }
```

## Entity-relationship diagram: claims, organising, undo and edits

Date and place claims, tags, sets, saved views, the undo journal and edit history.

**ER diagram: claims, organising, undo and edits**

```mermaid
erDiagram
  assets ||--o{ asset_dates : "date claims"
  assets ||--o{ asset_locations : "location claims"
  places |o--o{ asset_locations : "place"
  places |o--o{ assets : "effective place"
  places |o--o{ places : "parent"
  audit_log |o--o{ asset_locations : "batch_id"
  tags ||--o{ asset_tags : "tag"
  assets ||--o{ asset_tags : "tagged"
  ai_models |o--o{ asset_tags : "model"
  users ||--o{ user_asset_state : "rates"
  assets ||--o{ user_asset_state : "rated"
  users ||--o{ sets : "owner"
  sets ||--o{ set_items : "contains"
  assets ||--o{ set_items : "member"
  assets |o--o{ sets : "cover"
  users ||--o{ saved_views : "owner"
  audit_log ||--o| changes : "same id"
  changes ||--o{ asset_tag_changes : "journal"
  changes ||--o{ set_item_changes : "journal"
  assets ||--o{ photo_edit_history : "versions"
  asset_dates {
    text source
    text status
    text precision
    bigint decided_by
  }
  asset_locations {
    text source
    text status
    jsonb evidence
    bigint decided_by
  }
```

## Entity-relationship diagram: people, faces and AI results

Persons, face clusters, faces and the AI embedding, description and question tables.

**ER diagram: people, faces and AI results**

```mermaid
erDiagram
  assets ||--o{ faces : "shows"
  ai_models ||--o{ faces : "detected by"
  face_clusters |o--o{ faces : "groups"
  persons |o--o{ faces : "named as"
  faces ||--o{ face_rejections : "refused"
  persons ||--o{ face_rejections : "refused"
  persons |o--o{ persons : "merged_into"
  faces |o--o| persons : "cover_face"
  faces |o--o{ face_clusters : "match_face"
  ai_models ||--o{ face_clusters : "model"
  assets ||--o{ asset_embeddings : "vector"
  ai_models ||--o{ asset_embeddings : "model"
  ai_models ||--o{ query_embeddings : "model"
  assets ||--o{ asset_descriptions : "described"
  ai_models |o--o{ asset_descriptions : "model"
  assets ||--o{ ai_questions : "about"
  faces |o--o{ ai_questions : "about face"
  ai_questions |o--o{ ai_facts : "answered as"
  persons |o--o{ ai_facts : "about"
  places |o--o{ ai_facts : "about"
  faces {
    vector embedding "512 dims"
    text person_status
    bigint cluster_id FK
    bigint decided_by
  }
  asset_embeddings {
    vector embedding "768 dims"
  }
```

## Foundation: shared functions and accounts (0001)

The base layer every other migration builds on: Unicode-safe key functions, the revision and decision-guard trigger functions, and the account tables. API code in backend/api/accounts.py and guard.py writes users and sessions; backend/api/workers.py manages workers and, through use_ai_model, ai_models; backend/api/common.py writes audit_log.

## Library: folders, assets and files (0002, 0008, 0009, 0011)

The core of the model: a photo (asset) is its content, and it may have several files (asset_files) in folders. backend/sync/scanner.py fills these tables from the NAS over SMB and from the local output root; backend/sync/moves.py updates asset_files after moves; the API reads them for every list, filter and folder view (folder_children in backend/api/files.py).

## Job queue (0003, 0010, 0014)

A durable work queue inside PostgreSQL, used by two kinds of runners: the NAS job runner inside the API process (backend/core/runner.py through backend/core/jobs.py) and the AI worker (through the API routes in backend/api/workers.py, never directly). Enqueueing happens in the same transaction as the change that causes the job.

## File operations log and file undo (0003, 0010, 0011)

The crash-safe protocol behind moving, renaming and creating files. backend/api/files.py creates batches and requests; backend/sync/moves.py runs transaction A (lock, insert pending operation) and transaction B (rename on disk, update asset_files, mark done) and recovers pending rows at startup; backend/sync/undo.py runs undo_file_batch; backend/sync/watcher.py reads suppression_tokens.

## Dates and places as claims (0004, 0008)

Dates and places are not single columns but claims from several sources. backend/sync/metadata.py writes the automatic claims (EXIF, XMP, file and folder names, GPS); backend/api/changes.py writes human bulk locations; the API reads the effective values on assets. Places are read by the API (filters, search, nearest place) but no importer exists in backend/ yet.

## Organising: tags, ratings, sets, saved views (0005, 0012)

Everything people do to organise photos. Rule tags are kept by backend/sync/tags.py (derive_tags touches only rule rows with decided_by NULL); human tags, sets and views are written by backend/api/tags.py and sets.py, inside start_change so they can be undone; filters in backend/api/filters.py read them.

## Edit undo journal (0010)

Server-side support for Ctrl+Z on edits. backend/api/common.py begin_change writes the audit row, calls start_change and uses a savepoint so an edit that changed nothing leaves no trace; backend/api/changes.py undo_change runs the UPDATE. core/runner.py clean_history deletes changes older than 30 days.

## People and faces (0006, 0013, 0014)

Face results come from the AI worker through the API (backend/ai/store.py: store_detect_faces, store_clusters); suggestions are computed on the server by backend/ai/suggest.py (suggest_people) and the SQL function suggest_face_clusters (suggest_groups job); people's decisions come from backend/api/people.py.

## AI results: embeddings, descriptions, questions, facts (0006, 0013)

Storage for what the local AI models produce and for the AI features planned next. Search by meaning reads asset_embeddings and query_embeddings (backend/api/search.py). Every AI row references ai_models, so results of different model versions never mix.

## Edit history and carry-forward (0007)

Non-destructive edits and the rule that people's work survives when an outside program overwrites a photo. The edit history is read by the API (backend/api/assets.py, filters.py) but not yet written: the built-in editor is not built.

## Migration runner and SQL tests

How the schema is shipped and verified: forward-only numbered files, never edited after release, applied at server start/installation by the runner, and verified by the SQL tests in db/migrations/tests.

## Pattern: Forward-only versioned migrations with checksums

Schema evolution as an append-only list of scripts; the runner verifies history before applying anything.

## Pattern: Competing claims with trigger-derived effective values

Keep every source's opinion; derive the shown value in the database so all writers agree.

## Pattern: Human decisions are protected (guard triggers)

A database-level rule that automatic processes can never overwrite or delete what a person decided.

## Pattern: Transactional job queue with leases (SKIP LOCKED + LISTEN/NOTIFY)

PostgreSQL as the message broker: no extra infrastructure and exactly-once storing of results.

## Pattern: Write-ahead log for filesystem operations

Makes non-transactional file renames on an SMB share recoverable and consistent with the database.

## Pattern: Optimistic concurrency with revision columns

Lets several family members edit at once without locks held across requests.

## Pattern: Trigger-based change journal (memento) for undo

Undo that is exact, safe against later edits, and needs no per-feature undo code.

## Pattern: Content addressing and generated keys

Identity by content and normalised keys, computed by the database.

## Pattern: Vector similarity search with partial HNSW indexes

Nearest-neighbour search inside PostgreSQL, no separate vector store.

## Data flow: Library scan and import

How files on the NAS become rows in the database.

**Data flow: scan, metadata and derived tags**

```mermaid
sequenceDiagram
  participant W as Watcher or schedule
  participant DB as PostgreSQL
  participant R as NAS job runner
  participant S as Scanner (sync)
  participant N as NAS (SMB)
  participant H as Event hub
  W->>DB: enqueue_job scan_library (NOTIFY mm_jobs nas)
  DB-->>R: notification wakes the runner
  R->>DB: claim_jobs nas
  R->>S: run scan_library handler
  S->>N: list folders, stat and hash files
  S->>DB: upsert folders, assets, asset_files, scan_issues
  S->>DB: carry_forward_user_data for replaced content
  S->>DB: enqueue extract_metadata and make_previews per new asset
  S->>DB: finish_job and scan_runs totals, NOTIFY mm_events scan.changed
  R->>DB: claim extract_metadata
  R->>N: read EXIF and XMP
  R->>DB: upsert asset_dates and asset_locations claims
  DB->>DB: apply_asset_date and apply_asset_location update assets
  R->>DB: enqueue derive_tags, then rule rows in asset_tags
  DB-->>H: NOTIFY mm_events asset.changed
  H-->>H: push to WebSocket clients
```

## Data flow: Job life cycle

The common path of every background job, NAS or worker.

**Data flow: job life cycle**

```mermaid
sequenceDiagram
  participant C as Change transaction (API or sync)
  participant DB as jobs table and queue functions
  participant L as LISTEN connection
  participant R as Runner (NAS) or API claim route (worker)
  C->>DB: enqueue_job(type, dedupe_key) in the same transaction
  DB-->>L: NOTIFY mm_jobs executor name
  L-->>R: wake
  R->>DB: claim_jobs(executor, types, limit) with SKIP LOCKED
  DB-->>R: leased jobs with lease_token
  loop while working
    R->>DB: heartbeat_job(id, token, progress)
  end
  alt success
    R->>DB: finish_job(id, token) plus results in one transaction
  else error
    R->>DB: fail_job(id, token, code, retry or release)
  end
  Note over DB: expired leases are requeued by the next claim_jobs
```

## Data flow: AI worker round trip

How face and embedding results reach the database without the worker connecting to it.

**Data flow: AI worker results**

```mermaid
sequenceDiagram
  participant WK as AI worker (PC)
  participant API as API worker routes
  participant DB as PostgreSQL
  WK->>API: POST /api/v1/worker/jobs/claim (types, models)
  API->>DB: use_ai_model per kind
  API->>DB: claim_jobs worker, update workers.last_seen_at
  API-->>WK: jobs with lease tokens
  WK->>API: GET /api/v1/worker/assets/id/image
  API-->>WK: stored 1600 px preview
  WK->>WK: detect faces or embed image
  WK->>API: POST /api/v1/worker/jobs/id/complete
  API->>DB: finish_job and store_detect_faces or store_embed_image in one transaction
  API->>DB: enqueue suggest_people, NOTIFY mm_events asset.changed
  Note over DB: NAS runner later runs suggest_people and suggest_groups vector queries
```

## Data flow: Moving files with undo

Crash-safe file moves and their undo.

**Data flow: moving files and undoing a batch**

```mermaid
sequenceDiagram
  participant App as Desktop app
  participant API as API files routes
  participant DB as PostgreSQL
  participant Mv as sync moves (job handler)
  participant N as NAS (SMB)
  participant Wt as Watcher
  App->>API: POST moveFiles
  API->>DB: fs_batches row and enqueue move_files
  Mv->>DB: transaction A: lock_paths, pending fs_operations
  DB->>DB: trigger inserts suppression_tokens
  Wt->>DB: reads tokens and ignores these paths
  Mv->>N: rename without replacing, then sidecar
  Mv->>DB: transaction B: update asset_files, mark done
  App->>API: POST undoFileBatch
  API->>DB: undo batch and enqueue undo_file_batch
  Mv->>DB: reverse operations with undoes_id, checked by fs_operations_batch
```

## Data flow: Undoable edits

Server-side undo of edits.

**Data flow: undoable edit**

```mermaid
sequenceDiagram
  participant App as Desktop app
  participant API as API (tags, sets, changes)
  participant DB as PostgreSQL
  App->>API: bulkSetTags
  API->>DB: SAVEPOINT, INSERT audit_log, start_change
  API->>DB: change asset_tags rows
  DB->>DB: asset_tags_journal stores before and after
  API-->>App: change_id
  App->>API: undoChange(change_id)
  API->>DB: UPDATE changes SET undone_at
  DB->>DB: undo_change restores rows still as the change left them
  API-->>App: undo_matched and undo_changed
```

## Data flow: Search by text and meaning

How search reads the AI tables.

**Data flow: search by meaning**

```mermaid
sequenceDiagram
  participant App as Desktop app
  participant API as searchAssets
  participant DB as PostgreSQL
  participant WK as AI worker
  App->>API: POST search query
  API->>DB: text matches on mm_search_key trigram indexes
  API->>DB: look up query_embeddings for the active model
  alt missing and worker seen in 60 s
    API->>DB: enqueue embed_text
    WK->>API: claim and complete embed_text
    API->>DB: upsert query_embeddings
    API->>DB: poll every 100 ms, up to 3 s
  end
  API->>DB: nearest asset_embeddings by halfvec 768 cosine
  API-->>App: results with semantic_status
```

## Data flow: from claims to the effective date and place

Dates and places are not single columns but claims from several sources. backend/sync/metadata.py writes the automatic claims (EXIF, XMP, file and folder names, GPS); backend/api/changes.py writes human bulk locations; the API reads the effective values on assets. Places are read by the API (filters, search, nearest place) but no importer exists in backend/ yet.

**Data flow: from claims to the effective date and place**

```mermaid
flowchart LR
  exif["EXIF / XMP in the file"] --> meta["extract_metadata (sync)"]
  names["File and folder names"] --> meta
  meta -->|"auto claims"| dates[("asset_dates")]
  meta -->|"GPS claims"| locs[("asset_locations")]
  human["Person in the app"] -->|"confirmed claims via API"| dates
  human -->|"bulkSetLocation"| locs
  dates -->|"apply_asset_date trigger"| assets[("assets effective columns")]
  locs -->|"apply_asset_location trigger"| assets
  places[("places")] -->|"coordinates for place-only claims"| assets
  assets -->|"enqueue derive_tags"| tagsN["season and time-of-day tags"]
  assets --> apiR["API timeline, filters"]
```

## Migration order and what each file adds

How the schema is shipped and verified: forward-only numbered files, never edited after release, applied at server start/installation by the runner, and verified by the SQL tests in db/migrations/tests.

**Migration order and what each file adds**

```mermaid
flowchart TD
  m1["0001 base: extensions, key functions, guards, users, sessions, workers, ai_models, app_settings, audit_log"]
  m2["0002 library: scan_runs, scan_issues, folders, assets, asset_files"]
  m3["0003 jobs and file operations: job_types, jobs, queue functions, lock_paths, fs_operations, suppression_tokens"]
  m4["0004 dates and places: places, asset_dates, asset_locations, apply triggers"]
  m5["0005 organising: tags, asset_tags, user_asset_state, sets, set_items, saved_views"]
  m6["0006 people and AI: persons, faces, face_clusters, face_rejections, embeddings, descriptions, questions, facts, merge_persons"]
  m7["0007 editing: photo_edit_history, carry_forward_user_data"]
  m8["0008 read_error, evidence shape check, error codes"]
  m9["0009 hidden originals (in_originals), folder_children"]
  m10["0010 undo: fs_batches, changes, journals, undo triggers, soft delete"]
  m11["0011 local output root: asset_files.root, fs_operations roots"]
  m12["0012 no private sets: drop sets.visibility"]
  m13["0013 AI worker: use_ai_model, faces_undecided_hnsw, faces_revision"]
  m14["0014 group suggestions: match_face_id, suggest_face_clusters, suggest_groups"]
  m1 --> m2 --> m3 --> m4 --> m5 --> m6 --> m7 --> m8 --> m9 --> m10 --> m11 --> m12 --> m13 --> m14
```

## Scenario: a family member tags 200 photos and then regrets it

The user selects photos in the desktop app and applies a tag. The API calls begin_change, which writes an audit row and start_change, then updates asset_tags. Triggers journal each row. Pressing Ctrl+Z calls undoChange, which updates changes.undone_at; the undo trigger restores only rows still equal to the journalled after-image, so later edits by others are not lost.

## UX example: a face suggestion that is never overwritten

The user names a person for a group of faces. The faces become confirmed and the decision is stamped. Later AI clustering runs cannot change it, because protect_human_decision rejects automatic writes. Rejecting a suggestion stores a face_rejections row so the same pair is not suggested again.

## UX example: searching by meaning

The user types a phrase in the search box. Text matching uses trigram indexes on normalised keys, so Hebrew points and case do not matter. If the phrase has no cached embedding and the AI worker is online, an embed_text job is queued and the API waits up to 3 seconds; results then come from nearest-neighbour search with a 0.10 cut-off. The desktop receives events over WebSocket as hints to refetch.

## UX example: moving a folder and undoing it

The user moves files in the app. A batch is created and a move_files job runs per file with pending log rows; the watcher ignores the resulting changes through suppression tokens. If the user undoes the batch, an undo_file_batch job runs the exact reverse operations.

## Performance characteristics

| Area | Mechanism |
|---|---|
| Vector search | HNSW indexes on halfvec casts (512 dims faces, 768 dims embeddings), partial predicates, hnsw.iterative_scan = relaxed_order |
| Job claims | FOR UPDATE SKIP LOCKED, up to p_limit jobs of one type; tested with two concurrent sessions |
| Wake-ups | pg_notify mm_jobs avoids polling; polling remains a fallback |
| Failure back-off | 30 s * 2^(attempts-1), capped at 1 hour |
| Suggestions | suggest_groups debounced by 20 s |
| Rescans | byte_size and mtime_ns skip hashing unchanged files |
| Folder rename | one UPDATE, cascaded by composite foreign keys |
| Clean-up | batches 90 days, changes 30 days, query_embeddings kept to 5,000 |
| Host sizing | suggested for a 4 GB NAS: shared_buffers 256MB, work_mem 16MB, max_connections 20, jit off |

## Summary and known gaps

Together the parts make the database the contract and rule engine: content-addressed assets, claims with derived values, protected human decisions, a leased job queue, a write-ahead file log, an undo journal and vector indexes. Known gaps: asset_descriptions, ai_questions, ai_facts, photo_edit_history and places have no writer in backend/ yet, and job types write_xmp, suggest_places, describe_image and answer_question have no handler.
