"""Persistent hints for tags. A scan snapshot and an object's lifetime differ."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import os
from pathlib import Path
import re

from core.file_ops import (
    FileChangedError, FileIdentity, ensure_current_directory, ensure_current_regular_file,
)

_FIELDS = {"volume", "parentId", "fileId", "createdNs", "modifiedNs", "size", "sample"}
_BLOCK = 16 * 1024
FULL_SAMPLE = 3 * _BLOCK


def validate(stamp: dict, directory: bool) -> None:
    if not isinstance(stamp, dict) or set(stamp) != _FIELDS:
        raise ValueError
    for key in ("volume", "parentId", "fileId", "createdNs", "modifiedNs"):
        value = stamp[key]
        if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,40}", value):
            raise ValueError
    if type(stamp["size"]) is not int or not 0 <= stamp["size"] < 2**64:
        raise ValueError
    sample = stamp["sample"]
    if directory:
        if sample is not None:
            raise ValueError
    elif not isinstance(sample, str) or not re.fullmatch("[0-9a-f]{64}", sample):
        raise ValueError


def stable_ids(folder: Path) -> bool:
    if os.name != "nt":
        return True
    from PyQt6.QtCore import QStorageInfo
    return bytes(QStorageInfo(str(folder)).fileSystemType()).upper() == b"NTFS"


def _created(stat: os.stat_result) -> str:
    # Windows Python 3.11 exposes creation time as ctime. POSIX ctime is
    # changed by renames and writes and must never be used as birth time.
    return str(getattr(stat, "st_birthtime_ns", stat.st_ctime_ns if os.name == "nt" else 0))


def _sample(path: Path, identity: FileIdentity) -> str:
    """At most 48 KiB. A partial sample cannot prove a rename on exFAT."""
    size = identity.size
    digest = hashlib.sha256()
    with path.open("rb", buffering=0) as stream:
        # Windows lstat infers execute bits from .exe/.bat/.cmd extensions.
        # A handle has no such extension. Recheck the full mode by path below.
        expected = replace(identity, mode=None) if os.name == "nt" else identity
        if not expected.matches(FileIdentity.from_stat(os.fstat(stream.fileno()))):
            raise FileChangedError("File changed since it was scanned. Refresh and try again.")
        if size <= FULL_SAMPLE:
            chunks = [(0, size)]
        else:
            chunks = [(offset, _BLOCK) for offset in (0, (size - _BLOCK) // 2, size - _BLOCK)]
        for offset, length in chunks:
            stream.seek(offset)
            chunk = stream.read(length)
            if len(chunk) != length:
                raise FileChangedError("File changed since it was scanned. Refresh and try again.")
            digest.update(chunk)
    ensure_current_regular_file(path, identity)
    return digest.hexdigest()


def _attributes(path, parent, directory, expected):
    check = ensure_current_directory if directory else ensure_current_regular_file
    current = check(path, expected)
    stat = path.lstat()
    identity = FileIdentity.from_stat(stat)
    if not identity.matches(current):
        raise FileChangedError("File changed since it was scanned. Refresh and try again.")
    stamp = dict(volume=str(identity.device_id), parentId=str(parent.inode),
                 fileId=str(identity.inode), createdNs=_created(stat),
                 modifiedNs=str(identity.modified_time_ns), size=identity.size, sample=None)
    return stamp, identity


def capture(path: Path, parent: FileIdentity, directory: bool,
            expected: FileIdentity | None = None, *, sample: bool = True) -> dict:
    stamp, identity = _attributes(path, parent, directory, expected)
    if not directory and sample:
        stamp["sample"] = _sample(path, identity)
    return stamp


def same_parent(saved: dict, parent: FileIdentity) -> bool:
    return (saved["volume"], saved["parentId"]) == (str(parent.device_id), str(parent.inode))


def classify(path: Path, parent: FileIdentity, stable: bool, entry: dict,
             directory: bool, expected: FileIdentity | None = None) -> str:
    if entry["kind"] != ("folder" if directory else "file"):
        return "kind"
    saved = entry.get("identity")
    if saved is None:
        return "legacy"
    local = same_parent(saved, parent)
    strong = local and stable and saved["fileId"] != "0"
    # Reject mismatching cheap fields before opening anything for content.
    now, current = _attributes(path, parent, directory, expected)
    if not local:
        # A copied collection has new IDs, including for the parent itself.
        # Keep each entry's original context until explicitly bound here.
        if directory or (saved["size"] == now["size"] and saved["sample"] == _sample(path, current)):
            return "copy"
        return "replaced"
    if saved["createdNs"] != now["createdNs"] or saved["fileId"] != now["fileId"]:
        return "replaced"
    if strong or directory:
        # Edits in place (and new children in a folder) keep the same ID.
        return "ok"
    # On exFAT even a slot and creation time together may be recycled.
    if now["size"] > FULL_SAMPLE and saved["modifiedNs"] != now["modifiedNs"]:
        return "replaced"
    if saved["size"] != now["size"]:
        return "replaced"
    return "ok" if saved["sample"] == _sample(path, current) else "replaced"
