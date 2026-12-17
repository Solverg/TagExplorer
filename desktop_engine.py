"""Private, line-delimited request/reply channel for the Tauri desktop process."""
from __future__ import annotations

import base64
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

from core import updater
from core.cache import FileCache
from core.file_ops import (
    BatchRenameError, FileIdentity, RenameOperation, TargetExistsError, build_target_path,
    ensure_current_regular_file, execute_rename_plan, path_key, preflight_rename, safe_delete, unique_path,
)
from core.media_safety import (
    EXPLORER_SELECT_TIMEOUT_SECONDS, explorer_select_warning_messages, read_limited_image,
    read_limited_video_frame, startfile_warning_messages,
)
from core.scan_session import scan_folder
from core.scanner import FileScanner
from core.sorter import TagDraft, checked_tag
from core.tags import build_tagged_filename, sort_tags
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
        self._cancelled = threading.Event()
        self._lock = threading.Lock()

    def report(self, percent):
        if self._cancelled.is_set():
            raise updater.UpdateError("Download cancelled.")
        self.progress = percent

    def run(self):
        try:
            path = updater.download_update(self.update, self.report)
            # Cancel may arrive between the final callback and the rename.
            with self._lock:
                if self._cancelled.is_set():
                    updater.discard_update(path)
                else:
                    self.path = path
        except Exception as exc:
            self.error = exc

    def cancel(self):
        with self._lock:
            self._cancelled.set()
            if self.path is not None:
                updater.discard_update(self.path)
                self.path = None


