# Family Photos desktop app: a design tour

_Level: tour · Analysis 4 of `D:/proj/MediaManager/frontend` · Generated 2026-12-20T14:38:57+00:00_

## What the app is for

MediaManager is a family photo system. This analysis covers its desktop client, **Family Photos**: a Tauri 2 application whose Rust shell hosts a React 19 + TypeScript single-page app. It is the only user-facing client of the MediaManager REST API (FastAPI, port 8775 by default) and of its live-event WebSocket.

The client never talks to PostgreSQL, the AI worker or the NAS share. README and `docs/architecture.md` say clients use only the API. The same executable doubles as the Windows screensaver (`/s`, `/c`, `/p`).

About 37k lines including a 5.5k-line generated schema: roughly 60 components, 20 state modules, 13 data modules, 29 lib modules, 7 platform adapters, 5 saver files and 7 Rust files.

## Context: how the parts connect, by protocol

This is the big picture. Everything the user does passes through the React app, then the Tauri IPC into the Rust shell, which is the only component that touches the network, the credential store or other programs. Towards the server there are exactly two channels: REST requests and one WebSocket for live events.

| Link | Protocol | What travels |
|---|---|---|
| React app to Rust shell | Tauri IPC: `invoke` commands and a `Channel` | Requests, token calls, editor and saver commands, socket events |
| Rust shell to API server | REST over HTTP(S), `/api/v1`, default port 8775 | All data: photos, folders, tags, people, sets, search |
| Rust shell to API server | WebSocket `/api/v1/events` | Live "something changed" hints |
| Rust shell to Windows Credential Manager | OS keyring | The session token |
| Rust shell to external editors | Process launch with one work file | Original photo out, edited file back |
| API server to PostgreSQL | SQL plus `pg_notify` on `mm_events` | Data and event source (never contacted by the client) |
| API server to NAS | SMB, read-only | Original files (never contacted by the client) |
| AI worker to API server | HTTP with a worker token | Face and embedding results (never contacted by the client) |

Design consequence: the web view has no network access of its own (the CSP allows only `ipc:`), so every outside effect is a named, validated Rust command.

**System context: the desktop app and the MediaManager parts it talks to**

```mermaid
flowchart LR
  user(["Family member"])
  subgraph pc["Family PC"]
    subgraph app["Family Photos desktop app (frontend)"]
      webview["React app in web view"]
      shell["Tauri Rust shell"]
    end
    cred[("Windows Credential Manager")]
    editors["External editors"]
    api["API server FastAPI + job runner + watcher"]
    db[("PostgreSQL 16 + pgvector")]
    worker["AI worker ONNX"]
  end
  nas[("NAS photo library")]
  user --> webview
  webview -->|"Tauri IPC invoke and Channel"| shell
  shell -->|"REST HTTP /api/v1 on port 8775"| api
  shell -->|"WebSocket /api/v1/events"| api
  api -.->|"live events: asset, person, set, scan, job, status"| shell
  shell -->|"keyring: session token"| cred
  shell -->|"launch with one work file"| editors
  api -->|"SQL + pg_notify mm_events"| db
  api -->|"SMB file reads, read-only"| nas
  worker -->|"worker HTTP API, worker token"| api
```

## High-level parts of the frontend

The frontend is layered. The **UI** reads **state** stores and calls **data** hooks; both use the **typed API client**, which calls the **Rust shell** through Tauri commands. **Platform adapters** wrap shell commands for tokens, preferences, editors and the screensaver. A **pure logic library** holds framework-free helpers. **Screensaver mode** is a second, small entry point that reuses the UI pieces and the API client.

**High-level parts of the frontend**

```mermaid
flowchart TD
  goal["Family Photos desktop app"]
  ui["React UI: components"]
  state["State: Zustand stores"]
  data["Data hooks and loaders"]
  lib["Pure logic library"]
  apic["Typed API client"]
  platform["Platform adapters"]
  saver["Screensaver mode"]
  shell["Tauri Rust shell"]
  server["MediaManager API server"]
  goal --> ui
  goal --> saver
  ui --> state
  ui --> data
  ui --> lib
  data --> lib
  data --> apic
  state --> apic
  state --> platform
  saver --> ui
  saver --> apic
  apic -->|"invoke api_request"| shell
  platform -->|"invoke token, saver, edit commands"| shell
  state -->|"ws_connect Channel"| shell
  shell -->|"HTTP and WebSocket"| server
```

