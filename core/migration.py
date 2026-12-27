"""One durable, profile-local migration. Disk state decides what remains to do."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from core import metadata, tag_identity
from core.cache import FileCache, HAS_CIPHER, _quote_sqlcipher_key, sqlite_engine
from core.file_ops import (
    FileChangedError, FileIdentity, FileOperationError, RenameOperation, ensure_current_directory,
    ensure_current_regular_file, path_key, preflight_rename, safe_rename, validate_filename,
)
from core.tags import parse_tags, sort_tags

_PENDING = "Resolve the interrupted tag migration first."
_INVALID = "Cannot read the migration journal. The original journal was kept."
_EXPIRED = "Migration state changed. Review it again."
_CHANGED = "The item changed after migration started."
_BLOCKED = "Resolve the conflicts and check the migration again."


def _digest(raw: bytes | None) -> str:
    return "-" if raw is None else hashlib.sha256(raw).hexdigest()


def _text(raw):
    return None if raw is None else raw.decode("utf-8")


def _raw(text):
    return None if text is None else text.encode("utf-8")


def _contents(path: Path, expected: FileIdentity) -> str:
    """An exFAT rename can invalidate the ID. Check all bytes for this batch."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    ensure_current_regular_file(path, expected)
    return digest.hexdigest()


def _plan(ops, books, names_first, rename=False):
    groups = {}
    for book in books:
        parent = book.path.parent
        groups[path_key(parent)] = dict(
            path=str(parent), volume=str(book.parent.device_id), parentId=str(book.parent.inode),
            stable=book.stable, before=_text(book.raw),
            after=_text(metadata._encode(book.items, book.archived)), items=[])
    for op in ops:
        if rename and not op.before:
            # No sidecar change to recover for an ordinary untagged rename.
            continue
        group = groups[path_key(op.source.parent)]
        preflight_rename(op)
        stamp = tag_identity.capture(op.source, ensure_current_directory(op.source.parent),
                                     op.is_directory, op.expected)
        digest = None
        if not op.is_directory and not group["stable"]:
            digest = _contents(op.source, op.expected)
        group["items"].append(dict(source=op.source.name, target=op.target.name,
                                   directory=op.is_directory, identity=stamp, digest=digest))
    direction = "rename" if rename else "to_names" if names_first else "to_metadata"
    return dict(version=1, id=uuid4().hex, direction=direction,
                folders=list(groups.values()))


def _entries(raw, archived=None):
    if raw is None:
        return {}
    return {os.path.normcase(name): {"identity": None, **entry}
            for name, entry in metadata._decode(raw, archived).items()}


