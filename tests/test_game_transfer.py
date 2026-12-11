import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath, hash_file
from romprepper.processing.game_transfer import (
    TransferOptions, execute_transfer, export_missing, prepare_transfer, read_requests,
)
from romprepper.processing.operations import State


class GameTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.destination = self.root / "destination"
        self.csv = self.root / "games.csv"
        self.token = Cancellation()

    def add(self, name, payload=b"source"):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def names(self, *entries, bom=True):
        with self.csv.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as stream:
            csv.writer(stream).writerows((name,) for name in entries)

    def preview(self, **kwargs):
        return prepare_transfer(TransferOptions(self.csv, self.source, self.destination, **kwargs), self.token)

    def execute(self, plan, indices=None, **kwargs):
        return execute_transfer(plan, plan.initial_selection if indices is None else indices,
                                self.token, lambda _: None, **kwargs)

    def test_csv_legacy_and_native_compatibility(self):
        legacy = Path(__file__).resolve().parents[1] / "lists" / "arcade-bit.csv"
        if legacy.is_file():
            self.assertEqual(len(read_requests(legacy, self.token)[0]), 444)
        for bom in (True, False):
            self.names("filename", "", ' Pöké, "A".v2 ', "track.v1", "plain", "plain", bom=bom)
            self.assertEqual(read_requests(self.csv, self.token)[0],
                             ("filename", ' Pöké, "A".v2 ', "track.v1", "plain", "plain"))
        self.csv.write_text('notes,filename\nany,"Game, Two.zip"\n')
        self.assertEqual(read_requests(self.csv, self.token)[0], ("Game, Two.zip",))

    def test_invalid_csv_errors(self):
        for invalid in (b'"unterminated', b"game,other", b"filename,notes\none\n",
                        b"../outside.rom", b"\xff", b"bad\0name"):
            with self.subTest(invalid=invalid):
                self.csv.write_bytes(invalid)
                with self.assertRaises(UnsafePath):
                    read_requests(self.csv, self.token)

    def test_match_multi_period_extensionless_case_and_duplicate_requests(self):
        self.add("nested/Foo.v2.CHD")
        self.add("FILE")
        self.add("filename.zip")
        self.names("foo.v2", "FOO.V2.bin", "file.zip", "filename", "missing.zip")
        plan = self.preview()
        self.assertEqual(plan.duplicates, 1)
        self.assertEqual(len(plan.initial_selection), 3)
        self.assertEqual(plan.missing, ("missing.zip",))
        self.assertEqual(self.preview(recursive=False).missing, ("foo.v2", "FOO.V2.bin", "missing.zip"))
        self.assertFalse(self.destination.exists())
        result = self.execute(plan)
        self.assertEqual(result.state, State.WARNINGS)
        self.assertEqual(set(os.listdir(self.destination)), {"Foo.v2.CHD", "FILE", "filename.zip"})
        self.assertTrue((self.source / "nested/Foo.v2.CHD").exists())

    def test_ambiguous_candidates_including_exact_spelling_are_unselected(self):
        self.add("a/Example.zip", b"one")
        self.add("b/EXAMPLE.chd", b"two")
        self.names("Example.zip")
        plan = self.preview(preserve=True)
        self.assertEqual(len(plan.candidates), 2)
        self.assertEqual(plan.initial_selection, set())
        target = plan.candidates[1].path
        self.assertEqual(self.execute(plan, {1}).state, State.WARNINGS)
        self.assertEqual(target.read_bytes(), b"two")
        self.assertFalse((self.destination / "a").exists())

    def test_flattened_exact_and_case_conflicts_and_nested_conflicts(self):
        self.add("one/game.zip")
        self.add("two/Game.zip")
        self.names("game")
        plan = self.preview()
        self.assertTrue(all(row.conflict for row in plan.candidates))
        with self.assertRaisesRegex(UnsafePath, "conflicting"):
            self.execute(plan, {0, 1})
        self.assertEqual(len(self.execute(plan, {0}).completed), 1)
        self.add("Mix/other.rom")
        self.add("mix/second.rom")
        self.names("other", "second")
        plan = self.preview(preserve=True)
        self.assertTrue(all(row.conflict for row in plan.candidates))

    def test_case_alias_of_existing_destination(self):
        self.destination.mkdir()
        (self.destination / "GAME.zip").touch()
        self.add("game.zip")
        self.names("game")
        self.assertIn("case conflict", self.preview(replace_existing=True).candidates[0].entry.issue)

    def test_reject_unsafe_relationship_and_skip_symlinks_and_owned_names(self):
        self.add(".hidden/ordinary.zip")
        self.add(".romprepper-recovery-" + "a" * 32 + "/secret.zip")
        self.add(".romprepper-" + "a" * 32 + ".tmp/secret.zip")
        (self.source / "escape").symlink_to(self.root)
        outside = self.root / "outside.zip"
        outside.write_bytes(b"outside")
        (self.source / "outside.zip").symlink_to(outside)
        self.names("secret", "ordinary", "outside")
        plan = self.preview()
        self.assertEqual(plan.missing, ("secret", "outside"))
        self.assertEqual(len(plan.warnings), 1)
        self.destination = self.source / "inside"
        with self.assertRaisesRegex(UnsafePath, "non-nested"):
            self.preview()

    def test_stale_csv_source_destination_refused(self):
        source = self.add("one.zip")
        self.names("one")
        plan = self.preview()
        source.write_bytes(b"new")
        with self.assertRaisesRegex(UnsafePath, "stale"):
            self.execute(plan)
        plan = self.preview()
        extra = self.add("one.chd")
        with self.assertRaisesRegex(UnsafePath, "stale"):
            self.execute(plan)
        extra.unlink()
        self.destination.mkdir()
        (self.destination / "one.zip").write_bytes(b"external")
        with self.assertRaisesRegex(UnsafePath, "stale"):
            self.execute(plan)
        plan = self.preview()
        self.names("changed")
        with self.assertRaisesRegex(UnsafePath, "Game list changed"):
            self.execute(plan)

    def test_racing_new_destination_and_late_source_mutation(self):
        from romprepper.processing import game_transfer

        one = self.add("one.zip")
        self.names("one")
        self.destination.mkdir()
        plan = self.preview()
        original = game_transfer.execute_copy
        target = self.destination / one.name

        def race(*args, **kwargs):
            target.write_bytes(b"external")
            return original(*args, **kwargs)

        with patch.object(game_transfer, "execute_copy", side_effect=race):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertFalse(result.completed)
        self.assertEqual(target.read_bytes(), b"external")
        target.unlink()
        plan = self.preview()

        def change_source(*args, **kwargs):
            one.write_bytes(b"changed after recheck")
            return original(*args, **kwargs)

        with patch.object(game_transfer, "execute_copy", side_effect=change_source):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.destination.glob(".romprepper-*.tmp")))

    def test_storage_estimate_and_recheck(self):
        self.add("one.zip")
        self.names("one")
        with patch("romprepper.processing.game_transfer._capacity", return_value=(3, 4096)):
            plan = self.preview()
            self.assertTrue(plan.shortage({0}))
            with self.assertRaisesRegex(UnsafePath, "storage"):
                self.execute(plan)
        self.assertFalse(self.destination.exists())

    def test_verified_unverified_and_protected_replacement_of_large_file(self):
        source = self.add("game.rom", b"\xfe" * (6 * 1024 * 1024))
        self.names("game")
        plan = self.preview(verify=False)
        result = self.execute(plan)
        self.assertIn("1 unverified", result.summary)
        target = self.destination / source.name
        self.assertEqual(hash_file(source, self.token), hash_file(target, self.token))
        old = b"\xa0" * (4 * 1024 * 1024)
        target.write_bytes(old)
        self.assertIn("protected", self.preview().candidates[0].entry.issue)
        plan = self.preview(verify=False, replace_existing=True)
        with self.assertRaisesRegex(UnsafePath, "Confirm"):
            self.execute(plan)
        result = self.execute(plan, authorization=plan.authorize(replacements=[target]))
        self.assertIn("1 verified", result.summary)
        self.assertFalse(result.recoveries)
        self.assertEqual(hash_file(source, self.token), hash_file(target, self.token))

    def test_partial_write_error_and_cancellation_keep_completed_outputs(self):
        self.add("a.zip")
        self.add("b.zip")
        self.names("a", "b")
        plan = self.preview()
        original_open = os.open

        def refused(path, flags, *args, **kwargs):
            if str(path).endswith(".tmp") and (self.destination / "a.zip").exists():
                raise PermissionError("fixture denied write")
            return original_open(path, flags, *args, **kwargs)

        with patch("romprepper.processing.files.os.open", side_effect=refused):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertEqual(len(result.completed), 1)
        self.assertIn("fixture denied write", result.errors[0])
        self.assertFalse((self.destination / "b.zip").exists())
        self.destination = self.root / "other"
        plan = self.preview()

        def cancel(progress):
            if progress.current == "b.zip" and progress.items == 1:
                self.token.cancel()

        result = execute_transfer(plan, plan.initial_selection, self.token, cancel)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertEqual(len(result.completed), 1)
        self.assertEqual(list(self.destination.iterdir()), [self.destination / "a.zip"])
        self.assertTrue((self.source / "b.zip").exists())

    def test_missing_export_round_trip_replacement_and_empty(self):
        self.add("a/game.zip")
        self.add("b/game.chd")
        self.names("game", 'Missing, "Quoted"', "Missing.v2")
        plan = self.preview()
        output = self.root / "missing.csv"
        recovery = []
        self.assertTrue(export_missing(plan, output, self.token, confirm_replace=lambda _: False,
                                       on_recovery=recovery.append))
        self.assertEqual(read_requests(output, self.token)[0], ('Missing, "Quoted"', "Missing.v2"))
        old = output.read_bytes()
        self.names("game")
        plan = self.preview()
        self.assertFalse(export_missing(plan, output, self.token, confirm_replace=lambda _: False,
                                        on_recovery=recovery.append))
        self.assertTrue(export_missing(plan, output, self.token, confirm_replace=lambda _: True,
                                       on_recovery=recovery.append))
        self.assertEqual(output.read_bytes(), b"\xef\xbb\xbf")
        self.assertEqual(recovery, [])
