import errno
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.files import (
    UnsafePath, create_destination_directory, hash_file, snapshot, verify_output,
)
from romprepper.processing.plans import Action, Request, execute_copy, preview


class FileSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.destination = self.root / "destination"
        self.destination.mkdir()
        self.source = self.root / "input"
        self.source.write_bytes(b"abc" * 1_000_000)
        self.output = self.destination / "output"
        self.token = Cancellation()

    def plan(self, **kwargs):
        return preview([Request(Action.COPY, self.source, self.output, **kwargs)],
                       self.destination, self.token)

    def test_preview_is_read_only_and_copy_verifies(self):
        plan = self.plan()
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertEqual(plan.estimated_bytes, self.source.stat().st_size)
        plan.revalidate(self.token)
        execute_copy(plan, 0, self.token)
        report = verify_output(self.output, self.token, source=self.source)
        self.assertTrue(report.equivalent)
        self.assertEqual(report.sha256, hashlib.sha256(b"abc" * 1_000_000).hexdigest())
        self.assertEqual(hash_file(self.source, self.token), report.sha256)

    def test_create_contained_directories(self):
        nested = self.destination / "one" / "two"
        create_destination_directory(self.destination, nested, self.token)
        self.assertTrue(nested.is_dir())
        with self.assertRaises(UnsafePath):
            create_destination_directory(self.destination, self.destination / ".." / "escape", self.token)
        (self.destination / "link").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            create_destination_directory(self.destination, self.destination / "link" / "escape", self.token)
        self.assertFalse((self.root / "escape").exists())

    def test_default_protection_and_plan_scoped_replacement(self):
        self.output.write_bytes(b"keep")
        plan = self.plan()
        with self.assertRaises(UnsafePath):
            plan.revalidate(self.token)
        with self.assertRaises(FileExistsError):
            execute_copy(plan, 0, self.token)
        self.assertEqual(self.output.read_bytes(), b"keep")
        approval = plan.authorize(replacements=[self.output])
        with self.assertRaises(FileExistsError):
            execute_copy(self.plan(), 0, self.token, authorization=approval)
        plan.revalidate(self.token, approval)
        execute_copy(plan, 0, self.token, authorization=approval)
        self.assertTrue(verify_output(self.output, self.token, source=self.source).equivalent)

    def test_late_destination_is_not_overwritten_at_publication(self):
        plan = self.plan()
        real_link = os.link

        def contender(src, dst, **kwargs):
            self.output.write_bytes(b"contender")
            return real_link(src, dst, **kwargs)

        with patch("romprepper.processing.files.os.link", side_effect=contender):
            with self.assertRaises(FileExistsError):
                execute_copy(plan, 0, self.token)
        self.assertEqual(self.output.read_bytes(), b"contender")
        self.assertEqual(list(self.destination.iterdir()), [self.output])
        with self.assertRaises(UnsafePath):
            plan.revalidate(self.token)

    def test_copy_interrupt_preserves_valid_existing_output(self):
        self.output.write_bytes(b"old")
        plan = self.plan()
        approval = plan.authorize(replacements=[self.output])

        def stop(_done, _total):
            self.token.cancel()

        with self.assertRaises(Cancelled):
            execute_copy(plan, 0, self.token, authorization=approval, progress=stop)
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(list(self.destination.iterdir()), [self.output])

    def test_copy_fails_when_fsync_reports_full_destination(self):
        with patch("romprepper.processing.files.os.fsync", side_effect=OSError(errno.ENOSPC, "No space")):
            with self.assertRaises(OSError):
                execute_copy(self.plan(), 0, self.token)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_source_modification_is_detected_and_temp_is_cleaned(self):
        plan = self.plan()

        def change(_done, _total):
            self.source.write_bytes(b"new")

        with self.assertRaises(UnsafePath):
            execute_copy(plan, 0, self.token, progress=change)
        self.assertEqual(self.source.read_bytes(), b"new")
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_path_escape_symlink_and_identity(self):
        alias = self.destination / "linked"
        alias.symlink_to(self.root, target_is_directory=True)
        os.link(self.source, self.output)
        for bad in (self.output, alias / "escape", self.destination / ".." / "escape"):
            with self.subTest(bad=bad):
                plan = preview([Request(Action.COPY, self.source, bad)], self.destination, self.token)
                self.assertTrue(plan.entries[0].issue)
                with self.assertRaises(UnsafePath):
                    plan.revalidate(self.token)
        self.output.unlink()
        self.output.symlink_to(self.source)
        self.assertTrue(self.plan().entries[0].issue)

    def test_collisions_and_missing_file(self):
        requests = [Request(Action.COPY, self.source, self.output),
                    Request(Action.COPY, self.source, self.output / "nested")]
        plan = preview(requests, self.destination, self.token)
        self.assertTrue(all(entry.collision for entry in plan.entries))
        self.source.unlink()
        self.assertIn("missing", self.plan().entries[0].issue.lower())

    def test_permissions_and_insufficient_space(self):
        with patch("romprepper.processing.plans.os.access", return_value=False):
            self.assertIn("not writable", self.plan().entries[0].issue)
        with patch("romprepper.processing.plans.free_bytes", return_value=0):
            self.assertIn("Insufficient destination storage", self.plan().issues)

    def test_destination_directory_swap_is_rejected(self):
        plan = self.plan()
        original = self.root / "original"
        self.destination.rename(original)
        self.destination.mkdir()
        with self.assertRaises(UnsafePath):
            execute_copy(plan, 0, self.token)
        self.assertEqual(list(original.iterdir()), [])
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_verification_distinguishes_existence_size_and_equivalence(self):
        self.assertFalse(verify_output(self.output, self.token).output_exists)
        self.output.write_bytes(b"xyz" * 1_000_000)
        generic = verify_output(self.output, self.token, expected_size=3_000_000)
        self.assertTrue(generic.size_matches)
        self.assertIsNone(generic.equivalent)
        self.assertFalse(verify_output(self.output, self.token, source=self.source).equivalent)
        self.token.cancel()
        with self.assertRaises(Cancelled):
            hash_file(self.output, self.token)

    def test_deletion_requires_scope_verification_exclusivity_and_revalidation(self):
        plan = self.plan(proposed_deletion=True)
        entry = plan.entries[0]
        approval = plan.authorize(deletions=[self.source])
        for auth, verified, exclusive in [(None, True, True), (approval, False, True),
                                         (approval, True, False)]:
            with self.assertRaises(UnsafePath):
                plan.validate_deletion(entry, auth, self.token,
                                       operation_verified=verified, exclusive_source=exclusive)
        plan.validate_deletion(entry, approval, self.token, operation_verified=True, exclusive_source=True)
        self.assertIsNotNone(snapshot(self.source))
        os.link(self.source, self.root / "shared")
        with self.assertRaises(UnsafePath):
            plan.validate_deletion(entry, approval, self.token,
                                   operation_verified=True, exclusive_source=True)

    def test_source_change_during_sync_does_not_publish(self):
        plan = self.plan()
        sync = os.fsync

        def change(fd):
            sync(fd)
            self.source.write_bytes(b"changed during sync")

        with patch("romprepper.processing.files.os.fsync", side_effect=change):
            with self.assertRaisesRegex(UnsafePath, "Source changed"):
                execute_copy(plan, 0, self.token)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_generic_verification_classifies_symlink_as_nonregular(self):
        self.output.symlink_to(self.source)
        result = verify_output(self.output, self.token)
        self.assertTrue(result.output_exists)
        self.assertFalse(result.regular_file)
        self.assertIsNone(result.equivalent)
