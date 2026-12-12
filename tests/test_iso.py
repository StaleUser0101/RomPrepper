import struct
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath
from romprepper.processing.iso import IsoOptions, execute_iso, prepare_iso
from romprepper.processing.operations import State

BANNER = "binchunker for Unix, version 1.2.2 by Heikki"
USAGE = "Usage: bchunk [-v] [-w (wav)] [-s (swabaudio)] <image.bin> <image.cue> <basename>"
FAKE = r'''
from pathlib import Path
import re
import sys
import time
import wave

if len(sys.argv) == 1:
    print("binchunker for Unix, version 1.2.2 by Heikki")
    print("Usage: bchunk [-v] [-w (wav)] [-s (swabaudio)]")
    print("         <image.bin> <image.cue> <basename>")
    sys.exit(1)
assert sys.argv[1:] in (
    ["disc.bin", "disc.cue", "track"],
    ["-w", "disc.bin", "disc.cue", "track"],
)
behavior = Path(__file__).with_suffix(".behavior")
mode = behavior.read_text() if behavior.exists() else ""
if mode == "failure":
    sys.exit(4)
if mode == "wait":
    Path(__file__).with_suffix(".started").touch()
    time.sleep(15)
data = Path("disc.bin").read_bytes()
cue = Path("disc.cue").read_text()
assert cue.startswith('FILE "disc.bin" BINARY\n')
tracks = re.findall(r"TRACK (\d+) (\S+)\s+INDEX 01 (\d+):(\d+):(\d+)", cue)
starts = [75 * (60 * int(m) + int(s)) + int(f) for _, _, m, s, f in tracks]
for index, (number, kind, *_) in enumerate(tracks):
    block = data[starts[index]*2352:(starts[index+1]*2352 if index+1<len(starts) else len(data))]
    if mode == "missing" and index == 0:
        continue
    if kind == "AUDIO":
        if mode == "swap":
            block = b"".join(block[i:i+2][::-1] for i in range(0, len(block), 2))
        if "-w" in sys.argv:
            with wave.open("track" + number + ".wav", "wb") as output:
                output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                output.writeframes(block)
            if mode == "bad wav":
                path = Path("track" + number + ".wav")
                path.write_bytes(b"bad!" + path.read_bytes()[4:])
        else:
            Path("track" + number + ".cdr").write_bytes(block)
    else:
        offset = 16 if kind == "MODE1/2352" else 24
        logical = b"".join(block[i+offset:i+offset+2048] for i in range(0, len(block), 2352))
        if mode == "corrupt":
            logical = bytes([logical[0] ^ 1]) + logical[1:]
        if mode == "truncate":
            logical = logical[:-1]
        Path("track" + number + ".iso").write_bytes(logical)
if mode == "extra":
    Path("unexpected").touch()
'''

SECTOR_SYNC = b"\0" + b"\xff" * 10 + b"\0"


def data_sector(payload, *, mode=1, form2=False):
    prefix = SECTOR_SYNC + bytes((0, 2, 0, mode))
    if mode == 2:
        prefix += bytes((0, 0, 0x20 if form2 else 0x08, 0)) * 2
    return (prefix + payload).ljust(2352, b"\0")


def image(folder, *, stem="Game [é] & title", modes=("MODE1/2352", "AUDIO"), form2=False):
    folder.mkdir(parents=True, exist_ok=True)
    cue = folder / f"{stem}.CUE"
    binary = folder / f"{stem}.bin"
    lines = [f'FILE "{binary.name}" BINARY']
    payloads, sectors = [], []
    for index, mode in enumerate(modes):
        lines.extend((f"  TRACK {index + 1:02} {mode}", f"    INDEX 01 00:00:{index:02}"))
        payload = (struct.pack("<hh", -1234, 2345) * 588 if mode == "AUDIO"
                   else bytes((index + 42,)) * 2048)
        payloads.append(payload)
        sectors.append(payload if mode == "AUDIO" else data_sector(
            payload, mode=1 if mode == "MODE1/2352" else 2, form2=form2))
    cue.write_text("\n".join(lines) + "\n", encoding="utf-8")
    binary.write_bytes(b"".join(sectors))
    return cue, binary, payloads