## Tauri shell: the allow-listed gateway

The Rust shell registers 31 commands and two managed states. `net.rs` validates the server origin, checks every request path starts with `/api/v1/` and stays on that origin, passes only allow-listed headers and methods, and supports cancellation by request id. It also opens the single events WebSocket. Other modules: `secrets.rs` (token in the OS keyring), `editors.rs` (the only place that starts another program), `saver.rs` (screensaver modes) and `winstate.rs` (window geometry, full screen).

**Rust shell structure**

```mermaid
classDiagram
  class Net {
    origin
    client
    pending
    ws
  }
  class NetCommands {
    +set_server(origin)
    +api_request(req)
    +api_cancel(id)
    +ws_connect(on_event)
    +ws_send(text)
    +ws_close()
  }
  class Secrets {
    +token_get()
    +token_set(token)
    +token_delete()
  }
  class Saver {
    +parse_mode(args)
    +saver_settings_get()
    +saver_install()
    +saver_exit()
  }
  class Editors {
    +editors_detect()
    +edit_prepare(asset_id)
    +edit_launch(editor_id, path)
    +edit_scan(asset_id)
    +edit_upload(asset_id, path)
  }
  class WinState {
    +restore(window)
    +window_set_fullscreen()
  }
  NetCommands --> Net : uses
  Editors --> Net : target()
  class Run {
    +run()
  }
  Run --> Net : manages
  Run --> Saver
  Run --> WinState
  Run --> Secrets : registers
  Run --> Editors : registers
```

## Typed API client

`schema.d.ts` is generated from `docs/openapi.yaml`. A single `openapi-fetch` client has its fetch replaced by `transportFetch` and an auth middleware that adds the Bearer token and reports 401s. `call()` turns the result into data or a thrown `ApiError`. In Tauri the transport invokes `api_request`; in a plain browser (tests, vite dev) it uses `fetch`.

**API client layer**

```mermaid
classDiagram
  class ApiClient {
    +api GET POST PUT PATCH DELETE
    +setToken(token)
    +setUnauthenticatedHandler(fn)
  }
  class AuthMiddleware {
    +onRequest() adds Bearer token
    +onResponse() 401 signs out
  }
  class Call {
    +call(promise) data or ApiError
  }
  class Transport {
    +configureServer(raw)
    +transportFetch(request)
    +decodeTauriResponse(buffer)
  }
  class ApiError {
    code
    status
    details
    retryAfter
  }
  class Schema {
    paths
    components
  }
  ApiClient --> AuthMiddleware
  ApiClient --> Transport : custom fetch
  ApiClient ..> Schema : typed by
  Call ..> ApiError : throws
  Transport ..> ApiError : network
```

## State: Zustand stores

Module-level Zustand stores hold shared state: `useSession` (sign-in phase), `useBrowse` (what list is shown), `useNav` (viewer and history), `useLive` (connection and invalidation counters), `useSelection`, `useUi`, `useFolders`, `useEdit` and the not-yet-wired `useUndo`. Components read with selectors; actions keep invariants, and the stores are also usable outside React.

**State stores and their links**

```mermaid
classDiagram
  class useSession {
    phase
    user
    restore()
    signIn()
    signOut()
  }
  class useBrowse {
    filter
    sort
    search
    before
    mode
    chooseFolder()
    showPerson()
    setSearch()
    openSet()
  }
  class useNav {
    viewerId
    pendingScroll
    goBack()
    goForward()
  }
  class useLive {
    connection
    status
    epoch
    peopleEpoch
    setsEpoch
    clustersEpoch
    changed
    handleEvent()
  }
  class useSelection {
    ids
    cursor
  }
  class useEdit {
    sessions
    startEdit()
    saveEdit()
  }
  class useUndo {
    enabled false
    undoStack
    redoStack
  }
  class NavHistory
  useNav --> NavHistory
  useNav ..> useBrowse : snapshots
  useSession ..> useLive : stopEvents
  useSession ..> useBrowse : resetBrowse
  useLive ..> useSession : auth lost 4401
```

## Data hooks and loaders

