"""Search, icon selection, and explicit review of pending filename changes."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from core.file_ops import (
    FileOperationError, FilenameValidationError, RenameOperation, TargetExistsError,
    path_key, preflight_rename, unique_path,
)
from core.sorter import TagDraft, checked_tag
from core.tags import TagValidationError
from ui.i18n import tr, translate_detail


class TagSearchDialog(QDialog):
    picked = pyqtSignal(str)

    def __init__(self, parent, tags, icons, count):
        super().__init__(parent)
        self.setWindowTitle(tr("All tags"))
        self.resize(410, 430)
        self.tags = tags
        self.icons = icons
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        layout.addWidget(QLabel(tr("Selected files: {count}", count=count)))
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText(tr("Find or create a tag"))
        layout.addWidget(self.query)
        self.results = QListWidget()
        self.results.setUniformItemSizes(True)
        self.results.setIconSize(QSize(18, 18))
        self.results.setStyleSheet("QListWidget::item { padding: 7px; }")
        layout.addWidget(self.results)
        layout.addWidget(QLabel(tr("Shift+Enter to add another tag")))
        row = QHBoxLayout()
        layout.addLayout(row)
        self.icon_button = QPushButton(tr("Tag icon"))
        self.icon_button.clicked.connect(self._choose_icon)
        self.create = QPushButton(tr("Create tag"))
        self.create.clicked.connect(lambda: self._pick(create=True))
        self.add = QPushButton(tr("Add"))
        self.add.setObjectName("primary")
        self.add.clicked.connect(lambda: self._pick())
        row.addWidget(self.icon_button)
        row.addStretch()
        row.addWidget(self.create)
        row.addWidget(self.add)
        for button in (self.icon_button, self.create, self.add):
            button.setAutoDefault(False)
        self.query.textChanged.connect(self._filter)
        self.query.installEventFilter(self)
        self.results.installEventFilter(self)
        self.results.currentItemChanged.connect(self._show_icon)
        self.results.itemDoubleClicked.connect(lambda _item: self._pick())
        self.results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results.customContextMenuRequested.connect(self._menu)
        self._filter("")
        self.query.setFocus()

    def _filter(self, text):
        self.results.clear()
        query = text.strip()
        folded = query.casefold()
        for tag in self.tags:
            if folded in tag.casefold():
                self.results.addItem(QListWidgetItem(self.icons.icon(tag), tag))
        matches = self.results.findItems(query, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchCaseSensitive)
        if matches:
            self.results.setCurrentItem(matches[0])
        else:
            self.results.setCurrentRow(0)
        self.add.setEnabled(bool(self.results.count()))
        self.create.setEnabled(bool(query) and not matches)
        self.icon_button.setEnabled(bool(self.results.count()) or bool(query))
        self._show_icon()

    def _show_icon(self):
        item = self.results.currentItem()
        tag = item.text() if item else self.query.text().strip()
        self.icon_button.setIcon(self.icons.icon(tag))
        self.icon_button.setToolTip(tag)

    def _menu(self, pos):
        if item := self.results.itemAt(pos):
            self.results.setCurrentItem(item)
            self._choose_icon()

    def _choose_icon(self):
        item = self.results.currentItem()
        try:
            tag = item.text() if item else checked_tag(self.query.text())
        except (TagValidationError, FilenameValidationError) as exc:
            QMessageBox.warning(self, tr("Invalid tag"), translate_detail(exc))
            return
        self.icons.choose(self, tag, self.icon_button.mapToGlobal(self.icon_button.rect().bottomLeft()))
        if item:
            item.setIcon(self.icons.icon(tag))
        self._show_icon()
        self.query.setFocus()

    def _pick(self, *, create=False, keep=False):
        item = self.results.currentItem()
        if not create and item is None:
            return
        try:
            tag = checked_tag(self.query.text() if create else item.text())
        except (TagValidationError, FilenameValidationError) as exc:
            QMessageBox.warning(self, tr("Invalid tag"), translate_detail(exc))
            return
        self.picked.emit(tag)
        if keep:
            if tag not in self.tags:
                self.tags.append(tag)
            self.query.clear()
            self.query.setFocus()
        else:
            self.accept()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._pick(create=not self.results.count() and self.create.isEnabled(),
                           keep=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                return True
            if watched is self.query and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                step = 1 if event.key() == Qt.Key.Key_Down else -1
                self.results.setCurrentRow(max(0, min(self.results.count() - 1, self.results.currentRow() + step)))
                return True
        return super().eventFilter(watched, event)


class ReviewDialog(QDialog):
    """Review a draft without modifying files. The caller rechecks the plan on commit."""

    def __init__(self, parent, draft: TagDraft, tags_at_start: bool):
        super().__init__(parent)
        self.setWindowTitle(tr("Review changes"))
        self.resize(820, 450)
        self.draft = draft
        self.tags_at_start = tags_at_start
        self.operations: list[RenameOperation] = []
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("Only the checked files will be renamed. Others stay in the draft.")))
        self.rows = QTreeWidget()
        self.rows.setRootIsDecorated(False)
        self.rows.setUniformRowHeights(True)
        self.rows.setHeaderLabels([tr("Name"), tr("New name"), tr("Folder")])
        self.rows.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rows.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.rows)
        self.paths = sorted(draft.files, key=lambda p: str(p).casefold())
        for path in self.paths:
            target = draft.name(path, tags_at_start)
            row = QTreeWidgetItem([path.name, target, str(path.parent)])
            row.setCheckState(0, Qt.CheckState.Checked)
            for col in range(3):
                row.setToolTip(col, row.text(col))
            self.rows.addTopLevelItem(row)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        discard = QPushButton(tr("Discard draft"))
        discard.clicked.connect(self._discard)
        buttons.addWidget(discard)
        buttons.addStretch()
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.confirm = QPushButton()
        self.confirm.setDefault(True)
        self.confirm.setObjectName("primary")
        self.confirm.clicked.connect(self.accept)
        buttons.addWidget(self.confirm)
        self.rows.itemChanged.connect(self._update_count)
        self._update_count()

    def selected(self):
        return [path for i, path in enumerate(self.paths)
                if self.rows.topLevelItem(i).checkState(0) == Qt.CheckState.Checked]

    def _update_count(self):
        count = len(self.selected())
        self.confirm.setEnabled(count > 0)
        self.confirm.setText(tr("Rename ({count})", count=count))

    def _discard(self):
        if QMessageBox.question(self, tr("Discard draft"), tr("Discard all pending tags?"),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.draft.forget(set(self.paths))
            self.reject()

    def accept(self):
        reserved = set()
        plan = []
        for path in self.selected():
            try:
                op = self.draft.operation(path, self.tags_at_start)
                try:
                    preflight_rename(op, reserved)
                except TargetExistsError:
                    alternative = unique_path(op.target, reserved)
                    question = tr("Applying tags creates a conflict: '{target}' already exists.\n\nSave as '{suggested}'?",
                                  target=op.target.name, suggested=alternative.name)
                    if QMessageBox.question(self, tr("Tag conflict"), question,
                                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                            QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                        return
                    op = RenameOperation(path, alternative, op.expected)
                    preflight_rename(op, reserved)
                reserved.add(path_key(op.target))
                plan.append(op)
            except (FileOperationError, FilenameValidationError, TagValidationError) as exc:
                QMessageBox.warning(self, tr("Batch edit cancelled"), f"{path}\n{translate_detail(exc)}")
                return
        if plan:
            self.operations = plan
            super().accept()
