"""Cooperative verification of an accepted metadata view, one short slice at a time."""
from __future__ import annotations

from collections import Counter, defaultdict
import os
from pathlib import Path
import time

from core import metadata, recovery, tag_identity
from core.file_ops import FileChangedError, FileIdentity, ensure_current_directory, ensure_current_regular_file
from core.tags import sort_tags


def _key(stamp, stable):
    return stamp["fileId"] if stable else stamp["size"]


def _match(book, path, expected, saved):
    """Only a unique, local file can be rebound. Never guess from a partial hash."""
    info = path.lstat()
    if info.st_nlink != 1 or not expected.matches(FileIdentity.from_stat(info)):
        return None
    if book.stable:
        now = tag_identity.capture(path, book.parent, False, expected, sample=False)
        if saved["fileId"] != "0" and saved["fileId"] == now["fileId"] and saved["createdNs"] == now["createdNs"]:
            # Keep the last portable sample. Even an edit in place retains
            # the NTFS identity, but it does not justify reading a large file.
            return saved
    elif 0 < saved["size"] <= tag_identity.FULL_SAMPLE and saved["createdNs"] != "0":
        now, identity = tag_identity._attributes(path, book.parent, False, expected)
        if now != dict(saved, fileId=now["fileId"], sample=None):
            return None
        now["sample"] = tag_identity._sample(path, identity)
        if now["sample"] == saved["sample"]:
            return now
    return None


