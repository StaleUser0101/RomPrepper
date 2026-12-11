import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import extract_files as extract, source_recovery as recover
from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.files import UnsafePath, hash_file, snapshot
from romprepper.processing.operations import State
from romprepper.systems import ArchiveMethod, GameSystem


class SourceRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.target = self.root / "output"
        self.token = Cancellation()
        # Exercise the actual primitives on the test filesystem. The platform gate
        # is checked separately so the ordinary suite also works on tmpfs.
        gate = patch.object(recover, "_check_filesystem")
        gate.start()
        self.addCleanup(gate.stop)

    def archive(self, name="one.zip", members=(("folder/game.rom", b"game"),)):
        path = self.source / name
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for member, data in members:
                bundle.writestr(member, data)
        return path

    def plan(self, *, keep=False, **options):
        system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                            (".rom",), ArchiveMethod.KEEP if keep else ArchiveMethod.EXTRACT)
        return extract.prepare_extract(extract.ExtractOptions(self.source, self.target, system, **options), self.token)

    def run_plan(self, plan, *, approve=False, selection=None, report=lambda _: None):
        selection = plan.initial_selection if selection is None else selection
        authorization = plan.source_approval(selection) if approve else None
        return extract.execute_extract(plan, selection, self.token, report, source_approval=authorization)

    def test_default_preserves_archives_and_confirmation_is_bound_to_preview(self):
        archive = self.archive()
        default = self.plan()
        self.assertFalse(default.source_approval({0}).originals)
        current = self.plan(move_sources=True)
        self.assertEqual(list(self.source.iterdir()), [archive])
        self.assertFalse(self.target.exists())
        self.assertEqual(current.source_approval({0}).originals[0].path, archive)
        with self.assertRaisesRegex(UnsafePath, "authorization must match"):
            self.run_plan(current)
        with self.assertRaisesRegex(UnsafePath, "authorization must match"):
            extract.execute_extract(self.plan(move_sources=True), {0}, self.token, lambda _: None,
                                    source_approval=current.source_approval({0}))
        self.assertFalse(self.target.exists())
        self.assertEqual(self.run_plan(default).state, State.COMPLETED)
        self.assertTrue(archive.exists())

    def test_complete_extraction_relocates_actual_archive_and_restores_to_unused_name(self):
        archive = self.archive()  # TXT exclusion enabled, but there are no TXT members.
        before = archive.read_bytes()
        inode = archive.stat().st_ino
        result = self.run_plan(self.plan(move_sources=True), approve=True)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertFalse(archive.exists())
        original = Path(result.source_recoveries[0])
        self.assertEqual(original.stat().st_ino, inode)
        self.assertEqual(original.read_bytes(), before)
        pending = json.loads((original.parent / "source.json").read_bytes())
        done = json.loads((original.parent / "completed.json").read_bytes())
        self.assertEqual(pending["source"], str(archive))
        self.assertEqual(pending["outputs"], [str(self.target / "games/folder/game.rom")])
        self.assertEqual(done["verified_sha256"], hash_file(original, self.token))
        restored = self.source / "restored.zip"
        recover.restore_original(original.parent, restored, self.token)
        with self.assertRaises((UnsafePath, FileExistsError)):
            recover.restore_original(original.parent, restored, self.token)
        self.assertEqual(restored.read_bytes(), before)
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual(self.plan(recursive=True).candidates[0].source, restored)

    def test_intact_copy_uses_expected_hash_and_confirmation_for_exact_selection(self):
        first = self.archive("one.zip")
        second = self.archive("two.zip")
        plan = self.plan(keep=True, move_sources=True)
        with self.assertRaisesRegex(UnsafePath, "authorization must match"):
            extract.execute_extract(plan, {1}, self.token, lambda _: None, source_approval=plan.source_approval({0}))
        original_bytes = first.read_bytes()
        result = self.run_plan(plan, approve=True, selection={0})
        self.assertEqual(Path(result.source_recoveries[0]).read_bytes(), original_bytes)
        self.assertEqual((self.target / "games/one.zip").read_bytes(), original_bytes)
        self.assertTrue(second.exists())

    def test_excluded_txt_and_explicit_directory_are_ineligible(self):
        one = self.archive("one.zip", (("one.rom", b"rom"), ("readme.TXT", b"info")))
        two = self.archive("two.zip", (("empty/", b""), ("two.rom", b"second")))
        plan = self.plan(move_sources=True)
        self.assertIn("TXT members", plan.candidates[0].recovery_issue)
        self.assertIn("directory entries", plan.candidates[1].recovery_issue)
        self.assertEqual(plan.source_approval({0, 1}).originals, ())
        result = self.run_plan(plan)
        self.assertEqual(result.state, State.WARNINGS)
        self.assertTrue(one.exists() and two.exists())
        self.assertFalse(result.source_recoveries)

    def test_partial_publication_and_verification_failure_preserve_all_sources(self):
        first = self.archive("one.zip", (("first.rom", b"first"),))
        second = self.archive("two.zip", (("second.rom", b"second"),))
        plan = self.plan(move_sources=True)
        publish = extract.publish_output

        def fail_second(path, *args, **kwargs):
            if path.name == "second.rom":
                raise OSError(errno.ENOSPC, "injected publication failure")
            return publish(path, *args, **kwargs)

        with patch.object(extract, "publish_output", side_effect=fail_second):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertTrue((self.target / "games/first.rom").exists())
        self.assertTrue(first.exists() and second.exists())
        self.assertFalse(result.source_recoveries)

    def test_missing_staged_member_and_protected_output_cannot_authorize_recovery(self):
        archive = self.archive()
        plan = self.plan(move_sources=True)
        inspect = extract._archive

        def missing(source, cancellation, stage=None):
            members = inspect(source, cancellation, stage)
            if stage is not None:
                (stage / "0").unlink()
            return members

        with patch.object(extract, "_archive", side_effect=missing):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("missing staged", " ".join(result.errors))
        self.assertTrue(archive.exists())
        target = self.target / "games/folder/game.rom"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"protected")
        blocked = self.plan(move_sources=True)
        self.assertFalse(blocked.initial_selection)
        self.assertIn("Protected", blocked.candidates[0].recovery_issue)
        self.assertFalse(blocked.source_approval(()).originals)

    def test_changed_output_before_recovery_stops_all_relocation(self):
        archive = self.archive()
        plan = self.plan(move_sources=True)
        output = self.target / "games/folder/game.rom"
        publish = extract.publish_output

        def substituted(path, *args, **kwargs):
            receipt = publish(path, *args, **kwargs)
            output.write_bytes(b"fake")
            return receipt

        with patch.object(extract, "publish_output", side_effect=substituted):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("Published output changed", " ".join(result.errors))
        self.assertTrue(archive.exists())
        self.assertFalse(result.source_recoveries)

    def test_source_changed_after_preview_is_rejected(self):
        archive = self.archive()
        plan = self.plan(move_sources=True)
        archive.write_bytes(b"new bytes")
        with self.assertRaisesRegex(UnsafePath, "Source changed"):
            self.run_plan(plan, approve=True)
        self.assertFalse(self.target.exists())
        self.assertEqual(archive.read_bytes(), b"new bytes")

    def test_unsupported_sources_preserved_and_processing_continues(self):
        archive = self.archive()
        with patch.object(recover, "_check_filesystem", side_effect=UnsafePath("filesystem unavailable")):
            plan = self.plan(move_sources=True)
        self.assertIn("filesystem unavailable", plan.candidates[0].recovery_issue)
        result = self.run_plan(plan)
        self.assertEqual(result.state, State.WARNINGS)
        self.assertTrue(archive.exists())
        self.assertTrue((self.target / "games/folder/game.rom").exists())

    def test_external_swap_retains_actual_displaced_entry_and_stops_other_moves(self):
        first = self.archive("one.zip", (("one.rom", b"one"),))
        second = self.archive("two.zip", (("two.rom", b"two"),))
        plan = self.plan(move_sources=True)
        move = recover.rename_noreplace
        held = self.source / "external-saved"
        before = first.read_bytes()

        def swap(*args):
            first.rename(held)
            first.write_bytes(b"unrelated entry")
            move(*args)

        with patch.object(recover, "rename_noreplace", side_effect=swap):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertTrue(second.exists())
        self.assertEqual(held.read_bytes(), before)
        retained = Path(result.source_recoveries[0])
        self.assertEqual(retained.read_bytes(), b"unrelated entry")
        self.assertIn(str(retained), " ".join(result.errors))
        with self.assertRaisesRegex(UnsafePath, "manifest"):
            recover.restore_original(retained.parent, self.source / "safe.zip", self.token)

    def test_cancel_before_and_after_first_relocation(self):
        first = self.archive("one.zip", (("one.rom", b"one"),))
        second = self.archive("two.zip", (("two.rom", b"two"),))
        plan = self.plan(move_sources=True)

        def cancel_processing(progress):
            if progress.current.startswith("Publishing"):
                self.token.cancel()

        result = self.run_plan(plan, approve=True, report=cancel_processing)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertTrue(first.exists() and second.exists())
        self.assertFalse(result.source_recoveries)
        self.token = Cancellation()
        move = recover.rename_noreplace

        def cancel_after(*args):
            move(*args)
            self.token.cancel()

        with patch.object(recover, "rename_noreplace", side_effect=cancel_after):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.CANCELLED, result.errors)
        original = Path(result.source_recoveries[0])
        self.assertTrue((original.parent / "completed.json").is_file())
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())

    def test_unsafe_source_and_cross_filesystem_refuse(self):
        path = self.archive()
        link = self.source / "link.zip"
        link.symlink_to(path)
        with self.assertRaisesRegex(UnsafePath, "symbolic"):
            recover.capture_original(self.source, link, snapshot(path), self.token)
        link.unlink()
        plan = self.plan(move_sources=True)
        with patch.object(recover, "rename_noreplace", side_effect=OSError(errno.EXDEV, "cross-device")):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertTrue(path.exists())
        self.assertFalse(result.source_recoveries)

    def test_recovery_filename_collision_preserves_both(self):
        archive = self.archive()
        plan = self.plan(move_sources=True)
        journal = self.source / (".romprepper-source-recovery-" + "a" * 32)
        journal.mkdir()
        previous = journal / "original"
        previous.write_bytes(b"previous")
        with patch.object(recover.secrets, "token_hex", return_value="a" * 32):
            result = self.run_plan(plan, approve=True)
        self.assertEqual(result.state, State.FAILED)
        self.assertTrue(archive.exists())
        self.assertEqual(previous.read_bytes(), b"previous")

    def test_process_exit_after_relocation_preserves_prepared_record(self):
        archive = self.archive()
        before = archive.read_bytes()
        script = '''
import os, sys
from pathlib import Path
from romprepper.processing import extract_files as e, source_recovery as r
from romprepper.processing.cancellation import Cancellation
from romprepper.systems import GameSystem, ArchiveMethod

root = Path(sys.argv[1])
system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games", (".rom",), ArchiveMethod.EXTRACT)
token = Cancellation()
r._check_filesystem = lambda _parent, **_kwargs: None
plan = e.prepare_extract(e.ExtractOptions(root / "source", root / "output", system, move_sources=True), token)
move = r.rename_noreplace
def crash(*args):
    move(*args)
    os._exit(76)
r.rename_noreplace = crash
e.execute_extract(plan, {0}, token, lambda _: None, source_approval=plan.source_approval({0}))
'''
        run = subprocess.run([sys.executable, "-c", script, str(self.root)], timeout=15)
        self.assertEqual(run.returncode, 76)
        self.assertFalse(archive.exists())
        journal, = self.source.glob(".romprepper-source-recovery-*")
        self.assertTrue((journal / "source.json").is_file())
        self.assertFalse((journal / "completed.json").exists())
        restored = self.source / "restored.zip"
        recover.restore_original(journal, restored, self.token)
        self.assertEqual(restored.read_bytes(), before)
