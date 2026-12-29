# Live events (WebSocket)

Endpoint: `GET /api/v1/events` (`openEventStream`). All messages are JSON text. Every payload schema is in `docs/openapi.yaml` under `components/schemas`.

## Connection

1. The client connects. No token goes in the URL, because URLs end up in logs.
2. Within 5 seconds the client sends `EventAuth`: `{"type": "auth", "token": "<session token>"}`. Worker tokens are refused.
3. The server answers with a `ready` event that contains the current `Status`.
4. The client sends nothing more. The server sends a WebSocket ping every 30 seconds and closes the connection after two missed pongs.

| Close code | Meaning | Client action |
|---|---|---|
| 4401 | No valid token in time, or the session ended | Sign in again |
| 1001 | Server is restarting | Reconnect |
| 1009 | The client sent a message over 4 KiB | Fix the client; do not reconnect in a loop |
| other | Connection lost | Reconnect after 1, 2, 4 ... 30 seconds |

## Rules

- Events are hints to fetch again, not a second source of data. They are sent only after the database transaction commits.
- Nothing is stored or replayed. After every reconnect, fetch again whatever is on screen.
- If a client reads too slowly (more than 500 waiting messages), the server drops its queue and sends one `resync` with `events_lost`.
- A change to more than 200 photos sends `resync` instead of `asset.changed`.
- The person who made a change receives the event too. Clients must tolerate this, and must ignore event types they do not know.

## Events

Envelope: `Event` (`type`, `at`, `data`).

| `type` | `data` schema | Sent when | Sent to |
|---|---|---|---|
| `ready` | `Status` | Sign-in on the socket succeeded | That client |
| `resync` | `ResyncEvent` | Too much changed to list: bulk change, scan, merge, a source removed or brought back or its scope changed (`source`), or lost events | Everyone (`events_lost`: that client) |
| `asset.changed` | `AssetChangedEvent` | Dates, locations, tags, faces, the people of a video (`people`), descriptions, edits, files, previews, metadata or the playback copy (`playback`) of a photo or video changed | Everyone |
| `set.changed` | `SetChangedEvent` | A set's details or photos changed, or it was deleted or restored (undo) | Everyone (every set is shared) |
| `person.changed` | `PersonChangedEvent` | A person was added, renamed, merged or deleted (`deleted`), their confirmed or suggested faces changed (also from `suggest_people`), or the videos they are confirmed, probable or removed in changed (also from `borrow_from_photos`) | Everyone |
| `face_clusters.changed` | `FaceClustersChangedEvent` | `cluster_faces` replaced every group of unnamed faces | Everyone |
| `face_cluster_suggestions.changed` | `FaceClusterSuggestionsChangedEvent` | `suggest_groups`, or a `reject` of a group, changed the suggested name of at least one group; the groups stay the same | Everyone |
| `question.changed` | `Question` | A question was asked, answered or dismissed | Everyone |
| `job.changed` | `Job` | A `move_files` or `undo_file_batch` job progressed (at most once a second) or ended | The user who started it, and the admin |
| `scan.changed` | `Scan` | A scan was started, progressed (at most once a second) or ended | Everyone (members may start a scan and are told what it found) |
| `status.changed` | `Status` | The worker came online or went offline, a source became available or unavailable (`library_available`, `unavailable_source_ids`), the library became writable, Gemini was switched, or the number of open questions changed | Everyone |
| `source.changed` | `SourceChangedEvent` | The admin added, renamed, re-pointed, rescoped, removed or brought back a source folder | Everyone (no path is sent) |

AI results: `detect_faces` sends `asset.changed` with `faces` for its photo, and `detect_video_faces` for its video; `suggest_people` sends `person.changed` for each person whose suggestions changed, and `asset.changed` with `faces` only when it ran for one photo or video; `embed_image` and `embed_text` send nothing. `sample_video_frames` sends nothing (its frames are not visible to clients).

A `scan.changed` whose status is not `running` is the client's cue to call `getScanReport` with the highest scan ID it has reported, and to show "12 new photos, 3 changed - Show" if anything was found (docs/architecture.md, "New and changed photos from a scan"). The `resync` with reason `scan` that follows still asks every client to fetch again what is on screen. A client that was offline calls `getScanReport` at its next start; nothing is replayed.

