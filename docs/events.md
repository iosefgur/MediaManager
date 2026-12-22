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
| `resync` | `ResyncEvent` | Too much changed to list: bulk change, scan, merge, or lost events | Everyone (`events_lost`: that client) |
| `asset.changed` | `AssetChangedEvent` | Dates, locations, tags, faces, descriptions, edits, files, previews or metadata changed | Everyone |
| `set.changed` | `SetChangedEvent` | A set's details or photos changed, or it was deleted or restored (undo) | Everyone (every set is shared) |
| `person.changed` | `PersonChangedEvent` | A person was added, renamed, merged or deleted (`deleted`), or their confirmed or suggested faces changed (also from `suggest_people`) | Everyone |
| `face_clusters.changed` | `FaceClustersChangedEvent` | `cluster_faces` replaced every group of unnamed faces | Everyone |
| `face_cluster_suggestions.changed` | `FaceClusterSuggestionsChangedEvent` | `suggest_groups`, or a `reject` of a group, changed the suggested name of at least one group; the groups stay the same | Everyone |
| `question.changed` | `Question` | A question was asked, answered or dismissed | Everyone |
| `job.changed` | `Job` | A `move_files` or `undo_file_batch` job progressed (at most once a second) or ended | The user who started it, and the admin |
| `scan.changed` | `Scan` | A scan was started, progressed (at most once a second) or ended | Everyone (members may start a scan and are told what it found) |
| `status.changed` | `Status` | The worker came online or went offline, the library became available, unavailable or writable, Gemini was switched, or the number of open questions changed | Everyone |

AI results: `detect_faces` sends `asset.changed` with `faces` for its photo; `suggest_people` sends `person.changed` for each person whose suggestions changed, and `asset.changed` with `faces` only when it ran for one photo; `embed_image` and `embed_text` send nothing.

A `scan.changed` whose status is not `running` is the client's cue to call `getScanReport` with the highest scan ID it has reported, and to show "12 new photos, 3 changed - Show" if anything was found (docs/architecture.md, "New and changed photos from a scan"). The `resync` with reason `scan` that follows still asks every client to fetch again what is on screen. A client that was offline calls `getScanReport` at its next start; nothing is replayed.

Ratings and favourites are personal, so they send no event. A second device sees them at its next fetch.

A derived file (`createDerivedAsset`, saved on the server's disk while the NAS is read-only) sends `asset.changed` with aspect `files` for the new photo and its source. A local file found or gone in a scan is a `files` change like any other. `screen` images are made on demand and send no event; `previews` refers to `thumb` and `preview` only.

An undo (`undoChange`, `undoFileBatch`) sends the same events as the change it reverses. An `asset.changed` may name a hidden photo; clients ignore IDs they do not show.

## Inside the server

Code that changes data calls `pg_notify('mm_events', <Event JSON>)` in the same transaction, so a rollback also cancels the event. The API process listens on `mm_events` and forwards each event to the permitted clients. PostgreSQL limits a notification to 8,000 bytes: for `question.changed` and `job.changed`, notify `{"type", "id"}` only and let the API process load the rest. The channel `mm_jobs` wakes job runners; its payload is `nas` or `worker`.
