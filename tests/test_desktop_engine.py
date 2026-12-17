"""Tauri worker integration against a temporary encrypted database and files."""
import hashlib
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from core.file_ops import BatchRenameError, FilenameValidationError
from core.updater import Update, UpdateError
from desktop_engine import Session
from ui.i18n import language, set_language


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
        self.addCleanup(self.engine.cache.close)
        self.addCleanup(self.engine.cancel_update)

    def scan(self, folders=False, recursive=False, root=None):
        return self.engine.dispatch("scan", dict(
            path=str(root or self.root), recursive=recursive, refresh=False, folders=folders,
        ))

    def call(self, action, **kwargs):
        return self.engine.dispatch(action, dict(revision=self.engine.revision, **kwargs))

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

    def test_cancelled_scan_preserves_last_revision(self):
        (self.root / "file.txt").touch()
        revision = self.scan()["revision"]
        result = self.engine.scan(dict(path=str(self.root), recursive=True, refresh=True, folders=False), lambda: True)
        self.assertIsNone(result)
        self.assertEqual(self.engine.revision, revision)
        self.assertEqual(self.engine.row(0)["filename"], "file.txt")

    def test_cancel_after_rename_or_delete_never_restores_pre_write_rows(self):
        (self.root / "before.txt").touch()
        old = self.scan()["revision"]
        plan = self.call("review", mode="rename", ids=[0], name="after.txt")
        result = self.call("commit", plan_id=plan["plan_id"], checked=[0])
        for action in ("rename", "delete"):
            with self.subTest(action=action):
                if action == "delete":
                    with patch("desktop_engine.safe_delete", side_effect=lambda path, _: path.unlink()):
                        result = self.call("delete", ids=[0])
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
    @patch("desktop_engine.subprocess.Popen")
    def test_download_does_not_block_or_launch_and_cancel_wins_late_success(self, start, _frozen):
        path = self.staged_update()
        tag = self.engine.update.tag
        started, resume = Event(), Event()

        def download(update, progress):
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
