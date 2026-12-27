"""Read-only directory reconciliation and explicitly confirmed sidecar repairs."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import stat

from core import metadata, tag_identity
from core.file_ops import FileChangedError, FileIdentity, FileOperationError, ensure_current_directory
from core.tags import sort_tags

_STALE = "The folder or its tags changed. Check metadata again."
_INVALID = "Invalid metadata repair selection."
_ISSUES = {"missing", "replaced", "kind"}


@dataclass(frozen=True)
class Child:
    path: Path
    directory: bool
    identity: FileIdentity
    links: int

    @property
    def kind(self):
        return "folder" if self.directory else "file"

    def capture(self, book: metadata.FolderTags):
        return tag_identity.capture(self.path, book.parent, self.directory, self.identity)


@dataclass(frozen=True)
class Finding:
    name: str
    status: str
    current: Child | None


class Inspection:
    """Only actual directory entries can become paths, never untrusted JSON keys."""

    def __init__(self, book: metadata.FolderTags, *, candidates=False, cancelled=lambda: False, deferred=False):
        self.book = book
        self.findings: dict[str, Finding] = {}
        self.available: list[Child] = []
        self.errors = []
        if not deferred:
            for _ in self.walk(candidates=candidates, cancelled=cancelled):
                pass

    def walk(self, *, candidates=False, cancelled=lambda: False, cached=None):
        book = self.book
        if not book.items:
            return
        seen = set()
        with os.scandir(book.path.parent) as entries:
            for i, entry in enumerate(entries):
                if i % 128 == 0 and cancelled():
                    raise InterruptedError
                key = os.path.normcase(entry.name)
                original = book.names.get(key)
                if metadata.reserved(entry.name) or (not original and not candidates):
                    if i % 128 == 0:
                        yield None
                    continue
                if key in seen:
                    raise FileOperationError("Ambiguous names in this folder. Cannot verify metadata.")
                seen.add(key)
                if cached and key in cached:
                    self.findings[key] = cached[key]
                    if i % 128 == 0:
                        yield None
                    continue
                try:
                    path = Path(entry.path)
                    info = path.lstat()
                    identity = FileIdentity.from_stat(info)
                    folder = stat.S_ISDIR(info.st_mode)
                    if (identity.is_symlink or identity.is_reparse_point
                            or not (folder or stat.S_ISREG(info.st_mode))):
                        if original:
                            self.findings[key] = Finding(original, "unavailable", None)
                        yield key
                        continue
                    child = Child(path, folder, identity, info.st_nlink)
                    if original:
                        status = book.status(path, folder, identity)
                        self.findings[key] = Finding(original, status, child)
                    elif candidates:
                        self.available.append(child)
                except OSError as exc:
                    if original:
                        self.findings[key] = Finding(original, "unavailable", None)
                    self.errors.append(str(exc))
                yield key
        # An interrupted or failed enumeration never reaches this point.
        for key, name in book.names.items():
            if key not in seen:
                status = "archived" if name in book.archived else "missing"
                self.findings[key] = Finding(name, status, None)
                yield key

    def summary(self):
        return dict(issues=sum(f.status in _ISSUES for f in self.findings.values()),
                    portable=sum(f.status in ("legacy", "copy") for f in self.findings.values()),
                    unavailable=sum(f.status == "unavailable" for f in self.findings.values()))

    def tags(self, path: Path, expected: FileIdentity) -> tuple[str, ...]:
        finding = self.findings.get(os.path.normcase(path.name))
        if not finding or finding.status not in ("ok", "legacy", "copy"):
            return ()
        if not expected.matches(finding.current.identity):
            raise FileChangedError(_STALE)
        return tuple(sort_tags(self.book.items[finding.name]["tags"]))


@dataclass(frozen=True)
class Repair:
    source: Finding
    target: Child | None
    stamp: dict | None
    previous: dict | None


class Review:
    """Worker-owned choices. Only numeric indices cross back from the view."""

    def __init__(self, folder: Path, rollback_ids: metadata.RollbackIds | None = None):
        self.book = metadata.FolderTags(folder, rollback_ids)
        self.inspection = Inspection(self.book, candidates=True)
        self.rows = [f for f in self.inspection.findings.values() if f.status != "ok"]
        self.rows.sort(key=lambda f: (f.status not in _ISSUES, f.name.casefold()))
        self.candidates = sorted(self.inspection.available, key=lambda c: c.path.name.casefold())
        self.sampled = {}

    def describe(self) -> dict:
        by_id = defaultdict(list)
        by_size = defaultdict(list)
        for i, child in enumerate(self.candidates):
            by_id[child.kind, str(child.identity.inode)].append(i)
            if not child.directory:
                by_size[child.identity.size].append(i)

        # Only sample possible matches on explicit review. Group once even
        # when many lost entries have the same size or identical contents.
        samples = {}
        rows = []
        for finding in self.rows:
            entry = self.book.items[finding.name]
            saved = entry.get("identity")
            kind = entry["kind"]
            row = dict(name=finding.name, kind=kind, status=finding.status,
                       tags=entry["tags"], matches=[], match_count=0, reason=None)
            rows.append(row)
            if not saved or finding.status not in _ISSUES | {"archived"}:
                continue
            if (self.book.stable and tag_identity.same_parent(saved, self.book.parent)
                    and saved["fileId"] != "0"):
                ids = by_id[kind, saved["fileId"]]
                if ids:
                    row.update(reason="id", matches=ids[:10], match_count=len(ids))
                    continue
            if kind == "folder":
                continue
            size = saved["size"]
            if size not in samples:
                groups = defaultdict(list)
                for i in by_size[size]:
                    try:
                        self.sampled[i] = self.candidates[i].capture(self.book)
                        groups[self.sampled[i]["sample"]].append(i)
                    except OSError as exc:
                        self.inspection.errors.append(str(exc))
                samples[size] = groups
            matches = samples[size][saved["sample"]]
            if matches:
                # Bound the reply even for thousands of identical copies.
                # The full list remains available in the manual picker.
                row.update(reason="sample", matches=matches[:10], match_count=len(matches))
        return dict(rows=rows, candidates=[dict(name=c.path.name, kind=c.kind, links=c.links)
                                           for c in self.candidates],
                    incomplete=bool(self.inspection.errors))

    def _refresh(self):
        fresh = metadata.FolderTags(self.book.path.parent, self.book.rollback_ids)
        if (fresh.raw != self.book.raw or fresh.parent.inode != self.book.parent.inode
                or fresh.parent.device_id != self.book.parent.device_id):
            raise FileChangedError(_STALE)
        return Inspection(fresh)

    def prepare(self, choices: list[dict]) -> list[Repair]:
        fresh = self._refresh()
        plan, sources, targets = [], set(), set()
        for choice in choices:
            index, action = choice["row"], choice["action"]
            if not 0 <= index < len(self.rows) or index in sources:
                raise ValueError(_INVALID)
            sources.add(index)
            source = self.rows[index]
            current = source.current
            if fresh.findings[os.path.normcase(source.name)] != source:
                raise FileChangedError(_STALE)
            if source.status == "unavailable":
                raise ValueError(_INVALID)
            previous = current.capture(self.book) if current else None
            if action == "keep" and source.status in ("copy", "legacy", "replaced"):
                target, stamp = current, previous
            elif action == "forget":
                target, stamp = None, None
            elif action == "bind":
                i = choice.get("target")
                if (type(i) is not int or not 0 <= i < len(self.candidates) or i in targets
                        or self.candidates[i].kind != self.book.items[source.name]["kind"]):
                    raise ValueError(_INVALID)
                targets.add(i)
                target = self.candidates[i]
                stamp = target.capture(self.book)
                if i in self.sampled and self.sampled[i] != stamp:
                    raise FileChangedError(_STALE)
            else:
                raise ValueError(_INVALID)
            plan.append(Repair(source, target, stamp, previous))
        if not plan:
            raise ValueError(_INVALID)
        return plan

    def apply(self, repairs: list[Repair]) -> None:
        fresh = self._refresh()
        book = fresh.book
        for repair in repairs:
            source, target = repair.source, repair.target
            key = os.path.normcase(source.name)
            if (fresh.findings[key] != source
                    or (source.current and source.current.capture(book) != repair.previous)):
                raise FileChangedError(_STALE)
            if target:
                if ((target != source.current and target.capture(book) != repair.stamp)
                        or target.path.resolve(strict=True).name != target.path.name):
                    raise FileChangedError(_STALE)
                if target != source.current and os.path.normcase(target.path.name) in book.names:
                    raise FileChangedError(_STALE)
            entry = book.items.pop(source.name)
            book.archived.discard(source.name)
            if target:
                book.items[target.path.name] = dict(entry, identity=repair.stamp)
        ensure_current_directory(book.path.parent, book.parent)
        book.save()
