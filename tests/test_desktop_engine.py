"""Tauri worker integration against a temporary encrypted database and files."""
import base64
import hashlib
import io
import json
import os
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
from core.file_ops import BatchRenameError, FileChangedError, FileOperationError, FilenameValidationError
from core.updater import Update, UpdateError
from desktop_engine import Session, serve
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
