"""Safer filesystem operations for UI actions."""

from __future__ import annotations

import errno
import hashlib
import os
import stat as stat_module
import uuid
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

from core.tags import split_filename


INVALID_FILENAME_CHARS = frozenset('<>:"/\\|?*')
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
MAX_WINDOWS_LEGACY_PATH = 260


_Value = TypeVar("_Value")


class PathMap(MutableMapping[Path, _Value]):
    """Keep original paths but compare them like rename targets.

    WindowsPath uses Unicode lower(), which can turn one character into two.
    NTFS can store both spellings (for example İ.txt and i + combining dot).
    """

    def __init__(self) -> None:
        self._items: dict[str, tuple[Path, _Value]] = {}

    def __getitem__(self, path: Path) -> _Value:
        return self._items[path_key(path)][1]

    def __setitem__(self, path: Path, value: _Value) -> None:
        self._items[path_key(path)] = (path, value)

    def __delitem__(self, path: Path) -> None:
        del self._items[path_key(path)]

    def __iter__(self) -> Iterator[Path]:
        return (path for path, _ in self._items.values())

    def __len__(self) -> int:
        return len(self._items)


class FileOperationError(OSError):
    """Base class for user-facing filesystem operation failures."""


class FilenameValidationError(ValueError):
    """Raised when a filename cannot be used safely."""


class FileChangedError(FileOperationError):
    """Raised when the selected file no longer matches the scan snapshot."""


class TargetExistsError(FileOperationError):
    """Raised when a rename target already exists."""


class RenamePostcheckError(FileOperationError):
    """The OS rename succeeded, but its result could not be verified."""

    def __init__(self, source: Path, target: Path, identity: "FileIdentity", cause: Exception) -> None:
        super().__init__(
            f"Rename completed from '{source}' to '{target}', but the result could not be verified: {cause}"
        )
        self.identity = identity


@dataclass(frozen=True, slots=True)
class FileIdentity:
    """A small lstat snapshot used to detect stale scan records."""

    size: int | None = None
    modified_time_ns: int | None = None
    device_id: int | None = None
    inode: int | None = None
    mode: int | None = None
    is_symlink: bool | None = None
    is_reparse_point: bool | None = None
    content_digest: bytes | None = None
    full_digest: bool = False

    @classmethod
    def from_stat(cls, stat_result: os.stat_result) -> "FileIdentity":
        return cls(
            size=getattr(stat_result, "st_size", None),
            modified_time_ns=getattr(
                stat_result,
                "st_mtime_ns",
                int(getattr(stat_result, "st_mtime", 0) * 1_000_000_000),
            ),
            device_id=getattr(stat_result, "st_dev", None),
            inode=getattr(stat_result, "st_ino", None),
            mode=getattr(stat_result, "st_mode", None),
            is_symlink=stat_module.S_ISLNK(stat_result.st_mode),
            is_reparse_point=_is_windows_reparse_point(stat_result),
        )

    @classmethod
    def from_record(cls, record: dict[str, Any] | None) -> "FileIdentity | None":
        if not record:
            return None
        return cls(
            size=_optional_int(record.get("size")),
            modified_time_ns=_optional_int(record.get("modified_time_ns")),
            device_id=_optional_int(record.get("device_id")),
            inode=_optional_int(record.get("inode")),
            mode=_optional_int(record.get("mode")),
            is_symlink=_optional_bool(record.get("is_symlink")),
            is_reparse_point=_optional_bool(record.get("is_reparse_point")),
        )

    def matches(self, current: "FileIdentity") -> bool:
        comparisons = (
            (self.device_id, current.device_id),
            (self.inode, current.inode),
            (self.size, current.size),
            (self.content_digest, current.content_digest),
            (self.modified_time_ns, current.modified_time_ns),
            (self.mode, current.mode),
            (self.is_symlink, current.is_symlink),
            (self.is_reparse_point, current.is_reparse_point),
        )
        known = [(expected, actual) for expected, actual in comparisons if expected is not None]
        if not known:
            return True
        return all(expected == actual for expected, actual in known)


def coarse_timestamp(ns: int | None) -> bool:
    # FAT-family volumes can round distinct writes to the same two-second tick.
    return os.name == "nt" and ns is not None and ns % 2_000_000_000 == 0


