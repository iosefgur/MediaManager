# User guide

This guide covers the desktop app, **Family Photos**. To install and start it, see the [README](../README.md#running-on-windows).

## The basics

- **The library is never changed.** The app reads your photos and writes nothing back. Tags, people, dates, sets and edited versions are stored on the PC. The app has no Delete button for photos.
- **Everyone has an account.** Members can tag, name people, fix dates and places, rate photos, and make sets and saved views. Only the **admin** can change folders and files, open photos in external editors, run scans, and see the Administration window.
- **The AI worker is optional.** The status bar shows *AI on* or *AI off*. While it is off you can still browse, tag and name people. Face suggestions, new face groups and search by meaning wait until it is back.
- **Press `?`** at any time for the list of keyboard shortcuts.

## Signing in

On first start, enter the **server address** (for example `http://192.168.1.10:8775`), your user name and your password. The app remembers the server and signs in on its own next time. To change your password, use **Account → Change password**. This ends your other sessions. After several failed sign-ins the account is locked for a few minutes.

## Browsing

The window has a **sidebar** on the left (Ctrl+B or F9 shows or hides it), the photos in the middle, and a **status bar** at the bottom.

### Sidebar tabs

| Tab | Shows |
|---|---|
| **Folders** | The library's folder tree. Choosing a folder shows its photos and those of its subfolders. The menu also has *Show only this folder (no subfolders)*. Choosing a folder clears the other filters, the set and the search. |
| **Timeline** | Photos by year and month, with the number in each. |
| **Sets** | Shared albums (see [Sets](#sets)). |
| **Views** | Saved views (see [Saved views](#saved-views)). |
| **People** | Named people and groups of unnamed faces (see [People](#people)). |

Map and Questions are listed under *Coming later*.

### The photo list

- **Title bar:** what is shown (folder, set, search, person) and how many photos.
- **Date strip:** jump to a year or a month. Use Up and Down for years, Right to open a year's months, and Enter to jump there.
- **Navigation buttons:** Back and Forward (Alt+Left and Alt+Right, or the mouse's side buttons), Top, Page up and down, End, and *All photos* (Alt+Home). Home and End go to the real start and end of the list, even before all of it has loaded.
- **Layout** (View menu): *Rows (keep shapes)* or *Square grid*. Ctrl+wheel changes the size of the tiles. Tiles always show the whole photo.
- **Sort:** Newest first, Oldest first, Recently added, File name, or Set order inside a set. Search results are sorted by date, or by best match for a search by meaning.
- **Selecting:** Space selects a photo, Ctrl+A selects all and Esc clears the selection. Click, Ctrl+click and Shift+click work as usual. Right-click, or press the Menu key, for the context menu: Open, Tag…, Add to set…, Slideshow, Similar photos and, for the admin, Edit in….

A tile may show *Preview is being made*, *Cannot be read* or *File missing*. Photos whose files are all missing are hidden.

### Filters

Open **Filters** in the toolbar. You can filter by date range, camera model, minimum rating, favourites only, location (has one or not), undated only, unreadable photos, duplicates, tags (photos must have all of them), folder (with or without subfolders) and set. Active filters show as chips above the photos, and each chip removes its filter. *Clear filters* removes all of them.

### Similar photos

**Similar photos** in the context menu lists the photos that look most like the chosen one. This needs the photo to have been analysed by the AI worker. *Back to all photos* leaves the list.

## The viewer

Press Enter or double-click a photo to open it. Each photo opens whole, fitted to the window. This also holds when the information panel is open.

| Key | Action |
|---|---|
| ← → / Space / Backspace | Next or previous photo |
| W D H C A | Fit window, width, height, fill, or 100% (this photo only) |
| L | Fit again (resets zoom and position) |
| U | Enlarge small photos to fit |
| + − / Ctrl+0 / Enter | Zoom in and out, fit, 100% |
| R / Shift+R | Rotate the view (not saved) |
| 1–5 / 0 | Rate, or clear the rating |
| F | Favourite |
| T / I | Tags, information panel |
| B | Filmstrip |
| S | Slideshow |
| E | Edit in the default editor (admin) |
| Esc | Leave full screen first, then go back to the grid |

F11 switches full screen on and off, in the viewer and in the library.

### The information panel

It shows the file, date, location, camera, size, tags, sets, copies (duplicates), and the people in the photo. The date and location say where they came from: the camera (EXIF), a sidecar (XMP), the file or folder name, nearby photos, or *set by a person*. They also say how precise they are (year only, month, day, minute, second). Clicking a face in the panel lets you name it, confirm it or remove its name.

Ratings and favourites are your own; other people have their own.

## Search

Click the search box, or press `/` or Ctrl+F. The box looks at:

- **People's names:** "Anna", "Anna and Ben", "Anna, Ben" (Hebrew names too). It shows the photos with *all* of those people, and the title says how the search was read ("Photos showing Anna and Ben: 214"). If a name fits several people, pick the one you mean. If they never appear together, the app says so.
- **Tags, places, folder and file names:** plain text, in English or Hebrew. Punctuation around words does not matter.
- **Meaning:** with the AI worker on, other words are also matched against what the photos show ("snow", "birthday cake", "boat on a lake"). Only strong matches are shown. Use **Show weaker matches** to see more. You can combine names and words: "Anna snow".

Results look like a folder: a count, sorted by date, with the date strip. **Earlier searches** keeps your last 30 searches on this PC. You can remove one or clear them all.

**Where the search looks.** A new search covers all photos, even if a folder, set, person or group was open. To search only within what was open, choose **Only in …** (for example *Only in folder 2019*). The title then says the search is limited, and **Search all photos** widens it again.

If the status line says *Still indexing*, not every photo has been analysed yet. Searches by meaning get better as the worker goes on.

## People

Open the **People** tab. It has three views:

- **People:** everyone named so far, with their number of photos. Open a person to see their confirmed faces and the faces suggested for them. *Show photos* lists their photos in the main window. The arrow keys move between faces and show each face's photo, and Enter opens it.
- **Unnamed groups:** faces the AI grouped as one person, not named yet. Open a group to check its faces. Then:
  - **Name this group…** gives the group a new or existing name. *Leave out* skips single faces that do not belong.
  - **Not people** marks the faces as strangers or false detections.
  - **Looks like Anna? Yes / No** answers a suggestion for the whole group.
  - **Select several** lets you tick many groups (Shift+click ticks a range, *Select all suggested* ticks every group with a suggestion). Then choose **Accept selected** or **Not these people**. A summary lists what will happen before anything changes.
  - *Load more groups* and *Load last groups* page through a long list.
- **Suggestions:** single faces the AI thinks it recognises. Answer *Yes, this is …* or *Not …*.

To see photos of several people together, choose **Choose several**, tick the people, then choose **Show photos together**.

A person's page also has **Rename** and **Remove** (only for a person added by mistake, and only while no faces are confirmed as them). The admin also has **Merge into…**, which joins two entries for the same person.

> Naming faces, answering suggestions, merging and removing people cannot be undone. A "No" is remembered so the same suggestion does not come back, but the group can still be given another name.

## Tags

Press **T** in the viewer, or choose **Tag…** for a selection. Type a tag and press Enter. Choose *Create "…"* for a new tag.

Each tag shows its kind (tag, object, scene, season, time of day, event) and where it came from (a rule, file data, AI suggestion, or a person). Tags from rules and AI can be **confirmed**. They can also be **rejected**, which stops rules and AI from adding that tag to that photo again.

For many photos at once, select them and choose **Tag…**. You can add some tags and remove others in one step. The app reports how many photos changed.

## Sets

Sets are shared albums: everyone can see and change every set.

- **New set** in the Sets tab. Add photos with **Add to set…** from the context menu.
- In a set, sort by *Set order*. Alt+Left and Alt+Right move the selected photos earlier or later.
- Each set's menu has **Rename**, **Delete** (the photos stay in the library), **Play slideshow** and **Use as screensaver…**.

## Saved views

A saved view remembers the current folder, filters, search and sort. Use **Save this view…**, give it a name, and choose **Private** (only you) or **Shared** (everyone, each seeing only what they may see). You cannot save a view of an unnamed face group, because groups are rebuilt from time to time.

## Slideshow and screensaver

Start a slideshow with **S** in the viewer, **Slideshow** in the toolbar (the selection, if there is one), or *Play slideshow* in a set's menu. Options: seconds per photo, order (as listed or shuffled), repeat, transition (none, crossfade, fade through black, slide, wipe, zoom, slow pan and zoom, random), speed, and showing the date. Keys: Space pauses, the arrows go back and forward, I shows the date, Esc exits.

**Use as screensaver…** in a set's menu installs *FamilyPhotos.scr* as the Windows screensaver for your Windows user only. It shows that set on one or all monitors and does not store photos on the PC. Set its timing in Windows' screen saver settings. **Remove screensaver** puts back your previous setting.

## Undo

**Ctrl+Z** undoes and **Ctrl+Y** (or Ctrl+Shift+Z) redoes. The Edit menu names the step, for example *Undo move of 12 photos*. Undo works for ratings, favourites, tags (one photo or many), places set for many photos, sets and their photos, saved views, tag renames, and file operations by the admin. It keeps about 50 steps for the session.

Not undoable, so the app asks first: deleting a tag, merging or removing people, face decisions, single date and location corrections, and saved edits (these are kept as versions instead).

## Editing in another program (admin)

Under **Account → Editors**, choose **Look for editors** to find free editors installed on the PC, or add one by its `.exe` path, then choose a default. Online editors are not offered, because photos stay at home.

**E**, or **Edit in…** in the context menu, opens a *copy* of the photo in the editor. Save in the editor, then choose **Save as new version** in the app. The new version is stored on the PC and linked to the original, and the original is untouched. **Discard** throws the copy away.

If the server cannot be reached when you save, the edit waits under **Account → Pending edits** until you choose *Send now*. *Clear edit work folder* deletes the leftover working copies.

## Themes

**View → Theme**: *Match system*, *Light*, *Dark*, or a ready-made theme (Midnight blue, Forest, Warm sepia, Plum, Soft grey, High contrast dark). **Customise…** opens the theme editor. Pick a base colour, light or dark mode, a tint, and optionally high contrast (text at 7:1). The whole app previews the theme while you edit. Saved themes are kept on this PC.

## Administration (admin)

**Account → Administration** shows the scans: when each ran, and how many files were seen, new, changed, moved, missing or failed. It also lists files that could not be imported, and failed background jobs. **Start a scan** rescans the library. The server also rescans every 6 hours on its own. If many files seem to be gone (for example the NAS was not mounted), the scan stops unless you tick *Accept that many files are gone*.

The status bar shows the live connection, the AI worker, the background jobs (*Idle*, *N background jobs*, *N failed*), a running scan, and whether the library can be read.

For maintenance from the command line (rescans, requeuing failed jobs, re-reading dates, stopping the server), see the scripts in the [README](../README.md#running-on-windows).

## When something is wrong

| Message | What to do |
|---|---|
| *Cannot reach the server* | Check that the server is running (`media_mgr_start.bat -Check`) and that the address is right. The app retries on its own when the server is back. |
| *The server is starting or its database is down* | Wait a moment. The start script may be backing up the database before an update. |
| *AI worker off* | Start it with `worker_start.bat` or `media_mgr_start.bat`. Everything else keeps working. |
| *The photo folder cannot be read* | The NAS share is not reachable. Previews still work. |
| *Someone else changed this first* | The latest version was loaded. Do the change again. |
| *No photos match. The search is limited…* | Choose **Search all photos**. |
