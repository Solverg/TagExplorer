"""The same scan and cache policy for the Qt and Tauri frontends."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from core.cache import FileCache
from core.metadata import reserved
from core.scanner import FileScanner


def scan_folder(
    scanner: FileScanner, folder: Path, *, recursive: bool, folders: bool,
    refresh: bool, cancelled: Callable[[], bool], on_error: Callable[[str], None],
    on_migration: Callable[[list[str]], None],
) -> list[dict]:
    incomplete = False

    def warn(message: str) -> None:
        nonlocal incomplete
        incomplete = True
        on_error(message)

    if folders:
        return [item for batch in scanner.iter_scan_folders(folder, recursive, cancelled, on_error=warn)
                for item in batch]

    cache = FileCache()
    try:
        warnings = cache.migrate_legacy_scan_caches(scanner.cache_dir, cancelled)
        if warnings and not cancelled():
            on_migration(warnings)
        if cancelled():
            return []
        batches = (scanner.iter_deep_scan_directory(folder, force_rescan=refresh, should_cancel=cancelled, on_error=warn)
                   if recursive else scanner.iter_scan_directory(folder, should_cancel=cancelled, on_error=warn))
        paths = set()
        for batch in batches:
            if cancelled():
                return []
            paths.update(record["path"] for record in batch)
            cache.update_files_batch(batch, refresh_thumbnails=refresh)
        if cancelled():
            return []
        # Never interpret an unreadable subtree as a deletion.
        if not incomplete:
            delete_missing = cache.delete_missing_tree if recursive else cache.delete_missing
            delete_missing(folder, paths)
        if not paths:
            return []
        records = cache.get_files_under(folder) if recursive else cache.get_all_files(folder)
        return [row for row in records if not reserved(row["filename"]) and (not incomplete or row["path"] in paths)]
    finally:
        cache.close()
