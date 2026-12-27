"""Private, line-delimited request/reply channel for the Tauri desktop process."""
from __future__ import annotations

import base64
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import (
    QByteArray, QBuffer, QCoreApplication, QIODevice, QSettings, QSize, QStandardPaths, QStorageInfo,
)
from PyQt6.QtGui import QImageReader

from core import metadata, migration, recovery, updater
from core.cache import FileCache
from core.folder_watch import FolderWatch
from core.metadata_view import MetadataView
from core.file_ops import (
    BatchRenameError, FileIdentity, TargetExistsError, build_target_path,
    ensure_current_regular_file, execute_rename_plan, path_key, preflight_rename, safe_delete, unique_path,
)
from core.media_safety import (
    EXPLORER_SELECT_TIMEOUT_SECONDS, explorer_select_warning_messages, read_limited_image,
    read_limited_video_frame, startfile_warning_messages,
)
from core.scan_session import scan_folder
from core.scanner import FileScanner
from core.sorter import TagDraft, checked_tag
from core.tags import build_tagged_filename, parse_tags, sort_tags
from main import APP_NAME, APP_ORGANIZATION, APP_VERSION
from ui.file_actions import snapshot_selection
from ui.i18n import load_language, set_language, translate_detail
from ui.tag_icons import TagIcons
from ui.theme import load_theme_name, save_theme_name


def places():
    locations = []
    for key in ("Desktop", "Documents", "Download", "Pictures", "Music", "Movies"):
        value = QStandardPaths.writableLocation(getattr(QStandardPaths.StandardLocation, key + "Location"))
        if value and Path(value).is_dir():
            locations.append({"key": key, "path": str(Path(value).resolve())})
    for volume in QStorageInfo.mountedVolumes():
        if volume.isValid() and volume.isReady() and volume.rootPath():
            path = Path(volume.rootPath())
            locations.append({"key": "drive", "path": str(path), "label": volume.displayName() or str(path)})
    return locations


class UpdateDownload(threading.Thread):
    """Download only. Launching the bridge always requires a separate request."""

    def __init__(self, update: updater.Update):
        super().__init__(daemon=True)
        self.update = update
        self.progress = 0
        self.path = None
        self.error = None
        self._partial = updater.PartialDownload()
        self._lock = threading.Lock()

    def report(self, percent):
        if self._partial.cancelled.is_set():
            raise updater.UpdateError("Download cancelled.")
        self.progress = percent

    def run(self):
        try:
            path = updater.download_update(self.update, self.report, partial=self._partial)
            # Cancel may arrive between the final callback and the rename.
            with self._lock:
                if self._partial.cancelled.is_set():
                    updater.discard_update(path)
                else:
                    self.path = path
        except Exception as exc:
            self.error = exc

    def cancel(self):
        with self._lock:
            self._partial.cancel()
            if self.path is not None:
                updater.discard_update(self.path)
                self.path = None