def snapshot_content(path: Path, identity: FileIdentity, *, full: bool = False) -> FileIdentity:
    """Supplement ambiguous timestamps only for selected files, never a whole scan."""
    if not coarse_timestamp(identity.modified_time_ns):
        return identity
    try:
        with path.open("rb") as stream:
            # A destructive confirmation must also cover changes between samples.
            # Keep ordinary tag operations bounded on large videos and archives.
            block = 256 * 1024
            size = identity.size or 0
            if full:
                digest = hashlib.sha256()
                while chunk := stream.read(block):
                    digest.update(chunk)
            elif size <= block * 3:
                digest = hashlib.sha256(stream.read(block * 3))
            else:
                digest = hashlib.sha256()
                for offset in (0, (size - block) // 2, size - block):
                    stream.seek(offset)
                    digest.update(stream.read(block))
    except OSError as exc:
        raise FileOperationError(f"Could not verify file contents: {exc}") from exc
    return replace(identity, content_digest=digest.digest(), full_digest=full)


@dataclass(frozen=True, slots=True)
class RenameOperation:
    source: Path
    target: Path
    expected: FileIdentity | None = None
    is_directory: bool = False


class BatchRenameError(FileOperationError):
    """Raised when a rename plan fails and rollback may be needed."""

    def __init__(
        self,
        message: str,
        *,
        failed_operation: RenameOperation | None = None,
        rollback_errors: list[str] | None = None,
        restored: Mapping[Path, FileIdentity] | None = None,
        unrestored: list[RenameOperation] | None = None,
    ) -> None:
        super().__init__(message)
        self.failed_operation = failed_operation
        self.rollback_errors = rollback_errors or []
        self.restored = restored or {}
        self.unrestored = unrestored or []


def validate_filename(name: str) -> None:
    """Validate a single path component for cross-platform Windows-safe use."""
    if not name:
        raise FilenameValidationError("Filename cannot be empty.")
    if name in {".", ".."}:
        raise FilenameValidationError("Filename cannot be '.' or '..'.")
    if any(ord(ch) < 32 for ch in name):
        raise FilenameValidationError("Filename cannot contain control characters.")
    invalid_chars = sorted(ch for ch in INVALID_FILENAME_CHARS if ch in name)
    if invalid_chars:
        raise FilenameValidationError(
            "Filename cannot contain: " + " ".join(invalid_chars)
        )
    if name != name.rstrip(" ."):
        raise FilenameValidationError("Filename cannot end with a space or dot.")

    reserved_base = name.split(".", 1)[0].rstrip(" .").upper()
    if reserved_base in WINDOWS_RESERVED_NAMES:
        raise FilenameValidationError(f"'{reserved_base}' is a reserved Windows name.")


def build_target_path(source: Path, new_name: str) -> Path:
    """Build and validate a rename target in the source directory."""
    validate_filename(new_name)
    try:
        target = source.with_name(new_name)
    except ValueError as exc:
        raise FilenameValidationError(str(exc)) from exc
    _validate_path_length(target)
    return target


def unique_path(target_path: Path, reserved_targets: set[str] | None = None, *, is_directory: bool = False) -> Path:
    """Return a validated non-existing sibling path not already reserved by a plan."""
    reserved_targets = reserved_targets or set()
    directory = target_path.parent
    stem, suffix = split_filename(target_path, is_directory=is_directory)
    counter = 2

    while True:
        candidate = directory / f"{stem} ({counter}){suffix}"
        _validate_path_length(candidate)
        key = path_key(candidate)
        if key not in reserved_targets and not candidate.exists():
            return candidate
        counter += 1


def path_key(path: Path) -> str:
    """Return a collision key matching the platform's normal filename semantics."""
    normalized = os.path.normpath(os.fspath(path.absolute()))
    return os.path.normcase(normalized)


def ensure_current_regular_file(path: Path, expected: FileIdentity | None = None) -> FileIdentity:
    """Verify that path still points at the expected regular file."""
    try:
        stat_result = path.lstat()
    except OSError as exc:
        raise FileOperationError(f"File is no longer available: {exc}") from exc

    current = FileIdentity.from_stat(stat_result)
    if current.is_symlink:
        raise FileOperationError("Refusing to operate on a symbolic link.")
    if current.is_reparse_point:
        raise FileOperationError("Refusing to operate on a Windows reparse point.")
    if not stat_module.S_ISREG(stat_result.st_mode):
        raise FileOperationError("Selected path is no longer a regular file.")
    if expected is not None and expected.content_digest is not None:
        current = snapshot_content(path, current, full=expected.full_digest)
    if expected is not None and not expected.matches(current):
        raise FileChangedError("File changed since it was scanned. Refresh and try again.")
    return current


def ensure_current_directory(path: Path, expected: FileIdentity | None = None) -> FileIdentity:
    """Reject replaced, linked or otherwise unsafe directory entries."""
    try:
        current = FileIdentity.from_stat(path.lstat())
    except OSError as exc:
        raise FileOperationError(f"Folder is no longer available: {exc}") from exc
    if current.is_symlink or current.is_reparse_point or not stat_module.S_ISDIR(current.mode):
        raise FileOperationError("Selected path is no longer a safe folder.")
    if expected is not None and not expected.matches(current):
        raise FileChangedError("Folder changed since it was scanned. Refresh and try again.")
    return current


def preflight_rename(operation: RenameOperation, reserved_targets: set[str] | None = None) -> FileIdentity:
    """Validate one rename operation without changing the filesystem."""
    source = operation.source
    target = operation.target
    validate_filename(target.name)
    _validate_path_length(target)
    _ensure_same_directory(source, target)
    identity = (ensure_current_directory if operation.is_directory else ensure_current_regular_file)(source, operation.expected)
    # A case-only rename can change a tag without changing any stat field.
    # Check at both review and execution, including drafts in other folders.
    if os.name == "nt" and operation.expected is not None:
        try:
            actual_name = source.resolve(strict=True).name
        except OSError as exc:
            raise FileOperationError(f"File is no longer available: {exc}") from exc
        if actual_name != source.name:
            raise FileChangedError("Name changed since it was scanned. Review the current name first.")

    source_key = path_key(source)
    target_key = path_key(target)
    if reserved_targets is not None and target_key in reserved_targets:
        raise TargetExistsError(f"Rename target is already used by this batch: {target.name}")

    if source_key == target_key:
        return identity

    try:
        target.lstat()
    except FileNotFoundError:
        return identity
    except OSError as exc:
        raise FileOperationError(f"Could not check target '{target.name}': {exc}") from exc

    raise TargetExistsError(f"A file named '{target.name}' already exists.")


@contextmanager
def _rename_handle(path: Path, identity: FileIdentity):
    """Follow an entry across a Windows rename, even if exFAT moves its directory slot."""
    if os.name != "nt":
        yield None
        return

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    # FILE_READ_ATTRIBUTES, share read/write/delete, OPEN_EXISTING.
    # BACKUP_SEMANTICS permits directories. OPEN_REPARSE_POINT avoids following links.
    handle = create(str(path), 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    try:
        before = os.fstat(fd)
        if (before.st_dev, before.st_ino) != (identity.device_id, identity.inode):
            raise FileChangedError("File changed since it was scanned. Refresh and try again.")
        yield fd
    finally:
        os.close(fd)


def safe_rename(operation: RenameOperation) -> FileIdentity:
    """Rename without overwriting, returning the verified identity for rollback."""
    source = operation.source
    target = operation.target
    identity = preflight_rename(operation)
    if os.fspath(source) == os.fspath(target):
        return identity

    try:
        with _rename_handle(source, identity) as fd:
            if os.name == "nt":
                if path_key(source) == path_key(target) and source.name != target.name:
                    _rename_case_only_windows(source, target)
                else:
                    os.rename(source, target)
            elif operation.is_directory:
                _rename_directory_no_overwrite_posix(source, target)
            else:
                _rename_no_overwrite_posix(source, target)

            try:
                # Only the held source handle may supply a new ID. Never adopt the
                # identity of a replacement found at the destination by path.
                if fd is not None:
                    identity = replace(identity, inode=os.fstat(fd).st_ino)
                check = ensure_current_directory if operation.is_directory else ensure_current_regular_file
                return check(target, identity)
            except OSError as exc:
                raise RenamePostcheckError(source, target, identity, exc) from exc
    except FileOperationError:
        raise
    except FileExistsError as exc:
        raise TargetExistsError(f"A file named '{target.name}' already exists.") from exc
    except OSError as exc:
        raise FileOperationError(f"Could not rename file: {exc}") from exc


def execute_rename_plan(
    operations: list[RenameOperation], *, finalize: Callable[[], None] | None = None,
    verified: Callable[[list[tuple[RenameOperation, FileIdentity]]], None] | None = None,
) -> None:
    """Execute an all-or-rollback rename plan."""
    directory_sources = [op.source for op in operations if op.is_directory]
    directory_keys = {path_key(source) for source in directory_sources}
    if any(path_key(parent) in directory_keys for source in directory_sources for parent in source.parents):
        raise BatchRenameError("Cannot edit a folder and its descendant together. Edit them separately.")
    reserved_targets: set[str] = set()
    for operation in operations:
        try:
            preflight_rename(operation, reserved_targets)
        except (FileOperationError, FilenameValidationError) as exc:
            raise BatchRenameError(str(exc), failed_operation=operation) from exc
        source_key = path_key(operation.source)
        target_key = path_key(operation.target)
        if source_key != target_key:
            reserved_targets.add(target_key)

    completed: list[tuple[RenameOperation, FileIdentity]] = []
    try:
        for operation in operations:
            identity = safe_rename(operation)
            completed.append((operation, identity))
        if verified:
            verified(completed)
        if finalize:
            finalize()
    except (OSError, ValueError) as exc:
        if isinstance(exc, RenamePostcheckError):
            completed.append((operation, exc.identity))
        rollback_errors: list[str] = []
        unrestored = []
        restored = PathMap[FileIdentity]()
        for done, identity in reversed(completed):
            rollback = RenameOperation(done.target, done.source, identity, done.is_directory)
            try:
                # On exFAT even the reverse move can allocate a new slot.
                # Only trust the identity checked via the held rename handle.
                restored[done.source] = safe_rename(rollback)
            except (FileOperationError, FilenameValidationError) as rollback_exc:
                # The verified destination can have a different ID on exFAT.
                unrestored.append(replace(done, expected=identity))
                rollback_errors.append(f"Could not restore '{done.target}' to '{done.source}': {rollback_exc}")
        message = str(exc)
        if completed and not rollback_errors:
            message += "\nCompleted changes were restored to their original names."
        raise BatchRenameError(
            message,
            failed_operation=operation,
            rollback_errors=rollback_errors,
            restored=restored,
            unrestored=unrestored,
        ) from exc


def safe_delete(path: Path, expected: FileIdentity | None = None) -> None:
    """Delete one regular file, refusing stale paths and directory-like objects."""
    ensure_current_regular_file(path, expected)
    try:
        if os.name == "nt":
            _delete_to_recycle_bin_windows(path)
        else:
            path.unlink()
    except OSError as exc:
        raise FileOperationError(f"Could not delete file: {exc}") from exc

    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError:
        return
    raise FileOperationError("Delete operation reported success, but the file still exists.")


def _rename_case_only_windows(source: Path, target: Path) -> None:
    temp = _temporary_sibling_path(source)
    os.rename(source, temp)
    try:
        os.rename(temp, target)
    except OSError as exc:
        try:
            os.rename(temp, source)
        except OSError as restore_exc:
            raise FileOperationError(
                f"Rename failed: {exc}. Could not restore the original name: {restore_exc}. "
                f"The item may remain at '{temp}'; check that location before retrying."
            ) from restore_exc
        raise


def _rename_no_overwrite_posix(source: Path, target: Path) -> None:
    try:
        os.link(source, target, follow_symlinks=False)
    except TypeError:
        os.link(source, target)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise FileExistsError(os.fspath(target)) from exc
        raise

    try:
        source.unlink()
    except OSError:
        try:
            target.unlink()
        except OSError:
            pass
        raise


def _rename_directory_no_overwrite_posix(source: Path, target: Path) -> None:
    # renameat2 is atomic and refuses to replace an existing directory.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError("Safe directory rename is unavailable on this platform.")
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), os.fspath(target))