`src/data` turns state into requests. `usePager` keeps a window of photos for one query with cursors in both directions. `queries.ts` builds the page fetchers (browse, search, similar, duplicates). `useSearchRead` classifies a search as a name list or ranked results. `ThumbLoader` loads thumbnails six at a time with an LRU cache. Face crops, timeline months and one-shot remote loads have their own small hooks.

**Data hooks and loaders**

```mermaid
classDiagram
  class usePager {
    items
    hasMore
    hasPrev
    loadMore()
    loadPrev()
    jump(start)
    showAt(key, id)
    patch(id, change)
  }
  class FetchPage {
    cursor
    signal
    start
  }
  class Queries {
    browsePage()
    searchPage()
    readSearch()
    similarPage()
    duplicatesPage()
    fetchAll()
  }
  class useSearchRead {
    kind
    info
    personAny
  }
  class ThumbLoader {
    concurrency 6
    request(id, version)
    cached(id, version)
  }
  class UrlCache {
    max
    get(key)
    set(key, url)
  }
  class Images {
    fetchImage()
    loadViewerImage()
  }
  usePager --> FetchPage : runs
  Queries ..> FetchPage : creates
  useSearchRead --> Queries : readSearch
  ThumbLoader --> UrlCache
  ThumbLoader --> Images : fetchImage
```

## React UI

`main.tsx` picks the screen by launch mode. `App` shows sign-in or the main layout: Header, Sidebar and **Library**. Library is the hub: it computes the query key, runs the pager and feeds the virtualized **Grid**, the **Viewer**, slideshow and dialogs. **PeoplePanel** (about 2,000 lines) covers people, groups of unnamed faces and suggestions. All visible text comes from `i18n/strings.ts`.

**Main UI components**

```mermaid
classDiagram
  class App
  class Header
  class SearchBox
  class Sidebar
  class FolderTree
  class Timeline
  class SetsPanel
  class PeoplePanel
  class SavedViews
  class Library
  class Grid
  class Thumb
  class Viewer
  class InfoPanel
  class TagPicker
  class BulkTagDialog
  class Slideshow
  class EditBanner
  App *-- Header
  App *-- Sidebar
  App *-- Library
  App *-- EditBanner
  Header *-- SearchBox
  Sidebar *-- FolderTree
  Sidebar *-- Timeline
  Sidebar *-- SetsPanel
  Sidebar *-- PeoplePanel
  Sidebar *-- SavedViews
  Library *-- Grid
  Grid *-- Thumb
  Library *-- Viewer
  Viewer *-- InfoPanel
  InfoPanel *-- TagPicker
  Library *-- BulkTagDialog
  BulkTagDialog *-- TagPicker
  Library *-- Slideshow
```

## Pure logic library and platform adapters

`src/lib` has framework-free helpers that are unit tested: filter keys, justified row layout, viewer zoom maths, `NavHistory`, the thumbnail queue, bulk runners for naming groups, slideshow ordering, themes and role permissions. `src/platform` wraps shell commands (secrets, preferences, editors, screensaver, window) in small functions that also work outside Tauri, using memory or localStorage.

## Screensaver mode

The same executable runs as `FamilyPhotos.scr`. `/s` plays the chosen set (`SaverApp`), `/c` lets the user pick a set (`SaverConfig`), `/p` shows nothing. The saver connects with the stored token but never signs in or deletes it, loads up to 3,000 photos and plays them; any input exits. On failure it shows a clock and retries every minute.

## Pattern: sandboxed gateway

The web view cannot connect to anything. Rust commands hold the single configured origin and act as a gateway for HTTP, WebSocket, secrets and file access. Tauri capabilities scope commands per window.

## Pattern: events as hints, epoch invalidation

Per `docs/events.md`, an event is only a hint to fetch again. `handleEvent` converts events into monotonic counters (`epoch`, `peopleEpoch`, `setsEpoch`, `clustersEpoch`, `suggestionsEpoch`) and a per-asset changed map. Consumers put a counter in their effect dependencies and refetch quietly. Reconnect bumps everything, so nothing needs replaying.

## Patterns: global stores, cursor pager, contract-first client

