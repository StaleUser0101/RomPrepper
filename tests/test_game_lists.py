import codecs
import csv
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.files import UnsafePath, directory_identity, open_directory, publish_output, snapshot
from romprepper.processing.game_lists import FilterMode, ListOptions, create_list, prepare_list
from romprepper.processing.list_migration import migrate_legacy_lists

class GameListTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        root = Path(sandbox.name)
        source = root / "collection"
        source.mkdir()
        self.options = ListOptions(source, root / "data" / "lists")
        self.token = Cancellation()

    def touch(self, *names):
        for name in names:
            file = self.options.source / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()

    def preview(self, **kwargs):
        return prepare_list(replace(self.options, **kwargs), self.token)

    @staticmethod
    def read(path):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.reader(stream, strict=True))

    def test_empty_then_single(self):
        plan = self.preview()
        self.assertEqual(plan.rows, ())
        self.assertFalse(plan.output.parent.exists())
        self.assertEqual(create_list(plan, self.token).read_bytes(), codecs.BOM_UTF8)
        self.touch("name")
        plan = self.preview(filename="single")
        self.assertEqual(plan.rows, ("name",))
        self.assertEqual(self.read(create_list(plan, self.token)), [["name"]])

    def test_legacy_format_exact_quoting_order_and_utf8(self):
        names = ('a, b [1].ZIP', 'A (1).zip', 'The "Best".v2.chd', 'Ångström', 'line\nbreak', "filename")
        self.touch(*names)
        plan = self.preview()
        path = create_list(plan, self.token)
        self.assertEqual(self.read(path), [[name] for name in sorted(names, key=lambda name: (name.casefold(), name))])
        self.assertTrue(path.read_bytes().startswith(codecs.BOM_UTF8))
        self.assertIn(b'"The ""Best"".v2.chd"\r\n', path.read_bytes())
        self.assertIn(b'"a, b [1].ZIP"\r\n', path.read_bytes())
        self.assertIn(b'"line\nbreak"\r\n', path.read_bytes())
        self.assertIn(b'filename\r\n', path.read_bytes())

    def test_recursion_extensions_and_exact_duplicate_policy(self):
        self.touch("Game.v1.zip", "sub/Game.v1.chd", "sub/game.v1.zip", "sub/Game.v1.zip", "README", ".hidden")
        self.assertEqual(self.preview().rows, (".hidden", "Game.v1.zip", "README"))
        plan = self.preview(recursive=True, include_extensions=False, filter_mode=FilterMode.INCLUDE,
                            filters=".ZIP, chd")
        self.assertEqual(plan.rows, ("Game.v1", "Game.v1", "Game.v1", "game.v1"))
        self.assertEqual((plan.duplicates, plan.removed, plan.filtered), (2, 0, 2))
        plan = self.preview(recursive=True, include_extensions=False, remove_duplicates=True,
                            filter_mode=FilterMode.EXCLUDE, filters=".CHD")
        self.assertEqual(plan.rows, (".hidden", "Game.v1", "game.v1", "README"))
        self.assertEqual((plan.duplicates, plan.removed, plan.filtered), (1, 1, 1))

    def test_invalid_directory_names_and_filters_fail(self):
        for name in ("../escape", "/absolute.csv", r"folder\list", "..", "new\nline"):
            with self.subTest(name=name), self.assertRaises(UnsafePath):
                self.preview(filename=name)
        for filters in ("", ".zip, ", "../zip", ".tar.gz"):
            with self.subTest(filters=filters), self.assertRaises(UnsafePath):
                self.preview(filter_mode=FilterMode.INCLUDE, filters=filters)
        with self.assertRaises(FileNotFoundError):
            self.preview(source=self.options.source / "missing")
        self.touch("file")
        with self.assertRaises(NotADirectoryError):
            self.preview(source=self.options.source / "file")

    def test_symlinks_and_nonregular_entries_are_skipped(self):
        self.touch("game.rom")
        outside = self.options.source.parent / "outside"
        outside.mkdir()
        (outside / "secret").touch()
        (self.options.source / "outside").symlink_to(outside, target_is_directory=True)
        (self.options.source / "alias.rom").symlink_to(self.options.source / "game.rom")
        os.mkfifo(self.options.source / "not-a-file")
        plan = self.preview(recursive=True)
        self.assertEqual(plan.rows, ("game.rom",))
        self.assertEqual(plan.skipped, 3)
        self.assertEqual(len(plan.warnings), 3)
        with self.assertRaises(UnsafePath):
            self.preview(directory=self.options.source / "outside")

    def test_existing_output_excluded_but_unrelated_csv_is_included(self):
        self.touch("planned.csv", "other.csv", "ROM.zip", "雪 folder/planned.csv")
        plan = self.preview(directory=self.options.source, filename="planned.csv", recursive=True)
        self.assertEqual(plan.rows, ("other.csv", "planned.csv", "ROM.zip"))
        self.assertEqual(plan.skipped, 1)
        with self.assertRaisesRegex(UnsafePath, "replacement"):
            create_list(plan, self.token)
        self.assertEqual(plan.output.read_bytes(), b"")

    def test_source_changes_require_a_new_preview(self):
        self.touch("one.zip")
        plan = self.preview()
        self.touch("two.zip")
        with self.assertRaisesRegex(UnsafePath, "source changed"):
            create_list(plan, self.token)
        self.assertFalse(plan.output.parent.exists())
        plan = self.preview()
        (self.options.source / "one.zip").write_text("changed")
        with self.assertRaisesRegex(UnsafePath, "source changed"):
            create_list(plan, self.token)

    def test_concurrent_output_appearing_at_publication_is_preserved(self):
        self.touch("one.zip")
        plan = self.preview()
        real_link = os.link
        ready, done = Event(), Event()

        def contender():
            if ready.wait(3):
                plan.output.write_bytes(b"outside writer")
                done.set()

        thread = Thread(target=contender)
        thread.start()

        def trigger(source, destination, **kwargs):
            ready.set()
            self.assertTrue(done.wait(3))
            return real_link(source, destination, **kwargs)

        try:
            with patch("romprepper.processing.files.os.link", side_effect=trigger):
                with self.assertRaises(FileExistsError):
                    create_list(plan, self.token)
        finally:
            thread.join(3)
        self.assertEqual(plan.output.read_bytes(), b"outside writer")
        self.assertEqual(list(plan.output.parent.iterdir()), [plan.output])

    def test_cancel_mid_write_and_verification_failure_cleanup(self):
        self.touch(*(f"test {index}.rom" for index in range(300)))
        plan = self.preview()

        def cancel(phase, count, _total):
            if phase == "Writing CSV" and count:
                self.token.cancel()

        with self.assertRaises(Cancelled):
            create_list(plan, self.token, cancel)
        self.assertEqual(list(plan.output.parent.iterdir()), [])
        self.token = Cancellation()
        plan = self.preview()
        with patch("romprepper.processing.game_lists.csv.reader", return_value=iter([["incorrect"]])):
            with self.assertRaisesRegex(UnsafePath, "verification failed"):
                create_list(plan, self.token)
        self.assertEqual(list(plan.output.parent.iterdir()), [])

    def test_insufficient_storage_and_write_failure(self):
        self.touch("one.zip")
        plan = self.preview()
        with patch("romprepper.processing.game_lists.free_bytes", return_value=0):
            with self.assertRaisesRegex(UnsafePath, "Insufficient"):
                create_list(plan, self.token)
        self.assertFalse(plan.output.parent.exists())
        with patch("romprepper.processing.files.os.fsync", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                create_list(plan, self.token)
        self.assertEqual(list(plan.output.parent.iterdir()), [])

    def test_migration_copies_legacy_bytes_and_never_replaces_conflicts(self):
        source = self.options.source / "lists"
        source.mkdir()
        original = source / "arcade-bit.csv"
        original.write_bytes(b'Synthetic One.nes\n"Synthetic, Two.zip"\n')
        data = original.read_bytes()
        destination = self.options.directory
        first = migrate_legacy_lists(source, destination, self.token)
        self.assertEqual(first.copied, 1)
        self.assertEqual(len(self.read(destination / original.name)), 2)
        self.assertEqual((destination / original.name).read_bytes(), data)
        self.assertEqual(migrate_legacy_lists(source, destination, self.token).already_present, 1)
        (destination / original.name).write_bytes(b"user list")
        self.assertEqual(migrate_legacy_lists(source, destination, self.token).conflicts, 1)
        self.assertEqual((destination / original.name).read_bytes(), b"user list")
        self.assertEqual(original.read_bytes(), data)
        self.assertEqual(list(destination.iterdir()), [destination / original.name])

    def test_authorized_shared_publish_rechecks_after_caller_revalidation(self):
        target = self.options.source / "existing.csv"
        target.write_bytes(b"old")
        original = snapshot(target)
        with open_directory(target.parent) as directory:
            identity = directory_identity(directory)
        ready, done = Event(), Event()

        def contender():
            if ready.wait(3):
                target.write_bytes(b"external revision")
                done.set()

        thread = Thread(target=contender)
        thread.start()

        def recheck():
            ready.set()
            self.assertTrue(done.wait(3))

        try:
            with self.assertRaisesRegex(UnsafePath, "Destination changed"):
                publish_output(target, original, identity, self.token, lambda stream: stream.write(b"new"),
                               replacement=True, recheck=recheck)
        finally:
            thread.join(3)
        self.assertEqual(target.read_bytes(), b"external revision")
        self.assertEqual(list(target.parent.iterdir()), [target])
