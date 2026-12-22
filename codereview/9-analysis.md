# MediaManager database: code analysis

_Level: analysis · Analysis 5 of `D:/proj/MediaManager` · Generated 2026-12-20T14:38:11+00:00_

## What the database is for

The folder db/migrations holds the whole database contract of MediaManager, a self-hosted family photo manager (README.md). It is 14 forward-only SQL migrations (0001_base .. 0014_group_suggestions, 1,730 lines) and an SQL test suite (11 test files with 237 assertions through pg_temp.ok/pg_temp.fails, a helpers.sql and run.sh, which applies every migration to a fresh database, runs the tests and finishes with a two-session concurrent claim_jobs test). The schema has 38 tables (plus schema_migrations, created by the runner) in nine areas (docs/architecture.md 'Tables'): accounts, library, sync/file operations, jobs, dates and places, organising and undo, people, AI, editing. Much of the business logic sits in the database itself: 34 distinct SQL or PL/pgSQL functions (36 CREATE FUNCTION statements, two replaced later) and 34 CREATE TRIGGER statements enforce the invariants listed in docs/architecture.md ('Invariants and where they are enforced'), namely content-addressed assets (BLAKE3 content_hash, immutable), case- and Unicode-insensitive path keys as generated columns, folder renames cascading through composite foreign keys, 'people win over AI and rules' (protect_human_decision triggers), effective date/location derived from competing claims, a PostgreSQL job queue with leases (enqueue_job/claim_jobs/heartbeat_job/finish_job/fail_job), a write-ahead log of filesystem operations with watcher suppression tokens, a row journal for undo, and pgvector HNSW indexes on halfvec casts for faces (512 dims) and image/text embeddings (768 dims). Writers and readers: the migration runner (backend/core/migrate.py) applies files under a fixed advisory lock with SHA-256 checksums; the API process (backend/api, backend/core) and the library sync code (backend/sync) and the AI result store (backend/ai/store.py, suggest.py) talk SQL to it; the AI worker never connects to PostgreSQL and the desktop app only uses the REST API and WebSocket. Gaps found: several tables exist ahead of their code (asset_descriptions, ai_questions, ai_facts, photo_edit_history, places have no writer in backend/), and the job types write_xmp, suggest_places, describe_image and answer_question have no registered handler yet.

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

FastAPI app (backend/api/app.py create_app) on port 8775 under /api/v1, using an SQLAlchemy async engine over asyncpg (backend/core/db.py make_engine). Its lifespan recovers pending file operations, opens one LISTEN connection for channels mm_events (backend/core/events.py Hub fans out to WebSocket subscribers) and mm_jobs (wakes the NAS runner and long-polling worker claims through backend/core/wake.py), and starts the NAS job runner, the library watcher and the scan schedule in the same process. Writes go through SQL functions where they exist.

