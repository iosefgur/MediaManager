# Architecture

The API contract is `openapi.yaml`, live events are in `events.md`, and the database is `db/migrations/`. This file holds what those cannot say. Comments in the SQL explain individual columns.

## Shape of the system

**Now (until the user approves NAS writes):** everything runs on the family PC. PostgreSQL, the API (with its job runner, called the "NAS runner" below for where it will run later, and the file watcher) and the AI worker run there and read the photo library (`MM_LIBRARY_ROOT`, a NAS share) over SMB, read-only. Everything the app creates is stored on the PC under `D:\MediaManagerData\private\`: the database, previews and the screen cache, the map file, logs, `.xmp` sidecars, and derived files (see "Two roots"). Nothing is written to the NAS. The app is unavailable while the PC is off; the target hosting below removes that limit.

**Target (later):**

- **NAS:** one PostgreSQL 16 container, one API container (FastAPI plus a NAS job runner and the file watcher), previews and map file on disk. No AI models, and no packages that need AVX.
- **PC:** the AI worker. It talks only to the API over HTTP, with its own revocable token. It never connects to PostgreSQL or reads the NAS share. This keeps the database off the network, keeps the rules in one place, and makes the worker replaceable. It reads the 1600-pixel preview, not the original.

In both: **clients** use only the API, and nothing in it is specific to the desktop app. The worker keeps to the API even when it runs on the same PC, so the later move to the NAS changes nothing but addresses. Moving the database and data folder to the NAS is a dump and restore plus a copy of the data folder; local files go with it (they become files on the NAS's own disk, still `root: local`) or are first published to the library (see "Two roots").

Suggested PostgreSQL settings for 4 GB shared with other services: `shared_buffers=256MB`, `work_mem=16MB`, `maintenance_work_mem=256MB`, `max_connections=20`, `jit=off`.

## Migrations

Files are `NNNN_name.sql`, applied in name order. The runner (`backend/core/`) must:

1. Take `pg_advisory_lock` on a fixed key, so two starts cannot migrate at once.
2. Create `schema_migrations (version text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())` if it is missing. `version` is the file name without `.sql`; `sha256` is taken after changing CRLF to LF.
3. Stop with an error if an applied file is missing or its checksum changed, or if a new file sorts before an applied one.
4. Run each new file and insert its row in one transaction.

Send each file through the raw driver as one script. SQLAlchemy's `text()` would read `::type` and `:name` as parameters. The database must be UTF8 with a Unicode locale; the image's default `en_US.utf8` works and `C` does not (Hebrew search needs it). `CREATE EXTENSION vector` needs a superuser, so run migrations as the container's `POSTGRES_USER`. Never edit a released file; add a new one.

## Tables

| Area | Tables |
|---|---|
| Accounts | `users`, `sessions`, `workers`, `app_settings` (one row), `audit_log` |
| Library | `assets` (content), `asset_files` (locations), `folders` |
| Sync | `scan_runs`, `scan_issues`, `fs_batches`, `fs_operations`, `suppression_tokens` |
| Jobs | `job_types`, `jobs` |
| Dates and places | `asset_dates`, `asset_locations` (claims), `places` |
| Organising | `tags`, `asset_tags`, `sets`, `set_items`, `saved_views`, `user_asset_state`; undo: `changes`, `asset_tag_changes`, `set_item_changes` |
| People | `persons`, `faces`, `face_clusters`, `face_rejections` |
| AI | `ai_models`, `asset_embeddings`, `query_embeddings`, `asset_descriptions`, `ai_questions`, `ai_facts` |
| Editing | `photo_edit_history` |

## Invariants and where they are enforced

| Invariant | Enforced by |
|---|---|
| Originals are never changed | Application only: library files are opened read-only. Tests compare BLAKE3 before and after |
| One asset per content; its hash never changes | Unique `content_hash`, trigger `assets_guard` |
| One row per path, ignoring case and Unicode form; stored name untouched | Unique generated `path_key` |
| Folder rename reaches all files below it | Composite foreign keys with `ON UPDATE CASCADE` |
| "Made from" and "took the place of" stay distinct, without loops | `derived_from_id` and `replaces_id`, checks and trigger |
| People win over AI and rules | Triggers `*_protect`: changing or deleting a decided row fails unless `decided_at` changes too |
| Rejected suggestions do not return | One row per photo and tag; `asset_locations_suggest_once`; `face_rejections` with a trigger; `ai_questions.dedupe_key` |
| A place suggestion has no effect until confirmed | Checks on `asset_locations`; trigger `apply_asset_location` |
| Effective date and location match the claims | Triggers write `assets`; direct writes fail |
| Every UI file operation is logged and suppressed | Trigger creates the tokens; one pending operation per file and per destination |
| Hidden originals are known everywhere | Generated `in_originals` on `folders` and `asset_files`, from the paths (0009) |
| One row per path in each root; nothing local in `[Originals]`; moves, renames and folder operations touch library files only; the watcher's tokens cover library paths only | Unique `(root, path_key)`, checks `asset_files_local_visible_check` and `fs_operations_local_check`, trigger `fs_operations_file_root`, `fs_operations_tokens` (0011) |
| Nothing is written to the NAS while it is read-only | Application only: `library_writable`, and every write path resolved against `output_root` |
| An undo reverses exactly one done operation of the batch it undoes, once; folders are deleted only to undo their creation; derived files are never undone | Trigger `fs_operations_batch`, unique `fs_operations_undone_once`, checks (0010) |
| Undoable edits are journalled completely, and undone once, only where nobody changed the row since | Triggers `*_journal` while `start_change` is in effect; trigger `changes_undo` (0010) |
| A late worker cannot overwrite newer work | `finish_job` checks the lease token in the transaction that stores results |
| AI results come from the active model of their kind; only an unused active model may be replaced | `use_ai_model` (0013), called by the API on claim; completion checks the model again |
| Regrouping faces does not change their revision | Trigger `faces_revision` fires only for the box, embedding, model and person columns (0013) |
| At most one active admin; one running scan | Partial unique indexes |
| Known values in `assets.read_error`, `fs_operations.error_code`; the shape of `asset_locations.evidence` | Check constraints (0008) |
| Roles, private saved views, selections, paths inside the library root | API code only |

Code that replaces AI or rule results must limit itself to rows `WHERE decided_by IS NULL`. The triggers are a safety net: they abort the transaction.

## Library rules (nas-sync-engineer)

**Scope.** The library is every top-level folder whose name is a four-digit year from `1997` on, with no upper limit, so a new year is picked up by the next scan. Other top-level folders are ignored. Only images are imported. The rules below are for the library root; the local root follows them with the differences in "Two roots".

**Reconciling a file.** Skip hashing if `byte_size` and `mtime_ns` are unchanged. Otherwise hash it, then:

- *Known path, new content:* point the existing `asset_files` row to the asset with that hash. If the asset must be created, set `replaces_id` to the previous asset and call `carry_forward_user_data(old, new)` in the same transaction, before storing metadata.
- *New path, known hash:* if a file of that asset is gone from disk, this is a move: update that row (prefer the same file name). Otherwise it is a duplicate: add a row.
- *`[Originals]` pair:* `P/[Originals]/X` and `P/X` with different content: set `derived_from_id` on the edited photo, kind `earlier_edit`. If its `replaces_id` points to that same original, clear it; "made from" says more.
- *Missing:* decide only when the scan of that scope has finished. If the root cannot be read or is empty, or more than 1,000 files would become missing, fail the scan and mark nothing, unless `allow_mass_missing` is set. Assets are never deleted.
- *Path collision* (two names on the NAS that differ only in case or Unicode form): keep the first, record a `path_collision` issue.

**Hidden originals.** Files in `[Originals]` folders (and below) are imported, hashed and paired as above, but users never see them (agents.md). The database marks them with the generated `in_originals` columns; the API applies the rules in `openapi.yaml` ("Hidden originals"). For a photo that is hidden (every file has `in_originals`), queue `extract_metadata` and `make_previews` as usual, but no AI job (`detect_faces`, `embed_image`, `describe_image`) and no `suggest_people` or `suggest_places`: an original is a near-copy of its edited photo and would double faces, people counts and questions. If a hidden photo becomes visible (its folder is renamed, or the admin moves a file out), queue the AI jobs then.

**Folder totals** (`listFolders`) are computed per request by `folder_children(parent_id)` (0009, local totals added in 0011), not cached: with 3,300 folders and 110,000 files the root takes about 5 ms warm and 45 ms cold on the development PC, so well under 200 ms on the NAS, and a cache would need refreshing after every scan, move and watcher event. Nothing refreshes anything. Revisit only if the root takes over 300 ms on the NAS.

**Moving a file.**

1. Transaction A: `lock_paths(source, dest)`, check the row and its revision, insert `fs_operations` (tokens follow by trigger), commit.
2. Transaction B: `lock_paths` again, lock the operation row, check that it is still pending and the source is unchanged, rename without replacing (`renameat2` with `RENAME_NOREPLACE`, or `link` then `unlink`), then the sidecar, sync the folders, update `asset_files` (first delete a `missing` row that holds the destination), set `done`, commit.

**Recovery at startup**, for each pending `move_file`. First extend its tokens by 10 minutes, then take the locks:

| Source | Destination | Action |
|---|---|---|
| exists | absent | Not moved yet: run step 2 |
| absent | expected hash | Moved: finish the sidecar and the database part |
| exists | same file (same inode) | `link` was done: `unlink` the source, then finish |
| exists | another file | Fail with `destination_exists`; touch nothing |
| absent | absent | Fail with `source_missing`; the next scan decides |
| absent | another hash | Fail with `source_missing`; touch nothing |

For a rename that changes only case or Unicode form, compare exact names from a directory listing; an existence check can find the source itself.

**On Windows over SMB** (the server now, decided 2026-12-13): the rename is `os.rename`, which never replaces and never links, so there is no "same file" check (no inode). In step 2 and in recovery, a destination that exists always fails with `destination_exists` and nothing is touched; the "same file" row of the table applies only where the `link` fallback is used on Linux. The app does not try to handle another program changing the same NAS file during a move, beyond the locks, suppression tokens, revision checks and recovery above; the scheduled scan corrects the database afterwards. Test moves on the NAS before switching `library_writable` on.

**Creating a file** (derived photos): in the destination root (`fs_operations.dest_root`), write `.mm-<operation id>.tmp` in the destination folder, creating the mirrored folders first if the root is local, sync, rename without replacing, then register the asset. On recovery, a destination with the expected hash is registered; otherwise delete the temporary file and fail. Scans ignore `.mm-*.tmp`.

The watcher skips paths with an unexpired token. Anything it misses is found by the scheduled scan.

**Photos that cannot be shown.** A scan only lists and hashes files, so it never writes the `corrupt_image` scan issue. When `make_previews` cannot decode the image (`corrupt_image`, or `image_too_large` over the pixel limit), it sets `assets.read_error` and fails with the same code, without retry. When `extract_metadata` finds that neither Pillow nor libvips can open the file, it still stores the dates from the file and folder names, sets `read_error = 'corrupt_image'` if `previews_at` is null, and finishes normally. `make_previews` clears `read_error` when it succeeds. I/O errors are retried and never set it. A change of `read_error` sends `asset.changed` with aspect `previews` or `metadata`. Clients see `read_error` on every photo, filter with `unreadable: true`, and get 404 `image_unreadable` for rendered images.

**Rule tags.** `derive_tags` keeps the rule tags of one photo up to date. It adds and deletes only rows with source `rule` and `decided_by` null, so a person's confirmation or rejection is final and a rejected tag never returns, also after a move. Tag names share one namespace: the rule reuses an existing tag of that name (ignoring case) and its kind, or creates one.

- `season` (meteorological, reversed south of the equator) needs a date of month precision or finer; `time_of_day` (Morning 5-12, Afternoon 12-17, Evening 17-21, Night) needs minute precision.
- `event` comes from folder names. For each present copy, take the folders between the year folder and the file, from the top, and use the first whose name says something. The name is cleaned (Unicode NFC, direction marks removed, spaces collapsed), and a leading date or date range with its separators is removed: `2015-07-12 Eilat trip` gives `Eilat trip`. A folder says nothing if what is left has no letter (a number or a date), if it is a month folder directly below the year (`07`, `July`, `07 July`, Hebrew month names), `[Originals]`, a camera folder (`DCIM`, `100CANON`, `IMG_1234` and similar) or a generic name (`Misc`, `Photos`, `New folder` and similar). Names are cut to 100 characters. A photo with copies in several folders may get several events. Renaming a folder gives a new tag; the old one stays only where a person confirmed it.
- `derive_tags` is queued when the effective date or location changes, and when a file is added, moved or renamed (including a folder rename found by a scan). After a rule change, `python -m backend.sync.retag` queues it for every photo.

**Places.** Import GeoNames `cities500`, regions and countries, with Hebrew names, into `places`. The nearest place is a bounding-box query on `places_nearest`. PostGIS is not needed: about 112,000 points fit a plain `(lat, lon)` index.

**Place suggestions.** `asset_locations.evidence` is null except on suggestions (`nearby_photos`, `folder_name`), where it is `{"asset_ids": [...], "folder_id": n}`: up to 10 photos that support the suggestion, strongest first, and the folder whose name matched. Both keys are optional; a check constraint enforces the shape. The API returns `asset_ids` as `evidence_asset_ids`.

**Map.** The map is one PMTiles file at `<data_dir>/map.pmtiles`, prepared on the PC (and, once the server runs on the NAS, copied there). `map_available` is true while that file exists. Replace it by copying to a temporary name in the same folder and renaming over the old file.

**Sidecars.** The app writes `<full file name>.xmp` (`IMG_1.JPG.xmp`) for every present copy, with the effective date, place, confirmed tags, description and edits. The database (`photo_edit_history` and the claims tables) stays the source of truth; a sidecar is a copy of it for other programs and can always be written again. Where it goes is in "Two roots": beside the file on the NAS only while `library_writable` is true, otherwise in the local mirror. It may read `IMG_1.xmp` beside a library file but never writes to it, because other programs own it and a RAW and a JPEG could share it. It never reads its own sidecars back.

While `library_writable` is false (until the user approves NAS writes), moves, renames, new folders and undoing them answer 409 `library_read_only`, and the runner does not claim `move_files` or `undo_file_batch`. `write_xmp` and `createDerivedAsset` keep working; they write locally.

## Two roots (local output)

The NAS library is a read-only source until the user approves NAS writes. Everything the app creates is stored on the server's own disk. `asset_files.root` says where a file is: `library` (the NAS photo library) or `local` (made by the app). Both roots share the `folders` rows, so a local file belongs to the library folder its path mirrors and is shown, filtered, tagged (`event`) and counted with that folder's photos (openapi.yaml "Two roots").

**Settings** (`MM_` prefix, backend-core-dev):

| Setting | Now | Meaning |
|---|---|---|
| `MM_LIBRARY_ROOT` | `\\nas\photos` (set in `config.local.psd1`) | The photo library. Only read while `MM_LIBRARY_WRITABLE` is false |
| `MM_LIBRARY_WRITABLE` | `false` | True only after the user confirms a backup and approves NAS writes |
| `MM_DATA_DIR` | `D:\MediaManagerData\private\data` | Previews, screen cache, uploads in progress, map file, logs |
| `MM_OUTPUT_ROOT` | `D:\MediaManagerData\private\output` | The app's own files. Default `<MM_DATA_DIR>/output` |

At startup the server refuses to run if the output root and the library root contain each other, and checks that it can create and delete a file in the output root. If the output root later cannot be written, requests that write there answer 409 `output_unavailable`.

**Layout of the output root.**

- `files/<relative folder>/<file>`: the local root. Derived files (`<name>_<tool>.<ext>`), each with its own sidecar `<file>.xmp` beside it. Relative paths have the same form as library paths.
- `sidecars/<relative path of a library file>.xmp`: the sidecars of library files while the library is read-only.

They are separate trees because a library file and a local file may have the same relative path (a file of that name can appear on the NAS later), and their sidecars must not overwrite each other.

**One resolver.** Every file the app opens goes through one function that takes `(root, relative_path)` and returns a path checked to stay inside that root. Writes to the library root are refused unless `library_writable` is true, so a bug cannot write to the NAS.

**Derived files** (`createDerivedAsset`):

1. Source copy: `file_id`, or the first present visible copy, library copies first, lowest ID first.
2. Target root: `library` if `library_writable` is true and the source copy is a library file; otherwise `local`. The target folder is the source copy's folder (`folder_id`, and its path in the target root).
3. Stream the upload to `<data_dir>/uploads/<uuid>.tmp`, hashing it with BLAKE3 as it arrives. If the hash is already an asset: delete the upload, 409 `already_exists`.
4. Name: `<stem>_<tool><ext>`, then `_2`, `_3` and so on, until no `asset_files` row of either root (present or missing) has that path, and no file of that name exists in the folder in the target root. Under `lock_paths(<relative path>)` (one key for both roots, so two requests cannot choose the same name), insert the pending `create_file` operation with `dest_root`, `dest_path`, `content_hash` and `detail` `{"derived_from_id", "derivation_kind"}`, and commit.
5. Create the mirrored folders if needed, move the upload to `.mm-<operation id>.tmp` in the target folder, flush it to disk, and rename it to the name without replacing (on Windows `os.rename` never replaces).
6. One transaction: insert the asset (`derived_from_id`, `derivation_kind`) and its `asset_files` row with `root`, enqueue `extract_metadata` and `make_previews`, set the operation `done`, notify `asset.changed` (`files`) for both photos.

Recovery is as in "Creating a file"; delete uploads older than a day at startup. The derived photo is an ordinary visible photo.

**Scanning the two roots** (nas-sync-engineer). A full scan reads the library root, then the local root `files/`. A folder scan (`folder_path`) reads that folder in both roots. The watcher watches only the library: local files change only through the app, and the scan checks them. In the local root:

- The rules of "Reconciling a file" apply within the root. A move is recognised only within one root; a scan never changes a file's root. If somebody copies a local file onto the NAS by hand, it becomes a second file of the same asset (a library file); `listDuplicates` does not report the pair.
- The year rule does not apply (every local path mirrors a library folder anyway). Skip `.mm-*.tmp`, `*.xmp` and non-images. Create missing `folders` rows as for the library.
- Missing files: the same guard, counted per root. If `files/` cannot be read, fail the local part and mark nothing.
- A file below an `[Originals]` folder is never local (a check constraint): record an `unsupported_name` issue and skip it.
- Scan issues carry `root`.

**Sidecar target** (`write_xmp`, nas-sync-engineer). For each present copy of the asset:

| Copy | `library_writable` | Sidecar |
|---|---|---|
| library | true | `<file>.xmp` beside it on the NAS |
| library | false | `<output root>/sidecars/<relative path>.xmp` |
| local | either | `<file>.xmp` beside it in `files/` |

Write to a temporary name in the same folder and rename over the old sidecar. Delete mirrored sidecars of paths the asset no longer has. The job runs whatever `library_writable` is. When NAS writes are approved, queue `write_xmp` for every asset with a mirrored sidecar; after that, `sidecars/` is no longer used and can be deleted.

**Moves never touch local files.** `moveFiles` answers 409 `local_file` for one (while the library is read-only, `library_read_only` comes first). The database refuses a move or folder operation outside the library (`fs_operations_local_check`, trigger `fs_operations_file_root`, 0011), and makes suppression tokens only for library paths.

**Hidden originals, totals, duplicates, lists.** A local file is never hidden: `asset_files_local_visible_check` keeps it out of `[Originals]` folders. `listFolders` counts local photos in `asset_count` and local files in `total_local_file_count` and `total_local_bytes`; `total_file_count` and `total_bytes` stay library only, to match the NAS. `listDuplicates` counts library files only. `getAsset.files`, filters (`folder_id`, `missing`) and images use both roots; `getAssetImage original` reads a local file like a library one.

**Local files do not follow their source.** If the source photo is moved on the NAS by another program, the local file stays in the old folder, which keeps its `folders` row and shows only the local file. Decided (2026-12-13): they do not follow. A photo whose files are all missing is not shown (`missing: false` is the default filter).

**Publishing to the NAS (future, not built; its contract is added to openapi.yaml with the job).** After NAS writes are approved, the admin moves local files onto the NAS beside their source with `publishLocalFiles` (a selection, or all local files): one `fs_batches` row with a new action `publish`, run by a new job `publish_local_files`. Each file is a `move_file` with `source_root = 'local'` and `dest_root = 'library'`, to the same relative path, or `_2`, `_3` and so on if that name is taken on the NAS. It follows the move protocol (locks, a token for the library path, logged pending then done), but crosses disks: copy to `.mm-<operation id>.tmp` on the NAS, flush, rename without replacing, check the hash, then in one transaction update the `asset_files` row (`root`, folder, name) and set `done`, and only then delete the local copy. Recovery: if the destination has the expected hash and the local copy still exists, delete the local copy and finish. `write_xmp` then writes the sidecar beside the new file. Undo (`undoFileBatch`) is the reverse move from the NAS back to `files/`, under the same rules; no photo is lost on either side. That later migration adds the batch action and job type, and allows `move_file` from local to library, and from library to local only with `undoes_id`.

## Images and caching

| Variant | Size (long side) | Made | Stored |
|---|---|---|---|
| `thumb` | 320 px WebP | `make_previews`, after import | `<data_dir>/previews` (about 200 KB per photo with `preview`) |
| `preview` | 1600 px WebP | `make_previews` | same |
| `screen` | 2560 px WebP | On demand, the first time a client asks | `<data_dir>/screen`, an LRU cache of `MM_SCREEN_CACHE_GB` (default 20, about 30,000 photos) |
| `full`, `original` | Full size | Read from the file on every request | Not stored |

All rendered variants are upright (EXIF orientation applied), converted to sRGB, stripped of metadata and never enlarged.

**Screen images** (backend-core-dev). Path `<data_dir>/screen/<hash[0:2]>/<hash[2:4]>/<hash>.2560.webp`; edited versions come later from `backend/editor/` and add the edit version to the name. To make one, open the original (either root) and use libvips `thumbnail` with shrink-on-load and `size=down`, then WebP at quality about 80; write to a temporary name and rename. In the API process:

- Hit: send the file. Touch its mtime if it is older than an hour (Windows does not keep access times reliably), so mtime orders the LRU.
- Miss: join the render already running for that hash, or start one; at most `MM_SCREEN_RENDERS` (default 2) run at once, apart from the job runner. Wait at most `MM_SCREEN_WAIT_SECONDS` (default 3). If it is not done by then, answer with the preview as a stand-in (`X-Image-Variant: preview`, `Cache-Control: private, no-store`) and let the render finish into the cache. If the photo is no larger than 1600 px, the preview is the final answer.
- No readable original (library unavailable, file missing): the preview as a stand-in, and no render.
- Size: keep a running total, counted at startup in the background. After a write, if it is over the limit, delete the oldest files by mtime until it is under 90%.

**Prefetch.** There is no prefetch call. The viewer asks for the `screen` image of the next and previous photos itself, at most two requests at a time, and cancels them when the user moves on. A render whose request was abandoned still finishes into the cache.

**HTTP caching.** Clients always send `edit_version`. Then every answer that is the requested variant (or the final preview of a small photo) is `Cache-Control: private, max-age=31536000, immutable`: the content of an asset ID never changes, and an edit makes a new version number, so the WebView never asks twice. Stand-ins and errors are `no-store`. Without `edit_version`: `private, no-cache` with an ETag. CORS must expose `ETag` and `X-Image-Variant`.

**Performance targets**, server time from request to last byte, on the PC that runs the server now:

| Request | Target |
|---|---|
| `thumb`, from the previews folder | under 50 ms |
| `preview`, from the previews folder | under 100 ms |
| `screen`, cached | under 100 ms |
| `screen`, first time, original read from the NAS (about 25 MB/s), JPEG up to 8 MB | under 1.5 s (reading about 0.3 s; decoding with shrink-on-load and encoding about 1 s) |

Larger originals (panoramas, PNG and TIFF scans) may take longer and get the stand-in on first view. Not measured yet: verify-runner measures these with synthetic images once `screen` exists.

## Jobs

A runner uses only the SQL functions: `enqueue_job`, `claim_jobs`, `heartbeat_job`, `finish_job`, `fail_job`. A claim uses up one attempt, so a photo that crashes the worker stops after `max_attempts`. Enqueueing a job that is already running makes it run once more. Delete `done` jobs after 7 days and `failed` ones after 90.

| Job type | Runs on | `dedupe_key` | Enqueued by |
|---|---|---|---|
| `scan_library` | NAS | `library`, or `folder:<path key>` from the watcher | Schedule, `startScan`, watcher |
| `extract_metadata` | NAS | `asset:<id>` | New asset |
| `make_previews` | NAS | `asset:<id>` | New asset |
| `derive_tags` | NAS | `asset:<id>` | Any change of effective date or location; a file added, moved or renamed |
| `write_xmp` | NAS | `asset:<id>` | A person changes the date, location, tags, description or edits; a copy of a photo that already has sidecars is added, moved or gone. Writes locally while the library is read-only ("Two roots") |
| `move_files` | NAS | `request:<uuid>` | `moveFiles` |
| `undo_file_batch` | NAS | `batch:<id of the batch being undone>` | `undoFileBatch` |
| `suggest_people` | NAS (vector query) | `asset:<id>` or `person:<id>` | Faces stored; a face confirmed, rejected or cleared; people merged ("AI worker") |
| `suggest_places` | NAS | `day:<date>` | Metadata stored; a location confirmed |
| `detect_faces`, `embed_image`, `describe_image` | PC | `asset:<id>` (`asset:<id>:gemini`) | Previews ready (`describe_image` jobs wait in the queue until captions are built) |
| `cluster_faces` | PC | `library` | The NAS runner, every 6 hours, if there are new undecided faces ("AI worker") |
| `answer_question` | PC | `question:<id>` | `askQuestion` |
| `embed_text` | PC | The text to embed: `mm_search_key(query)`, or `other_words` if people were recognised | `searchAssets`, when that text has no stored embedding |

The enqueue belongs in the same transaction as the change that causes it.

**Payloads** (`jobs.payload`). Jobs about one photo carry it in `jobs.asset_id`, not in the payload. `extract_metadata`, `make_previews`, `derive_tags` and `write_xmp` take `{}`; job types not built yet are added here when they are.

| Job type | Payload |
|---|---|
| `scan_library` | All optional: `scan_run_id` (the `scan_runs` row made by `startScan`; if that row is no longer running, the job does nothing), `folder_path` (relative path of a folder, from the watcher; scans only that folder and below), `allow_mass_missing` (boolean, default false). The API sets `scan_runs.allow_mass_missing` and `folder_id` and passes only `scan_run_id`. |
| `move_files` | `{"moves": [{"file_id", "revision", "folder_id", "new_name"?}]}`, as in `moveFiles`. The requester is `jobs.created_by`, which must be set. |
| `undo_file_batch` | `{"batch_id": n}`: the new undo batch (its `undoes_id` is the batch being undone). The requester is `jobs.created_by`. |
| `detect_faces`, `embed_image` | `{}`, with `jobs.asset_id` |
| `embed_text` | `{"text": "<the search key>"}`, the same text as `dedupe_key`; `asset_id` null |
| `cluster_faces` | `{}` |
| `suggest_people` | `{}` with `jobs.asset_id` for `asset:<id>`; `{"person_id": n}` and no `asset_id` for `person:<id>` |

**Progress** (`jobs.progress`, written by `heartbeat_job`) is `{"done": n, "total": n, "failed": n}` (`failed` optional), as in `JobProgress`. Other shapes are not shown to clients. `move_files` writes it after each file, so `job.changed` (at most once a second) follows it.

**Failed moves.** Each file of a `move_files` job succeeds or fails on its own in `fs_operations`, with `error_code` `destination_exists`, `source_missing`, `source_changed` or `io_error` (a check constraint allows no others). The job ends `done` when every file was tried; it fails only if it cannot run, for example `library_read_only`.

**Clean-up** (the NAS runner, daily, with the job clean-up): delete `fs_batches` older than 90 days unless one of its operations, or of a batch that undoes it, is pending (operations and undo batches go with them by cascade); delete `changes` older than 30 days (journals cascade); hard-delete `sets` and `saved_views` whose `deleted_at` is older than 30 days.

Code that stores worker results and makes suggestions runs on the NAS inside the API process. It belongs in `backend/ai/`, without model packages, and `backend/api/` calls it.

## AI rules (ai-pipeline-dev)

- **Faces again:** match new detections to the photo's existing faces, best overlap first, at 50% overlap (IoU) or more. Update matches in place, so names and rejections stay. Insert the rest. Delete unmatched old faces only if `decided_by` is null and they have no row in `face_rejections`.
- **Search model** (decided 2026-12-13): SigLIP 2 base fp32 for both the image and the text model, so photo and query embeddings come from the same weights. The int8 text model is rejected (see "Measurements"). One `ai_models` row of kind `embedding` covers both halves (`siglip2-base-patch16-224`, version `fp32-1`), so photo and query embeddings of one model row always match.
- **Vector queries** must use the indexed expression, and filter by `model_id`: `ORDER BY embedding::halfvec(512) <=> $1::halfvec(512)` with `person_status = 'confirmed'`, or `halfvec(768)` for photos. Set `hnsw.iterative_scan = relaxed_order` so filters still return enough rows.
- **Model change:** results of both versions can coexist in the tables, but only the active model of a kind is used and accepted (`use_ai_model`, "AI worker"). Changing a model that already has results needs an admin operation and a re-run that are not designed yet; until then the worker's model must stay as it is.
- **Text search:** people's names are read first ("People's names in a search"); the rest is the text to embed, and a query of names only needs none of this. If the text is in `query_embeddings`, use it. Otherwise, if a worker that offers `embed_text` was seen in the last 60 seconds, enqueue the job and wait up to 3 seconds. Text matching always runs. `semantic_status` tells the client what happened. Keep the 5,000 most recently used queries.
- **Questions about a group** store one representative face. Do not ask about a group if any of its faces has a dismissed question.
- **Captions** are English only for now: the server sends `languages: ["en"]` and accepts no other language. People may still write descriptions in Hebrew, and Hebrew names, folders and searches work as before. Hebrew captions come later without a schema change (`language` is kept).
- **Gemini:** off by default, never a fallback. It runs only for jobs the admin starts with `provider: gemini`, and the server sends those jobs no names, places, dates or facts.

## AI worker

Phase 4: search embeddings (4a) and faces (4b). Captions and answers come later. The worker (`backend/ai/`, on the PC) runs the models; the code that checks and stores results and makes suggestions is also in `backend/ai/`, without model packages, and runs in the API process (routes, worker tokens, claims: `backend/api/`, `backend/core/`).

**Registration.** The admin calls `createWorker` and puts the token into the worker's configuration on the PC, outside the repository. There is no other registration step: every `claimJobs` names the job types and the model of each kind, and sets `workers.job_types` and `last_seen_at`. `revokeWorker` makes every later call 401.

**Models.** One `ai_models` row per kind; nobody creates rows by hand. On each claim the server calls `use_ai_model(kind, provider, name, version)` (0013) in a short transaction: the first model named for a kind is created and becomes active; while the active model has no stored result it is replaced by whatever the worker names (a mistaken first start heals itself); once it has results, any other model gets 409 `model_mismatch` and no jobs. Completion checks `result.model` against the active row again. Versions and their recipes:

| Kind | `provider` / `name` / `version` | Dims | Recipe |
|---|---|---|---|
| `face` | `local` / `buffalo_l` / `fp32-det640-1` | 512 | `immich-app/buffalo_l` at revision `d09715916a0778919a770c343533641e250b8699`, `detection/model.onnx` and `recognition/model.onnx`, fp32, CPU, RGB. Detection: scale the preview so its long side is 640, put it at the top left of a black 640×640 canvas, `(x − 127.5) / 128`; keep scores ≥ 0.6; non-maximum suppression at IoU 0.4; drop boxes whose shorter side is under 24 pixels of the preview; at most 300, best first. Embedding: warp the five landmarks onto the ArcFace 112×112 template (similarity transform), `(x − 127.5) / 127.5`, L2-normalise. As in `tools/benchmark/vision.py`. |
| `embedding` | `local` / `siglip2-base-patch16-224` / `fp32-1` | 768 | `onnx-community/siglip2-base-patch16-224-ONNX` at revision `dedd1e35000301332db9d8d769b3c0f9d5af72ad`, `onnx/vision_model.onnx` and `onnx/text_model.onnx` (both fp32). Image: the preview resized to 224×224 (no crop, bilinear), `x / 127.5 − 1`, `pooler_output`, L2-normalise. Text: `this is a photo of {text}.`, token IDs as the model's `transformers` processor makes them with `padding="max_length", max_length=64` (truncated to 64), `pooler_output`, L2-normalise. |

Any change to weights, precision, preprocessing, thresholds or the prompt is a new `version`, which needs the model change that is not designed yet ("AI rules").

**Image.** `getWorkerImage` sends the stored 1600-pixel `preview` WebP as it is: upright (EXIF orientation applied), sRGB, unedited, never enlarged. Box fractions refer to its pixel size, which is the same image the clients' face boxes are drawn on (`Box`).

**Loops, batches and leases.** Two loops in one process:

- *Search loop:* `claimJobs` with `[embed_text]`, `limit` 1, `wait_seconds` 25, the text model kept loaded. Lease 15 s; an embedding takes well under a second, so no heartbeat. This loop also keeps the worker "online" for `searchAssets`.
- *Batch loop:* one claim per type in turn, `detect_faces` (`limit` 8), `embed_image` (`limit` 8), `cluster_faces` (`limit` 1), each with `wait_seconds` 0, so both 72-hour backlogs progress together and grouping is not stuck behind them. When a whole round leases nothing, one claim with all three and `wait_seconds` 25. Jobs of a batch run one after another; heartbeat every unfinished job of the batch at least every 100 s (lease 300 s); `cluster_faces` every 600 s (lease 1,800 s) with `progress` `{"done": faces read, "total": face_count}`.
- *CPU:* onnxruntime on the CPU (the 2 GB GPU is too small), `intra_op_num_threads` 2 by default, process priority below normal, so the API, the NAS runner (previews) and the desktop stay responsive while everything runs on this PC.

NAS jobs and worker jobs are separate queues (`job_types.executor`), so the worker never takes a turn from `make_previews`; AI jobs for a photo exist only after its previews. On errors: 404 `preview_not_ready` is `failJob` `retry`; 404 `not_found` and 409 `lease_lost` drop the job; an image that cannot be decoded is `give_up` with code `image_unreadable`; a model failure is `retry` with `model_error`; 409 `model_mismatch` is `release` and stop offering that type; shutdown is `release`. Network errors and 5xx: repeat the call with backoff (`completeJob` is safe to repeat) and keep heartbeating.

**What the server does with each result** (one transaction with `finish_job`; store only on `finished`):

| Job type | Result | Stored | Then, in the same transaction |
|---|---|---|---|
| `detect_faces` | `faces` | Lock the photo's faces (`FOR UPDATE`) and apply "Faces again" ("AI rules"): matched rows get the new box, `detection_score`, `embedding`, `model_id` (names, suggestions and `cluster_id` stay); new ones are inserted as `none`; unmatched undecided ones without rejections are deleted | `asset.changed` (`faces`). If the photo is not hidden, has an undecided face, and the active face model has at least one confirmed face: `suggest_people` `asset:<id>` |
| `embed_image` | `embedding` | Upsert `asset_embeddings (asset_id, model_id)` | Nothing |
| `embed_text` | `embedding` | Upsert `query_embeddings (model_id, query_key = payload text)`, `last_used_at = now()` | Nothing; the waiting search reads `query_embeddings` every 100 ms for up to 3 s |
| `cluster_faces` | `clusters` | `pg_advisory_xact_lock` on a fixed key; delete every `face_clusters` row (faces drop their `cluster_id`, without a revision change); insert one row per group with the active model, and set `cluster_id` on its faces that still have no decision and the active model; delete groups left with fewer than two | `face_clusters.changed` with the number of groups |

`decideFaceCluster` locks its `face_clusters` row (`FOR UPDATE`), so it and a regrouping wait for each other.

**Photos of a group** (`AssetFilter.face_cluster_id`). The group must exist with the active face model, else 404; the photos are found with `EXISTS` on `faces` (`cluster_id`, `decided_by IS NULL`), which uses the index `faces_cluster`. An `AssetSelection` that changes something reads the group row `FOR SHARE` in its own transaction before it collects the photos, so a regrouping cannot empty the group in between: the request either sees the whole group or answers 404. Saved views refuse this condition, because a stored ID would stop working at the next regrouping.

**Grouping** (`cluster_faces`). The NAS runner checks every 6 hours: if no `cluster_faces` job is live and an undecided face of the active model on a visible photo was created after the `started_at` of the newest `done` `cluster_faces` job (or there is no such job), it queues one (`dedupe_key` `library`). The worker reads `getFaceEmbeddings` in pages of 5,000 (about 10 MB each; 135,000 faces are about 280 MB in all), groups them, and returns only groups of two or more. The method is the worker's and is not part of the model version, because groups are replaced every run. Suggested: the 10 nearest neighbours of each face by cosine similarity, edges at 0.5 or more, Chinese whispers, and groups larger than 2,000 dropped as noise.

**Suggestions** (`suggest_people`, NAS). Writes only faces with `decided_by IS NULL`, only of the active face model, never on hidden photos. Threshold `MM_FACE_MATCH_MIN`, cosine similarity, default 0.50 (to be tuned once real accuracy is known). Every vector query sets `hnsw.iterative_scan = relaxed_order` and `hnsw.ef_search = 100`, and uses the index expression with the index predicate.

- `asset:<id>`: for each undecided face of the photo, the 20 nearest confirmed faces (`faces_confirmed_hnsw`). Score each person by their best similarity; leave out people rejected for this face and people confirmed on another face of the same photo. If the best score reaches the threshold, the face is `suggested` for that person with `match_score`; otherwise it goes back to `none`. Two faces of one photo never get the same person; the higher score keeps it.
- `person:<id>` (`payload.person_id`; if merged, follow `merged_into_id`): first clear this person's suggestions on photos where they are now confirmed on another face. Then for the newest 200 confirmed faces of the person, the 50 nearest undecided faces (`faces_undecided_hnsw`, 0013) at or above the threshold; each candidate's score is its best similarity. Suggest the person where the face is not rejected for them, the person is not confirmed on another face of that photo, and the face has no suggestion with a higher `match_score`.
- Queued by: `detect_faces` results (above); `decideFaces` `confirm` (`person:<id>` per person), `reject` and `clear` (`asset:<id>` of the face's photo); `decideFaceCluster` `confirm` (`person:<id>`); `mergePerson` (`person:<surviving id>`). `ignore`, `not_a_face` and `deletePerson` queue nothing.
- Sends `person.changed` for each person whose suggestions changed; `asset.changed` (`faces`) only for an `asset:` job.

**Search** (`searchAssets`). Recognise people's names (next paragraphs). Unless only names were given, look up `query_embeddings` for the active embedding model and the text to embed (`mm_search_key(query)`, or `other_words` if people were recognised), and set `last_used_at` if it is older than a minute. If it is missing and a worker whose `job_types` contain `embed_text` was seen in the last 60 s, queue `embed_text` with that key and wait as above. Photo vectors: `asset_embeddings` of the active model, `ORDER BY embedding::halfvec(768) <=> $1::halfvec(768)`. The daily clean-up keeps the 5,000 most recently used `query_embeddings`.

**People's names in a search** (`searchAssets`, `SearchPerson` in openapi.yaml). Without this every word had to match inside one person, tag, place or path, so a query with two names found nothing. The server reads the names first, then searches the rest.

*Words.* The query and the stored names (`persons.search_key`) are split the same way, starting from the `mm_search_key` form: letters, digits and combining marks make words; apostrophes and quotation marks (`'`, `’`, `‘`, `׳`, `"`, `״`, `“`, `”`) are dropped without splitting; anything else, also a hyphen, is a space. In the query only, `,` `;` `&` `+` `/` `|` are also a *break*.