class Session:
    def __init__(self):
        self.cache = FileCache()
        self.journal = migration.Journal(self.cache.db_path)
        self.transfer = None
        self.migrating = False
        self.settings = QSettings()
        self.icons = TagIcons(settings=self.settings)
        self.draft = TagDraft()
        self.rows = []
        self.revision = 0
        self.folders = False
        self.metadata = False
        self.background = None
        self.folder = None
        self.inspection = None
        self.rollback_ids = metadata.RollbackIds()
        self.names_first = False
        self.plan = []
        self.draft_plan = []
        self.plan_id = 0
        self.delete_id = 0
        self.delete_plan = None
        self.staged_scan = None
        self.shell_confirmation = None
        self.session_tags = set()
        self.update = None
        self.update_check = None
        self.download = None
        self.front = self.settings.value("tags/front", False, type=bool)
        set_language(load_language())

    def scan(self, args, cancelled):
        self.staged_scan = None
        folder = Path(args["path"])
        if not folder.is_absolute() or not FileScanner._is_valid_scan_root(folder):
            if "scan_id" in args:
                return dict(unavailable=True)
            raise ValueError(f"Folder unavailable: {folder}")
        folder = folder.resolve()
        scanner = FileScanner()
        warnings = []

        def warn(message):
            if len(warnings) < 8:
                warnings.append(message)

        folders = args["folders"]
        use_metadata = args.get("metadata", self.metadata)
        if use_metadata != self.metadata and self.draft.files:
            raise ValueError("Apply or discard pending tags first.")
        background = use_metadata and args.get("background", False)
        watch = FolderWatch(folder) if background and not folders else None
        previous = None
        dirty = None
        if (watch and args.get("live") and self.background and self.folder == folder
                and args.get("revision") == self.revision and self.background.changed()):
            previous = self.background
            dirty = previous.dirty
            # Only re-stat names reported by Windows. Keep other rows and
            # recursive descendants in memory, without rewriting the cache.
            rows = [row.copy() for row in self.rows if Path(row["path"]).parent != folder
                    or (dirty is not None and os.path.normcase(row["filename"]) not in dirty)]
            added = []
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancelled():
                        return None
                    if dirty is not None and os.path.normcase(entry.name) not in dirty:
                        continue
                    if not metadata.reserved(entry.name) and entry.is_file(follow_symlinks=False):
                        record = scanner._record_from_entry(entry, warn)
                        if record:
                            added.append(record.to_dict())
            if added:
                self.cache.update_files_batch(added, refresh_thumbnails=True)
            rows.extend(added)
        else:
            rows = scan_folder(
                scanner, folder, folders=folders, recursive=args["recursive"], refresh=args["refresh"],
                cancelled=cancelled, on_error=warn, on_migration=warnings.extend,
            )
        children = []
        if not cancelled():
            for batch in scanner.iter_scan_folders(folder, should_cancel=cancelled, on_error=warn):
                children.extend(item["filename"] for item in batch)
        if cancelled():
            return None
        inspection = None
        root_book, cached = None, {}
        if background:
            drafts = metadata.Catalog(self.rollback_ids)
            if previous and previous.root:
                try:
                    root_book = drafts.folder(folder)
                    cached = previous.reusable(root_book)
                except OSError as exc:
                    warn(translate_detail(exc))
            for row in rows:
                if not previous or (Path(row["path"]).parent == folder
                                    and os.path.normcase(row["filename"]) not in cached):
                    row["tags"] = []
                if not self.draft.files or folders:
                    continue
                # Only the rows with an existing draft need an immediate
                # comparison with their original tags during navigation.
                path = Path(row["path"])
                if path in self.draft.files:
                    try:
                        row["tags"] = list(drafts.for_item(path).tags(path, False, FileIdentity.from_record(row)))
                    except OSError as exc:
                        warn(translate_detail(exc))
        elif use_metadata:
            # Overlay on the scan result only. The shared Qt/desktop cache
            # always stores name tags and can be rebuilt independently.
            catalog = metadata.Catalog(self.rollback_ids)
            failed = set()
            # Read the current sidecar even when the last visible child is
            # gone. Inspect both kinds, independent of filters and recursion.
            try:
                inspection = recovery.Inspection(catalog.folder(folder), cancelled=cancelled)
                for problem in inspection.errors[:8]:
                    warn(translate_detail(problem))
            except OSError as exc:
                if cancelled():
                    return None
                failed.add(str(folder))
                warn(translate_detail(exc))
            for i, row in enumerate(rows):
                if i % 128 == 0 and cancelled():
                    return None
                path = Path(row["path"])
                row["tags"] = []
                if str(path.parent) in failed:
                    continue
                try:
                    book = catalog.for_item(path)
                except OSError as exc:
                    warn(translate_detail(exc))
                    failed.add(str(path.parent))
                    continue
                try:
                    identity = FileIdentity.from_record(row)
                    if inspection and book is inspection.book:
                        row["tags"] = list(inspection.tags(path, identity))
                    else:
                        row["tags"] = list(book.tags(path, folders, identity))
                except OSError as exc:
                    warn(translate_detail(exc))
        tags = sort_tags(tag for row in rows for tag in row["tags"])
        # Row numbers can change during a mode switch. Only restore selected
        # items from the accepted scan, using the scanner's full lstat snapshot.
        old_ids = {}
        if ((use_metadata != self.metadata or previous) and folder == self.folder
                and folders == self.folders and args.get("revision") == self.revision):
            for index in args.get("retain", ()):
                record = self.row(index)
                old_ids[record["path"]] = index
        retained = {}
        # A draft can outlive the original file. Keep it available for review
        # and undo, but never display its tags on a replacement at the same path.
        stale_drafts = []
        entries = []
        for i, row in enumerate(rows):
            if i % 128 == 0 and cancelled():
                return None
            path = Path(row["path"])
            if row["path"] in old_ids:
                old = old_ids[row["path"]]
                identity = FileIdentity.from_record(self.rows[old])
                if identity.inode and identity == FileIdentity.from_record(row):
                    retained[old] = i
            if self.draft.files and (pending := self.draft.files.get(path)):
                identity = FileIdentity.from_record(row)
                stale = (pending.name != path.name or identity is None
                         or (use_metadata and pending.original != set(row["tags"]))
                         or not identity.matches(pending.identity))
                if not stale and pending.identity.content_digest is not None:
                    try:
                        ensure_current_regular_file(path, pending.identity)
                    except OSError:
                        stale = True
                if stale:
                    stale_drafts.append(str(path))
            entries.append(dict(id=i, path=str(path), name=row["filename"], tags=row["tags"],
                                size=row["size"], modified=row["modified_time"], kind=row["file_type"]))
        try:
            pending_migration = self.journal.pending()
        except OSError as exc:
            warn(translate_detail(exc))
            pending_migration = True
        result = dict(
            revision=self.revision + 1, path=str(folder), metadata=use_metadata,
            background=background,
            pending_migration=pending_migration,
            metadata_check=inspection.summary() if inspection else None,
            stale_drafts=stale_drafts, retained=retained,
            crumbs=[dict(name=p.name or p.anchor, path=str(p)) for p in [*reversed(folder.parents), folder]],
            children=sorted(children, key=str.casefold), tags=tags,
            icons=self.tag_icons(set(tags) | self.session_tags | set(self.draft.counts) | set(args.get("pinned", [])[:6])),
            warnings=warnings,
            rows=entries,
        )
        if cancelled():
            return None
        # The WebView can still cancel while the reply is being encoded,
        # indexed or delivered. Keep the old IDs valid until it accepts.
        view = MetadataView(folder, rows, folders, watch, self.rollback_ids, self.journal,
                            writable=not warnings and not pending_migration,
                            previous=previous, book=root_book, cached=cached) if background else None
        if "scan_id" in args:
            self.staged_scan = (args["scan_id"], rows, folders, use_metadata, folder, view)
        else:
            self.accept_scan(rows, folders, use_metadata, folder, view)
        return result

    def accept_scan(self, rows, folders, use_metadata, folder, view=None):
        if use_metadata != self.metadata:
            if self.draft.files:
                raise ValueError("Apply or discard pending tags first.")
            # Redo must never revive an edit in the other storage mode.
            self.draft.discard()
            self.metadata = use_metadata
        self.replace_rows(rows)
        self.background = view
        self.folder = folder
        self.folders = folders

    def replace_rows(self, rows):
        if self.background:
            self.background.close()
            self.background = None
        self.staged_scan = None
        self.delete_plan = None
        self.inspection = None
        self.transfer = None
        self.migrating = False
        self.revision += 1
        self.rows = rows
        self.plan = []
        self.draft_plan = []
        self.shell_confirmation = None

    def after_write(self):
        # Cancelled or failed rescans must never restore pre-write row IDs.
        self.replace_rows([])
        return dict(revision=self.revision, **self.pending())

    def row(self, index):
        if not isinstance(index, int) or not 0 <= index < len(self.rows):
            raise ValueError("Invalid selection")
        return self.rows[index]

    def selected(self, ids, *, for_delete=False):
        records = {str(Path(r["path"])): r for r in map(self.row, ids)}
        if not records:
            raise ValueError("Empty selection")
        return snapshot_selection(list(map(Path, records)), records, self.folders, for_delete=for_delete)

    def preview(self, args):
        row = self.row(args["id"])
        path = Path(row["path"])
        expected = FileIdentity.from_record(row)
        ensure_current_regular_file(path, expected)
        mode = args["size"]
        thumbnail = mode == "tile"
        edge = {"tile": 240, "preview": 960, "full": 4096}[mode]
        data = self.cache.get_thumbnail(row["path"]) if thumbnail else None
        duration = None
        if data:
            # A cache row can have the correct byte count but still be
            # undecodable. Never hand a broken tile to the WebView.
            source = QBuffer()
            source.setData(data)
            source.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(source)
            size = reader.size()
            if size.isEmpty() or max(size.width(), size.height()) > 1024 or reader.read().isNull():
                data = None
        mime = "png" if data and data.startswith(b"\x89PNG\r\n\x1a\n") else "jpeg"
        if not data:
            if row["file_type"] == "image":
                image = read_limited_image(path, QSize(edge, edge))
                if image.hasAlphaChannel():
                    mime = "png"
            elif row["file_type"] == "video":
                image, duration = read_limited_video_frame(path, QSize(edge, edge))
            else:
                raise ValueError("No preview available")
            ensure_current_regular_file(path, expected)
            if mode == "full" and path.suffix.lower() == ".gif" and path.stat().st_size <= 24 * 1024**2:
                data = path.read_bytes()
                mime = "gif"
            else:
                blob = QByteArray()
                buffer = QBuffer(blob)
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                quality = -1 if mime == "png" else (85 if thumbnail else 94)
                if not image.save(buffer, mime.upper(), quality):
                    raise ValueError("Could not encode preview")
                data = bytes(blob)
                if thumbnail:
                    self.cache.update_thumbnails_batch([(row["path"], data, expected)])
        return dict(url=f"data:image/{mime};base64," + base64.b64encode(data).decode("ascii"), duration=duration)

    def tag_icons(self, tags):
        return {tag: symbol for tag in tags if (symbol := self.icons.symbol(tag))}

    def pending(self, changed=None):
        # Ordinary gestures only need to send the touched rows back across IPC.
        tags = sort_tags(self.session_tags | self.draft.counts.keys())
        result = dict(tags=tags, icons=self.tag_icons(tags), total=len(self.draft.files),
                      can_undo=self.draft.can_undo, can_redo=self.draft.can_redo)
        rows = []
        for path in self.draft.files if changed is None else changed:
            if item := self.draft.files.get(path):
                rows.append(dict(path=str(path), tags=sort_tags(item.added),
                                 name=None if self.metadata else self.draft.name(path, self.front)))
            else:
                rows.append(dict(path=str(path), tags=[]))
        result["files" if changed is None else "delta"] = rows
        return result

    def edit_draft(self, args):
        op = args["op"]
        before = len(self.draft.files)
        affected = []
        removed = False
        if op in ("undo", "redo"):
            affected = self.draft.undo() if op == "undo" else self.draft.redo()
        elif op == "discard":
            self.draft.discard()
        elif op == "drop":
            # Never accept file paths from the WebView. Conflict rows have no
            # rename operation, but are still addressable in this exact review.
            ids = args["ids"]
            if (not self.plan or args.get("plan_id") != self.plan_id or not ids
                    or len(set(ids)) != len(ids) or any(not 0 <= i < len(self.draft_plan) for i in ids)):
                raise ValueError("The rename plan expired. Review the changes again.")
            # A stale conflict cannot safely be resurrected with Undo. Retire
            # its history so it cannot block unrelated edits on the stack.
            # A bad target (e.g. an overlong name) can still have a valid source.
            # Preserve Undo in that case just as for a regular row.
            paths = [self.draft_plan[i] for i in ids]
            stale = []
            for i, path in zip(ids, paths):
                if self.plan[i] is None:
                    try:
                        ensure_current_regular_file(path, self.draft.files[path].identity)
                    except OSError:
                        stale.append(path)
            self.draft.forget(stale)
            affected = stale + self.draft.clear_rows(paths)
            removed = True
        elif op in ("add", "toggle", "remove") and not self.folders:
            tag = checked_tag(args["tag"])
            count = self.draft.counts[tag]
            selected = self.selected(args["ids"])
            if self.metadata and op != "remove":
                catalog = metadata.Catalog(self.rollback_ids)
                for path, (identity, original) in selected.items():
                    if catalog.for_item(path).tags(path, False, identity) != tuple(sort_tags(original)):
                        raise ValueError("Tags changed since they were read. Refresh and try again.")
            affected = self.draft.edit(selected, tag, op)
            removed = self.draft.counts[tag] < count
        else:
            raise ValueError("Invalid draft action")
        self.plan = []
        self.draft_plan = []
        self.inspection = None
        self.transfer = None
        self.migrating = False
        result = self.pending(affected if args.get("delta") and op != "discard" else None)
        result.update(affected=before if op == "discard" else len(affected), removed=removed)
        return result

    def review(self, args):
        self.transfer = None
        self.inspection = None
        self.plan = []
        self.draft_plan = []
        self.plan_id += 1
        mode = args["mode"]
        migration = mode in ("to_metadata", "to_names")
        self.migrating = migration
        if mode not in ("tags", "rename", "draft") and not migration:
            raise ValueError("Invalid operation")
        self.names_first = mode == "to_names"
        directory = self.folders and mode != "draft"
        sidecar_edit = self.metadata and mode in ("tags", "draft")
        if mode == "draft":
            self.draft_plan = list(self.draft.files)
            items = ((path, (item.identity, item.original)) for path, item in self.draft.files.items())
        else:
            selected = self.selected(args["ids"])
            if mode == "rename" and len(selected) != 1:
                raise ValueError("Select one item")
            items = selected.items()

        catalog = metadata.Catalog(self.rollback_ids)
        reserved = set()
        result, plan = [], []
        for path, (identity, tags) in items:
            if mode != "draft" and path in self.draft.files:
                raise ValueError("Apply or discard pending tags first.")
            try:
                book = catalog.for_item(path)
                before = book.tags(path, directory, identity)
                after = before
                name = path.name
                target = None
                if self.metadata and tuple(sort_tags(tags)) != before:
                    raise ValueError("Tags changed since they were read. Refresh and try again.")
                if mode == "rename":
                    name = args["name"]
                elif mode == "draft" and not sidecar_edit:
                    target = self.draft.operation(path, self.front).target
                    name = target.name
                elif migration:
                    named = set(parse_tags(path.name))
                    if mode == "to_metadata":
                        if not named:
                            continue
                        after = tuple(sort_tags(named.union(before)))
                        target_tags = set()
                    else:
                        if not before:
                            continue
                        after = ()
                        target_tags = named.union(before)
                    if named != target_tags:
                        name = build_tagged_filename(path, target_tags, self.front, is_directory=directory)
                else:
                    if mode == "draft":
                        updated = tags.union(self.draft.files[path].added)
                    else:
                        updated = (set(tags) - set(args["remove"])) | {checked_tag(t) for t in args["add"]}
                    if updated == set(tags):
                        continue
                    if sidecar_edit:
                        after = tuple(sort_tags(updated))
                    else:
                        name = build_tagged_filename(path, updated, self.front, is_directory=directory)
                if name == path.name and before == after:
                    continue
                if metadata.reserved(name):
                    raise ValueError("This name is reserved for tag storage.")
                if target is None:
                    target = path if name == path.name else build_target_path(path, name)
                op = metadata.TagEdit(path, target, identity, directory, before, after)
                try:
                    preflight_rename(op, reserved)
                except TargetExistsError:
                    target = unique_path(target, reserved, is_directory=directory)
                    op = replace(op, target=target)
                    preflight_rename(op, reserved)
                if migration and set(parse_tags(target.name)) != target_tags:
                    raise ValueError("Cannot migrate these tags without changing their spelling.")
                book.check(op)
            except (OSError, ValueError) as exc:
                if mode != "draft" and not migration:
                    raise
                result.append(dict(path=str(path), error=translate_detail(exc)))
                plan.append(None)
                continue
            reserved.add(path_key(target))
            row = dict(path=str(path), name=target.name)
            if migration or sidecar_edit:
                row.update(before=list(before), after=list(after))
            result.append(row)
            plan.append(op)
        self.plan = plan
        return dict(plan_id=self.plan_id, rows=result, operation=(
            mode if migration else "metadata" if sidecar_edit else "rename"
        ))

    def _fetch_release(self):
        try:
            self.release = updater.select_update(updater.fetch_latest_release(), APP_VERSION)
        except Exception as exc:
            self.release = exc

    def check_update(self):
        if self.download is not None:
            raise ValueError("An update is already in progress.")
        if self.update_check is None:
            self.update = None
            self.update_check = threading.Thread(target=self._fetch_release, daemon=True)
            self.update_check.start()
        if self.update_check.is_alive():
            return False
        self.update_check = None
        if isinstance(self.release, Exception):
            raise self.release
        self.update = self.release
        if self.update:
            return dict(tag=self.update.tag, size=self.update.size, notes=self.update.notes)
        return None

    def cancel_update(self):
        if self.download is not None:
            self.download.cancel()
            self.download = None

    def install_update(self):
        if self.draft.files:
            raise ValueError("Apply or discard pending tags first.")
        job = self.download
        if job is None or job.is_alive() or job.path is None or job.update != self.update:
            raise ValueError("The update is not ready.")
        app = Path(sys.executable).with_name("TagExplorer.exe")
        try:
            updater.verify_staged_update(job.path, job.update)
            subprocess.Popen([str(job.path), "--apply-update", str(app)], cwd=app.parent,
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        except (OSError, updater.UpdateError) as exc:
            self.cancel_update()
            if isinstance(exc, updater.UpdateError):
                raise
            raise updater.UpdateError(f"Could not start the installer: {exc}") from exc
        # The bridge owns the staged file from here on.
        self.download = None
        self.update = None

    def dispatch(self, action, args, cancelled=lambda: False):
        if action in ("commit", "delete", "resolve_migration"):
            checked = set(args.get("checked", ()))
            rename = (action == "commit" and not self.inspection and not self.migrating and any(
                op and op.before and op.source.name != op.target.name
                for i, op in enumerate(self.plan) if i in checked))
            with self.journal.open(create=action == "commit" and (self.migrating or rename), write=True) as store:
                if store:
                    store.rename = rename
                return self._dispatch(action, args, cancelled, store)
        return self._dispatch(action, args, cancelled)

    def _dispatch(self, action, args, cancelled, store=None):
        if action == "startup":
            if self.background:
                self.background.close()
                self.background = None
            self.staged_scan = self.delete_plan = None
            # A WebView reload loses the previous download's confirmation dialog.
            self.cancel_update()
            return dict(path=str(Path.home()), places=places(), language=load_language(),
                        theme=load_theme_name(), front=self.front, version=APP_VERSION, metadata=self.metadata,
                        warnings=self.cache.security_warnings, installed=updater.is_frozen(), **self.pending())
        if action == "settings":
            # QSettings retains the first error per instance. A fresh writer
            # lets the next Save succeed after a temporary access failure.
            writer = QSettings()
            save_theme_name(args["theme"], settings=writer)
            set_language(args["language"], persist=True, settings=writer)
            self.front = args["front"]
            writer.setValue("tags/front", self.front)
            writer.sync()
            result = self.pending()
            if writer.status() != writer.Status.NoError:
                result["settings_warning"] = translate_detail(
                    "Could not save the theme, language or tag position. These settings may reset on restart."
                )
            return result
        if action == "icon":
            self.icons.assign(args["tag"], args["symbol"])
            return None
        if action == "scan":
            return self.scan(args, cancelled)
        if action == "finish_scan":
            staged = self.staged_scan
            if not staged or staged[0] != args["scan_id"]:
                raise ValueError("Selection expired. Refresh and try again.")
            self.staged_scan = None
            if args["accept"]:
                self.accept_scan(*staged[1:])
            return None
        if action == "check_update":
            return self.check_update()
        if action == "cancel_update":
            return self.cancel_update()
        if action == "update_status":
            job = self.download
            if job is None:
                raise ValueError("The update is not ready.")
            if job.is_alive():
                return dict(ready=False, progress=job.progress)
            if job.error is not None:
                self.download = None
                raise job.error
            return dict(ready=True, progress=100)
        if action in ("download_update", "install_update"):
            if not updater.is_frozen() or not self.update or self.update.tag != args.get("tag"):
                raise ValueError("Check for updates again.")
            if action == "install_update":
                return self.install_update()
            if self.download is not None:
                raise ValueError("An update is already in progress.")
            self.download = UpdateDownload(self.update)
            self.download.start()
            return None
        if args["revision"] != self.revision:
            raise ValueError("Selection expired. Refresh and try again.")
        if action == "metadata_step":
            if self.staged_scan or not self.background:
                raise ValueError("Selection expired. Refresh and try again.")
            result = self.background.step(allow_write=not self.draft.files)
            result["warnings"] = [translate_detail(issue) for issue in result["warnings"]]
            result["icons"] = self.tag_icons({t for item in result["updates"] for t in item["tags"]})
            return result
        if action == "preview":
            return self.preview(args)
        if action == "draft":
            return self.edit_draft(args)
        if action == "review":
            return self.review(args)
        if action == "review_migration":
            self.inspection = self.transfer = None
            self.migrating = False
            self.plan = []
            self.draft_plan = []
            self.plan_id += 1
            with self.journal.open() as active:
                if not active or not active.plan:
                    return None
                self.transfer = active.inspect()
            rows = [dict(row, error=translate_detail(row["error"])) if "error" in row else row
                    for row in self.transfer.rows]
            return dict(plan_id=self.plan_id, direction=self.transfer.plan["direction"],
                        blocked=self.transfer.blocked, rows=rows)
        if action == "resolve_migration":
            if not store or not self.transfer or args["plan_id"] != self.plan_id:
                raise ValueError("Selection expired. Refresh and try again.")
            if self.draft.files:
                raise ValueError("Apply or discard pending tags first.")
            try:
                moves = self.transfer.apply(store, args["goal"])
            except (OSError, ValueError) as exc:
                # A resumed operation may itself have stopped halfway through.
                return dict(**self.after_write(), rollback_error=translate_detail(exc))
            self.draft.discard()
            return dict(**self.after_write(), folder_moves=moves)
        if action in ("check_metadata", "prepare_repair"):
            if not self.metadata or not self.folder:
                raise ValueError("Selection expired. Refresh and try again.")
            if self.draft.files:
                raise ValueError("Apply or discard pending tags first.")
            if action == "check_metadata":
                self.transfer = None
                self.migrating = False
                self.plan = []
                self.draft_plan = []
                self.plan_id += 1
                self.inspection = recovery.Review(self.folder, self.rollback_ids)
                return dict(check_id=self.plan_id, **self.inspection.describe())
            if not self.inspection or self.plan_id != args["check_id"] or self.plan:
                raise ValueError("Selection expired. Refresh and try again.")
            self.plan = self.inspection.prepare(args["choices"])
            self.plan_id += 1
            return dict(plan_id=self.plan_id, rows=[
                dict(name=op.source.name, tags=self.inspection.book.items[op.source.name]["tags"],
                     target=op.target.path.name if op.target else None) for op in self.plan
            ])
        if action == "commit":
            if args.get("plan_id") != self.plan_id or not self.plan:
                raise ValueError("The rename plan expired. Review the changes again.")
            chosen = set(args["checked"])
            ops = [op for index, op in enumerate(self.plan) if index in chosen]
            if not ops or None in ops or len(ops) != len(chosen):
                raise ValueError("Invalid plan")
            if self.inspection:
                if self.draft.files:
                    raise ValueError("Apply or discard pending tags first.")
                if store:
                    store.guard([self.inspection.book.path])
                self.inspection.apply(ops)
                return self.after_write()
            if store:
                store.guard((op.source for op in ops), migration=self.migrating or store.rename)
            renames = [op for op in ops if op.source.name != op.target.name]
            moves = self.draft.folder_moves(renames)
            try:
                metadata.execute(ops, execute_rename_plan, names_first=self.names_first,
                                 rollback_ids=self.rollback_ids, journal=store if store and (self.migrating or store.rename) else None)
            except BatchRenameError as exc:
                self.draft.restore_identities(exc.restored)
                if not exc.rollback_errors:
                    if store and store.started:
                        store.finish()
                    # The open review can be retried without another scan.
                    if exc.restored:
                        self.plan = [
                            replace(op, expected=exc.restored[op.source])
                            if op and op.source in exc.restored else op for op in self.plan
                        ]
                        for row in self.rows:
                            if restored := exc.restored.get(Path(row["path"])):
                                row["inode"] = restored.inode
                    raise
                # A failed rollback can leave some paths changed. Retire all
                # old IDs, but keep drafts for conflict review after rescanning.
                problem = "\n".join(translate_detail(issue) for issue in (exc, *exc.rollback_errors))
                return dict(**self.after_write(), rollback_error=problem)
            if store and store.started:
                try:
                    store.finish()
                except OSError as exc:
                    return dict(**self.after_write(), rollback_error=translate_detail(exc))
            self.draft.relocate(moves)
            for op in ops:
                if item := self.draft.files.get(op.source):
                    self.session_tags.update(item.added)
            self.draft.forget(op.source for op in ops)
            return dict(**self.after_write(), folder_moves=[
                dict(source=str(op.source), target=str(op.target)) for op in renames if op.is_directory
            ])
        if action == "prepare_delete" and not self.folders:
            self.delete_plan = None
            selected = self.selected(args["ids"], for_delete=True)
            if any(p in self.draft.files for p in selected):
                raise ValueError("Apply or discard pending tags first.")
            self.delete_id += 1
            self.delete_plan = selected
            return dict(delete_id=self.delete_id, paths=list(map(str, selected)))
        if action == "delete" and not self.folders:
            if not self.delete_plan or args.get("delete_id") != self.delete_id:
                raise ValueError("Selection expired. Refresh and try again.")
            selected, self.delete_plan = self.delete_plan, None
            if store:
                store.guard(selected)
            # Check the entire confirmed selection before moving the first file.
            if any(path in self.draft.files for path in selected):
                raise ValueError("Apply or discard pending tags first.")
            if len(selected) > 1:
                for path, (identity, _) in selected.items():
                    ensure_current_regular_file(path, identity)
            catalog = metadata.Catalog(self.rollback_ids)
            for path, (identity, tags) in selected.items():
                current = catalog.for_item(path).tags(path, False, identity)
                if self.metadata and current != tuple(sort_tags(tags)):
                    raise ValueError("Tags changed since they were read. Refresh and try again.")
            changed = set()
            try:
                for path, (identity, _) in selected.items():
                    safe_delete(path, identity)
                    self.draft.forget([path])
                    book = catalog.for_item(path)
                    if os.path.normcase(path.name) in book.names:
                        book.remove(path)
                        changed.add(book)
            finally:
                # A later Recycle Bin failure must not leave tags on previously
                # deleted names for the next files created at those paths.
                for book in changed:
                    book.save()
            return self.after_write()
        if action == "shell":
            reveal = args["reveal"]
            key = (self.revision, args["id"], reveal)
            previous, self.shell_confirmation = self.shell_confirmation, None
            if args["confirmed"] and previous != key:
                raise ValueError("Selection expired. Refresh and try again.")
            path = next(iter(self.selected([args["id"]])))
            warnings = (explorer_select_warning_messages if reveal else startfile_warning_messages)(path)
            if warnings and not args["confirmed"]:
                self.shell_confirmation = key
                return [translate_detail(message) for message in warnings]
            if reveal:
                subprocess.run(["explorer.exe", "/select,", str(path)], check=False,
                               timeout=EXPLORER_SELECT_TIMEOUT_SECONDS)
            elif not self.folders:
                os.startfile(path)
            return None
        raise ValueError("Invalid request")


def reply(data):
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")), flush=True)


def serve():
    app = QCoreApplication([APP_NAME])
    app.setOrganizationName(APP_ORGANIZATION)
    app.setApplicationName(APP_NAME)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    session = None
    try:
        for line in sys.stdin:
            last_check = time.monotonic()
            stopped = False

            def cancelled():
                nonlocal last_check, stopped
                if not stopped and time.monotonic() - last_check >= 0.15:
                    reply({"progress": True})
                    stopped = sys.stdin.readline().strip() != "continue"
                    last_check = time.monotonic()
                return stopped

            try:
                request = json.loads(line)
                # A transient cache lock must result in a reply, not a dead pipe.
                # The next startup request can retry in this same worker.
                if session is None:
                    session = Session()
                result = session.dispatch(request["action"], request, cancelled)
                reply({"ok": result})
            except Exception as exc:
                error = translate_detail(exc)
                if isinstance(exc, BatchRenameError) and exc.rollback_errors:
                    error += "\n" + "\n".join(map(translate_detail, exc.rollback_errors))
                reply({"error": error})
    finally:
        if session is not None:
            session.cancel_update()
            session.cache.close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if "--healthcheck" in sys.argv:
        from main import main
        raise SystemExit(main())
    serve()