def _validate(plan):
    if (type(plan["version"]) is not int or plan["version"] != 1
            or plan["direction"] not in ("to_names", "to_metadata", "rename")
            or not isinstance(plan["id"], str) or not plan["folders"]):
        raise ValueError
    paths, directories = set(), set()
    for group in plan["folders"]:
        folder = Path(group["path"])
        key = path_key(folder)
        if not folder.is_absolute() or ".." in folder.parts or key in paths or not group["items"]:
            raise ValueError
        paths.add(key)
        if type(group["stable"]) is not bool:
            raise ValueError
        archived, remaining = set(), set()
        before = _entries(_raw(group["before"]), archived)
        after = _entries(_raw(group["after"]), remaining)
        if archived != remaining:
            raise ValueError
        inactive = {os.path.normcase(n) for n in archived}
        names = set()
        for item in group["items"]:
            if type(item["directory"]) is not bool:
                raise ValueError
            tag_identity.validate(item["identity"], item["directory"])
            if (item["identity"]["volume"], item["identity"]["parentId"]) != (group["volume"], group["parentId"]):
                raise ValueError
            if not group["stable"] and not item["directory"] and not item["digest"]:
                raise ValueError
            pair = set()
            for name in {item["source"], item["target"]}:
                validate_filename(name)
                if metadata.reserved(name) or os.path.normcase(name) in names or os.path.normcase(name) in inactive:
                    raise ValueError
                pair.add(os.path.normcase(name))
                if item["directory"]:
                    directories.add(path_key(folder / name))
            names.update(pair)
            source, target = os.path.normcase(item["source"]), os.path.normcase(item["target"])
            old = before.pop(source, None)
            new = after.pop(target, None)
            kind = "folder" if item["directory"] else "file"
            if old and old["kind"] != kind:
                raise ValueError
            original = parse_tags(item["source"])
            merged = sort_tags([*original, *(old["tags"] if old else [])])
            tagged = sort_tags(parse_tags(item["target"]))
            if plan["direction"] == "rename":
                if (not old or not new or item["source"] == item["target"] or new["kind"] != kind
                        or sort_tags(old["tags"]) != new["tags"] or new["identity"] != item["identity"]):
                    raise ValueError
            elif plan["direction"] == "to_names":
                if not old or new or tagged != merged:
                    raise ValueError
            elif (not original or tagged or not new or new["kind"] != kind
                  or new["tags"] != merged or new["identity"] != item["identity"]):
                raise ValueError
        # Never let a damaged plan clear unrelated tag entries.
        if before != after:
            raise ValueError
    for group in plan["folders"]:
        folder = Path(group["path"])
        if any(path_key(p) in directories for p in (folder, *folder.parents)):
            raise ValueError


class Journal:
    """Separate from the rebuildable scan database, using its encryption settings."""

    def __init__(self, cache_path: Path):
        self.path = cache_path.with_name("tag-migration.db")
        self._empty = None

    @contextmanager
    def open(self, *, create=False, write=False):
        if write:
            self._empty = None
        try:
            self.path.lstat()
        except FileNotFoundError:
            if not create:
                yield None
                return
        else:
            ensure_current_regular_file(self.path)
        db = None
        try:
            db = sqlite_engine.connect(str(self.path), timeout=1)
            if HAS_CIPHER:
                db.execute("PRAGMA key = " + _quote_sqlcipher_key(FileCache._STATIC_KEY))
            if write:
                # Keep the lock across durable checkpoints until the worker
                # finishes or exits. A second process cannot replay a live plan.
                db.execute("PRAGMA locking_mode=EXCLUSIVE")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN EXCLUSIVE")
                db.execute("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY CHECK(id=1), plan TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS versions (folder TEXT, digest TEXT, PRIMARY KEY(folder,digest))")
                db.commit()
            yield Store(db)
        except sqlite_engine.DatabaseError as exc:
            raise FileOperationError("Migration journal is busy or unreadable. Try again.") from exc
        finally:
            if db is not None:
                db.close()

    def pending(self) -> bool:
        # Skip SQLCipher setup on ordinary scans. This is only a display
        # hint. Writes always acquire the actual lock and re-read the plan.
        try:
            stat = self.path.lstat()
        except FileNotFoundError:
            return False
        marker = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if marker == self._empty:
            return False
        with self.open() as store:
            pending = bool(store and store.plan)
        if not pending and stat.st_mtime_ns % 2_000_000_000:
            self._empty = marker
        return pending