*Connecting words:* `and`, `with`, `of`, `the`, `a`, `in`, `at`, `on`; `ו`, `עם`, `ועם`, `גם`, `וגם`, `של`, `את`.

*Recognising,* from left to right:

1. A run of consecutive words fits a person if each word is a different whole word of their name, in any order ("levi anna" fits "Anna Ruth Levi"). A run does not cross a break, does not begin or end with a connecting word, and has at least one word of two or more letters (so "b" or "2014" alone is never a person).
2. People merged into another count with their own old name too, and stand for the surviving person. Only people with at least one confirmed face (their own or of somebody merged into them) count; others would only empty the result.
3. At each word take the longest run that fits anyone; it stands for everybody it fits. "anna" fits "Anna" and "Anna Levi" alike.
4. If the first word of a run begins with `ו` and two or more letters follow, also try the run without that letter. Later words of a run are taken only as written, so `ו` before a name starts a new one. The longer run wins; if equal, the word as written ("ורד" is Vered if there is such a person, not "and Rad").
5. Two names that fit exactly the same people count once, with the `text` of the first: "anna, ben" where one person "Anna Ben" is the only fit gives one entry, `anna`. At most 20 names; later ones stay in `other_words`.

Different names may be satisfied by one person: "anna, levi" also finds photos of Anna Levi alone. Asking for different people would need a matching per photo, for little gain.