The worker (backend/ai/worker, ONNX Runtime on the PC CPU) only calls the API over HTTP with its own token (backend/ai/worker/api.py, default http://127.0.0.1:8775, prefix /api/v1): claimJobs, heartbeatJob, failJob, completeJob, getWorkerImage, getFaceEmbeddings. It runs embed_text, detect_faces, embed_image and cluster_faces. The server-side store (backend/ai/store.py) and suggestion code (backend/ai/suggest.py, NAS handlers suggest_people and suggest_groups) run in the API process and write faces, face_clusters, asset_embeddings, query_embeddings.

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

0001_base.sql checks that the server encoding is UTF8, creates the vector and pg_trgm extensions and the shared functions: mm_path_key (lower(normalize(NFC)) with ICU collation, the lookup key for paths), mm_search_key (NFKC, strips Hebrew points and bidi marks, maqaf to space, for human text), mm_join_path, mm_valid_name, bump_revision (optimistic concurrency), forbid_change (append-only tables) and protect_human_decision (generic guard driven by trigger arguments). Tables: users (argon2id hashes, partial unique index users_single_admin: at most one active admin; users are disabled, never deleted), sessions (only the SHA-256 of a 32-byte token), workers (revocable AI worker tokens, job_types offered last), ai_models (one row per kind/provider/name/version; ai_models_one_active), app_settings (single row, id boolean CHECK (id); gemini flag; no backend writer found, read by core/status.py) and audit_log (append-only by trigger; its id doubles as the batch id of bulk changes and as changes.id).

## Library: folders, assets and files (0002, 0008, 0009, 0011)

Separates content from location. assets holds one row per distinct content (unique BLAKE3 content_hash, immutable by trigger assets_guard), with EXIF fields, derived_from_id ('made from', loop-checked by a recursive CTE) and replaces_id ('took the place of', insert-only). The effective date/location columns of assets are written only by triggers from the claims tables (0004). asset_files holds locations: folder_id + folder_path (copy of folders.relative_path kept by a composite FK ON UPDATE CASCADE), file_name, generated relative_path and path_key, byte_size and mtime_ns (skip hashing unchanged files), status present/missing. folders is a self-referencing tree with generated relative_path/path_key and the same cascading composite FK, so a folder rename is one UPDATE. scan_runs (one running at a time: unique index on (true) WHERE running) and scan_issues record scans. Later: 0008 adds assets.read_error; 0009 adds generated in_originals columns (hidden '[Originals]' folders) and folder_children(); 0011 adds asset_files.root ('library' NAS vs 'local' output root), unique (root, path_key), and per-root folder totals.

## Job queue (0003, 0010, 0014)

job_types (executor 'nas' or 'worker', priority, max_attempts, lease_seconds; 17 types after 0014: 15 in 0003, undo_file_batch in 0010, suggest_groups in 0014; suggest_people priority raised to 55 in 0014) and jobs (dedupe_key with unique partial index jobs_one_live over queued/running, lease_token uuid, lease_expires_at, attempts, rerun, progress jsonb). Functions: enqueue_job (upsert on the live key; if running, sets rerun so the job runs once more; pg_notify 'mm_jobs' with the executor name), claim_jobs (requeues expired leases, picks the highest-priority job type available to the executor and leases up to p_limit jobs of that single type with FOR UPDATE SKIP LOCKED), heartbeat_job (extends lease; NULL means lease lost), finish_job (call first or last in the result transaction; returns finished, already_finished or lease_lost), fail_job (exponential back-off 30 s * 2^(attempts-1) capped at 1 h; p_release gives the job back without using an attempt). queue_group_suggestions (0014) debounces suggest_groups by 20 s.

## File operations log and file undo (0003, 0010, 0011)

fs_operations is a write-ahead log for filesystem changes: committed 'pending' before the disk is touched, then 'done' (in the transaction that updates asset_files) or 'failed' with an error_code from a fixed list (0008, extended in 0010). Operations: move_file, create_file, create_folder, delete_folder (0010, only as an undo). Partial unique indexes allow one pending operation per file and per destination (per root after 0011). Trigger fs_operations_tokens inserts suppression_tokens (10 minutes, shortened to 30 s on finish) so the watcher ignores the app's own changes; since 0011 only library paths get tokens. lock_paths takes transaction advisory locks on hashed path keys in sorted order to avoid deadlocks. fs_batches (0010) groups operations per request; trigger fs_operations_batch fills batch_id from job_id and checks that an undo operation is the exact reverse of a done operation of the batch being undone; fs_operations_undone_once allows one reversal. 0011 adds source_root/dest_root with checks that only create_file may touch the local root, and trigger fs_operations_file_root.

## Dates and places as claims (0004, 0008)

places (GeoNames countries/regions/cities or custom places, Hebrew name, generated trigram search_key, places_nearest partial (lat, lon) index for bounding-box lookups; no PostGIS). asset_dates and asset_locations hold competing claims per photo with source (exif, xmp, file_name, folder, human / exif_gps, xmp, nearby_photos, folder_name, human) and status (auto, suggested, confirmed, rejected, retracted). AFTER triggers apply_asset_date and apply_asset_location pick the winner (latest confirmed human entry first, then source order) and write the effective columns of assets, bumping assets.revision; places_moved moves photos located only by a place; assets_effective_readonly refuses direct writes (pg_trigger_depth() = 0). Suggestions never take effect. Check constraints tie source to status; 0008 adds a strict jsonb shape check on asset_locations.evidence. asset_locations.batch_id points to audit_log for bulk-location undo.

## Organising: tags, ratings, sets, saved views (0005, 0012)

tags (one namespace; unique generated search_key via mm_search_key; kind general/object/scene/season/time_of_day/event). asset_tags has one row per (asset, tag) so a rejection cannot be bypassed: source rule/metadata/ai/human, status auto/confirmed/rejected, model_id required for ai; protected by asset_tags_protect. user_asset_state: per-user rating and favourite. sets/set_items (position ordering) and saved_views (filter jsonb = AssetFilter of openapi.yaml, sort). 0010 adds soft delete (deleted_at/deleted_by) on sets and saved_views; 0012 drops sets.visibility, so every set is shared and owner_id only records the creator.

## Edit undo journal (0010)

changes has one row per undoable edit; its id is the audit_log id. start_change(audit_id, kind, entity_id) inserts it and sets the transaction-local GUC mm.change_id. AFTER triggers asset_tags_journal and set_items_journal (depth 0 only, and only while mm.change_id is set) call journal_row, which stores the whole row before and after as jsonb in asset_tag_changes / set_item_changes, keeping the first before and last after. Undo is an UPDATE of changes.undone_at; the BEFORE trigger undo_change restores rows only when they still equal the journalled 'after' (jsonb_populate_record), counts undo_matched and undo_changed, handles bulk_location by retracting human rows and restoring rejected GPS rows with the batch_id, and set/saved-view deletes by clearing deleted_at. Because it runs inside a trigger (depth > 0), the *_protect triggers allow restoring a human decision as it was.

## People and faces (0006, 0013, 0014)

persons (names not unique; merged_into_id pointer), faces (box as fractions, detection_score, vector(512) embedding, cluster_id, person_id, person_status none/suggested/confirmed/ignored/not_a_face, match_score, decided_by/at, revision), face_clusters (groups of unnamed faces, replaced each clustering run; 0014 adds match_face_id/match_score), and face_rejections ('this is not that person'). Triggers: faces_protect (protect_human_decision), faces_keep_rejections, faces_check_person (no merged persons, no re-suggesting a rejected pair, confirmation clears the rejection), faces_revision (0013 restricts it to columns other than cluster_id, so regrouping does not cause revision conflicts). HNSW indexes on embedding::halfvec(512): faces_confirmed_hnsw (person_status = 'confirmed') and faces_undecided_hnsw (decided_by IS NULL); queries must use the same expression and predicate. merge_persons moves faces, facts and rejections. suggest_face_clusters compares each group's mean undecided embedding with the nearest confirmed face, barring persons refused for a quarter or more of the group.

## AI results: embeddings, descriptions, questions, facts (0006, 0013)

asset_embeddings (asset, model) vector(768) with HNSW on halfvec(768) cosine; query_embeddings caches embedded search text by (model, query_key = mm_search_key(query)) with last_used_at; asset_descriptions (one human description per photo, one per AI model and language; trigram search index); ai_questions (origin ai/user, dedupe_key so dismissed questions are not asked again) and ai_facts (only from people; confirmed_by required). use_ai_model (0013) serialises per kind with an advisory lock, returns the active model id, creates/activates a new model only while the active one has no stored results, and returns NULL otherwise (the API turns this into 409 model_mismatch). Writers found: embeddings by backend/ai/store.py; query_embeddings also touched by backend/api/search.py and cleaned by core/ai_schedule.py. asset_descriptions, ai_questions and ai_facts have no writer in backend/ (captions and questions are 'not built yet', README.md).

## Edit history and carry-forward (0007)

photo_edit_history is append-only (forbid_change at depth 0); version must be exactly current + 1 (trigger photo_edit_next_version raises unique_violation, which the API maps to 409). carry_forward_user_data(p_from, p_to) copies human tag decisions, confirmed dates, confirmed/rejected locations, human descriptions, ratings/favourites and set memberships from an old asset to the asset whose content replaced it; faces and edits are not copied (a crop moves the boxes). Called by backend/sync/scanner.py when a known path gets new content.

## Migration runner and SQL tests

backend/core/migrate.py: takes pg_advisory_lock(7243001), creates schema_migrations(version, sha256, applied_at), stops if an applied file is missing, its SHA-256 (after CRLF to LF) changed, or a new file sorts before an applied one, then runs each new file as one raw asyncpg script plus its schema_migrations row in one transaction (files contain no BEGIN/COMMIT). tests/run.sh (for a throwaway pgvector/pgvector:pg16 container, docs/architecture.md 'Verifying') recreates mm_migration_test, applies every migration with psql -1, runs tests/[0-9]*.sql (each includes helpers.sql, wraps work in BEGIN ... DO block, asserting with pg_temp.ok and pg_temp.fails(sql, sqlstate)), then checks that two concurrent claim_jobs sessions get different jobs without waiting. Test count: 11 files, 237 assertions.

## Context: API process (backend/api, backend/core)

FastAPI app (backend/api/app.py create_app) on port 8775 under /api/v1, using an SQLAlchemy async engine over asyncpg (backend/core/db.py make_engine). Its lifespan recovers pending file operations, opens one LISTEN connection for channels mm_events (backend/core/events.py Hub fans out to WebSocket subscribers) and mm_jobs (wakes the NAS runner and long-polling worker claims through backend/core/wake.py), and starts the NAS job runner, the library watcher and the scan schedule in the same process. Writes go through SQL functions where they exist.

## Context: library sync (backend/sync)

Job handlers registered in backend/sync/handlers.py: scan_library, extract_metadata, derive_tags, move_files, undo_file_batch; plus the watcher (backend/sync/watcher.py) that queues folder scans. Reads the NAS library through MM_LIBRARY_ROOT (an SMB share, read-only while library_writable is false) and the local output root. Writes folders, assets, asset_files, scan_runs, scan_issues, asset_dates, asset_locations, tags/asset_tags (rule rows), fs_operations.

## Context: NAS job runner and core handlers (backend/core)

backend/core/runner.py JobRunner claims NAS jobs with claim_jobs('nas', ...), skipping write job types while library_writable is false, heartbeats a third of the lease, and runs daily clean-up (clean_history: fs_batches > 90 days, changes > 30 days, soft-deleted sets/views > 30 days; query_embeddings beyond 5,000). backend/core/handlers.py make_previews writes previews and assets.previews_at/read_error. backend/core/ai_schedule.py queues cluster_faces every 6 hours when new undecided faces exist.

## Context: AI worker and AI result store (backend/ai)

The worker (backend/ai/worker, ONNX Runtime on the PC CPU) only calls the API over HTTP with its own token (backend/ai/worker/api.py, default http://127.0.0.1:8775, prefix /api/v1): claimJobs, heartbeatJob, failJob, completeJob, getWorkerImage, getFaceEmbeddings. It runs embed_text, detect_faces, embed_image and cluster_faces. The server-side store (backend/ai/store.py) and suggestion code (backend/ai/suggest.py, NAS handlers suggest_people and suggest_groups) run in the API process and write faces, face_clusters, asset_embeddings, query_embeddings.

## Context: desktop app (frontend)

Tauri 2 + React 19 app (README.md). Talks REST through frontend/src/api/transport.ts (fetch) to /api/v1 and receives live events through a WebSocket in frontend/src/state/events.ts (GET /api/v1/events, first message EventAuth with the session token, docs/events.md). Events are hints to refetch, never data.

## Pattern: Forward-only versioned migrations with checksums

Numbered files NNNN_name.sql, applied in name order, never edited after release (checksum after CRLF->LF), no BEGIN/COMMIT inside (runner wraps each in one transaction), advisory lock against concurrent starts, refusal if a new file sorts before an applied one. Corrections are new files (e.g. 0011 replaces fs_operations_tokens and folder_children; 0012 drops sets.visibility).

## Pattern: Competing claims with trigger-derived effective values

Date and location facts are stored as rows from several sources with a status; AFTER triggers pick a winner by a fixed order and denormalise it into assets; a BEFORE trigger forbids direct writes to those columns at depth 0. Same idea for tags (one row per asset/tag with source and status).

## Pattern: Human decisions are protected (guard triggers)

decided_by/decided_at columns plus protect_human_decision triggers with column lists; a writer can change a decided row only by stamping a new decided_at (a new human decision). Machine writers must restrict themselves to decided_by IS NULL; the trigger is the safety net. Rejections are kept as rows (asset_tags rejected, asset_locations rejected, face_rejections, ai_questions.dedupe_key) so they never return.

## Pattern: Transactional job queue with leases (SKIP LOCKED + LISTEN/NOTIFY)

Jobs are rows; enqueue happens in the same transaction as the cause; dedupe key with partial unique index; leases with uuid tokens, heartbeats and expiry requeue; claims use FOR UPDATE SKIP LOCKED; finish_job checks the token in the transaction that stores results (late workers cannot overwrite newer work); pg_notify('mm_jobs') wakes runners, with polling as a fallback.

## Pattern: Write-ahead log for filesystem operations

fs_operations rows are committed pending before the disk changes and completed in the transaction that updates asset_files; recovery at start-up decides from the disk state; suppression tokens hide the app's own changes from the watcher; advisory path locks in sorted order prevent deadlocks.

## Pattern: Optimistic concurrency with revision columns

bump_revision trigger; API updates use WHERE id = ? AND revision = ? and answer 409 on mismatch; 0013 narrows the faces trigger so regrouping does not bump revisions.

## Pattern: Trigger-based change journal (memento) for undo

start_change sets a transaction-local id; row triggers store before/after images; undo restores only rows still equal to the 'after' image; file operations are undone by inverse operations in an undo batch; soft delete for sets and saved views.

## Pattern: Content addressing and generated keys

Assets keyed by BLAKE3 hash; locations separated into asset_files; generated path_key/search_key columns with unique indexes give case- and Unicode-insensitive identity while storing names untouched; composite foreign keys with ON UPDATE CASCADE propagate folder renames.

## Pattern: Vector similarity search with partial HNSW indexes

pgvector columns stored as vector(512/768), indexed as halfvec casts (half the index size) with cosine ops and partial predicates (confirmed / undecided faces); queries must repeat the exact expression and predicate and set hnsw.iterative_scan = relaxed_order. Model identity via ai_models and use_ai_model so vectors of different models never mix.

## Data flow: Library scan and import

Trigger: scheduled scan (every 6 h), startScan (creates scan_runs), or the watcher (folder:<key>). scan_library job -> Scanner reads SMB, upserts folders/assets/asset_files, carry_forward_user_data on replaced content, scan_issues, then enqueues extract_metadata and make_previews per new asset; metadata writes claims, triggers update assets, which triggers derive_tags; events scan.changed / asset.changed via mm_events.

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

enqueue_job (+ NOTIFY mm_jobs) -> claim_jobs (lease) -> heartbeat_job -> finish_job in the result transaction, or fail_job with back-off; expired leases are requeued at the next claim.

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

Worker POST /worker/jobs/claim -> API use_ai_model per kind + claim_jobs('worker') -> GET image -> POST complete -> finish_job + store_* in one transaction -> suggestions queued (suggest_people, queue_group_suggestions).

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

moveFiles -> fs_batches + move_files job -> per file: lock_paths, pending fs_operations + tokens, SMB rename, asset_files update and done; undoFileBatch -> undo batch -> reverse operations with undoes_id.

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

bulkSetTags/changeSetItems/bulkSetLocation/delete -> begin_change (audit_log, start_change) -> row changes journalled -> undoChange -> UPDATE changes -> undo_change trigger restores rows.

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

searchAssets -> text matches via mm_search_key trigram indexes -> query_embeddings lookup -> if missing and worker online, embed_text job, poll up to 3 s -> asset_embeddings nearest neighbours with a 0.10 cut-off.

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

places (GeoNames countries/regions/cities or custom places, Hebrew name, generated trigram search_key, places_nearest partial (lat, lon) index for bounding-box lookups; no PostGIS). asset_dates and asset_locations hold competing claims per photo with source (exif, xmp, file_name, folder, human / exif_gps, xmp, nearby_photos, folder_name, human) and status (auto, suggested, confirmed, rejected, retracted). AFTER triggers apply_asset_date and apply_asset_location pick the winner (latest confirmed human entry first, then source order) and write the effective columns of assets, bumping assets.revision; places_moved moves photos located only by a place; assets_effective_readonly refuses direct writes (pg_trigger_depth() = 0). Suggestions never take effect. Check constraints tie source to status; 0008 adds a strict jsonb shape check on asset_locations.evidence. asset_locations.batch_id points to audit_log for bulk-location undo.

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

backend/core/migrate.py: takes pg_advisory_lock(7243001), creates schema_migrations(version, sha256, applied_at), stops if an applied file is missing, its SHA-256 (after CRLF to LF) changed, or a new file sorts before an applied one, then runs each new file as one raw asyncpg script plus its schema_migrations row in one transaction (files contain no BEGIN/COMMIT). tests/run.sh (for a throwaway pgvector/pgvector:pg16 container, docs/architecture.md 'Verifying') recreates mm_migration_test, applies every migration with psql -1, runs tests/[0-9]*.sql (each includes helpers.sql, wraps work in BEGIN ... DO block, asserting with pg_temp.ok and pg_temp.fails(sql, sqlstate)), then checks that two concurrent claim_jobs sessions get different jobs without waiting. Test count: 11 files, 237 assertions.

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

## claim_jobs(executor, job_types, limit, worker_id)

First requeues or fails running jobs whose lease expired (FOR UPDATE SKIP LOCKED), then picks one job type by top priority among the offered types for the executor, and leases up to limit queued jobs of that type with a new uuid token. One claim uses one attempt.

Defined in `db/migrations/0003_jobs_and_file_operations.sql` line 83.

Code: [db/migrations/0003_jobs_and_file_operations.sql:83-116](vscode://file/D:/proj/MediaManager/db/migrations/0003_jobs_and_file_operations.sql:83)

## enqueue_job(type, dedupe_key, asset_id, payload, priority, created_by)

Inserts or, on conflict with the live (job_type, dedupe_key), updates payload, raises priority and sets rerun when running; then pg_notify('mm_jobs', executor). Returns the live job id.

Defined in `db/migrations/0003_jobs_and_file_operations.sql` line 60.

Code: [db/migrations/0003_jobs_and_file_operations.sql:60-79](vscode://file/D:/proj/MediaManager/db/migrations/0003_jobs_and_file_operations.sql:60)

## finish_job(id, token)

Locks the job; returns lease_lost, already_finished (repeat of a completed call, lease_token kept to recognise it) or finished (done, or requeued when rerun was set).

Defined in `db/migrations/0003_jobs_and_file_operations.sql` line 132.

Code: [db/migrations/0003_jobs_and_file_operations.sql:132-145](vscode://file/D:/proj/MediaManager/db/migrations/0003_jobs_and_file_operations.sql:132)

## protect_human_decision() trigger

Generic guard; TG_ARGV lists the decision columns. If the old row has decided_by, DELETE fails and an UPDATE that changes a listed column without a new decided_at fails. Attached at pg_trigger_depth() = 0 only, so cascades and the undo trigger pass.

Defined in `db/migrations/0001_base.sql` line 58.

Code: [db/migrations/0001_base.sql:58-76](vscode://file/D:/proj/MediaManager/db/migrations/0001_base.sql:58)

## apply_asset_date() trigger

After any change to asset_dates: winner = confirmed first, latest decided_at, then exif, xmp, file_name, folder; writes assets.taken_at/precision/source and bumps revision only when different.

Defined in `db/migrations/0004_dates_places.sql` line 93.

Code: [db/migrations/0004_dates_places.sql:93-108](vscode://file/D:/proj/MediaManager/db/migrations/0004_dates_places.sql:93)

## undo_change() trigger

BEFORE UPDATE on changes: allows marking undone once; restores journalled rows still equal to their 'after'; returns undo_matched/undo_changed.

Defined in `db/migrations/0010_undo.sql` line 223.

Code: [db/migrations/0010_undo.sql:223-294](vscode://file/D:/proj/MediaManager/db/migrations/0010_undo.sql:223)

## use_ai_model(kind, provider, name, version)

Advisory lock per kind; returns the active id if it matches; else activates (creating if needed) the named model only when the active one has no results in faces, face_clusters, embeddings, descriptions, questions or tags; else NULL.

Defined in `db/migrations/0013_ai_worker.sql` line 8.

Code: [db/migrations/0013_ai_worker.sql:8-33](vscode://file/D:/proj/MediaManager/db/migrations/0013_ai_worker.sql:8)

## carry_forward_user_data(from, to)

Copies human decisions (tags, confirmed dates, confirmed/rejected locations, human descriptions, ratings, set items) to a new asset; ON CONFLICT DO NOTHING.

Defined in `db/migrations/0007_editing.sql` line 35.

Code: [db/migrations/0007_editing.sql:35-58](vscode://file/D:/proj/MediaManager/db/migrations/0007_editing.sql:35)

## suggest_face_clusters(p_min, cluster_id)

Runs with hnsw.iterative_scan relaxed_order and ef_search 100; for all groups takes the face_clusters advisory lock; computes group means of undecided faces (groups of 2+), bars persons refused for >= 25% of the group, finds the nearest confirmed face, and writes match_face_id/match_score at the end only where unchanged meanwhile.

Defined in `db/migrations/0014_group_suggestions.sql` line 30.

Code: [db/migrations/0014_group_suggestions.sql:30-89](vscode://file/D:/proj/MediaManager/db/migrations/0014_group_suggestions.sql:30)

## migrate()

Applies new migration files under pg_advisory_lock(7243001) with checksum and ordering checks; one transaction per file.

Defined in `backend/core/migrate.py` line 31.

Code: [backend/core/migrate.py:31-69](vscode://file/D:/proj/MediaManager/backend/core/migrate.py:31)

## JobRunner

NAS runner loop: claims, heartbeats, daily clean-up, cluster scheduling; woken by mm_jobs notifications with payload 'nas'.

Defined in `backend/core/runner.py` line 58.

Code: [backend/core/runner.py:58-246](vscode://file/D:/proj/MediaManager/backend/core/runner.py:58)

## Scanner

Walks the library over SMB and the local root, reconciles asset_files by (byte_size, mtime_ns) and BLAKE3 hash, creates assets (calling carry_forward_user_data for replaced content), marks missing files after the scope finishes (mass missing guard), records scan_issues, enqueues extract_metadata/make_previews/derive_tags.

Defined in `backend/sync/scanner.py` line 133.

Code: [backend/sync/scanner.py:133-907](vscode://file/D:/proj/MediaManager/backend/sync/scanner.py:133)

## store_detect_faces()

Locks the photo's faces, matches boxes (IoU), updates matched rows in place, inserts new, deletes unmatched undecided faces without rejections, publishes asset.changed, queues suggest_people.

Defined in `backend/ai/store.py` line 84.

Code: [backend/ai/store.py:84-154](vscode://file/D:/proj/MediaManager/backend/ai/store.py:84)

## search_assets (searchAssets)

Text matching on tags, places, paths, persons, descriptions; meaning search reads query_embeddings for the active model or enqueues embed_text if a worker was seen in 60 s and waits up to 3 s; nearest photos by asset_embeddings halfvec(768) cosine.

Defined in `backend/api/search.py` line 178.

Code: [backend/api/search.py:178-560](vscode://file/D:/proj/MediaManager/backend/api/search.py:178)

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
