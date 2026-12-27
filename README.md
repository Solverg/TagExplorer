# TagExplorer

![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Framework](https://img.shields.io/badge/Tauri_2-WebView2-green.svg)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-lightgrey.svg)
![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)

TagExplorer is a high-performance desktop file manager for Windows that uses
tag-based navigation. By default it stores tags in file and folder names such as
`report [work][2024].pdf` or `Projects [work]`. The Tauri desktop app can also
keep names unchanged and store tags in a hidden file in each folder.

## Key Features

- Windows 10/11 desktop app with a Tauri 2 shell and GlassKit dark and light themes.
- English and Russian interface languages, switchable at any time under
  **Settings → Language**. The choice is remembered between launches.
- Folder navigation with quick access locations, drive roots, direct scans, and
  recursive scans.
- Fast tag filtering with AND / OR logic plus NOT exclusions.
- Batch tag editing with conflict-safe renames.
- Optional per-folder metadata and two-way migration between storage modes.
- Drag-to-tag and one-by-one sorting with pinned tags and an editable draft.
- Virtualized list and tile views for large folders.
- Image and video previews using PyQt6 image readers and OpenCV.
- Built-in full image viewer with keyboard navigation.
- SQLCipher-backed local cache via `sqlcipher3-wheels`, with an explicit
  plaintext SQLite fallback warning when SQLCipher is unavailable.

## Tag storage and migration

Click **In names** or **In metadata** in the footer, or press **Ctrl+M**.
Choose a mode to rescan the current folder. You can also change **Tag storage**
in **Settings** and save. The choice applies to all folders and is remembered
after a successful scan. Cancel the scan with **Esc** to keep the previous mode.

Switching never transfers tags between names and metadata. Filters, the editor and the
sorter use the active set. The switch clears tag filters and keeps the
filename search, file types and selection of unchanged, visible items.
If you have a draft, choose **Review draft** and apply or discard it before
switching. If the new mode has no tags, the notification lets you switch back.

The first saved tag creates a hidden UTF-8 `.tagexplorer.json` in the item's
parent folder. Each file lists the tags of its immediate children, including
subfolders. Removing the last entry removes the tag file. The JSON contains
plain text and travels separately from the tagged files. **Include the hidden
`.tagexplorer.json` from every folder** when copying, moving or backing up a
collection. Keep each tag file beside the items it describes. Anyone with
access to this file can read the names and tags. The SQLCipher cache can be
rebuilt without losing these tags.

To move existing tags, select files or folders, then right-click or open
**Actions (…)**. Choose **Move tags to metadata** to remove bracket tags from
names, or **Move tags to names** to add them and clear their metadata entries.
Both commands merge with existing destination tags and keep distinct spellings.
Review the final names and tags, uncheck any items to leave untouched, and
confirm **Move**. Conflicts are shown before writing. The active storage mode
stays the same. To view the destination tags, use the shortcut in the
completion message or the footer. Use **Subfolders** and **Ctrl+A** to select
all visible results across a tree. Migrate parent and child folder names in
separate batches.

TagExplorer updates the entries when it renames items or deletes files.
The app refuses to overwrite an unreadable, unsupported or conflicting
tag file. It replaces each JSON file atomically and attempts to undo a
failed batch. Back up important collections before a large transfer.

### If tags are missing or a save fails

Click the warning count in the footer to reopen scan warnings and copy the
affected paths. A folder with an unreadable tag file can appear untagged.

- For an invalid file, keep a copy of the damaged JSON, repair it or restore
  the matching backup, then press **F5**. Use a compatible version of TagExplorer
  if the message identifies an unsupported format version.
- Check read access to the file and write access to the containing folder.
  If the tag file is intentionally read-only, keep the protection in place.
- If a file is locked, wait for any other save to finish. If the volume is
  full, free up space there. Retry the edit after resolving the problem.

### Recovering an interrupted tag migration or rename

Before the first change, TagExplorer records the checked items, their
identities, original and proposed names, and both versions of each affected
tag file. The journal covers **Move tags to metadata** and **Move tags to
names**, including multi-folder selections and changes that need no rename.
It also protects ordinary renames that need to update a metadata entry.
In a mixed batch, only those tagged renames are journaled.
It lives in `tag-migration.db` alongside the scan database in the current
user's application data. It is independent of the cache and uses the same
SQLCipher settings, with the same plaintext fallback. Keep this database
and its SQLite journal files together until recovery is complete.

On restart, choose **Check files** or open **Recover** in the footer
from either storage mode. **Later** leaves the operation pending. The
review compares the actual files and metadata with the saved plan. On
exFAT the app also reads the selected files in full to verify their
contents, since renames can change IDs. This can take time for large files.

- **Continue** finishes the original selection and keeps completed changes.
- **Roll back** returns the entire selection to its original names and
  metadata, including items that already finished. Confirm the rollback
  in the second dialog.
- If a drive is offline, reconnect it at its original path. If both names
  exist, an item was replaced or the JSON was edited independently, check
  those files first, then choose **Check again**. The app keeps the journal
  and blocks both actions while a conflict remains.

Resolve the pending migration before starting another one or changing the
affected folders in TagExplorer. Browsing and unrelated edits are still
available. If recovery itself stops, reopen the same review. The journal
contains no backup of the file contents and stays on the original computer
when you copy a collection.

### Checking metadata after changes in Explorer

With **In metadata** selected, the file list appears first. Tags load in short
batches, and the results of active filters can change while verification
finishes. In Files view, Windows reports file name changes in the open
folder. The app waits for a burst of changes to settle. It does not scan the
disk while idle. Leaving the folder or switching to name mode stops the watch.
**F5** checks again, including content edits and changes on volumes that do
not support notifications.

Automatic repairs only affect the open parent folder. **Subfolders** loads
tags from other directories for display. Open those directories individually
to repair them. A draft defers automatic writes. A pending migration, an
incomplete scan or an unreadable tag file prevents them.

* On NTFS a unique local file ID and matching creation time can identify a
  rename. Multiple hard links require review.
* On exFAT a new name must uniquely match a local entry by size, both
  timestamps and a digest covering the entire file (1 byte to 48 KiB).
  Larger files, ambiguous matches and folder renames require review.
* When a local v2 file disappears without a candidate, its entry moves from
  `items` to an optional `missing` section of the same JSON document. The app
  saves all corrections in one atomic replacement. Recovery entries travel
  with the collection. They can be restored on a verified match or reassigned
  manually. Their tags stay out of the index while unresolved. Builds with a
  strict two-field v2 reader cannot read documents containing `missing`.

**Check** shows a warning count for unresolved entries and opens a review
of immediate files and folders, including recovery entries. Suspected
replacements and type changes do not inherit the old tags.

1. Apply or discard any draft, then click **Check**. The default for every
   entry is **Skip**. A matching ID or content sample is a suggestion.
2. Choose a suggested name or **Choose in this folder** to search untagged
   siblings of the same kind. For a changed document, **Keep tags here**
   binds its tags to the current version. **Remove tag entry** discards
   the saved tags without deleting the file. **Mark missing entries for
   removal** selects missing entries in bulk and preserves individual choices.
3. Select **Review**, verify the names and tags, uncheck any changes you
   want to postpone, then choose **Apply**. The app checks the selected
   objects and the tag file again before saving.

New and edited entries use JSON version 2. The file includes volume, parent
and item IDs, timestamps, size and a SHA-256 digest of up to 48 KiB of file
content (beginning, middle and end for larger files). Version 1 remains
readable by name and type. **Confirm copied and older entries** lets you
review and bind them to current objects. Until then, legacy records cannot
detect same-name replacements. Older builds that only support version 1
cannot read version 2.

On NTFS, an edit in place normally keeps its tags. On exFAT, IDs can change
on rename or be reused. The app also compares samples of tagged files and
may ask you to confirm edits. Only potential rename matches need content
checks among untagged files in the background.
Identical copies and changes outside sampled regions can be indistinguishable.
Folder timestamps alone cannot establish a replacement.

Copy the whole collection with its hidden JSON. In a different parent
directory, matching files are recognised by name, size and sample, and
subfolders by name and type. Confirm the copied entries to store local IDs.
Moving or copying an individual file in Explorer leaves its metadata in the
original folder. After a rescan the file is visible in its new folder, but
filtering by its old tags will no longer find it there. TagExplorer does not
track moves between folders.

## Tag Filtering

Use the **Files / Folders** switch above the tag panel to change what
is scanned and edited without restarting. Folder mode lists the subfolders of
the current folder and reads only the tags of those folders. Tags in files
inside them do not affect the folder results. Double-click a folder to open
it. Recursive mode includes subfolders at every level. The file-type filter is
available only in file mode, and switching modes clears the active tag filters.
In name mode, tag editing renames the selected folder, preserving its contents.
A parent folder and its descendant must be renamed in separate batches.
If a folder cannot be scanned, TagExplorer warns that the results are
incomplete. Batch edits attempt to restore earlier names if a later rename
fails; if restoration is not possible, the warning lists the affected paths.
An abrupt shutdown can interrupt a batch before recovery runs.

Tag filtering is built around two active filter groups:

- `Include`: click a tag pill to require that tag in the result set.
- `Exclude`: click the exclude control inside a tag pill to hide files with
  that tag.

Use the `AND` / `OR` toggle to choose how `Include` tags combine. The mode
applies only to `Include` tags. `Exclude` tags are always applied as a final
"not tagged with" filter, so you can search for files with `work` or `photo`
while excluding files tagged `archive`.

Files without tags are hidden when an `Include` filter is active. Filters are
retained when the current folder is rescanned and reset when navigating to a
different folder. Recursive scans include hidden folders and folders with
names such as `Windows` or `node_modules`, while avoiding directory links and
Windows reparse points. Scanning large trees may therefore take longer.

## Sorter and tag icons

In **Files** mode, select **Sorter** or press **Ctrl+T**. Use
**Filters** to show the regular filter panel while sorting.

- Drag a file or a selection onto one of the six floating tags. Turn the
  mouse wheel while dragging to change pages. After a page change, move
  the pointer over the intended tag before releasing. **Esc** cancels a drag.
- Press **T** to keep the ring open. Click a tag, press **1–6** clockwise
  from the top, or use **Tab** and **Enter**. Hover or focus a tag to see
  its full name. **← / →** change pages. **Esc** returns to the list.
- A count such as **2 / 5** means two selected files already have the tag.
  Choosing it fills in the other three. Once all five have it, choosing
  it again removes only draft additions. A check marks saved tags and a
  plus marks additions. Use the **×** on an addition to remove just that tag.
- **All tags** or **/** opens search. **↑ / ↓** select a suggestion and
  **Enter** adds it. Existing matches come first. Choose **Create** to
  keep a shorter spelling. **Shift+Enter** keeps search open for more
  tags. With no available tags, **T** opens search directly.
- Pin up to six tags in search to keep them on the first page across
  folders and restarts. The sorter remembers the page per folder during
  the session. Unpinned tags used in the draft or applied during this
  session are also available across folders. Undoing the last use of a
  new, unpinned tag removes it from suggestions.

### One by one

Choose **One by one** or press **S** in the sorter. The queue follows the
visible order, starting at the current file. Selecting multiple files
limits the queue to those files and starts with the first selected item
in display order. Use **1–6** to toggle tags beside the
preview, **[ / ]** for tag pages and **/** to search. **Space** or **→**
moves forward. **←** goes back, including to tagged files for corrections.

**Advance after adding** moves on after a successful addition. Leave it off
to add multiple tags per file. **Skip tagged files** skips files with
saved or pending tags on the way forward. Both options are remembered.
**Done** or **Esc** returns to the list with the draft intact.

### Review and apply

**Ctrl+Z** undoes one draft action across the whole selection. **Ctrl+Y**
redoes it. **Review** groups old and proposed names by folder and highlights
the added tags. Check individual files, whole folders or **This folder only**.
**Rename** changes only checked files in place. In metadata mode the review
shows tag changes and **Save** leaves the filenames intact. Unchecked files stay in
the draft. Use **×** or **Remove selected from draft** to drop changes.
If several rows have errors, you can remove those conflicts together.
Undo and redo only affect unapplied edits. Dropping a missing or replaced
file also clears its history to protect any new file at the same path.

The draft stays in memory until you apply it, discard it, or confirm closing
the app. If you rename a folder in TagExplorer, pending tags and history
follow the files inside it. If you cancel the automatic scan after a rename
or deletion, press **F5** to load the updated list.

Right-click a tag in the filter panel, tag editor, search results, or the
ring opened with **T** to choose a symbol. **No icon** removes it. Symbols
are saved in local settings for the exact spelling of each tag, including
case. Only the tag text goes into filenames.

## Appearance and Navigation

TagExplorer opens as four floating panels in one window. Drag the logo or
empty space in the top bar to move them together. Double-click there to
maximize or restore. Hover over the maximize button for Windows 11 Snap
Layouts. The left and right pane buttons collapse navigation and toggle
preview. At narrow widths, opening the preview folds navigation into icons.

Use the sun or moon to switch themes. In **Settings**, turn off **Float
panels over the desktop** to restore the built-in lake background. Windows 11
can blur the desktop behind each floating panel. Low glass quality, disabled
system effects and unsupported systems use denser panels instead. TagExplorer
respects reduced motion and transparency preferences reported by the WebView.

**Click through gaps to other windows** is off by default. When enabled, clicks
between floating panels reach the window underneath. The outer edge stays
available for resizing. Menus, dialogs, notifications and the sorter ring
temporarily suspend click-through.

Use **Ctrl+O** to choose a folder, **Alt+Left / Right** to navigate, **Ctrl+F**
to search names, **F5** to rescan and **Esc** to cancel a scan. Click a column
header to sort. Ctrl and Shift extend selections. Press **F2** to rename
one item. The preview pane can be toggled from the top bar.

In the full image viewer, use `Right` / `D` for the next image and `Left` / `A`
for the previous image. A short key press moves by one image, while holding the
key continues navigating after a short delay.

## Tech Stack

- Python 3.10+
- Tauri 2, Rust, WebView2 and GlassKit
- PyQt6 for image decoding, settings, platform paths and the legacy UI
- SQLCipher through `sqlcipher3-wheels`
- OpenCV through `opencv-python`
- PyInstaller onefile worker and Inno Setup installer

The Rust executable embeds `web/`, hosts the window, opens the native folder
picker and indexes the current scan for filtering, sorting and search.
It owns one private Python worker (`desktop_engine.py`) connected by stdin and
stdout. File identities and rename plans stay in that worker. File actions
refer to a scan revision and row IDs. Rename confirmations also identify the
specific plan shown for review. The worker checks the selected objects again
before writing. Existing SQLCipher data, language, theme and tag symbols
use the same locations as the Qt frontend.

The local GlassKit 0.1.0 distribution (commit `6afddbb`) is in
`web/vendor/glasskit`. It includes the built CSS and JavaScript, the MIT
license and the mountain lake backdrop from the playground. To refresh it,
run `npm.cmd ci` and `npm.cmd run check` in the GlassKit checkout, then run
`tools\sync-glasskit.ps1 -GlassKitRoot <path>` from this repo and review the
diff. Ordinary app builds require no Node.js, CDN or local web server.

## Installation

Install the Windows x64 MSVC Rust toolchain (Rust 1.92+), Visual Studio C++
Build Tools with the Windows SDK, the Microsoft Edge WebView2 Runtime and
Python 3.11 x64.

```powershell
git clone https://github.com/Solverg/TagExplorer.git
cd TagExplorer
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements-release-win-amd64-py311.txt
```

Run from source:

```powershell
cargo run --locked --manifest-path src-tauri/Cargo.toml
```

Debug builds look for Python in `.venv`, then in `.codex-python/release-venv`.
`python main.py` still launches the earlier Qt interface. Packaged builds use
the adjacent `TagExplorerEngine.exe`. Keep both executables together.

## Updating TagExplorer

The installed Tauri app checks GitHub Releases once at startup. When a newer
stable version is available, its version number appears beside **Settings**.
Click it to see the download size and release notes. In **Settings** you can
turn off **Check for updates at startup** or run **Check for updates** manually.
Automatic checks stay quiet when offline. Manual checks show errors and let
you retry.

Apply or discard pending tag edits before updating. Choose **Download** and
wait for verification, then choose **Install and restart** when ready.
Closing the update dialog or pressing **Esc** before confirmation cancels
the update and discards the download. Windows will request administrator
approval for installation. After a successful install and health check,
TagExplorer reopens.

## Release Build

Use a clean 64-bit Windows Python 3.11 virtual environment and Inno Setup 6
to build the installer. The build also requires the Windows .NET Framework 4
C# compiler. UPX is disabled for the application build.

```powershell
python -m pip install -r requirements-release-win-amd64-py311.txt
.\tools\build-installer.ps1 -Python .\.venv\Scripts\python.exe
```

The build writes two required release assets to `dist\installer`:

- `TagExplorer-Setup.exe`: the installer for new users.
- `TagExplorer.exe`: a compatibility bridge for the updater in portable 1.2.0.

Attach **both files with these exact names** to each GitHub Release. The old
updater only recognizes `TagExplorer.exe`; that file is the bridge, not the
installed application. It opens the installer and retains the old executable
if installation is cancelled or fails. After a successful installation and
health check, it starts the installed application and removes the portable
executable. Installation requests administrator approval and defaults to
`%ProgramFiles%\TagExplorer`.

After the bridge exits, Windows PowerShell runs its embedded cleanup script
without a profile. It checks the staged file's name and SHA-256 before deleting
`TagExplorer_new.exe`. If PowerShell is unavailable or blocked by local policy,
the staged file may remain. Installation and rollback are independent of cleanup.

The already-released 1.2.0 updater must be able to write beside its portable
EXE to stage `TagExplorer_new.exe`; it cannot be fixed retroactively. If that
directory is read-only, run `TagExplorer-Setup.exe` manually and remove the
old portable file after verifying the installation. A manual installation
cannot automatically locate every portable copy.

The in-app updater checks `Solverg/TagExplorer` and accepts release tags in
`v1.2.3` or `1.2.3` format. The release tag must match `APP_VERSION` in
`main.py`, the version resource in `version_info.txt`, `src-tauri/Cargo.toml`
and `src-tauri/tauri.conf.json`. Refresh the crate entry in Cargo.lock.
Before publishing, verify that GitHub reports the exact size and a
`sha256:` digest for the uploaded `TagExplorer.exe` bridge. The updater
requires both fields and the download URL for that tag. It checks the
download against the release metadata before running the bridge health
check. The Tauri app rechecks the staged file when the user confirms
installation. This relies on the integrity of the GitHub release account.

The committed `requirements.txt` pins direct dependencies, and
`requirements-release-win-amd64-py311.txt` pins the known transitive dependency
set for the Windows x86-64 / Python 3.11 release. For stronger supply
chain integrity, regenerate a hash-locked file on the target Windows release
machine:

```powershell
python -m pip install pip-tools
pip-compile `
  --generate-hashes `
  --output-file requirements-lock-win-amd64-py311.txt `
  requirements-release-win-amd64-py311.txt
python -m pip install --require-hashes -r requirements-lock-win-amd64-py311.txt
.\tools\build-installer.ps1 -Python .\.venv\Scripts\python.exe
```

## Pre-Release Checks

Run these before building or publishing:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest discover -s tests -v
node --test tests/sorter.test.mjs
cargo test --locked --manifest-path src-tauri/Cargo.toml
python tools/smoke-desktop.py
python tools/smoke-installer.py
```

Run both smoke tests after building. The desktop check launches a hidden
WebView2 with a disposable profile and verifies search, thumbnail decoding,
the sorter ring, pinned tags, one-by-one navigation, draft history, storage
switching and recovery dialogs. It verifies that the original test files and
tag file remain unchanged.
The installer smoke test builds an isolated non-admin test variant. It does
not replace the manual administrator/UAC and real 1.2.0 update checks below.

## Release Smoke Checklist

- Build inside a clean Windows virtual environment.
- Launch the Tauri app from source and check that both processes exit together.
- Install `TagExplorer-Setup.exe` in a clean Windows account and verify the
  shortcuts, uninstall entry, and launch from Program Files.
- Upgrade a real 1.2.0 standalone executable through its in-app updater,
  including from a path with spaces and non-ASCII characters. Confirm the old
  executable is removed only after installation succeeds.
- Cancel the UAC prompt and installer separately, and verify the standalone
  executable remains usable. Exercise a subsequent update of the installed app.
- Cancel a download in progress and again after verification. Confirm the
  app stays open, then retry and confirm installation explicitly.
- Confirm settings and cache remain available after the upgrade and that
  uninstalling leaves user data intact.
- Confirm SQLCipher is active and cache creation does not fall back to
  plaintext SQLite.
- Choose a folder through the UI.
- Run a direct scan.
- Enable **Subfolders** and run a recursive scan.
- Close the app during a long scan, then reopen it and confirm the app exits
  cleanly and the cache is still usable.
- Reopen the app and confirm cached results for the scanned folder appear
  correctly.
- Exercise AND, OR, and NOT tag filtering.
- Exercise file type filters for images, video, audio, and documents.
- Switch between dark and light themes in the top bar, restart the app,
  and confirm the selected theme persists.
- Confirm the UI remains readable when Windows uses non-default or custom color
  theme settings.
- Open image previews and the full image viewer.
- In the full image viewer, confirm a short `Right` / `D` or `Left` / `A` key
  press advances one image and holding the key continues navigation.
- Check animated GIFs in the full image viewer. Files over 24 MiB use a still preview.
- Open video previews to exercise OpenCV and the multiprocessing worker.
- Batch add tags and batch remove tags, confirming the file view keeps its
  scroll position after refresh.
- Rename one file.
- Try a conflicting rename and confirm the app offers a safe non-overwriting
  name.
- Delete a file and confirm it is removed through Recycle Bin behavior where
  available.
- Open a file.
- Open a file location in Explorer.
- Check `QImageReader.supportedImageFormats()` includes expected image formats.
- Confirm that no console window opens and that a missing worker is reported.
- Check the installed executable Properties dialog contains the release version.
- After the release exists on GitHub, confirm the installed version reports no
  update; repeat update installation when a newer release is published.
- Scan the release archive with Windows Defender or the intended AV baseline.

## SQLCipher on Windows

The supported Windows dependency is `sqlcipher3-wheels`. Do not add
`pysqlcipher3` to the release environment or PyInstaller hidden imports; it is
source-distributed and can reintroduce local SQLCipher compilation issues.

If SQLCipher cannot be imported, TagExplorer falls back to standard `sqlite3`
and warns that the cache is unencrypted.

On upgrade, legacy recursive JSON caches are imported into the current cache
without overwriting existing records. Successfully imported JSON files are
removed; unreadable files are retained and reported. The cache database schema
is upgraded in place. Schema version 4 expires old JPEG thumbnails for PNG,
GIF, BMP and WebP files so transparent artwork can be regenerated. Other
thumbnails and file records are retained. If the cache is busy during startup,
press F5 after the other writer finishes to retry. If SQLCipher becomes
available after a plaintext fallback was used, that database is exported to an
encrypted database before use. If SQLCipher is unavailable for an existing
encrypted database, the app retains the database and reports the problem.

## PyInstaller Notes

`build.spec` explicitly includes hidden imports for PyQt6, OpenCV,
`pywinstyles`, and `sqlcipher3`. The entry point calls
`multiprocessing.freeze_support()` for onefile video preview workers.

The build embeds Windows version metadata from `version_info.txt` and includes
the project license/third-party notices as bundled data.

## Tag Syntax

TagExplorer parses square-bracket tags in filenames. Brackets containing
only whitespace, such as `[ ]`, remain part of the name when tags change.

Supported forms:

```text
<base name> [tag1][tag2].<extension>
[tag1][tag2] <base name>.<extension>
```

Examples:

- `meeting_notes [work][urgent].md`
- `[finance][Q1] invoice_2024.pdf`
- `IMG_1024 [travel][italy][2025].jpg`

Do not use `[` or `]` inside tag text. Tags are case-sensitive.

You can configure the default tag position via
`Options > Tags at the beginning`.

## Stress Testing

Run the metadata test once on each volume. Choose an existing directory on
NTFS and another on exFAT. The script creates a temporary collection under
each specified directory, uses an isolated cache and removes its own test
data when finished. It prints the actual filesystem and elapsed times.

```powershell
python tools/stress-metadata.py --root "$env:TEMP"
python tools/stress-metadata.py --root "E:/"
```

The defaults are 10,000 files, 3,000 distinct tags and 41 directories over
five nested levels. The test checks v1 reads, a batch edit that creates v2
entries, mode switching, migration in both directions for one item per folder,
and the final paths, tags and file contents. For a quick check, add
`--files 100 --tags 30`. Large batches can take several minutes on exFAT.

For the active-folder test, add `--background --files 1000 --tags 300`.
It checks progressive loading, 100 idle checks without enumeration or tag
file I/O, and a burst of external renames and deletions. It verifies the
resulting tags and counts sample reads and atomic JSON replacements.

For a separate, manual check of the name-based UI, run

```powershell
python stress_test.py
```

This creates a `STRESS_TEST_50K` directory with 50,000 dummy files for checking
scroll performance, filtering, thumbnail behavior, and memory cleanup.

## License

TagExplorer is free software distributed under GPL-3.0-or-later. See `LICENSE`
and `THIRD_PARTY_NOTICES.md` for project and dependency notices.