class Session:
    def __init__(self):
        self.cache = FileCache()
        self.settings = QSettings()
        self.icons = TagIcons(settings=self.settings)
        self.draft = TagDraft()
        self.rows = []
        self.revision = 0
        self.folders = False
        self.plan = []
        self.plan_id = 0
        self.shell_confirmation = None
        self.session_tags = set()
        self.update = None
        self.update_check = None
        self.download = None
        self.front = self.settings.value("tags/front", False, type=bool)
        set_language(load_language())

    def scan(self, args, cancelled):
        folder = Path(args["path"])
        if not folder.is_absolute() or not FileScanner._is_valid_scan_root(folder):
            raise ValueError(f"Folder unavailable: {folder}")
        folder = folder.resolve()
        scanner = FileScanner()
        warnings = []

        def warn(message):
            if len(warnings) < 8:
                warnings.append(message)

        folders = args["folders"]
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
        self.replace_rows(rows)
        self.folders = folders
        tags = sort_tags(tag for row in rows for tag in row["tags"])
        return dict(
            revision=self.revision, path=str(folder),
            crumbs=[dict(name=p.name or p.anchor, path=str(p)) for p in [*reversed(folder.parents), folder]],
            children=sorted(children, key=str.casefold), tags=tags,
            icons={tag: symbol for tag in set(tags) | self.session_tags if (symbol := self.icons.symbol(tag))},
            warnings=warnings,
            rows=[dict(id=i, path=str(Path(row["path"])), name=row["filename"], tags=row["tags"],
                       size=row["size"], modified=row["modified_time"], kind=row["file_type"])
                  for i, row in enumerate(rows)],
        )

    def replace_rows(self, rows):
        self.revision += 1
        self.rows = rows
        self.plan = []
        self.shell_confirmation = None

    def after_write(self):
        # Cancelled or failed rescans must never restore pre-write row IDs.
        self.replace_rows([])
        return dict(revision=self.revision, **self.pending())

    def row(self, index):
        if not isinstance(index, int) or not 0 <= index < len(self.rows):
            raise ValueError("Invalid selection")
        return self.rows[index]

    def selected(self, ids):
        records = {str(Path(r["path"])): r for r in map(self.row, ids)}
        if not records:
            raise ValueError("Empty selection")
        return snapshot_selection(list(map(Path, records)), records, self.folders)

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
        mime = "jpeg"
        if not data:
            if row["file_type"] == "image":
                image = read_limited_image(path, QSize(edge, edge))
                if not thumbnail and image.hasAlphaChannel():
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
                if not image.save(buffer, mime.upper(), 85 if thumbnail else 94):
                    raise ValueError("Could not encode preview")
                data = bytes(blob)
                if thumbnail:
                    self.cache.update_thumbnails_batch([(row["path"], data, expected)])
        return dict(url=f"data:image/{mime};base64," + base64.b64encode(data).decode("ascii"), duration=duration)

    def pending(self):
        return dict(tags=sort_tags(self.session_tags), files=[
            dict(path=str(path), tags=sort_tags(item.added), name=self.draft.name(path, self.front))
            for path, item in self.draft.files.items()
        ])

    def review(self, args):
        self.plan = []
        self.plan_id += 1
        plan = []
        mode = args["mode"]
        ops = []
        if mode == "draft":
            for path in self.draft.files:
                try:
                    ops.append(self.draft.operation(path, self.front))
                except ValueError as exc:
                    ops.append((path, exc))
        else:
            selected = self.selected(args["ids"])
            if mode == "rename" and len(selected) != 1:
                raise ValueError("Select one item")
            for path, (identity, tags) in selected.items():
                if path in self.draft.files:
                    raise ValueError("Apply or discard pending tags first.")
                if mode == "rename":
                    name = args["name"]
                elif mode == "tags":
                    updated = (set(tags) - set(args["remove"])) | {checked_tag(tag) for tag in args["add"]}
                    if updated == set(tags):
                        continue
                    name = build_tagged_filename(path, updated, self.front, is_directory=self.folders)
                else:
                    raise ValueError("Invalid operation")
                if name != path.name:
                    ops.append(RenameOperation(path, build_target_path(path, name), identity, self.folders))
        reserved = set()
        result = []
        for op in ops:
            if isinstance(op, tuple):
                path, error = op
                result.append(dict(path=str(path), error=translate_detail(error)))
                plan.append(None)
                continue
            try:
                try:
                    preflight_rename(op, reserved)
                except TargetExistsError:
                    target = unique_path(op.target, reserved, is_directory=op.is_directory)
                    op = RenameOperation(op.source, target, op.expected, op.is_directory)
                    preflight_rename(op, reserved)
            except (OSError, ValueError) as exc:
                if mode != "draft":
                    raise
                result.append(dict(path=str(op.source), error=translate_detail(exc)))
                plan.append(None)
                continue
            reserved.add(path_key(op.target))
            result.append(dict(path=str(op.source), name=op.target.name))
            plan.append(op)
        self.plan = plan
        return dict(plan_id=self.plan_id, rows=result)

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
        if action == "startup":
            # A WebView reload loses the previous download's confirmation dialog.
            self.cancel_update()
            return dict(path=str(Path.home()), places=places(), language=load_language(),
                        theme=load_theme_name(), front=self.front, version=APP_VERSION,
                        warnings=self.cache.security_warnings, installed=updater.is_frozen(), **self.pending())
        if action == "settings":
            save_theme_name(args["theme"])
            set_language(args["language"], persist=True)
            self.front = args["front"]
            self.settings.setValue("tags/front", self.front)
            self.settings.sync()
            return self.pending()
        if action == "icon":
            self.icons.assign(args["tag"], args["symbol"])
            return None
        if action == "scan":
            return self.scan(args, cancelled)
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
        if action == "preview":
            return self.preview(args)
        if action == "draft":
            if args["op"] == "undo":
                self.draft.undo()
            elif args["op"] == "discard":
                self.draft.forget(set(self.draft.files))
            elif args["op"] == "add" and not self.folders:
                tag = checked_tag(args["tag"])
                self.draft.add(self.selected(args["ids"]), tag)
                self.session_tags.add(tag)
            else:
                raise ValueError("Invalid draft action")
            self.plan = []
            return self.pending()
        if action == "review":
            return self.review(args)
        if action == "commit":
            if args.get("plan_id") != self.plan_id or not self.plan:
                raise ValueError("The rename plan expired. Review the changes again.")
            chosen = set(args["checked"])
            ops = [op for index, op in enumerate(self.plan) if index in chosen]
            if not ops or None in ops or len(ops) != len(chosen):
                raise ValueError("Invalid plan")
            moves = self.draft.folder_moves(ops)
            execute_rename_plan(ops)
            self.draft.relocate(moves)
            self.draft.forget({op.source for op in ops})
            return self.after_write()
        if action == "delete" and not self.folders:
            selected = self.selected(args["ids"])
            if any(p in self.draft.files for p in selected):
                raise ValueError("Apply or discard pending tags first.")
            for path, (identity, _) in selected.items():
                safe_delete(path, identity)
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
    session = Session()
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
                result = session.dispatch(request["action"], request, cancelled)
                reply({"ok": result})
            except Exception as exc:
                error = translate_detail(exc)
                if isinstance(exc, BatchRenameError) and exc.rollback_errors:
                    error += "\n" + "\n".join(exc.rollback_errors)
                reply({"error": error})
    finally:
        session.cancel_update()
        session.cache.close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if "--healthcheck" in sys.argv:
        from main import main
        raise SystemExit(main())
    serve()