*The rest* (`other_words`): remove the recognised words and every connecting word in an unbroken row next to one, then take the remaining pieces between spaces with their spelling kept ("st mary's"), without punctuation at their start and end, joined by one space. Only a break between the connecting word and the name keeps it: in "anna, ben, and carl" the "and" touches "carl", so nothing is left. Connecting words elsewhere stay ("anna bread and butter" leaves "bread and butter"). If nobody is recognised, `other_words` is the whole search key and the search works exactly as before.

| Query | People | `people[].text` | `other_words` |
|---|---|---|---|
| `Anna and Ben` | Anna Levi, Ben Levi | `anna`, `ben` | empty |
| `Anna Levi, Ben at the beach` | the same | `anna levi`, `ben` | `beach` |
| `Anna, Ben, and Carl` | Anna Levi, Ben Levi, Carl | `anna`, `ben`, `carl` | empty |
| `אנה ובן בים` | אנה, בן | `אנה`, `בן` | `בים` |
| `Anna` | Anna Levi, Anna Cohen | `anna` (two persons) | empty |
| `Rose garden` | Rose Cohen | `rose` | `garden` |
| `ann` | Anna Levi | none (not a whole word) | `ann` |

*Results.* The groups and their order are in openapi.yaml. Inside a group: the score, then newest first (`taken_at DESC NULLS LAST, id DESC`). The score is as before, the sum of the weights of everything in `matched` plus the similarity, each kind once. Text matching of the whole query uses the original words (at most 8) and the same candidates (newest 1,000) as before; `other_words` is matched the same way but only within the photos of the people. A photo that shows the people and matches the whole query by text belongs in group 1, not 2. If group 1 already holds `limit` photos, the whole query is not matched at all: group 2 could not be shown, and `matched` and the score of group 1 then lack what it would have added. Group 3 is empty when `other_words` has no embedding (`worker_offline`, `timeout`, `not_ready`) and when there are no other words (`not_needed`). It comes last because meaning ranks every photo of a person, and would otherwise push out the photos whose tag or place is the whole query.

