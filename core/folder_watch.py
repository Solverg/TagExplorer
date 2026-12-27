"""Non-recursive Windows name notifications for the currently accepted view."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import struct

from core.metadata import reserved


if os.name == "nt":
    from ctypes import wintypes as wt

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("high", ctypes.c_size_t),
                    ("offset", ctypes.c_uint64), ("event", wt.HANDLE)]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.restype = wt.HANDLE
    _kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                                    wt.DWORD, wt.DWORD, wt.HANDLE]
    _kernel.ReadDirectoryChangesW.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, wt.BOOL,
                                             wt.DWORD, wt.LPVOID, wt.LPVOID, wt.LPVOID]
    _kernel.GetOverlappedResult.argtypes = [wt.HANDLE, wt.LPVOID, wt.LPVOID, wt.BOOL]
    _kernel.CancelIoEx.argtypes = [wt.HANDLE, wt.LPVOID]
    _kernel.CloseHandle.argtypes = [wt.HANDLE]


class FolderWatch:
    """One outstanding request. Idle ticks read only the kernel completion state."""

    handle = None

    def __init__(self, folder: Path):
        if os.name != "nt":
            return
        # FILE_LIST_DIRECTORY, share read/write/delete, OPEN_EXISTING,
        # OVERLAPPED | BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
        handle = _kernel.CreateFileW(str(folder), 1, 7, None, 3, 0x42200000, None)
        if handle == wt.HANDLE(-1).value:
            return
        self.buffer = ctypes.create_string_buffer(32768)
        self.handle = handle
        self._arm()

    def _arm(self):
        self.operation = Overlapped()
        # FILE_NOTIFY_CHANGE_FILE_NAME. Content reads and thumbnail writes
        # cannot wake us. Never follow a move into another directory.
        if not _kernel.ReadDirectoryChangesW(self.handle, self.buffer, len(self.buffer),
                                             False, 1, None, ctypes.byref(self.operation), None):
            self.close()

    def poll(self) -> set[str] | None:
        """Return normalized changed names, or None when the buffer overflowed."""
        if not self.handle:
            return set()
        size = wt.DWORD()
        if not _kernel.GetOverlappedResult(self.handle, ctypes.byref(self.operation),
                                            ctypes.byref(size), False):
            if ctypes.get_last_error() != 996:  # ERROR_IO_INCOMPLETE
                self.close()
            return set()
        data = self.buffer[:size.value]
        self._arm()
        if not data:
            return None
        offset, names = 0, set()
        while True:
            step, _, length = struct.unpack_from("<III", data, offset)
            raw = data[offset + 12:offset + 12 + length]
            name = raw.decode("utf-16-le", "surrogatepass")
            if not reserved(name):
                names.add(os.path.normcase(name))
            if not step:
                return names
            offset += step

    def close(self):
        if self.handle:
            # The OS owns the buffer until the pending I/O actually completes.
            op = ctypes.byref(self.operation)
            _kernel.CancelIoEx(self.handle, op)
            _kernel.GetOverlappedResult(self.handle, op, ctypes.byref(wt.DWORD()), True)
            _kernel.CloseHandle(self.handle)
            self.handle = None

    def __del__(self):
        self.close()
