"""Opt-in end-to-end CHD source deletion on disposable Btrfs fixtures."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chd_fixtures import make_fixtures
from test_native_chd import track_contents
from romprepper.processing.cancellation import Cancellation
from romprepper.processing import chd, source_deletion, source_recovery
from romprepper.processing.chd import ChdOptions, execute_chd, prepare_chd
from romprepper.processing.disc_images import read_disc
from romprepper.processing.files import UnsafePath, _filesystem_type, open_directory, snapshot
from romprepper.processing.operations import State
from romprepper.processing.source_recovery import BTRFS_SUPER_MAGIC


@unittest.skipUnless(shutil.which("chdman"), "Install chdman to run native deletion tests")
class NativeDeletionTests(unittest.TestCase):
    def test_native_refusal_and_partial_commit(self):
        with tempfile.TemporaryDirectory(prefix="romprepper-native-delete-race-") as folder:
            root = Path(folder)
            with open_directory(root) as handle:
                if _filesystem_type(handle) != BTRFS_SUPER_MAGIC:
                    self.skipTest("Set TMPDIR to a disposable directory on Btrfs")
            cases = make_fixtures(root / "fixtures")
            image = cases["single"]
            track, = image.parent.glob("*.bin")
            original_bytes = {path: path.read_bytes() for path in (image, track)}

            def prepare(candidate=image):
                token = Cancellation()
                return token, prepare_chd(ChdOptions(candidate.parent, individual=candidate, recursive=False,
                                                      delete_sources=True), token)

            def execute(token, plan):
                return execute_chd(plan, {0}, token, lambda _: None,
                                   deletion=plan.deletion_approval({0}))

            token, plan = prepare()
            with self.assertRaisesRegex(UnsafePath, "authorization must match"):
                execute_chd(plan, {0}, token, lambda _: None)
            _, fresh = prepare()
            with self.assertRaisesRegex(UnsafePath, "authorization must match"):
                execute_chd(fresh, {0}, token, lambda _: None, deletion=plan.deletion_approval({0}))
            nested = image.parent / "nested"
            nested.mkdir()
            token, plan = prepare()
            (nested / "late.cue").write_text(f'FILE "../{track.name}" WAVE\nTRACK 01 AUDIO\n')
            with self.assertRaisesRegex(UnsafePath, "Disc set membership changed"):
                execute(token, plan)
            self.assertTrue(image.exists())
            self.assertFalse((image.parent / "Single data.chd").exists())
            token, plan = prepare()
            self.assertIn("Shared source reference", plan.candidates[0].deletion_issue)
            shared = execute(token, plan)
            self.assertEqual(shared.state, State.WARNINGS)
            self.assertFalse(shared.deleted_sources)
            self.assertEqual({p: p.read_bytes() for p in original_bytes}, original_bytes)
            (nested / "late.cue").unlink()
            (image.parent / "Single data.chd").unlink()

            token, plan = prepare()
            actual = chd.run_process

            def alter_readback(args, *extra, **kwargs):
                result = actual(args, *extra, **kwargs)
                if args[1:2] == ["extractcd"]:
                    readback = Path(kwargs["cwd"]) / "readback-1.bin"
                    with readback.open("r+b") as stream:
                        stream.write(b"different sectors")
                return result

            with patch.object(chd, "run_process", side_effect=alter_readback):
                bad = execute(token, plan)
            self.assertIn("readback content differs", " ".join(bad.errors))
            self.assertFalse(bad.deleted_sources)
            self.assertEqual({p: p.read_bytes() for p in original_bytes}, original_bytes)

            token, plan = prepare()

            def alter_layout(args, *extra, **kwargs):
                result = actual(args, *extra, **kwargs)
                if args[1:2] == ["extractcd"]:
                    descriptor = Path(kwargs["cwd"]) / "readback.cue"
                    descriptor.write_text(descriptor.read_text().replace(
                        "INDEX 01", "PREGAP 00:00:01\n    INDEX 01", 1))
                return result

            with patch.object(chd, "run_process", side_effect=alter_layout):
                layout = execute(token, plan)
            self.assertIn("readback layout differs", " ".join(layout.errors))
            self.assertFalse(layout.deleted_sources)

            token, plan = prepare()
            verify = chd.verify_published

            def change_published(outputs, cancellation):
                with outputs[0].path.open("ab") as stream:
                    stream.write(b"external output mutation")
                return verify(outputs, cancellation)

            with patch.object(chd, "verify_published", side_effect=change_published):
                changed_output = execute(token, plan)
            self.assertEqual(changed_output.state, State.FAILED)
            self.assertFalse(changed_output.deleted_sources)
            self.assertEqual({p: p.read_bytes() for p in original_bytes}, original_bytes)
            (image.parent / "Single data.chd").unlink()

            mixed = cases["mixed"]
            token, plan = prepare(mixed)
            rename = source_recovery.rename_noreplace

            def source_swap(*args):
                mixed.rename(mixed.with_suffix(".saved"))
                mixed.write_bytes(b"unexpected displaced contents")
                return rename(*args)

            with patch.object(source_recovery, "rename_noreplace", side_effect=source_swap):
                swapped = execute(token, plan)
            self.assertEqual(swapped.state, State.FAILED)
            self.assertFalse(swapped.deleted_sources)
            unexpected, = swapped.source_recoveries
            self.assertEqual(Path(unexpected).read_bytes(), b"unexpected displaced contents")
            self.assertTrue(mixed.with_suffix(".saved").exists())

            token, plan = prepare()
            real_unlink = source_deletion._unlink_isolated

            def cancel_after_unlink(isolated):
                receipt = real_unlink(isolated)
                token.cancel()
                return receipt

            with patch.object(source_deletion, "_unlink_isolated", side_effect=cancel_after_unlink):
                partial = execute(token, plan)
            self.assertEqual(partial.state, State.CANCELLED)
            self.assertEqual(partial.deleted_sources, (str(image),))
            retained, = partial.source_recoveries
            self.assertEqual(Path(retained).read_bytes(), original_bytes[track])
            self.assertTrue(Path(partial.completed[0]).is_file())

    def test_process_interruption_preserves_the_complete_isolated_set(self):
        with tempfile.TemporaryDirectory(prefix="romprepper-native-interrupt-") as folder:
            root = Path(folder)
            with open_directory(root) as handle:
                if _filesystem_type(handle) != BTRFS_SUPER_MAGIC:
                    self.skipTest("Set TMPDIR to a disposable directory on Btrfs")
            image = make_fixtures(root / "sources")["single"]
            original = {p.name: p.read_bytes() for p in image.parent.iterdir()}
            program = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from romprepper.processing import chd, source_deletion
from romprepper.processing.cancellation import Cancellation
image = Path(sys.argv[1])
token = Cancellation()
plan = chd.prepare_chd(chd.ChdOptions(None, individual=image, delete_sources=True), token)
with patch.object(source_deletion, "_unlink_isolated", side_effect=lambda *args: os._exit(77)):
    chd.execute_chd(plan, {0}, token, lambda _: None, deletion=plan.deletion_approval({0}))
"""
            launch = subprocess.run([sys.executable, "-c", program, str(image)], timeout=30)
            self.assertEqual(launch.returncode, 77)
            self.assertTrue(image.with_suffix(".chd").exists())
            recovered = set()
            for journal in image.parent.glob(".romprepper-source-recovery-*"):
                record = json.loads((journal / "source.json").read_text())
                self.assertEqual(set(record["related_sources"]), set(original))
                self.assertEqual((journal / "original").read_bytes(), original[record["filename"]])
                self.assertFalse(Path(record["source"]).exists())
                recovered.add(record["filename"])
            self.assertEqual(recovered, set(original))

    def test_real_deletion_layouts(self):
        with tempfile.TemporaryDirectory(prefix="romprepper-native-delete-") as folder:
            root = Path(folder)
            with open_directory(root) as handle:
                if _filesystem_type(handle) != BTRFS_SUPER_MAGIC:
                    self.skipTest("Set TMPDIR to a disposable directory on Btrfs")
            for key, image in make_fixtures(root / "sources").items():
                with self.subTest(layout=key):
                    token = Cancellation()
                    media = {"iso_cd": "CD", "iso_dvd": "DVD"}.get(key, "Automatic")
                    other = image.with_name("untouched.bin")
                    other.write_bytes(b"unrelated")
                    plan = prepare_chd(ChdOptions(None, individual=image, media=media, delete_sources=True), token)
                    item, = plan.candidates
                    originals = {path for path, _ in item.inputs}
                    self.assertEqual({original.path for original in item.originals}, originals, item.deletion_issue)
                    if item.disc.kind == "CD":
                        original_content = list(track_contents(item.disc))
                    else:
                        original_content = image.read_bytes()
                    result = execute_chd(plan, {0}, token, lambda _: None,
                                         deletion=plan.deletion_approval({0}))
                    self.assertEqual(result.state, State.COMPLETED, (result.errors, result.warnings))
                    self.assertEqual(set(result.deleted_sources), set(map(str, originals)))
                    self.assertTrue(all(not path.exists() for path in originals))
                    self.assertFalse(list(image.parent.glob(".romprepper-source-recovery-*")))
                    self.assertEqual(other.read_bytes(), b"unrelated")
                    output = Path(result.completed[0])

                    def invoke(*args):
                        return subprocess.run(["chdman", *args], cwd=output.parent, check=True,
                                              capture_output=True, timeout=60).stdout

                    verified = invoke("verify", "-i", output.name)
                    self.assertIn(b"Raw SHA1 verification successful!", verified)
                    self.assertIn(b"Overall SHA1 verification successful!", verified)
                    if item.disc.kind == "DVD":
                        invoke("extractdvd", "-i", output.name, "-o", "test-readback.iso")
                        self.assertEqual((output.parent / "test-readback.iso").read_bytes(), original_content)
                    else:
                        descriptor = "test.gdi" if key == "gdi" else "test.cue"
                        invoke("extractcd", "-i", output.name, "-o", descriptor, "-ob", "test-%t.bin", "-sb")
                        readback = output.parent / descriptor
                        disc = read_disc(output.parent, readback, snapshot(readback), "CD")
                        self.assertTrue(list(track_contents(disc)) == original_content)
