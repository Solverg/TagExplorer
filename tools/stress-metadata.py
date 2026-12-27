"""Exercise real desktop scans and writes on a disposable collection on the chosen volume."""
import argparse
from contextlib import contextmanager
from itertools import cycle
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

from PyQt6.QtCore import QCoreApplication, QSettings, QStorageInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import metadata, tag_identity
from desktop_engine import Session


def check(ok, message):
    if not ok:
        raise AssertionError(message)


@contextmanager
def timed(label):
    start = perf_counter()
    yield
    print(f"{label}: {perf_counter() - start:.2f}s", flush=True)


def payload(index):
    return f"TagExplorer {index}\n".encode() * (4600 if index % 100 == 0 else 1)


def populate(root, count, tags):
    folders = [root]
    for branch in range(8):
        parent = root
        for depth in range(5):
            parent = parent / f"Папка-{branch}-{depth}"
            parent.mkdir()
            folders.append(parent)
    books = {folder: {} for folder in folders}
    expected = {}
    nested = cycle(folders[1:])
    for i in range(count):
        folder = root if i % 5 == 0 else next(nested)
        path = folder / f"Файл-{i:06d}.bin"
        path.write_bytes(payload(i))
        tag = f"Тег-{i % tags:05d}"
        expected[str(path)] = {tag}
        books[folder][path.name] = dict(kind="file", tags=[tag])
    for folder, items in books.items():
        (folder / metadata.FILENAME).write_text(
            json.dumps(dict(version=1, items=items), ensure_ascii=False), encoding="utf-8")
    return expected, folders


def exercise(engine, root, expected, folders):
    def call(action, **args):
        return engine.dispatch(action, dict(revision=engine.revision, **args))

    def scan(label, enabled=True):
        with timed(label):
            result = call("scan", path=str(root), folders=False, metadata=enabled, recursive=True, refresh=True)
            check(not result["warnings"], result["warnings"])
            check(not result["pending_migration"], "Unexpected pending migration")
            check(len(result["rows"]) == len(expected), "Wrong item count")
            check({r["path"] for r in result["rows"]} == set(expected), "Unexpected paths")
            for row in result["rows"]:
                wanted = expected[row["path"]] if enabled else set()
                check(set(row["tags"]) == wanted, f"Wrong tags for {row['path']}")
            tags = {tag for group in expected.values() for tag in group} if enabled else set()
            check(set(result["tags"]) == tags and len(result["tags"]) == len(tags), "Wrong tag index")
            return result["rows"]

    def apply(mode, ids, **args):
        with timed(f"{mode} review ({len(ids)})"):
            plan = call("review", mode=mode, ids=ids, **args)
            check(len(plan["rows"]) == len(ids), "Missing review rows")
            for row in plan["rows"]:
                check("error" not in row, row)
        with timed(f"{mode} commit"):
            result = call("commit", plan_id=plan["plan_id"], checked=list(range(len(ids))))
            check("rollback_error" not in result, result)
        return plan["rows"]

    rows = scan("Legacy v1 scan")
    print(f"Bulk edit in {len(folders)} folders", flush=True)
    apply("tags", [r["id"] for r in rows], add=["Общий"], remove=[])
    for values in expected.values():
        values.add("Общий")
    for folder in folders:
        book = json.loads((folder / metadata.FILENAME).read_bytes())
        check(book["version"] == 2 and all(item["identity"] for item in book["items"].values()), folder)
    scan("Name mode", False)
    rows = scan("Metadata v2 scan")
    selected = {}
    for row in rows:
        selected.setdefault(Path(row["path"]).parent, row["id"])
    check(len(selected) == len(folders), "Missing folders")
    changes = apply("to_names", list(selected.values()))
    moved = {str(Path(r["path"]).with_name(r["name"])): r["path"] for r in changes}
    original_tags = {}
    for target, source in moved.items():
        original_tags[source] = expected.pop(source)
        expected[target] = set()
    rows = scan("After move to names")
    restored = apply("to_metadata", [r["id"] for r in rows if r["path"] in moved])
    check(len(restored) == len(moved), "Incomplete migration")
    for row in restored:
        original = moved[row["path"]]
        check(row["name"] == Path(original).name, "Name not restored")
        expected[original] = original_tags[original]
        check(set(row["after"]) == expected[original], "Wrong tags in migration preview")
        del expected[row["path"]]
    scan("After return to metadata")
    with timed("Verify contents"):
        for name in expected:
            path = Path(name)
            check(path.read_bytes() == payload(int(path.stem.split("-")[-1])), name)
        for folder in folders:
            check(not any(metadata.reserved(p.name) and p.name != metadata.FILENAME
                          for p in folder.iterdir()), f"Leftover temporary file in {folder}")