class MetadataView:
    def __init__(self, folder, rows, folders, watch, rollback_ids, journal, *, writable,
                 previous=None, book=None, cached=None):
        self.folder, self.rows, self.folders = folder, rows, folders
        self.watch, self.journal, self.rollback_ids = watch, journal, rollback_ids
        self.writable = writable
        self.dirty = set()
        self.changed_at = None
        self.report = None
        self.problems = []
        self.root = None
        self.deferred = None
        complete = bool(previous and not previous.pending and not previous.steps)
        self.pending = (book, cached, complete)
        self.steps = None

    def reusable(self, book):
        # A notification-triggered refresh may retain already verified rows.
        # F5 and ordinary navigation always start with fresh identities.
        if not self.root or self.dirty is None:
            return {}
        old = self.root.book
        if (book.raw != old.raw or book.parent.inode != old.parent.inode
                or book.parent.device_id != old.parent.device_id):
            return {}
        return {key: f for key, f in self.root.findings.items()
                if key not in self.dirty and f.status == "ok"}

    def close(self):
        self.pending = None
        self.deferred = None
        if self.watch:
            self.watch.close()
        if self.steps:
            self.steps.close()
            self.steps = None

    def changed(self):
        names = self.watch.poll() if self.watch else set()
        if names is None or names:
            if names is None or self.dirty is None or len(self.dirty) + len(names) > 4096:
                self.dirty = None
            else:
                self.dirty.update(names)
            self.changed_at = time.monotonic()
        return self.changed_at is not None

    def step(self, *, allow_write, limit=48, seconds=0.030):
        updates = []
        self.allow_write = allow_write
        if self.changed():
            # A burst of moves should result in a single reconciliation.
            return dict(updates=[], refresh=time.monotonic() - self.changed_at >= 1.5,
                        delay=500, warnings=[])
        end = time.monotonic() + seconds
        if self.pending:
            self.steps = self._load(*self.pending)
            self.pending = None
        elif not self.steps and self.deferred and allow_write:
            self.steps = self._repair(*self.deferred)
            self.deferred = None
        if self.steps:
            for _ in range(limit):
                try:
                    change = next(self.steps)
                except StopIteration:
                    self.steps = None
                    break
                except OSError as exc:
                    self.problems.append(str(exc))
                    self.steps = None
                    break
                if change:
                    index, tags = change
                    if self.rows[index]["tags"] != tags:
                        self.rows[index]["tags"] = tags
                        updates.append(dict(id=index, tags=tags))
                if time.monotonic() >= end:
                    break
        warnings, self.problems = self.problems[:8], []
        idle = 3000 if self.deferred or (self.watch and self.watch.handle) else 0
        return dict(updates=updates, metadata_check=self.report, warnings=warnings,
                    delay=75 if self.steps else idle, loaded=not self.steps)

    def _load(self, root_book, cached, skip_descendants):
        groups = {self.folder: {}}
        for i, row in enumerate(self.rows):
            path = Path(row["path"])
            group = groups.setdefault(path.parent, {})
            key = os.path.normcase(path.name)
            if key in group:
                raise FileChangedError("Ambiguous names in this folder. Cannot verify metadata.")
            group[key] = i
            if i % 256 == 0:
                yield None
        for folder, indices in groups.items():
            try:
                if folder == self.folder:
                    yield from self._current(indices, root_book, cached)
                elif not skip_descendants:
                    # Recursion only overlays the visible rows. Never clean
                    # another folder or watch it for moves.
                    book = metadata.FolderTags(folder, self.rollback_ids)
                    for key in book.names.keys() & indices.keys():
                        i = indices[key]
                        row = self.rows[i]
                        try:
                            yield i, list(book.tags(Path(row["path"]), self.folders, FileIdentity.from_record(row)))
                        except OSError as exc:
                            if len(self.problems) < 8:
                                self.problems.append(str(exc))
                        yield None
            except OSError as exc:
                if len(self.problems) < 8:
                    self.problems.append(str(exc))
            yield None

    def _current(self, indices, book, cached):
        book = book or metadata.FolderTags(self.folder, self.rollback_ids)
        self.root = inspection = recovery.Inspection(book, deferred=True)
        for key in inspection.walk(cached=cached):
            if key in indices:
                i = indices[key]
                row = self.rows[i]
                yield i, list(inspection.tags(Path(row["path"]), FileIdentity.from_record(row)))
            else:
                yield None
        self.report = inspection.summary()
        self.problems.extend(inspection.errors[:8])
        if (self.folders or not self.writable or inspection.errors or self.report["unavailable"]
                or not book.parent.inode or not book.parent.device_id or self.changed()):
            return
        yield from self._repair(book, indices, inspection)

    def _repair(self, book, indices, inspection):
        lost = []
        counts = Counter()
        for key, finding in inspection.findings.items():
            entry = book.items[finding.name]
            stamp = entry.get("identity")
            if not stamp or entry["kind"] != "file" or not tag_identity.same_parent(stamp, book.parent):
                continue
            counts[_key(stamp, book.stable)] += 1
            if finding.status in ("missing", "archived", "replaced"):
                lost.append((key, finding, stamp))
        if not lost:
            return
        if not self.allow_write:
            self.deferred = (book, indices, inspection)
            return
        candidates = defaultdict(list)
        for n, (key, i) in enumerate(indices.items()):
            row = self.rows[i]
            hint = str(row["inode"]) if book.stable else row["size"]
            if hint in counts:
                candidates[hint].append((key, i))
            if n % 256 == 0:
                yield None
        archive, moves = set(), []
        for key, finding, stamp in lost:
            yield None
            hint = _key(stamp, book.stable)
            choices = candidates[hint]
            if not choices:
                if finding.status == "missing":
                    archive.add(finding.name)
                continue
            if len(choices) != 1 or counts[hint] != 1:
                continue
            target, i = choices[0]
            if target in book.names and not (target == key and finding.name in book.archived):
                continue
            row = self.rows[i]
            path = Path(row["path"])
            expected = FileIdentity.from_record(row)
            if new_stamp := _match(book, path, expected, stamp):
                moves.append((finding.name, i, path, expected, new_stamp))
        if not archive and not moves:
            return
        # Final checks happen before a single atomic write, including the
        # sidecar byte comparison under its lock. Never write file contents.
        for _, _, path, expected, _ in moves:
            ensure_current_regular_file(path, expected)
            yield None
        if not self.allow_write:
            self.deferred = (book, indices, inspection)
            return
        if self.changed():
            return
        with self.journal.open(write=True) as store:
            if store and store.plan:
                return
            ensure_current_directory(self.folder, book.parent)
            if self.changed():
                return
            items = book.items.copy()
            archived = book.archived | archive
            for name, _, path, _, stamp in moves:
                items[path.name] = dict(items.pop(name), identity=stamp)
                archived.discard(name)
            raw = metadata._encode(items, archived)
            metadata._replace(book.path, book.raw, raw)
            book.raw, book.items, book.archived = raw, items, archived
        self.report = dict(self.report, issues=self.report["issues"] - len(archive) - sum(
            inspection.findings[os.path.normcase(name)].status != "archived" for name, *_ in moves))
        for _, i, path, _, _ in moves:
            yield i, sort_tags(items[path.name]["tags"])