- **Global stores** (`pattern.store`): Zustand stores outside React components; server lists live in `usePager`, not in the stores.
- **Cursor paging** (`pattern.pager`): a window of results with next and previous cursors, jump-to-start, quiet reload from the first visible photo; Grid virtualizes rows.
- **Contract first** (`pattern.contract`): `docs/openapi.yaml` generates the types; `call()` unifies errors.
- **Adapter** (`pattern.adapter`): `isTauri()` switches between Tauri and browser behaviour, so Vitest with jsdom can run the whole UI.

## Patterns: bounded loaders, optimistic updates, history

- **Bounded loader with LRU** (`pattern.loaderQueue`): 6 thumbnails at once, newest first, 700 cached URLs; 24 in the viewer; 8 face crops at once, 2,000 cached.
- **Optimistic update** (`pattern.optimistic`): ratings, favourites and set reordering update locally, call the API, and roll back with a toast on error.
- **Memento** (`pattern.memento`): `NavHistory` stores snapshots of filter, sort, search and viewer.
- **Command stack** (`pattern.command`): prepared in `useUndo` but not wired to the server.

## Data flow: a user action through state, API and Rust to the server

The generic loop for most screens. A click calls a store action (here `chooseFolder`); Library computes a new key; `usePager` aborts the old request and calls `browsePage`; `call()` adds the token and hands the request to `transportFetch`, which invokes the Rust `api_request`; Rust validates and sends the HTTP request to port 8775; the binary answer travels back (4-byte head length, JSON head, body) and is decoded into a typed result; the pager commits the window and the Grid renders. Thumbnails then request images through `ThumbLoader`.

**A user action through state to the API and back**

```mermaid
sequenceDiagram
  actor User
  participant FT as FolderTree
  participant B as useBrowse
  participant L as Library
  participant P as usePager
  participant Q as browsePage
  participant C as api client and call
  participant T as transportFetch
  participant R as Rust api_request
  participant S as API server 8775
  User->>FT: click folder
  FT->>B: chooseFolder(id)
  B-->>L: new filter (selector re-render)
  L->>L: new key and FetchPage
  L->>P: usePager(key, fetchPage, epoch)
  P->>P: abort old request, empty window
  P->>Q: fetchPage(null, signal)
  Q->>C: call(api.POST /assets/query)
  C->>C: auth middleware adds Bearer token
  C->>T: Request
  T->>R: invoke api_request with id
  R->>R: check /api/v1/ path, headers, method
  R->>S: HTTP POST /api/v1/assets/query
  S-->>R: 200 JSON page
  R-->>T: length + head JSON + body
  T-->>C: Response
  C-->>Q: typed AssetPage or ApiError
  Q-->>P: items, next, prev
  P-->>L: commit window
  L-->>User: Grid renders, Thumbs request images
```

## Data flow: live events update the UI

At sign-in, `startEvents` calls `ws_connect`; the app sends an auth message, the server answers `ready` with status, and every epoch is bumped. Later `asset.changed` events patch loaded photos with `GET /assets/{id}`, `person.changed` and `face_clusters.changed` reload the people views. Close code 4401 signs the user out; any other close reconnects after 1 to 30 seconds.

**Live WebSocket events updating the UI**

```mermaid
sequenceDiagram
  participant App
  participant EV as events.ts connect
  participant R as Rust ws_connect
  participant S as API server
  participant LV as useLive store
  participant L as Library and usePager
  participant V as Viewer and Thumb
  participant PP as PeoplePanel
  App->>EV: startEvents()
  EV->>R: invoke ws_connect with Channel
  R->>S: WebSocket /api/v1/events
  R-->>EV: Open
  EV->>R: ws_send auth message with token
  S-->>R: ready with Status
  R-->>EV: Text
  EV->>LV: connection live, bump all epochs
  LV-->>L: epoch changed, quiet reload
  S-->>R: asset.changed ids and aspects
  R-->>EV: Text
  EV->>LV: changed map and onAssetsChanged
  LV-->>L: GET /assets/{id} for loaded ids, patch
  LV-->>V: reload detail, re-request thumbnail
  S-->>R: person.changed or face_clusters.changed
  EV->>LV: bump peopleEpoch or clustersEpoch
  LV-->>PP: reload people and groups
  S-->>R: close code
  R-->>EV: Closed code
  alt code 4401
    EV->>App: sign out
  else other code
    EV->>EV: reconnect after 1 to 30 s
  end
```

