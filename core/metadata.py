"""Portable, per-directory tag files. Keys are immediate child names only."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from core import tag_identity
from core.file_ops import (
    BatchRenameError, FileChangedError, FileIdentity, FileOperationError, RenameOperation,
    ensure_current_directory, ensure_current_regular_file, path_key, preflight_rename,
)
from core.tags import sort_tags

FILENAME = ".tagexplorer.json"
_LIMIT = 32 * 1024 * 1024
_LOCK = FILENAME + ".lock"
_CHANGED = "Tags changed since they were read. Refresh and try again."


class UnverifiedEntry(FileOperationError):
    """An unresolved association must not be used by any ordinary operation."""


class UnsupportedVersion(ValueError):
    """The document declares a schema this build cannot safely edit."""


def reserved(name: str) -> bool:
    name = name.lower()
    return name in (FILENAME, _LOCK) or (name.startswith(FILENAME + ".") and name.endswith(".tmp"))


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _decode(raw: bytes, archived: set | None = None) -> dict:
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if isinstance(data, dict) and type(data.get("version")) is int and data["version"] not in (1, 2):
        raise UnsupportedVersion(data["version"])
    if (not isinstance(data, dict) or set(data) not in ({"version", "items"}, {"version", "items", "missing"})
            or type(data["version"]) is not int
            or not isinstance(data["items"], dict)):
        raise ValueError
    items = data["items"]
    # One atomic document for live and recoverable entries. Reserve their
    # names together so a replacement cannot silently inherit lost tags.
    if "missing" in data:
        missing = data["missing"]
        if (data["version"] != 2 or not isinstance(missing, dict)
                or items.keys() & missing.keys()):
            raise ValueError
        items.update(missing)
        if archived is not None:
            archived.update(missing)
    fields = {"kind", "tags"} if data["version"] == 1 else {"kind", "tags", "identity"}
    seen = set()
    for name, entry in items.items():
        key = os.path.normcase(name)
        if (not name or key in seen or reserved(name) or name in (".", "..")
                or any(c in name for c in "/\\:\0")
                or not isinstance(entry, dict) or set(entry) != fields
                or entry["kind"] not in ("file", "folder") or not isinstance(entry["tags"], list)
                or not all(isinstance(t, str) and t and t == t.strip() and "\0" not in t
                           for t in entry["tags"])):
            raise ValueError
        seen.add(key)
        if entry.get("identity") is not None:
            tag_identity.validate(entry["identity"], entry["kind"] == "folder")
        elif name in data.get("missing", {}):
            raise ValueError
        name.encode("utf-8")
        for tag in entry["tags"]:
            tag.encode("utf-8")
    return items


def _io_error(path: Path, exc: OSError, *, writing: bool) -> FileOperationError:
    # Report the collection's tag file even when the OS names a temp file or lock.
    code = getattr(exc, "winerror", None)
    if code in (32, 33) or exc.errno == errno.EBUSY or (
            isinstance(exc, FileExistsError) and exc.filename == str(path.with_name(_LOCK))):
        return FileOperationError(
            f"Tag file '{path}' is locked. Close other editors or wait for the current save, then retry.")
    if writing and (code in (39, 112) or exc.errno == errno.ENOSPC):
        return FileOperationError(f"Not enough space to save '{path}'. Free up disk space and retry.")
    if isinstance(exc, PermissionError) or code in (5, 19, 183) or exc.errno == errno.EROFS:
        if writing:
            return FileOperationError(
                f"Cannot write tag file '{path}'. Check folder write access and whether the file or drive is read-only.")
        return FileOperationError(f"Cannot read tag file '{path}'. Check read access and press F5.")
    if writing:
        return FileOperationError(f"Cannot save tag file '{path}': {exc}")
    return FileOperationError(f"Cannot read tag file '{path}': {exc}")


def _read(path: Path) -> bytes | None:
    try:
        return _read_bytes(path)
    except FileOperationError:
        raise
    except OSError as exc:
        raise _io_error(path, exc, writing=False) from exc


def _read_bytes(path: Path) -> bytes | None:
    ensure_current_directory(path.parent)
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    identity = ensure_current_regular_file(path)
    if identity.size > _LIMIT:
        raise FileOperationError(f"Tag file '{path}' exceeds 32 MiB. Restore a smaller backup and press F5.")
    with path.open("rb") as source:
        raw = source.read(identity.size + 1)
    ensure_current_regular_file(path, identity)
    if len(raw) != identity.size:
        raise FileChangedError(_CHANGED)
    return raw


def _hide(path: Path) -> None:
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel.SetFileAttributesW(str(path), path.stat().st_file_attributes | 2):
            raise ctypes.WinError(ctypes.get_last_error())


def _replace(path: Path, expected: bytes | None, data: bytes | None) -> None:
    try:
        _atomic_replace(path, expected, data)
    except FileOperationError:
        raise
    except OSError as exc:
        raise _io_error(path, exc, writing=True) from exc


def _atomic_replace(path: Path, expected: bytes | None, data: bytes | None) -> None:
    # Serialize cooperating writers and recheck the entire document under the
    # lock. Never open an existing (possibly unrelated) tag file for truncation.
    lock = path.with_name(_LOCK)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_TEMPORARY", 0)
    fd = os.open(lock, flags, 0o600)
    try:
        if _read(path) != expected:
            raise FileChangedError(_CHANGED)
        # Atomic replacement of a read-only target can fail with
        # ERROR_ALREADY_EXISTS on exFAT instead of ACCESS_DENIED on NTFS.
        if (expected is not None and os.name == "nt"
                and path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY):
            raise FileOperationError(
                f"Tag file '{path}' is read-only. To edit it, clear Read-only in Properties and retry.")
        if data is None:
            path.unlink()
            return
        output = tempfile.NamedTemporaryFile(dir=path.parent, prefix=FILENAME + ".", suffix=".tmp", delete=False)
        temp = Path(output.name)
        try:
            with output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            _hide(temp)
            if _read(path) != expected:
                raise FileChangedError(_CHANGED)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    finally:
        os.close(fd)
        if os.name != "nt":
            lock.unlink(missing_ok=True)


class RollbackIds:
    """Session-only corrections when a locked sidecar prevented an ID update."""

    def __init__(self):
        self._folders = {}

    def remember(self, book: FolderTags, changes: dict) -> None:
        if not book.raw or book.stable:
            return
        key = path_key(book.path)
        digest = hashlib.sha256(book.raw).digest()
        if key not in self._folders or self._folders[key][0] != digest:
            self._folders[key] = (digest, {})
        self._folders[key][1].update(changes)

    def restore(self, book: FolderTags) -> None:
        if not self._folders:
            return
        key = path_key(book.path)
        if key not in self._folders:
            return
        digest, ids = self._folders[key]
        if not book.raw or hashlib.sha256(book.raw).digest() != digest:
            del self._folders[key]
            return
        for name, file_id in ids.items():
            if identity := book.items.get(name, {}).get("identity"):
                identity["fileId"] = file_id


class FolderTags:
    def __init__(self, folder: Path, rollback_ids: RollbackIds | None = None):
        self.path = folder / FILENAME
        self.raw = _read(self.path)
        self.archived = set()
        try:
            self.items = {} if self.raw is None else _decode(self.raw, self.archived)
        except UnsupportedVersion as exc:
            raise FileOperationError(
                f"Unsupported tag file version {exc} in '{self.path}'. Open it in a compatible version of TagExplorer.") from exc
        except (ValueError, RecursionError) as exc:
            raise FileOperationError(
                f"Invalid tag file '{self.path}'. Keep a copy, repair the JSON or restore a backup, then press F5.") from exc
        self.names = {os.path.normcase(name): name for name in self.items}
        self.parent = ensure_current_directory(folder)
        self._stable = None
        self.rollback_ids = rollback_ids
        if rollback_ids:
            rollback_ids.restore(self)

    @property
    def stable(self) -> bool:
        if self._stable is None:
            self._stable = tag_identity.stable_ids(self.path.parent)
        return self._stable

    def status(self, path: Path, directory: bool, expected: FileIdentity | None = None) -> str:
        name = self.names.get(os.path.normcase(path.name))
        if name is None:
            return "untagged"
        status = tag_identity.classify(path, self.parent, self.stable, self.items[name], directory, expected)
        if name in self.archived and status in ("ok", "copy"):
            return "replaced"
        return status

    def tags(self, path: Path, directory: bool, expected: FileIdentity | None = None) -> tuple[str, ...]:
        name = self.names.get(os.path.normcase(path.name))
        if name is None:
            return ()
        item = self.items[name]
        if self.status(path, directory, expected) in ("kind", "replaced"):
            raise UnverifiedEntry(f"Check metadata in the parent folder before editing '{path}'.")
        return tuple(sort_tags(item["tags"]))

    def check(self, op: TagEdit) -> None:
        if self.tags(op.source, op.is_directory, op.expected) != op.before:
            raise FileChangedError(_CHANGED)
        if (path_key(op.source) != path_key(op.target)
                and os.path.normcase(op.target.name) in self.names):
            raise FileOperationError(f"Tag entry already exists for '{op.target.name}'.")

    def remove(self, path: Path) -> None:
        name = self.names.pop(os.path.normcase(path.name), None)
        if name is not None:
            del self.items[name]
            self.archived.discard(name)

    def apply(self, op: TagEdit) -> None:
        self.remove(op.source)
        if op.after:
            self.names[os.path.normcase(op.target.name)] = op.target.name
            identity = tag_identity.capture(op.source, self.parent, op.is_directory, op.expected)
            self.items[op.target.name] = dict(kind="folder" if op.is_directory else "file",
                                              tags=op.after, identity=identity)

    def save(self) -> bytes | None:
        new = _encode(self.items, self.archived)
        if new != self.raw:
            _replace(self.path, self.raw, new)
        return new


def _encode(items: dict, archived=()) -> bytes | None:
    if not items:
        return None
    # Untouched legacy entries stay unverified. Never bless a possibly
    # unrelated replacement just because a neighbouring tag was edited.
    entries = {name: {"identity": None, **item} for name, item in items.items()}
    document = dict(version=2, items=entries)
    if archived:
        document["missing"] = {name: entries.pop(name) for name in sorted(archived)}
    data = json.dumps(document, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    if len(data) > _LIMIT:
        raise FileOperationError("The tag file would exceed 32 MiB. Reduce the number or length of tags in this folder.")
    return data


class Catalog:
    """Read each folder at most once per scan, review or commit."""

    def __init__(self, rollback_ids: RollbackIds | None = None):
        self.rollback_ids = rollback_ids
        self.folders = {}
        self.errors = {}

    def for_item(self, path: Path) -> FolderTags:
        return self.folder(path.parent)

    def folder(self, path: Path) -> FolderTags:
        key = path_key(path)
        if key in self.errors:
            raise FileOperationError(self.errors[key])
        if key not in self.folders:
            try:
                self.folders[key] = FolderTags(path, self.rollback_ids)
            except OSError as exc:
                self.errors[key] = str(exc)
                raise
        return self.folders[key]


@dataclass(frozen=True, slots=True)
class TagEdit(RenameOperation):
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()


def execute(ops: list[TagEdit], rename: Callable, *, names_first: bool,
            rollback_ids: RollbackIds | None = None, journal=None) -> None:
    """Keep at least one copy of migrating tags throughout a successful commit."""
    catalog = Catalog(rollback_ids)
    changed = {}
    renames = []
    saved = []
    try:
        for op in ops:
            preflight_rename(op)
            folder = catalog.for_item(op.source)
            folder.check(op)
            moving = op.source.name != op.target.name
            if moving:
                renames.append(op)
            if op.before != op.after or (moving and op.before):
                folder.apply(op)
                changed[path_key(folder.path)] = folder

        if journal:
            journal.start(ops, changed.values(), names_first)

        def write():
            for folder in changed.values():
                saved.append((folder, folder.save()))

        def update_ids(completed):
            # exFAT can allocate a different directory slot. Only use IDs
            # verified by safe_rename via the held Windows handle.
            dirty = set()
            for op, current in completed:
                if op.after and (not op.expected or current.inode != op.expected.inode):
                    folder = catalog.for_item(op.source)
                    folder.items[op.target.name]["identity"]["fileId"] = str(current.inode)
                    dirty.add(folder)
            for i, (folder, written) in enumerate(saved):
                if folder in dirty:
                    data = _encode(folder.items, folder.archived)
                    if journal:
                        journal.allow(folder.path, data)
                    _replace(folder.path, written, data)
                    saved[i] = (folder, data)

        if names_first and renames:
            # Remove metadata only after every destination name exists.
            rename(renames, finalize=write)
        else:
            write()
            if renames:
                rename(renames, verified=update_ids)
    except (OSError, ValueError) as exc:
        error = exc if isinstance(exc, BatchRenameError) else BatchRenameError(str(exc))
        # If a reverse rename failed, the destination may be the only remaining
        # copy of the migrated tags. Keep those entries alongside the originals.
        keep = {}
        for op in error.unrestored:
            if isinstance(op, TagEdit) and op.after and path_key(op.source) != path_key(op.target):
                key = path_key(op.target.parent)
                keep.setdefault(key, {})[op.target.name] = op.expected
        restored = {}
        for path, current in error.restored.items():
            restored.setdefault(path_key(path.parent), {})[path.name] = current
        # In the names-first direction the failed write may have left the
        # original JSON untouched. A reverse exFAT rename still changed IDs.
        if names_first and rollback_ids:
            for key, entries in restored.items():
                rollback_ids.remember(catalog.folders[key], {
                    name: str(current.inode) for name, current in entries.items()
                })
        for folder, written in reversed(saved):
            try:
                original = folder.raw
                parent = path_key(folder.path.parent)
                names = keep.get(parent, {})
                if names or parent in restored:
                    items = _decode(original) if original else {}
                    updated = False
                    for name, current in restored.get(parent, {}).items():
                        identity = items.get(name, {}).get("identity")
                        if identity and identity["fileId"] != str(current.inode):
                            identity["fileId"] = str(current.inode)
                            updated = True
                    for name, current in names.items():
                        items[name] = folder.items[name]
                        if current:
                            items[name]["identity"]["fileId"] = str(current.inode)
                    if names or updated:
                        original = _encode(items, folder.archived)
                if original != written:
                    if journal:
                        journal.allow(folder.path, original)
                    _replace(folder.path, written, original)
            except OSError as failure:
                error.rollback_errors.append(f"Could not restore tag file '{folder.path}': {failure}")
        if error is exc:
            raise
        raise error from exc
