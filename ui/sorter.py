"""Quick tagging in the built-in explorer, with one draft across folders."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QItemSelectionModel, QObject, Qt
from PyQt6.QtGui import QAction, QKeySequence, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QLabel, QMessageBox, QPushButton, QSizePolicy, QToolBar, QStyle,
)

from core.file_ops import BatchRenameError, FileOperationError, FilenameValidationError, PathMap, execute_rename_plan
from core.sorter import Selection, TagDraft
from core.tags import TagValidationError, sort_tags
from ui.file_actions import snapshot_selection
from ui.file_tile import THUMB_ROLE
from ui.i18n import tr, translate_detail
from ui.sorter_dialogs import ReviewDialog, TagSearchDialog
from ui.tag_ring import TagRing


class Sorter(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.draft = TagDraft()
        self.selection: Selection = {}
        self.session_tags = set()
        self.pages = {}
        self._press = None
        self._source = None
        self._views = [window.file_list.tree, *window.file_tile_widget.file_views()]
        self._viewports = {view.viewport(): view for view in self._views}
        self.icons = window.tag_panel.icons
        window.file_list.tag_icons = self.icons
        window.file_tile_widget.tag_icons = self.icons
        self.ring = TagRing(window, self.icons)
        self.ring.hovered.connect(self.preview)
        self.ring.picked.connect(self._picked)
        self.ring.cancelled.connect(self.cancel)
        self.ring.search_requested.connect(self.search)
        self.ring.page_changed.connect(self._remember_page)
        window.preview_panel.image_ready.connect(self._preview_ready)
        self._build_toolbar()
        for view in self._views:
            view.installEventFilter(self)
            view.viewport().installEventFilter(self)
            view.model().modelAboutToBeReset.connect(self._on_reset)
        window.installEventFilter(self)
        self.refresh()

    def _build_toolbar(self):
        w = self.window
        self.toolbar = QToolBar(w)
        self.toolbar.setMovable(False)
        self.toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.toolbar.setStyleSheet("""
            QToolBar { border: none; padding: 4px 9px; spacing: 7px; }
            QPushButton { padding: 5px 12px; border-radius: 8px; margin: 0 3px; }
            QPushButton:disabled { color: #8290a2; }
        """)
        w.addToolBar(self.toolbar)
        folder_icon = QLabel()
        folder_icon.setPixmap(w.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon).pixmap(20, 20))
        self.toolbar.addWidget(folder_icon)
        self.location = QLabel()
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.location.setMinimumWidth(64)
        self.location.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.location.setStyleSheet("padding-left: 10px; font-weight: 600;")
        self.toolbar.addWidget(self.location)
        self.action = QAction("Sorter", w)
        self.action.setCheckable(True)
        self.action.setShortcut("Ctrl+T")
        w.view_menu.addAction(self.action)
        self.toggle = QPushButton("Sorter")
        self.toggle.setCheckable(True)
        self.toggle.setToolTip("Drag files to tags or press T for the selected files")
        self.toggle.clicked.connect(self.action.setChecked)
        self.action.toggled.connect(self.toggle.setChecked)
        self.action.toggled.connect(self._toggle)
        self.toolbar.addWidget(self.toggle)
        self.pick_button = QPushButton("Tags (T)")
        self.pick_button.clicked.connect(self.open_selected)
        self.pick_action = self.toolbar.addWidget(self.pick_button)
        self.undo_button = QPushButton("Undo")
        self.undo_shortcut = QAction(w)
        self.undo_shortcut.setShortcut(QKeySequence.StandardKey.Undo)
        self.undo_shortcut.triggered.connect(self.undo)
        w.addAction(self.undo_shortcut)
        self.undo_button.setToolTip("Ctrl+Z")
        self.undo_button.clicked.connect(self.undo)
        self.undo_action = self.toolbar.addWidget(self.undo_button)
        self.apply_button = QPushButton()
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.review)
        self.apply_action = self.toolbar.addWidget(self.apply_button)
        self.filter_button = w.filters_button
        self.filter_button.toggled.connect(self._filters)

    def _filters(self, visible):
        self.window.tag_panel.setVisible(visible or not self.active)
        self.window.type_filter.setVisible((visible or not self.active) and not self.window.folder_mode)

    @property
    def active(self):
        return self.action.isChecked() and not self.window.folder_mode

    def _toggle(self):
        self.cancel()
        self.filter_button.setVisible(self.active)
        self.filter_button.setChecked(False)
        self._filters(False)
        self.window.preview_panel.set_compact(self.active)
        self.refresh()
        if self.active:
            for view in self._views:
                if view.isVisible() and view.selectionModel().hasSelection():
                    view.setFocus()
                    break
            self.window.statusBar().showMessage(tr("Drag files to tags or press T for the selected files"), 7000)

    def folder_mode_changed(self):
        self.action.setEnabled(not self.window.folder_mode)
        self.toggle.setEnabled(not self.window.folder_mode)
        self._toggle()

    def _on_reset(self):
        if self._source is not None and self.sender() is self._source.model():
            self.cancel()

    def _remember_page(self, page):
        self.pages[self.window.current_folder] = page

    def selected_paths(self):
        w = self.window
        return (w.file_tile_widget.selected_paths() if w.view_stack.currentWidget() is w.file_tile_widget
                else w.file_list._selected_paths())

    def refresh(self):
        w = self.window
        breadcrumb = "   ›   ".join(w.current_folder.parts[-3:])
        self.location.setText(self.location.fontMetrics().elidedText(breadcrumb, Qt.TextElideMode.ElideLeft, 400))
        self.location.setToolTip(str(w.current_folder))
        pending = PathMap[str]()
        for path, item in self.draft.files.items():
            pending[path] = " + ".join(sort_tags(item.added))
        for view in self._views:
            view.model().pending_tags = pending
            view.viewport().update()
        self.pick_action.setVisible(self.active)
        self.undo_action.setVisible(bool(pending))
        self.undo_shortcut.setEnabled(bool(pending))
        self.apply_action.setVisible(bool(pending))
        self.apply_button.setText(tr("Apply ({count})", count=len(pending)))
        self.preview()

    def preview(self, extra=""):
        w = self.window
        paths = list(self.selection) if self.selection else self.selected_paths()
        text = ""
        if not w.folder_mode and paths:
            if len(paths) == 1 and (extra or paths[0] in self.draft.files):
                path = paths[0]
                original = self.selection[path][1] if path in self.selection else ()
                name = self.draft.name(path, w.tags_at_start_action.isChecked(), extra, original)
                text = tr("New name") + "\n" + name
            elif len(paths) > 1 and self.active:
                text = tr("Selected files: {count}", count=len(paths))
                if extra:
                    count = sum(1 for path, (_, tags) in self.selection.items()
                                if extra not in tags and (path not in self.draft.files
                                                        or extra not in self.draft.files[path].added))
                    text += "\n" + tr("Add “{tag}” to {count} files", tag=extra, count=count)
        w.preview_panel.show_target(text)

    def _capture(self):
        paths = self.selected_paths()
        if not paths:
            self.window.statusBar().showMessage(tr("Please select one or more items to edit tags."), 4000)
            return False
        w = self.window
        records = (w.file_list._records_by_path if w.view_stack.currentWidget() is w.file_list
                   else w.file_tile_widget.selected_records())
        try:
            selection = snapshot_selection(paths, records, False)
            self.draft.check(selection)
        except FileOperationError as exc:
            self.cancel()
            QMessageBox.warning(w, tr("Sorter"), translate_detail(exc))
            return False
        self.selection = selection
        return True

    def catalog(self):
        return sort_tags(self.session_tags.union(self.window.tag_panel.available_tags()))

    def _preview_ready(self, path, pixmap):
        if self.ring.isVisible() and len(self.selection) == 1 and path in self.selection:
            self.ring.set_thumbnail(pixmap)

    def _chosen(self):
        common = None
        for path, (_, tags) in self.selection.items():
            values = set(tags)
            if path in self.draft.files:
                values.update(self.draft.files[path].added)
            common = values if common is None else common & values
        return common or set()

    def _thumb(self):
        preview = self.window.preview_panel
        if len(self.selection) == 1:
            pixmap = preview.thumbnail(next(iter(self.selection)))
            if pixmap is not None:
                return pixmap
        index = self._source.currentIndex()
        if self._source is not self.window.file_list.tree:
            image = index.data(THUMB_ROLE)
            if image is not None:
                return QPixmap.fromImage(image)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        return icon.pixmap(64, 64) if icon else self.window.style().standardIcon(
            QStyle.StandardPixmap.SP_FileIcon).pixmap(64, 64)

    def open_selected(self):
        if not self.active:
            return
        for view in self._views:
            if view.isVisible() and view.selectionModel().hasSelection():
                self._source = view
                rect = view.visualRect(view.currentIndex())
                anchor = view.viewport().mapTo(self.window, rect.center())
                if not self.window.rect().contains(anchor):
                    anchor = self.window.view_stack.mapTo(self.window, self.window.view_stack.rect().center())
                self._open(anchor, False)
                return
        self.window.statusBar().showMessage(tr("Please select one or more items to edit tags."), 4000)

    def _open(self, anchor, dragging):
        if not self._capture():
            self._source = None
            self._press = None
            return
        tags = self.catalog()
        if not tags and not dragging:
            self.search()
            return
        page = self.pages.get(self.window.current_folder, 0)
        self.ring.present(anchor, tags, page, self._thumb(), len(self.selection), dragging, self._chosen())
        self.preview()

    def cancel(self):
        self._press = None
        self.ring.dragging = False
        self.ring.hide()
        self.ring.set_thumbnail(QPixmap())
        if self._source is not None and self._source.isVisible():
            self._source.setFocus()
        self._source = None
        self.selection = {}
        self.preview()

    def _add(self, tag, selection=None):
        try:
            count = self.draft.add(self.selection if selection is None else selection, tag)
        except (FileOperationError, FilenameValidationError, TagValidationError) as exc:
            QMessageBox.warning(self.window, tr("Sorter"), translate_detail(exc))
            return
        self.session_tags.add(tag)
        self.refresh()
        self.window.statusBar().showMessage(
            tr("Added “{tag}” to {count} files", tag=tag, count=count) if count else tr("Tag already present"), 3500)

    def _picked(self, tag):
        self._add(tag)
        if self.ring.dragging:
            self.cancel()
        else:
            self.ring.chosen = self._chosen()
            self.ring.update()

    def search(self):
        self._press = None
        self.ring.dragging = False
        self.ring.hide()
        # A pending scan can reset the underlying view during the modal event
        # loop. Keep the original verified selection for every Shift+Enter.
        selection = self.selection
        dialog = TagSearchDialog(self.window, self.catalog(), self.icons, len(selection))
        dialog.picked.connect(lambda tag: self._add(tag, selection))
        dialog.exec()
        dialog.deleteLater()
        self.cancel()

    def undo(self):
        self.draft.undo()
        self.refresh()
        if self.ring.isVisible():
            self.ring.chosen = self._chosen()
            self.ring.update()

    def review(self):
        self.cancel()
        if not self.draft.files:
            return
        w = self.window
        dialog = ReviewDialog(w, self.draft, w.tags_at_start_action.isChecked())
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        operations = dialog.operations
        dialog.deleteLater()
        if accepted:
            try:
                execute_rename_plan(operations)
                self.draft.forget(op.source for op in operations)
            except BatchRenameError as exc:
                self.draft.restore_identities(exc.restored)
                message = translate_detail(exc)
                if exc.rollback_errors:
                    message += "\n" + tr("Rollback warnings:") + "\n" + "\n".join(
                        translate_detail(error) for error in exc.rollback_errors)
                QMessageBox.warning(w, tr("Batch edit failed"), message)
            w._on_files_changed()
        self.refresh()

    def can_close(self):
        self.cancel()
        if not self.draft.files:
            return True
        choice = QMessageBox.question(
            self.window, tr("Sorter"), tr("Review pending tags before closing?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if choice == QMessageBox.StandardButton.Yes:
            self.review()
            return not self.draft.files
        return choice == QMessageBox.StandardButton.Discard

    def _select(self, view, index):
        for other in self._views:
            if other is not view and other is not self.window.file_list.tree:
                other.clearSelection()
        view.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _pointer(self, viewport, event):
        view = self._viewports[viewport]
        kind = event.type()
        pos = event.position().toPoint()
        point = viewport.mapTo(self.window, pos)
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if event.button() != Qt.MouseButton.LeftButton or event.modifiers() != Qt.KeyboardModifier.NoModifier:
                return False
            index = view.indexAt(pos)
            if not index.isValid() or not index.data(Qt.ItemDataRole.UserRole):
                return False
            view.setFocus()
            if not view.selectionModel().isSelected(index):
                self._select(view, index)
            if kind == QEvent.Type.MouseButtonDblClick:
                self._press = None
                view.doubleClicked.emit(index)
            else:
                self._source = view
                self._press = (point, index)
            return True
        if self._press is None or self._source is not view:
            return False
        anchor, index = self._press
        if kind == QEvent.Type.MouseMove:
            if not event.buttons() & Qt.MouseButton.LeftButton:
                self.cancel()
            elif self.ring.dragging:
                self.ring.move_pointer(point)
            elif (point - anchor).manhattanLength() >= QApplication.startDragDistance():
                self._open(anchor, True)
                if self.ring.dragging:
                    self.ring.start_pointer(anchor, point)
            return True
        if kind == QEvent.Type.Wheel and self.ring.dragging:
            self.ring.scroll(event, point)
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            if self.ring.dragging:
                self.ring.release_at(point)
            else:
                self._select(view, index)
                self._source = None
            return True
        return False

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.window:
            if kind in (QEvent.Type.Resize, QEvent.Type.WindowDeactivate) and (self._press or self.ring.isVisible()):
                self.cancel()
            return False
        if not self.active:
            return False
        if watched in self._viewports and kind in (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease, QEvent.Type.Wheel):
            return self._pointer(watched, event)
        if kind == QEvent.Type.KeyPress and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if event.key() == Qt.Key.Key_Escape and self._press:
                self.cancel()
                return True
            if event.key() == Qt.Key.Key_T or event.text().casefold() == "е":
                self.open_selected()
                return True
            if event.key() == Qt.Key.Key_Slash and self._capture():
                self.search()
                return True
        return False