## Data flow: browsing folders, timeline, sets and views

Folders, timeline, sets, saved views and people all end in the same place: a change to `useBrowse`. Library turns it into a list key, `usePager` fetches `POST /assets/query` (200 per page), and Grid shows rows while `ThumbLoader` fetches thumbnails. Each change is also recorded in `NavHistory`, so Alt+Left restores filter, viewer and scroll.

**Browsing data flow**

```mermaid
flowchart LR
  folders["FolderTree: GET /folders"] -->|"chooseFolder"| browse["useBrowse filter and sort"]
  timeline["Timeline: POST /assets/timeline"] -->|"patchFilter period or jump"| browse
  sets["SetsPanel: GET /sets"] -->|"openSet"| browse
  views["SavedViews: GET /saved-views"] -->|"applyView"| browse
  people["PeoplePanel"] -->|"showPerson or showGroup"| browse
  browse --> key["Library: list key"]
  key --> pager["usePager"]
  pager -->|"POST /assets/query, 200 per page"| api["API server"]
  api --> pager
  pager --> grid["Grid virtualized rows"]
  grid --> thumbs["ThumbLoader: GET /assets/id/image thumb"]
  browse --> hist["NavHistory snapshot"]
  hist -->|"Alt+Left restores"| browse
```

## Data flow: start-up and sign-in

`useSession.restore` configures the saved origin (Rust `set_server`), loads the token from the keyring, and calls `GET /me`. Success starts events, the editor list and navigation history. A network error keeps the token; a 401 deletes it. The sign-in form posts `/auth/login` and stores the new token.

**Start-up and sign-in**

```mermaid
sequenceDiagram
  participant M as main.tsx
  participant A as App
  participant SS as useSession
  participant T as transport
  participant R as Rust shell
  participant K as Credential store
  participant S as API server
  M->>R: launch_mode
  M->>A: render App
  A->>SS: restore()
  SS->>T: configureServer(saved origin)
  T->>R: set_server
  SS->>R: token_get
  R->>K: read session-token
  SS->>S: GET /me through api_request
  alt ok
    SS-->>A: signed_in, start events and history
  else 401
    SS->>R: token_delete
    SS-->>A: signed_out, SignIn form
  end
```

## Data flow: opening a photo in the viewer

Grid open sets `viewerId` in `useNav`. The Viewer fetches photo detail, shows the cached thumbnail at once, decodes the 1600 px preview before replacing it, and loads the full image only when zoomed past the preview. The next two and previous neighbours are prefetched; unwanted fetches are cancelled.

**Opening a photo in the viewer**

```mermaid
sequenceDiagram
  actor User
  participant G as Grid
  participant L as Library
  participant N as useNav
  participant V as Viewer
  participant I as images and previews cache
  participant S as API server
  User->>G: Enter or double-click
  G->>L: onOpen(index)
  L->>N: setViewer(id)
  N-->>V: render Viewer
  V->>S: GET /assets/{id} detail
  V->>V: show cached thumbnail at once
  V->>I: loadViewerImage preview
  I->>S: GET /assets/{id}/image variant preview
  S-->>I: blob
  I-->>V: object URL, decode, then replace
  V->>I: prefetch next two and previous previews
  User->>V: zoom past preview size
  V->>I: loadViewerImage full
  User->>V: Right arrow
  V->>V: cancel unwanted prefetches
```

## Data flow: searching

`setSearch` moves the current narrowed selection into `before` and searches all photos. `useSearchRead` first asks the server (`POST /search`, limit 1) which names the text contains. If every word is a person name, the list is a normal filtered browse; otherwise it is a ranked search (up to 500). Bars show which names were read, the semantic status and an offer to search within the earlier scope.

**Search flow**

```mermaid
sequenceDiagram
  actor User
  participant SB as SearchBox
  participant B as useBrowse
  participant SR as useSearchRead
  participant L as Library
  participant S as API server
  User->>SB: type text and Enter
  SB->>B: setSearch(text)
  B->>B: narrowed filter becomes before scope
  L->>SR: useSearchRead(search)
  SR->>S: POST /search limit 1
  Note over L: kind reading, waitingPage
  S-->>SR: people read, other_words, semantic_status
  alt only names
    SR-->>L: kind names, personAny
    L->>S: POST /assets/query with person_any, paged
  else words or unclear
    SR-->>L: kind results
    L->>S: POST /search limit 500 with sort and include_weak
    S-->>L: ranked items, total, weak_count
  end
  L-->>User: grid, reading bar, scope bar
```