def fake_executable(path):
    path.write_text(f"#!{sys.executable}\n" + FAKE)
    path.chmod(0o700)
    return path


class IsoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.cue, self.binary, self.payloads = image(self.source)
        self.destination = self.root / "output"
        self.executable = fake_executable(self.root / "test bchunk")
        self.options = IsoOptions(self.source, destination=self.destination, executable=str(self.executable))
        self.cancellation = Cancellation()

    def preview(self, **changes):
        return prepare_iso(replace(self.options, **changes), self.cancellation)

    def execute(self, plan, **kwargs):
        return execute_iso(plan, plan.initial_selection, self.cancellation, kwargs.pop("report", lambda _: None), **kwargs)

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_authorized_iso_deletion_accepts_cue_playback_flags(self, _filesystem):
        self.cue.write_text(self.cue.read_text().replace("TRACK 02 AUDIO", "TRACK 02 AUDIO\n    FLAGS PRE"))
        plan = self.preview(delete_sources=True)
        self.assertEqual(plan.initial_selection, {0}, plan.candidates)
        self.assertIn("audio pre-emphasis", plan.warnings[0])
        approval = plan.deletion_approval({0})
        self.assertEqual({original.path for original in approval.originals}, {self.cue, self.binary})
        result = self.execute(plan, deletion=approval)
        self.assertTrue(result.completed, result.errors)
        self.assertEqual(set(result.deleted_sources), {str(self.cue), str(self.binary)})

    def test_mixed_mode_names_wav_structure_and_source_keep(self):
        originals = (self.cue.read_bytes(), self.binary.read_bytes())
        plan = self.preview()
        self.assertFalse(self.destination.exists())
        self.assertEqual(plan.initial_selection, {0})
        result = self.execute(plan)
        self.assertEqual(result.state, State.COMPLETED)
        iso = self.destination / f"{self.cue.stem}-01.iso"
        wav = self.destination / f"{self.cue.stem}-02.wav"
        self.assertEqual(iso.read_bytes(), self.payloads[0])
        self.assertEqual(wav.read_bytes()[44:], self.payloads[1])
        self.assertEqual(wav.read_bytes()[24:28], (44100).to_bytes(4, "little"))
        self.assertEqual((self.cue.read_bytes(), self.binary.read_bytes()), originals)
        self.assertTrue(all("matched" in line for line in result.verification[1:]))

    def test_raw_cdr_and_custom_folders(self):
        cue, _, payloads = image(self.source / "sub")
        shallow = self.preview(recursive=False)
        self.assertEqual(len(shallow.candidates), 1)
        plan = self.preview(individual=cue, wav=False, recursive=False)
        self.assertEqual(self.execute(plan).state, State.COMPLETED)
        self.assertEqual((self.destination / "sub" / f"{cue.stem}-02.cdr").read_bytes(), payloads[1])

    def test_single_data_alongside_and_multiple_data_tracks(self):
        cue, _, payloads = image(self.source, stem="One", modes=("MODE1/2352",))
        plan = self.preview(individual=cue, destination=None)
        self.assertEqual(self.execute(plan).state, State.COMPLETED)
        self.assertEqual(cue.with_suffix(".iso").read_bytes(), payloads[0])
        cue, _, payloads = image(self.source, stem="Two", modes=("MODE1/2352", "MODE2/2352"))
        plan = self.preview(individual=cue)
        self.assertEqual(self.execute(plan).state, State.COMPLETED)
        self.assertEqual((self.destination / "Two-02.iso").read_bytes(), payloads[1])

    def test_reject_form2_before_execution_even_without_content_verification(self):
        cue, _, _ = image(self.source, stem="Form2", modes=("MODE2/2352",), form2=True)
        plan = self.preview(individual=cue, verify=False)
        self.assertFalse(plan.initial_selection)
        self.assertIn("Form 1", plan.candidates[0].issue)
        self.assertFalse(self.destination.exists())

    def test_protected_damaged_or_unexpected_outputs_never_publish(self):
        for behavior in ("failure", "corrupt", "truncate", "swap", "extra", "missing", "bad wav"):
            with self.subTest(behavior=behavior):
                self.executable.with_suffix(".behavior").write_text(behavior)
                plan = self.preview()
                result = self.execute(plan)
                self.assertEqual(result.state, State.FAILED, result)
                self.assertEqual(list(self.destination.iterdir()), [])
                self.assertTrue(self.binary.exists())

    def test_replacement_requires_exact_authorization(self):
        self.destination.mkdir()
        output = self.destination / f"{self.cue.stem}-01.iso"
        output.write_bytes(b"previous")
        protected = self.preview()
        self.assertIn("Protected", protected.candidates[0].issue)
        plan = self.preview(replace_existing=True, verify=False)
        with self.assertRaisesRegex(UnsafePath, "Confirm all"):
            self.execute(plan)
        result = self.execute(plan, authorization=plan.authorize(replacements=(output,)))
        self.assertEqual(result.state, State.COMPLETED, result)
        self.assertEqual(output.read_bytes(), self.payloads[0])
        self.assertFalse(result.recoveries)

    def test_partial_publication_preserves_committed_track_and_sources(self):
        from romprepper.processing.iso import publish_output

        def try_publish(path, *args, **kwargs):
            if path.suffix == ".wav":
                path.write_bytes(b"appeared")
            return publish_output(path, *args, **kwargs)

        plan = self.preview()
        with patch("romprepper.processing.iso.publish_output", side_effect=try_publish):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertEqual(len(result.completed), 1)
        self.assertTrue(self.binary.exists())
        self.assertEqual((self.destination / f"{self.cue.stem}-02.wav").read_bytes(), b"appeared")
        self.assertFalse(any(path.name.startswith(".romprepper") for path in self.destination.iterdir()))

    def test_cancel_before_process_preserves_sources_and_cleans_stage(self):
        def report(progress):
            if progress.current.startswith("Converting"):
                self.cancellation.cancel()

        result = self.execute(self.preview(), report=report)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertTrue(self.binary.exists())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_cancel_running_process_cleans_only_owned_stage(self):
        self.executable.with_suffix(".behavior").write_text("wait")
        started = self.executable.with_suffix(".started")
        plan = self.preview()

        def cancel_running():
            until = time.monotonic() + 3
            while not started.exists() and time.monotonic() < until:
                time.sleep(0.01)
            self.cancellation.cancel()

        stopper = threading.Thread(target=cancel_running)
        stopper.start()
        try:
            result = self.execute(plan)
        finally:
            stopper.join()
        self.assertTrue(started.exists())
        self.assertEqual(result.state, State.CANCELLED)
        self.assertTrue(self.binary.exists())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_storage_and_incompatible_executable(self):
        with patch("romprepper.processing.iso.free_bytes", return_value=0):
            plan = self.preview()
        self.assertIn("Insufficient space", plan.candidates[0].issue)
        self.assertFalse(self.destination.exists())
        self.executable.write_text(f"#!{sys.executable}\nprint('bchunk 1.2.2')\n")
        self.assertIn("Unsupported capabilities", self.preview().tool.issue)

    def test_shared_reference_and_stale_original(self):
        nested = self.source / "nested"
        nested.mkdir()
        (nested / "Not selected.cue").write_text(
            f'FILE "../{self.binary.name}" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
        plan = self.preview(delete_sources=True, recursive=False)
        self.assertIn(nested / "Not selected.cue", plan.candidates[0].shared)
        self.binary.write_bytes(b"changed")
        result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("source changed", result.errors[0])
        self.assertFalse(self.destination.exists())

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_deletion_checks_exact_approval_and_protects_failed_outputs(self, _filesystem):
        plan = self.preview(delete_sources=True, destination=self.destination)
        token = plan.deletion_approval({0})
        self.assertEqual(len(token.originals), 2)
        for approval in (None, replace(token, plan_id="stale"), replace(token, originals=token.originals[:1])):
            with self.assertRaisesRegex(UnsafePath, "authorization"):
                self.execute(plan, deletion=approval)
        for behavior in ("missing", "corrupt", "truncate", "swap", "bad wav"):
            self.executable.with_suffix(".behavior").write_text(behavior)
            fresh = self.preview(delete_sources=True)
            result = self.execute(fresh, deletion=fresh.deletion_approval({0}))
            self.assertEqual(result.state, State.FAILED, result)
            self.assertTrue(self.cue.exists() and self.binary.exists())
            self.assertFalse(list(self.destination.iterdir()))

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_recheck_published_output_and_new_reference_before_deletion(self, _filesystem):
        for mode in ("output", "reference"):
            with self.subTest(mode=mode):
                self.destination = self.root / mode
                plan = self.preview(delete_sources=True, destination=self.destination)

                def alter(progress):
                    if progress.current.startswith("Revalidating source files"):
                        if mode == "output":
                            plan.candidates[0].outputs[0].path.write_bytes(b"changed")
                        else:
                            (self.source / "Other.cue").write_text(self.cue.read_text())

                result = self.execute(plan, deletion=plan.deletion_approval({0}), report=alter)
                self.assertEqual(result.state, State.FAILED)
                self.assertEqual(len(result.completed), 2)
                self.assertTrue(self.cue.exists() and self.binary.exists())
                self.assertFalse(result.deleted_sources)

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_cancel_after_descriptor_unlink_reports_retained_bin(self, _filesystem):
        from romprepper.processing.source_deletion import _unlink_original
        plan = self.preview(delete_sources=True, destination=self.destination)
        original_bin = self.binary.read_bytes()

        def unlink_and_cancel(*args):
            receipt = _unlink_original(*args)
            self.cancellation.cancel()
            return receipt

        with patch("romprepper.processing.source_deletion._unlink_original", side_effect=unlink_and_cancel):
            result = self.execute(plan, deletion=plan.deletion_approval({0}))
        self.assertEqual(result.state, State.CANCELLED, result)
        self.assertEqual(result.deleted_sources, (str(self.cue),))
        self.assertFalse(result.source_recoveries)
        self.assertEqual(self.binary.read_bytes(), original_bin)

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_recursive_shared_reference_preserves_complete_source_set(self, _filesystem):
        nested = self.source / "nested"
        nested.mkdir()
        descriptor = nested / "Shared.cue"
        descriptor.write_text(f'FILE "../{self.binary.name}" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
        plan = self.preview(delete_sources=True, recursive=False)
        self.assertIn("Shared source reference", plan.candidates[0].deletion_issue)
        result = self.execute(plan, deletion=plan.deletion_approval({0}))
        self.assertEqual(result.state, State.WARNINGS)
        self.assertTrue(all(path.is_file() for path in (self.cue, self.binary, descriptor)))
        self.assertFalse(result.deleted_sources)

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_source_swap_before_unlink_retains_unexpected_entry(self, _filesystem):
        from romprepper.processing.source_deletion import _unlink_original
        plan = self.preview(delete_sources=True)

        def swap(*args):
            self.cue.rename(self.source / "displaced-copy.txt")
            self.cue.write_bytes(b"unexpected")
            return _unlink_original(*args)

        with patch("romprepper.processing.source_deletion._unlink_original", side_effect=swap):
            result = self.execute(plan, deletion=plan.deletion_approval({0}))
        self.assertEqual(result.state, State.FAILED, result)
        self.assertFalse(result.deleted_sources)
        self.assertFalse(result.source_recoveries)
        self.assertEqual(self.cue.read_bytes(), b"unexpected")
        self.assertTrue(self.binary.exists())

    def test_refuses_deletion_on_unsupported_filesystem_or_disabled_verification(self):
        with patch("romprepper.processing.source_recovery._filesystem_type", return_value=0):
            plan = self.preview(delete_sources=True, destination=self.destination)
        self.assertIn("unavailable on this filesystem", plan.candidates[0].deletion_issue)
        result = self.execute(plan, deletion=plan.deletion_approval({0}))
        self.assertEqual(result.state, State.WARNINGS)
        self.assertTrue(self.cue.exists() and self.binary.exists())
        self.destination = self.root / "unverified"
        plan = self.preview(delete_sources=True, verify=False, destination=self.destination)
        self.assertIn("Enable Verify", plan.candidates[0].deletion_issue)
        result = self.execute(plan, deletion=plan.deletion_approval({0}))
        self.assertEqual(result.state, State.WARNINGS)
        self.assertFalse(result.deleted_sources)

    def test_unsafe_inputs_missing_dependency_and_collisions(self):
        other, _, _ = image(self.source / "nested")
        self.assertEqual(self.preview(preserve=False).initial_selection, set())
        plan = self.preview(executable=str(self.root / "missing"), individual=other)
        self.assertIn("bchunk:", plan.candidates[0].issue)
        for reference in ("../escaping.bin", "missing.bin", "alias.bin"):
            if reference == "alias.bin":
                (self.source / reference).symlink_to(self.binary)
            self.cue.write_text(f'FILE "{reference}" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n')
            self.assertFalse(self.preview(individual=self.cue).initial_selection)

    def test_split_bins_and_virtual_pregap_preserve_payloads(self):
        separate = self.source / "audio.bin"
        separate.write_bytes(bytes(2352))
        original = f'FILE "{self.binary.name}" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n'
        self.cue.write_text(original + 'FILE "audio.bin" BINARY\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n')
        self.binary.write_bytes(data_sector(self.payloads[0]))
        self.cue.write_text(self.cue.read_text().replace("TRACK 02 AUDIO", "TRACK 02 AUDIO\nPREGAP 00:00:01")
                            + "POSTGAP 00:00:01\n")
        plan = self.preview(wav=False)
        self.assertEqual(plan.initial_selection, {0})
        result = self.execute(plan)
        self.assertEqual(result.state, State.COMPLETED, result)
        self.assertEqual(Path(result.completed[0]).read_bytes(), self.payloads[0])
        self.assertEqual(Path(result.completed[1]).read_bytes(), bytes(2352))

        self.binary.write_bytes(bytes(2048))
        self.cue.write_text(original.replace("2352", "2048"))
        self.assertIn("raw 2352", self.preview().candidates[0].issue)


    def test_split_stored_audio_pregap_refuses_mixed_data_sectors(self):
        self.binary.write_bytes(data_sector(self.payloads[0]))
        (self.source / "audio.bin").write_bytes(data_sector(self.payloads[0]) + bytes(2352))
        self.cue.write_text(f'FILE "{self.binary.name}" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n'
                            'FILE "audio.bin" BINARY\nTRACK 02 AUDIO\nINDEX 00 00:00:00\nINDEX 01 00:00:01\n')
        plan = self.preview(delete_sources=True)
        self.assertIn("stored audio pregap with raw data sectors", plan.candidates[0].issue)
        self.assertFalse(plan.initial_selection)
        self.assertFalse(self.destination.exists())

    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_split_second_subprocess_failure_preserves_outputs_and_sources(self, _filesystem):
        from romprepper.processing.processes import run_process
        self.binary.write_bytes(data_sector(self.payloads[0]))
        audio = self.source / "audio.bin"
        audio.write_bytes(self.payloads[1])
        self.cue.write_text(f'FILE "{self.binary.name}" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n'
                            'FILE "audio.bin" BINARY\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n')
        plan = self.preview(delete_sources=True)
        approval = plan.deletion_approval({0})
        self.assertEqual({original.path for original in approval.originals}, {self.cue, self.binary, audio})
        calls = []

        def fail_second(args, token, **kwargs):
            if kwargs.get("cwd"):
                calls.append(kwargs["cwd"])
                if len(calls) == 2:
                    self.executable.with_suffix(".behavior").write_text("failure")
            return run_process(args, token, **kwargs)

        with patch("romprepper.processing.iso.run_process", side_effect=fail_second):
            result = self.execute(plan, deletion=approval)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.state, State.FAILED)
        self.assertFalse(result.completed or result.deleted_sources)
        self.assertTrue(all(p.is_file() for p in (self.cue, self.binary, audio)))
        self.assertFalse(list(self.destination.iterdir()))
        self.executable.with_suffix(".behavior").write_text("swap")
        unchecked = self.preview(verify=False)
        corrupted = self.execute(unchecked)
        self.assertEqual(corrupted.state, State.FAILED, corrupted)
        self.assertIn("Track content differs", corrupted.errors[0])
        self.assertFalse(corrupted.completed)
