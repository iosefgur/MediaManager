# Architecture

The API contract is `openapi.yaml`, live events are in `events.md`, and the database is `db/migrations/`. This file holds what those cannot say. Comments in the SQL explain individual columns.

## Shape of the system

**Now (until the user approves NAS writes):** everything runs on the family PC. PostgreSQL, the API (with its job runner, called the "NAS runner" below for where it will run later, and the file watcher) and the AI worker run there and read the photo library over SMB, read-only: the source folders the admin chose ("Sources"), the first of them the NAS share `MM_LIBRARY_ROOT`. Everything the app creates is stored on the PC under `D:\MediaManagerData\private\`: the database, previews and the screen cache, the map file, logs, `.xmp` sidecars, and derived files (see "Two roots"). Nothing is written to the NAS. The app is unavailable while the PC is off; the target hosting below removes that limit.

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
| Accounts | `users`, `sessions`, `stream_links` (0017), `workers`, `app_settings` (one row), `audit_log` |
| Library | `sources` (source folders, 0016), `assets` (content), `asset_files` (locations), `folders` |
| Sync | `scan_runs`, `scan_issues`, `scan_assets`, `fs_batches`, `fs_operations`, `suppression_tokens` |
| Jobs | `job_types`, `jobs` |
| Dates and places | `asset_dates`, `asset_locations` (claims), `places` |
| Organising | `tags`, `asset_tags`, `sets`, `set_items`, `saved_views`, `user_asset_state`; undo: `changes`, `asset_tag_changes`, `set_item_changes`, `video_person_changes` (0020) |
| People | `persons`, `faces` (faces in videos 0022), `face_clusters`, `face_rejections`, `video_people` (0020) |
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
| A claim leases at most the jobs asked for, each to one caller | `claim_jobs` locks the ids once with `SKIP LOCKED` in an initplan (0019); test `16_claim_jobs_limit.sql` forces the plan that broke it |
| AI results come from the active model of their kind; only an unused active model may be replaced | `use_ai_model` (0013), called by the API on claim; completion checks the model again |
| A group's suggested name always follows the person the matching face is confirmed as now | `face_clusters.match_face_id` points to the face, not the person (0014) |
| Regrouping faces does not change their revision | Trigger `faces_revision` fires only for the box, embedding, model and person columns (0013) |
| At most one active admin; one running scan | Partial unique indexes |
| An asset is an image or a video, and its type never changes; video columns only on videos; a video MIME type exactly on videos; `read_error` codes of its type | Checks `assets_asset_type_check`, `assets_video_columns_check`, `assets_video_orientation_check`, `assets_mime_kind_check`, `assets_read_error_check`, trigger `assets_type_fixed` (0017) |
| Videos get no search embeddings, AI descriptions or AI tags, and no `detect_faces`, `embed_image`, `describe_image` or `answer_question` job (faces of videos since 0022, below) | Triggers `*_image_only` (0017; `jobs_image_only` without `suggest_people` since 0022); code leaves videos out first ("Videos") |
| A face has a time in the video exactly when it is on a video, with a track; a video face is never in a group; `video_faces_at` only on videos; `sample_video_frames` and `detect_video_faces` only for videos, keyed `asset:<id>`, the second with 1 to 400 frames | Trigger `faces_media_kind`, checks `faces_video_check`, `faces_video_ungrouped_check`, `assets_video_faces_check`, `jobs_video_faces_key_check`, `jobs_video_frames_check`, trigger `jobs_video_only` (0022) |
| A person with a confirmed face in a video is confirmed in it, and stays so while the face is; a confirmation from faces goes with the last such face; a person removed from a video is never suggested for its faces | Triggers `faces_video_people`, `video_people_keep_faces`, `video_people_face_suggestions`, `faces_check_person`, `merge_persons` (0022) |
| Groups and photo suggestions never use video faces | Check `faces_video_ungrouped_check`; `suggest_face_clusters` compares groups with photo faces only (0022); the rest in code ("Faces in videos") |
| A stream link is for one video, one session and one kind (`original`, `playback`), lasts at most a day, and dies with its session | Foreign key with cascade, checks, trigger `stream_links_video` (0017, kind 0018) |
| Only videos have a playback copy, which is either made or failed; `make_playback` jobs only for videos | Check `assets_playback_check`, trigger `jobs_video_only` (0018) |
| People of a video: only on videos, never a merged person, one row per video and person; a guess has no decider and comes from at least one photo; the rule never overwrites or deletes a decision; a removal goes with its person, a confirmation keeps the person from being deleted | Primary key, checks `video_people_*_check`, triggers `video_people_check`, `video_people_protect`, `video_people_keep_decisions`, foreign key with cascade (0020) |
| A place borrowed from nearby photos only on videos, at most one per video, lowest of all claims and always approximate; a person's rejection stays | Trigger `asset_locations_video_only`, index `asset_locations_one_borrowed`, check `asset_locations_source_status_check`, `apply_asset_location`; `borrow_from_photos` writes only `auto` rows (0020) |
| Changes near a video queue its recompute in the same transaction | Triggers `assets_queue_borrow`, `faces_queue_borrow` (0020); `borrow_from_photos` jobs only for videos or `library` (`jobs_borrow_video_only`, `jobs_borrow_key_check`) |
| Every folder, file, scan, file operation and token belongs to one source and never changes it; a subfolder, a file and a folder scan are in the source of their folder; one root folder per source; a move or undo never crosses sources | `source_id` with composite foreign keys `(folder_id, source_id)` and `(parent_id, source_id)`, triggers `folders_source`, `asset_files_source`, `scan_runs_source`, `fs_operations_file_root`, index `folders_one_root` (0016) |
| Sources in use never overlap (equal, inside, containing); a source row is never deleted; a source is not removed, moved or rescoped while it is scanned or has a pending file operation; its output folder never changes | Unique `path_key`, trigger `sources_guard` (advisory lock), foreign keys from `folders` (0016, scope 0021) |
| Files of a removed source are hidden | API code only: the visibility condition in "Sources" |
| Whether a folder is in its source's scope always matches the source's scope and the folder's path, through renames and scope changes, and cannot be written by hand | `folders.in_scope`, triggers `folders_source_scope`, `sources_scope`, function `mm_in_scope` (0021); hiding its files is the visibility condition in "Sources" |
| A scan records only photos it created while it ran, once each, with the kind matching `replaces_id` | Primary key and trigger `scan_assets_guard` (0015) |
| Known values in `assets.read_error`, `fs_operations.error_code`; the shape of `asset_locations.evidence` | Check constraints (0008) |
| Roles, private saved views, selections, paths inside the library root | API code only |

Code that replaces AI or rule results must limit itself to rows `WHERE decided_by IS NULL`. The triggers are a safety net: they abort the transaction.

## Library rules (nas-sync-engineer)

**Scope.** The library is a set of source folders ("Sources"). The first source, the photo library from before sources, has `scope: year_folders`: every top-level folder whose name is a four-digit year from `first_year` (1997) on, with no upper limit, so a new year is picked up by the next scan, or a range of years `YYYY-YYYY` whose first year is from `first_year` on (since 0021); other top-level folders, and files at the root, are ignored. A source with `scope: everything` (the default for new ones) takes every folder below it. Files already imported from outside the scope are hidden, never missing ("Sources", Scope). Images and videos are imported, in every source ("Videos"); other files are skipped. The rules below are for one source folder; its local root follows them with the differences in "Two roots".

**Reconciling a file.** Skip hashing if `byte_size` and `mtime_ns` are unchanged. Otherwise hash it, then:

- *Known path, new content:* point the existing `asset_files` row to the asset with that hash. If the asset must be created, set `replaces_id` to the previous asset and call `carry_forward_user_data(old, new)` in the same transaction, before storing metadata.
- *New path, known hash:* if a file of that asset is gone from disk, this is a move: update that row (prefer the same file name). Otherwise it is a duplicate: add a row.
- *`[Originals]` pair:* `P/[Originals]/X` and `P/X` with different content: set `derived_from_id` on the edited photo, kind `earlier_edit`. If its `replaces_id` points to that same original, clear it; "made from" says more.
- *Missing:* decide only when the scan of that scope has finished. If the root cannot be read or is empty, or more than 1,000 files would become missing, fail the scan and mark nothing, unless `allow_mass_missing` is set. Assets are never deleted. All of this is per source (and per root): only files of the scanned source can become missing, and a move is recognised only between files of the same source and root.
- *Path collision* (two names on the NAS that differ only in case or Unicode form): keep the first, record a `path_collision` issue.

**Hidden originals.** Files in `[Originals]` folders (and below) are imported, hashed and paired as above, but users never see them (agents.md). The database marks them with the generated `in_originals` columns; the API applies the rules in `openapi.yaml` ("Hidden originals"). For a photo that is hidden (every file has `in_originals`), queue `extract_metadata` and `make_previews` as usual, but no AI job (`detect_faces`, `embed_image`, `describe_image`) and no `suggest_people` or `suggest_places`: an original is a near-copy of its edited photo and would double faces, people counts and questions. If a hidden photo becomes visible (its folder is renamed, or the admin moves a file out), queue the AI jobs then. Hidden videos follow the same rules; a video never gets AI jobs, hidden or not.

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

**Photos that cannot be shown.** A scan only lists and hashes files, so it never writes the `corrupt_image` scan issue. When `make_previews` cannot decode the image (`corrupt_image`, or `image_too_large` over the pixel limit), it sets `assets.read_error` and fails with the same code, without retry. When `extract_metadata` finds that neither Pillow nor libvips can open the file, it still stores the dates from the file and folder names, sets `read_error = 'corrupt_image'` if `previews_at` is null, and finishes normally. `make_previews` clears `read_error` when it succeeds. I/O errors are retried and never set it. A change of `read_error` sends `asset.changed` with aspect `previews` or `metadata`. Clients see `read_error` on every photo, filter with `unreadable: true`, and get 404 `image_unreadable` for rendered images. Videos use `corrupt_video` in the same way ("Videos").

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
| `MM_LIBRARY_ROOT` | `\\nas\photos` (set in `config.local.psd1`) | Since 0016 only the seed of the first source's path, read once ("Sources", "Start-up") |
| `MM_LIBRARY_WRITABLE` | `false` | True only after the user confirms a backup and approves NAS writes. One switch for every source |
| `MM_DATA_DIR` | `D:\MediaManagerData\private\data` | Previews, screen cache, uploads in progress, map file, logs |
| `MM_OUTPUT_ROOT` | `D:\MediaManagerData\private\output` | The app's own files. Default `<MM_DATA_DIR>/output` |

At startup the server refuses to run if the output root and the library root contain each other, and checks that it can create and delete a file in the output root. If the output root later cannot be written, requests that write there answer 409 `output_unavailable`.

**Layout of the output root.**

- `files/<relative folder>/<file>`: the local root. Derived files (`<name>_<tool>.<ext>`), each with its own sidecar `<file>.xmp` beside it. Relative paths have the same form as library paths.
- `sidecars/<relative path of a library file>.xmp`: the sidecars of library files while the library is read-only.

They are separate trees because a library file and a local file may have the same relative path (a file of that name can appear on the NAS later), and their sidecars must not overwrite each other.

With several sources (0016) each source has these two trees under `<output root>/<sources.output_dir>/`. The first source has `output_dir` `''`, so its trees stay `files/` and `sidecars/` and nothing on disk moves; every later source has `sources/<id>/files/` and `sources/<id>/sidecars/`. The trees never nest (`sources/` is neither `files/` nor `sidecars/`), so two sources with the same relative path cannot collide, and a local scan of `files/` never reads another source's tree. `output_dir` is fixed when the source is made and never changes, so local files stay where they are when a source is removed, brought back or pointed to a new path. In the rest of this section "the library" means the source folder, and "the local root" the source's `files/` tree.

**One resolver.** Every file the app opens goes through one function that takes `(source, root, relative_path)` and returns a path checked to stay inside that root of that source (the source's `path`, or `<output root>/<output_dir>/files`). Writes to the library root are refused unless `library_writable` is true, so a bug cannot write to the NAS.

**Derived files** (`createDerivedAsset`):

1. Source copy: `file_id`, or the first present visible copy, library copies first, lowest ID first.
2. Target root: `library` if `library_writable` is true and the source copy is a library file; otherwise `local`. The target folder is the source copy's folder (`folder_id`, and its path in the target root).
3. Stream the upload to `<data_dir>/uploads/<uuid>.tmp`, hashing it with BLAKE3 as it arrives. If the hash is already an asset: delete the upload, 409 `already_exists`.
4. Name: `<stem>_<tool><ext>`, then `_2`, `_3` and so on, until no `asset_files` row of either root (present or missing) has that path, and no file of that name exists in the folder in the target root. Under `lock_paths(<relative path>)` (one key for both roots, so two requests cannot choose the same name), insert the pending `create_file` operation with `dest_root`, `dest_path`, `content_hash` and `detail` `{"derived_from_id", "derivation_kind"}`, and commit.
5. Create the mirrored folders if needed, move the upload to `.mm-<operation id>.tmp` in the target folder, flush it to disk, and rename it to the name without replacing (on Windows `os.rename` never replaces).
6. One transaction: insert the asset (`derived_from_id`, `derivation_kind`) and its `asset_files` row with `root`, enqueue `extract_metadata` and `make_previews`, set the operation `done`, notify `asset.changed` (`files`) for both photos.

Recovery is as in "Creating a file"; delete uploads older than a day at startup. The derived photo is an ordinary visible photo.

**Scanning the two roots** (nas-sync-engineer). A scan of a source reads the source folder, then its local root. A folder scan (`folder_path`) reads that folder in both roots of its source. The watcher watches only source folders on the server's own disks ("Sources"): local files change only through the app, and the scan checks them. In the local root:

- The rules of "Reconciling a file" apply within the root. A move is recognised only within one root; a scan never changes a file's root. If somebody copies a local file onto the NAS by hand, it becomes a second file of the same asset (a library file); `listDuplicates` does not report the pair.
- The year rule does not apply (every local path mirrors a library folder anyway). Skip `.mm-*.tmp`, `*.xmp` and files that are neither images nor videos. Create missing `folders` rows as for the library.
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

## Sources

The admin adds and removes source folders inside the app, with a browser of the server's folders (decided 2026-12-22). Every source is read-only, like the library before it (`library_writable` stays off), and everything the app makes for it stays on the server's disk ("Two roots"). Migration 0016.

**Model.** One `sources` row per folder. The library from before becomes the first source (`scope: year_folders`, `first_year` 1997, `output_dir` `''`, `path` null until the server starts). Each source has its own folder tree with one root folder (`parent_id` null, name `''`, made by trigger `sources_root_folder`), and paths stay relative to the source, so every existing path, path key, event tag and search result of the library is unchanged. `folders`, `asset_files`, `scan_runs`, `fs_operations` and `suppression_tokens` carry `source_id`; existing rows got the first source as a constant default, without rewriting the tables. A subfolder, a file and a folder scan take the source of their folder; a file or folder never changes its source, so a move or rename to another source fails on the foreign key (`moveFiles` answers 409 `other_source` before that). For scans and file operations the source must be named: it comes from the file or the undone operation, otherwise the caller passes it. While only one source exists, `mm_only_source()` supplies it, so callers written before sources keep working; once a second source exists, a caller that names none fails with a NOT NULL error, never with a wrong source. Code must always name it.

**Removing and bringing back.** `deleteSource` sets `removed_at`; nothing is deleted, and the row stays for ever (`folders` refers to it). Adding the same folder again (same `path_key`) clears `removed_at` on the same row, so its folders, files, photos and everything people added come back. Only sources in use must not overlap: the folder of a removed source may be inside a new source; it then cannot come back until that source is removed (409 `source_overlap`). If the new source holds the same files, scanning it finds known content: each becomes a new file of the existing photo (a copy, not a move, because moves are recognised only within one source), so the photo is visible again with its tags, faces and sets, and no scan reports it as new.

**Visibility.** A file is shown only if it is not hidden as an `[Originals]` copy, its source is in use, and its folder is in the source's scope (0021, "Scope" below):

```sql
NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
AND f.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)
```

A folder is shown when it is not hidden, its source is in use, and it is in scope or is a source's root (the root of a `year_folders` source has `in_scope` false, for the files directly in it, and is still the top of its tree):

```sql
NOT d.in_originals AND (d.in_scope OR d.parent_id IS NULL)
AND d.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
```

Every place that applies the "Hidden originals" rules with `NOT in_originals` adds the rest (API filters, folders, search, map, duplicates, people and face counts, `getAsset`, images, streams; `backend/sync/visibility.py` `is_hidden`; `backend/ai` and `backend/core` where hidden photos get no AI job). Keep it in one helper per package. It writes nothing per file: on the dev PC with 110,000 synthetic files, counting visible photos took 49 ms with the source condition and 47 ms without, and a page of the timeline keeps its index scan; a stored flag per file would have cost 10 to 16 s of index writes for each removal or return. The scope part is a hashed subplan over the partial index `folders_out_of_scope` (empty while every source takes everything): with 132,000 synthetic files, 10,800 of them out of scope, a full count took 150 ms with it and 143 ms with a flag per file, and a page of 200 took 2 ms. Write it with `NOT IN` exactly as above: `folder_id IN (SELECT id FROM folders WHERE in_scope)` planned a page 15 times slower. Folders of a removed source are 404 like hidden folders, and `folder_children(NULL)` (the top level) lists only sources in use with a path. Jobs already queued for photos of a removed source may still run; that is harmless. When a source comes back, its photos already have their results; queue only what is missing, by the rule of `requeue` (`backend/core/cli.py`), never the whole source again.

**Scope** (0021, decided 2026-12-27). A source keeps only the files in its scope; files outside it are hidden, never deleted and never marked missing.

- *The rule* (`mm_scope_year`, `mm_in_scope`). `everything`: every folder. `year_folders`: a top-level folder whose name is a year `YYYY` from `first_year` on, or a range `YYYY-YYYY` (both four ASCII digits, the second not earlier than the first) whose first year is from `first_year` on, and everything below it; nothing else, and no file directly at the root. `1996-1998` is out with `first_year` 1997. Python mirrors it in `backend/sync/paths.py` (one function, the same cases as `db/migrations/tests/18_source_scope.sql`).
- *Stored per folder.* The rule depends only on a file's folder, so `folders.in_scope` holds it (for a root, whether files directly in it are in scope). Triggers keep it right: `folders_source_scope` on every folder write (a rename reaches the folders below through the cascaded `parent_path`; a direct write is recomputed), and `sources_scope` after a change of `scope` or `first_year`, which rewrites only the folders whose answer changes, in that transaction. A file is in scope when its folder is, so moves, new files and scans write nothing for it. With 132,000 synthetic files in 3,700 folders a scope change took 30 to 150 ms; a flag per file took 2.2 s to hide 10,800 files and 15 s to hide 54,000.
- *Hidden everywhere.* Out-of-scope files drop out wherever the visibility condition applies: lists, counts, search, timeline, map, folders (404 like hidden folders; not in `listFolders` or its totals), people and face counts, groups, questions, suggestions, images and streams, and AI jobs. Faces, people, tags, sets and everything else on them are kept. Local files mirroring an out-of-scope folder are hidden with it. A photo with another visible copy stays shown.
- *Applies at once.* `updateSource` with a new `scope` or `first_year` hides and shows in its own transaction; no scan is needed for that. Widening also queues a scan of the source, to import folders never read before; narrowing queues none. When photos come back, queue only what they miss, by the rule of `requeue`, as when a source comes back. Jobs already queued for photos that become hidden may still run; that is harmless. The guesses of hidden videos (`video_nearby_photos`, 0020) are left as they are: a video and its nearby photos share a folder, so they are hidden and shown together.
- *Preview* (`previewSourceScope`, `source_scope_preview`). Before saving, the app shows how many images and videos the new scope would hide and show again: photos that have, or would have, a present visible file, counted like the default list (`missing: false`). Computed when asked from the source's folders and the files of the folders that change: 180 ms for 10,800 photos, 540 ms for 54,000 on the dev PC. With the current scope everything is 0; a preview with `everything` gives, as `show_*`, the photos hidden by the current scope.
- *Not while scanned.* `sources_guard` refuses a scope change while a scan of the source runs or one of its file operations is pending (SQLSTATE 55006), as for a new path, because the scan decides about missing files with the scope it read.

**Comparing source paths** (backend-core-dev, one function used by `createSource`, `updateSource` and `browseServerFolders`). Run it in a worker thread with a 10 s limit: a host that does not answer can block a Windows call for half a minute.

1. Accept only absolute paths: `X:\...`, `\\host\share\...`, or `/...` on Linux. `/` counts as `\` on Windows; `\\?\` and `\\?\UNC\` prefixes are removed. Refuse relative paths, `.` and `..` parts, device paths (`\\.\`), control characters, `:` after the drive, and parts that end in a dot or space (Windows drops them, so the name would mean another folder). 422.
2. Resolve with `os.path.realpath(strict=True)` on the existing folder: it follows links, junctions and `subst` drives, and gives a mapped network drive as its share (`Z:\Pics` becomes `\\nas\family\Pics`). If the result still starts with a network drive letter, replace it with `WNetGetConnectionW`. Mapped drives belong to one logon session, so only the share form works when the server runs as a service or another user. Then check that it is a folder the server can list (409 `path_unavailable`, `details.reason`).
3. `path` is that result without a trailing separator (a drive root stays `D:\`).
4. `path_key`: `/` separators, no trailing one, a drive root as `d:`, a share as `//host/share`; on Windows NFC and `str.casefold()`, because NTFS and SMB compare names without case (and the host name too); on Linux NFC only, case kept. The database checks the form (`^(//[^/]+/[^/]+|[a-z]:)?(/[^/]+)*$`).
5. A contains B when B's key equals A's or starts with A's key and `/`. The database refuses overlapping sources in use (`sources_guard`, SQLSTATE 23P01; the API answers 409 `source_overlap` or, for the same folder, `already_exists`).
6. Names a string cannot match: one NAS reached as `\\NAS`, `\\nas.local` or `\\192.168.1.50`, or one share mapped twice. As a second check the API compares `os.stat(...).st_dev` and `st_ino` of the new folder and its parents with those of each source root and its parents, where `st_ino` is not 0 (SMB reports the server's file IDs; Samba gives inode numbers). Not every alias is caught; the admin sees the full path of each source.
7. Refuse a folder that is inside or contains `MM_DATA_DIR` or `MM_OUTPUT_ROOT` (after step 2), with `details.reserved: true`. `D:\MediaManagerData` and `D:\` are refused this way.

**Scope and rules per source** (nas-sync-engineer). `year_folders` reads only the top-level year and range folders in scope ("Scope" above) and no file at the root; `everything` reads every folder, with the same skip rules at every level (`is_ignored_dir_name`: `@...`, `.`-names, recycle bins). A scan never lists or opens a folder out of scope. The missing check (`_scope_sql`) adds `af.source_id = :source` and decides only about files in scope, `af.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)` (instead of a pattern on the path), also for a folder scan, so files out of scope are never marked missing; a folder scan of a folder out of scope reads and decides nothing. A root that cannot be read always fails the scan (`library_unavailable`), with or without `allow_mass_missing`, as now; an empty root fails only if the source has present files in the database, so a new, still empty folder can be added. Dates from folders and `event` tags read the path relative to the source: the Year/Month/Day rule starts at the first folder whose name is a four-digit year or a range of years (0021), and the event rule skips that folder and a month folder directly below it. A range folder gives no year by itself (a date needs a year folder or a date in a name below it); its subfolders are events. In a `year_folders` source the first folder is always the year or range, so results in year folders stay exactly as now (search scenarios). Dates and tags already stored for files below a range folder change only when they are derived again. The file-type rule is one rule for every source: images and videos (0017, "Videos").

**Watcher.** Only sources on the server's own disks are watched (`GetDriveTypeW` `DRIVE_FIXED` or `DRIVE_REMOVABLE` for the resolved path; a share never). Network shares are not watched (decided 2026-12-22; `MM_WATCH_POLLING` is dropped) and are checked by the weekly scan or "Check for new photos". The watcher starts and stops with each source, queues `folder:<source id>:<path key>`, and checks suppression tokens with the source.

**Availability.** The API probes each source in use in the background every 60 s, at most one probe per source at a time, 3 s each (`Status.unavailable_source_ids`, `library_available`, `status.changed` when it changes). An unreachable source keeps its photos with previews; scans of it fail without marking anything missing.

**Moves.** Within one source only. `lock_paths` keys ignore the source, so the same relative path in two sources shares a lock: that only makes one wait. Recovery resolves each pending operation in its own source.

**Start-up and settings.** The database wins. At start, if the first source has no path and `MM_LIBRARY_ROOT` is set, the server makes it canonical and stores it (once; this is also how a new install gets its library). After that `MM_LIBRARY_ROOT` is not used; if it is set and differs from the first source's path, the server logs one warning. `config.local.psd1` `LibraryRoot` therefore only seeds the first start. `MM_FIRST_YEAR` is replaced by `sources.first_year`; `MM_LAST_YEAR` is dropped (no upper limit). A source with no path is not listed and its scans fail with `library_unavailable`.

**Later on the NAS.** Source paths are paths of the server. When the server moves to the NAS, every source path is wrong until the admin points it again with `updateSource` (the folder browser then shows the NAS's folders, Linux paths, `MM_BROWSE_ROOTS` mounted into the container). Until then their scans fail without marking anything. File IDs, photos and the local trees (they go with the data folder) are kept. A source on a PC disk that the NAS cannot reach stays unavailable, or the admin removes it.

**Who does what.** Adding, changing and removing sources and browsing the server's folders are admin only: they choose what the server reads. `createSource` queues `scan_library` `source:<id>` with `{"source_ids": [id]}` and `created_by` the admin; `updateSource` queues the same after a new path or a wider scope (not after a narrower one). Removing, and changing the path or scope, check for a queued scan of the source (409 `already_running`); the database refuses a running scan or a pending file operation (SQLSTATE 55006; 409 `already_running` or `conflict`). `previewSourceScope` is admin only too and changes nothing. Each change writes an `audit_log` row (a scope change with the four counts of the preview, computed in its transaction) and sends `source.changed`; removing and bringing back, and a scope change that hid or showed any photo, also send `resync` (`source`).

## Scans: schedule and report

Photos added to the NAS or changed there by other programs are found by a whole-library scan, run once a week or when someone asks. The watcher stays off on the NAS share. A scan only reads; it is not a change of a photo file ("Roles"), so members may start one. Decided 2026-12-22.

**Schedule** (backend-core-dev, `backend/api/app.py`). Since 0016 the week counts per source, from the last completed whole scan of that source, not from the server start, so a server that is restarted often still scans, and a source that is often unreachable (a USB disk) does not hold the others back. While `MM_SCAN_SCHEDULE_ENABLED` is true, the API process checks 2 minutes after start and then every hour. A source in use with a path is *due* when:

- it has no `scan_runs` row with `folder_id IS NULL`, status `completed` and `finished_at` within the last `MM_SCAN_INTERVAL_DAYS` (default 7; replaces `MM_SCAN_INTERVAL_MINUTES`);
- and no whole scan of it, of any status, started in the last 24 hours, so a scan that fails (`library_unavailable`, `too_many_missing`) is tried once a day, not every hour.

If any source is due, no `scan_runs` row is `running` and no `scan_library` job (any key) is `queued` or `running`, it queues one `scan_library` (`dedupe_key` `library`, payload `{"source_ids": [the due sources, in ID order]}`, no `scan_run_id`; the job makes each `scan_runs` row with `started_by` null). Never enqueue onto a running job: `enqueue_job` would make it run again. With the first source alone this is the rule from before.

The interval is a server setting, not part of the contract. A failed weekly scan is visible to the admin in `listScans`.

**Who starts a scan** (`startScan`). The admin as before. A member every source or one whole source (`source_id`): `folder_id` other than null or `allow_mass_missing: true` is 403 `forbidden` (checked first). A scan running, or any scan job queued (schedule, a new source, another request), is 409 `already_running` with `details.scan_id` (null if only queued); the app says a check is already under way and shows its progress. Scan issues (`listScanIssues`) and the scans list stay admin only: they hold file paths and are for checking the import.

**Every source** (`startScan` without `source_id` and `folder_id`). As before, the API makes the first `scan_runs` row (the source in use with the lowest ID) in the request, so the answer is a `Scan`, and queues `scan_library` (`dedupe_key` `library`) with `{"scan_run_id": n, "source_ids": [the other sources in use, in ID order]}`. The job scans that row, then for each further source that is still in use makes a new row (same `started_by` and `allow_mass_missing`) and scans it. A source that cannot be read gets its own failed row (`library_unavailable`) and the job goes on. The rows are ordinary scans: `scan.changed`, `scan_assets` and `getScanReport` work per row, and the `resync` (`scan`) follows each one.

**Recording** (nas-sync-engineer, `backend/sync/scanner.py`). When a scan creates an asset (`_new_asset`), it inserts `scan_assets (scan_run_id, asset_id, kind)` in the same transaction, with `ON CONFLICT DO NOTHING`: `added` when `replaces_id` is null (new content at a new path), `changed` when it is set (new content at a known path; user data carried over). Nothing else is recorded: a new copy of a known photo, a move, a restored or missing file, or a path overwritten with content the library already has. This holds for both roots and for folder scans. Rows are kept as long as their scan; a row with its indexes is about 100 bytes, so a first import of 110,000 photos is a few MB. Scans from before 0015 have `photos_recorded = false` and their counts are unknown (null in `listScans`, 0 in reports).

**Report and filter** (backend-core-dev). Unchanged by sources, apart from three additions (0016): `by_source` groups the same counts by `scan_runs.source_id` of the recording scan (each photo has exactly one `scan_assets` row, from the scan that created it, so the parts add up to the totals); `found_by_scans.source_id` adds `AND r.source_id = :source` to the `EXISTS`, joined to `scan_runs` by its primary key; `last_full_scan_at` is the oldest, over the sources in use, of each source's newest completed whole scan (null if one never completed), so "Last checked 3 days ago" is true of every source. `getScanReport(after)` covers finished scans (status other than `running`; failed and cancelled scans may have added photos) with `after < id <= through`, where `through` is the newest finished scan. Only one scan runs at a time and IDs increase, so the running scan has the highest ID and is never inside a range the report returns. Without `after` the range is the newest finished scan alone. `AssetFilter.found_by_scans` is one `EXISTS` on `scan_assets` (`scan_assets_asset`, `asset_id, scan_run_id`) with the range, and for `kind: changed` also `NOT EXISTS` of an `added` row in the range, so each photo counts once and added wins. Counts are the filter's count with the default conditions (visible, not all missing), computed when asked, never stored: a photo whose file later goes missing drops out. One query gives both counts and `photos_processing`, an `EXISTS` on `jobs` (`jobs_asset`) for live jobs of `extract_metadata`, `make_previews`, `derive_tags`, `detect_faces`, `embed_image` and `suggest_people` (not `describe_image`, which waits until captions are built, and not `write_xmp`). AI jobs exist only after previews and are queued in the transaction that stores them, so there is no gap in which a photo looks done. `listScans` adds `photos_added` and `photos_changed` per finished scan of the page, the same count with the range of that one scan. Searching filters: the scenario tests (agents.md section 8) run after this change, and `found_by_scans` gets scenarios of its own (exact counts and files, including a hidden original, a photo whose file is gone and a photo both added and changed).

**Events.** `scan.changed` now goes to everyone: the payload has counts and a folder ID, no paths. A `scan.changed` that is not `running` is the client's cue to call `getScanReport`. The `resync` (`scan`) at the end is unchanged.

**App** (desktop-ui-dev). "Check for new photos" for every user, disabled with progress ("12,345 files checked") while a scan runs. The client remembers, per server and user, the highest `through_scan_id` it has reported. At start, and after each `scan.changed` that ended, it calls `getScanReport(after = remembered)`; on the first start (nothing remembered) it calls without `after`, remembers `through_scan_id` and shows nothing. If `photos_added + photos_changed > 0` it shows "12 new photos, 3 changed - Show" and remembers `through_scan_id` once the user opens or closes the notice, so a notice not yet seen grows with the next scan. "Show" opens `queryAssets`/`getTimeline` with `{"found_by_scans": {"after": after_scan_id, "through": through_scan_id}}` as a normal photo list, and can add "still processing N" from `photos_processing` (with "waiting for the AI computer" while `Status.worker_online` is false). A scan the user started that fails says so from `Scan.error` (`library_unavailable`: the photo library cannot be reached). The admin's scans list shows `photos_added` and `photos_changed` with "Show" (`after` = ID − 1, `through` = ID). `last_full_scan_at` can say "Last checked 3 days ago".

## Videos

Decided by the user on 2026-12-22; migration 0017. Videos are imported in every source next to photos and are treated as photos wherever nothing here says otherwise: identity, moves, duplicates, missing files, hidden `[Originals]` copies, sources, scans and their report, rule tags, tags by people, dates, places, ratings, favourites, sets, family descriptions, saved views, timeline, selection, undo, sidecars. They get no AI, except faces since 2026-12-28 (migration 0022, "Faces in videos"). Since 2026-12-24 (migration 0018, replacing "videos play only in the outside player") the app plays a video inside the app from a playback copy the server makes once ("Playback copies", "Playing in the app"), and in the outside player on a double-click ("Playing").

**File types** (nas-sync-engineer, `backend/sync/paths.py`). Lower-case extensions and the MIME type stored in `assets.mime_type`:

| Extensions | MIME type |
|---|---|
| `mp4` | `video/mp4` |
| `m4v` | `video/x-m4v` |
| `mov` | `video/quicktime` |
| `3gp` | `video/3gpp` |
| `avi` | `video/x-msvideo` |
| `mkv` | `video/x-matroska` |
| `mts`, `m2ts` | `video/mp2t` |
| `wmv` | `video/x-ms-wmv` |
| `mpg`, `mpeg` | `video/mpeg` |

`mpeg` is added because it is the same format as `mpg`. Not imported: camera side files such as `.thm` and `.lrv`, `.vob` and everything else. The scanner sets `asset_type` from the extension of the file that creates the asset; the type never changes (`assets_type_fixed`), and a video MIME type goes with `asset_type = 'video'` and nothing else (`assets_mime_kind_check`). The ignore rules, the hidden `[Originals]` rules and pairing (`P/[Originals]/X.mov` with `P/X.mov`) are the same as for photos.

**Identity.** BLAKE3 of the whole file, read in chunks, never held in memory, skipped when size and mtime are unchanged. Hashing reads every byte once: a 1 GB video takes 30 to 55 s over SMB at the measured 18 to 33 MB/s. The first scan after this change reads every video of every source once; it holds the one scan slot for as long as that takes. The number and total size of the videos in the library are not known yet (see "Open questions"). That first scan records every video as `added`, so the notice says, for example, "2,000 new videos" once.

**Settings** (backend-core-dev, `MM_` prefix):

| Setting | Default | Meaning |
|---|---|---|
| `MM_FFMPEG` | `D:\MediaManagerData\tools\ffmpeg\bin\ffmpeg.exe` | ffmpeg, for poster frames and playback copies |
| `MM_FFPROBE` | `D:\MediaManagerData\tools\ffmpeg\bin\ffprobe.exe` | ffprobe, for metadata |
| `MM_VIDEO_TIMEZONE` | the server's own time zone | IANA name used to turn the UTC creation time of MP4 and QuickTime files into local wall-clock time (Python's `zoneinfo` needs the `tzdata` package on Windows) |

At start the server runs each tool with `-version` (5 s limit) and sets `Status.video_tools_available`. If both work, it queues `extract_metadata` and `make_previews` for videos whose `metadata_at` or `previews_at` is null, that have no `read_error` and no live job of that type, by the rule of `requeue` and for videos only; so installing the tools and restarting heals every video. In the same way it queues `make_playback` for videos with neither `playback_at` nor `playback_error`, no live `make_playback` job and a present file (0018); this is also the backfill of the videos imported before 0018, and the `requeue` command does the same. The tools are separate programs called with a time limit, so a crash in a decoder never takes the server down. On the NAS later, the container image adds the distribution's ffmpeg package (it needs no AVX).

**Metadata** (nas-sync-engineer, `extract_metadata`, `backend/sync/metadata.py`). `ffprobe -v error -print_format json -show_format -show_streams <file>`, 60 s limit, the file opened through the resolver, read only.

- *Size and turn.* The first video stream gives the coded width and height and the rotation (the display matrix side data, or the older `rotate` tag), normalised to 0, 90, 180 or 270 degrees clockwise. Store width and height as displayed (swapped for 90 and 270) and `orientation` 1, 6, 3 or 8 for 0, 90, 180 and 270 (checked: `assets_video_orientation_check`). Non-square pixels (DV, DVD-like MPEG-2) are displayed square: width is multiplied by the sample aspect ratio.
- *Duration and codecs.* `duration_ms` from the format's duration, else the video stream's; `video_codec` and `audio_codec` are ffprobe's `codec_name` of the first video and audio stream (`audio_codec` null without sound). Images never have these columns (`assets_video_columns_check`).
- *Camera.* `make`/`model` from the tags `com.apple.quicktime.make`/`.model`, `com.android.manufacturer`/`.model`, or `make`/`model`, into `camera_make`/`camera_model`, so the `camera_model` filter works.
- *Date* (a claim with source `video_tags`, `second` precision, one per asset like `exif`). In this order: `com.apple.quicktime.creationdate` (local time with its offset: take the local time, store the offset in `utc_offset_minutes`); then `creation_time` of the format, then of the video stream. In MP4, MOV, M4V and 3GP files that value is UTC by the file format: turn it into wall-clock time in `MM_VIDEO_TIMEZONE` and store that zone's offset at that moment. In AVI, MKV, MTS and the others ffprobe reports the value as written, which is local time: take it as it is, offset null. Ignore values before 1980, the empty values of the formats (1904-01-01 and 1970-01-01) and values more than a day in the future. AVCHD files (`mts`, `m2ts`) usually show no date to ffprobe and fall back to names. Then the claims from the file and folder names exactly as for photos; the order of claims is human, `exif`, `video_tags`, `xmp`, file name, folder (`apply_asset_date`, 0017), and a camera that writes local time as UTC shifts by the zone's offset (known limit).
- *Place* (a claim with source `video_gps`, status `auto`, one per asset like `exif_gps`, same upsert). From the tags `com.apple.quicktime.location.ISO6709`, `location` or `location-eng`, in ISO 6709 form (`+48.8584+002.2945+0035.000/`); ignore 0,0 and values out of range. A person's rejection and bulk places work as for GPS in photos (`asset_locations_source_status_check`, `undo_change`, 0017); `bulkSetLocation` must treat `video_gps` as GPS when it skips or replaces positions from the file (backend-core-dev, `backend/api/changes.py`).
- An `.xmp` beside the file is read as for photos; `write_xmp` writes sidecars of videos as for photos (`clip.mp4.xmp`).
- *Cannot be read* (ffprobe fails or finds no video stream): store the dates from the names, set `read_error = 'corrupt_video'` if `previews_at` is null, and finish normally, as for photos.
- *No ffprobe* (`video_tools_available` false or the call fails to start): store the dates from the names, leave `metadata_at` null, and fail without retry with error code `video_tools_missing`; the start-up rule above runs it again later. A time-out is an I/O error: retried, no `read_error`.
- `derive_tags` runs as for photos: season, time of day and `event` tags reach videos too.

**Poster frames** (backend-core-dev, `make_previews`, `backend/core/previews.py`). One frame becomes `thumb` and `preview`, made, stored and named exactly like a photo's, so the grid and the viewer need nothing new. The frame is taken at 1.0 s, or at 0 when the duration is under 2 s or unknown:

```
ffmpeg -nostdin -hide_banner -loglevel error -ss <t> -i <file> -map 0:v:0 -frames:v 1 -an -sn
       -vf "scale=iw*sar:ih,setsar=1,scale='min(1600,iw)':'min(1600,ih)':force_original_aspect_ratio=decrease"
       -f image2pipe -c:v png -