def background(engine, root, count, tags):
    def call(action, **args):
        return engine.dispatch(action, dict(revision=engine.revision, **args))

    def load(live=False):
        with timed("List files"):
            result = call("scan", path=str(root), folders=False, metadata=True, recursive=False,
                          refresh=False, background=True, live=live)
            check(not result["warnings"] and result["background"], result["warnings"])
        with timed("Load tags in slices"):
            for step in range(count * 5):
                part = call("metadata_step")
                check(not part["warnings"] and not part.get("refresh"), part)
                for item in part["updates"]:
                    result["rows"][item["id"]]["tags"] = item["tags"]
                if part.get("loaded"):
                    break
            else:
                raise AssertionError("Background queue did not finish")
        print(f"{step + 1} slices", flush=True)
        actual = {r["name"]: r["tags"] for r in result["rows"]}
        check(actual == expected, "Unexpected metadata or stale file names")

    expected = {}
    with timed("Prepare v2 collection"):
        book = metadata.FolderTags(root)
        for i in range(count):
            path = root / f"{i}.bin"
            path.write_bytes(bytes(i + 1))
            expected[path.name] = [f"Tag-{i % tags}"]
            book.items[path.name] = dict(kind="file", tags=expected[path.name],
                                         identity=tag_identity.capture(path, book.parent, False))
        book.save()
    try:
        with patch("core.metadata._replace", wraps=metadata._replace) as save, \
             patch("core.tag_identity._sample", wraps=tag_identity._sample) as sample:
            load()
            save.assert_not_called()
            sample.reset_mock()
            with patch("core.metadata._read", side_effect=AssertionError("Idle JSON read")), \
                 patch("os.scandir", side_effect=AssertionError("Idle scan")):
                for _ in range(100):
                    call("metadata_step")
            sample.assert_not_called()
            save.assert_not_called()
            batch = min(100, count // 4)
            for i in range(batch):
                name = f"{i}.bin"
                target = f"renamed-{i}.bin"
                (root / name).rename(root / target)
                expected[target] = expected.pop(name)
                deleted = f"{i+batch}.bin"
                (root / deleted).unlink()
                del expected[deleted]
            for _ in range(80):
                if call("metadata_step").get("refresh"):
                    break
                sleep(.05)
            else:
                raise AssertionError("No change notification")
            load(live=True)
            check(save.call_count == 1 and sample.call_count <= batch, "Excessive I/O")
            check(len(metadata.FolderTags(root).archived) == batch, "Missing recovery entries")
            print(f"Idle 100 ticks: no scans, samples or JSON I/O. {batch} renames + {batch} deletions: "
                  f"{sample.call_count} samples, {save.call_count} JSON update.", flush=True)
    finally:
        if engine.background:
            engine.background.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Existing parent for a new temporary collection")
    parser.add_argument("--files", type=int, default=10_000)
    parser.add_argument("--tags", type=int, default=3_000)
    parser.add_argument("--background", action="store_true", help="Exercise the live folder and measure idle I/O")
    args = parser.parse_args()
    if args.files < 50 or not 1 <= args.tags <= args.files:
        parser.error("Use at least 50 files and between 1 and --files distinct tags")
    app = QCoreApplication([])
    parent = args.root.resolve(strict=True)
    volume = QStorageInfo(str(parent))
    print(f"{volume.rootPath()} {bytes(volume.fileSystemType()).decode()} | "
          f"{args.files} files, {args.tags} distinct tags", flush=True)
    with TemporaryDirectory(prefix="TagExplorer-stress-", dir=parent) as tmp, TemporaryDirectory() as profile:
        root, profile = Path(tmp), Path(profile)
        if not args.background:
            with timed("Create collection"):
                expected, folders = populate(root, args.files, args.tags)
        with patch("core.cache._get_db_path", return_value=profile / "scan.db"), \
             patch("core.scanner.Path.home", return_value=profile), \
             patch("desktop_engine.load_language", return_value="en"), \
             patch("desktop_engine.QSettings", return_value=QSettings(
                 str(profile / "settings.ini"), QSettings.Format.IniFormat)):
            engine = Session()
            try:
                if args.background:
                    background(engine, root, args.files, args.tags)
                else:
                    exercise(engine, root, expected, folders)
            finally:
                engine.cache.close()
    print("PASS (temporary collection removed)", flush=True)


if __name__ == "__main__":
    main()
