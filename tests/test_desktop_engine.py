"""Tauri worker integration against a temporary encrypted database and files."""
import base64
import errno
import hashlib
import io
import json
import os
import shutil
import stat
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QRect, QSettings
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from core.cache import CacheDatabaseError
from core import metadata, tag_identity
from core.file_ops import BatchRenameError, FileChangedError, FileOperationError, FilenameValidationError, safe_rename
from core.updater import Update, UpdateError
from desktop_engine import Session, serve
from ui.i18n import language, set_language, translate_detail


class DesktopEngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(TemporaryDirectory()))
        self.root = base / "Данные"
        self.root.mkdir()
        stack.enter_context(patch("core.cache._get_db_path", return_value=base / "test.db"))
        stack.enter_context(patch("core.cache._restrict_path_permissions"))
        stack.enter_context(patch("core.scanner.Path.home", return_value=base))
        stack.enter_context(patch("desktop_engine.QSettings", return_value=QSettings(
            str(base / "test.ini"), QSettings.Format.IniFormat)))
        stack.enter_context(patch("desktop_engine.load_language", return_value="en"))
        self.addCleanup(set_language, language())
        self.engine = Session()
        self.addCleanup(lambda: self.engine.background and self.engine.background.close())
        self.addCleanup(self.engine.cache.close)
        self.addCleanup(self.engine.cancel_update)

    def scan(self, folders=False, recursive=False, root=None):
        return self.engine.dispatch("scan", dict(
            path=str(root or self.root), recursive=recursive, refresh=False, folders=folders,
        ))

    def call(self, action, **kwargs):
        return self.engine.dispatch(action, dict(revision=self.engine.revision, **kwargs))

    def storage_scan(self, enabled=True, **options):
        args = dict(path=str(self.root), folders=False, recursive=False, refresh=False, metadata=enabled)
        return self.call("scan", **{**args, **options})

    def apply_tags(self, ids, add=(), remove=()):
        plan = self.call("review", mode="tags", ids=ids, add=add, remove=remove)
        self.call("commit", plan_id=plan["plan_id"], checked=list(range(len(plan["rows"]))))
        return plan

    def prepare_repair(self, report, *choices):
        return self.call("prepare_repair", check_id=report["check_id"], choices=list(choices))

    def finish_background(self):
        for _ in range(500):
            result = self.call("metadata_step")
            self.assertFalse(result.get("refresh"))
            self.assertFalse(result["warnings"])
            if result.get("loaded"):
                return result
        self.fail("Metadata did not finish loading")

    def test_background_metadata_current_folder_only_and_idle_no_io(self):
        source = self.root / "original.txt"
        source.write_bytes(b"original")
        sub = self.root / "sub"
        sub.mkdir()
        nested = sub / "nested.txt"
        nested.write_bytes(b"child")
        self.storage_scan(recursive=True)
        self.apply_tags([0, 1], ["one"])
        nested.unlink()
        child_raw = (sub / metadata.FILENAME).read_bytes()
        scan = self.storage_scan(background=True, recursive=True)
        self.assertTrue(scan["background"])
        self.assertFalse(scan["tags"])
        with patch("core.metadata._replace") as save:
            self.finish_background()
            self.assertEqual(self.engine.rows[0]["tags"], ["one"])
            with patch("core.tag_identity._sample") as read, patch("os.scandir") as walk, \
                 patch("core.metadata._read") as load, patch.object(Path, "lstat") as stat_call:
                for _ in range(50):
                    self.call("metadata_step")
                read.assert_not_called()
                walk.assert_not_called()
                load.assert_not_called()
                stat_call.assert_not_called()
            save.assert_not_called()
        self.assertEqual(child_raw, (sub / metadata.FILENAME).read_bytes())

    def test_background_metadata_rename_and_reversible_cleanup(self):
        first = self.root / "a.txt"
        first.write_bytes(b"one")
        second = self.root / "b.txt"
        second.write_bytes(b"longer")
        self.storage_scan()
        self.apply_tags([0, 1], ["saved"])
        first.rename(self.root / "a much longer name.txt")
        away = second.rename(self.root.parent / "outside")
        sidecar = self.root / metadata.FILENAME
        self.storage_scan(background=True)
        with patch("core.metadata._replace", wraps=metadata._replace) as save:
            self.finish_background()
            self.assertEqual(save.call_count, 1)
            self.assertEqual(self.engine.rows[0]["tags"], ["saved"])
            doc = json.loads(sidecar.read_bytes())
            self.assertEqual(list(doc["items"]), ["a much longer name.txt"])
            self.assertEqual(list(doc["missing"]), ["b.txt"])
            self.storage_scan(background=True)
            self.assertEqual(self.finish_background()["metadata_check"]["issues"], 0)
            self.assertEqual(save.call_count, 1)
        report = self.call("check_metadata")
        self.assertEqual(report["rows"][0]["status"], "archived")
        self.apply_tags([0], ["added"])
        self.assertEqual(json.loads(sidecar.read_bytes())["missing"], doc["missing"])
        away.rename(second)
        self.storage_scan(background=True)
        self.finish_background()
        self.assertEqual(json.loads(sidecar.read_bytes())["items"]["b.txt"]["tags"], ["saved"])

    def test_background_metadata_ambiguous_exfat_large_legacy_and_copy_are_manual(self):
        for i, data in enumerate([b"a", b"b", b"z" * 65536]):
            (self.root / f"{i}.jpg").write_bytes(data)
        self.storage_scan()
        self.apply_tags([0, 1, 2], ["saved"])
        for i in range(3):
            (self.root / f"{i}.jpg").rename(self.root / f"moved-{i}.jpg")
        sidecar = self.root / metadata.FILENAME
        doc = json.loads(sidecar.read_bytes())
        doc["items"]["old"] = dict(tags=["legacy"], kind="file", identity=None)
        foreign = dict(doc["items"]["0.jpg"]["identity"], volume="-123", size=19)
        doc["items"]["foreign"] = dict(tags=["copy"], kind="file", identity=foreign)
        raw = json.dumps(doc).encode()
        metadata._replace(sidecar, sidecar.read_bytes(), raw)
        with patch("core.tag_identity.stable_ids", return_value=False), patch("core.tag_identity._sample") as read:
            self.storage_scan(background=True)
            self.assertEqual(self.finish_background()["metadata_check"]["issues"], 5)
            read.assert_not_called()
        self.assertEqual(sidecar.read_bytes(), raw)

    def test_background_metadata_revision_and_cancel_guard(self):
        file = self.root / "a"
        file.write_bytes(b"tagged")
        self.storage_scan()
        self.apply_tags([0], ["tag"])
        file.unlink()
        path = self.root / metadata.FILENAME
        raw = path.read_bytes()
        staged = self.storage_scan(background=True, scan_id=4)
        with self.assertRaises(ValueError):
            self.call("metadata_step")
        self.call("finish_scan", scan_id=4, accept=False)
        self.assertEqual(path.read_bytes(), raw)
        self.storage_scan(background=True)
        old = self.engine.background
        self.storage_scan(False)
        self.assertFalse(old.watch.handle)
        with self.assertRaises(ValueError):
            self.engine.dispatch("metadata_step", dict(revision=staged["revision"]))
        self.assertEqual(path.read_bytes(), raw)

    def test_background_metadata_waits_for_draft_and_keeps_archive_during_migration(self):
        gone = self.root / "lost.bin"
        gone.write_bytes(b"1")
        (self.root / "remaining.bin").write_bytes(b"longer")
        self.storage_scan()
        self.apply_tags([0, 1], ["tag"])
        gone.unlink()
        self.storage_scan()
        self.call("draft", op="add", ids=[0], tag="work")
        scan = self.storage_scan(background=True)
        self.assertFalse(scan["stale_drafts"])
        self.finish_background()
        self.assertFalse(metadata.FolderTags(self.root).archived)
        self.call("draft", op="discard")
        self.finish_background()
        self.assertEqual(metadata.FolderTags(self.root).archived, {gone.name})
        plan = self.call("review", mode="to_names", ids=[0])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(metadata.FolderTags(self.root).archived, {gone.name})
        self.storage_scan()
        report = self.call("check_metadata")
        self.assertEqual(report["rows"][0]["status"], "archived")
        plan = self.prepare_repair(report, dict(row=0, action="forget"))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse((self.root / metadata.FILENAME).exists())
        self.assertEqual(next(self.root.iterdir()).read_bytes(), b"longer")

    def test_background_metadata_no_cache_update_for_unchanged_rows(self):
        (self.root / "sample.txt").write_bytes(b"one")
        self.storage_scan(background=True)
        cache = self.engine.cache
        row = self.engine.rows[0].copy()
        changes = cache._conn().total_changes
        cache.update_files_batch([row])
        self.assertEqual(cache._conn().total_changes, changes)
        cache.update_files_batch([dict(row, size=7)])
        self.assertEqual(cache._conn().total_changes, changes + 1)

    def test_background_metadata_rejects_stale_auto_write(self):
        source = self.root / "original.bin"
        source.write_bytes(b"saved")
        self.storage_scan()
        self.apply_tags([0], ["one"])
        source.rename(self.root / "new.bin")
        sidecar = self.root / metadata.FILENAME
        raw = sidecar.read_bytes()
        self.storage_scan(background=True)
        original = metadata._replace
        changed = raw.replace(b'"one"', b'"two"')
        def edit_before_write(path, expected, data):
            original(path, raw, changed)
            original(path, expected, data)
        with patch("core.metadata._replace", side_effect=edit_before_write):
            for _ in range(20):
                part = self.call("metadata_step")
                if part["warnings"]:
                    break
            self.assertTrue(part["warnings"])
        self.assertEqual(sidecar.read_bytes(), changed)
        self.assertFalse(self.engine.rows[0]["tags"])

    @unittest.skipUnless(os.name == "nt", "Windows file name notifications")
    def test_background_metadata_live_burst_only_rereads_changed_names(self):
        for i in range(8):
            (self.root / f"{i}.txt").write_bytes(b"x" * (i+1))
        self.storage_scan()
        self.apply_tags(list(range(8)), ["saved"])
        self.storage_scan(background=True)
        self.finish_background()
        view = self.engine.background
        self.assertTrue(view.watch.handle)
        (self.root / "0.txt").rename(self.root / "new.txt")
        (self.root / "1.txt").unlink()
        for _ in range(60):
            if self.call("metadata_step").get("refresh"):
                break
            time.sleep(0.05)
        else:
            self.fail("No Windows change event")
        with patch("core.tag_identity._sample", wraps=tag_identity._sample) as read, \
             patch("core.metadata._replace", wraps=metadata._replace) as save:
            self.storage_scan(background=True, live=True)
            self.finish_background()
            self.assertEqual(len(self.engine.rows), 7)
            self.assertTrue(all(row["tags"] == ["saved"] for row in self.engine.rows))
            self.assertLessEqual(read.call_count, 1)
            self.assertEqual(save.call_count, 1)
            for _ in range(8):
                self.assertFalse(self.engine.background.changed())
        self.assertFalse(view.watch.handle)

    def test_background_metadata_journal_and_incomplete_scan_block_cleanup(self):
        file = self.root / "a"
        file.write_bytes(b"tagged")
        self.storage_scan()
        self.apply_tags([0], ["tag"])
        file.unlink()
        sidecar = self.root / metadata.FILENAME
        raw = sidecar.read_bytes()
        with patch.object(self.engine.journal, "pending", return_value=True):
            self.storage_scan(background=True)
            self.finish_background()
        self.assertEqual(sidecar.read_bytes(), raw)
        def incomplete(*args, **kwargs):
            kwargs["on_error"]("read error")
            return []
        with patch("desktop_engine.scan_folder", side_effect=incomplete):
            self.storage_scan(background=True)
            self.finish_background()
        self.assertEqual(sidecar.read_bytes(), raw)

    def test_background_metadata_interrupted_ordinary_rename_can_resume_or_undo(self):
        for goal in ["after", "before"]:
            with self.subTest(goal=goal), TemporaryDirectory(dir=self.root) as tmp:
                folder = Path(tmp)
                source = folder / "photo [name].bin"
                source.write_bytes(b"file")
                self.storage_scan(path=tmp)
                self.apply_tags([0], ["metadata"])
                self.storage_scan(path=tmp)
                plan = self.call("review", mode="rename", ids=[0], name="new.bin")
                with patch("core.file_ops.safe_rename", side_effect=SystemExit), self.assertRaises(SystemExit):
                    self.call("commit", plan_id=plan["plan_id"], checked=[0])
                self.assertTrue(self.storage_scan(path=tmp, background=True)["pending_migration"])
                self.finish_background()
                check = self.call("review_migration")
                self.assertEqual(check["direction"], "rename")
                self.assertEqual(check["rows"][0]["tags"], ["metadata"])
                self.assertFalse(check["blocked"])
                self.call("resolve_migration", plan_id=check["plan_id"], goal=goal)
                self.assertEqual(self.storage_scan(path=tmp)["tags"], ["metadata"])
                self.assertEqual(source.exists(), goal=="before")
                self.assertFalse(self.engine.journal.pending())

    def test_recovery_rename_and_reuse_of_old_path_is_selective(self):
        source = self.root / "Снимок.jpg"
        source.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["Семья", "сохранить"])
        sidecar = self.root / metadata.FILENAME
        raw = sidecar.read_bytes()
        saved = json.loads(raw)
        self.assertEqual(saved["version"], 2)
        self.assertIsInstance(saved["items"][source.name]["identity"]["fileId"], str)
        moved = source.rename(self.root / "Снимок у моря 2026.jpg")
        source.write_bytes(b"replaced")
        stamp = moved.stat().st_mtime_ns
        os.utime(source, ns=(stamp, stamp))
        scan = self.storage_scan()
        self.assertEqual(scan["tags"], [])
        self.assertEqual(scan["metadata_check"]["issues"], 1)
        old = next(r["id"] for r in scan["rows"] if r["name"] == source.name)
        with self.assertRaises(metadata.UnverifiedEntry):
            self.call("draft", op="add", ids=[old], tag="test")
        with self.assertRaises(metadata.UnverifiedEntry):
            self.apply_tags([old], ["новый"])
        for mode in ("to_names", "to_metadata"):
            self.assertIn("error", self.call("review", mode=mode, ids=[old])["rows"][0])
        report = self.call("check_metadata")
        row = report["rows"][0]
        self.assertEqual(row["status"], "replaced")
        self.assertEqual(row["matches"], [0])
        self.assertEqual(report["candidates"][0]["name"], moved.name)
        plan = self.prepare_repair(report, dict(row=0, action="bind", target=0))
        self.assertEqual(sidecar.read_bytes(), raw)
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        result = {r["name"]: r["tags"] for r in self.scan()["rows"]}
        self.assertEqual(result[source.name], [])
        self.assertCountEqual(result[moved.name], ["Семья", "сохранить"])
        self.assertEqual(moved.read_bytes(), b"original")
        self.assertEqual(source.read_bytes(), b"replaced")

    def test_external_move_between_folders_leaves_metadata_at_source(self):
        destination = self.root / "Новая папка"
        destination.mkdir()
        source = self.root / "report.pdf"
        source.write_bytes(b"report")
        self.storage_scan()
        self.apply_tags([0], ["work"])
        book = self.root / metadata.FILENAME
        original = book.read_bytes()
        moved = source.rename(destination / source.name)
        scan = self.storage_scan(recursive=True, refresh=True)
        self.assertEqual([(row["path"], row["tags"]) for row in scan["rows"]], [(str(moved), [])])
        self.assertEqual(scan["tags"], [])
        missing = self.call("check_metadata")["rows"][0]
        self.assertEqual((missing["status"], missing["tags"]), ("missing", ["work"]))
        self.assertEqual(book.read_bytes(), original)
        self.assertFalse((destination / metadata.FILENAME).exists())

    def test_recovery_last_file_missing_preview_and_return(self):
        path = self.root / "gone.txt"
        path.write_text("original")
        self.storage_scan()
        self.apply_tags([0], ["saved"])
        other = path.rename(self.root.parent / path.name)
        sidecar = self.root / metadata.FILENAME
        raw = sidecar.read_bytes()
        scan = self.storage_scan(folders=True, recursive=True)
        self.assertFalse(scan["rows"])
        self.assertEqual(scan["metadata_check"]["issues"], 1)
        report = self.call("check_metadata")
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["rows"][0]["status"], "missing")
        plan = self.prepare_repair(report, dict(row=0, action="forget"))
        other.rename(path)
        with self.assertRaises(FileChangedError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(sidecar.read_bytes(), raw)
        path.unlink()
        self.scan()
        plan = self.prepare_repair(self.call("check_metadata"), dict(row=0, action="forget"))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse(sidecar.exists())

    def test_recovery_ambiguous_duplicates_and_partial_confirmation(self):
        for name in ("one.bin", "two.bin"):
            (self.root / name).write_bytes(b"duplicate")
        self.storage_scan()
        self.apply_tags([0, 1], ["archive"])
        for name in ("one.bin", "two.bin"):
            (self.root / name).unlink()
        for name in ("first.any", "second.any"):
            (self.root / name).write_bytes(b"duplicate")
        self.assertEqual(self.scan()["tags"], [])
        report = self.call("check_metadata")
        for row in report["rows"]:
            self.assertEqual(row["matches"], [0, 1])
            self.assertEqual(row["reason"], "sample")
        with self.assertRaises(ValueError):
            self.prepare_repair(report, dict(row=0, action="bind", target=1), dict(row=1, action="bind", target=1))
        with self.assertRaises(ValueError):
            self.prepare_repair(report, dict(row=0, action="bind", target=-1))
        plan = self.prepare_repair(report, dict(row=0, action="bind", target=1), dict(row=1, action="forget"))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan()["metadata_check"]["issues"], 1)
        self.assertEqual(self.call("check_metadata")["rows"][0]["name"], "two.bin")
        self.assertEqual([r["name"] for r in self.scan()["rows"] if r["tags"]], ["second.any"])

    def test_recovery_detects_target_and_sidecar_changes_after_preview(self):
        path = self.root / "one.txt"
        path.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["saved"])
        target = path.rename(self.root / "two.txt")
        sidecar = self.root / metadata.FILENAME
        raw = sidecar.read_bytes()
        self.scan()
        choice = dict(row=0, action="bind", target=0)
        plan = self.prepare_repair(self.call("check_metadata"), choice)
        stamp = target.stat().st_mtime_ns
        target.write_bytes(b"replaced")
        os.utime(target, ns=(stamp, stamp))
        with self.assertRaises(FileChangedError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(sidecar.read_bytes(), raw)
        plan = self.prepare_repair(self.call("check_metadata"), choice)
        external = raw.replace(b"saved", b"other")
        with sidecar.open("r+b") as stream:
            stream.write(external)
        with self.assertRaises(FileChangedError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(sidecar.read_bytes(), external)

    def test_recovery_legacy_entries_only_upgrade_by_choice(self):
        for name in ("first", "second"):
            (self.root / name).touch()
        sidecar = self.root / metadata.FILENAME
        raw = json.dumps(dict(version=1, items={name:dict(kind="file", tags=[name])
                                                for name in ("first", "second")})).encode()
        sidecar.write_bytes(raw)
        self.assertCountEqual(self.storage_scan()["tags"], ["first", "second"])
        report = self.call("check_metadata")
        self.assertEqual([r["status"] for r in report["rows"]], ["legacy", "legacy"])
        plan = self.prepare_repair(report, dict(row=0, action="keep"))
        self.assertEqual(sidecar.read_bytes(), raw)
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        saved = json.loads(sidecar.read_bytes())
        self.assertEqual(saved["version"], 2)
        self.assertIsInstance(saved["items"]["first"]["identity"], dict)
        self.assertIsNone(saved["items"]["second"]["identity"])
        self.assertEqual(self.scan()["metadata_check"]["portable"], 1)

    def test_recovery_anchors_portable_copy_and_preserves_original(self):
        file = self.root / "photo.bin"
        file.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["blue"])
        before = (self.root / metadata.FILENAME).read_bytes()
        copy = shutil.copytree(self.root, self.root.parent / "copy")
        self.assertEqual(self.scan(root=copy)["tags"], ["blue"])
        report = self.call("check_metadata")
        self.assertEqual(report["rows"][0]["status"], "copy")
        self.assertEqual((copy / metadata.FILENAME).read_bytes(), before)
        plan = self.prepare_repair(report, dict(row=0, action="keep"))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan(root=copy)["metadata_check"]["portable"], 0)
        self.assertEqual((self.root / metadata.FILENAME).read_bytes(), before)
        replacement = copy / "other"
        replacement.write_bytes(b"replaced")
        os.replace(replacement, copy / file.name)
        self.assertEqual(self.scan(root=copy)["tags"], [])
        plan = self.prepare_repair(self.call("check_metadata"), dict(row=0, action="keep"))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan(root=copy)["tags"], ["blue"])

    def test_recovery_folder_changed_contents_then_replaced_by_file(self):
        folder = self.root / "Pack"
        folder.mkdir()
        self.storage_scan(folders=True)
        self.apply_tags([0], ["folder"])
        (folder / "nested").touch()
        self.assertEqual(self.scan(folders=True)["tags"], ["folder"])
        moved = folder.rename(self.root / "New folder with long name")
        folder.touch()
        self.assertEqual(self.scan()["tags"], [])
        report = self.call("check_metadata")
        self.assertEqual(report["rows"][0]["status"], "kind")
        self.assertEqual([c["name"] for c in report["candidates"]], [moved.name])
        with self.assertRaises(ValueError):
            self.prepare_repair(report, dict(row=0, action="keep"))
        plan = self.prepare_repair(report, dict(row=0, action="bind", target=0))
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan(folders=True)["tags"], ["folder"])
        self.assertTrue((moved / "nested").exists())

    def test_recovery_unsafe_or_incomplete_scan_never_removes_entries(self):
        file = self.root / "item"
        file.touch()
        self.storage_scan()
        self.apply_tags([0], ["blue"])
        before = (self.root / metadata.FILENAME).read_bytes()
        with patch("core.recovery.os.scandir", side_effect=PermissionError("no access")):
            with self.assertRaises(PermissionError):
                self.call("check_metadata")
        # Deny the actual identity check, including the attributes-only path.
        with patch("core.tag_identity.ensure_current_regular_file", side_effect=PermissionError("no access")):
            report = self.call("check_metadata")
            self.assertEqual(report["rows"][0]["status"], "unavailable")
            with self.assertRaises(ValueError):
                self.prepare_repair(report, dict(row=0, action="forget"))
            self.storage_scan(background=True)
            parts = [self.call("metadata_step") for _ in range(3)]
            self.assertTrue(any(part["warnings"] for part in parts))
            self.assertEqual(parts[-1]["metadata_check"]["unavailable"], 1)
        self.assertEqual((self.root / metadata.FILENAME).read_bytes(), before)

    def test_recovery_no_scan_samples_for_unrelated_files(self):
        file = self.root / "test"
        file.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["saved"])
        (self.root / "unrelated").write_bytes(b"x" * 1024)
        from core import tag_identity
        with patch("core.tag_identity._sample", wraps=tag_identity._sample) as read:
            self.scan()
            self.assertTrue(all(call.args[0] == file for call in read.call_args_list))
            if tag_identity.stable_ids(self.root):
                read.assert_not_called()
        file.write_bytes(b"edited")
        if tag_identity.stable_ids(self.root):
            self.assertEqual(self.scan()["tags"], ["saved"])
        else:
            self.assertEqual(self.scan()["metadata_check"]["issues"], 1)

    def test_recovery_windows_extensions_and_readonly_files(self):
        paths = [self.root / ("item" + suffix) for suffix in (".exe", ".bat", ".cmd", ".bin")]
        for path in paths:
            path.write_bytes(b"ordinary test data")
            path.chmod(0o444)
            self.addCleanup(path.chmod, 0o666)
        self.storage_scan()
        self.apply_tags(list(range(len(paths))), ["read only"])
        self.assertTrue(all(r["tags"] == ["read only"] for r in self.scan()["rows"]))
        self.assertFalse(self.call("check_metadata")["rows"])

    def test_recovery_large_file_uses_bounded_samples(self):
        path = self.root / "clip.any"
        data = os.urandom(1024 * 1024)
        path.write_bytes(data)
        self.storage_scan()
        self.apply_tags([0], ["video"])
        saved = json.loads((self.root / metadata.FILENAME).read_bytes())["items"][path.name]
        middle = (len(data) - 16384) // 2
        sample = data[:16384] + data[middle:middle + 16384] + data[-16384:]
        self.assertEqual(saved["identity"]["sample"], hashlib.sha256(sample).hexdigest())
        moved = path.rename(self.root / "renamed.clip")
        report = self.call("check_metadata")
        from core import tag_identity
        reason = "id" if tag_identity.stable_ids(self.root) else "sample"
        self.assertEqual(report["rows"][0]["reason"], reason)
        self.assertEqual(report["candidates"][0]["name"], moved.name)

    def test_recovery_same_size_same_timestamp_exfat_rewrite_and_stale_match(self):
        file = self.root / "old.dat"
        file.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["work"])
        stamp = file.stat().st_mtime_ns
        with patch("core.tag_identity.stable_ids", return_value=False):
            file.write_bytes(b"replaced")
            os.utime(file, ns=(stamp, stamp))
            self.assertEqual(self.scan()["tags"], [])
            copy = self.root / "copy.dat"
            copy.write_bytes(b"original")
            report = self.call("check_metadata")
            self.assertEqual(report["rows"][0]["reason"], "sample")
            stamp = copy.stat().st_mtime_ns
            copy.write_bytes(b"replaced")
            os.utime(copy, ns=(stamp, stamp))
            with self.assertRaises(FileChangedError):
                self.prepare_repair(report, dict(row=0, action="bind", target=0))

    def test_recovery_corrupt_v2_is_never_rewritten(self):
        path = self.root / "bad"
        path.touch()
        self.storage_scan()
        self.apply_tags([0], ["tag"])
        sidecar = self.root / metadata.FILENAME
        original = sidecar.read_bytes()
        for key, value in (("sample", "123"), ("fileId", []), ("size", True), ("other", "field")):
            data = json.loads(original)
            data["items"]["bad"]["identity"][key] = value
            raw = json.dumps(data).encode()
            with sidecar.open("r+b") as stream:
                stream.write(raw)
                stream.truncate()
            self.assertTrue(self.scan()["warnings"])
            with self.assertRaises(FileOperationError):
                self.call("check_metadata")
            with self.assertRaises(FileOperationError):
                self.apply_tags([0], ["new"])
            self.assertEqual(sidecar.read_bytes(), raw)

    def test_recovery_excludes_occupied_targets_and_failed_write_can_retry(self):
        file = self.root / "one"
        file.touch()
        (self.root / "other").touch()
        self.storage_scan()
        self.apply_tags([0, 1], ["tag"])
        file.rename(self.root / "new")
        sidecar = self.root / metadata.FILENAME
        old = sidecar.read_bytes()
        self.scan()
        report = self.call("check_metadata")
        self.assertEqual([r["name"] for r in report["candidates"]], ["new"])
        plan = self.prepare_repair(report, dict(row=0, action="bind", target=0))
        with patch("core.metadata.os.replace", side_effect=PermissionError("locked")):
            with self.assertRaises(FileOperationError):
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(sidecar.read_bytes(), old)
        self.assertEqual(list(self.root.glob(metadata.FILENAME + ".*")), [])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual([r["tags"] for r in self.scan()["rows"]], [["tag"], ["tag"]])

    def test_recovery_drafts_and_expired_checks_cannot_rebind(self):
        file = self.root / "old"
        file.touch()
        self.storage_scan()
        self.apply_tags([0], ["saved"])
        file.rename(self.root / "new")
        self.scan()
        report = self.call("check_metadata")
        self.call("draft", op="add", ids=[0], tag="draft")
        with self.assertRaisesRegex(ValueError, "pending"):
            self.call("check_metadata")
        self.call("draft", op="discard")
        with self.assertRaisesRegex(ValueError, "expired"):
            self.prepare_repair(report, dict(row=0, action="bind", target=0))
        plan = self.prepare_repair(self.call("check_metadata"), dict(row=0, action="bind", target=0))
        self.scan()
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])

    def test_metadata_files_and_folders_are_separate_from_names_and_portable(self):
        archive = self.root / "Пейзаж [имя].zip"
        archive.write_bytes(b"original")
        stamp = archive.stat().st_mtime_ns
        folder = self.root / "Art.v2"
        folder.mkdir()
        (folder / "child.png").touch()
        book = self.root / metadata.FILENAME
        self.assertEqual(self.storage_scan()["tags"], [])
        self.assertFalse(book.exists())
        plan = self.apply_tags([0], ["🌲", "фото", "Фото"])
        self.assertEqual(plan["operation"], "metadata")
        self.assertEqual(plan["rows"][0]["name"], archive.name)
        self.assertEqual(archive.read_bytes(), b"original")
        self.assertEqual(archive.stat().st_mtime_ns, stamp)
        if os.name == "nt":
            self.assertTrue(book.stat().st_file_attributes & 2)
        self.assertEqual(self.scan(folders=True)["tags"], [])
        self.apply_tags([0], ["folder"])
        self.assertEqual(self.scan(folders=True)["tags"], ["folder"])
        self.assertEqual(self.scan()["tags"], ["Фото", "фото", "🌲"])
        self.assertEqual(self.storage_scan(False)["tags"], ["имя"])
        self.assertEqual(self.storage_scan(True, recursive=True)["tags"], ["Фото", "фото", "🌲"])
        self.assertEqual(len(self.engine.rows), 2)
        self.scan()
        self.apply_tags([0], remove=["фото", "🌲"])
        copy = shutil.copytree(self.root, self.root.with_name("copy"))
        self.assertEqual(self.scan(root=copy)["tags"], ["Фото"])
        self.assertEqual(self.scan(root=copy, folders=True)["tags"], ["folder"])
        self.assertEqual(self.storage_scan(False, recursive=True)["tags"], ["имя"])
        self.assertEqual(len(self.engine.rows), 2)

    def test_switch_storage_keeps_selected_files_and_both_tag_sets_read_only(self):
        sub = self.root / "Каталог [старое]"
        sub.mkdir()
        first = self.root / "Отчёт [имя].pdf"
        other = sub / first.name
        first.write_bytes(b"report")
        other.write_bytes(b"second")
        raw = json.dumps({"version": 1, "items": {
            first.name: {"kind": "file", "tags": ["личное"]},
            sub.name: {"kind": "folder", "tags": ["папка"]},
        }}, indent=4, ensure_ascii=False).encode()
        (self.root / metadata.FILENAME).write_bytes(raw)
        self.storage_scan(path=str(sub))
        self.apply_tags([0], ["архив"])

        def snapshot():
            return {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*") if p.is_file()}

        before = snapshot()
        for folders in (False, True):
            scan = self.storage_scan(False, recursive=True, folders=folders)
            self.assertEqual(scan["tags"], ["старое"] if folders else ["имя"])
            for enabled in (True, False):
                ids = [row["id"] for row in scan["rows"]]
                staged = self.storage_scan(enabled, recursive=True, folders=folders, scan_id=61, retain=ids)
                self.assertEqual(len(staged["retained"]), len(ids))
                for old, new in staged["retained"].items():
                    self.assertEqual(scan["rows"][old]["path"], staged["rows"][new]["path"])
                self.assertNotEqual(self.engine.metadata, enabled)
                self.call("finish_scan", scan_id=61, accept=True)
                if enabled:
                    self.assertCountEqual(staged["tags"], ["папка"] if folders else ["личное", "архив"])
                else:
                    self.assertEqual(staged["tags"], ["старое"] if folders else ["имя"])
                self.assertEqual(snapshot(), before)
                self.assertFalse(self.engine.journal.path.exists())
                scan = staged

    def test_switch_storage_drops_changed_missing_and_stale_selections(self):
        for name in ("one", "two", "three", "four"):
            (self.root / name).write_bytes(b"original")
        scan = self.scan()
        ids = {r["name"]: r["id"] for r in scan["rows"]}
        (self.root / "two").unlink()
        (self.root / "three").write_bytes(b"changed size")
        (self.root / "new").touch()
        retain = [ids[k] for k in ("one", "two", "three")]
        switched = self.storage_scan(retain=retain)
        self.assertEqual(list(switched["retained"]), [ids["one"]])
        self.assertEqual(switched["rows"][switched["retained"][ids["one"]]]["name"], "one")
        stale = self.engine.dispatch("scan", dict(path=str(self.root), folders=False, recursive=False,
                                     metadata=False, refresh=False, retain=retain, revision=scan["revision"]))
        self.assertEqual(stale["retained"], {})
        self.assertFalse((self.root / metadata.FILENAME).exists())
        self.assertFalse(self.engine.journal.path.exists())

    def test_metadata_mode_switch_is_transactional_and_draft_cannot_change_storage(self):
        original = self.root / "one [name].jpg"
        original.touch()
        self.scan()
        staged = self.storage_scan(scan_id=71)
        self.assertEqual(staged["tags"], [])
        self.call("finish_scan", scan_id=71, accept=False)
        self.assertFalse(self.engine.metadata)
        self.storage_scan(scan_id=72)
        self.call("finish_scan", scan_id=72, accept=True)
        self.assertTrue(self.engine.metadata)
        draft = self.call("draft", op="add", ids=[0], tag="new")
        self.assertIsNone(draft["files"][0]["name"])
        with self.assertRaisesRegex(ValueError, "pending"):
            self.storage_scan(False)
        self.call("draft", op="undo")
        self.call("draft", op="redo")
        plan = self.call("review", mode="draft")
        self.assertEqual(plan["rows"][0]["after"], ["new"])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan()["tags"], ["new"])
        self.assertTrue(original.exists())
        self.call("draft", op="add", ids=[0], tag="extra")
        self.call("draft", op="undo")
        self.storage_scan(False)
        self.assertFalse(self.engine.draft.can_redo)

    def test_migration_merges_tags_preserves_conflicts_and_round_trips(self):
        src = self.root / "Фото [red][Лето].jpg"
        src.write_bytes(b"photo")
        original = self.root / "Фото.jpg"
        original.write_bytes(b"other")
        scan = self.storage_scan()
        selected = next(r["id"] for r in scan["rows"] if r["name"] == src.name)
        self.apply_tags([selected], ["red", "blue"])
        self.storage_scan(False)
        plan = self.call("review", mode="to_metadata", ids=[0, 1])
        self.assertEqual(len(plan["rows"]), 1)
        row = plan["rows"][0]
        self.assertEqual(row["name"], "Фото (2).jpg")
        self.assertEqual(row["after"], ["blue", "red", "Лето"])
        self.assertTrue(src.exists())
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse(src.exists())
        self.assertEqual(original.read_bytes(), b"other")
        self.assertEqual(self.scan()["tags"], [])
        self.assertEqual(self.storage_scan()["tags"], row["after"])
        self.engine.front = True
        plan = self.call("review", mode="to_names", ids=[0, 1])
        self.assertEqual(plan["rows"][0]["name"], "[blue][red][Лето] Фото (2).jpg")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual((self.root / plan["rows"][0]["name"]).read_bytes(), b"photo")
        self.assertFalse((self.root / metadata.FILENAME).exists())
        self.assertEqual(self.storage_scan(False)["tags"], row["after"])

    def test_folder_migration_and_manual_rename_keep_child_metadata(self):
        folder = self.root / "Pack.v1 [set]"
        folder.mkdir()
        (folder / "child.bin").touch()
        self.storage_scan(recursive=True)
        self.apply_tags([0], ["inside"])
        self.scan(folders=True)
        plan = self.call("review", mode="to_metadata", ids=[0])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan(folders=True)["tags"], ["set"])
        plan = self.call("review", mode="rename", ids=[0], name="Renamed")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan(folders=True)["tags"], ["set"])
        self.assertEqual(self.scan(recursive=True)["tags"], ["inside"])
        self.assertTrue((self.root / "Renamed" / "child.bin").exists())

    def test_metadata_follows_filename_edit_and_is_removed_after_delete(self):
        (self.root / "file.dat").touch()
        self.storage_scan()
        self.apply_tags([0], ["saved"])
        self.storage_scan(False)
        self.apply_tags([0], ["name"])
        self.assertEqual(self.storage_scan()["tags"], ["saved"])
        self.assertTrue((self.root / "file [name].dat").exists())
        plan = self.call("prepare_delete", ids=[0])
        with patch("desktop_engine.safe_delete", side_effect=lambda path, _: path.unlink()):
            self.call("delete", delete_id=plan["delete_id"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_metadata_refuses_corrupt_unknown_and_reserved_storage(self):
        (self.root / "file.txt").touch()
        book = self.root / metadata.FILENAME
        for raw in (b"{bad", b'{"version":3,"items":{}}', b'{"version":1,"items":{},"items":{}}'):
            book.write_bytes(raw)
            rows = self.storage_scan()
            self.assertTrue(rows["warnings"])
            self.assertEqual(len(rows["rows"]), 1)
            with self.assertRaises(OSError):
                self.apply_tags([0], ["test"])
            self.assertEqual(book.read_bytes(), raw)
            book.unlink()
        self.storage_scan(False)
        with self.assertRaisesRegex(ValueError, "reserved"):
            self.call("review", mode="rename", name=metadata.FILENAME.upper(), ids=[0])

    def test_metadata_diagnostics_separate_corruption_versions_and_read_access(self):
        (self.root / "sample.pdf").touch()
        book = self.root / metadata.FILENAME
        cases = [(b"{bad", "Invalid tag file", "резервной копии"),
                 (b"\xff", "Invalid tag file", "резервной копии"),
                 (b'{"version":2,"items":[]}', "Invalid tag file", "резервной копии"),
                 (b'{"version":7,"newField":true}', "Unsupported tag file version 7", "Версия 7")]
        for raw, english, russian in cases:
            book.write_bytes(raw)
            for lang, hint in (("en", english), ("ru", russian)):
                set_language(lang)
                scan = self.storage_scan()
                self.assertEqual(len(scan["warnings"]), 1)
                self.assertIn(hint, scan["warnings"][0])
                self.assertIn(str(book), scan["warnings"][0])
                self.assertEqual(scan["tags"], [])
                with self.assertRaises(FileOperationError):
                    self.apply_tags([0], ["new"])
                self.assertEqual(book.read_bytes(), raw)

        raw = b'{"version":1,"items":{"sample.pdf":{"kind":"file","tags":["saved"]}}}'
        book.write_bytes(raw)
        with patch("core.metadata._read_bytes", side_effect=PermissionError("denied")):
            scan = self.storage_scan()
            self.assertIn("права на чтение", scan["warnings"][0])
            self.assertIn("F5", scan["warnings"][0])
            self.assertNotIn("JSON", scan["warnings"][0])
            with self.assertRaises(FileOperationError):
                self.apply_tags([0], ["new"])
        self.assertEqual(self.storage_scan(refresh=True)["tags"], ["saved"])
        self.assertEqual(book.read_bytes(), raw)

    def test_metadata_write_errors_keep_draft_and_original_and_allow_retry(self):
        (self.root / "file.bin").touch()
        self.storage_scan()
        self.apply_tags([0], ["old"])
        self.scan()
        self.call("draft", op="add", ids=[0], tag="new")
        plan = self.call("review", mode="draft")
        book = self.root / metadata.FILENAME
        original = book.read_bytes()
        set_language("ru")
        for failure, en, ru in ((PermissionError(), "write access", "права на запись"),
                                (OSError(errno.EROFS, "readonly"), "read-only", "защиту"),
                                (OSError(errno.ENOSPC, "full"), "Free up", "Освободите"),
                                (OSError(errno.EBUSY, "busy"), "locked", "занят")):
            with patch("core.metadata.os.replace", side_effect=failure), self.assertRaises(BatchRenameError) as error:
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
            self.assertIn(en, str(error.exception))
            message = translate_detail(error.exception)
            self.assertIn(ru, message)
            self.assertIn(str(book), message)
            self.assertNotIn(".tmp", message)
            self.assertEqual(book.read_bytes(), original)
            self.assertEqual(self.engine.pending()["total"], 1)
            self.assertCountEqual([p.name for p in self.root.iterdir()], ["file.bin", metadata.FILENAME])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertCountEqual(self.scan()["tags"], ["old", "new"])

    def test_metadata_active_lock_blocks_new_sidecar_without_removing_lock(self):
        (self.root / "sample").touch()
        self.storage_scan()
        lock = self.root / (metadata.FILENAME + ".lock")
        lock.write_bytes(b"other writer")
        with self.assertRaisesRegex(BatchRenameError, "locked"):
            self.apply_tags([0], ["new"])
        self.assertEqual(lock.read_bytes(), b"other writer")
        self.assertFalse((self.root / metadata.FILENAME).exists())

    def test_metadata_partial_failure_explains_write_and_rollback_errors(self):
        for name in ("first", "second"):
            folder = self.root / name
            folder.mkdir()
            (folder / "test.bin").touch()
            (folder / metadata.FILENAME).write_bytes(b'{"version":1,"items":{}}')
        self.storage_scan(recursive=True)
        plan = self.call("review", mode="tags", ids=[0, 1], add=["new"], remove=[])
        real_replace = os.replace
        calls = 0

        def fail_later(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError(errno.ENOSPC, "full")
            if calls == 3:
                raise PermissionError("denied")
            real_replace(source, target)

        set_language("ru")
        with patch("core.metadata.os.replace", side_effect=fail_later):
            result = self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        message = result["rollback_error"]
        for hint in ("Освободите", "Не удалось восстановить", "права на запись", "first", "second"):
            self.assertIn(hint, message)

    @unittest.skipUnless(os.name == "nt", "Windows read-only file attribute")
    def test_metadata_readonly_sidecar_reports_real_write_failure(self):
        (self.root / "file.txt").touch()
        self.storage_scan()
        self.apply_tags([0], ["old"])
        book = self.root / metadata.FILENAME
        original = book.read_bytes()
        book.chmod(stat.S_IREAD)
        try:
            self.assertEqual(self.scan()["tags"], ["old"])
            with self.assertRaisesRegex(BatchRenameError, "read-only"):
                self.apply_tags([0], ["new"])
            self.assertEqual(book.read_bytes(), original)
        finally:
            book.chmod(stat.S_IWRITE | stat.S_IREAD)
        self.apply_tags([0], ["new"])
        self.assertCountEqual(self.scan()["tags"], ["old", "new"])

    def test_metadata_external_edit_blocks_stale_review_and_draft(self):
        (self.root / "one.txt").touch()
        self.storage_scan()
        self.apply_tags([0], ["green"])
        self.scan()
        self.call("draft", op="add", ids=[0], tag="second")
        plan = self.call("review", mode="draft")
        book = self.root / metadata.FILENAME
        with book.open("r+b") as external:
            raw = external.read()
            external.seek(0)
            external.write(raw.replace(b"green", b"other"))
        with self.assertRaisesRegex(BatchRenameError, "Tags changed"):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan()["stale_drafts"], [str(self.root / "one.txt")])
        self.assertIn("error", self.call("review", mode="draft")["rows"][0])
        self.assertEqual(self.scan()["tags"], ["other"])

    def test_metadata_batch_rollback_and_checked_subset(self):
        for name in ("first", "second"):
            folder = self.root / name
            folder.mkdir()
            (folder / "file.zip").touch()
        self.storage_scan(recursive=True)
        self.call("draft", op="add", ids=[0, 1], tag="archive")
        plan = self.call("review", mode="draft")
        original_replace = os.replace
        def fail_second(source, target):
            if Path(target).parent == Path(plan["rows"][1]["path"]).parent:
                raise PermissionError("blocked")
            original_replace(source, target)
        with patch("core.metadata.os.replace", side_effect=fail_second), self.assertRaises(BatchRenameError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.assertFalse(list(self.root.rglob(".tagexplorer*")))
        result = self.call("commit", plan_id=plan["plan_id"], checked=[1])
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(list(self.root.rglob(metadata.FILENAME))), 1)
        self.assertEqual(self.scan(recursive=True)["tags"], ["archive"])

    def test_migration_rolls_back_on_failure_in_either_direction(self):
        path = self.root / "original [one].bin"
        path.touch()
        self.scan()
        plan = self.call("review", mode="to_metadata", ids=[0])
        book = self.root / metadata.FILENAME
        with patch("desktop_engine.execute_rename_plan", side_effect=BatchRenameError("busy")):
            with self.assertRaises(BatchRenameError):
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertTrue(path.exists())
        self.assertFalse(book.exists())
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.storage_scan()
        plan = self.call("review", mode="to_names", ids=[0])
        with patch("core.metadata._replace", side_effect=PermissionError("locked")):
            with self.assertRaises(BatchRenameError):
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse(path.exists())
        self.assertTrue((self.root / "original.bin").exists())
        self.assertEqual(self.scan()["tags"], ["one"])
        self.assertEqual(self.call("check_metadata")["rows"], [])
        retry = self.call("review", mode="to_names", ids=[0])
        self.call("commit", plan_id=retry["plan_id"], checked=[0])
        self.assertTrue(path.exists())
        self.assertFalse(book.exists())

    def test_migration_keeps_tags_if_rename_and_rollback_both_fail(self):
        for name in ("one [tag].dat", "two [tag].dat"):
            (self.root / name).touch()
        self.scan()
        plan = self.call("review", mode="to_metadata", ids=[0, 1])
        first = self.engine.plan[0]

        def only_first(op):
            if op.source == first.source:
                return safe_rename(op)
            raise FileOperationError("blocked")

        with patch("core.file_ops.safe_rename", side_effect=only_first):
            result = self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.assertIn("blocked", result["rollback_error"])
        self.assertTrue(first.target.exists())
        self.assertEqual(self.scan()["tags"], ["tag"])
        migrated = [row["name"] for row in self.storage_scan()["rows"] if row["tags"]]
        self.assertEqual(migrated, [first.target.name])
        self.assertTrue(self.scan()["pending_migration"])
        review = self.call("review_migration")
        self.assertFalse(review["blocked"], review["rows"])
        self.call("resolve_migration", plan_id=review["plan_id"], goal="after")
        updated = self.scan()
        self.assertFalse(updated["pending_migration"])
        self.assertTrue(all(row["tags"] == ["tag"] for row in updated["rows"]))

    def test_migration_journal_survives_restart_in_other_mode_and_only_includes_checked_rows(self):
        for name in ("one [old].bin", "two [other].bin"):
            (self.root / name).write_bytes(b"test")
        scan = self.storage_scan()
        index = next(row["id"] for row in scan["rows"] if row["name"].startswith("one"))
        self.apply_tags([index], ["saved"])
        self.scan()
        plan = self.call("review", mode="to_metadata", ids=[0, 1])
        chosen = next(i for i, row in enumerate(plan["rows"]) if row["name"] == "one.bin")
        with patch("desktop_engine.execute_rename_plan", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.call("commit", plan_id=plan["plan_id"], checked=[chosen])
        self.engine.cache.close()
        self.engine = Session()
        self.addCleanup(self.engine.cache.close)
        self.addCleanup(self.engine.cancel_update)
        elsewhere = self.root.parent / "other"
        elsewhere.mkdir()
        self.assertTrue(self.scan(root=elsewhere)["pending_migration"])
        review = self.call("review_migration")
        self.assertEqual(len(review["rows"]), 1)
        self.assertEqual(review["rows"][0]["tags"], ["old", "saved"])
        self.assertEqual(review["rows"][0]["status"], "partial")
        self.assertFalse(review["blocked"])
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("resolve_migration", plan_id=review["plan_id"] + 1, goal="before")
        self.call("resolve_migration", plan_id=review["plan_id"], goal="after")
        self.assertFalse(self.scan()["pending_migration"])
        self.assertTrue((self.root / "two [other].bin").exists())
        self.assertEqual(self.storage_scan()["tags"], ["old", "saved"])
        self.assertIsNone(self.call("review_migration"))

    def test_migration_journal_rolls_back_metadata_only_move(self):
        file = self.root / "notes [one].txt"
        file.write_bytes(b"untouched")
        self.storage_scan()
        self.apply_tags([0], ["one"])
        book = self.root / metadata.FILENAME
        before = book.read_bytes()
        self.scan()
        plan = self.call("review", mode="to_names", ids=[0])
        with patch("core.migration.Store.finish", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse(book.exists())
        self.assertTrue(self.scan()["pending_migration"])
        review = self.call("review_migration")
        self.assertEqual(review["rows"][0]["status"], "done")
        self.call("resolve_migration", plan_id=review["plan_id"], goal="before")
        self.assertEqual(file.read_bytes(), b"untouched")
        self.assertEqual(book.read_bytes(), before)
        self.assertFalse(self.scan()["pending_migration"])

    def test_migration_journal_restores_v2_after_names_and_tag_file_were_written(self):
        path = self.root / "collection.bin"
        path.write_bytes(b"original")
        self.storage_scan()
        self.apply_tags([0], ["Season", "winter"])
        self.scan()
        plan = self.call("review", mode="to_names", ids=[0])
        with patch("core.migration.Store.finish", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertFalse(path.exists())
        self.assertFalse((self.root / metadata.FILENAME).exists())
        self.scan()
        report = self.call("review_migration")
        self.assertEqual(report["direction"], "to_names")
        result = self.call("resolve_migration", plan_id=report["plan_id"], goal="before")
        self.assertNotIn("rollback_error", result)
        self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(self.scan()["tags"], ["Season", "winter"])
        self.assertEqual(self.call("check_metadata")["rows"], [])

    def test_migration_journal_rejects_stale_confirmation_and_protects_affected_folder(self):
        file = self.root / "item [blue].txt"
        file.write_bytes(b"original")
        self.scan()
        plan = self.call("review", mode="to_metadata", ids=[0])
        with patch("desktop_engine.execute_rename_plan", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.scan()
        with self.assertRaisesRegex(FileOperationError, "interrupted"):
            self.apply_tags([0], ["unrelated"])
        deletion = self.call("prepare_delete", ids=[0])
        with self.assertRaisesRegex(FileOperationError, "interrupted"):
            self.call("delete", delete_id=deletion["delete_id"])
        review = self.call("review_migration")
        occupied = self.root / "item.txt"
        occupied.write_bytes(b"outside")
        result = self.call("resolve_migration", plan_id=review["plan_id"], goal="after")
        self.assertIn("rollback_error", result)
        self.assertEqual(file.read_bytes(), b"original")
        self.assertEqual(occupied.read_bytes(), b"outside")
        self.assertTrue(self.scan()["pending_migration"])
        self.assertTrue(self.call("review_migration")["blocked"])
        occupied.unlink()
        review = self.call("review_migration")
        self.call("resolve_migration", plan_id=review["plan_id"], goal="before")
        self.assertEqual(list(self.root.iterdir()), [file])
        self.assertFalse(self.scan()["pending_migration"])

    def test_migration_preview_blocks_unsafe_names_and_keeps_valid_rows(self):
        (self.root / "one [inner [nested] outer].txt").touch()
        (self.root / "two [valid].txt").touch()
        self.scan()
        plan = self.call("review", mode="to_metadata", ids=[0, 1])
        bad = next(i for i, row in enumerate(plan["rows"]) if "error" in row)
        with self.assertRaisesRegex(ValueError, "Invalid plan"):
            self.call("commit", plan_id=plan["plan_id"], checked=[bad])
        self.call("commit", plan_id=plan["plan_id"], checked=[1 - bad])
        self.assertEqual(self.scan()["tags"], ["nested"])
        self.assertEqual(self.storage_scan()["tags"], ["valid"])

    def test_to_names_merges_both_sets_and_handles_exact_duplicates(self):
        (self.root / "notes [one].txt").touch()
        self.storage_scan()
        self.apply_tags([0], ["one", "two"])
        self.scan()
        plan = self.call("review", mode="to_names", ids=[0])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        combined = self.root / "notes [one][two].txt"
        self.assertTrue(combined.exists())
        self.assertEqual(self.scan()["tags"], [])
        self.apply_tags([0], ["one"])
        self.scan()
        plan = self.call("review", mode="to_names", ids=[0])
        with patch("desktop_engine.execute_rename_plan", side_effect=AssertionError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(list(self.root.iterdir()), [combined])

    @unittest.skipUnless(os.name == "nt", "Windows filename comparison")
    def test_distinct_windows_names_survive_selection_draft_and_commit(self):
        names = ["\u0130.txt", "i\u0307.txt"]
        for i, name in enumerate(names):
            (self.root / name).write_bytes(bytes([i]))
        rows = self.scan()["rows"]
        self.assertEqual({r["name"] for r in rows}, set(names))
        ids = [r["id"] for r in rows]
        deletion = self.call("prepare_delete", ids=ids)
        self.assertEqual({Path(p).name for p in deletion["paths"]}, set(names))
        plan = self.call("review", mode="tags", ids=ids, add=["x"], remove=[])
        self.assertEqual(len(plan["rows"]), 2)
        self.call("draft", op="add", ids=ids, tag="x")
        self.assertEqual(len(self.call("draft", op="discard")["files"]), 0)
        self.call("draft", op="add", ids=ids, tag="x")
        plan = self.call("review", mode="draft")
        self.assertEqual({row["name"] for row in plan["rows"]}, {n[:-4] + " [x].txt" for n in names})
        remaining = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual([f["path"] for f in remaining["files"]], [plan["rows"][1]["path"]])
        self.assertEqual(self.call("draft", op="undo")["files"], [])
        for i, row in enumerate(plan["rows"]):
            actual = self.root / (row["name"] if i == 0 else Path(row["path"]).name)
            self.assertEqual(actual.read_bytes(), bytes([names.index(Path(row["path"]).name)]))

    def test_settings_reports_write_error_and_can_retry(self):
        blocked = self.root / "blocked"
        blocked.write_text("not a directory")
        args = dict(theme="light", language="ru", front=True)
        with patch("desktop_engine.QSettings", return_value=QSettings(
                str(blocked / "test.ini"), QSettings.Format.IniFormat)):
            result = self.call("settings", **args)
        self.assertIn("Не удалось сохранить", result["settings_warning"])
        self.assertTrue(self.engine.front)
        self.assertNotIn("settings_warning", self.call("settings", **args))
        saved = QSettings(self.engine.settings.fileName(), QSettings.Format.IniFormat)
        self.assertEqual(saved.value("appearance/language"), "ru")
        self.assertEqual(saved.value("appearance/theme"), "light")
        self.assertTrue(saved.value("tags/front", type=bool))

    def test_broken_cached_thumbnail_is_rebuilt_from_original(self):
        path = self.root / "test.png"
        image = QImage(48, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("blue"))
        self.assertTrue(image.save(str(path)))
        self.scan()
        key = path.resolve().as_posix()
        cache = self.engine.cache
        expected = self.call("preview", id=0, size="tile")["url"]
        original = cache.get_thumbnail(key)
        self.assertTrue(original)
        conn = cache._conn()
        for blob in (original[:24], b"x" * len(original)):
            conn.execute("UPDATE thumbnails SET thumbnail=? WHERE path=?", (blob, key))
            conn.commit()
            if len(blob) != len(original):
                self.assertIsNone(cache.get_thumbnail(key))
            self.assertEqual(self.call("preview", id=0, size="tile")["url"], expected)
            self.assertEqual(cache.get_thumbnail(key), original)

    def test_unpaired_bracket_does_not_trap_an_appended_tag(self):
        path = self.root / "file [raw.txt"
        path.write_bytes(b"original")
        self.scan()
        plan = self.call("review", mode="tags", ids=[0], add=["ok", "two"], remove=[])
        self.assertEqual(plan["rows"][0]["name"], "file [raw [ok][two].txt")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan()["tags"], ["ok", "two"])
        undo = self.call("review", mode="tags", ids=[0], add=[], remove=["ok", "two"])
        self.call("commit", plan_id=undo["plan_id"], checked=[0])
        self.assertEqual(path.read_bytes(), b"original")

    @unittest.skipUnless(os.name == "nt", "Windows case-only rename")
    def test_case_only_rename_uses_a_short_sibling_in_a_deep_folder(self):
        folder = self.root / ("d" * (225 - len(str(self.root)) - 1))
        folder.mkdir()
        (folder / "Test.txt").write_bytes(b"test")
        self.scan(root=folder)
        plan = self.call("review", mode="rename", ids=[0], name="test.txt")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual([p.name for p in folder.iterdir()], ["test.txt"])
        self.assertEqual((folder / "test.txt").read_bytes(), b"test")

    def test_worker_accepts_startup_retry_after_cache_lock(self):
        requests = io.TextIOWrapper(io.BytesIO(b'{"action":"startup"}\n' * 2))
        replies = io.TextIOWrapper(io.BytesIO())
        with requests, replies, patch("desktop_engine.QCoreApplication"), \
             patch("desktop_engine.sys.stdin", requests), patch("desktop_engine.sys.stdout", replies), \
             patch("desktop_engine.places", return_value=[]), patch("desktop_engine.load_theme_name", return_value="dark"), \
             patch("desktop_engine.Session", side_effect=[CacheDatabaseError("cache locked"), self.engine]):
            serve()
            replies.seek(0)
            failed, retried = map(json.loads, replies)
            self.assertIn("locked", failed["error"])
            self.assertTrue(retried["ok"]["version"])

    def test_tag_only_stem_with_spaces_preserves_image_extension(self):
        paths = [self.root / name for name in ("[red] [sky].png", "[red][sky].png")]
        for path in paths:
            path.write_bytes(b"image")
        self.scan()
        plan = self.call("review", mode="tags", ids=[0, 1], add=["work"], remove=[])
        self.assertEqual({r["name"] for r in plan["rows"]},
                         {"untitled [red][sky][work].png", "untitled [red][sky][work] (2).png"})
        self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.assertEqual([r["kind"] for r in self.scan()["rows"]], ["image", "image"])

    def test_edit_preserves_nested_text_and_does_not_create_an_outer_tag(self):
        path = self.root / "sheet [chapter [old] final].txt"
        path.write_text("content")
        self.assertEqual(self.scan()["tags"], ["old"])
        plan = self.call("review", mode="tags", ids=[0], add=["work"], remove=[])
        self.assertEqual(plan["rows"][0]["name"], "sheet [chapter [old] final] [work].txt")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.scan()["tags"], ["old", "work"])
        with self.assertRaisesRegex(ValueError, "nested"):
            self.call("review", mode="tags", ids=[0], add=[], remove=["old"])
        self.call("draft", op="add", ids=[0], tag="extra")
        self.assertEqual(self.call("review", mode="draft")["rows"][0]["name"],
                         "sheet [chapter [old] final] [extra][work].txt")

    def test_first_draft_in_another_folder_returns_saved_symbol(self):
        (self.root / "file [alpha].txt").touch()
        self.scan()
        self.call("icon", tag="alpha", symbol="star")
        other = self.root / "other"
        other.mkdir()
        (other / "plain.txt").touch()
        self.assertEqual(self.scan(root=other)["icons"], {})
        pending = self.call("draft", op="add", ids=[0], tag="alpha")
        self.assertEqual(pending["icons"], {"alpha": "star"})

    def test_failed_rollback_retires_selection_and_reports_unrestored_paths(self):
        (self.root / "one.txt").touch()
        revision = self.scan()["revision"]
        plan = self.call("review", mode="rename", ids=[0], name="next.txt")
        error = BatchRenameError("write failed", rollback_errors=["could not restore one.txt"])
        with patch("desktop_engine.execute_rename_plan", side_effect=error):
            result = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertIn("could not restore one.txt", result["rollback_error"])
        self.assertGreater(result["revision"], revision)
        self.assertEqual(self.engine.rows, [])

    def test_same_tick_overwrite_refreshes_tile_and_invalidates_draft(self):
        path = self.root / "photo.bmp"
        def write(color):
            image = QImage(40, 40, QImage.Format.Format_RGB32)
            image.fill(QColor(color))
            self.assertTrue(image.save(str(path), "BMP"))
            os.utime(path, (1700000000, 1700000000))

        with patch("core.cache.coarse_timestamp", return_value=True), \
             patch("core.file_ops.coarse_timestamp", return_value=True):
            write("red")
            self.scan()
            tile = self.call("preview", id=0, size="tile")
            self.call("draft", op="add", ids=[0], tag="red")
            plan = self.call("review", mode="draft")
            write("blue")
            with self.assertRaises(BatchRenameError):
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
            self.assertEqual(self.scan()["stale_drafts"], [str(path)])
            self.assertNotEqual(self.call("preview", id=0, size="tile"), tile)
            self.assertIn("error", self.call("review", mode="draft")["rows"][0])

    def test_preview_and_cache(self):
        image = self.root / "photo [Лето].webp"
        image.write_bytes((Path(__file__).parents[1] / "web/vendor/glasskit/mountain-lake.webp").read_bytes())
        scan = self.scan()
        self.assertEqual(scan["tags"], ["Лето"])
        self.assertNotIn("inode", scan["rows"][0])
        first = self.call("preview", id=0, size="tile")
        self.assertTrue(first["url"].startswith("data:image/jpeg;base64,"))
        with patch("desktop_engine.read_limited_image", side_effect=AssertionError):
            self.assertEqual(self.call("preview", id=0, size="tile"), first)
        image.write_bytes(b"changed")
        with self.assertRaises(OSError):
            self.call("preview", id=0, size="tile")

    def test_transparent_artwork_keeps_alpha_in_new_and_cached_tiles(self):
        for color in ("black", "white"):
            image = QImage(160, 160, QImage.Format.Format_ARGB32)
            background = QColor(color)
            background.setAlpha(0)
            image.fill(background)
            painter = QPainter(image)
            painter.fillRect(QRect(40, 40, 80, 80), QColor(color))
            painter.end()
            self.assertTrue(image.save(str(self.root / f"{color}.png")))
        for row in self.scan()["rows"]:
            for size in ("preview", "tile"):
                result = self.call("preview", id=row["id"], size=size)
                prefix, encoded = result["url"].split(",", 1)
                self.assertEqual(prefix, "data:image/png;base64")
                decoded = QImage.fromData(base64.b64decode(encoded))
                self.assertEqual(decoded.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(decoded.pixelColor(80, 80), QColor(Path(row["name"]).stem))
            with patch("desktop_engine.read_limited_image", side_effect=AssertionError):
                self.assertEqual(self.call("preview", id=row["id"], size="tile"), result)

    def test_blank_brackets_survive_batch_tagging(self):
        for name in ("check [ ] invoice.txt", "list [ ] [old].txt"):
            (self.root / name).write_bytes(b"test")
        rows = self.scan()["rows"]
        self.assertEqual(sorted(row["tags"] for row in rows), [[], ["old"]])
        plan = self.call("review", mode="tags", ids=[0, 1], add=["work"], remove=[])
        self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        for name in ("check [ ] invoice [work].txt", "list [ ] [old][work].txt"):
            self.assertEqual((self.root / name).read_bytes(), b"test")

    def test_collision_then_edit_keeps_one_separator_and_original_internal_spaces(self):
        for tag in ("x", "y"):
            (self.root / f"same  base [{tag}].txt").touch()
        self.scan()
        plan = self.call("review", mode="tags", ids=[0, 1], add=["work"], remove=["x", "y"])
        self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        rows = self.scan()["rows"]
        numbered = next(row for row in rows if "(2)" in row["name"])
        plan = self.call("review", mode="tags", ids=[numbered["id"]], add=["extra"], remove=[])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertTrue((self.root / "same  base (2) [extra][work].txt").is_file())

    def test_review_is_not_a_rename_and_identity_is_rechecked_on_commit(self):
        original = self.root / "a [x].txt"
        original.touch()
        old = self.scan()
        self.scan()
        with self.assertRaises(ValueError):
            self.engine.dispatch("delete", dict(revision=old["revision"], ids=[0]))
        with self.assertRaises(FilenameValidationError):
            self.call("review", mode="rename", ids=[0], name="../other")
        plan = self.call("review", mode="tags", ids=[0], add=["z"], remove=["x"])
        self.assertTrue(original.exists())
        original.write_text("do not rename")
        with self.assertRaises(BatchRenameError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertTrue(original.exists())

    def test_confirmation_must_match_the_exact_review_even_on_the_same_scan(self):
        original = self.root / "a.txt"
        original.touch()
        self.scan()
        first = self.call("review", mode="rename", ids=[0], name="First.txt")
        second = self.call("review", mode="rename", ids=[0], name="Second.txt")
        self.assertNotEqual(first["plan_id"], second["plan_id"])
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("commit", plan_id=first["plan_id"], checked=[0])
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("commit", checked=[0])
        self.assertEqual(list(self.root.iterdir()), [original])
        self.call("commit", plan_id=second["plan_id"], checked=[0])
        self.assertEqual(list(self.root.iterdir()), [self.root / "Second.txt"])

    def test_folder_mode_conflicts_and_nested_rename(self):
        folder = self.root / "A"
        folder.mkdir()
        (folder / "inside [x].txt").touch()
        (folder / "B").mkdir()
        (self.root / "A [work]").mkdir()
        rows = self.scan(folders=True, recursive=True)["rows"]
        ids = [r["id"] for r in rows if not r["tags"]]
        self.assertEqual(len(ids), 2)
        plan = self.call("review", mode="tags", ids=ids, add=["work"], remove=[])
        with self.assertRaises(BatchRenameError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.assertTrue(folder.is_dir())
        chosen = next(i for i, row in enumerate(plan["rows"]) if row["path"] == str(folder))
        self.assertEqual(plan["rows"][chosen]["name"], "A [work] (2)")
        self.call("commit", plan_id=plan["plan_id"], checked=[chosen])
        self.assertTrue((self.root / "A [work] (2)" / "inside [x].txt").exists())

    def test_folder_rename_relocates_nested_draft_and_undo_only_on_success(self):
        parent = self.root / "Parent"
        sub = parent / "sub"
        sub.mkdir(parents=True)
        original = sub / "file.txt"
        original.touch()
        self.scan(recursive=True)
        for tag in ("work", "extra"):
            self.call("draft", op="add", ids=[0], tag=tag)
        identity = self.engine.draft.files[original].identity
        self.scan(folders=True)
        plan = self.call("review", mode="rename", ids=[0], name="Other")
        with patch("desktop_engine.execute_rename_plan", side_effect=BatchRenameError("rollback")):
            with self.assertRaises(BatchRenameError):
                self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertIn(original, self.engine.draft.files)
        result = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        moved = self.root / "Other" / "sub" / "file.txt"
        self.assertEqual(result["folder_moves"], [dict(source=str(parent), target=str(self.root / "Other"))])
        self.assertEqual(result["files"][0]["path"], str(moved))
        self.assertIs(self.engine.draft.files[moved].identity, identity)
        self.call("draft", op="undo")
        plan = self.call("review", mode="draft")
        self.assertEqual(plan["rows"], [dict(path=str(moved), name="file [work].txt")])
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertTrue(moved.with_name("file [work].txt").is_file())

    def test_folder_tags_move_only_checked_drafts_and_preserve_group_undo(self):
        for name in ("A", "B"):
            (self.root / name).mkdir()
            (self.root / name / "file.txt").touch()
        self.scan(recursive=True)
        self.call("draft", op="add", ids=[0, 1], tag="new")
        self.scan(folders=True)
        plan = self.call("review", mode="tags", ids=[0, 1], add=["work"], remove=[])
        chosen = next(i for i, row in enumerate(plan["rows"]) if row["path"] == str(self.root / "A"))
        result = self.call("commit", plan_id=plan["plan_id"], checked=[chosen])
        self.assertEqual(result["folder_moves"], [
            dict(source=str(self.root / "A"), target=str(self.root / "A [work]")),
        ])
        self.assertEqual({Path(f["path"]) for f in result["files"]},
                         {self.root / "A [work]" / "file.txt", self.root / "B" / "file.txt"})
        self.assertFalse(self.call("draft", op="undo")["files"])

    def test_draft_survives_navigation_undo_partial_confirmation(self):
        (self.root / "one.txt").touch()
        sub = self.root / "second"
        sub.mkdir()
        (sub / "two.txt").touch()
        self.scan()
        self.call("draft", op="add", ids=[0], tag="v1.2")
        self.scan(root=sub)
        self.call("draft", op="add", ids=[0], tag="work")
        self.call("draft", op="add", ids=[0], tag="extra")
        self.call("draft", op="undo")
        plan = self.call("review", mode="draft")
        self.assertEqual([op["name"] for op in plan["rows"]], ["one [v1.2].txt", "two [work].txt"])
        pending = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(len(pending["files"]), 1)
        self.assertTrue((self.root / "one [v1.2].txt").exists())
        self.assertTrue((sub / "two.txt").exists())

    def test_toggle_mixed_tags_delta_and_redo_keep_saved_tags(self):
        (self.root / "one [work].txt").touch()
        (self.root / "two.txt").touch()
        self.scan()
        toggle = dict(op="toggle", ids=[0, 1], tag="work", delta=True)
        first = self.call("draft", **toggle)
        self.assertEqual(first["affected"], 1)
        self.assertNotIn("files", first)
        self.assertEqual(first["delta"][0]["name"], "two [work].txt")
        second = self.call("draft", **toggle)
        self.assertTrue(second["removed"])
        self.assertEqual(second["total"], 0)
        self.assertTrue(second["can_undo"])
        self.assertEqual(second["delta"][0]["tags"], [])
        self.assertEqual(self.call("draft", op="undo")["files"], first["delta"])
        self.assertEqual(self.call("draft", op="redo")["total"], 0)
        self.call("draft", op="undo")
        self.call("draft", op="add", ids=[0], tag="another")
        self.assertFalse(self.call("draft", op="redo")["can_redo"])
        plan = self.call("review", mode="draft")
        self.assertEqual({r["name"] for r in plan["rows"]}, {"two [work].txt", "one [another][work].txt"})

    def test_remove_one_addition_and_drop_review_rows_by_plan(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.root / name).touch()
        self.scan()
        self.call("draft", op="add", ids=[0, 1, 2], tag="one")
        self.call("draft", op="add", ids=[0, 1], tag="two")
        state = self.call("draft", op="remove", ids=[0], tag="one", delta=True)
        self.assertEqual(state["total"], 3)
        self.assertEqual([row["tags"] for row in state["delta"]], [["two"]])
        plan = self.call("review", mode="draft")
        drop = dict(op="drop", plan_id=plan["plan_id"], ids=[1, 2])
        with self.assertRaises(ValueError):
            self.call("draft", op="drop", plan_id=plan["plan_id"], ids=[-1])
        self.assertEqual(len(self.call("draft", **drop)["files"]), 1)
        with self.assertRaises(ValueError):
            self.call("draft", **drop)
        with self.assertRaises(ValueError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        self.assertEqual(self.call("draft", op="undo")["total"], 3)
        self.assertEqual(self.call("draft", op="redo")["total"], 1)
        cleared = self.call("draft", op="discard")
        self.assertFalse(cleared["can_redo"] or cleared["can_undo"])

    def test_redo_after_partial_apply_and_tag_lifetime(self):
        for name in ("a.txt", "b.txt"):
            (self.root / name).touch()
        self.scan()
        self.call("draft", op="add", ids=[0, 1], tag="work")
        self.call("draft", op="add", ids=[0, 1], tag="typo")
        self.assertEqual(self.call("draft", op="undo")["tags"], ["work"])
        plan = self.call("review", mode="draft")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        restored = self.call("draft", op="redo")["files"]
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]["path"], plan["rows"][1]["path"])
        self.assertEqual(restored[0]["tags"], ["typo", "work"])
        self.assertEqual(self.call("draft", op="discard")["tags"], ["work"])

    def test_redo_refuses_replacement_and_follows_renamed_parent(self):
        sub = self.root / "sub"
        sub.mkdir()
        (sub / "file.txt").touch()
        self.scan(root=sub)
        self.call("draft", op="add", ids=[0], tag="work")
        self.call("draft", op="undo")
        self.scan(folders=True)
        plan = self.call("review", mode="rename", ids=[0], name="new")
        self.call("commit", plan_id=plan["plan_id"], checked=[0])
        path = self.root / "new" / "file.txt"
        self.assertEqual(self.call("draft", op="redo")["files"][0]["path"], str(path))
        self.call("draft", op="undo")
        path.write_bytes(b"replacement")
        with self.assertRaises(FileChangedError):
            self.call("draft", op="redo")
        self.assertFalse(self.engine.draft.files)
        self.scan(root=path.parent)
        self.call("draft", op="add", ids=[0], tag="new")
        self.assertEqual(self.call("draft", op="undo")["tags"], [])

    def test_cancelled_scan_preserves_last_revision(self):
        (self.root / "file.txt").touch()
        revision = self.scan()["revision"]
        result = self.engine.scan(dict(path=str(self.root), recursive=True, refresh=True, folders=False), lambda: True)
        self.assertIsNone(result)
        self.assertEqual(self.engine.revision, revision)
        self.assertEqual(self.engine.row(0)["filename"], "file.txt")

    def test_scan_keeps_live_rows_until_matching_acceptance(self):
        (self.root / "old.txt").touch()
        (self.root / "folder").mkdir()
        revision = self.scan()["revision"]
        args = dict(path=str(self.root), folders=True, recursive=True, refresh=False)
        staged = self.call("scan", scan_id=1, **args)
        self.assertEqual(staged["revision"], revision + 1)
        self.assertEqual(staged["rows"][0]["name"], "folder")
        self.assertEqual(self.engine.row(0)["filename"], "old.txt")
        self.call("finish_scan", scan_id=1, accept=False)
        self.assertEqual(self.engine.revision, revision)
        self.assertFalse(self.engine.folders)
        self.call("scan", scan_id=2, **args)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("finish_scan", scan_id=1, accept=True)
        self.call("finish_scan", scan_id=2, accept=True)
        self.assertTrue(self.engine.folders)
        self.assertEqual(self.engine.revision, revision + 1)
        self.assertEqual(self.engine.row(0)["filename"], "folder")
        with self.assertRaisesRegex(ValueError, "expired"):
            self.call("finish_scan", scan_id=2, accept=True)

    def test_unavailable_history_path_preserves_live_view(self):
        revision = self.scan()["revision"]
        result = self.call("scan", scan_id=3, path=str(self.root / "gone"),
                           folders=False, recursive=False, refresh=False)
        self.assertTrue(result["unavailable"])
        self.assertEqual(self.engine.revision, revision)

    def test_delete_checks_entire_snapshot_from_before_confirmation(self):
        for name in ("a.txt", "b.txt"):
            (self.root / name).write_bytes(b"ORIGINAL")
        path = self.root / "b.txt"
        os.utime(path, (1700000000, 1700000000))
        self.scan()
        with patch("core.file_ops.coarse_timestamp", return_value=True), patch("desktop_engine.safe_delete") as move:
            plan = self.call("prepare_delete", ids=[0, 1])
            self.assertEqual(plan["paths"], [str(self.root / n) for n in ("a.txt", "b.txt")])
            path.write_bytes(b"REPLACED")
            os.utime(path, (1700000000, 1700000000))
            with self.assertRaises(FileChangedError):
                self.call("delete", delete_id=plan["delete_id"])
            with self.assertRaisesRegex(ValueError, "expired"):
                self.call("delete", delete_id=plan["delete_id"])
            move.assert_not_called()

    def test_delete_requires_specific_single_use_confirmation(self):
        for name in ("a.txt", "b.txt"):
            (self.root / name).touch()
        self.scan()
        first = self.call("prepare_delete", ids=[0])
        second = self.call("prepare_delete", ids=[1])
        with patch("desktop_engine.safe_delete") as move:
            with self.assertRaisesRegex(ValueError, "expired"):
                self.call("delete", delete_id=first["delete_id"])
            self.call("delete", delete_id=second["delete_id"])
            self.assertEqual([c.args[0].name for c in move.call_args_list], ["b.txt"])
            self.scan()
            third = self.call("prepare_delete", ids=[0])
            self.scan()
            with self.assertRaisesRegex(ValueError, "expired"):
                self.call("delete", delete_id=third["delete_id"])

    def test_delete_checks_bytes_between_large_file_samples(self):
        path = self.root / "large.bin"
        path.write_bytes(bytes(2 * 1024 * 1024))
        os.utime(path, (1700000000, 1700000000))
        self.scan()
        with patch("core.file_ops.coarse_timestamp", return_value=True), \
             patch("core.file_ops._delete_to_recycle_bin_windows") as move:
            plan = self.call("prepare_delete", ids=[0])
            with path.open("r+b") as stream:
                stream.seek(512 * 1024)
                stream.write(b"changed")
            os.utime(path, (1700000000, 1700000000))
            with self.assertRaises(FileChangedError):
                self.call("delete", delete_id=plan["delete_id"])
            move.assert_not_called()
            self.assertTrue(path.exists())

    def test_case_change_does_not_revert_tag_on_commit_or_rescan(self):
        file = self.root / "item [old].txt"
        file.touch()
        self.scan()
        self.call("draft", op="add", tag="work", ids=[0])
        plan = self.call("review", mode="draft")
        new = file.rename(self.root / "item [OLD].txt")
        with self.assertRaises(BatchRenameError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0])
        current = self.scan()
        self.assertEqual(current["tags"], ["OLD"])
        if os.name == "nt":
            self.assertEqual(current["stale_drafts"], [str(new)])
            with self.assertRaises(FileChangedError):
                self.call("draft", op="add", tag="extra", ids=[0])
        self.assertIn("error", self.call("review", mode="draft")["rows"][0])
        self.call("draft", op="undo")
        self.call("draft", op="add", tag="work", ids=[0])
        self.assertEqual(self.call("review", mode="draft")["rows"][0]["name"], "item [OLD][work].txt")

    def test_draft_and_open_plan_keep_verified_identity_after_rollback(self):
        for name in ("one.txt", "two.txt"):
            (self.root / name).touch()
        self.scan()
        self.call("draft", op="add", tag="holiday", ids=[0, 1])
        plan = self.call("review", mode="draft")
        first, second = self.engine.plan
        moved = replace(first.expected, inode=200)
        restored = replace(first.expected, inode=300)
        with patch("core.file_ops.safe_rename", side_effect=[moved, FileOperationError("locked"), restored]):
            with self.assertRaisesRegex(BatchRenameError, "restored"):
                self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.assertIs(self.engine.draft.files[first.source].identity, restored)
        self.assertIs(self.engine.plan[0].expected, restored)
        self.assertEqual(self.engine.row(0)["inode"], 300)
        self.assertIs(self.engine.draft.files[second.source].identity, second.expected)
        self.assertFalse(self.call("draft", op="undo")["files"])

    def test_cancel_after_rename_or_delete_never_restores_pre_write_rows(self):
        (self.root / "before.txt").touch()
        old = self.scan()["revision"]
        plan = self.call("review", mode="rename", ids=[0], name="after.txt")
        result = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        for action in ("rename", "delete"):
            with self.subTest(action=action):
                if action == "delete":
                    with patch("desktop_engine.safe_delete", side_effect=lambda path, _: path.unlink()):
                        confirmation = self.call("prepare_delete", ids=[0])
                        result = self.call("delete", delete_id=confirmation["delete_id"])
                self.assertIsNone(self.engine.scan(dict(path=str(self.root), recursive=False,
                                                        refresh=False, folders=False), lambda: True))
                self.assertGreater(result["revision"], old)
                self.assertEqual(result["revision"], self.engine.revision)
                self.assertEqual(self.engine.rows, [])
                with self.assertRaisesRegex(ValueError, "expired"):
                    self.engine.dispatch("delete", dict(revision=old, ids=[0]))
                fresh = self.scan()
                old = fresh["revision"]
                expected = ["after.txt"] if action == "rename" else []
                self.assertEqual([r["name"] for r in fresh["rows"]], expected)

    def test_missing_draft_file_does_not_block_other_rows(self):
        for name in ("a.txt", "b.txt"):
            (self.root / name).touch()
        self.scan()
        self.call("draft", op="add", ids=[0, 1], tag="tag")
        (self.root / "a.txt").unlink()
        plan = self.call("review", mode="draft")
        self.assertIn("error", plan["rows"][0])
        with self.assertRaises(ValueError):
            self.call("commit", plan_id=plan["plan_id"], checked=[0, 1])
        self.call("commit", plan_id=plan["plan_id"], checked=[1])
        self.assertTrue((self.root / "b [tag].txt").exists())

    def test_dropping_invalid_target_is_undoable_when_source_is_unchanged(self):
        (self.root / "a.txt").touch()
        self.scan()
        state = self.call("draft", op="add", ids=[0], tag="work")
        with patch("core.sorter.build_target_path", side_effect=FilenameValidationError("Too long")):
            plan = self.call("review", mode="draft")
        self.assertIn("error", plan["rows"][0])
        dropped = self.call("draft", op="drop", plan_id=plan["plan_id"], ids=[0])
        self.assertFalse(dropped["files"])
        self.assertEqual(self.call("draft", op="undo")["files"], state["files"])

    def test_drop_conflict_keeps_unrelated_undo_available(self):
        (self.root / "a.txt").touch()
        (self.root / "b.txt").touch()
        self.scan()
        self.call("draft", op="add", ids=[0, 1], tag="tag")
        (self.root / "a.txt").unlink()
        plan = self.call("review", mode="draft")
        bad = next(i for i, row in enumerate(plan["rows"]) if "error" in row)
        result = self.call("draft", op="drop", plan_id=plan["plan_id"], ids=[bad], delta=True)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["delta"], [dict(path=str(self.root / "a.txt"), tags=[])])
        self.assertFalse(self.call("draft", op="undo")["files"])
        self.assertEqual(self.call("draft", op="redo")["files"][0]["name"], "b [tag].txt")

    def test_scan_flags_only_replaced_drafts_and_keeps_undo(self):
        path = self.root / "one.txt"
        path.write_bytes(b"original")
        (self.root / "two.txt").touch()
        self.scan()
        self.call("draft", op="add", ids=[0, 1], tag="work")
        self.assertEqual(self.scan()["stale_drafts"], [])
        old = path.stat()
        saved = path.rename(self.root / "saved.txt")
        path.write_bytes(b"replaced")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.scan(recursive=True)["stale_drafts"], [str(path)])
        self.assertEqual(self.scan()["stale_drafts"], [str(path)])
        plan = self.call("review", mode="draft")
        self.assertIn("error", plan["rows"][0])
        self.assertEqual(plan["rows"][1]["name"], "two [work].txt")
        self.assertEqual(self.call("draft", op="undo")["files"], [])
        self.assertEqual(self.scan()["stale_drafts"], [])
        self.assertEqual(path.read_bytes(), b"replaced")
        self.assertEqual(saved.read_bytes(), b"original")

    def test_review_preserves_spaces_in_both_paths(self):
        names = ["plain abc.txt", "plain  abc.txt"]
        for name in names:
            (self.root / name).touch()
        self.scan()
        plan = self.call("review", mode="tags", ids=[0, 1], add=["work"], remove=[])
        self.assertCountEqual(plan["rows"], [
            dict(path=str(self.root / name), name=name.replace(".txt", " [work].txt")) for name in names
        ])

    def test_shell_warning_precedes_startfile_and_current_identity_is_required(self):
        target = self.root / "example.cmd"
        target.touch()
        self.scan()
        with patch("desktop_engine.os.startfile", create=True) as startfile:
            self.assertTrue(self.call("shell", id=0, reveal=False, confirmed=False))
            target.write_text("replacement")
            with self.assertRaises(OSError):
                self.call("shell", id=0, reveal=False, confirmed=True)
            startfile.assert_not_called()

    def test_shell_confirmation_cannot_follow_a_row_id_to_another_folder(self):
        (self.root / "first.cmd").touch()
        other = self.root / "other"
        other.mkdir()
        target = other / "second.cmd"
        target.touch()
        old = self.scan()["revision"]
        with patch("desktop_engine.os.startfile", create=True) as startfile:
            self.assertTrue(self.call("shell", id=0, reveal=False, confirmed=False))
            self.scan(root=other)
            with self.assertRaisesRegex(ValueError, "expired"):
                self.engine.dispatch("shell", dict(revision=old, id=0, reveal=False, confirmed=True))
            with self.assertRaisesRegex(ValueError, "expired"):
                self.call("shell", id=0, reveal=False, confirmed=True)
            startfile.assert_not_called()
            self.assertTrue(self.call("shell", id=0, reveal=False, confirmed=False))
            self.call("shell", id=0, reveal=False, confirmed=True)
            with self.assertRaisesRegex(ValueError, "expired"):
                self.call("shell", id=0, reveal=False, confirmed=True)
            startfile.assert_called_once_with(target)

    def check_release(self, data):
        with patch("desktop_engine.updater.fetch_latest_release", return_value=data):
            result = self.call("check_update")
            if result is False:
                self.engine.update_check.join(2)
                result = self.call("check_update")
            return result

    def test_update_url_only_comes_from_a_newer_release(self):
        update = Update("v900.1.2", 2**20, "a" * 64)
        data = dict(tag_name=update.tag, assets=[dict(
            name="TagExplorer.exe", browser_download_url=update.url,
            size=update.size, state="uploaded", digest="sha256:" + update.sha256,
        )])
        self.assertEqual(self.check_release(data), dict(tag=update.tag, size=update.size, notes=""))
        self.assertEqual(self.engine.update, update)
        with self.assertRaises(ValueError):
            self.call("download_update", tag=update.tag)
        with self.assertRaises(UpdateError):
            self.check_release({})
        self.assertIsNone(self.engine.update)
        self.assertIsNone(self.check_release({**data, "draft": True}))
        self.assertIsNone(self.check_release({**data, "tag_name": "v1.0.0"}))

    def staged_update(self):
        path = self.root / "TagExplorer-update-test" / "TagExplorer_new.exe"
        path.parent.mkdir()
        path.write_bytes(b"installer")
        self.engine.update = Update("v900.1.2", path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
        return path

    @patch("desktop_engine.updater.is_frozen", return_value=True)
    def test_cancel_removes_partial_before_stalled_read_returns(self, _frozen):
        stalled, resume = Event(), Event()
        body = b"X" * (2**20)
        self.engine.update = Update("v900.1.2", len(body), hashlib.sha256(body).hexdigest())

        class Response(io.BytesIO):
            headers = {}

            def read(self, size):
                if self.tell() == 131072:
                    stalled.set()
                    resume.wait(5)
                return super().read(size)

        with patch("core.updater.tempfile.tempdir", str(self.root)), \
             patch("core.updater.urllib.request.urlopen", return_value=Response(body)), \
             patch("core.updater.run_downloaded_exe_healthcheck") as check:
            self.call("download_update", tag=self.engine.update.tag)
            job = self.engine.download
            try:
                self.assertTrue(stalled.wait(3))
                self.assertEqual(self.call("update_status")["progress"], 12)
                self.assertEqual(len(list(self.root.rglob("*.part"))), 1)
                self.call("cancel_update")
                self.assertTrue(job.is_alive())
                self.assertEqual(list(self.root.iterdir()), [])
            finally:
                resume.set()
                job.join(3)
            self.assertFalse(job.is_alive())
            self.assertEqual(list(self.root.iterdir()), [])
            check.assert_not_called()

    @patch("desktop_engine.updater.is_frozen", return_value=True)
    @patch("desktop_engine.subprocess.Popen")
    def test_download_does_not_block_or_launch_and_cancel_wins_late_success(self, start, _frozen):
        path = self.staged_update()
        tag = self.engine.update.tag
        started, resume = Event(), Event()

        def download(update, progress, *, partial):
            progress(63)
            started.set()
            resume.wait(3)
            return path

        with patch("desktop_engine.updater.download_update", download):
            self.call("download_update", tag=tag)
            job = self.engine.download
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.call("update_status"), dict(ready=False, progress=63))
                self.scan()
                for action in ("download_update", "install_update", "check_update"):
                    with self.assertRaises(ValueError):
                        self.call(action, tag=tag)
                self.call("cancel_update")
            finally:
                resume.set()
                job.join(2)
            self.assertFalse(path.exists())
            with self.assertRaises(ValueError):
                self.call("install_update", tag=tag)
            start.assert_not_called()

    @patch("desktop_engine.updater.is_frozen", return_value=True)
    @patch("desktop_engine.subprocess.Popen")
    def test_install_requires_confirmation_matching_tag_and_clean_draft(self, start, _frozen):
        path = self.staged_update()
        tag = self.engine.update.tag
        with patch("desktop_engine.updater.download_update", side_effect=[UpdateError("offline"), path]):
            self.call("download_update", tag=tag)
            self.engine.download.join(2)
            with self.assertRaisesRegex(UpdateError, "offline"):
                self.call("update_status")
            self.call("download_update", tag=tag)
            self.engine.download.join(2)
        self.assertEqual(self.call("update_status"), dict(ready=True, progress=100))
        with self.assertRaises(ValueError):
            self.call("install_update", tag="v2.0.0")
        (self.root / "one.txt").touch()
        self.scan()
        self.call("draft", op="add", ids=[0], tag="work")
        with self.assertRaisesRegex(ValueError, "pending tags"):
            self.call("install_update", tag=tag)
        start.assert_not_called()
        self.call("draft", op="discard")
        self.call("install_update", tag=tag)
        self.assertEqual(start.call_args.args[0][:2], [str(path), "--apply-update"])
        self.assertEqual(Path(start.call_args.args[0][2]).name, "TagExplorer.exe")
        self.assertEqual(start.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.engine.cancel_update()
        self.assertTrue(path.exists())
        with self.assertRaises(ValueError):
            self.call("install_update", tag=tag)
        start.assert_called_once()

    @patch("desktop_engine.updater.is_frozen", return_value=True)
    @patch("desktop_engine.subprocess.Popen")
    def test_changed_or_cancelled_staged_update_is_discarded(self, start, _frozen):
        for cancel in (True, False):
            path = self.staged_update()
            tag = self.engine.update.tag
            with patch("desktop_engine.updater.download_update", return_value=path):
                self.call("download_update", tag=tag)
                self.engine.download.join(2)
            if cancel:
                self.call("cancel_update")
            else:
                path.write_bytes(b"tampered!")
                with self.assertRaisesRegex(UpdateError, "checksum"):
                    self.call("install_update", tag=tag)
            self.assertFalse(path.exists())
            self.assertIsNone(self.engine.download)
            start.assert_not_called()

    @patch("desktop_engine.updater.is_frozen", return_value=True)
    @patch("desktop_engine.subprocess.Popen", side_effect=OSError("launch failed"))
    def test_launch_failure_leaves_session_available_for_retry(self, start, _frozen):
        path = self.staged_update()
        tag = self.engine.update.tag
        with patch("desktop_engine.updater.download_update", return_value=path):
            self.call("download_update", tag=tag)
            self.engine.download.join(2)
        with self.assertRaisesRegex(UpdateError, "launch failed"):
            self.call("install_update", tag=tag)
        start.assert_called_once()
        self.assertIsNone(self.engine.download)
        self.assertFalse(path.exists())
        self.assertEqual(self.engine.update.tag, tag)
        self.assertEqual(self.scan()["rows"], [])