*Meaning.* The text embedded, `query_key` and the `embed_text` payload are `other_words`, so recognised names are not sent to the worker or stored. With only names there is no embedding lookup, no job, no wait and no look at the model: `not_needed`. The known cost: for a person called Rose, "rose" no longer finds flowers by meaning, only by text.

*Speed* (no migration). `id, name, search_key, merged_into_id` of `persons` are read in one query and matched in the API, without a cache or index. Confirmed faces are checked for the candidates only, in one query (`faces_person`). Each name gives all its person IDs, with merged ones, to one `EXISTS` on `faces`, like `person_ids`, with separate parameters, because `person_status` of the filter may include suggestions. Never run one query per person. For the similarity, HNSW with a narrow filter stops after `hnsw.max_scan_tuples` and loses photos, so up to 5,000 photos of the people (`_EXACT_LIMIT`, after the filter) are ranked by exact distance, without the index (0.05 to 0.09 ms per photo in the test runs). Above 5,000 the HNSW index is used, with the people as a condition and `hnsw.max_scan_tuples` raised to 40,000 for that transaction (`_INDEX_SCAN_LIMIT`; the default is 20,000); it gives the nearest `limit` photos. If it returns fewer, because the person's photos lie far from the text, the newest 5,000 photos of the people are also ranked exactly and merged in. This fills the list, but older photos the scan did not reach can then be missing. Only photos found in one of these ways get a similarity.