def _temporary_sibling_path(source: Path) -> Path:
    # Leave room for the terminating NUL even in deeply nested folders.
    room = MAX_WINDOWS_LEGACY_PATH - _windows_length(source.with_name("x"))
    if room < 1:
        raise FilenameValidationError("No room for a temporary rename path.")
    for _ in range(100):
        token = uuid.uuid4().hex
        name = f".texplorer-rename-{token}.tmp"
        candidate = source.with_name(name if len(name) <= room else token[:room])
        if not candidate.exists():
            _validate_path_length(candidate)
            return candidate
    raise FileOperationError("Could not allocate a temporary rename path.")


def _delete_to_recycle_bin_windows(path: Path) -> None:
    from ctypes import wintypes
    import ctypes

    shell32 = ctypes.windll.shell32
    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_NOERRORUI = 0x0400
    FOF_SILENT = 0x0004

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    source = str(path) + "\0\0"
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = source
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    result = shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0:
        raise OSError(f"Windows delete failed (code {result}).")
    if op.fAnyOperationsAborted:
        raise OSError("Delete operation was cancelled.")


def _ensure_same_directory(source: Path, target: Path) -> None:
    if path_key(source.parent) != path_key(target.parent):
        raise FileOperationError("Rename target must stay in the same directory.")


def _windows_length(path: Path) -> int:
    return len(os.path.abspath(path).encode("utf-16-le", "surrogatepass")) // 2


def _validate_path_length(path: Path) -> None:
    if os.name != "nt":
        return
    length = _windows_length(path)
    if length >= MAX_WINDOWS_LEGACY_PATH:
        raise FilenameValidationError(
            f"Path is too long for Windows shell operations ({length} characters)."
        )


def _is_windows_reparse_point(stat_result: os.stat_result) -> bool:
    if os.name != "nt":
        return False
    attrs = getattr(stat_result, "st_file_attributes", 0)
    reparse_flag = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse_flag)


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)
