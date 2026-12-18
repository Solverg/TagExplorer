"""Regression checks for tag editing, selection, scanning and preview refresh."""
from __future__ import annotations

from contextlib import ExitStack
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox

from core.cache import FileCache
from core.file_ops import FileIdentity, unique_path
from core.media_safety import read_limited_image
from core.scanner import FileScanner
from core.tags import build_tagged_filename
from core.updater import Update, UpdateError, download_update
from ui.file_list import FileListWidget, TagEditDialog
from ui.file_tile import FileTileWidget, THUMB_ROLE, TileModel
from ui.main_window import MainWindow, ScanWorker
from ui.updater import UpdateDialog


class FunctionalRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(TemporaryDirectory()))
        self.root = self.base / "files"
        self.root.mkdir()
        stack.enter_context(patch("core.cache._get_db_path", return_value=self.base / "cache.db"))
        stack.enter_context(patch("core.cache._restrict_path_permissions"))
        stack.enter_context(patch("ui.main_window.load_language", return_value="en"))
        stack.enter_context(patch("ui.main_window.load_theme_name", return_value="dark"))
        self.warning = stack.enter_context(patch.object(QMessageBox, "warning"))
        stack.enter_context(patch.object(QMessageBox, "information"))
        stack.enter_context(patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No))

    def test_dotted_tags_keep_real_extension_and_collision_suffix(self):
        for name in ("memo", ".env", "memo.txt", "log.2026.txt"):
            with self.subTest(name=name):
                original = self.root / name
                tagged = self.root / build_tagged_filename(original, ["v1.2"], False)
                self.assertEqual(build_tagged_filename(tagged, [], False), name)
                front = self.root / build_tagged_filename(original, ["v1.2"], True)
                self.assertEqual(build_tagged_filename(front, [], True), name)
                self.assertEqual(build_tagged_filename(tagged, ["new", "v1.2"], False),
                                 build_tagged_filename(original, ["new", "v1.2"], False))
        self.assertEqual(unique_path(self.root / "memo [v1.2]").name, "memo [v1.2] (2)")
        self.assertEqual(build_tagged_filename(self.root / "memo.log [blue]", [], False), "memo.log")
        self.assertEqual(build_tagged_filename(self.root / "[a.b].txt", [], False), "untitled.txt")

    def test_tag_round_trip_keeps_literal_spaces_around_the_stem(self):
        names = ("  leading.txt", " note.txt", "note  .txt", "photo   .png",
                 "untouched  middle.txt", "  both  .ext", ".env", "  no extension")
        for name in names:
            for front in (True, False):
                with self.subTest(name=name, front=front):
                    tagged = build_tagged_filename(self.root / name, ["one", "two"], front)
                    self.assertEqual(build_tagged_filename(self.root / tagged, [], front), name)
                    moved = build_tagged_filename(self.root / tagged, ["one"], not front)
                    self.assertEqual(build_tagged_filename(self.root / moved, [], not front), name)
        for front in (True, False):
            folder = self.root / "  Directory.v1"
            tagged = build_tagged_filename(folder, ["one"], front, is_directory=True)
            self.assertEqual(build_tagged_filename(self.root / tagged, [], front, is_directory=True), folder.name)

    def test_duplicates_do_not_add_tags_to_other_items(self):
        for view_cls in (FileListWidget, FileTileWidget):
            with self.subTest(view=view_cls.__name__), TemporaryDirectory(dir=self.root) as tmp:
                for name in ("A [x][x].txt", "B [y].txt"):
                    (Path(tmp) / name).touch()
                records = FileScanner().scan_directory(Path(tmp))
                view = view_cls()
                self.addCleanup(view.close)
                if isinstance(view, FileListWidget):
                    view.set_files(records, [])
                    view.tree.expandAll()
                    view.tree.selectAll()
                else:
                    view.set_files_batched(records, [])
                    self.app.processEvents()
                    view._sec_tagged.list_view.selectAll()

                def accept(dialog):
                    self.assertEqual(dialog.tag_states["x"], 2)
                    dialog.tag_input.setText("z")
                    dialog.add_button.click()
                    return QDialog.DialogCode.Accepted

                with patch.object(TagEditDialog, "exec", accept):
                    view._edit_tags()
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["A [x][z].txt", "B [y][z].txt"])

    def test_enter_adds_tag_and_ok_validates_pending_input(self):
        dialog = TagEditDialog("memo", {}, [])
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.tag_input.setFocus()
        QTest.keyClicks(dialog.tag_input, "first")
        QTest.keyClick(dialog.tag_input, Qt.Key.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.get_actions()[0], {"first"})
        dialog.tag_input.setText("bad[tag]")
        dialog.accept()
        self.warning.assert_called_once()
        self.assertTrue(dialog.isVisible())
        dialog.tag_input.setText("second")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.get_actions()[0], {"first", "second"})

    def test_tiles_share_selection_across_groups_and_preserve_ctrl(self):
        tiles = FileTileWidget()
        self.addCleanup(tiles.close)
        tiles.resize(740, 620)
        tiles.show()
        groups = (tiles._sec_tagged, tiles._sec_untagged)
        a, b = self.root / "A [x].txt", self.root / "B.txt"
        a.touch()
        b.touch()
        records = FileScanner().scan_directory(self.root)
        tiles.set_files_batched([r for r in records if r["tags"]], [r for r in records if not r["tags"]])
        # Each section is populated on a timer, possibly in separate event-loop turns.
        # Wait for both hit targets before delivering either mouse click.
        def ready(group):
            view = group.list_view
            index = group.model.index(0)
            rect = view.visualRect(index)
            return index.isValid() and rect.isValid() and view.indexAt(rect.center()) == index

        for _ in range(200):
            if all(ready(group) for group in groups):
                break
            QTest.qWait(10)
        self.assertTrue(all(ready(group) for group in groups), "Both tile groups must be ready")
        previews = []
        tiles.selection_changed.connect(previews.append)

        def click(group, modifiers=Qt.KeyboardModifier.NoModifier):
            view = group.list_view
            point = view.visualRect(group.model.index(0)).center()
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, modifiers, point)
            self.assertEqual(previews[-1], tiles.selected_paths())

        click(groups[0])
        click(groups[1])
        self.assertEqual(tiles.selected_paths(), [b])
        with patch("ui.file_tile.safe_delete") as delete, \
             patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            tiles._delete_files()
        self.assertEqual([call.args[0] for call in delete.call_args_list], [b])
        click(groups[0], Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(tiles.selected_paths(), [a, b])
        click(groups[0])
        self.assertEqual(tiles.selected_paths(), [a])

    def test_switching_view_and_filtering_sync_preview(self):
        with patch.object(MainWindow, "refresh_folder"), patch.object(MainWindow, "_populate_places_tree"), \
             patch.object(Path, "home", return_value=self.root):
            window = MainWindow()
        self.addCleanup(window.close)
        for filename in ("A [alpha].txt", "B.txt"):
            (self.root / filename).touch()
        window.all_records = FileScanner().scan_directory(self.root)
        window.tag_panel.set_tags(["alpha"])
        window._apply_filter()
        view = window.file_list
        view.tree.expandAll()
        view.tree.setCurrentIndex(view.model.index(0, 0, view.model.index(1, 0)))
        panel = window.preview_panel
        self.assertEqual(panel._selected_preview_path, self.root / "B.txt")
        window._set_view_mode("tiles")
        self.assertIsNone(panel._selected_preview_path)
        window._set_view_mode("list")
        self.assertEqual(panel._selected_preview_path, self.root / "B.txt")
        window.tag_panel._tag_buttons["alpha"].click()
        window._apply_filter()
        self.assertIsNone(panel._selected_preview_path)
        self.assertEqual(panel.info_label.text(), "")
        self.assertEqual(panel.image_label.text(), "Select a single file to preview")

    def test_partial_file_scan_warns_without_purging_unreadable_entries(self):
        visible = self.root / "visible.txt"
        visible.touch()
        child = self.root / "child"
        child.mkdir()
        hidden = child / "hidden.txt"
        hidden.touch()
        db = FileCache()
        self.addCleanup(db.close)
        db.update_files_batch(FileScanner().deep_scan_directory(self.root))
        original = os.scandir
        for recursive in (False, True):
            with self.subTest(recursive=recursive):
                blocked = child if recursive else self.root

                def deny(path):
                    if Path(path) == blocked:
                        raise PermissionError("synthetic refusal")
                    return original(path)

                worker = ScanWorker(5, self.root, recursive_scan=recursive, force_rescan=True)
                worker.scanner.cache_dir = self.base / "no-legacy-data"
                rows, errors, failures = [], [], []
                worker.finished_scan.connect(lambda i, key, results: rows.append(results))
                worker.folder_scan_warnings.connect(lambda i, key, msgs, count: errors.extend(msgs))
                worker.failed.connect(lambda i, key, msg: failures.append(msg))
                with patch("os.scandir", side_effect=deny):
                    worker.run()
                self.assertFalse(failures)
                self.assertEqual(len(rows), 1)
                self.assertEqual([r["filename"] for r in rows[0]], [visible.name] if recursive else [])
                self.assertEqual(len(errors), 1)
                self.assertIn("synthetic refusal", errors[0])
                self.assertIsNotNone(db.get_record(hidden if recursive else visible))

    def test_stale_thumbnail_is_invalidated_and_late_write_is_ignored(self):
        path = self.root / "sample.png"
        path.touch()
        key = path.as_posix()
        record = FileScanner().scan_directory(self.root)[0]
        # A same-size rewrite changes only the timestamp.
        changed = dict(record, modified_time_ns=record["modified_time_ns"] + 1000)
        db = FileCache()
        self.addCleanup(db.close)
        db.update_file(record)
        db.update_thumbnail(key, b"red")
        db.update_file(record)
        self.assertEqual(db.get_thumbnail(key), b"red")
        db.update_file(changed)
        self.assertIsNone(db.get_thumbnail(key))
        db.update_thumbnails_batch([(key, b"blue", FileIdentity.from_record(changed))])
        db.update_thumbnails_batch([(key, b"late", FileIdentity.from_record(record))])
        self.assertEqual(db.get_thumbnail(key), b"blue")
        db.update_file(dict(changed, size=1))
        self.assertIsNone(db.get_thumbnail(key))

        model = TileModel()
        model.set_records([record])
        model.update_thumbnail(key, QImage(2, 2, QImage.Format.Format_RGB32))
        self.assertIsNotNone(model.index(0).data(THUMB_ROLE))
        model.set_records([changed])
        self.assertIsNone(model.index(0).data(THUMB_ROLE))

    def test_small_images_keep_original_dimensions_and_large_ones_scale_down(self):
        path = self.root / "blue.png"
        image = QImage(90, 45, QImage.Format.Format_RGB32)
        image.fill(QColor("blue"))
        self.assertTrue(image.save(str(path)))
        self.assertEqual(read_limited_image(path, QSize(512, 512)).size(), image.size())
        self.assertEqual(read_limited_image(path, QSize(40, 40)).size(), QSize(40, 20))

    def test_cancel_drops_partial_download_even_without_content_length(self):
        class Response(io.BytesIO):
            headers = {}

        def cancel(percent):
            raise UpdateError("cancelled")

        with patch("core.updater.tempfile.tempdir", str(self.root)), \
             patch("core.updater.urllib.request.urlopen", return_value=Response(b"synthetic data")), \
             patch("core.updater.run_downloaded_exe_healthcheck") as healthcheck, \
             self.assertRaisesRegex(UpdateError, "cancelled"):
            download_update(Update("v1.4.2", 2**20, "a" * 64), cancel)
        healthcheck.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cancel_always_vetoes_late_download_success(self):
        for action in ("escape", "close", "button"):
            with self.subTest(action=action):
                started, resume = Event(), Event()

                def download(url, callback):
                    started.set()
                    resume.wait(3)
                    return self.base / "never-run.exe"

                parent = QMainWindow()
                self.addCleanup(parent.close)
                parent.show()
                dialog = UpdateDialog(Update("v1.4.2", 2**20, "a" * 64), parent)
                dialog.show()
                with patch("ui.updater.download_update", download), \
                     patch("ui.updater.is_frozen", return_value=True), \
                     patch("ui.updater.subprocess.Popen") as launch, \
                     patch("ui.updater.QApplication.quit") as quit_app:
                    dialog.update_button.click()
                    try:
                        self.assertTrue(started.wait(2))
                        if action == "escape":
                            QTest.keyClick(dialog, Qt.Key.Key_Escape)
                        elif action == "close":
                            dialog.close()
                        else:
                            dialog.cancel_button.click()
                    finally:
                        resume.set()
                        self.assertTrue(dialog.downloader.wait(2000))
                    self.app.processEvents()
                    self.assertFalse(dialog.isVisible())
                    self.assertTrue(parent.isVisible())
                    launch.assert_not_called()
                    quit_app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