class Store:
    def __init__(self, db):
        self.db = db
        self.started = False
        self.rename = False
        self.plan = None
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending'").fetchone():
            return
        row = db.execute("SELECT plan FROM pending WHERE id=1").fetchone()
        if row:
            try:
                self.plan = json.loads(row[0], object_pairs_hook=metadata._unique)
                _validate(self.plan)
            except (KeyError, AttributeError, TypeError, ValueError, RecursionError, OSError) as exc:
                raise FileOperationError(_INVALID) from exc

    def guard(self, paths, *, migration=False):
        if self.plan:
            parents = set()
            moving = set()
            for group in self.plan["folders"]:
                folder = Path(group["path"])
                parents.add(path_key(folder))
                parents.update(path_key(ancestor) for ancestor in folder.parents)
                for item in group["items"]:
                    if item["directory"]:
                        moving.update(path_key(folder / item[key]) for key in ("source", "target"))
            affected = {path_key(Path(g["path"])) for g in self.plan["folders"]}
            if migration or any(path_key(p.parent) in affected or path_key(p) in parents
                                or any(path_key(a) in moving for a in p.parents) for p in paths):
                raise FileOperationError(_PENDING)

    def start(self, ops, books, names_first):
        if self.plan:
            raise FileOperationError(_PENDING)
        plan = _plan(ops, books, names_first, self.rename)
        _validate(plan)
        with self.db:
            self.db.execute("INSERT INTO pending VALUES (1, ?)", (json.dumps(plan, ensure_ascii=False),))
        self.plan = plan
        self.started = True

    def allow(self, path: Path, raw: bytes | None):
        # Record exact intermediate images before replacing the JSON, including
        # verified exFAT ID corrections and partial automatic rollbacks.
        try:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO versions VALUES (?,?)", (path_key(path), _digest(raw)))
        except sqlite_engine.DatabaseError as exc:
            raise FileOperationError("Could not save migration progress.") from exc

    def finish(self):
        try:
            with self.db:
                self.db.execute("DELETE FROM versions")
                self.db.execute("DELETE FROM pending")
        except sqlite_engine.DatabaseError as exc:
            raise FileOperationError("Could not save migration progress.") from exc
        self.plan = None

    def inspect(self):
        if not self.plan:
            raise FileOperationError(_EXPIRED)
        return Review(self.plan, set(self.db.execute("SELECT folder,digest FROM versions")))


def _present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


@dataclass(frozen=True)
class Position:
    path: Path
    identity: FileIdentity
    stamp: dict


def _position(folder, parent, group, item):
    source, target = folder / item["source"], folder / item["target"]
    exists = _present(source)
    if path_key(source) != path_key(target) and exists == _present(target):
        raise FileChangedError("Both names are occupied." if exists else "Neither name was found.")
    path = source if exists else target
    if source.name != target.name and path_key(source) == path_key(target):
        path = target if source.resolve(strict=True).name == target.name else source
    directory = item["directory"]
    identity = ensure_current_directory(path) if directory else ensure_current_regular_file(path)
    if path.resolve(strict=True).name != path.name:
        raise FileChangedError(_CHANGED)
    stamp = tag_identity.capture(path, parent, directory, identity)
    saved = item["identity"]
    if group["stable"]:
        if stamp != saved:
            raise FileChangedError(_CHANGED)
    elif (stamp != dict(saved, fileId=stamp["fileId"])
          or (not directory and _contents(path, identity) != item["digest"])):
        raise FileChangedError(_CHANGED)
    return Position(path, identity, stamp)


def _image(group, goal, positions):
    """Preserve the original bytes, including legacy v1 formatting, when possible."""
    raw = _raw(group[goal])
    if raw is None or group["stable"]:
        return raw
    archived = set()
    items = metadata._decode(raw, archived)
    index = {os.path.normcase(name): entry for name, entry in items.items()}
    changed = False
    for item, position in zip(group["items"], positions):
        name = item["source" if goal == "before" else "target"]
        saved = index.get(os.path.normcase(name), {}).get("identity")
        if (saved and saved["volume"] == group["volume"] and saved["parentId"] == group["parentId"]
                and saved["fileId"] != position.stamp["fileId"]):
            saved["fileId"] = position.stamp["fileId"]
            changed = True
    return metadata._encode(items, archived) if changed else raw