## Data flow: tagging

In the viewer, `TagPicker` looks up tags (debounced) and `POST /assets/bulk-tags` changes one photo. From the grid, `BulkTagDialog` sends selected ids in chunks of 1,000 and shows a toast with changed and skipped counts. The server's `asset.changed` events refresh other clients.

**Tagging one or many photos**

```mermaid
sequenceDiagram
  actor User
  participant TP as TagPicker
  participant D as BulkTagDialog or InfoPanel
  participant S as API server
  participant LV as useLive
  User->>TP: type tag name
  TP->>S: GET /tags q, debounced 150 ms
  S-->>TP: matching tags
  opt new tag
    TP->>S: POST /tags
  end
  TP-->>D: picked tag
  User->>D: Apply
  loop chunks of 1000 photo ids
    D->>S: POST /assets/bulk-tags add and remove ids
    S-->>D: changed, skipped
  end
  D-->>User: toast and reload
  S-->>LV: asset.changed or resync to every client
```

## Data flow: naming people and faces

PeoplePanel pages unnamed face groups. Naming a group posts a decision with a revision, retrying once on a revision conflict. Bulk naming runs `runBulk` sequentially over the selected groups; it checks each group's suggestion is still what the user saw and stops on offline, busy, sign-out, regrouping or five failures in a row. AI results arrive as `person.changed` and `face_clusters.changed` events.

**Naming a face group and bulk naming**

```mermaid
sequenceDiagram
  actor User
  participant GV as GroupsView
  participant SG as sendGroupDecision
  participant RB as runBulk
  participant S as API server
  participant W as AI worker
  GV->>S: GET /face-clusters paged
  User->>GV: name group as Anna
  GV->>SG: confirm with person id
  SG->>S: POST /face-clusters/{id}/decision
  alt revision_conflict
    SG->>S: retry once
  end
  S-->>SG: changed and skipped faces
  SG-->>GV: refresh list
  User->>GV: select many groups, accept suggestions
  GV->>RB: runBulk(items)
  loop each group
    RB->>RB: suggestion still the one seen
    RB->>S: POST decision
  end
  RB-->>GV: result text
  W->>S: new faces and groups
  S-->>GV: face_clusters.changed event, selection invalidated
```

## Data flow: editing in an external program

An admin chooses Edit in a program. Rust downloads the original into the work folder, launches the editor with one file, and the app polls every 1.5 seconds until a steady new file appears. The banner offers Save; Rust uploads it as a derived version. If the server is unreachable the file is stashed and listed as pending.

**Editing in an external program**

```mermaid
sequenceDiagram
  actor Admin
  participant E as useEdit
  participant PE as platform editors
  participant R as Rust editors.rs
  participant X as External editor
  participant S as API server
  Admin->>E: Edit in editor
  E->>S: GET /assets/{id}
  E->>PE: prepareEdit
  PE->>R: edit_prepare
  R->>S: GET /api/v1/assets/{id}/image variant original
  R-->>PE: work file path
  E->>PE: launchEditor
  PE->>R: edit_launch fixed template
  R->>X: start with one file
  loop every 1.5 s
    E->>R: edit_scan work folder
  end
  Admin->>E: Save as new version
  E->>R: edit_upload
  R->>S: POST /api/v1/assets/{id}/derived multipart
  alt server unreachable
    E->>R: edit_stash, kept as pending
  end
```

## Data flow: screensaver start

Windows starts `FamilyPhotos.scr /s`; Rust parses the mode and opens saver windows; `main.tsx` lazy-loads `SaverApp`, which connects with the stored token, fetches the chosen set and plays it. Any input calls `saver_exit`.

**Screensaver start**