Every scan reads one source. A scan of every source is a row of scans, one per source in ID order, each with its own `scan.changed`; the report after each one may grow the notice ("12 new photos" becomes "15 new photos"), which is intended. A new source (`createSource`) gets `source.changed` (`added`) at once and its photos arrive through its scan. Removing a source (`deleteSource`) or bringing it back sends `source.changed` and then `resync` with reason `source`, because the photos of the whole source were hidden or shown; clients fetch the top level of `listFolders` and whatever is on screen again.

A new scope (`updateSource` with `scope` or `first_year`) hides the files outside it and shows the files inside it at once, in that request (docs/architecture.md, "Sources", Scope). It sends `source.changed` (`updated`) and, if any photo or video was hidden or shown, `resync` with reason `source`: no `asset.changed` per photo, however few. Clients fetch the folder tree (`listFolders` from the top; a folder on screen that is now out of scope answers 404, so go to its source) and whatever is on screen again; people counts, the timeline and search results change with it. Photos in folders that were never read hold nothing to show yet: after a wider scope they arrive through the scan it queues (`scan.changed`, then `getScanReport`). `previewSourceScope` sends nothing. A scan never hides or shows files because of the scope; it only skips folders outside it.

Videos send the same events as photos: `asset.changed` with `previews` when the poster frame is made (or `corrupt_video` is set), with `metadata` when ffprobe's results are stored, and every other aspect as for photos. Since 0022 their faces send `faces` like a photo's (docs/architecture.md, "Faces in videos"); their people send `people` (below). A video's playback copy sends `asset.changed` with `playback` whenever `AssetSummary.playback` changes: `make_playback` made it (`ready`) or cannot make it (`failed`), `reprocessAssets` for `make_playback` set it back to `pending` (`resync` with `bulk_change` for more than 200 videos), or `streamVideo` found its file gone and queued it again (`pending`). A viewer showing "Getting this video ready…" fetches the photo again on that event and offers Play when it is `ready`; nothing else waits on it. Creating a stream link (`createStreamLink`) and playing (`streamVideo`) send nothing otherwise. `Status.video_tools_available` is checked when the server starts, so it arrives with `ready` and never changes by itself; there is no `status.changed` for it.

People in videos (docs/architecture.md, "People in videos"). `bulkSetVideoPeople` and its undo send `asset.changed` with `people` for the videos whose rows changed (`resync` with `bulk_change` for more than 200) and `person.changed` for each person whose rows changed. The job `borrow_from_photos` sends, in the transaction that calls `finish_job`, `asset.changed` with `people` for each video whose guesses changed (added, dropped, or their nearby photos changed) and with `location` for each video whose borrowed place was added, changed or dropped, one event per video with both aspects if both changed; `person.changed` for each person in those rows. A `library` run that changes more than 200 videos sends one `resync` with `bulk_change` instead of the `asset.changed` events, and still sends `person.changed` (there are few people). A run that changes nothing sends nothing. Confirming or clearing a face, or a photo's new date or place, sends its own events as before; the videos near it follow when their queued job runs, usually within seconds. A decision about a face on a video (`decideFaces`) changes that video's people in the same transaction: it sends `asset.changed` with `faces` and `people` for the video and `person.changed` for each person whose faces or videos changed (the person confirmed, and a person whose confirmation from faces went). If that brings a guess back, it follows with the video's `borrow_from_photos` job. `bulkSetVideoPeople` `remove` that takes back suggestions on the video's faces adds `faces` to the video's `asset.changed`. A client showing a person's list fetches it again on `person.changed`; a tile or viewer showing a video fetches it again on `asset.changed` with `people`.

Ratings and favourites are personal, so they send no event. A second device sees them at its next fetch.

A derived file (`createDerivedAsset`, saved on the server's disk while the NAS is read-only) sends `asset.changed` with aspect `files` for the new photo and its source. A local file found or gone in a scan is a `files` change like any other. `screen` images are made on demand and send no event; `previews` refers to `thumb` and `preview` only.

An undo (`undoChange`, `undoFileBatch`) sends the same events as the change it reverses. An `asset.changed` may name a hidden photo; clients ignore IDs they do not show.

## Inside the server

Code that changes data calls `pg_notify('mm_events', <Event JSON>)` in the same transaction, so a rollback also cancels the event. The API process listens on `mm_events` and forwards each event to the permitted clients. PostgreSQL limits a notification to 8,000 bytes: for `question.changed` and `job.changed`, notify `{"type", "id"}` only and let the API process load the rest. The channel `mm_jobs` wakes job runners; its payload is `nas` or `worker`.