```

ffmpeg turns the frame upright by itself (autorotate). libvips then makes the two WebP files from the PNG in memory, as for photos. If no frame comes at 1.0 s, try 0 once; if that fails too, set `read_error = 'corrupt_video'` and fail without retry with that code. A source that cannot be read, or a time-out (120 s), is retried and sets nothing. Missing ffmpeg: fail without retry with `video_tools_missing`, as above. `make_previews` queues no AI job for a video (the trigger `jobs_image_only` would abort the transaction). There is no `screen` or `full` image of a video: `getAssetImage` answers both with the `preview` as the final image, and nothing goes into the screen cache. Known limit: frames of HDR phone videos look pale, because there is no tone mapping. One ffmpeg process decodes one frame at a time (a few hundred MB at most for 4K HEVC), started by the job runner, which runs one job at a time.

**Playback copies** (backend-core-dev, `make_playback`, 0018). The app's web view (WebView2) plays H.264 and AAC in MP4, but most videos of the library are older formats it cannot play (counted 2026-12-24: 111 DV in AVI, 720 or 768 by 576 interlaced; 23 MS-MPEG4 v2/v3 AVI; 6 MPEG-1; a few MPEG-4 Part 2). So the server makes one playback copy of every video, once, whatever its format, and the app plays only copies. The outside player keeps reading the original.

- *State* on `assets`: `playback_at` (made, like `previews_at`) or `playback_error` (`cannot_convert`, `timed_out`), never both, only on videos (`assets_playback_check`). The API shows it as `AssetSummary.playback`: `ready` if `playback_at` is set, `failed` if `playback_error` is set, otherwise `pending`; null for images.
- *File:* `<data_dir>/playback/<hash[0:2]>/<hash[2:4]>/<hash>.mp4`, on the server's own disk beside the previews, never in a source (agents.md, section 5). Kept like previews: no eviction, nothing deleted when a video is hidden. Written to `.<hash>.<job id>.tmp` in the same folder, flushed and renamed over the old copy (`os.replace`).
- *Command,* the source opened through the resolver, read only:

```
ffmpeg -nostdin -hide_banner -loglevel error -nostats -progress pipe:1 -fflags +genpts -i <file>
       -map 0:v:0 -map 0:a:0? -sn -dn -map_metadata -1
       -vf "<yadif>,scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p"
       -c:v libx264 -preset veryfast -crf 23 -profile:v high
       -c:a aac -b:a 128k -ac 2 -threads 2 -movflags +faststart -f mp4 <temporary file>
