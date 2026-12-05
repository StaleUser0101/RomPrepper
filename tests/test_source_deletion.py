import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import extract_files, source_deletion, source_recovery
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath, _filesystem_type, open_directory
from romprepper.processing.operations import State
from romprepper.systems import ArchiveMethod, GameSystem


class SourceDeletionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = self.root = Path(work.name)
        self.source = root / "source"
        self.source.mkdir()
        self.output = root / "output"
        self.token = Cancellation()
        # Btrfs is tested separately. Unit tests also run on temporary filesystems.
        with open_directory(self.source) as parent:
            btrfs = _filesystem_type(parent) == source_recovery.BTRFS_SUPER_MAGIC
        if not btrfs:
            gate = patch.object(source_recovery, "_check_filesystem")
            gate.start()
            self.addCleanup(gate.stop)

    def archive(self, name, *, txt=False):
        path = self.source / name
        with zipfile.ZipFile(path, "w") as container:
            container.writestr(f"{path.stem}.nes", b"source data")
            if txt:
                container.writestr("omitted.txt", b"omission")
        return path

    def plan(self, *, keep=False):
        system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                            (".nes",), ArchiveMethod.KEEP if keep else ArchiveMethod.EXTRACT)
        options = extract_files.ExtractOptions(self.source, self.output, system, delete_sources=True)
        return extract_files.prepare_extract(options, self.token)

    def execute(self, plan):
        return extract_files.execute_extract(plan, plan.initial_selection, self.token, lambda _: None,
                                             source_approval=plan.source_approval(plan.initial_selection))

    def test_success_preserves_unrelated_and_historical_recovery(self):
        source = self.archive("game.zip")
        old = self.source / (".romprepper-source-recovery-" + "a" * 32)
        old.mkdir()
        (old / "original").write_bytes(b"historical")
        other = self.source / "game-unrelated.bin"
        other.write_bytes(b"unrelated")
        result = self.execute(self.plan())
        self.assertEqual(result.deleted_sources, (str(source),))
        self.assertFalse(source.exists())
        self.assertEqual(list(self.source.glob(".romprepper-source-recovery-*")), [old])
        self.assertEqual((old / "original").read_bytes(), b"historical")
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_distinct_authorization_and_excluded_content(self):
        path = self.archive("game.zip", txt=True)
        eligible = self.archive("verified.zip")
        plan = self.plan()
        approval = plan.source_approval(plan.initial_selection)
        legacy = source_recovery.SourceApproval(approval.plan_id, approval.selection, approval.originals)
        with self.assertRaisesRegex(UnsafePath, "authorization must match"):
            extract_files.execute_extract(plan, plan.initial_selection, self.token, lambda _: None,
                                         source_approval=legacy)
        report = self.execute(plan)
        self.assertTrue(path.exists())
        self.assertFalse(eligible.exists())
        self.assertIn("TXT", " ".join(report.warnings))

    def test_cancellation_after_isolation_retains_contents_and_stops(self):
        path = self.archive("first.zip")
        second = self.archive("second.zip")
        before = path.read_bytes()
        plan = self.plan()
        rename = source_recovery.rename_noreplace

        def cancel_after_move(*args):
            rename(*args)
            self.token.cancel()

        with patch.object(source_recovery, "rename_noreplace", side_effect=cancel_after_move):
            result = self.execute(plan)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertFalse(result.deleted_sources)
        self.assertEqual(Path(result.source_recoveries[0]).read_bytes(), before)
        self.assertTrue(second.exists())

    def test_source_swap_preserves_unexpected_bytes(self):
        path = self.archive("first.zip")
        second = self.archive("second.zip")
        plan = self.plan()
        rename = source_recovery.rename_noreplace

        def swap(*args):
            path.rename(path.with_suffix(".saved"))
            path.write_bytes(b"other inode")
            rename(*args)

        with patch.object(source_recovery, "rename_noreplace", side_effect=swap):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertFalse(result.deleted_sources)
        self.assertEqual(Path(result.source_recoveries[0]).read_bytes(), b"other inode")
        self.assertTrue(path.with_suffix(".saved").exists())
        self.assertTrue(second.exists())

    def test_intact_copy_is_byte_identical_and_no_extra_source_is_retained(self):
        path = self.archive("kept.zip", txt=True)
        source = path.read_bytes()
        result = self.execute(self.plan(keep=True))
        self.assertEqual(result.deleted_sources, (str(path),))
        self.assertEqual((self.output / "games" / path.name).read_bytes(), source)
        self.assertEqual(list(self.source.iterdir()), [])

    @unittest.skipUnless(shutil.which("bsdtar"), "7z fixture writer unavailable")
    def test_actual_7z_member_verification_and_deletion(self):
        contents = self.root / "game.nes"
        contents.write_bytes(b"7z deletion fixture")
        path = self.source / "fixture.7z"
        subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(path), "-C",
                        str(contents.parent), contents.name], check=True, timeout=20,
                       env={**os.environ, "TMPDIR": "/tmp"})
        result = self.execute(self.plan())
        self.assertEqual(result.deleted_sources, (str(path),))
        self.assertEqual((self.output / "games" / contents.name).read_bytes(), contents.read_bytes())
        self.assertEqual(list(self.source.iterdir()), [])

    def test_partial_deletion_report_on_late_cancel(self):
        first = self.archive("first.zip")
        second = self.archive("second.zip")
        plan = self.plan()
        function = source_deletion.delete_original

        def cancel_after_commit(*args, **kwargs):
            receipt = function(*args, **kwargs)
            self.token.cancel()
            return receipt

        with patch.object(extract_files, "delete_original", side_effect=cancel_after_commit):
            result = self.execute(plan)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertEqual(result.deleted_sources, (str(first),))
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(result.source_recoveries)

    def test_interruption_before_unlink_keeps_manually_recoverable_bytes(self):
        original = self.archive("game.zip")
        payload = original.read_bytes()
        program = r"""
import os, sys
from pathlib import Path
from unittest.mock import patch
from romprepper.processing import extract_files, source_deletion, source_recovery
from romprepper.processing.cancellation import Cancellation
from romprepper.systems import ArchiveMethod, GameSystem

root = Path(sys.argv[1])
system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games", (".nes",), ArchiveMethod.EXTRACT)
options = extract_files.ExtractOptions(root / "source", root / "output", system, delete_sources=True)
token = Cancellation()
unlink = os.unlink
def interrupt(name, *args, **kwargs):
    if name == "original":
        os._exit(77)
    return unlink(name, *args, **kwargs)

with patch.object(source_recovery, "_check_filesystem"):
    plan = extract_files.prepare_extract(options, token)
    with patch.object(source_deletion.os, "unlink", interrupt):
        extract_files.execute_extract(plan, {0}, token, lambda _: None, source_approval=plan.source_approval({0}))
"""
        run = subprocess.run([sys.executable, "-c", program, str(self.root)], env=os.environ,
                             check=False, timeout=20)
        self.assertEqual(run.returncode, 77)
        journal, = self.source.glob(".romprepper-source-recovery-*")
        self.assertFalse(original.exists())
        self.assertEqual((journal / "original").read_bytes(), payload)
        restored = self.source / "restored.zip"
        source_recovery.restore_original(journal, restored, self.token)
        self.assertEqual(restored.read_bytes(), payload)
