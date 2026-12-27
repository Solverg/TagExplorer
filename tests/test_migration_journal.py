"""Real worker death at the boundaries of a migration and its recovery."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core import file_ops, metadata, migration
from core.file_ops import FileOperationError, execute_rename_plan


def setup_batch(root, names_first, *, directories=False):
    ops = []
    for i in range(2):
        folder = root / f"Папка {i}"
        folder.mkdir()
        source = folder / f"item{i} [old].bin"
        target = folder / (f"item{i} [old][saved].bin" if names_first else f"item{i}.bin")
        if directories:
            source.mkdir()
            (source / "inside").write_bytes(b"original")
            identity = file_ops.ensure_current_directory(source)
        else:
            source.write_bytes(b"original")
            identity = file_ops.ensure_current_regular_file(source)
        records = {source.name: dict(kind="folder" if directories else "file", tags=["saved"]),
                   "unrelated": dict(kind="file", tags=["keep"])}
        (folder / metadata.FILENAME).write_bytes(json.dumps(
            dict(version=1, items=records), indent=2, ensure_ascii=False).encode("utf-8-sig"))
        ops.append(metadata.TagEdit(source, target, identity, directories,
                                   ("saved",), () if names_first else ("old", "saved")))
    return ops


def interrupt(root, names_first, point):
    journal = migration.Journal(root / "cache.db")
    rename = file_ops.safe_rename
    write = metadata._replace

    def stop_after_rename(op):
        result = rename(op)
        if point in ("rename", "recover"):
            os._exit(73)
        return result

    def stop_after_json(*args):
        write(*args)
        if point == "json":
            os._exit(73)

    with patch("core.file_ops.safe_rename", stop_after_rename), \
         patch("core.migration.safe_rename", stop_after_rename), \
         patch("core.metadata._replace", stop_after_json), journal.open(create=True, write=True) as store:
        if point == "recover":
            store.inspect().apply(store, "after")
        else:
            ops = setup_batch(root, names_first)
            metadata.execute(ops, execute_rename_plan, names_first=names_first, journal=store)
            if point == "finish":
                os._exit(73)
    raise AssertionError("Did not reach the requested boundary")


class MigrationJournalTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = migration.Journal(self.root / "cache.db")

    def crash(self, root, names_first, point):
        code = ("from test_migration_journal import interrupt, Path; "
                f"interrupt(Path({str(root)!r}), {names_first!r}, {point!r})")
        tests = Path(__file__).resolve().parent
        env = dict(os.environ, PYTHONPATH=str(tests), PYTHONUTF8="1")
        child = subprocess.run([sys.executable, "-c", code], cwd=tests.parent, env=env, timeout=45)
        self.assertEqual(child.returncode, 73)

    def test_process_death_both_directions_both_choices(self):
        for names_first in (True, False):
            for point in ("rename", "json", "finish"):
                for goal in ("after", "before"):
                    with self.subTest(names_first=names_first, point=point, goal=goal), \
                         TemporaryDirectory(dir=self.root) as path:
                        root = Path(path)
                        self.crash(root, names_first, point)
                        journal = migration.Journal(root / "cache.db")
                        with journal.open() as store:
                            review = store.inspect()
                            self.assertFalse(review.blocked, review.rows)
                            self.assertEqual(len(review.rows), 2)
                        with journal.open(write=True) as store:
                            review.apply(store, goal)
                        self.assertFalse(journal.pending())
                        for group in review.plan["folders"]:
                            folder = Path(group["path"])
                            item = group["items"][0]
                            name = item["source" if goal == "before" else "target"]
                            file = folder / name
                            self.assertEqual(file.read_bytes(), b"original")
                            book = metadata.FolderTags(folder)
                            self.assertEqual(book.items["unrelated"]["tags"], ["keep"])
                            if goal == "before":
                                self.assertEqual(book.raw, group["before"].encode())
                                self.assertEqual(book.tags(file, False), ("saved",))
                            else:
                                self.assertEqual(book.tags(file, False), () if names_first else ("old", "saved"))
                            self.assertCountEqual([p.name for p in folder.iterdir()], [name, metadata.FILENAME])

    def test_another_crash_during_recovery_can_be_rolled_back(self):
        self.crash(self.root, False, "json")
        self.crash(self.root, False, "recover")
        with self.journal.open(write=True) as store:
            review = store.inspect()
            self.assertFalse(review.blocked, review.rows)
            review.apply(store, "before")
        self.assertFalse(self.journal.pending())
        for i in range(2):
            self.assertTrue((self.root / f"Папка {i}" / f"item{i} [old].bin").exists())

    def prepare(self, names_first=False, directories=False):
        ops = setup_batch(self.root, names_first, directories=directories)
        with self.journal.open(create=True, write=True) as store:
            with patch("core.file_ops.safe_rename", side_effect=SystemExit), self.assertRaises(SystemExit):
                metadata.execute(ops, execute_rename_plan, names_first=names_first, journal=store)
        return ops

    def test_different_file_or_missing_folder_blocks_every_group(self):
        first, second = self.prepare()
        with self.journal.open() as store:
            preview = store.inspect()
        old = second.source.stat()
        second.source.write_bytes(b"replaced")
        os.utime(second.source, ns=(old.st_atime_ns, old.st_mtime_ns))
        with self.journal.open(write=True) as store:
            self.assertTrue(store.inspect().blocked)
            with self.assertRaises(FileOperationError):
                preview.apply(store, "after")
        self.assertTrue(first.source.exists())
        self.assertEqual(second.source.read_bytes(), b"replaced")
        second.source.parent.rename(self.root / "offline")
        with self.journal.open() as store:
            self.assertTrue(store.inspect().blocked)

    def test_conflict_occupied_name_or_independent_tag_change(self):
        first, second = self.prepare(True)
        first.target.write_bytes(b"unrelated")
        with self.journal.open(write=True) as store:
            review = store.inspect()
            self.assertTrue(review.blocked)
            with self.assertRaises(FileOperationError):
                review.apply(store, "after")
        self.assertEqual(first.target.read_bytes(), b"unrelated")
        first.target.unlink()
        book = second.source.parent / metadata.FILENAME
        with book.open("r+b") as stream:
            stream.write(b"external")
        with self.journal.open(write=True) as store:
            self.assertTrue(store.inspect().blocked)
        self.assertTrue(book.read_bytes().startswith(b"external"))
        self.assertTrue(first.source.exists())

    def test_folder_migration_and_repeated_confirmation(self):
        ops = self.prepare(directories=True)
        with self.journal.open(write=True) as store:
            review = store.inspect()
            moves = review.apply(store, "after")
            self.assertEqual(len(moves), 2)
            with self.assertRaises(FileOperationError):
                review.apply(store, "before")
        for op in ops:
            self.assertEqual((op.target / "inside").read_bytes(), b"original")
            self.assertEqual(metadata.FolderTags(op.target.parent).tags(op.target, True), ("old", "saved"))

    def test_recovery_write_failure_retains_the_journal_for_a_retry(self):
        first, second = self.prepare(True)
        with self.journal.open(write=True) as store:
            with patch("core.metadata._replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    store.inspect().apply(store, "after")
        self.assertTrue(first.target.exists())
        self.assertTrue(second.source.exists())
        self.assertTrue(self.journal.pending())
        with self.journal.open(write=True) as store:
            review = store.inspect()
            self.assertFalse(review.blocked)
            self.assertEqual([row["status"] for row in review.rows], ["partial", "pending"])
            review.apply(store, "after")
        self.assertFalse(self.journal.pending())

    def test_exfat_content_mismatch_between_samples_is_blocked(self):
        ops = setup_batch(self.root, False)
        file = ops[0].source
        file.write_bytes(bytes(512 * 1024))
        from dataclasses import replace
        ops[0] = replace(ops[0], expected=file_ops.ensure_current_regular_file(file))
        with patch("core.tag_identity.stable_ids", return_value=False):
            with self.journal.open(create=True, write=True) as store:
                with patch("core.file_ops.safe_rename", side_effect=SystemExit), self.assertRaises(SystemExit):
                    metadata.execute(ops, execute_rename_plan, names_first=False, journal=store)
            stamp = file.stat().st_mtime_ns
            with file.open("r+b") as stream:
                stream.seek(110 * 1024)
                stream.write(b"changed")
            os.utime(file, ns=(stamp, stamp))
            with self.journal.open() as store:
                self.assertTrue(store.inspect().blocked)

    def test_journal_failures_and_other_writers(self):
        ops = setup_batch(self.root, False)
        before = [(op.source.parent / metadata.FILENAME).read_bytes() for op in ops]
        with self.journal.open(create=True, write=True) as store:
            with patch.object(store, "start", side_effect=PermissionError("locked")), \
                 self.assertRaises(file_ops.BatchRenameError):
                metadata.execute(ops, execute_rename_plan, names_first=False, journal=store)
            self.assertEqual(before, [(op.source.parent / metadata.FILENAME).read_bytes() for op in ops])
            with patch("core.file_ops.safe_rename", side_effect=SystemExit), self.assertRaises(SystemExit):
                metadata.execute(ops, execute_rename_plan, names_first=False, journal=store)
            with self.assertRaises(FileOperationError):
                with self.journal.open(write=True):
                    self.fail("Second writer acquired the active journal")
        with self.journal.open(write=True) as store:
            with self.assertRaises(FileOperationError):
                store.guard([ops[0].source])
            with self.assertRaises(FileOperationError):
                store.guard([self.root])
            store.guard([self.root / "unrelated" / "elsewhere"])
            store.inspect().apply(store, "before")

    def test_invalid_journal_never_follows_paths_or_creates_a_new_plan(self):
        self.prepare()
        with self.journal.open(write=True) as store:
            plan = store.plan
            plan["folders"][0]["items"][0]["target"] = "../outside.txt"
            with store.db:
                store.db.execute("UPDATE pending SET plan=?", (json.dumps(plan),))
        raw = self.journal.path.read_bytes()
        with self.assertRaises(FileOperationError):
            self.journal.pending()
        self.assertEqual(self.journal.path.read_bytes(), raw)
        self.assertFalse((self.root / "outside.txt").exists())