```

  `<yadif>` is `yadif=mode=send_frame:deint=all` when ffprobe's `field_order` of the first video stream is `tt`, `bb`, `tb` or `bt` (DV), and `yadif=mode=send_frame:deint=interlaced` otherwise (it changes only frames marked interlaced). The size stays the original's, with square pixels (as `assets.width`: DV 720 by 576 at 16:9 becomes 1024 by 576), rounded to even numbers; nothing is scaled down. ffmpeg turns the picture upright (autorotate) and writes no rotation, so the app never turns the video. Every video is converted the same way, phone videos in H.264 included: one rule, no format list to keep. HDR phone videos look pale (no tone mapping), as their posters.
- *Run:* a lane of its own in the NAS runner: one loop that claims only `{make_playback}`, one job at a time, while the main loop leaves `make_playback` out of its claims. So a copy, which takes minutes, never holds up moves, scans, previews or metadata, and at most one conversion runs. Lease 300 s; `heartbeat_job` every 30 s with `{"done": <seconds converted>, "total": <seconds>}` from ffmpeg's `out_time_us`; a lost lease kills ffmpeg and deletes the temporary file. Time limit: four times the duration, at least 10 minutes (2 hours if the duration is unknown).
- *Results,* in the transaction that calls `finish_job`: `playback_at = now()`, `playback_error = NULL`, `asset.changed` with `playback`. Failures: ffmpeg fails on a readable file, or finds no video stream: `playback_error = 'cannot_convert'`, `asset.changed`, fail without retry with that code; time limit: `timed_out` in the same way. Not set, so `pending` stays: missing ffmpeg (`video_tools_missing`, without retry; the start-up rule queues it again), `file_missing` and `library_unavailable` as in `make_previews`, a full or unwritable data disk (retried). A lost lease stores nothing (the file it wrote is a correct copy and is replaced by the next run).
- *Queued:* by `make_previews` for a video, in the transaction that stores the poster or sets `corrupt_video`, only if `playback_at` and `playback_error` are both null (so reprocessing posters never makes copies again); by the start-up rule and `requeue` (the backfill, see "Settings"); by `reprocessAssets` with `make_playback` (videos only, images in `skipped`), which first clears `playback_at` and `playback_error` and sends `asset.changed` with `playback` (`resync` over 200); and by `streamVideo` when the copy's file is gone (it clears `playback_at` first). `jobs_video_only` refuses the job for anything but a video.
- *Size and time.* At CRF 23, a standard-definition copy is about 1 GB per hour of video, much smaller than DV (about 13 GB per hour); HD and 4K copies are about as large as the phone's own file. On the PC (i5-6400) libx264 `veryfast` converts standard definition several times faster than real time, 4K at about real time or slower. libx264 with two threads needs about 100 to 200 MB for standard definition and up to about 1 GB for 4K. Not measured yet: verify-runner measures both with synthetic clips.

**Playing in the app** (backend-core-dev for the link; desktop-ui-dev for the shell and the viewer). The `<video>` element of the web view cannot send the session's Authorization header, and the app's content security policy allows no network address (every request goes through the Rust shell). So the app plays a stream link of kind `playback` through a custom URI scheme of its shell, `mmstream`, and the policy gains only `media-src http://mmstream.localhost mmstream:`.

- *Link* (`createStreamLink` with `{"kind": "playback"}`): as in "Playing", with `stream_links.kind = 'playback'`. Only while the copy is ready; otherwise 404 `playback_not_ready` with `details.playback` (`pending` or `failed`). No present original is needed. The name in the path is the first visible file's name with `.mp4`.
- *Each request* (`streamVideo`): the same checks of link, session, user and visibility; then, for `playback`, `playback_at` must still be set (else 404 `playback_not_ready`) and the file is read from the data folder, never through the resolver; the source need not be readable. If the file is gone, clear `playback_at`, queue `make_playback`, send `asset.changed` with `playback`, and answer 404 `playback_not_ready`. Range, HEAD, 416 and chunking as in "Playing"; `Content-Type: video/mp4`; the ETag is `"<content hash>-<playback_at in microseconds>"`, so a copy made again never matches an old `If-Range`.
- *Shell* (`frontend/src-tauri`): `register_asynchronous_uri_scheme_protocol("mmstream", ...)`. On Windows the web view addresses it as `http://mmstream.localhost/<token>/<name>`, elsewhere `mmstream://localhost/<token>/<name>`; the app builds that from `url_path` (`/api/v1/stream/<token>/<name>`). The handler accepts GET and HEAD only, and only a path `/<43 characters of [A-Za-z0-9_-]>/<name without />`; it requests `<configured server>/api/v1/stream/<token>/<name>` with the shared client, sends only the `Range` header (never Authorization, cookies or `If-Range`), and returns the status and `Content-Type`, `Content-Length`, `Content-Range`, `Accept-Ranges` and `ETag`. A Tauri response holds its whole body, so the shell asks for at most 4 MiB: no `Range` becomes `bytes=0-4194303`, `bytes=a-` and longer ranges end 4 MiB after `a`, and `bytes=-n` keeps at most 4 MiB; the media element then asks for the next part. Errors (401, 404, 409, 416) pass with an empty body; a network error is 502. The token is never logged, never put in an error text (`reqwest::Error::without_url`) and never written to disk.
- *Network.* While the server runs on the PC beside the app, the copy is read from the PC's own disk; the NAS is not involved.

`streamVideo` must still log the path as `/api/v1/stream/***/<name>` for both kinds.

**No AI** (except faces since 0022, "Faces in videos", which replaces what this paragraph says about faces, face groups, suggestions and face counts). Videos get no `detect_faces`, `embed_image`, `describe_image` or `answer_question`; search embeddings, AI descriptions and AI tags of a video are refused by the database (triggers `*_image_only`, 0017), which only catches mistakes: code leaves videos out with `asset_type = 'image'` before it queues anything. Places to change: `make_previews` and its queueing of AI jobs, `backend/core/requeue.py` (candidates), `reprocessAssets` (videos left out and counted in `skipped` for the three AI job types), `askQuestion` (409 `not_an_image`), and the AI result store in `backend/ai` (no change is expected, because no job for a video can exist; ai-pipeline-dev checks and adds a test). Face groups, name suggestions and face counts never see videos. People come to a video only through `video_people`, from the photos taken close to it, or by hand ("People in videos", 0020). Search by meaning, `listSimilarAssets` and `getWorkerImage` never involve videos. Editing (`saveEdit`, `previewEdit`, `createDerivedAsset`) is for images only: a video is 409 `not_an_image`.

**Playing** in the outside player (backend-core-dev; `createStreamLink`, `streamVideo`). On a double-click the app asks for a link of kind `original` (the default) and starts the player the user chose (VLC for now) with `http://<server>:8775/api/v1/stream/<token>/<file name>`. Plain HTTP on the home network is accepted (decided 2026-12-13); the link is the permission, because a player cannot send the app's Authorization header.

- *Link.* 32 random bytes, base64url without padding (43 characters); `stream_links` stores only the SHA-256, with the session and the video, for 6 hours (at most 24 by a check). Ending the session (sign-out, password change, disabling the user, expiry clean-up) deletes its links by cascade. The daily clean-up deletes expired links. Members and the admin may play.
- *Each request,* including every range request the player makes while seeking: one query finds the link by its hash and checks `expires_at`, the session's `expires_at`, `users.is_active` and that the video still has a visible file (the visibility condition of "Sources"). 401 for a bad link, 404 when hidden. Do not update `sessions.last_used_at` from here.
- *File.* The first present, visible copy whose source is not in `unavailable_source_ids`, library copies first, then by ID; skip a copy whose size on disk differs from `asset_files.byte_size` (the next scan will see the change). Open it read only through the resolver; never write. 404 `file_missing`, 409 `library_unavailable`.
- *Range.* One range per request, 206 with `Content-Range`; several ranges get the whole file (200); 416 `range_not_satisfiable` past the end; `If-Range` and a strong `ETag` (the content hash); HEAD answers the headers. Send 1 MiB chunks read in a worker thread; never read the whole file into memory.
- *Logs.* The token is a password for 6 hours: the access log writes `/api/v1/stream/***/<name>`, and neither server nor app logs the full URL.
- *Network.* While the server runs on the PC, a video read from the NAS crosses the network twice (NAS to server, server to the player on another computer); phone videos (10 to 20 Mbit/s) are well within the measured SMB speed, 4K at 100 Mbit/s is close to it. Once the server runs on the NAS, it crosses once.