Measured 2026-12-16 on the dev PC with synthetic data (5,000 persons, 100,000 photos; query embeddings already stored, so no wait for the worker; `backend/api/tests/perf_search_people.py`), median / slowest of 5 runs:

| Query | Now | Before names were read |
|---|---|---|
| One full name | 230 / 873 ms | 329 / 345 ms |
| One person in 30,000 photos | 205 / 288 ms | 235 / 426 ms |
| Two names | 306 / 597 ms | 184 / 225 ms |
| A name that fits about 70 people | 164 / 241 ms | 257 / 300 ms |
| Name and a word | 463 / 538 ms | 361 / 546 ms |
| Person in 30,000 photos and a word | 554 / 943 ms | 401 / 472 ms |
| Name that fits about 70 people and a word | 564 / 816 ms | 247 / 295 ms |
| Two names and a word | 436 / 579 ms | 343 / 432 ms |
| No name, one word | 255 / 380 ms | 258 / 631 ms |
| No name, two words | 361 / 414 ms | 322 / 477 ms |

The row "Person in 30,000 photos and a word" was measured before the longer index scan and the fallback were added. The index path as it is now, from `backend/api/tests/perf_search_bursts.py` (100,000 photos in bursts of 20 near-identical ones; median / slowest of 3 runs; "found" is how many of the exact nearest photos were returned):

