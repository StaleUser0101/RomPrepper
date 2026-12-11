import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import files, game_lists, replacement
from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.files import UnsafePath, directory_identity, open_directory, publish_output, snapshot
from romprepper.processing.game_lists import ListOptions, create_list, prepare_list
from romprepper.processing.operations import Result, export_result


class ProtectedReplacementTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.target = self.root / "output.csv"
        self.target.write_bytes(b"old")
        self.token = Cancellation()
        with open_directory(self.root) as parent:
            self.identity = directory_identity(parent)
        self.approval = replacement.capture_replacement(self.target, snapshot(self.target), self.token)

    def publish(self, write=lambda output: output.write(b"new")):
        return publish_output(self.target, self.approval.stamp, self.identity, self.token, write,
                              replacement=True, approval=self.approval)

    def test_atomic_replacement_preserves_historical_recovery(self):
        journal = self.root / (".romprepper-recovery-" + "a"*32)
        journal.mkdir()
        old = b"historical"
        (journal / "previous").write_bytes(old)
        (journal / "recovery.json").write_text(json.dumps({
            "schema": 1, "destination": str(self.target),
            "previous_sha256": hashlib.sha256(old).hexdigest(),
        }))
        with patch.object(os, "link", side_effect=AssertionError("replacement must not require hard links")):
            self.assertIsNone(self.publish())
        self.assertEqual(self.target.read_bytes(), b"new")
        self.assertEqual(list(self.root.glob(".romprepper-recovery-*")), [journal])
        self.assertFalse(list(self.root.glob(".romprepper-*.tmp")))
        with self.assertRaises(UnsafePath):
            replacement.restore_previous(journal, self.target, Cancellation())
        restored = self.root / "restored.csv"
        replacement.restore_previous(journal, restored, Cancellation())
        self.assertEqual(restored.read_bytes(), old)

    def test_changed_since_confirmation(self):
        self.target.write_bytes(b"external")
        with self.assertRaisesRegex(UnsafePath, "changed"):
            self.publish()
        self.assertEqual(self.target.read_bytes(), b"external")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_unverified_output_never_displaces_old_file(self):
        def verifier(output):
            output.write(b"invalid")
            raise UnsafePath("verification failed")

        with self.assertRaisesRegex(UnsafePath, "verification failed"):
            self.publish(verifier)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_target_changed_during_staging_is_preserved(self):
        def external_change(stream):
            stream.write(b"new")
            self.target.write_bytes(b"foreign")

        with self.assertRaisesRegex(UnsafePath, "changed"):
            self.publish(external_change)
        self.assertEqual(self.target.read_bytes(), b"foreign")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_failed_replace_keeps_old_bytes_and_removes_stage(self):
        with patch.object(os, "replace", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.publish()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_symlink_refused(self):
        self.target.unlink()
        elsewhere = self.root / "outside"
        elsewhere.write_bytes(b"outside")
        self.target.symlink_to(elsewhere)
        with self.assertRaisesRegex(UnsafePath, "symbolic"):
            self.publish()
        self.assertEqual(elsewhere.read_bytes(), b"outside")

    def test_cancelled_replacement_leaves_old_bytes(self):
        def cancel_while_writing(stream):
            stream.write(b"new")
            self.token.cancel()

        with self.assertRaises(Cancelled):
            self.publish(cancel_while_writing)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_late_cancel_and_sync_failure_report_commit(self):
        replace = os.replace

        def late_cancel(*args, **kwargs):
            replace(*args, **kwargs)
            self.token.cancel()

        with patch.object(os, "replace", side_effect=late_cancel):
            self.publish()
        self.assertEqual(self.target.read_bytes(), b"new")
        self.token = Cancellation()
        self.approval = replacement.capture_replacement(self.target, snapshot(self.target), self.token)
        with patch.object(files, "_sync_destination", side_effect=[None, OSError("sync failed")]):
            with self.assertRaises(files.PublishedOutputError):
                self.publish(lambda stream: stream.write(b"committed"))
        self.assertEqual(self.target.read_bytes(), b"committed")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_cancel_during_csv_verification_preserves_destination(self):
        options = ListOptions(self.root, self.root, self.target.name)
        (self.root / "game.rom").touch()
        plan = prepare_list(options, self.token)
        original = game_lists._verify_csv

        def cancel_verification(*args):
            self.token.cancel()
            return original(*args)

        with patch.object(game_lists, "_verify_csv", side_effect=cancel_verification):
            with self.assertRaises(Cancelled):
                create_list(plan, self.token, authorization=plan.approve_replacement())
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse(list(self.root.glob(".romprepper-*")))

    def test_process_exit_immediately_before_replace_preserves_old_file(self):
        program = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import open_directory, directory_identity, publish_output, snapshot
target = Path(sys.argv[1])
with open_directory(target.parent) as parent:
    identity = directory_identity(parent)
    with patch.object(os, "replace", side_effect=lambda *args, **kwargs: os._exit(75)):
        publish_output(target, snapshot(target), identity, Cancellation(), lambda out: out.write(b"new"),
                       replacement=True)
"""
        child = subprocess.run([sys.executable, "-c", program, str(self.target)], timeout=15)
        self.assertEqual(child.returncode, 75)
        self.assertEqual(self.target.read_bytes(), b"old")
        stage, = self.root.glob(".romprepper-*.tmp")
        self.assertEqual(stage.read_bytes(), b"new")

    def test_list_approval_is_bound_to_preview_and_journal_is_not_scanned(self):
        (self.root / "game.rom").touch()
        options = ListOptions(self.root, self.root, self.target.name, recursive=True)
        plan = prepare_list(options, self.token)
        approved = plan.approve_replacement()
        another = prepare_list(options, self.token)
        with self.assertRaisesRegex(UnsafePath, "this preview"):
            create_list(another, self.token, authorization=approved)
        create_list(plan, self.token, authorization=approved)
        self.assertEqual(prepare_list(options, self.token).rows, ("game.rom",))

    def test_report_decline_replace_and_change_during_confirmation(self):
        result = Result(summary="new report")
        self.assertFalse(export_result(result, self.target, self.token))
        self.assertEqual(self.target.read_bytes(), b"old")
        recovery = []
        self.assertTrue(export_result(result, self.target, self.token, confirm_replace=lambda _: True,
                                      on_recovery=recovery.append))
        self.assertEqual(recovery, [])
        self.assertEqual(json.loads(self.target.read_bytes())["summary"], "new report")

        def edit_during_confirmation(path):
            path.write_bytes(b"external")
            return True

        with self.assertRaisesRegex(UnsafePath, "changed"):
            export_result(result, self.target, self.token, confirm_replace=edit_during_confirmation)
        self.assertEqual(self.target.read_bytes(), b"external")