**Lists and counts** (backend-core-dev). `AssetFilter.media_kind` (`all`, the default, `image`, `video`) is `assets.asset_type = ...`; `video` uses the partial index `assets_video_timeline`. `getTimeline` adds `video_count` per bucket and `undated_video_count` (a `count(*) FILTER (WHERE asset_type = 'video')` in the same query). `Folder.asset_count` counts photos and videos. `getScanReport`, `listScans` and `by_source` add `videos_added` and `videos_changed`, the videos among `photos_added` and `photos_changed`, from the same query. `AssetSummary` adds `duration_ms` and `playback` (0018, "Playback copies"); `AssetDetail.video` holds duration, codecs and `rotation` (from `orientation`: 1, 6, 3, 8 give 0, 90, 180, 270). Search by text finds videos like photos (tags, places, descriptions, file and folder names); since 0020 names and the person filters find them through their people ("People in videos"; since 2026-12-29 only people confirmed in them, guesses only with `include_probable_videos`); they are never in the groups that need faces (face groups) or meaning.

**App** (desktop-ui-dev; decided by the user on 2026-12-24, replacing the earlier filter default and the outside-player-only design).

- *Filter.* A control offers Photos (the default), Photos + videos, Videos: `media_kind` `image`, `all`, `video`. Every app start begins with Photos (not remembered between sessions), and the app always sends `media_kind`, `image` included. A saved view keeps its own: saving stores the current value, `image` included; opening a view uses its value, and a view saved without one means `all`.
- *Grid.* With Photos + videos, videos stand among the photos in the same order (the server's sort). A video tile looks different: its own frame (for example a dark film-strip border), a play button in the middle and the duration ("0:42") in a corner. Otherwise a video is a photo: a single click selects it, Ctrl and Shift select several, and it can be added to sets, kept by saved views and counted in the timeline. The play button on the tile opens the viewer on that video and starts playing in the app. A double-click on a video tile plays it in the outside player (photos keep their own double-click).
- *Viewer.* The poster with a play button. The button, Enter or Space plays in the app: a `<video>` with the browser's controls (seek, volume, fullscreen), the poster as its `poster`, never turned (the copy is upright), `src` the `mmstream` address of a fresh `playback` link. While `playback` is `pending`, the poster with "Getting this video ready…" and a button "Open in video player"; when `failed`, "This video cannot be played in the app" with the same button. An `asset.changed` with `playback` for the shown video fetches it again. A double-click on the video plays it in the outside player. Leaving the video pauses it and clears `src` (then `load()`), so the shell stops reading. If the element reports an error while playing (a 401 after 6 hours or a 404), make one new link and continue at `currentTime`; if that fails too, fetch the photo again and show the state above.
- *No* faces panel, "Find similar", editors or "Ask" for videos.
- *Outside player.* Set in the app's settings like the external editors (default: VLC's usual install path if it exists); if it is missing, the app says so and opens the setting. The full URL is never logged.
- Wording of counts from `getTimeline`: only photos, "120 photos"; only videos, "8 videos"; both, "128 items" (the details can add "8 videos"). The scan notice uses `videos_added`: "12 new photos and 3 videos, 2 changed". The slideshow and the screensaver send `media_kind: image`, so they skip videos. `corrupt_video` shows "This video's picture cannot be made" and still offers Play (in the app if `playback` is `ready`, otherwise the outside player). While `Status.video_tools_available` is false the admin sees "Install ffmpeg on the server to show video pictures".

**Search scenarios** (agents.md section 8). The existing scenarios have no videos and `media_kind` defaults to `all`, so their exact results must not change; they run after this change on the server and in the app. Videos are added only in new scenarios, each with exact counts and files: a tag shared by photos and a video (text search lists both, the video by tag); `media_kind` `image` and `video` with the same query and with `queryAssets`/`getTimeline` counts (`video_count`); a word that matches only by meaning (no video); a search of only names and `person_any` (no video); a video found by file name and by folder name; a hidden `[Originals]` video (never found); `found_by_scans` with a video added and one changed (`videos_added`, `videos_changed`). Since 2026-12-24 the app sends `media_kind: image` by default, so the app scenarios' expected requests gain that condition; only the user approves that change (agents.md section 8). The server's default and its scenarios are unchanged, and new app scenarios cover Photos + videos (a video among photos in date order) and a saved view with its own `media_kind`.

**Who does what.**

| Agent | Work |
|---|---|
| nas-sync-engineer | File types and MIME types, `asset_type` on insert, ffprobe metadata, date and place claims, tests with synthetic clips made by ffmpeg (`testsrc`, with rotation, creation time and location tags) |
| backend-core-dev | Settings and the start-up check, `Status.video_tools_available`, poster frames in `make_previews`, the healing queue, AI exclusions in `requeue` and `reprocessAssets`, `askQuestion` and editing refusals, `media_kind`, timeline and scan counts, `AssetSummary`/`AssetDetail` fields, `getAssetImage` rules, stream links and `streamVideo`, log redaction, clean-up, `bulkSetLocation` with `video_gps`, search scenarios on the server. 0018: `make_playback` (command, lane, heartbeats, results), its queueing (`make_previews`, start-up rule, `requeue`, `reprocessAssets`), `AssetSummary.playback`, `createStreamLink` `kind`, `streamVideo` for copies, the failure rule of `getJobSummary` |
| ai-pipeline-dev | Check that `backend/ai` queues nothing for videos and that the store refuses nothing it should accept; a test |
| desktop-ui-dev | Tiles, viewer and player launch, the player setting, the filter, wording, scan notice, slideshow and screensaver, `corrupt_video` and tool messages, app search scenarios. 0018: the filter default and order, the video tile style, play on the tile, the in-app `<video>`, the `mmstream` scheme and the policy, the pending and failed states, double-click to the outside player |

## People in videos

Decided by the user on 2026-12-25 (notes.md, "Videos: take people (and maybe place) from photos in the same folder taken close in time"); migration 0020. Videos keep every rule of "Videos" (no embeddings, AI descriptions or AI jobs; the 0017 triggers stay; faces of videos came with 0022, "Faces in videos", and confirm people there with `source: video_face`). Instead, a video takes its people, and if it has none of its own its place, from the photos taken close to it in the same folder. All of it is SQL on data the database already has, run by the NAS runner; nothing is written to files.

**Nearby photos** (`video_nearby_photos(videos)`). For a video: the images with a present, visible file (not in `[Originals]`, in a source in use, either root) in the folder of a present, visible file of the video, whose effective `taken_at` is within 30 minutes of the video's, inclusive. Both dates need a time of day (`taken_precision` `minute` or `second`): a date from a folder or file name without a time is midnight and says nothing about the hour, so such a video, an undated one and a hidden one have no nearby photos. The same folder means the same source. A video with copies in two folders looks in both. Known limits: a camera and a phone whose clocks differ by more than the window miss each other; a video stored in UTC by a camera that writes local time (see "Videos", Metadata) is shifted by the zone's offset; photos moved into another folder after the trip are not nearby.

Measured 2026-12-25 on the real database, read only: 8,773 videos, 479 of them with nearby photos (15,099 pairs); 265 videos get 559 probable people (9 different people); 6 videos without a place have nearby photos with one. Reading all of it takes 0.65 s on the PC.

**People** (`video_people`, one row per video and person).

| `status` | Meaning | Who writes it |
|---|---|---|
| `probable` | The person is confirmed on a face of at least one nearby photo (any face model, as the person filters); `decided_by` null; `photo_count` and up to 10 `evidence_asset_ids`, closest in time first | Only the rule: it adds, updates and deletes these rows and no others |
| `confirmed` | A member said yes, or added the person by hand (`source: human`), or confirmed one of the person's faces in the video (`source: video_face`, 0022) | `bulkSetVideoPeople` `confirm`; the trigger `faces_video_people` |
| `removed` | A member said no. Kept, so the rule never suggests the person for this video again | `bulkSetVideoPeople` `remove` |

- *Only confirmed people count* (decision A, changed by the user on 2026-12-29; it replaces "counting at once" of 2026-12-25, see "Guesses count only when confirmed" below). `person_ids` and `person_any` are `EXISTS` on confirmed faces (or suggested ones with `include_suggested_people`) OR `EXISTS (SELECT 1 FROM video_people vp WHERE vp.asset_id = a.id AND vp.person_id = ANY(:group) AND vp.status = ANY(:vp_status))`, where `:vp_status` is `{confirmed}`, or `{confirmed,probable}` with `AssetFilter.include_probable_videos`; the primary key serves the second. Search by names always uses `{confirmed}` (group 1), whatever the filter says, and a person is recognised as a name with a confirmed face or a video in which they are confirmed. A client of the review list tells a guess by `AssetSummary.probable_person_ids` (the person's state is one row per video, so a person of the filter in that list is only probable there).
- *People list* (`Person`, backend/api/people.py `_PERSON_SQL`). `photo_count` stays images only, `video_count` (confirmed rows) and `probable_video_count` (probable rows, never part of `video_count`) come from one more materialized step over `video_people_person` for the people of the list (rows of `status <> 'removed'`, videos with a present, visible file, as `fr` does for faces). The rows involved are a few hundred now (564 guesses), at most one per video and person, so the step adds a few milliseconds and keeps the plan of the 2026-12-24 speed fix (the faces are still read once). Never one query per person.
- *Decisions* are members' (people are database state, CLAUDE.md "Roles"). `bulkSetVideoPeople` writes the audit row, calls `start_change(audit_id, 'video_people')`, takes the rule's lock (`pg_advisory_xact_lock(hashtextextended('borrow_from_photos', 0))`), then updates or inserts the rows with `decided_by` the caller and `decided_at = clock_timestamp()`. The trigger `video_people_journal` journals each changed row in `video_person_changes`, so `undoChange` puts back exactly what it changed (a confirmation or removal of a guess goes back to the guess with its evidence, a person added by hand goes away) and queues the rule for those videos, because a guess put back may be out of date.
- *Merging* (`merge_persons`): rows move to the surviving person; if both have a row for one video, the stronger stays (confirmed, then removed, then probable; on a tie the surviving person's). *Deleting a person* (`deletePerson`): 409 `person_in_use` if they are confirmed in a video; guesses and removals go with the person (foreign key with cascade; `video_people_keep_decisions` refuses a confirmed row even then). *New content at a known path* (`carry_forward_user_data`): decisions are carried to the new video, guesses are not (the rule makes them again).
- *Sidecars* (`write_xmp`, not built yet): they never contain people of videos or a borrowed place; a video whose place comes from `same_folder_photos` gets no place in its sidecar.

**Place** (decision A; a claim in `asset_locations` with source `same_folder_photos`, status `auto` or `rejected`, at most one per video). Of the nearby photos with an effective location (`assets.lat` not null, whatever its source):

1. If they all have the same `place_id`, the claim is that place alone (`lat`, `lon` null), so it is named and moves with the place.
2. Else, if every one lies within 0.5 km of their mean point (so any two lie within 1 km; distance by the equirectangular formula, good to a few metres at this size), the claim is the mean point rounded to 6 decimals, without a place. Today this is the usual case: the GeoNames places are not imported yet (`places` is empty), so GPS positions have no `place_id`.
3. Else they disagree, and nothing is borrowed; an earlier automatic claim is deleted.

One located photo is enough. The claim is evidence-backed (`evidence.asset_ids`, up to 10, closest in time first) and always approximate (`location_is_approximate`, set by `apply_asset_location` for this source even for a point). It is the last in the order of `apply_asset_location`, after `exif_gps`, `video_gps`, `xmp` and every confirmed entry, so it never overrides the video's own position or a person's place; it stays underneath and applies again when those are retracted (an undone bulk place). `setAssetLocation` `unknown` and a bulk `unknown` reject it (`decided_by` set; the rule never touches a rejected row); `clearAssetLocation` and the undo of the bulk change make it automatic again. Clients label it "Place from nearby photos".

**The rule** (`borrow_from_photos(videos)`, all videos when null). One statement for the people and one for the place, each a set operation; it returns `(asset_id, person_id, aspect)` for every row it added, changed or deleted (`people` with the person, `location` without), so the job can send events. It takes a transaction advisory lock first, so a single video and a library run never interleave, and `bulkSetVideoPeople` takes the same lock. It runs at trigger depth 0, so the `*_protect` triggers stop any write to a decided row.

**When it runs** (job `borrow_from_photos`, NAS, priority 35, `{}`).

| Change | Queued by | Key |
|---|---|---|
| A video's effective date or precision changes (import: `extract_metadata`; a person's date) | Trigger `assets_queue_borrow`, if the video has a guess or an automatic borrowed place, or a nearby photo with a location or a confirmed face | `asset:<video>` |
| A photo's effective date, precision or place changes | `assets_queue_borrow`, for the videos near its old and its new time, only if the photo has a location (before or after) or a confirmed face, so most photos cost one index lookup | `asset:<video>` for each |
| A face is confirmed, or stops being confirmed (cleared, renamed, confirmed as someone else) | Trigger `faces_queue_borrow`, for the videos near its photo; a merge is left out (`merge_persons` moves the rows itself) | `asset:<video>` for each |
| `undoChange` of `bulkSetVideoPeople` | `undo_change` | `asset:<video>` for each |
| Anything else: files added, moved, gone, hidden or shown; a source removed or brought back; a photo's people when its faces are re-detected; a missed job | The NAS runner, at start and every 24 hours (also the backfill of the 8,773 existing videos) | `library` |

The triggers only enqueue (one `jobs` row per video, deduplicated); the work happens in the job, after the change commits. The handler (backend-core-dev, `backend/core/handlers.py`) runs, in the transaction that calls `finish_job`, `SELECT * FROM borrow_from_photos(ARRAY[asset_id])` or `borrow_from_photos(NULL)` for `library`, and publishes the events of docs/events.md. A `library` run takes about a second on the PC (measured read part 0.65 s) and holds its lock that long. It needs no worker and no model, so it runs on the NAS later as it does now.

**Who does what.**

| Agent | Work |
|---|---|
| architect-lead | Migration 0020 and its tests, this section, openapi.yaml, events.md |
| backend-core-dev | The `borrow_from_photos` handler and its events; the start and 24-hour `library` queueing; `bulkSetVideoPeople` (lock, journal, events, 404/409 rules); `AssetSummary.probable_person_ids` (`ARRAY(SELECT person_id FROM video_people WHERE asset_id = a.id AND status = 'probable' ORDER BY person_id)` for videos, `'{}'` for images); `AssetDetail.video_people`; `same_folder_photos` in `AssetDetail.location`, `setAssetLocation`, `clearAssetLocation` and `bulkSetLocation` (`backend/api/changes.py`); the person filters and names in `searchAssets` (`backend/api/filters.py`, search); `Person.video_count` and `probable_video_count` in `_PERSON_SQL`; `deletePerson` (`person_in_use`); the job summary test that lists job types; server search scenarios (below) and a timing of `_PERSON_SQL` before and after on a copy of the real database |
| nas-sync-engineer | No code change expected: `extract_metadata` already writes the date claims that queue the job, and `carry_forward_user_data` already runs on new content. Check that sync tests that list the jobs queued by an import still hold (a video with dated, located or named photos nearby now also queues `borrow_from_photos`) |
| ai-pipeline-dev | No change: the AI store never confirms faces, and regrouping (`cluster_id`) and suggestions (`suggested`) do not fire `faces_queue_borrow`; a test that storing suggestions queues no `borrow_from_photos` |
| desktop-ui-dev | "Probably: Maya, ..." with Yes / No per name in the video's info, "Add person" on a video (one or several selected), the undo stack entry, the tile mark for guesses (`probable_person_ids`; since 2026-12-29 only in a person's review list, "Guesses count only when confirmed"), "120 photos, 3 videos, 5 probable videos" in People, "Place from nearby photos", the `people` aspect, app search scenarios |
| verify-runner | Migration tests, backend and frontend checks, all search scenarios, the `_PERSON_SQL` and `borrow_from_photos(NULL)` timings |

**Search scenarios** (agents.md section 8). From 2026-12-25 to 2026-12-29 the person search returned probable videos; since then only with `include_probable_videos` (below). No existing expected result changes: `test_search_scenarios.py` has no videos, and in `test_video_scenarios.py` the only video in the folder of a named photo (`v1`, Wharf Days, 2020-06-04 10:00) is three days from it (`p1`, 2020-06-01, Orla), so `borrow_from_photos` finds nothing there and "a person: only the photo" (`p1`) and "a person with media_kind video: nobody" (empty) stay as they are. The app scenarios do not change their expected rows; their mocks gain `probable_person_ids: []` (a new required field). New server scenarios go in a new invented library of their own (so no existing query finds its files), built with `borrow_from_photos(NULL)` run once, for example:

| Library | |
|---|---|
| Folder "Harbour Steps" | `h1` photo 14:00 Orla, GPS A; `h2` photo 14:10 Orla and Bram, GPS 240 m from A; `hv1` video 14:20; `hv2` video 14:40:01; `hv3` video 14:40:00; `hv4` video dated by the folder only; `[Originals]/h3` hidden photo 14:20 with Cass |
| Folder "Quay Walk" | `qv1` video 14:05 (same day) |
| Folder "Lantern Row" | `l1` photo 09:00 Orla, GPS B; `l2` photo 09:05, GPS 5.5 km from B; `lv1` video 09:10 |

