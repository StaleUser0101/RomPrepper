import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import game_lists, replacement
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

    def journal(self):
        journals = list(self.root.glob(".romprepper-recovery-*"))
        self.assertEqual(len(journals), 1)
        self.assertFalse(list(self.root.glob(".romprepper-*.tmp")))
        return journals[0]

    def test_success_retains_actual_inode_and_verified_recovery(self):
        previous = self.publish()
        self.assertEqual(previous.stat().st_ino, self.approval.stamp.inode)
        self.assertEqual(previous.read_bytes(), b"old")
        self.assertEqual(self.target.read_bytes(), b"new")
        self.assertTrue((previous.parent / "completed.json").is_file())
        self.assertFalse((previous.parent / "staged").exists())
        with self.assertRaises(UnsafePath):
            replacement.restore_previous(previous.parent, self.target, Cancellation())
        restored = self.root / "restored.csv"
        replacement.restore_previous(previous.parent, restored, Cancellation())
        self.assertEqual(restored.read_bytes(), b"old")
        self.assertEqual(self.target.read_bytes(), b"new")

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

    def test_actual_displaced_inode_retained_on_external_swap(self):
        move = replacement._rename_noreplace

        def swapped(parent, name, journal, previous):
            outsider = self.root / "external"
            outsider.write_bytes(b"external")
            self.target.rename(self.root / "original held by external writer")
            outsider.rename(self.target)
            move(parent, name, journal, previous)

        with patch.object(replacement, "_rename_noreplace", side_effect=swapped):
            with self.assertRaisesRegex(UnsafePath, "displaced file differs"):
                self.publish()
        self.assertFalse(self.target.exists())
        journal = self.journal()
        self.assertEqual((journal / "previous").read_bytes(), b"external")
        self.assertEqual((journal / "staged").read_bytes(), b"new")
        with self.assertRaisesRegex(UnsafePath, "differ"):
            replacement.restore_previous(journal, self.target, Cancellation())
        self.assertFalse(self.target.exists())

    def test_external_in_place_change_at_displacement(self):
        move = replacement._rename_noreplace

        def changed(*args):
            # Restore mtime and size to force content verification.
            old = self.target.stat()
            self.target.write_bytes(b"bad")
            os.utime(self.target, ns=(old.st_atime_ns, old.st_mtime_ns))
            move(*args)

        with patch.object(replacement, "_rename_noreplace", side_effect=changed):
            with self.assertRaisesRegex(UnsafePath, "displaced file differs"):
                self.publish()
        self.assertEqual((self.journal() / "previous").read_bytes(), b"bad")

    def test_target_recreated_before_publication_and_recovery(self):
        link = os.link

        def recreated(source, target, **kwargs):
            if source == "staged":
                self.target.write_bytes(b"external")
            return link(source, target, **kwargs)

        with patch.object(replacement.os, "link", side_effect=recreated):
            with self.assertRaisesRegex(UnsafePath, "not published"):
                self.publish()
        journal = self.journal()
        self.assertEqual((journal / "previous").read_bytes(), b"old")
        self.assertEqual((journal / "staged").read_bytes(), b"new")
        with self.assertRaises(UnsafePath):
            replacement.restore_previous(journal, self.target, Cancellation())
        self.assertEqual(self.target.read_bytes(), b"external")

    def test_recovery_directory_collision_never_touches_existing_recovery(self):
        existing = self.root / (".romprepper-recovery-" + "0" * 32)
        existing.mkdir()
        (existing / "previous").write_bytes(b"precious")
        with patch.object(replacement.secrets, "token_hex", return_value="0" * 32):
            with self.assertRaises(FileExistsError):
                self.publish()
        self.assertEqual((existing / "previous").read_bytes(), b"precious")
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_storage_permission_unsupported_and_metadata_failure(self):
        with patch.object(replacement, "free_bytes", return_value=0):
            with self.assertRaisesRegex(UnsafePath, "Insufficient storage"):
                self.publish()
        with patch.object(replacement.os, "mkdir", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.publish()
        for index, code in enumerate((errno.EOPNOTSUPP, errno.EACCES), 1):
            with patch.object(replacement, "_rename_noreplace", side_effect=OSError(code, "refused")):
                with self.assertRaisesRegex(UnsafePath, "Displacement did not complete"):
                    self.publish()
            self.assertEqual(len(list(self.root.glob(".romprepper-recovery-*"))), index)
        record = replacement._record

        def truncated(directory, name, data):
            record(directory, name, {"incomplete": True})
            raise OSError("metadata write interrupted")

        before = set(self.root.iterdir())
        with patch.object(replacement, "_record", side_effect=truncated):
            with self.assertRaisesRegex(UnsafePath, "metadata write interrupted"):
                self.publish()
        journal, = set(self.root.iterdir()) - before
        with self.assertRaisesRegex(UnsafePath, "Invalid recovery metadata"):
            replacement.restore_previous(journal, self.root / "restore", Cancellation())
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_symlink_refused(self):
        self.target.unlink()
        elsewhere = self.root / "outside"
        elsewhere.write_bytes(b"outside")
        self.target.symlink_to(elsewhere)
        with self.assertRaisesRegex(UnsafePath, "symbolic"):
            self.publish()
        self.assertEqual(elsewhere.read_bytes(), b"outside")

    def test_cancel_before_staging_during_write_and_before_displacement(self):
        self.token.cancel()
        with self.assertRaises(Cancelled):
            self.publish()
        self.token = Cancellation()

        def cancel_write(output):
            output.write(b"partial")
            self.token.cancel()

        with self.assertRaises(Cancelled):
            self.publish(cancel_write)
        self.assertEqual(list(self.root.iterdir()), [self.target])
        self.token = Cancellation()
        record = replacement._record

        def cancel_record(*args):
            record(*args)
            self.token.cancel()

        with patch.object(replacement, "_record", side_effect=cancel_record):
            with self.assertRaisesRegex(Cancelled, "Displacement did not complete"):
                self.publish()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse((self.journal() / "previous").exists())

    def test_cancel_after_displacement_keeps_both_files(self):
        move = replacement._rename_noreplace

        def cancel_move(*args):
            move(*args)
            self.token.cancel()

        with patch.object(replacement, "_rename_noreplace", side_effect=cancel_move):
            with self.assertRaisesRegex(Cancelled, "displaced file is retained"):
                self.publish()
        journal = self.journal()
        self.assertFalse(self.target.exists())
        self.assertEqual((journal / "previous").read_bytes(), b"old")
        self.assertEqual((journal / "staged").read_bytes(), b"new")

    def test_late_cancellation_and_failed_completion_metadata(self):
        record = replacement._record

        def cancel_on_completion(directory, name, data):
            if name == "completed.json":
                self.token.cancel()
            record(directory, name, data)

        with patch.object(replacement, "_record", side_effect=cancel_on_completion):
            self.assertEqual(self.publish().read_bytes(), b"old")
        self.assertEqual(self.target.read_bytes(), b"new")
        self.token = Cancellation()
        self.approval = replacement.capture_replacement(self.target, snapshot(self.target), self.token)

        def fail_on_completion(directory, name, data):
            if name == "completed.json":
                raise OSError("unable to mark complete")
            record(directory, name, data)

        with patch.object(replacement, "_record", side_effect=fail_on_completion):
            with self.assertRaisesRegex(UnsafePath, "New output was published"):
                self.publish(lambda output: output.write(b"third"))
        self.assertEqual(self.target.read_bytes(), b"third")
        pending, = (entry for entry in self.root.glob(".romprepper-recovery-*")
                    if not (entry / "completed.json").exists())
        self.assertEqual((pending / "previous").read_bytes(), b"new")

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

    def test_cancel_after_old_file_verification_before_new_publication(self):
        digest = replacement._digest_at

        def cancel_after_verification(directory, name, expected, cancellation):
            result = digest(directory, name, expected, cancellation)
            if name == "previous":
                cancellation.cancel()
            return result

        with patch.object(replacement, "_digest_at", side_effect=cancel_after_verification):
            with self.assertRaisesRegex(Cancelled, "displaced file is retained"):
                self.publish()
        journal = self.journal()
        self.assertEqual((journal / "previous").read_bytes(), b"old")
        self.assertEqual((journal / "staged").read_bytes(), b"new")
        self.assertFalse(self.target.exists())

    def test_unsupported_hard_links_leave_destination_in_place(self):
        with patch.object(replacement.os, "link", side_effect=OSError(errno.EOPNOTSUPP, "hard links unsupported")):
            with self.assertRaisesRegex(UnsafePath, "Protected replacement is unavailable"):
                self.publish()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_process_exit_immediately_after_displacement(self):
        code = """
import os, sys
from pathlib import Path
from romprepper.processing import replacement
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import directory_identity, open_directory, publish_output, snapshot

target = Path(sys.argv[1])
move = replacement._rename_noreplace
def interrupt(*args):
    move(*args)
    os._exit(64)
replacement._rename_noreplace = interrupt
with open_directory(target.parent) as parent:
    publish_output(target, snapshot(target), directory_identity(parent), Cancellation(),
                   lambda stream: stream.write(b'new'), replacement=True)
"""
        process = subprocess.run([sys.executable, "-c", code, str(self.target)], timeout=10)
        self.assertEqual(process.returncode, 64)
        journal, = self.root.glob(".romprepper-recovery-*")
        self.assertFalse(self.target.exists())
        self.assertFalse((journal / "completed.json").exists())
        self.assertEqual((journal / "staged").read_bytes(), b"new")
        replacement.restore_previous(journal, self.target, Cancellation())
        self.assertEqual(self.target.read_bytes(), b"old")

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
        self.assertEqual(recovery[0].read_bytes(), b"old")
        self.assertEqual(json.loads(self.target.read_bytes())["summary"], "new report")

        def edit_during_confirmation(path):
            path.write_bytes(b"external")
            return True

        with self.assertRaisesRegex(UnsafePath, "changed"):
            export_result(result, self.target, self.token, confirm_replace=edit_during_confirmation)
        self.assertEqual(self.target.read_bytes(), b"external")
