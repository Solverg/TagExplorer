# TagExplorer

![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Framework](https://img.shields.io/badge/Tauri_2-WebView2-green.svg)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-lightgrey.svg)
![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)

TagExplorer is a high-performance desktop file manager for Windows that uses
tag-based navigation. Tags are embedded directly into file or folder names, for
example `report [work][2024].pdf` or `Projects [work]`, so they survive copies, cloud sync, and moves
without a hidden metadata database.

## Key Features

- Windows 10/11 desktop app with a Tauri 2 shell and GlassKit dark and light themes.
- English and Russian interface languages, switchable at any time under
  **Settings → Language**. The choice is remembered between launches.
- Folder navigation with quick access locations, drive roots, direct scans, and
  recursive scans.
- Fast tag filtering with AND / OR logic plus NOT exclusions.
- Batch tag editing with conflict-safe renames.
- Drag-to-tag sorter in list and tile views, with optional symbols for tags.
- Virtualized list and tile views for large folders.
- Image and video previews using PyQt6 image readers and OpenCV.
- Built-in full image viewer with keyboard navigation.
- SQLCipher-backed local cache via `sqlcipher3-wheels`, with an explicit
  plaintext SQLite fallback warning when SQLCipher is unavailable.

## Tag Filtering

Use the **Files / Folders** switch above the tag panel to change what
is scanned and edited without restarting. Folder mode lists the subfolders of
the current folder and reads tags only from their own names; tags in files
inside them do not affect the folder results. Double-click a folder to open
it. Recursive mode includes subfolders at every level. The file-type filter is
available only in file mode, and switching modes clears the active tag filters.
Tag editing renames the selected folder, preserving its contents. A parent
folder and its descendant must be edited in separate batches.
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
- For several tags, select files and press **T**. Click tags or use **1–6**
  clockwise from the top. Use the page arrows or the left and right keys.
  **Esc** closes the ring and keeps the additions in the draft.
- **All tags** or **/** opens search. Choose an existing tag or type a new
  name and click **Add**. **Shift+Enter** adds a tag and keeps search
  open. In a folder with no tags, **T** opens search directly.
- The sorter remembers the page for each folder. Tags used in the sorter
  stay available across folders for the current session. **Ctrl+Z** undoes
  the most recent addition for the whole selection.

**Apply** shows the old and proposed names across all folders. Confirm the
checked rows to rename those files in place. Unchecked rows remain in the
draft. The draft is kept in memory until you apply it, discard it, or close
the app after confirming. Closing the ring or switching views is safe.
If you rename a folder in TagExplorer, pending tags and undo history follow
the files inside it. If you cancel the automatic scan after a rename or
deletion, press **F5** to load the updated list.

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
cargo test --locked --manifest-path src-tauri/Cargo.toml
python tools/smoke-desktop.py
python tools/smoke-installer.py
```

Run both smoke tests after building. The desktop check launches a hidden
WebView2 with a disposable profile and verifies search, thumbnail decoding,
the sorter's selected image with the preview pane hidden and Ctrl+Z in the ring.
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

```powershell
python stress_test.py
```

This creates a `STRESS_TEST_50K` directory with 50,000 dummy files for checking
scroll performance, filtering, thumbnail behavior, and memory cleanup.

## License

TagExplorer is free software distributed under GPL-3.0-or-later. See `LICENSE`
and `THIRD_PARTY_NOTICES.md` for project and dependency notices.