| Search or filter | Expected (exact files; order as the scenario's sort) |
|---|---|
| names `orla` | `h1 h2 l1` (since 2026-12-29; before: `h1 h2 hv1 hv3 l1 lv1`) |
| `person_ids: [Orla]`, `include_probable_videos` | `h1 h2 hv1 hv3 l1 lv1`; `hv1`, `hv3`, `lv1` with Orla in `probable_person_ids` |
| names `orla`, `media_kind: video` | no file (before: `hv1 hv3 lv1`) |
| names `orla`, `media_kind: image` | `h1 h2 l1` |
| names `orla and bram` | `h2` (before: `h2 hv1 hv3`) |
| `person_ids: [Bram]`; `Person` Bram | `h2`; `photo_count` 1, `video_count` 0, `probable_video_count` 2 (before: `h2 hv1 hv3`; 1, 2, 2) |
| names `cass` | no file: her only face is on a hidden photo, so no video gets her |
| after `bulkSetVideoPeople` remove Orla from `hv1`, and `borrow_from_photos(NULL)` again | names `orla`: `h1 h2 l1`; `person_ids: [Orla]` with `include_probable_videos`: `h1 h2 hv3 l1 lv1` |
| after `undoChange` of it | names `orla`: `h1 h2 l1`; with `include_probable_videos`: `h1 h2 hv1 hv3 l1 lv1` |
| after `bulkSetVideoPeople` confirm Cass on `qv1` | names `cass`: `qv1`, not a guess; `Person` Cass `video_count` 1, `probable_video_count` 0 |
| `bbox` holding A and `h2`'s position | `h1 h2 hv1 hv3` (`hv1`, `hv3` with `location.source: same_folder_photos`, approximate); `lv1` has no place |

Only the user approves a changed expected result; the scenarios above were new ones on 2026-12-25, and the user approved the changes marked "since 2026-12-29" with the decision below.

### Guesses count only when confirmed (2026-12-29)

Decided by the user on 2026-12-29 ("GO ON"), replacing "counting at once" of decision A. The problem: on a trip nearly every photo shows the same people, so the 30-minute rule makes them probable on almost every video, and a search for two of them finds every video of the trip (real database, counted only: 270 videos with 564 probable rows; on one week-long trip 38 of 83 videos have both of two people; in the video-face trial 7 of 34 named video faces agreed with the guesses).

**Rule.**

1. A guess (`video_people.status = 'probable'`) no longer counts in `person_ids` and `person_any` (backend/api/filters.py `person_condition` and `people_with_videos`), names in `searchAssets` (backend/api/search.py, the people condition of group 1 and the check that a name is a known person) or `Person.video_count` (`_PERSON_SQL`). Only `status = 'confirmed'` counts: a member's yes, a person added by hand, or a confirmed face in the video (the trigger `faces_video_people` already writes a confirmed row).
2. The guesses stay: `borrow_from_photos` still makes them; `AssetSummary.probable_person_ids`, `AssetDetail.video_people` and the info panel's "Probably: X? Yes / No" are unchanged, so a member can still decide each one.
3. `Person.probable_video_count` stays (guesses not yet decided) and is no longer part of `video_count`. `AssetFilter.include_probable_videos` (boolean, default false) makes `person_ids` and `person_any` also match probable rows, as before; it never changes names in a search or any count. The app sends it only from the People list's "N probable videos" (a link to that person's review list: `person_ids: [P]`, `media_kind: video`, `include_probable_videos: true`, `video_count` + `probable_video_count` videos, the guesses marked); there is no global switch. A saved view may store it.
4. Unchanged: merging, deleting a person (`person_in_use` only for confirmed rows), `carry_forward_user_data`, the borrow rule itself and borrowed places.

No migration: `video_people_person` (`person_id`, ...) and the primary key serve the condition with `status = ANY(...)` as they served `status <> 'removed'`. `people_with_videos` takes the same statuses as the condition (`{confirmed}` by default), so a filter whose people have only guesses keeps the plain face condition (semi-join plan). `_PERSON_SQL` keeps its shape: `video_count` is `count(*) FILTER (WHERE confirmed)`, `probable_video_count` `count(*) FILTER (WHERE NOT confirmed)` of the same per-person-and-video step. `Person.video_count` must still equal `queryAssets` with `person_ids` = [P] and `media_kind: video`, and `video_count + probable_video_count` that list with `include_probable_videos`.

**Search scenarios that change** (approved by the user with the decision; old -> new; exact files, order as in the test).

`backend/api/tests/test_video_people_scenarios.py` (library `video_people_world.py`):

| Scenario or test | Old | New |
|---|---|---|
| N "names orla: photos and probable videos" (rename: "names orla: photos, not the guesses") | `hv3 hv1 h2 h1 lv1 l1` | `h2 h1 l1` |
| N "names orla, media_kind video" | `hv3 hv1 lv1` | no file (Orla still in `people`) |
| N "names orla, media_kind image" | `h2 h1 l1` | unchanged |
| N "names orla and bram: the photo and the videos near it" (rename: "...: the photo only") | `hv3 hv1 h2` | `h2` |
| N "names bram" | `hv3 hv1 h2` | `h2` |
| N "names cass: her only face is on a hidden photo" | no file | unchanged |
| N "names orla with person_any of Bram" | `hv3 hv1 h2` | `h2` |
| N "names orla in one folder" | `hv3 hv1 h2 h1` | `h2 h1` |
| N "names orla in the other folder" | `lv1 l1` | `l1` |
| N "names orla, only the day" | `hv3 hv1 h2 h1 lv1 l1` | `h2 h1 l1` |
| N "names orla, another day"; T "hv2"; T "quay" | | unchanged |
| `test_probable_person_ids_in_the_results` | search `orla`: `h1 h2 hv1 hv3 l1 lv1`, guesses `hv1 hv3` [Orla, Bram], `lv1` [Orla] | search `orla`: `h1 h2 l1`, all `[]`, `matched` `["person"]`; the same guesses as before checked on `queryAssets` `person_ids: [Orla]`, `include_probable_videos` (`h1 h2 hv1 hv3 l1 lv1`) |
| `test_person_filter_lists_the_same_files_as_the_search`: `person_ids [Bram]` | `h2 hv1 hv3` | `h2` |
| ... `[Bram]`, `media_kind video` | `hv1 hv3` | no file |
| ... `[Bram]`, `media_kind image` | `h2` | unchanged |
| ... `person_ids [Orla, Bram]` | `h2 hv1 hv3` | `h2` |
| ... `person_any [[Bram, Orla]]` | `h1 h2 hv1 hv3 l1 lv1` | `h1 h2 l1` |
| ... `person_any [[Orla], [Bram]]` | `h2 hv1 hv3` | `h2` |
| ... `person_ids [Orla]`, `include_suggested_people` | `h1 h2 hv1 hv3 l1 lv1` | `h1 h2 l1` |
| ... `person_ids [Cass]` | no file | unchanged |
| new rows: each of the seven above with `include_probable_videos: true` | | the old result of that row (`h2 hv1 hv3`, `hv1 hv3`, `h2`, `h2 hv1 hv3`, `h1 h2 hv1 hv3 l1 lv1`, `h2 hv1 hv3`, `h1 h2 hv1 hv3 l1 lv1`); Cass: no file |
| `test_person_counts` Bram (photo, video, probable) | 1, 2, 2 | 1, 0, 2 |
| ... Orla | 3, 3, 3 | 3, 0, 3 |
| ... Cass | 0, 0, 0 | unchanged |
| `test_counts_equal_the_filter` | `video_count` = filter `media_kind: video` | unchanged, plus `video_count + probable_video_count` = filter `media_kind: video`, `include_probable_videos` |
| `test_members_and_admin_find_the_same` | `SCENARIOS[:4]` | the same four, new results |
| `test_removing_a_guess_and_undoing_it`, after remove | names `orla`: `hv3 h2 h1 lv1 l1`; Orla `video_count` 2 | names `orla`: `h2 h1 l1`; `person_ids [Orla]` + `include_probable_videos`: `h1 h2 hv3 l1 lv1`; Orla `video_count` 0, `probable_video_count` 2 |
| ... after the undo | names `orla`: `hv3 hv1 h2 h1 lv1 l1` | names `orla`: `h2 h1 l1`; with `include_probable_videos`: `h1 h2 hv1 hv3 l1 lv1`; `probable_video_count` 3 |
| `test_confirming_a_person_by_hand_and_undoing_it` | names `cass`: `qv1`; Cass 0, 1, 0 | unchanged |
| new: names `orla` with `filter.include_probable_videos: true` | | `h2 h1 l1` (names never take guesses) |

`backend/api/tests/test_video_face_scenarios.py` (library `video_faces_world.py`):

| Scenario or test | Old | New |
|---|---|---|
| N "names ulf: only a video", "... media_kind image", "... media_kind video", "... in the other folder" | `kv2`, no file, `kv2`, no file | unchanged (a confirmed video face) |
| N "names tove: photo and probable video" (rename: "names tove: the photo, not the guess") | `kv1 k1` | `k1` |
| N "names tove, media_kind image" | `k1` | unchanged |
| N "names tove, media_kind video" | `kv1` | no file |
| `test_a_person_found_only_in_a_video` | Ulf: `kv2`; 0, 1, 0 | unchanged |
| `test_video_faces_are_never_counted_as_photos`: Tove (photo, video, probable) | 1, 1, 1 | 1, 0, 1 |
| ... `person_ids [Tove]` | `k1 kv1` | `k1`; with `include_probable_videos`: `k1 kv1` |
| ... `person_ids [Tove]`, `include_suggested_people` | `k1 kv1 kv3` | `k1 kv3` |
| ... search `tove` | `k1 kv1`, `total` 2 | `k1`, `total` 1 |
| `test_a_confirmed_video_face_replaces_the_guess_and_clearing_it_brings_it_back`, before | search `tove`: {k1: [], kv1: [Tove]}; 1, 1, 1 | search `tove`: {k1: []}; `queryAssets` `person_ids [Tove]` + `include_probable_videos`: {k1: [], kv1: [Tove]}; 1, 0, 1 |
| ... after confirming the face (also after the rule) | {k1: [], kv1: []}; 1, 1, 0; video filter `kv1` | unchanged (now the video is found because of the face) |
| ... after clearing it and the rule | {k1: [], kv1: [Tove]}; 1, 1, 1 | search `tove`: {k1: []}; with `include_probable_videos`: {k1: [], kv1: [Tove]}; 1, 0, 1 |

Other server tests whose expected values change (not scenarios, same owner): `backend/api/tests/test_video_people.py` `test_a_merged_person_is_refused_with_the_survivor` (after the merge of Bram into Cass): Cass `video_count`, `probable_video_count` 2, 2 -> 0, 2. Unchanged: `test_search_scenarios.py` (no videos), `test_video_scenarios.py` (its one video has no guesses), `test_video_faces_api.py` (its counts are of confirmed rows), `backend/core/tests/test_borrow.py` (the rule is unchanged), `backend/ai/tests/test_video_suggest.py`.

