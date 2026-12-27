"""In-memory additions to filename tags. Only the reviewed rename plan touches disk."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from core.file_ops import (
    FileChangedError, FileIdentity, PathMap, RenameOperation, build_target_path, ensure_current_regular_file,
    path_key, validate_filename,
)
from core.tags import build_tagged_filename, validate_tag_text

Selection = Mapping[Path, tuple[FileIdentity, list[str]]]


def checked_tag(text: str) -> str:
    tag = text.strip()
    validate_tag_text(tag)
    validate_filename(f"[{tag}]")
    return tag


@dataclass
class PendingFile:
    identity: FileIdentity
    original: frozenset[str]
    name: str
    added: set[str] = field(default_factory=set)


@dataclass
class Edit:
    path: Path
    item: PendingFile
    before: frozenset[str]
    after: frozenset[str]


class TagDraft:
    """Keep the first identity through navigation, re-scans and confirmation."""

    def __init__(self) -> None:
        self.files = PathMap[PendingFile]()
        # Keep the original object even while its last addition is undone.
        self._tracked = PathMap[PendingFile]()
        self._history: list[list[Edit]] = []
        self._redo: list[list[Edit]] = []
        self.counts: Counter[str] = Counter()

    @property
    def can_undo(self) -> bool:
        return bool(self._history)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def check(self, selection: Selection) -> None:
        for path, (identity, _) in selection.items():
            pending = self.files.get(path)
            if pending and (pending.name != path.name or not pending.identity.matches(identity)):
                raise FileChangedError("File changed since it was scanned. Refresh and try again.")

    def add(self, selection: Selection, tag: str) -> int:
        return len(self.edit(selection, tag, "add"))

    def edit(self, selection: Selection, tag: str, op: str) -> list[Path]:
        tag = checked_tag(tag)
        self.check(selection)
        if op == "toggle":
            op = "remove" if all(
                tag in original or ((item := self.files.get(path)) and tag in item.added)
                for path, (_, original) in selection.items()
            ) else "add"
        if op not in ("add", "remove"):
            raise ValueError("Invalid draft action")
        edits = []
        replaced = []
        for path, (identity, original) in selection.items():
            if tag in original:
                continue
            item = self._tracked.get(path)
            if op == "remove" and (not item or tag not in item.added):
                continue
            if item and (item.name != path.name or not item.identity.matches(identity)):
                # A replacement after undo must never inherit the old undo chain.
                replaced.append(path)
                item = None
            if not item:
                item = PendingFile(identity, frozenset(original), path.name)
            before = frozenset(item.added)
            after = before | {tag} if op == "add" else before - {tag}
            if before != after:
                edits.append(Edit(path, item, before, after))
        if replaced:
            self.forget(replaced)
        return self._record(edits)

    def clear_rows(self, paths: Iterable[Path]) -> list[Path]:
        return self._record([Edit(p, item, frozenset(item.added), frozenset())
                             for p in paths if (item := self.files.get(p))])

    def _record(self, edits: list[Edit]) -> list[Path]:
        if not edits:
            return []
        if self._redo:
            # A new branch retires identities that existed only in redo.
            live = {path_key(e.path) for group in self._history for e in group}
            for group in self._redo:
                for e in group:
                    if path_key(e.path) not in live:
                        self._tracked.pop(e.path, None)
        self._redo.clear()
        self._history.append(edits)
        return self._apply(edits)

    def _apply(self, edits: list[Edit], reverse: bool = False) -> list[Path]:
        for edit in edits:
            path, item = edit.path, edit.item
            tags = edit.before if reverse else edit.after
            self._tracked[path] = item
            for tag in item.added - tags:
                self.counts[tag] -= 1
                if not self.counts[tag]:
                    del self.counts[tag]
            self.counts.update(tags - item.added)
            item.added = set(tags)
            if tags:
                self.files[path] = item
            else:
                self.files.pop(path, None)
        return [edit.path for edit in edits]

    def _replay(self, source: list[list[Edit]], target: list[list[Edit]], reverse: bool) -> list[Path]:
        if not source:
            return []
        # Validate the entire group before bringing back any dormant rows.
        for edit in source[-1]:
            if not edit.item.added:
                ensure_current_regular_file(edit.path, edit.item.identity)
        edits = source.pop()
        target.append(edits)
        return self._apply(edits, reverse)

    def undo(self) -> list[Path]:
        return self._replay(self._history, self._redo, True)

    def redo(self) -> list[Path]:
        return self._replay(self._redo, self._history, False)

    def discard(self) -> None:
        self.files = PathMap()
        self._tracked = PathMap()
        self._history.clear()
        self._redo.clear()
        self.counts.clear()

    def forget(self, paths: Iterable[Path]) -> None:
        """Forget only successfully applied (or explicitly discarded) rows."""
        paths = [p for p in paths if p in self._tracked]
        if not paths:
            return
        forgotten = {path_key(p) for p in paths}
        for path in paths:
            self._tracked.pop(path, None)
            if item := self.files.pop(path, None):
                self.counts.subtract(item.added)
        self.counts = +self.counts
        for stack in (self._history, self._redo):
            stack[:] = [kept for group in stack
                        if (kept := [edit for edit in group if path_key(edit.path) not in forgotten])]

    def restore_identities(self, restored: Mapping[Path, FileIdentity]) -> None:
        """Keep verified rollbacks usable without accepting a fresh file by path."""
        for path, identity in restored.items():
            if item := self.files.get(path):
                item.identity = identity

    def folder_moves(self, operations: list[RenameOperation]) -> PathMap[Path]:
        """Plan path changes before writing. Selected folders cannot be nested."""
        folders = {path_key(op.source): op.target for op in operations if op.is_directory}
        moves = PathMap[Path]()
        if folders:
            for path in self._tracked:
                for parent in path.parents:
                    if destination := folders.get(path_key(parent)):
                        target = destination / path.relative_to(parent)
                        if path_key(target) != path_key(path) and target in self._tracked:
                            # A missing file at the destination may still have a draft.
                            raise ValueError("Apply or discard pending tags first.")
                        moves[path] = target
                        break
        return moves

    def relocate(self, moves: Mapping[Path, Path]) -> None:
        """Keep the original identities and undo groups after a successful move."""
        if moves:
            for mapping in (self.files, self._tracked):
                moved = [(target, mapping.pop(path)) for path, target in moves.items() if path in mapping]
                for target, item in moved:
                    mapping[target] = item
            for stack in (self._history, self._redo):
                for group in stack:
                    for edit in group:
                        edit.path = moves.get(edit.path, edit.path)

    def name(self, path: Path, tags_at_start: bool, extra: str = "", original=()) -> str:
        item = self.files.get(path)
        tags = item.original | item.added if item else set(original)
        if extra:
            tags = tags | {extra}
        return build_tagged_filename(path, tags, tags_at_start)

    def operation(self, path: Path, tags_at_start: bool) -> RenameOperation:
        target = build_target_path(path, self.name(path, tags_at_start))
        return RenameOperation(path, target, self.files[path].identity)