| Photos of the person | `limit` 200 | Found | `limit` 500 | Found |
|---|---|---|---|---|
| 6,000, farthest from the text | 1,193 / 2,725 ms | 200 | 522 / 742 ms | 500 |
| 30,000, farthest from the text | 1,831 / 1,836 ms | 200 | 1,659 / 1,884 ms | 499 |
| About 6,000, spread evenly | 715 / 716 ms | 200 | 1,194 / 2,502 ms | 500 |
| 30,000, spread evenly | 524 / 532 ms | 186 | 874 / 1,060 ms | 489 |

Every case filled the limit; with the default scan length the second one returned nothing.

Reading the names is 50 to 94 ms of the times in the first table (median). The NAS has not been measured and will be slower.

**Several people chosen in the app** use the filter `person_ids` (all of them, at most 20, confirmed faces only by default). `queryAssets`, `getTimeline`, `AssetSelection` and saved views share the same `AssetFilter`, so lists, counts, date strip and bulk edits agree and need no change. The filter cannot say "any of these people"; only a search can, for a name that fits several.

## Undo

Three kinds, all within one user's session on the client, and none of them able to break invariant 5 (people win) or invariant 1 (originals untouched).

**File operations (server, durable).** Every `moveFiles` request is one `fs_batches` row (`move`), every `createFolder` one (`create_folder`), every undo one (`undo`, `undoes_id`). Operations carry `batch_id`; the trigger `fs_operations_batch` fills it from `job_id` when left out, so the move job needs no change for that, but the API must create the batch with the job (`moveFiles` returns its ID). `undoFileBatch` (admin only) creates an `undo` batch and enqueues `undo_file_batch`. The job (nas-sync-engineer, `backend/sync/`) takes the done operations of the target batch without a done or pending `undoes_id` reversal, newest first, and for each one:

