"""End-to-end native sorter gestures against disposable files and settings."""

import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QSettings, Qt, QTimer
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox

from core.file_ops import BatchRenameError, FileChangedError, execute_rename_plan
from core.scanner import FileScanner
from core.sorter import TagDraft
from ui.file_actions import snapshot_selection
from ui.file_list import TagEditDialog
from ui.main_window import MainWindow
from ui.sorter_dialogs import ReviewDialog, TagSearchDialog
from ui.tag_icons import SYMBOLS, TagIcons


def records_for(folder):
    return sorted(FileScanner().scan_directory(folder), key=lambda rec: rec["filename"])


def snapshot(folder):
    records = {str(Path(r["path"])): r for r in records_for(folder)}
    return snapshot_selection([Path(s) for s in records], records, False)


class DraftTest(unittest.TestCase):
    def test_duplicate_and_group_undo_only_reverse_new_additions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "A [X].txt"
            second = root / "B.txt"
            first.touch()
            second.touch()
            selected = snapshot(root)
            draft = TagDraft()
            self.assertEqual(draft.add(selected, " X "), 1)
            self.assertEqual(draft.add(selected, "X"), 0)
            self.assertEqual(draft.add(selected, "x"), 2)
            self.assertEqual(draft.name(first, True), "[X][x] A.txt")
            draft.undo()
            self.assertEqual(list(draft.files), [second])
            self.assertEqual(draft.name(second, False), "B [X].txt")
            draft.undo()
            self.assertFalse(draft.files)
            self.assertEqual(len(records_for(root)), 2)

    def test_stale_source_after_confirmation_blocks_entire_plan(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "one.txt", root / "two.txt"
            first.touch()
            second.touch()
            draft = TagDraft()
            draft.add(snapshot(root), "a")
            plan = [draft.operation(p, False) for p in draft.files]
            second.write_bytes(b"changed")
            with self.assertRaises(FileChangedError):
                draft.add(snapshot(root), "b")
            with self.assertRaises(BatchRenameError):
                execute_rename_plan(plan)
            self.assertTrue(first.exists())
            self.assertEqual(second.read_bytes(), b"changed")
            self.assertEqual(draft.name(first, False), "one [a].txt")


class SorterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(TemporaryDirectory()))
        self.root = self.base / "first"
        self.root.mkdir()
        self.settings = QSettings(str(self.base / "test.ini"), QSettings.Format.IniFormat)
        stack.enter_context(patch("ui.tag_icons.QSettings", return_value=self.settings))
        stack.enter_context(patch("ui.main_window.load_language", return_value="en"))
        stack.enter_context(patch("ui.main_window.load_theme_name", return_value="dark"))
        stack.enter_context(patch("ui.main_window.FileCache")).return_value.security_warnings = []
        stack.enter_context(patch("ui.file_tile.FileCache"))
        stack.enter_context(patch.object(MainWindow, "_populate_places_tree"))
        stack.enter_context(patch.object(Path, "home", return_value=self.root))
        self.scan = stack.enter_context(patch.object(MainWindow, "refresh_folder"))
        self.warning = stack.enter_context(patch.object(QMessageBox, "warning"))
        self.question = stack.enter_context(patch.object(QMessageBox, "question",
                                                        return_value=QMessageBox.StandardButton.Cancel))
        self.w = MainWindow()
        self.w._update_checked = True
        self.w.show()
        self.s = self.w.sorter
        self.r = self.s.ring
        self.s.toggle.click()
        (self.root / "plain.txt").touch()
        (self.root / "tags [a][b][c][d][e][f][g][h].txt").touch()
        self.load_folder(self.root)
        self.tree = self.w.file_list.tree
        self.select_plain()

    def tearDown(self):
        self.s.draft.forget(set(self.s.draft.files))
        self.w.close()
        self.w.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def load_folder(self, path):
        self.w._set_current_folder(path, update_navigation_root=True)
        self.w._on_scan_complete(self.w._scan_generation, path.resolve().as_posix(), records_for(path))
        self.w._filter_timer.stop()
        self.w._apply_filter()
        QTest.qWait(15)

    def select_plain(self):
        model = self.tree.model()
        self.index = model.index(0, 0, model.index(1, 0))
        self.tree.setCurrentIndex(self.index)
        self.tree.setFocus()

    def move(self, viewport, pos):
        event = QMouseEvent(QEvent.Type.MouseMove, pos.toPointF(), viewport.mapToGlobal(pos).toPointF(),
                            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(viewport, event)

    def begin_drag(self, view, index):
        viewport = view.viewport()
        pos = view.visualRect(index).center()
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=pos)
        self.move(viewport, pos + QPoint(self.app.startDragDistance() + 2, 0))
        self.assertTrue(self.r.isVisible())
        self.assertTrue(self.r.dragging)
        return viewport

    def turn(self, viewport, pos, amount):
        event = QWheelEvent(pos.toPointF(), viewport.mapToGlobal(pos).toPointF(), QPoint(), QPoint(0, amount),
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
        self.app.sendEvent(viewport, event)
        self.assertTrue(event.isAccepted())

    def test_change_page_cancels_hover_until_pointer_moves(self):
        vp = self.begin_drag(self.tree, self.index)
        point = self.r.mapToGlobal(self.r.slots[0].center())
        target = vp.mapFromGlobal(point)
        self.move(vp, target)
        self.assertIn("plain [a].txt", self.w.preview_panel.target_label.text())
        self.turn(vp, target, -120)
        self.assertEqual(self.r.page, 1)
        self.assertFalse(self.r.hot)
        self.assertFalse(self.w.preview_panel.target_label.isVisible())
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=target)
        self.assertFalse(self.s.draft.files)
        self.assertFalse(self.r.isVisible())
        self.begin_drag(self.tree, self.index)
        self.assertEqual(self.r.visible_tags(), ["g", "h"])
        target = vp.mapFromGlobal(self.r.mapToGlobal(self.r.slots[1].center()))
        self.move(vp, target)
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=target)
        self.assertEqual(self.s.draft.files[self.root / "plain.txt"].added, {"h"})
        self.assertTrue((self.root / "plain.txt").exists())
        self.assertIn("+ h", self.index.data())

    def test_keyboard_pages_undo_review_and_commit(self):
        QTest.keyClick(self.tree, Qt.Key.Key_T)
        self.assertTrue(self.r.isVisible())
        self.assertEqual(self.r.pages, 2)
        QTest.keyClick(self.r, Qt.Key.Key_1)
        QTest.mouseClick(self.r, Qt.MouseButton.LeftButton, pos=self.r.forward.center())
        self.assertEqual(self.r.page, 1)
        QTest.mouseClick(self.r, Qt.MouseButton.LeftButton, pos=self.r.slots[1].center())
        QTest.keyClick(self.r, Qt.Key.Key_Escape)
        self.assertEqual(self.s.draft.name(self.root / "plain.txt", False), "plain [a][h].txt")
        self.assertEqual(self.s.apply_button.text(), "Apply (1)")
        QTest.keyClick(self.tree, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.s.draft.name(self.root / "plain.txt", False), "plain [a].txt")
        self.scan.reset_mock()
        self.w.tags_at_start_action.setChecked(True)
        self.w._toggle_tags_position(True)
        with patch.object(ReviewDialog, "exec", lambda d: (d.accept(), d.result())[1]):
            self.s.review()
        self.assertTrue((self.root / "[a] plain.txt").exists())
        self.assertFalse(self.s.draft.files)
        self.scan.assert_called_once_with(force_rescan=True)

    def test_drag_preserves_multi_selection_across_tile_sections(self):
        self.w._set_view_mode("tiles")
        QTest.qWait(60)
        tagged, plain = self.w.file_tile_widget.file_views()
        a, b = tagged.model().index(0), plain.model().index(0)
        QTest.mouseClick(tagged.viewport(), Qt.MouseButton.LeftButton, pos=tagged.visualRect(a).center())
        QTest.mouseClick(plain.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                         pos=plain.visualRect(b).center())
        self.assertEqual(len(self.s.selected_paths()), 2)
        self.s.session_tags.add("0shared")
        vp = self.begin_drag(tagged, a)
        self.assertEqual(self.r.count, 2)
        target = vp.mapFromGlobal(self.r.mapToGlobal(self.r.slots[0].center()))
        self.move(vp, target)
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=target)
        self.assertEqual(len(self.s.draft.files), 2)
        self.assertEqual(len(self.s.selected_paths()), 2)
        self.s.undo()
        self.assertFalse(self.s.draft.files)

    def test_navigation_keeps_draft_and_uses_absolute_paths(self):
        self.s.open_selected()
        self.s._picked("test")
        next_dir = self.base / "second"
        next_dir.mkdir()
        (next_dir / "plain.txt").touch()
        self.load_folder(next_dir)
        self.assertFalse(self.r.isVisible())
        self.assertEqual(self.s.catalog(), ["test"])
        self.select_plain()
        self.s.open_selected()
        self.assertEqual(self.r.page, 0)
        self.s._picked("test")
        self.s.cancel()
        self.assertEqual(len(self.s.draft.files), 2)
        self.assertFalse(self.s.can_close())

        def partial(dialog):
            dialog.rows.topLevelItem(1).setCheckState(0, Qt.CheckState.Unchecked)
            dialog.accept()
            return dialog.result()

        with patch.object(ReviewDialog, "exec", partial):
            self.s.review()
        self.assertTrue((self.root / "plain [test].txt").exists())
        self.assertTrue((next_dir / "plain.txt").exists())
        self.assertEqual(len(self.s.draft.files), 1)
        self.s.undo()
        self.assertFalse(self.s.draft.files)

    def test_search_create_validate_and_keep_typing(self):
        self.s.open_selected()
        dialog = TagSearchDialog(self.w, self.s.catalog(), self.s.icons, 1)
        dialog.picked.connect(self.s._add)
        dialog.query.setText("bad[tag]")
        dialog.create.click()
        self.warning.assert_called_once()
        self.assertFalse(self.s.draft.files)
        dialog.query.setText("Tag with spaces")
        QTest.keyClick(dialog.query, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        dialog.query.setText("B")
        self.assertEqual(dialog.results.count(), 1)
        self.assertTrue(dialog.create.isEnabled())
        QTest.keyClick(dialog.query, Qt.Key.Key_Return)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(self.s.draft.name(self.root / "plain.txt", False), "plain [b][Tag with spaces].txt")
        self.assertTrue((self.root / "plain.txt").exists())

    def test_icons_are_local_case_sensitive_and_independent_from_names(self):
        icons = self.w.tag_panel.icons
        for key in SYMBOLS:
            icons.assign("a", key)
            self.assertFalse(icons.icon("a").isNull())
        icons.assign("a", "heart")
        stored = TagIcons(settings=self.settings)
        self.assertEqual(stored.symbol("a"), "heart")
        self.assertEqual(stored.symbol("A"), "")
        self.assertFalse(self.w.tag_panel._tag_buttons["a"].icon().isNull())
        dialog = TagEditDialog("File", {}, ["a"], self.w.file_list)
        self.assertFalse(dialog.tag_buttons["a"].icon().isNull())
        self.assertEqual(dialog.tag_buttons["a"].text(), "a")
        self.assertFalse(self.s.draft.files)
        icons.assign("a", "")
        self.assertTrue(self.w.tag_panel._tag_buttons["a"].icon().isNull())
        self.assertFalse(self.settings.allKeys())

    def test_first_tag_with_icon_via_modal_search_and_rescan(self):
        empty = self.base / "new"
        empty.mkdir()
        image = empty / "plain.txt"
        image.touch()
        self.load_folder(empty)
        self.select_plain()
        observed = []

        def choose_heart(menu, _pos):
            return next(action for action in menu.actions() if action.data() == "heart")

        def type_tags():
            dialog = self.app.activeModalWidget()
            if not isinstance(dialog, TagSearchDialog):
                return
            observed.append(dialog.results.count())
            dialog.query.setText("Избранное")
            dialog.icon_button.click()
            QTest.keyClick(dialog.query, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
            self.w._apply_filter()
            dialog.query.setText("Ещё")
            QTest.keyClick(dialog.query, Qt.Key.Key_Return)
            dialog.reject()

        QTimer.singleShot(0, type_tags)
        with patch.object(QMenu, "exec", choose_heart):
            QTest.keyClick(self.tree, Qt.Key.Key_T)
        self.assertEqual(observed, [0])
        self.assertEqual(self.s.draft.files[image].added, {"Избранное", "Ещё"})
        self.assertEqual(self.s.icons.symbol("Избранное"), "heart")
        self.assertEqual(self.s.draft.name(image, False), "plain [Ещё][Избранное].txt")
        self.assertTrue(image.exists())
        self.select_plain()
        self.s.open_selected()
        self.assertEqual(self.r.pages, 1)
        self.assertFalse(self.r.hit(self.r.forward.center()))
        self.assertEqual(self.r.chosen, {"Избранное", "Ещё"})

    def test_repeated_arrow_clicks_and_right_click_icon_do_not_assign(self):
        self.s.session_tags.update(str(i) for i in range(16))
        self.s.open_selected()
        for _ in range(3):
            QTest.mouseClick(self.r, Qt.MouseButton.LeftButton, pos=self.r.forward.center())
        self.assertEqual(self.r.page, 3)
        self.assertFalse(self.r.hit(self.r.forward.center()))
        QTest.mouseClick(self.r, Qt.MouseButton.LeftButton, pos=self.r.back.center())
        self.assertEqual(self.r.page, 2)
        current = self.r.visible_tags()[0]
        with patch.object(QMenu, "exec", lambda m, _: next(a for a in m.actions() if a.data() == "diamond")):
            QTest.mouseClick(self.r, Qt.MouseButton.RightButton, pos=self.r.slots[0].center())
        self.assertEqual(self.s.icons.symbol(current), "diamond")
        self.assertFalse(self.s.draft.files)
        self.assertTrue(self.r.isVisible())

    def test_disabled_sorter_filters_theme_and_cancel(self):
        self.assertFalse(self.w.tag_panel.isVisible())
        self.w.filters_button.click()
        self.assertTrue(self.w.tag_panel.isVisible())
        self.w.filters_button.click()
        self.s.open_selected()
        self.w._apply_theme("light", persist=False, announce=False)
        self.s._picked("a")
        self.s.cancel()
        self.w._apply_theme("dark", persist=False, announce=False)
        self.s.toggle.click()
        self.app.processEvents()
        self.assertFalse(self.s.active)
        self.assertTrue(self.w.tag_panel.isVisible())
        self.assertTrue(self.s.apply_button.isVisible())
        QTest.keyClick(self.tree, Qt.Key.Key_T)
        self.assertFalse(self.r.isVisible())
        self.question.return_value = QMessageBox.StandardButton.Yes
        with patch.object(ReviewDialog, "exec", lambda d: (d._discard(), d.result())[1]):
            self.s.review()
        self.assertFalse(self.s.draft.files)
        self.assertTrue((self.root / "plain.txt").exists())

    def test_no_sorting_in_folder_mode_or_after_cancel(self):
        self.begin_drag(self.tree, self.index)
        QTest.keyClick(self.r, Qt.Key.Key_Escape)
        self.assertFalse(self.r.isVisible())
        self.assertFalse(self.s.draft.files)
        self.w.folder_mode_switch.setChecked(True)
        self.assertFalse(self.s.active)
        self.assertFalse(self.s.toggle.isEnabled())
        self.assertTrue(self.w.tag_panel.isVisible())
        self.w.folder_mode_switch.setChecked(False)
        self.assertTrue(self.s.active)

    def test_conflict_refusal_does_not_overwrite_or_clear_draft(self):
        self.s.open_selected()
        self.s._picked("a")
        self.s.cancel()
        conflict = self.root / "plain [a].txt"
        conflict.write_bytes(b"keep")
        dialog = ReviewDialog(self.w, self.s.draft, False)
        dialog.accept()
        self.assertFalse(dialog.operations)
        self.assertEqual(conflict.read_bytes(), b"keep")
        self.assertTrue((self.root / "plain.txt").exists())
        self.assertTrue(self.s.draft.files)

    def test_hidden_targets_and_248_tag_page_count(self):
        self.s.session_tags.update(str(i) for i in range(240))
        self.s.open_selected()
        self.assertEqual(self.r.pages, 42)
        self.r.change_page(41)
        self.assertEqual(len(self.r.visible_tags()), 2)
        self.assertFalse(self.r.hit(self.r.slots[3].center()))
        self.r.change_page(1)
        self.assertEqual(self.r.page, 41)
        self.r.change_page(-100)
        self.assertEqual(self.r.page, 0)
        self.s.cancel()