App scenarios (`frontend/src/test/searchscenarios.test.tsx`, `frontend/e2e/search_scenarios.mjs`): no expected row changes (no videos, no guesses in their mocks); no request gains `include_probable_videos`, and a new scenario checks that. New app scenario (`frontend/src/test/videopeople.test.tsx` or searchscenarios): clicking "5 probable videos" of a person in People sends `queryAssets` and `getTimeline` with exactly `{person_ids: [P], media_kind: 'video', include_probable_videos: true}` (plus the list's defaults), shows the mock's videos with the guess mark, and clicking the person's name or photo count sends no `include_probable_videos`.

**Who does what.**

| Agent | Work |
|---|---|
| architect-lead | This section, openapi.yaml (`AssetFilter.include_probable_videos`, descriptions); no migration, events unchanged |
| backend-core-dev | `include_probable_videos` in the filter model (`backend/api`), also stored by saved views; `person_condition` and `people_with_videos` take the video statuses (`{confirmed}`, or `{confirmed,probable}` with the field); search.py: the names condition (about line 86) and the known-person check (about line 253) to `status = 'confirmed'`, never taking the field; `_PERSON_SQL` `video_count` to confirmed only; the scenario and test changes above; a timing of the person filter and `_PERSON_SQL` before and after on a copy of the real database |
| desktop-ui-dev | Regenerate `schema.d.ts`; "120 photos, 3 videos, 5 probable videos" in People with "5 probable videos" a link to the review list above (its title says it holds guesses); the tile guess mark there; nothing else sends the field; the app scenario above; `personCountsText` tests keep their wording |
| verify-runner | Backend tests, all server search scenarios (`test_search_scenarios.py`, `test_video_scenarios.py`, `test_video_people_scenarios.py`, `test_video_face_scenarios.py`), frontend checks and app scenarios, the timings |

## Faces in videos

Approved by the user on 2026-12-28 (notes.md, "Recognise faces in videos"; proposal `.work/video-faces/proposal.md`); migration 0022. This replaces "videos: no faces" of 2026-12-22 for faces only: videos still get no search embedding, no AI description or tags and no questions to the AI (the other 0017 triggers stay). The user's decisions: video faces never go into face groups, they get name suggestions only (and Unknown people when marked); one frame every 10 s plus scene changes, at least 3 per video; a trial on 50 videos first, the full run only on the user's word.

**Flow.** All of it runs on data the server already has on its own disk: frames come from the local playback copy, never from the original or a source, and nothing is written to a source or to a video file.

1. `sample_video_frames` (NAS runner, playback lane): frames from the playback copy into `<data_dir>/video-frames/<asset id>/<ms>.jpg`, then, in the transaction that calls `finish_job`, `detect_video_faces` with the list of frames in its payload.
2. `detect_video_faces` (AI worker, after all photo work): the worker reads the frames through the worker API (`getWorkerVideoFrame`; it never reads files itself), finds the faces with the photo face model, merges the faces of one person across the frames into a track and keeps the 2 or 3 clearest of each track, and returns them with their frame.
3. The server stores the faces (one row per kept face, with `video_ms` and `video_track`), cuts a crop of each from its frame, sets `assets.video_faces_at`, queues `suggest_people` `asset:<video>`, and deletes the frames after the commit.

**Database** (0022).

- `faces.video_ms` (the time of the face's frame in the video, ms from the start) and `faces.video_track` (the worker's person number within the video) are set exactly on faces of videos: trigger `faces_media_kind` replaces `faces_image_only`, with the same SQLSTATE, and `faces_video_check` pairs the two. The box is in fractions of that frame. `faces_video_ungrouped_check`: a face with `video_ms` never has a `cluster_id`. `faces_revision` also watches the two columns. The model is the active `face` model (same `model_id` as photos), so embeddings of photos and videos compare.
- `assets.video_faces_at`: when the faces of a video were last looked for, also when none were found (like `previews_at`); videos only (`assets_video_faces_check`). `requeue`, the full run and `getJobSummary` read it.
- `video_people.source` gains `video_face`, and two triggers keep the people of a video in step with its faces (below). The guesses of `borrow_from_photos` are unchanged; a video face is in the video, not near it, so `faces_queue_borrow` leaves video faces out.
- Job types `sample_video_frames` (`nas`, priority 4, lease 300 s) and `detect_video_faces` (`worker`, priority 10, 5 attempts, lease 300 s), both `asset:<video id>` with `asset_id` (`jobs_video_faces_key_check`), videos only (`jobs_video_only`). `detect_video_faces` carries `{"frames": [{"ms", "width", "height"}, ...]}`, 1 to 400 frames by time (`jobs_video_frames_check`). `jobs_image_only` no longer lists `suggest_people`: `asset:<video>` is allowed now; `detect_faces`, `embed_image`, `describe_image` and `answer_question` stay refused for videos.

**Frames** (backend-core-dev, `sample_video_frames`, `backend/core/`). Run in the playback lane: the lane claims `{make_playback, sample_video_frames}`, so copies come first (priority 5 against 4) and at most one ffmpeg runs; it leaves `sample_video_frames` out of its claim while 20 or more `detect_video_faces` jobs are queued or running, so frames never pile up on disk while the worker is off (20 videos, about 60 MB at most).

- *Skip* (finish without doing anything): the video is hidden (the visibility condition of "Sources": every file in `[Originals]`, out of scope, of a removed source or missing), or a `detect_video_faces` job of the video is live. Fail without retry with `playback_not_ready` if `playback_at` is null (it is never queued so; see "Queued"); `video_tools_missing` as for `make_playback`.
- *Command,* reading only `<data_dir>/playback/...mp4` (upright, square pixels, original size):

```
ffmpeg -nostdin -hide_banner -loglevel info -nostats -progress pipe:1 -i <playback copy> -map 0:v:0 -an -sn -dn
       -vf "select='gte(t,1)*(isnan(prev_selected_t)+gte(t-prev_selected_t,10)+gt(scene,0.4)*gte(t-prev_selected_t,2))',showinfo,
            scale='min(1600,iw)':'min(1600,ih)':force_original_aspect_ratio=decrease"
       -fps_mode passthrough -q:v 3 -f image2 <temporary folder>/%d.jpg
```

  That is one frame every 10 s from 1 s on (the first second is often black), plus a frame at a scene change (score over 0.4) at least 2 s after the frame before. The files are numbered from 1 in time order; each frame's time in ms comes from the `pts_time` of its `showinfo` line in ffmpeg's messages (kept in a log file beside the temporary folder), the n-th line for file n. Not `-frame_pts` with the stream's time base: with ffmpeg 9.1 the image2 file numbers count in 1/fps, not in the time base, so that gave wrong times. The long side is at most 1600 px, as previews, so the recipe's 24-pixel rule means the same as on photos.
- *Near-identical frames:* compare each frame with the last one kept by a 16 by 16 grey thumbnail (libvips); a mean absolute difference under 3 (of 255) drops it.
- *At least 3:* if fewer than 3 frames are left (short clips), take frames at 15%, 50% and 85% of `duration_ms` instead (`-ss <t> ... -frames:v 1`). *At most 400:* keep 400 spread evenly by time.
- *Result:* the frames go to `<data_dir>/video-frames/<asset id>/<ms>.jpg` (written to a temporary folder, then renamed over an old one), and in the transaction that calls `finish_job`: `enqueue_job('detect_video_faces', 'asset:<id>', <id>, {"frames": [...]})`. A video with no readable frame fails without retry with `cannot_sample` and stores nothing. Heartbeat every 30 s with `{"done": <seconds read>, "total": <seconds>}`; time limit the duration, at least 5 minutes: past it ffmpeg is killed and the job fails without retry with `cannot_sample`; a lost lease kills ffmpeg and deletes the temporary folder. ffmpeg decodes the whole copy (scene changes need every frame): standard definition many times faster than real time, so the 71.8 hours of videos take a few hours of PC time in all (to be measured in the trial).
- *Clean-up:* after `detect_video_faces` stores its result or fails for good, the server deletes the folder; the daily clean-up deletes folders older than 7 days without a live `detect_video_faces` job of that video.

**Faces** (ai-pipeline-dev, `backend/ai/`). The worker's batch loop claims `detect_video_faces` (`limit` 1, `models.face`) only when a round of `detect_faces`, `embed_image` and `cluster_faces` leased nothing, so video faces come after all photo work; stopping the worker pauses them like the other jobs.

- *Detection and embedding:* the `face` recipe of "AI worker", unchanged, on each frame (`fp32-det640-1`; the frame instead of the preview). Video-only filters on top (minimum face size and sharpness, set from the trial) are the worker's video method, like the grouping method: not part of the model version, reported as `result.method`.
- *One person, one track:* faces of all frames of the video are grouped by cosine similarity (suggested: average linkage at 0.5 or more; two faces of one frame never in one track). Of each track the worker keeps the 2 or 3 clearest (detection score, size, sharpness), at least 1 s apart; a track seen in only one frame keeps one face. Tracks are numbered from 0 in the order of their first appearance.
- *Heartbeat* every 100 s with `{"done": frames read, "total": frames}`. On errors as for `detect_faces`: `getWorkerVideoFrame` 404 `not_found` drops the job.
- *Storing* (`completeJob`, in the transaction of `finish_job`, `backend/ai/store.py`): lock the video's faces; "Faces again" with time: a new face matches an old face of the same video whose `video_ms` is within 1,000 ms and whose box overlaps at 50% (IoU) or more, best overlap first; matched rows get the new box, time, track, score, embedding and model (names, refusals and decisions stay); the others are inserted as `none`; unmatched undecided faces without rejections are deleted (their crops after the commit). The track numbers of the run are offset past the highest `video_track` of the old faces that are kept unmatched, so a track never joins an old one. Then `video_faces_at = now()`, `asset.changed` with `faces`, and, if the video is visible, has an undecided face and the active face model has a confirmed face, `suggest_people` `asset:<video>`. The crops are written before the commit (temporary name, then rename); a rolled-back transaction leaves at most files the next run overwrites.

**Crops** (backend-core-dev, the helper the store calls and `getFaceImage`). The crop of a video face is cut from its frame when the face is stored, by the same rule as `getFaceImage` for photos (the square around the face, up to 256 px, WebP), and kept at `<data_dir>/video-faces/<hash[0:2]>/<hash[2:4]>/<hash>/<face id>.webp`, on the server's own disk beside the previews, never in a source. About 10 to 20 KB each: for the whole library well under 1 GB. `getFaceImage` sends that file. If it is gone, the server cuts it again from the playback copy at `video_ms` (one ffmpeg seek, the same scale), or answers 404 `preview_not_ready` if the copy is not ready. Frames themselves are not kept.

**Suggestions** (ai-pipeline-dev, `suggest_people`, `backend/ai/suggest.py`). Video faces get "Looks like ...?" like photo faces, by the same job, with these differences:

- *Cut-off* `MM_VIDEO_FACE_MATCH_MIN`, default 0.55 (photos keep `MM_FACE_MATCH_MIN` 0.50); to be set from the trial.
- *Compared with* every confirmed face of the active model, on photos and videos. Photo faces are compared only with confirmed photo faces (`video_ms IS NULL` on the reference), and so are groups (`suggest_face_clusters`, 0022): photos keep exactly their behaviour.
- *Barred:* people refused for the face (`face_rejections`), and people removed from the video (`video_people.status = 'removed'`). A person confirmed on another face of the same video is not barred, and two faces of one video may get the same person: the same person appears in several tracks when the worker could not join them.
- `asset:<video>`: for each undecided face of the video as above. `person:<id>`: candidates that are video faces use the video cut-off and bars; candidates that are photo faces only the person's confirmed photo faces as references.
- The database refuses a suggestion of a person removed from the video (`faces_check_person`), as it refuses a refused person; a removal takes back such suggestions at once (`video_people_face_suggestions`), and when a removal is undone or overruled the video gets `suggest_people` `asset:<video>` again.

**Never in groups.** `getFaceEmbeddings`, its `face_count`, the 6-hour check that queues `cluster_faces` (backend-core-dev) and `store_clusters` (ai-pipeline-dev: leave out faces with `video_ms`, or the check aborts the transaction) leave video faces out. `listFaces` with `ungrouped=true` lists photo faces only. Unknown people (`status=ignored`) and suggestions (`status=suggested`) include video faces, marked by `video_ms` ("from a video").

**People of the video** (0022, triggers on `faces` and `video_people`; no API code needed beyond events).

| Change | Effect |
|---|---|
| A face on a video becomes confirmed as P (`decideFaces`) | `video_people (video, P)`: a guess or a removal becomes `confirmed`, `source: video_face`, decided by whoever confirmed the face; a row already confirmed keeps its source and decider and takes the face's `decided_at` (so undoing an older `bulkSetVideoPeople` change cannot turn it into a guess) |
| The person's last confirmed face in the video stops being confirmed (cleared, Unknown, not a face, confirmed as somebody else) | A row with `source: video_face` is deleted and `borrow_from_photos` is queued for the video (the guess may come back); a row a member confirmed stays |
| While P has a confirmed face in the video | `video_people (video, P)` cannot be removed, made a guess, deleted or moved (`video_people_keep_faces`); `bulkSetVideoPeople` `remove` skips such pairs and counts them in `skipped` |
| Merging people | `merge_persons` moves faces and rows as before; the confirmation wins over a removal; a suggestion it would make impossible is dropped first |

So a confirmed face counts at once in the person filters, names in search and `Person.video_count`, and replaces a "Probably" guess (`probable_video_count` falls; since 2026-12-29 `video_count` rises by one, because the guess did not count before). Face decisions are not undone with `undoChange`; neither is their effect on the video's people.

**Counts.** `Person.photo_count` stays images only: `_PERSON_SQL` must count only faces on images (`video_ms IS NULL`) in `photo_counts` (today it counts every confirmed face's asset). `confirmed_count` and `suggested_count` count faces, video faces included. The cover (`cover_face_id` when none is chosen) is the best confirmed photo face, and a video face only for a person with no confirmed photo face. `listFaceClusters` counts never see video faces. `ScanReport.photos_processing` does not count the two jobs.

**Queued.**

- *Trial* (now): the admin's `reprocessAssets` with `job_type: detect_video_faces` and `selection: {asset_ids: [...]}` (the 50 videos the main session picks by counts only: resolution, year, length). For each visible video with a ready playback copy and no live `sample_video_frames` or `detect_video_faces` job it queues `sample_video_frames`; everything else is counted in `skipped` (images, hidden videos, no ready copy, already in progress). It changes no faces until the new result is stored.
- *Full run* (later, on the user's word): setting `MM_VIDEO_FACES` (default `off`). With `on`, the start-up rule and `requeue` queue `sample_video_frames` for visible videos with `playback_at` set, `video_faces_at` null and no live job of either type, except a video whose latest `sample_video_frames` failed with `cannot_sample` (so it is not tried again at every start; the trial's `reprocessAssets` still queues it), and `make_playback` queues it when it makes a copy of such a video. Hidden videos never get a job, as hidden photos.
- `getJobSummary` and `listJobs?status=failed` leave out a failed `detect_video_faces` when `assets.video_faces_at` is later than its `finished_at`.

**Settings** (backend-core-dev and ai-pipeline-dev, `MM_` prefix): `MM_VIDEO_FACES` (`off`, `on`), `MM_VIDEO_FACE_MATCH_MIN` (0.55).

**App** (desktop-ui-dev). The video's info panel lists its faces (`AssetDetail.faces`, by time), one row per track with its crops (`getFaceImage`) and the moment ("0:42"); clicking a face plays the video in the app from `video_ms`. Each face offers what a photo face offers: Yes / No on a suggestion, name, Unknown person, not a face. Suggestions, Unknown people and a person's faces mark video faces "from a video" and open the video at that moment. No face boxes are drawn on a video. Groups never show them. `asset.changed` with `faces` or `people` for the shown video fetches it again.

**Search scenarios** (agents.md section 8). No existing expected result changes: the existing scenario libraries have no video faces. New server scenarios, in a library of their own (exact files; `backend/api/tests/test_video_face_scenarios.py` with the library in `video_faces_world.py`, like the other video scenario files): a person found only through a confirmed video face (names and `person_ids`: the video only; `Person` with `photo_count` 0, `video_count` 1, `probable_video_count` 0); a confirmed video face replaces a guess (no longer in `probable_person_ids`, `probable_video_count` one less; since 2026-12-29 the video is listed only from then on, `video_count` one more); clearing that face brings the guess back after `borrow_from_photos`; a video face never counted as a photo (`photo_count` and `media_kind: image` unchanged); a suggested video face with `include_suggested_people` lists the video and without it does not; video faces never in `listFaceClusters` or `face_cluster_id`; a hidden video's faces are never listed or counted. App scenarios: the mocks gain `video_ms` and `video_track` (null on photo faces).

**Who does what.**

| Agent | Work |
|---|---|
| architect-lead | Migration 0022 and its tests, this section, openapi.yaml, events.md |
| backend-core-dev | `sample_video_frames` (lane, skip rules, ffmpeg, near-identical drop, minimum and maximum, heartbeats, clean-up); `detect_video_faces` in `claimJobs` (input with frames, `models.face`, a missing frames folder: fail without retry `frames_missing` and queue `sample_video_frames` again, leave it out of the answer), `getWorkerVideoFrame`, `completeJob` validation; the crop helper and `getFaceImage` for video faces; `reprocessAssets` `detect_video_faces`; `MM_VIDEO_FACES` (start-up rule, `requeue`, `make_playback`); `getJobSummary`; `getFaceEmbeddings`, its `face_count` and the 6-hour check without video faces; `listFaces` (`ungrouped`, video faces on visible videos), `AssetDetail.faces` for videos, `Face.video_ms`/`video_track`; `_PERSON_SQL` (`photo_count` images only, cover); `decideFaces` events for video faces (`faces` and `people`, `person.changed`); `bulkSetVideoPeople` skipping pairs with a confirmed face; server search scenarios |
| ai-pipeline-dev | The worker: claim rotation, frames, detection, tracks, the 2-3 clearest, heartbeats, `result.method`; the result store ("Faces again" with time, track offset, `video_faces_at`, events, `suggest_people` queueing, calling the crop helper); `suggest_people` for video faces (cut-off, references, bars) and photo faces compared only with photo faces; `store_clusters` leaving video faces out; tests |
| nas-sync-engineer | No change expected; check that `carry_forward_user_data` and import tests still hold |
| desktop-ui-dev | Faces in the video's info panel, play from the moment, "from a video" marks in Suggestions, Unknown people and a person's faces, `Face` fields in mocks, app search scenarios |
| verify-runner | Migration and upgrade tests, contract check, backend and frontend checks, all search scenarios; the trial's speed (frames per video, seconds per frame) from job rows, counts only |

## Images and caching

| Variant | Size (long side) | Made | Stored |
|---|---|---|---|
| `thumb` | 320 px WebP | `make_previews`, after import | `<data_dir>/previews` (about 200 KB per photo with `preview`) |
| `preview` | 1600 px WebP | `make_previews` | same |
| `screen` | 2560 px WebP | On demand, the first time a client asks | `<data_dir>/screen`, an LRU cache of `MM_SCREEN_CACHE_GB` (default 20, about 30,000 photos) |
| `full`, `original` | Full size | Read from the file on every request | Not stored |

All rendered variants are upright (EXIF orientation applied), converted to sRGB, stripped of metadata and never enlarged. A video has only `thumb` and `preview`, made from a poster frame; `screen` and `full` answer with the preview ("Videos"). Its playback copy is stored in `<data_dir>/playback`, made once by `make_playback` and kept like the previews ("Playback copies").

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

A runner uses only the SQL functions: `enqueue_job`, `claim_jobs`, `heartbeat_job`, `finish_job`, `fail_job`. `claim_jobs` first requeues expired leases, then leases at most `p_limit` jobs of one type (the type of the best queued job, ordered by priority, then id), skipping rows other sessions hold. Since 0019 it chooses the ids once, in `id = ANY (ARRAY(SELECT ... LIMIT p_limit FOR UPDATE SKIP LOCKED))` (an initplan, run once per statement); the earlier `id IN (SELECT ...)` could be run again by some plans and lease more jobs than asked for. A claim uses up one attempt, so a photo that crashes the worker stops after `max_attempts`. Enqueueing a job that is already running makes it run once more. Delete `done` jobs after 7 days and `failed` ones after 90.

**Which failures count.** `getJobSummary` and `listJobs?status=failed` leave out a failed job if a newer job with the same `job_type` and `dedupe_key` exists. That job is deleted long before the failure, so a failure is also left out if the photo got the result strictly after `jobs.finished_at`: `assets.previews_at` for `make_previews`, `assets.metadata_at` for `extract_metadata`, `assets.playback_at` for `make_playback`, `asset_embeddings.created_at` (any model) for `embed_image`, `assets.video_faces_at` for `detect_video_faces`. Other job types record no completion time and use only the first rule.

| Job type | Runs on | `dedupe_key` | Enqueued by |
|---|---|---|---|
| `scan_library` | NAS | `library` (several sources), `source:<id>` (one whole source), or `folder:<source id>:<path key>` from the watcher | The weekly schedule ("Scans: schedule and report"), `startScan` (admin or member), `createSource` and `updateSource` ("Sources"), watcher |
| `extract_metadata` | NAS | `asset:<id>` | New asset (images and videos; ffprobe for videos) |
| `make_previews` | NAS | `asset:<id>` | New asset (a poster frame with ffmpeg for videos) |
| `make_playback` | NAS, own lane | `asset:<id>` | `make_previews` of a video without a copy; the start-up rule and `requeue`; `reprocessAssets`; `streamVideo` when the copy is gone (videos only, "Playback copies") |
| `derive_tags` | NAS | `asset:<id>` | Any change of effective date or location; a file added, moved or renamed |
| `write_xmp` | NAS | `asset:<id>` | A person changes the date, location, tags, description or edits; a copy of a photo that already has sidecars is added, moved or gone. Writes locally while the library is read-only ("Two roots") |
| `move_files` | NAS | `request:<uuid>` | `moveFiles` |
| `undo_file_batch` | NAS | `batch:<id of the batch being undone>` | `undoFileBatch` |
| `suggest_people` | NAS (vector query) | `asset:<id>` (a photo or, since 0022, a video) or `person:<id>` | Faces stored; a face confirmed, rejected or cleared; people merged ("AI worker"); a removal from a video undone or overruled (0022) |
| `suggest_groups` | NAS (vector query) | `library` | Groups replaced; faces decided; people merged ("AI worker", "Suggested name of a group") |
| `suggest_places` | NAS | `day:<date>` | Metadata stored; a location confirmed |
| `sample_video_frames` | NAS, playback lane | `asset:<id>` | `reprocessAssets` `detect_video_faces` (the trial); with `MM_VIDEO_FACES=on` the start-up rule, `requeue` and `make_playback` (videos only, "Faces in videos") |
| `detect_video_faces` | PC | `asset:<id>` | `sample_video_frames` when its frames are ready |
| `borrow_from_photos` | NAS | `asset:<video id>` (with `asset_id`) or `library` | Triggers `assets_queue_borrow` and `faces_queue_borrow` (a video's date; the date, place or confirmed faces of a photo near a video); an undo of `bulkSetVideoPeople`; the NAS runner at start and every 24 hours (`library`), which is also the backfill ("People in videos") |
| `detect_faces`, `embed_image`, `describe_image` | PC | `asset:<id>` (`asset:<id>:gemini`) | Previews ready, images only (`describe_image` jobs wait in the queue until captions are built) |
| `cluster_faces` | PC | `library` | The NAS runner, every 6 hours, if there are new undecided faces ("AI worker") |
| `answer_question` | PC | `question:<id>` | `askQuestion` |
| `embed_text` | PC | The text to embed: `mm_search_key(query)`, or `other_words` if people were recognised | `searchAssets`, when that text has no stored embedding |

The enqueue belongs in the same transaction as the change that causes it.

**Payloads** (`jobs.payload`). Jobs about one photo carry it in `jobs.asset_id`, not in the payload. `extract_metadata`, `make_previews`, `make_playback`, `derive_tags`, `write_xmp` and `borrow_from_photos` take `{}`; job types not built yet are added here when they are.

| Job type | Payload |
|---|---|
| `scan_library` | All optional: `scan_run_id` (the `scan_runs` row made by `startScan`, which names its source; if that row is no longer running, the job skips it), `source_ids` (sources to scan after it, in order, each with a new row; sources removed meanwhile are skipped), `source_id` with `folder_path` (relative path of a folder in that source, from the watcher; scans only that folder and below), `allow_mass_missing` (boolean, default false). The API sets `scan_runs.allow_mass_missing` and `folder_id` on the row it makes. Only one scan runs at a time (`scan_runs_one_running`): the NAS runner leaves `scan_library` out of its claims while it is running one, and a job that still finds another scan's row running (a stale row after a crash is closed by recovery first) fails with retry, which waits 30 s and more. |
| `move_files` | `{"moves": [{"file_id", "revision", "folder_id", "new_name"?}]}`, as in `moveFiles`. The requester is `jobs.created_by`, which must be set. |
| `undo_file_batch` | `{"batch_id": n}`: the new undo batch (its `undoes_id` is the batch being undone). The requester is `jobs.created_by`. |
| `detect_faces`, `embed_image` | `{}`, with `jobs.asset_id` |
| `sample_video_frames` | `{}`, with `jobs.asset_id` |
| `detect_video_faces` | `{"frames": [{"ms": n, "width": n, "height": n}, ...]}` by time, 1 to 400, with `jobs.asset_id`; the files are `<data_dir>/video-frames/<asset id>/<ms>.jpg` |
| `embed_text` | `{"text": "<the search key>"}`, the same text as `dedupe_key`; `asset_id` null |
| `cluster_faces`, `suggest_groups` | `{}` |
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

**Registration.** The admin calls `createWorker` and puts the token into the worker's configuration on the PC, outside the repository. There is no other registration step: every `claimJobs` names the job types and the model of each kind, and sets `last_seen_at` and `workers.job_types`. Each loop names only its own types, so `job_types` is the union of the types offered in the last 60 s by all loops of the worker; otherwise one loop would hide the types of another. `revokeWorker` makes every later call 401.

**Models.** One `ai_models` row per kind; nobody creates rows by hand. On each claim the server calls `use_ai_model(kind, provider, name, version)` (0013) in a short transaction: the first model named for a kind is created and becomes active; while the active model has no stored result it is replaced by whatever the worker names (a mistaken first start heals itself); once it has results, any other model gets 409 `model_mismatch` and no jobs. Completion checks `result.model` against the active row again. Versions and their recipes:

| Kind | `provider` / `name` / `version` | Dims | Recipe |
|---|---|---|---|
| `face` | `local` / `buffalo_l` / `fp32-det640-1` | 512 | `immich-app/buffalo_l` at revision `d09715916a0778919a770c343533641e250b8699`, `detection/model.onnx` and `recognition/model.onnx`, fp32, CPU, RGB. Detection: scale the preview so its long side is 640, put it at the top left of a black 640×640 canvas, `(x − 127.5) / 128`; keep scores ≥ 0.6; non-maximum suppression at IoU 0.4; drop boxes whose shorter side is under 24 pixels of the preview; at most 300, best first. Embedding: warp the five landmarks onto the ArcFace 112×112 template (similarity transform), `(x − 127.5) / 127.5`, L2-normalise. As in `tools/benchmark/vision.py`. |
| `embedding` | `local` / `siglip2-base-patch16-224` / `fp32-1` | 768 | `onnx-community/siglip2-base-patch16-224-ONNX` at revision `dedd1e35000301332db9d8d769b3c0f9d5af72ad`, `onnx/vision_model.onnx` and `onnx/text_model.onnx` (both fp32). Image: the preview resized to 224×224 (no crop, bilinear), `x / 127.5 − 1`, `pooler_output`, L2-normalise. Text: `this is a photo of {text}.`, token IDs as the model's `transformers` processor makes them with `padding="max_length", max_length=64` (truncated to 64), `pooler_output`, L2-normalise. |

Any change to weights, precision, preprocessing, thresholds or the prompt is a new `version`, which needs the model change that is not designed yet ("AI rules").

**Image.** `getWorkerImage` sends the stored 1600-pixel `preview` WebP as it is: upright (EXIF orientation applied), sRGB, unedited, never enlarged. Box fractions refer to its pixel size, which is the same image the clients' face boxes are drawn on (`Box`).

**Loops, batches and leases.** Two loops in one process:

- *Search loop:* `claimJobs` with `[embed_text]`, `limit` 1, `wait_seconds` 25, the text model kept loaded. Lease 15 s; an embedding takes well under a second, so no heartbeat. This loop also keeps the worker "online" for `searchAssets`.
- *Batch loop:* one claim per type in turn, `detect_faces` (`limit` 8), `embed_image` (`limit` 8), `cluster_faces` (`limit` 1), each with `wait_seconds` 0, so both 72-hour backlogs progress together and grouping is not stuck behind them. When a whole round leases nothing, one claim of `detect_video_faces` (`limit` 1, `wait_seconds` 0; "Faces in videos"), and if that leases nothing too, one claim with all four and `wait_seconds` 25. Jobs of a batch run one after another; heartbeat every unfinished job of the batch at least every 100 s (lease 300 s); `cluster_faces` every 600 s (lease 1,800 s) with `progress` `{"done": faces read, "total": face_count}`.
- *CPU:* onnxruntime on the CPU (the 2 GB GPU is too small), `intra_op_num_threads` 2 by default, process priority below normal, so the API, the NAS runner (previews) and the desktop stay responsive while everything runs on this PC.

NAS jobs and worker jobs are separate queues (`job_types.executor`), so the worker never takes a turn from `make_previews`; AI jobs for a photo exist only after its previews. On errors: 404 `preview_not_ready` is `failJob` `retry`; 404 `not_found` and 409 `lease_lost` drop the job; an image that cannot be decoded is `give_up` with code `image_unreadable`; a model failure is `retry` with `model_error`; 409 `model_mismatch` is `release` and stop offering that type; shutdown is `release`. Network errors and 5xx: repeat the call with backoff (`completeJob` is safe to repeat) and keep heartbeating.

**What the server does with each result** (one transaction with `finish_job`; store only on `finished`):

| Job type | Result | Stored | Then, in the same transaction |
|---|---|---|---|
| `detect_faces` | `faces` | Lock the photo's faces (`FOR UPDATE`) and apply "Faces again" ("AI rules"): matched rows get the new box, `detection_score`, `embedding`, `model_id` (names, suggestions and `cluster_id` stay); new ones are inserted as `none`; unmatched undecided ones without rejections are deleted | `asset.changed` (`faces`). If the photo is not hidden, has an undecided face, and the active face model has at least one confirmed face: `suggest_people` `asset:<id>` |
| `embed_image` | `embedding` | Upsert `asset_embeddings (asset_id, model_id)` | Nothing |
| `embed_text` | `embedding` | Upsert `query_embeddings (model_id, query_key = payload text)`, `last_used_at = now()` | Nothing; the waiting search reads `query_embeddings` every 100 ms for up to 3 s |
| `detect_video_faces` | `faces` with `frame` and `track` | "Faces in videos", Storing: "Faces again" with time, crops, `video_faces_at` | `asset.changed` (`faces`); `suggest_people` `asset:<video>` as for photos |
| `cluster_faces` | `clusters` | `pg_advisory_xact_lock` on a fixed key; delete every `face_clusters` row (faces drop their `cluster_id`, without a revision change); insert one row per group with the active model, and set `cluster_id` on its faces that still have no decision, the active model and no `video_ms`; delete groups left with fewer than two; then `queue_group_suggestions` | `face_clusters.changed` with the number of groups |

`decideFaceCluster` locks its `face_clusters` row (`FOR UPDATE`), so it and a regrouping wait for each other.

**Photos of a group** (`AssetFilter.face_cluster_id`). The group must exist with the active face model, else 404; the photos are found with `EXISTS` on `faces` (`cluster_id`, `decided_by IS NULL`), which uses the index `faces_cluster`. An `AssetSelection` that changes something reads the group row `FOR SHARE` in its own transaction before it collects the photos, so a regrouping cannot empty the group in between: the request either sees the whole group or answers 404. Saved views refuse this condition, because a stored ID would stop working at the next regrouping.

**Grouping** (`cluster_faces`). Faces of videos are never grouped ("Faces in videos"): every step below leaves out faces with `video_ms`. The NAS runner checks every 6 hours: if no `cluster_faces` job is live and an undecided face of the active model on a visible photo (an image) was created after the `started_at` of the newest `done` `cluster_faces` job (or there is no such job), it queues one (`dedupe_key` `library`). The worker reads `getFaceEmbeddings` in pages of 5,000 (about 10 MB each; 135,000 faces are about 280 MB in all), groups them, and returns only groups of two or more. The method is the worker's and is not part of the model version, because groups are replaced every run. Suggested: the 10 nearest neighbours of each face by cosine similarity, edges at 0.5 or more, Chinese whispers, and groups larger than 2,000 dropped as noise.

**Suggestions** (`suggest_people`, NAS). Writes only faces with `decided_by IS NULL`, only of the active face model, never on hidden photos. Threshold `MM_FACE_MATCH_MIN`, cosine similarity, default 0.50 (to be tuned once real accuracy is known). This paragraph is for photo faces, whose references are confirmed photo faces only; faces of videos differ in cut-off, references and bars ("Faces in videos", Suggestions). Every vector query sets `hnsw.iterative_scan = relaxed_order` and `hnsw.ef_search = 100`, and uses the index expression with the index predicate.

- `asset:<id>`: for each undecided face of the photo, the 20 nearest confirmed faces (`faces_confirmed_hnsw`). Score each person by their best similarity; leave out people rejected for this face and people confirmed on another face of the same photo. If the best score reaches the threshold, the face is `suggested` for that person with `match_score`; otherwise it goes back to `none`. Two faces of one photo never get the same person; the higher score keeps it.
- `person:<id>` (`payload.person_id`; if merged, follow `merged_into_id`): first clear this person's suggestions on photos where they are now confirmed on another face. Then for every confirmed face of the person (read in batches of 500 by id; an unnamed face may be close only to an old one), the 50 nearest undecided faces (`faces_undecided_hnsw`, 0013) at or above the threshold; each candidate's score is its best similarity. Suggest the person where the face is not rejected for them, the person is not confirmed on another face of that photo, and the face has no suggestion with a higher `match_score`.
- Queued by: `detect_faces` results (above); `decideFaces` `confirm` (`person:<id>` per person), `reject` and `clear` (`asset:<id>` of the face's photo); `decideFaceCluster` `confirm` (`person:<id>`); `mergePerson` (`person:<surviving id>`). `ignore`, `not_a_face` and `deletePerson` queue nothing.
- Sends `person.changed` for each person whose suggestions changed; `asset.changed` (`faces`) only for an `asset:` job.
- Priority 55 since 0014 (30 before), between `extract_metadata` (60) and `make_previews` (50): during a long import it never ran. It cannot starve previews for long: a photo gets its job only after its previews and its face detection, which takes the PC over a second per photo, and the jobs of a person are one per person (`dedupe_key`). Only a backlog holds previews up, once, while it is worked off.

**Suggested name of a group** (`listFaceClusters` `suggestion`, `suggest_groups`; migration 0014). The mean of the undecided faces of a group is compared with the nearest confirmed face of the active model; at `MM_FACE_MATCH_MIN` (0.50) or more, whoever that face is confirmed as is suggested. Only the best person is offered, and only a person's `confirm` names anybody. The mean was chosen over counting the suggestions of the single faces, because it works before the `suggest_people` backlog is done and one odd face does not decide it. In the real library 171 of 1,547 groups reached 0.50.

- *Stored:* `face_clusters.match_face_id` (the confirmed face, not the person) and `match_score`. Reading takes the person and name from that face, if it is still `confirmed`. So a merge (which moves the faces), a rename and a cleared face are right at once, without a refresh, and a deleted person cannot appear (a person with confirmed faces cannot be deleted).
- *Refresh:* only through `suggest_face_clusters(p_min, p_cluster_id)`, which compares again and returns the number of changed groups. For all groups: in the job `suggest_groups` (`dedupe_key` `library`), queued by `store_clusters` (new groups have no suggestion until it ran), `decideFaces` (if anything was applied), `decideFaceCluster` `confirm`, and `mergePerson`, always with `queue_group_suggestions(user)`: it starts the one live job 20 s after the first decision, so decisions made one after another share a run. A run for all groups took 6 to 8 s, and a run for one group 7 ms, on the dev PC with synthetic data (19,000 confirmed faces, 20,000 faces in 1,550 groups); so never run all groups while a request waits. A group changed by a decision during the run keeps the newer result. The job sends `face_cluster_suggestions.changed` if the number is above 0. For one group: `decideFaceCluster` `reject`, in its own transaction, with the same event.
- *Who is left out:* a person who is barred for a quarter or more of the undecided faces of the group, by a row in `face_rejections` or because they are already confirmed on another face of the same photo (nobody is twice on a photo). A single wrong "no" in a large group does not hide the right name; a group of up to four is barred by one.
- *"No":* `reject` inserts `face_rejections (face_id, person_id)` for every undecided face of the group that is not excluded, and sets faces `suggested` for that person back to `none`. Because the answer belongs to the faces, it goes with them into any later group. Queue `suggest_people` `asset:<id>` for the photos of the faces that lost a suggestion. If the next run mixes the refused faces with more than three times as many others, the person may be offered for the new group; `confirm` still skips the refused faces.
- *"Yes":* `confirm` leaves out faces refused for the person (unless `include_rejected`), faces on photos where the person is already confirmed on another face, and all but one of several group faces on one photo: keep the one nearest to the mean of the group, then the lower ID. Lock the `persons` row `FOR NO KEY UPDATE` before reading the faces, so two group decisions for one person cannot both name a face on the same photo. This rule is new for naming a group by hand too. `decideFaces` still allows a second face on a photo, because a person chose that very face.
- *Order and cursor:* with a suggestion first (`match_score DESC, id`), then `face_count DESC, id`. The cursor holds which of the two parts it is in, the key and the ID. Whether a group has a suggestion must be decided by the same condition in both parts: a `confirmed` match face. `suggested_total` (first page only, 2026-12-31) counts the groups of the suggestion part with that same condition and the same rules for which groups are listed (two or more undecided faces, no video faces), in the same statement or transaction snapshot as the page, ignoring cursor and limit.

**Suggested faces and their group.** A face is in a group as long as `cluster_id` is set and `decided_by IS NULL`, whatever its `person_status`. `suggest_people` changes `none` to `suggested` and back but sets neither column, so it never takes a face out of its group. Use this one condition everywhere: `face_count`, `photo_count`, `sample_face_ids`, `face_cluster_id` in filters, `decideFaceCluster`, `getFaceEmbeddings` and `store_clusters` (all do already), and `listFaces` with `undecided=true`. `status=none` is exact and shows only part of a group once suggestions arrive, so clients must not use it for a group. Decided faces keep their `cluster_id` until the next regrouping; `cluster_id` alone therefore lists them too.

**Search** (`searchAssets`). Recognise people's names (next paragraphs). Unless only names were given, look up `query_embeddings` for the active embedding model and the text to embed (`mm_search_key(query)`, or `other_words` if people were recognised), and set `last_used_at` if it is older than a minute. If it is missing and a worker whose `job_types` contain `embed_text` was seen in the last 60 s, queue `embed_text` with that key and wait as above. Photo vectors: `asset_embeddings` of the active model, `ORDER BY embedding::halfvec(768) <=> $1::halfvec(768)`. The daily clean-up keeps the 5,000 most recently used `query_embeddings`.

**Cut-off for meaning** (`searchAssets`, with and without people; user's decision 2026-12-16). Meaning gives every photo some similarity, so without a cut-off a search for two people and a word listed every photo of both. A photo found only by meaning needs a cosine similarity to the text of at least **0.10** (strong), or **0.08** with `include_weak`. Photos found by text are never cut. `listSimilarAssets` compares photos with photos, on another scale, and has no cut-off.

Measured on the real library (24,969 of 105,342 photos embedded, 18 test words, some in Hebrew; only scores and months were read):

| Word | Result |
|---|---|
| `snow` | median similarity 0.049. At 0.10 or more: 82 photos, 87% taken December to March (all photos: 23%). At 0.08 or more: 417, 59% |
| `child` | 6,307 photos at 0.10 or more |
| `dog` | 8 photos at 0.10 or more |

The cut-off is absolute because one value works for common and rare things; the mean plus some standard deviations does not (0 to 175 photos for `child`). Both numbers belong to the embedding model `siglip2-base-patch16-224` / `fp32-1`, its prompt included. They are constants in `backend/api/search.py`, not settings, and must be measured again for any other version ("Model change").

*Using them.* Compare the unrounded similarity in the API. Never put the cut-off into the `WHERE` of an index query: the scan would go on to its end looking for more rows. The similarity still adds to the score of a photo found by text when it is below the cut-off, so the order stays as before; `matched` gets `meaning` only from the cut-off in use.

*Counting* (`total`, `total_is_minimum`, `weak_count`). Candidates are the newest 1,000 photos found by text and the nearest 1,000 by meaning, whatever the `limit`, so one set gives the items and the counts, without a separate count over all embeddings (several seconds for 100,000 photos at the measured cost per photo). For names only, group 1 is the newest 1,000 photos of the people. With names only and `limit` 1 the whole query is not matched by text, and `total_is_minimum` is always true: the app sends this to read the names (`people`, `other_words`) and then lists the photos with `queryAssets`. `total` is the size of the union after the cut-off. The count by text is complete if a text query returned fewer than 1,000. The count by meaning is complete if every candidate was ranked exactly, or if the index scan returned a photo below the cut-off in use: everything further away is below it too. It is also complete if the scan returned fewer than 1,000 and the model has no more embeddings than the scan may read. If any count is not complete, `total_is_minimum` is true. `weak_count` is the number of candidates found only by meaning from 0.08 up to 0.10. An index scan is approximate, so counts by meaning may miss a few photos.

*Order by date* (`sort`). Choose the best `limit` first, then sort: `taken_at DESC NULLS LAST, id DESC` or `taken_at ASC NULLS LAST, id ASC`, as `queryAssets`.

**People's names in a search** (`searchAssets`, `SearchPerson` in openapi.yaml). Without this every word had to match inside one person, tag, place or path, so a query with two names found nothing. The server reads the names first, then searches the rest.

*Words.* The query and the stored names (`persons.search_key`) are split the same way, starting from the `mm_search_key` form: letters, digits and combining marks make words; apostrophes and quotation marks (`'`, `’`, `‘`, `׳`, `"`, `״`, `“`, `”`) are dropped without splitting; anything else, also a hyphen, is a space. In the query only, `,` `;` `&` `+` `/` `|` are also a *break*.

*Connecting words:* `and`, `with`, `of`, `the`, `a`, `in`, `at`, `on`; `ו`, `עם`, `ועם`, `גם`, `וגם`, `של`, `את`.

*Recognising,* from left to right:

1. A run of consecutive words fits a person if each word is a different whole word of their name, in any order ("levi anna" fits "Anna Ruth Levi"). A run does not cross a break, does not begin or end with a connecting word, and has at least one word of two or more letters (so "b" or "2014" alone is never a person).
2. People merged into another count with their own old name too, and stand for the surviving person. Only people with at least one confirmed face (their own or of somebody merged into them), or a video in which they are confirmed (0020; probable no longer counts since 2026-12-29), count; others would only empty the result.
3. At each word take the longest run that fits anyone; it stands for everybody it fits. "anna" fits "Anna" and "Anna Levi" alike.
4. If the first word of a run begins with `ו` and two or more letters follow, also try the run without that letter. Later words of a run are taken only as written, so `ו` before a name starts a new one. The longer run wins; if equal, the word as written ("ורד" is Vered if there is such a person, not "and Rad").
5. Two names that fit exactly the same people count once, with the `text` of the first: "anna, ben" where one person "Anna Ben" is the only fit gives one entry, `anna`. At most 20 names; later ones stay in `other_words`.

Different names may be satisfied by one person: "anna, levi" also finds photos of Anna Levi alone. Asking for different people would need a matching per photo, for little gain.

*The rest* (`other_words`): remove the recognised words and every connecting word in an unbroken row next to one, then take the remaining pieces between spaces with their spelling kept ("st mary's"), without punctuation at their start and end, joined by one space. Only a break between the connecting word and the name keeps it: in "anna, ben, and carl" the "and" touches "carl", so nothing is left. Connecting words elsewhere stay ("anna bread and butter" leaves "bread and butter"). If nobody is recognised, `other_words` is the whole search key and the search works as before names were read (plus the cut-off for meaning).

| Query | People | `people[].text` | `other_words` |
|---|---|---|---|
| `Anna and Ben` | Anna Levi, Ben Levi | `anna`, `ben` | empty |
| `Anna Levi, Ben at the beach` | the same | `anna levi`, `ben` | `beach` |
| `Anna, Ben, and Carl` | Anna Levi, Ben Levi, Carl | `anna`, `ben`, `carl` | empty |
| `אנה ובן בים` | אנה, בן | `אנה`, `בן` | `בים` |
| `Anna` | Anna Levi, Anna Cohen | `anna` (two persons) | empty |
| `Rose garden` | Rose Cohen | `rose` | `garden` |
| `ann` | Anna Levi | none (not a whole word) | `ann` |

*Results.* The groups and their order are in openapi.yaml. Inside a group: the score, then newest first (`taken_at DESC NULLS LAST, id DESC`). The score is as before, the sum of the weights of everything in `matched` plus the similarity, each kind once. Text matching of the whole query uses the original words (at most 8) and the same candidates (newest 1,000) as before; `other_words` is matched the same way but only within the photos of the people. A photo that shows the people and matches the whole query by text belongs in group 1, not 2. If group 1 already holds 1,000 photos, the whole query is not matched: group 2 could not be shown, `matched` and the score of group 1 then lack what it would have added, and `total_is_minimum` is true. Group 3 holds only photos that reach the cut-off ("Cut-off for meaning"). It is empty when `other_words` has no embedding (`worker_offline`, `timeout`, `not_ready`) and when there are no other words (`not_needed`). It comes last because meaning is less certain than text, and a common word can still match thousands of photos of a person, which would push out the photos whose tag or place is the whole query.

*Meaning.* The text embedded, `query_key` and the `embed_text` payload are `other_words`, so recognised names are not sent to the worker or stored. With only names there is no embedding lookup, no job, no wait and no look at the model: `not_needed`. The known cost: for a person called Rose, "rose" no longer finds flowers by meaning, only by text.

*Speed* (no migration). `id, name, search_key, merged_into_id` of `persons` are read in one query and matched in the API, without a cache or index. Confirmed faces are checked for the candidates only, in one query (`faces_person`). Each name gives all its person IDs, with merged ones, to one `EXISTS` on `faces` or on confirmed rows of `video_people` (0020; confirmed only since 2026-12-29, whatever `include_probable_videos` says), like `person_ids`, with separate parameters, because `person_status` of the filter may include suggestions. Never run one query per person. For the similarity, HNSW with a narrow filter stops after `hnsw.max_scan_tuples` and loses photos, so up to 5,000 photos of the people (`_EXACT_LIMIT`, after the filter) are ranked by exact distance, without the index (0.05 to 0.09 ms per photo in the test runs). Above 5,000 the HNSW index is used, with the people as a condition and `hnsw.max_scan_tuples` raised to 40,000 for that transaction (`_INDEX_SCAN_LIMIT`; the default is 20,000); it gives the nearest 1,000 photos. If it returns fewer and none of them is below 0.08, the scan ended before the cut-off, so the newest 5,000 photos of the people are also ranked exactly and merged in, and `total_is_minimum` is true; older photos the scan did not reach can then be missing. If one is below 0.08, the rest is too and nothing more is needed. Only photos found in one of these ways get a similarity.

Measured 2026-12-16 on the dev PC with synthetic data (5,000 persons, 100,000 photos; query embeddings already stored, so no wait for the worker; `backend/api/tests/perf_search_people.py`, `limit` 200), median / slowest of 5 runs. Both columns are from one run and read people's names; "before" is the search without the cut-off, with the nearest `limit` photos as candidates:

| Query | Now | Before the cut-off |
|---|---|---|
| One full name | 482 / 522 ms | 335 / 696 ms |
| One person in 30,000 photos | 218 / 265 ms | 132 / 192 ms |
| Two names | 235 / 290 ms | 206 / 266 ms |
| A name that fits about 70 people | 120 / 125 ms | 291 / 391 ms |
| Name and a word | 368 / 501 ms | 375 / 441 ms |
| Person in 30,000 photos and a word | 709 / 1,175 ms | 4,186 / 4,463 ms |
| Name that fits about 70 people and a word | 838 / 993 ms | 678 / 765 ms |
| Two names and a word | 408 / 550 ms | 573 / 753 ms |
| No name, one word | 285 / 507 ms | 217 / 589 ms |
| No name, two words | 754 / 982 ms | 340 / 453 ms |

Reading the names is 41 to 81 ms of this (median). The times of one query differ between runs by up to about half, so small differences mean nothing.

The index path (a person in more than 5,000 photos, and a word), from `backend/api/tests/perf_search_bursts.py` (100,000 photos in bursts of 20 near-identical ones; median / slowest of 3 runs). Every case filled the limit with exactly the nearest photos:

| Photos of the person | `limit` 200 | `limit` 500 |
|---|---|---|
| 6,000, farthest from the text | 1,046 / 1,109 ms | 550 / 569 ms |
| 30,000, farthest from the text | 1,573 / 1,936 ms | 1,379 / 1,384 ms |
| About 6,000, spread evenly | 835 / 952 ms | 766 / 789 ms |
| 30,000, spread evenly | 505 / 520 ms | 614 / 619 ms |

The NAS has not been measured and will be slower.

**Several people chosen in the app** use the filter `person_ids` (all of them, at most 20, confirmed faces only by default). `queryAssets`, `getTimeline`, `AssetSelection` and saved views share the same `AssetFilter`, so lists, counts, date strip and bulk edits agree and need no change. For "any of these people" there is `person_any`: a list of entries, all of which must be shown, each by any one of its people. It is one `EXISTS` on `faces` per entry (since 0020 `EXISTS` on `faces` OR `EXISTS` on `video_people`, confirmed rows only unless `include_probable_videos`, "People in videos"), with the merged people resolved for all entries in one query, and the same `person_status` as `person_ids`. Like `person_ids` it is not checked against `persons`: an unknown or deleted person is nobody, never 404, and a saved view stores the IDs as sent and follows merges when it is opened. (A person with a confirmed face, or confirmed in a video, cannot be deleted.) It is a condition of its own for `AssetSelection`.

**A search of names only** is shown by the app as a normal list: `person_any` with the IDs of each entry of `people`, added to the filter in use, through `queryAssets` and `getTimeline`, with no limit and in date order. This equals group 1 while `include_suggested_people` is false. The list holds only photos that show the people; photos of group 2 (say, a tag "Anna's birthday" on a photo without her face) are left out, and the app does not offer them. If `person_count` of an entry is above 100, the filter cannot hold the name and the app keeps the search results.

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
| People of videos confirmed, removed or added | `undoChange(change_id)` from `bulkSetVideoPeople` |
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

**Photo counts** (`Person.photo_count` with `media_kind: image`, faces on images only since 0022, `Person.video_count` with `media_kind: video`, `photo_count` of a face group) must equal the filter's result, so they use the filter's conditions, not those of the face counts next to them. The differences: `count(DISTINCT asset_id)`; the photo needs a visible file that is present (the face counts also include photos whose files are all missing); and `person_ids` does not look at the face model, while `face_cluster_id` does. Count them in the query that already groups the faces (`faces_person`, `faces_cluster`), never with one filter query per person or group; a person's videos are counted from `video_people_person` in the same query ("People in videos"). A test compares each count with the filter's timeline sum. They are as old as the response; the title of an open list uses the timeline sum.

## Other decisions

- **Rows for claims, columns for the answer.** `asset_dates` and `asset_locations` keep every claim with its source; `assets` holds the winner for fast filters. This also makes a bulk place assignment undoable.
- **Tables added to the agreed list:** `folders` (lets clients name a destination by ID), `asset_dates` and `asset_locations`, `ai_models` (model name and version once, not in every row), `query_embeddings`, `face_rejections` (a face can reject several people), `scan_issues`, `job_types`, `workers`, `app_settings`.
- **One tag namespace.** A rule and a person who both say "summer" mean the same tag.
- **Roles** (decided 2026-12-13): the admin is the only one who changes folders and photo files: `createFolder`, `moveFiles`, `undoFileBatch`, `saveEdit`, `previewEdit` and `createDerivedAsset`, besides the other admin operations in openapi.yaml. Members change only what the database says about photos: tags, faces, people, dates, places, descriptions, place suggestions, questions, answers, facts, their own state, sets and saved views. An `.xmp` sidecar written after a member's change is a copy of the database, not a change of a photo file. A scan only reads the library, so members may start a whole-library scan (decided 2026-12-22; "Scans: schedule and report"), now of every source or one whole source. Adding, changing and removing source folders and browsing the server's folders are admin only (decided 2026-12-22; "Sources").
- **Shared sets** (decided 2026-12-13): there are no private sets; every set is shared. Any member may create, rename, delete and change the photos of any set, not only its owner, and undo those changes (`undoChange`). `sets.owner_id` only records who created it. Migration 0012 dropped `sets.visibility`; sets that were private became shared. Saved views keep `visibility` and the old rule (owner, or the admin for a shared one; another user's private view is 404).
- **Plain HTTP** on the home network is accepted (decided 2026-12-13), knowing that session tokens and photos can be read by other devices on that network.
- **Merging people cannot be undone.** Merged IDs keep working.
- **`halfvec` indexes** over full `vector` columns halve index memory. Estimate: 200 to 250 MB for photo search, and about 150 to 200 MB for the two face indexes together (about 135,000 faces; a face is in one of them, by `decided_by`). Only search reads the photo index; the face indexes are read by background jobs.
- **Request size:** 1 MiB for client JSON (the largest real requests, 1,000 IDs or 500 moves, are under 100 KB), 8 MiB on `/worker/*` (300 faces of 512 numbers are about 3 MB of JSON), 500 MiB for an uploaded derived file, streamed to disk rather than held in memory. Over the limit: 413 `payload_too_large`.
- **Filter booleans:** `undated`, `favourite` and `unreadable` act only when true, so a client can send its checkbox state as it is; `has_location` works both ways; `missing: false` hides photos without files.
- **Postponed:** Hebrew captions, the Android viewer (the API stays free of desktop-only features). Videos were added on 2026-12-22 ("Videos"), without AI.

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

Not known yet: caption quality has not been confirmed by the user, and family recognition accuracy is untested. The number and total size of the videos in the library (needed to know how long their first scan takes) can be counted by a local script that reports only counts and bytes per extension.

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

For the user (Sources, 0016):

5. The name of the first source is "Photo library" until the admin renames it. Another name?
6. With one source the folder tree looks as before; with two or more, the sources are its top level. Or always show the source level?
7. A source on a removable disk that is plugged in as another drive letter is a different folder; the admin points it again (`updateSource`). Acceptable?

For the user (Videos, 0017):

8. iPhones keep a 2 to 3 second clip beside each photo ("Live Photos", `IMG_1234.HEIC` and `IMG_1234.MOV`). Show these clips as videos of their own (the design now), or hide clips that sit beside a photo of the same name?
9. The first check after the update finds every video already on the disks and announces them once ("2,000 new videos"), and reading each video once may take hours. Fine, or should that first import be silent?
10. Phones store a video's time correctly. Some cameras store local time as if it were universal time; their videos would then be off by the difference between local and universal time (the date is rarely affected). Accept for now?

For the user (Playback copies, 0018):

11. Every video gets a copy, phone videos in H.264 too (one rule). Copies of HD and 4K phone videos take about as much disk on the PC as the videos themselves, and 4K converts at about real time. Fine, or should phone videos that the app can already play be played from the original instead?
12. A double-click on a video tile opens the outside player, while a double-click on a photo tile keeps its current action. Is that difference wanted, or should a double-click on a video tile open the viewer as for photos?
13. Space in the viewer shows the next photo today. The design: on a video that is not playing, Space plays it (as asked); while it plays, Space pauses and resumes, and the arrow keys still go to the next or previous photo. Agreed?
14. When the server moves to the NAS (4 GB), converting 4K videos may need up to about 1 GB of memory. Make copies only on the PC until then, or switch them off on the NAS?

For the user (People in videos, 0020):

15. A borrowed place needs only one nearby photo with a location, and photos agree when all lie within 0.5 km of their middle (any two within 1 km). Fine, or should it need two photos, or another distance?
16. Answered 2026-12-29: guesses no longer count in the person filters, name search or `Person.video_count`; they are reviewed from the People list ("Guesses count only when confirmed").

For the user (Scope, 0021):

17. In a source of year folders, files directly in the source folder (not in any year folder) are out of scope and hidden, like the other folders outside it, because the year rule never read them. Fine, or should they be shown?

For the user (Faces in videos, 0022):

18. Confirmed video faces are not used to suggest names for photo faces or groups, so photos behave exactly as before. Use them there too later (more matches, also more doubtful ones)?
19. A confirmed face in a video also overrules an earlier "No" for that person in that video (the newer decision wins), and while it stays confirmed the person cannot be removed from the video. Fine?
20. Clearing the last confirmed face of a person in a video takes away the confirmation it made, unless a member had also confirmed the person in that video directly. Fine?

Decided: years from 1997 with no upper limit; captions in English only for now. On 2026-12-13: roles and shared sets, plain HTTP ("Other decisions"); the search model ("AI rules"); moves on Windows ("Moving a file"); local files do not follow a moved photo ("Two roots").