- `move_file` S to D: insert the reverse (`source_path` D, `dest_path` S, same `content_hash` and `asset_file_id`, `undoes_id`) and run it exactly like a move (transaction A and B, `lock_paths`, tokens, no-replace rename, sidecar). Before the rename, check that the `asset_files` row is present at D with the same asset (else fail `source_changed`) and that the folder of S exists in `folders` and on disk (else `folder_missing`). Never create folders to undo a move.
- `create_folder` P: insert `delete_folder` P. Under `lock_paths(P)`: fail `folder_not_empty` if `folders` or `asset_files` (present or missing) has anything in P, or if `rmdir` fails because the directory is not empty (QNAP's own `@__thumb`/`.@__thumb` folders count; never delete them). Otherwise `rmdir`, delete the `folders` row, `done`.
- `delete_folder` P (redo of an undo): `create_folder` P, as `createFolder` does.

Recovery at startup for a pending `delete_folder`: directory absent, then delete the row and finish; present and empty, then run it; otherwise fail `folder_not_empty`. A failed reversal can be tried again by undoing the same batch again. `createFolder` and moves must also lock the parent folder's path, so a folder cannot be removed while something moves into it. History is kept 90 days.

**Edits (server journal, client stack).** An undoable edit runs in one transaction: write the audit row, call `start_change(audit_id, kind, entity_id)`, then change rows. While it is in effect, triggers journal every changed `asset_tags` and `set_items` row (the whole row before and after) under that ID. Bulk location rows carry `batch_id` = the change ID. Deleting a set or saved view only sets `deleted_at`/`deleted_by`; every read must add `deleted_at IS NULL`. `undoChange` runs `UPDATE changes SET undone_at = now(), undone_by = $user WHERE id = $id AND undone_at IS NULL RETURNING undo_matched, undo_changed`; the trigger puts rows back only where they are still exactly as the change left them. It runs inside a trigger, so the `*_protect` triggers let it restore a person's decision as it was: a confirmation comes back with the same `decided_by` and `decided_at`, an AI or rule suggestion comes back as a suggestion, and a tag that did not exist is deleted, not left as a rejection. Redo is the client sending the original request again.

| Client action | How the client undoes it |
|---|---|
| Rating, favourite | `setMyAssetState` with the values it showed before (no revision) |
| Tags added or removed (one photo or many) | `undoChange(change_id)` from `bulkSetTags` |
| Bulk place | `undoChange(change_id)` from `bulkSetLocation` |
| Photos added to, removed from or reordered in a set | `undoChange(change_id)` from `changeSetItems` |
| Set or saved view created | `deleteSet` / `deleteSavedView` with the revision from the create response; redo is `undoChange` of that delete |
| Set or saved view renamed or changed | `updateSet` / `updateSavedView` with the old values and the current revision; 409 means someone changed it since, so drop the entry and say so |
| Set or saved view deleted | `undoChange(change_id)` from the delete |
| Tag renamed or kind changed | `updateTag` with the old values and the current revision |
| Move, rename, new folder (admin) | `undoFileBatch(batch_id)`; redo is `undoFileBatch` of the undo batch |

Not undoable in this version, so the client asks before doing them: deleting a tag (admin), merging people, deleting a person, date and single-photo location corrections, descriptions, face and suggestion decisions, answers, edits of the image itself (these keep a version history), and derived files.

**Shortcuts (desktop).** Ctrl+Z undoes and Ctrl+Y or Ctrl+Shift+Z redoes the newest entry of one stack that holds both edits and file operations, in the order they were made; a new action clears the redo side. The stack lives in memory for the session, holds about 50 entries, and is shown in the Edit menu ("Undo move of 12 photos"). An entry whose undo fails on the server (403, 404, 409) is dropped with a message. File batches finish asynchronously; their entry is labelled from `listFileBatches`, and failed files are listed from `listFileOperations`.

**View history (client only).** Folder, filter, sort, timeline position and selected photo form a back/forward history (Alt+Left/Alt+Right and the mouse back/forward buttons). It changes nothing on the server and needs no contract.

## Photo lists: positions and counts

**Both directions** (`queryAssets`, openapi.yaml `AssetStart`, `AssetPage`). The cursor holds the direction besides the fingerprint (filter, sort, user), sort key and ID; a cursor without a direction, made before this change, reads forwards. `start` and `limit` are not in the fingerprint.

- *Backwards:* the opposite of the sort, including the nulls (`taken_desc` becomes `taken_at ASC NULLS FIRST, id ASC`), `limit` + 1 rows, then reversed. Before a dated photo come only dated ones; before an undated photo come the undated ones on the near side of its ID and every dated one.
- *`start`:* `asset_id` reads the photo's sort key with the conditions of the filter (no row: 404 `asset_not_in_list`) and begins at that key and ID, inclusive. `period` is the interval [from, to): `taken_desc` begins at `taken_at < to`, `taken_asc` at `taken_at >= from`, and the undated follow in both. `at: undated` begins at `taken_at IS NULL`. `at: end` is a backwards read without a cursor; it also answers a `period` or `undated` start that finds nothing.
- *The opposite cursor:* after a `start`, one row read the other way decides whether it is null. On a page read with a cursor it is set without a check, because the client came from there. Without `start` and `cursor`, `prev_cursor` is null.
- *No migration:* `assets_timeline` (`taken_at DESC NULLS LAST, id DESC`) read in either direction serves `taken_desc`. The other sorts sort the matching photos for each page, as they did before, and a start in the middle does not change that.

**Photo counts** (`Person.photo_count`, `photo_count` of a face group) must equal the filter's result, so they use the filter's conditions, not those of the face counts next to them. The differences: `count(DISTINCT asset_id)`; the photo needs a visible file that is present (the face counts also include photos whose files are all missing); and `person_ids` does not look at the face model, while `face_cluster_id` does. Count them in the query that already groups the faces (`faces_person`, `faces_cluster`), never with one filter query per person or group. A test compares each count with the filter's timeline sum. They are as old as the response; the title of an open list uses the timeline sum.

## Other decisions

- **Rows for claims, columns for the answer.** `asset_dates` and `asset_locations` keep every claim with its source; `assets` holds the winner for fast filters. This also makes a bulk place assignment undoable.
- **Tables added to the agreed list:** `folders` (lets clients name a destination by ID), `asset_dates` and `asset_locations`, `ai_models` (model name and version once, not in every row), `query_embeddings`, `face_rejections` (a face can reject several people), `scan_issues`, `job_types`, `workers`, `app_settings`.
- **One tag namespace.** A rule and a person who both say "summer" mean the same tag.
- **Roles** (decided 2026-12-13): the admin is the only one who changes folders and photo files: `createFolder`, `moveFiles`, `undoFileBatch`, `saveEdit`, `previewEdit` and `createDerivedAsset`, besides the other admin operations in openapi.yaml. Members change only what the database says about photos: tags, faces, people, dates, places, descriptions, place suggestions, questions, answers, facts, their own state, sets and saved views. An `.xmp` sidecar written after a member's change is a copy of the database, not a change of a photo file.
- **Shared sets** (decided 2026-12-13): there are no private sets; every set is shared. Any member may create, rename, delete and change the photos of any set, not only its owner, and undo those changes (`undoChange`). `sets.owner_id` only records who created it. Migration 0012 dropped `sets.visibility`; sets that were private became shared. Saved views keep `visibility` and the old rule (owner, or the admin for a shared one; another user's private view is 404).
- **Plain HTTP** on the home network is accepted (decided 2026-12-13), knowing that session tokens and photos can be read by other devices on that network.
- **Merging people cannot be undone.** Merged IDs keep working.
- **`halfvec` indexes** over full `vector` columns halve index memory. Estimate: 200 to 250 MB for photo search, and about 150 to 200 MB for the two face indexes together (about 135,000 faces; a face is in one of them, by `decided_by`). Only search reads the photo index; the face indexes are read by background jobs.
- **Request size:** 1 MiB for client JSON (the largest real requests, 1,000 IDs or 500 moves, are under 100 KB), 8 MiB on `/worker/*` (300 faces of 512 numbers are about 3 MB of JSON), 500 MiB for an uploaded derived file, streamed to disk rather than held in memory. Over the limit: 413 `payload_too_large`.
- **Filter booleans:** `undated`, `favourite` and `unreadable` act only when true, so a client can send its checkbox state as it is; `has_location` works both ways; `missing: false` hides photos without files.
- **Postponed:** videos (`asset_type` stays open to them), Hebrew captions, the Android viewer (the API stays free of desktop-only features).

## Measurements (Phase 0)

| Item | Result |
|---|---|
| Library | about 90,600 images (197 GB), plus about 21,000 `[Originals]` copies (64 GB) |
| Outside strict Year/Month/Day folders | about 17,200 images |
| NAS read speed over SMB | 18 to 33 MB/s |
| Decode and previews, PC | 1.06 s per photo, 204 KB per photo |
| Faces, buffalo_l, PC | 1.26 s per photo |
| Search embedding, SigLIP 2 base fp32, PC | 1.05 s per photo |
| Captions, qwen3.5:0.8b, PC | 8.0 s per photo (median) |
| EXIF date / GPS, random 2,000 | 98.7% / 3.5% |

Rejected: SigLIP int8 (its five nearest neighbours agreed with fp32 only 41% of the time) and buffalo_s (211 faces against 252). Recent photos come mostly from Canon and Nikon cameras without GPS.

Calculated from these, for about 111,600 photos: faces and embeddings take about 72 hours of PC time, captions about 250 hours, and previews about 23 GB of disk. Preview speed on the NAS has not been measured.

Not known yet: caption quality has not been confirmed by the user, and family recognition accuracy is untested.

## Verifying

From the repository root, in Git Bash. `MSYS_NO_PATHCONV=1` stops Git Bash from rewriting container paths.

```bash
python docs/check_openapi.py
export MSYS_NO_PATHCONV=1
docker run -d --name mm-verify -e POSTGRES_PASSWORD=test pgvector/pgvector:pg16
until docker exec mm-verify pg_isready -h 127.0.0.1 -U postgres -q; do sleep 1; done
docker cp db/migrations mm-verify:/migrations
docker exec mm-verify sh /migrations/tests/run.sh
docker rm -f -v mm-verify
```

Expected: `OK: ...` from the first command, and `ALL PASSED` as the last line of the tests.

## Open questions

For the user (Phase 4, "AI worker"):

1. `mergePerson` is admin only, because it cannot be undone, although members otherwise manage people. Keep it so, or allow members?
2. Changing a model that already has results (a new face or search model version) has no admin operation or re-run yet; until it is designed, the worker's models stay fixed. Acceptable for Phase 4?
3. Face thresholds (suggest at similarity 0.50, keep faces of 24 px or more) are starting values. Tune them with a local script that reports only scores and counts?
4. Grouping runs every 6 hours when there are new faces; there is no "group now" button. Enough?

Decided: years from 1997 with no upper limit; captions in English only for now. On 2026-12-13: roles and shared sets, plain HTTP ("Other decisions"); the search model ("AI rules"); moves on Windows ("Moving a file"); local files do not follow a moved photo ("Two roots").