class Review:
    """A read-only preview. No path or journal data is accepted back from the UI."""

    def __init__(self, plan, versions):
        self.plan = plan
        self.rows = []
        self.states = []
        self.blocked = False
        for group in plan["folders"]:
            folder = Path(group["path"])
            path = folder / metadata.FILENAME
            try:
                parent = ensure_current_directory(folder)
                if (not tag_identity.same_parent(group, parent) or folder.resolve(strict=True) != folder
                        or tag_identity.stable_ids(folder) != group["stable"]):
                    raise FileChangedError("The original migration folder is unavailable or was replaced.")
                raw = metadata._read(path)
                if (raw not in (_raw(group["before"]), _raw(group["after"]))
                        and (path_key(path), _digest(raw)) not in versions):
                    raise FileChangedError("The tag file was edited outside the migration.")
            except OSError as exc:
                self.blocked = True
                self.rows.append(dict(folder=str(folder), error=str(exc), count=len(group["items"])))
                continue
            positions = []
            self.states.append((raw, positions))
            originals = _entries(_raw(group["before"]))
            destinations = _entries(_raw(group["after"]))
            actual = _entries(raw)
            for item in group["items"]:
                source = os.path.normcase(item["source"])
                target = os.path.normcase(item["target"])
                tags = originals.get(source, {}).get("tags", [])
                row = dict(folder=str(folder), source=item["source"], target=item["target"],
                           tags=tags if plan["direction"] == "rename" else sort_tags([*tags, *parse_tags(item["source"])]))
                try:
                    position = _position(folder, parent, group, item)
                    positions.append(position)
                    row.update(current=position.path.name)
                    row["status"] = "partial"
                    for key, entries, status in ((target, destinations, "done"), (source, originals, "pending")):
                        if plan["direction"] == "rename" and position.path.name != item["target" if status == "done" else "source"]:
                            continue
                        if os.path.normcase(position.path.name) != key:
                            continue
                        expected = entries.get(key)
                        if expected and not group["stable"]:
                            stamp = expected.get("identity")
                            if stamp and stamp["volume"] == group["volume"] and stamp["parentId"] == group["parentId"]:
                                expected = dict(expected, identity=dict(stamp, fileId=position.stamp["fileId"]))
                        if actual.get(key) == expected and not ({source, target} - {key}).intersection(actual):
                            row["status"] = status
                            break
                except OSError as exc:
                    self.blocked = True
                    row.update(error=str(exc))
                self.rows.append(row)

    def apply(self, store: Store, goal: str):
        if goal not in ("before", "after") or self.blocked:
            raise FileOperationError(_BLOCKED)
        fresh = store.inspect()
        if fresh.blocked or fresh.plan != self.plan or fresh.states != self.states:
            raise FileChangedError(_EXPIRED)
        names_first = (self.plan["direction"] == "to_names") == (goal == "after")
        moves = []
        for group, (raw, positions) in zip(self.plan["folders"], self.states):
            folder = Path(group["path"])
            path = folder / metadata.FILENAME
            parent = ensure_current_directory(folder)
            if not tag_identity.same_parent(group, parent) or metadata._read(path) != raw:
                raise FileChangedError(_EXPIRED)

            def write(expected):
                image = _image(group, goal, positions)
                if image != expected:
                    store.allow(path, image)
                    metadata._replace(path, expected, image)
                return image

            if not names_first:
                raw = write(raw)
            for i, (item, position) in enumerate(zip(group["items"], positions)):
                target = folder / item["target" if goal == "after" else "source"]
                if target.name == position.path.name:
                    continue
                if _position(folder, parent, group, item) != position:
                    raise FileChangedError(_EXPIRED)
                op = RenameOperation(position.path, target, position.identity, item["directory"])
                current = safe_rename(op)
                positions[i] = Position(target, current, dict(position.stamp, fileId=str(current.inode)))
                if op.is_directory:
                    moves.append(dict(source=str(op.source), target=str(target)))
            write(raw)
        result = store.inspect()
        status = "done" if goal == "after" else "pending"
        if result.blocked or any(row["status"] != status for row in result.rows):
            raise FileChangedError(_EXPIRED)
        store.finish()
        return moves