```mermaid
flowchart LR
  win["Windows starts FamilyPhotos.scr /s"] --> mode["Rust parse_mode"]
  mode --> wins["saver windows per monitor"]
  wins --> main["main.tsx launchMode saver"]
  main --> sa["SaverApp"]
  sa --> conf["saver_settings_get"]
  sa --> conn["connectForSaver: stored token, GET /me"]
  conn -->|"ok"| photos["fetchAll set photos, POST /assets/query"]
  conn -->|"fails"| clock["Clock screen, retry in 60 s"]
  photos --> play["SlidePlayer"]
  play -->|"any input"| exitNode["saver_exit"]
```

## Undo: what exists and what is only designed

View history (Alt+Left and Alt+Right, mouse buttons, header arrows) works. Edit undo does not: `state/undo.ts` says nothing pushes to it, no code calls `undoChange` or `undoFileBatch`, `change_id` in responses is ignored, and there is no Ctrl+Z handler, although the README and `docs/architecture.md` describe it. This is a documentation and implementation mismatch.

**Undo and history: what exists and what is only designed**

```mermaid
flowchart TD
  subgraph works["Implemented"]
    change["useBrowse or viewer change"] --> note["startNavHistory note"]
    note --> hist["NavHistory, 100 snapshots"]
    keys["Alt+Left, Alt+Right, mouse buttons, header arrows"] --> hist
    hist -->|"apply snapshot"| restore["useBrowse and useNav restored, scroll restored"]
  end
  subgraph planned["Designed in architecture.md, not wired"]
    edit["bulk-tags, set items, delete set"] -.->|"change_id ignored today"| stack["useUndo stack, enabled false"]
    stack -.->|"undoChange or undoFileBatch"| server["API server"]
    hdr["Header undo and redo buttons"] -.-> stack
  end
```

## Example: finding and opening a photo

A user clicks a folder in the sidebar. The grid empties briefly and fills with the newest photos; thumbnails appear row by row as they load. Scrolling down loads more at the edge. Double-clicking opens the viewer: the thumbnail grows to full size at once, sharpens a moment later, and the arrow keys step to neighbouring photos that are already prefetched. Alt+Left returns to the grid exactly where the user was.

Code: [src/components/Library.tsx:46-625](vscode://file/D:/proj/MediaManager/frontend/src/components/Library.tsx:46)

## Example: naming a group of faces

In the People tab the user sees groups of unnamed faces, sometimes with a suggestion ("Looks like Anna?"). They type a name for a group and confirm; the list refreshes. For many groups they select several and run bulk naming, watching progress; if the AI worker regroups meanwhile, the run stops and says why.

Code: [src/components/PeoplePanel.tsx:1-1982](vscode://file/D:/proj/MediaManager/frontend/src/components/PeoplePanel.tsx:1)

## Scenario: a photo changes on another PC

A family member rates a photo on another computer. The server emits `asset.changed`; this client sees the id in its changed map, fetches the photo summary in a batch and patches the grid, and the thumbnail reloads if its version moved. If the connection drops, the status bar shows it, the client reconnects with backoff and then refetches everything.

## Performance characteristics

- Pages of 200 photos per request; search up to 500; quiet reloads read up to 5,000 items while keeping the first visible photo.
- Grid is virtualized (overscan 4) and prefetches thumbnails about one screen ahead.
- Thumbnails: 6 concurrent, newest first, 700 cached object URLs; viewer keeps 24; face crops 8 at a time, 2,000 cached.
- Viewer shows thumbnail, then 1600 px preview, then full only when zoomed; metrics `viewer.first_paint_ms` and `viewer.sharp_ms` are recorded.
- Search re-reads are rate limited (3 s lead, at most every 15 s) so frequent AI updates do not reload the list.
- Rust client: 10 s connect, 120 s total timeout, 4 s idle pool because the server closes idle connections after 5 s.
- Event batches: up to 40 changed photos patched after 400 ms; bulk tag chunks of 1,000; face decisions in chunks of 500.

## Summary: how the parts achieve the goal

The Rust shell is a safe gateway, so the web view can stay sandboxed. The typed client and stores give the UI one consistent way to ask for data. The pager, loaders and virtualized grid keep large libraries responsive. Events are hints that bump counters, so every view stays fresh without replay logic. Adapters and pure helpers keep the app testable. Known gaps: edit undo is not wired, the viewer uses preview and full variants rather than the documented `screen` variant, and `question.changed` events are ignored.
