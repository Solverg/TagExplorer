"""In-memory additions to filename tags. Only the reviewed rename plan touches disk."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from core.file_ops import (
    FileChangedError, FileIdentity, PathMap, RenameOperation, build_target_path, path_key, validate_filename,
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


class TagDraft:
    """Keep the first identity through navigation, re-scans and confirmation."""

    def __init__(self) -> None:
        self.files = PathMap[PendingFile]()
        self._history: list[tuple[str, list[Path]]] = []

    def check(self, selection: Selection) -> None:
        for path, (identity, _) in selection.items():
            pending = self.files.get(path)
            if pending and (pending.name != path.name or not pending.identity.matches(identity)):
                raise FileChangedError("File changed since it was scanned. Refresh and try again.")

    def add(self, selection: Selection, tag: str) -> int:
        tag = checked_tag(tag)
        self.check(selection)
        changed = []
        for path, (identity, original) in selection.items():
            if tag in original:
                continue
            item = self.files.setdefault(path, PendingFile(identity, frozenset(original), path.name))
            if tag not in item.added:
                item.added.add(tag)
                changed.append(path)
        if changed:
            self._history.append((tag, changed))
        return len(changed)

    def undo(self) -> None:
        if not self._history:
            return
        tag, paths = self._history.pop()
        for path in paths:
            item = self.files[path]
            item.added.remove(tag)
            if not item.added:
                del self.files[path]

    def forget(self, paths: Iterable[Path]) -> None:
        """Forget only successfully applied (or explicitly discarded) rows."""
        forgotten = set()
        for path in list(paths):
            forgotten.add(path_key(path))
            self.files.pop(path, None)
        remaining = []
        for tag, group in self._history:
            kept = [p for p in group if path_key(p) not in forgotten]
            if kept:
                remaining.append((tag, kept))
        self._history = remaining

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
            for path in self.files:
                for parent in path.parents:
                    if destination := folders.get(path_key(parent)):
                        target = destination / path.relative_to(parent)
                        if path_key(target) != path_key(path) and target in self.files:
                            # A missing file at the destination may still have a draft.
                            raise ValueError("Apply or discard pending tags first.")
                        moves[path] = target
                        break
        return moves

    def relocate(self, moves: Mapping[Path, Path]) -> None:
        """Keep the original identities and undo groups after a successful move."""
        if moves:
            relocated = PathMap[PendingFile]()
            for path, item in self.files.items():
                relocated[moves.get(path, path)] = item
            self.files = relocated
            self._history = [(tag, [moves.get(p, p) for p in paths]) for tag, paths in self._history]

    def name(self, path: Path, tags_at_start: bool, extra: str = "", original=()) -> str:
        item = self.files.get(path)
        tags = item.original | item.added if item else set(original)
        if extra:
            tags = tags | {extra}
        return build_tagged_filename(path, tags, tags_at_start)

    def operation(self, path: Path, tags_at_start: bool) -> RenameOperation:
        target = build_target_path(path, self.name(path, tags_at_start))
        return RenameOperation(path, target, self.files[path].identity)
