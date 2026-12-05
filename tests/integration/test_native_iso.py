"""Opt-in bchunk integration on generated raw CD sectors and known PCM."""

import hashlib
import json
import subprocess
import sys
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

from chd_fixtures import make_fixtures

from romprepper.processing.cancellation import Cancellation
from romprepper.processing.iso import IsoOptions, execute_iso, prepare_iso, probe_bchunk
from romprepper.processing.operations import State
from romprepper.processing.files import UnsafePath, _filesystem_type, open_directory, publish_output
from romprepper.processing.source_recovery import BTRFS_SUPER_MAGIC
from romprepper.processing.processes import run_process


def _edc(payload):
    value = 0
    for byte in payload:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xd8018001 if value & 1 else 0)
    return value.to_bytes(4, "little")


_ECC_FORWARD = bytes((i << 1) ^ (0x11d if i & 0x80 else 0) for i in range(256))
_ECC_BACKWARD = bytearray(256)
for _index, _value in enumerate(_ECC_FORWARD):
    _ECC_BACKWARD[_index ^ _value] = _index


def _ecc(sector, major_count, minor_count, major_multiplier, minor_increment):
    first, second = bytearray(), bytearray()
    size = major_count * minor_count
    for major in range(major_count):
        index = (major // 2) * major_multiplier + (major & 1)
        a = b = 0
        for _ in range(minor_count):
            byte = sector[index]
            index = (index + minor_increment) % size
            a = _ECC_FORWARD[a ^ byte]
            b ^= byte
        a = _ECC_BACKWARD[_ECC_FORWARD[a] ^ b]
        first.append(a)
        second.append(a ^ b)
    return first + second


def _raw_data(payload, first_sector, mode):
    """Write raw Mode 1 or Mode 2 XA Form 1 sectors with EDC and ECC."""
    output = bytearray()
    for position in range(0, len(payload), 2048):
        minute, remainder = divmod(150 + first_sector + position // 2048, 4500)
        second, frame = divmod(remainder, 75)
        msf = bytes((i // 10 << 4) | (i % 10) for i in (minute, second, frame))
        sector = bytearray(b"\0" + b"\xff" * 10 + b"\0" + msf + bytes((mode,)))
        if mode == 2:
            sector += b"\0\0\x08\0" * 2
        sector += payload[position:position + 2048]
        sector += _edc(sector if mode == 1 else sector[16:])
        if mode == 1:
            sector += bytes(8)
        else:
            sector[12:16] = bytes(4)
        sector += _ecc(sector[12:], 86, 24, 2, 86)
        sector += _ecc(sector[12:], 52, 43, 86, 88)
        if mode == 2:
            sector[12:16] = msf + bytes((mode,))
        output += sector
    return bytes(output)


def _msf(sectors):
    return f"{sectors // 4500:02}:{sectors // 75 % 60:02}:{sectors % 75:02}"


class NativeIsoTests(unittest.TestCase):
    def setUp(self):
        if not shutil.which("bchunk"):
            self.skipTest("Real bchunk is unavailable")
        with open_directory(Path(tempfile.gettempdir())) as directory:
            if _filesystem_type(directory) != BTRFS_SUPER_MAGIC:
                self.skipTest("Set TMPDIR to a disposable directory on Btrfs")

    def test_real_track_matrices(self):
        token = Cancellation()
        tool = probe_bchunk("", token)
        self.assertIsNotNone(tool.path, tool.issue)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = make_fixtures(root / "fixtures")["iso_cd"].read_bytes()
            audio = b"".join(struct.pack("<hh", frame % 8192 - 4096, 2113 - frame % 4096)
                             for frame in range(588 * 150))
            for label, modes, wav in (("single", (1,), True), ("multi", (1, 1), True),
                                      ("mixed WAV", (1, 0), True), ("mixed raw", (1, 0), False),
                                      ("XA", (2,), True), ("multiple audio", (1, 0, 0), True)):
                with self.subTest(layout=label):
                    source = root / label
                    source.mkdir()
                    cue = source / "雪 & disc.cue"
                    binary = source / "raw tracks.bin"
                    descriptor = [f'FILE "{binary.name}" BINARY']
                    source_bytes, expected = [], []
                    start = 0
                    for number, mode in enumerate(modes, 1):
                        name = "AUDIO" if mode == 0 else f"MODE{mode}/2352"
                        descriptor.extend((f"TRACK {number:02} {name}", f"INDEX 01 {_msf(start)}"))
                        logical = audio if mode == 0 else payload
                        raw = logical if mode == 0 else _raw_data(logical, start, mode)
                        start += len(raw) // 2352
                        source_bytes.append(raw)
                        expected.append(logical)
                    cue.write_text("\n".join(descriptor) + "\n", encoding="utf-8")
                    binary.write_bytes(b"".join(source_bytes))
                    unrelated = source / f"{cue.stem}.unrelated"
                    unrelated.write_bytes(b"keep")
                    before = {path: hashlib.sha256(path.read_bytes()).digest() for path in (cue, binary)}
                    plan = prepare_iso(IsoOptions(source, individual=cue, wav=wav, delete_sources=True), token)
                    self.assertEqual(plan.initial_selection, {0}, plan.candidates)
                    self.assertEqual(set(source.iterdir()), {cue, binary, unrelated})
                    names = [f"{cue.stem}{f'-{number:02}' if len(modes) > 1 else ''}."
                             + ("iso" if mode else "wav" if wav else "cdr")
                             for number, mode in enumerate(modes, 1)]
                    self.assertEqual([entry.path for entry in plan.candidates[0].outputs],
                                     [source / name for name in names])
                    approval = plan.deletion_approval({0})
                    self.assertEqual({o.path: o.digest for o in approval.originals},
                                     {path: digest.hex() for path, digest in before.items()})
                    result = execute_iso(plan, {0}, token, lambda _: None, deletion=approval)
                    self.assertEqual(result.state, State.COMPLETED, result)
                    self.assertEqual(result.deleted_sources, (str(cue), str(binary)))
                    self.assertFalse(result.source_recoveries)
                    for entry, content in zip(plan.candidates[0].outputs, expected, strict=True):
                        if entry.path.suffix == ".wav":
                            with wave.open(str(entry.path), "rb") as stream:
                                self.assertEqual(stream.getparams()[:4], (2, 2, 44100, len(content) // 4))
                                self.assertEqual(stream.readframes(stream.getnframes()), content)
                        else:
                            self.assertEqual(entry.path.read_bytes(), content)
                    self.assertFalse(cue.exists() or binary.exists())
                    self.assertEqual(unrelated.read_bytes(), b"keep")
                    self.assertFalse(any(path.name.startswith(".romprepper") for path in source.iterdir()))


    def test_native_replacement_failure_progress_and_cancellation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cue = root / "Mixed.cue"
            binary = root / "raw.bin"
            cue.write_text('FILE "raw.bin" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n'
                           'TRACK 02 AUDIO\nINDEX 01 00:01:53\n')
            with binary.open("wb") as stream:
                stream.write(_raw_data(bytes(2048 * 128), 0, 1))
                stream.truncate(2352 * (128 + 45000))
            with binary.open("rb") as stream:
                source_hash = hashlib.file_digest(stream, "sha256").hexdigest()
            options = IsoOptions(root, individual=cue)
            token = Cancellation()
            plan = prepare_iso(options, token)
            observed = []
            first = execute_iso(plan, {0}, token, observed.append)
            self.assertEqual(first.state, State.COMPLETED, first)
            self.assertTrue(any("track 02" in p.current and 0 < p.fraction < 1
                                for p in observed if p.fraction is not None))
            self.assertNotIn(1.0, [p.fraction for p in observed])
            self.assertTrue(all(p.total_bytes is None for p in observed))
            output = root / "Mixed-01.iso"
            output.write_bytes(b"old verified destination")
            previous = hashlib.sha256(output.read_bytes()).hexdigest()
            self.assertIn("Protected", prepare_iso(options, token).candidates[0].issue)
            replacement = prepare_iso(replace(options, replace_existing=True), token)
            authorization = replacement.authorize(replacements=[o.path for o in replacement.candidates[0].outputs])
            result = execute_iso(replacement, {0}, token, lambda _: None, authorization=authorization)
            self.assertEqual(result.state, State.COMPLETED, result)
            self.assertIn(previous, [hashlib.sha256(Path(path).read_bytes()).hexdigest()
                                     for path in result.recoveries])

            trial = prepare_iso(replace(options, destination=root / "failed"), token)

            def missing_bin(args, cancel, **kwargs):
                if kwargs.get("cwd"):
                    args = [*args[:-3], "missing.bin", *args[-2:]]
                return run_process(args, cancel, **kwargs)

            with patch("romprepper.processing.iso.run_process", side_effect=missing_bin):
                failure = execute_iso(trial, {0}, token, lambda _: None)
            self.assertEqual(failure.state, State.FAILED, failure)
            self.assertIn("status 2", failure.errors[0])
            self.assertFalse(list((root / "failed").iterdir()))

            cancel = Cancellation()
            trial = prepare_iso(replace(options, destination=root / "cancelled", delete_sources=True), cancel)
            def stop_on_real_progress(progress):
                if progress.fraction is not None:
                    cancel.cancel()
            cancelled = execute_iso(trial, {0}, cancel, stop_on_real_progress, deletion=trial.deletion_approval({0}))
            self.assertEqual(cancelled.state, State.CANCELLED, cancelled)
            self.assertFalse(list((root / "cancelled").iterdir()))
            guarded = prepare_iso(replace(options, replace_existing=True), token)
            authorized = guarded.authorize(replacements=[o.path for o in guarded.candidates[0].outputs])
            with patch("romprepper.processing.iso.check_replacement_capabilities",
                       side_effect=UnsafePath("Unsupported replacement capability")):
                refused = execute_iso(guarded, {0}, token, lambda _: None, authorization=authorized)
            self.assertIn("Unsupported replacement", refused.errors[0])
            with patch("romprepper.processing.iso.free_bytes", return_value=0):
                refused = execute_iso(guarded, {0}, token, lambda _: None, authorization=authorized)
            self.assertIn("storage", refused.errors[0])

            raced_path = root / "race"
            trial = prepare_iso(replace(options, destination=raced_path, delete_sources=True), token)
            approval = trial.deletion_approval({0})
            self.assertEqual(len(approval.originals), 2)

            def appear_during_publication(path, *args, **kwargs):
                if path.suffix == ".wav":
                    path.write_bytes(b"unrelated concurrent file")
                return publish_output(path, *args, **kwargs)

            with patch("romprepper.processing.iso.publish_output", side_effect=appear_during_publication):
                raced = execute_iso(trial, {0}, token, lambda _: None, deletion=approval)
            self.assertEqual(raced.state, State.FAILED)
            self.assertFalse(raced.deleted_sources or raced.source_recoveries)
            self.assertIn("Source deletion did not begin", raced.warnings[-1])
            self.assertEqual(len(raced.completed), 1)
            self.assertEqual((raced_path / output.name).read_bytes(), output.read_bytes())
            self.assertEqual((raced_path / "Mixed-02.wav").read_bytes(), b"unrelated concurrent file")
            self.assertEqual(len(list(raced_path.iterdir())), 2)
            refused = execute_iso(trial, {0}, token, lambda _: None, deletion=approval)
            self.assertIn("Destination changed", refused.errors[0])
            self.assertTrue(output.is_file() and cue.is_file())
            with binary.open("rb") as stream:
                self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), source_hash)


    def test_native_interruption_retains_staged_source_set(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            source.mkdir()
            cue = source / "Disc.cue"
            binary = source / "Raw.bin"
            logical = make_fixtures(root / "optical")["iso_cd"].read_bytes()
            cue.write_text('FILE "Raw.bin" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n')
            binary.write_bytes(_raw_data(logical, 0, 1))
            originals = {path.name: path.read_bytes() for path in (cue, binary)}
            program = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.iso import IsoOptions, prepare_iso, execute_iso
cue = Path(sys.argv[1])
token = Cancellation()
plan = prepare_iso(IsoOptions(cue.parent, individual=cue, delete_sources=True), token)
with patch("romprepper.processing.source_deletion._unlink_isolated", side_effect=lambda _: os._exit(77)):
    execute_iso(plan, {0}, token, lambda _: None, deletion=plan.deletion_approval({0}))
"""
            launch = subprocess.run([sys.executable, "-c", program, str(cue)], timeout=30)
            self.assertEqual(launch.returncode, 77)
            self.assertEqual(cue.with_suffix(".iso").read_bytes(), logical)
            self.assertFalse(cue.exists() or binary.exists())
            restored = set()
            for journal in source.glob(".romprepper-source-recovery-*"):
                record = json.loads((journal / "source.json").read_text())
                name = record["filename"]
                self.assertEqual((journal / "original").read_bytes(), originals[name])
                self.assertEqual(set(record["related_sources"]), set(originals))
                restored.add(name)
            self.assertEqual(restored, set(originals))

    def test_native_split_file_layout_matrix(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = make_fixtures(root / "optical")["iso_cd"].read_bytes()
            for index, (groups, wav, stored, virtual) in enumerate((
                (((1,), (0,)), True, False, False),
                (((1,), (0,), (0,)), False, False, True),
                (((1,), (1,)), True, False, False),
                (((2,), (0,)), True, False, False),
                (((1, 0), (0,)), True, True, False),
                (((1,), (0, 0)), False, True, False),
                (((1,), (2,)), True, "data", False),
            )):
                with self.subTest(groups=groups, wav=wav, stored=stored, virtual=virtual):
                    source = root / str(index)
                    cue, expected = make_split_fixture(source, payload, groups, stored=stored, virtual=virtual)
                    original_paths = set(source.iterdir())
                    unrelated = source / "雪 Disc extra.bin"
                    unrelated.write_bytes(b"keep unrelated")
                    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in original_paths}
                    token = Cancellation()
                    plan = prepare_iso(IsoOptions(source, individual=cue, wav=wav, delete_sources=True), token)
                    self.assertEqual(plan.initial_selection, {0}, plan.candidates)
                    self.assertEqual(set(source.iterdir()), original_paths | {unrelated})
                    approval = plan.deletion_approval({0})
                    self.assertEqual({original.path: original.digest for original in approval.originals}, before)
                    result = execute_iso(plan, {0}, token, lambda _: None, deletion=approval)
                    self.assertEqual(result.state, State.COMPLETED, result)
                    self.assertEqual(set(result.deleted_sources), set(map(str, original_paths)))
                    self.assertFalse(result.source_recoveries)
                    self.assertTrue(all(not path.exists() for path in original_paths))
                    self.assertEqual(unrelated.read_bytes(), b"keep unrelated")
                    outputs = []
                    for number, (mode, content) in enumerate(expected, 1):
                        suffix = "iso" if mode else "wav" if wav else "cdr"
                        output = source / f"{cue.stem}-{number:02}.{suffix}"
                        outputs.append(output)
                        if suffix == "wav":
                            with wave.open(str(output), "rb") as stream:
                                self.assertEqual(stream.getparams()[:4], (2, 2, 44100, len(content) // 4))
                                self.assertEqual(stream.readframes(stream.getnframes()), content)
                        else:
                            self.assertEqual(output.read_bytes(), content)
                    self.assertEqual(set(source.iterdir()), {unrelated, *outputs})


    def test_native_split_shared_refusal_and_cancel_in_later_bin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = make_fixtures(root / "optical")["iso_cd"].read_bytes()
            cue, expected = make_split_fixture(root / "source", payload, ((1,), (0,)), audio_sectors=30000)
            sources = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in cue.parent.iterdir()}
            nested = cue.parent / "nested"
            nested.mkdir()
            tracks = sorted((path for path in sources if path != cue))
            other = nested / "Other.cue"
            other.write_text(f'FILE "../{tracks[0].name}" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
            token = Cancellation()
            options = IsoOptions(cue.parent, individual=cue, destination=root / "shared", delete_sources=True)
            plan = prepare_iso(options, token)
            self.assertEqual(plan.initial_selection, {0})
            self.assertIn("Shared source reference", plan.candidates[0].deletion_issue)
            result = execute_iso(plan, {0}, token, lambda _: None, deletion=plan.deletion_approval({0}))
            self.assertEqual(result.state, State.WARNINGS, result)
            self.assertFalse(result.deleted_sources)
            self.assertEqual(Path(result.completed[0]).read_bytes(), expected[0][1])

            other.unlink()
            cancel = Cancellation()
            trial = prepare_iso(replace(options, destination=root / "cancelled"), cancel)
            self.assertEqual(len(trial.deletion_approval({0}).originals), 3)
            progress = []
            def stop_second_track(event):
                progress.append(event.current)
                if "track 02" in event.current and event.fraction:
                    cancel.cancel()
            result = execute_iso(trial, {0}, cancel, stop_second_track, deletion=trial.deletion_approval({0}))
            self.assertEqual(result.state, State.CANCELLED, result)
            self.assertTrue(any("track 01" in event for event in progress))
            self.assertTrue(any("track 02" in event for event in progress))
            self.assertFalse(result.completed or result.deleted_sources)
            self.assertFalse(list((root / "cancelled").iterdir()))

            trial = prepare_iso(replace(options, destination=root / "failed"), token)
            calls = []

            def missing_second_bin(args, cancel, **kwargs):
                if kwargs.get("cwd"):
                    calls.append(kwargs["cwd"])
                    if len(calls) == 2:
                        args = [*args[:-3], "missing.bin", *args[-2:]]
                return run_process(args, cancel, **kwargs)

            with patch("romprepper.processing.iso.run_process", side_effect=missing_second_bin):
                result = execute_iso(trial, {0}, token, lambda _: None, deletion=trial.deletion_approval({0}))
            self.assertEqual(len(calls), 2)
            self.assertIn("status 2", result.errors[0])
            self.assertEqual(result.state, State.FAILED)
            self.assertFalse(result.completed or result.deleted_sources)
            self.assertFalse(list((root / "failed").iterdir()))

            raced = root / "race"
            trial = prepare_iso(replace(options, destination=raced), token)
            approval = trial.deletion_approval({0})

            def occupy_later_output(path, *args, **kwargs):
                if path.suffix == ".wav":
                    path.write_bytes(b"concurrent file")
                return publish_output(path, *args, **kwargs)

            with patch("romprepper.processing.iso.publish_output", side_effect=occupy_later_output):
                result = execute_iso(trial, {0}, token, lambda _: None, deletion=approval)
            self.assertEqual(result.state, State.FAILED)
            self.assertFalse(result.deleted_sources)
            self.assertEqual(len(result.completed), 1)
            self.assertEqual(Path(result.completed[0]).read_bytes(), expected[0][1])
            self.assertEqual((raced / f"{cue.stem}-02.wav").read_bytes(), b"concurrent file")
            self.assertEqual(len(list(raced.iterdir())), 2)
            refused = execute_iso(trial, {0}, token, lambda _: None, deletion=approval)
            self.assertIn("Destination changed", refused.errors[0])
            self.assertEqual({path: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}, sources)


def make_split_fixture(source, payload, groups, *, stored=False, virtual=False, audio_sectors=150):
    """Use distinct audio and data payloads to expose track numbering or boundary errors."""
    source.mkdir()
    cue = source / "雪 Disc.cue"
    descriptor, expected = [], []
    disc_sector = 0
    number = 0
    for index, modes in enumerate(groups, 1):
        # Reverse alphabetical ordering so successful comparison proves descriptor ordering.
        name = f"雪 BIN {99 - index:02}.bin"
        descriptor.append(f'FILE "{name}" BINARY')
        file_sector = 0
        with (source / name).open("wb") as stream:
            for mode in modes:
                number += 1
                track_type = f"MODE{mode}/2352" if mode else "AUDIO"
                descriptor.append(f"TRACK {number:02} {track_type}")
                gap = b""
                if stored == "data" and mode:
                    descriptor.append(f"INDEX 00 {_msf(file_sector)}")
                    gap = bytes((number + 100,)) * 2048
                elif stored and not mode:
                    descriptor.append(f"INDEX 00 {_msf(file_sector)}")
                    gap = struct.pack("<hh", -300 - number, 300 + number) * 588
                if virtual and not mode:
                    descriptor.append("PREGAP 00:02:00")
                descriptor.append(f"INDEX 01 {_msf(file_sector + bool(gap))}")
                if virtual and not mode:
                    descriptor.append("POSTGAP 00:00:10")
                if mode:
                    logical = gap + payload[:-32] + bytes((number,)) * 32
                    raw = _raw_data(logical, disc_sector, mode)
                else:
                    logical = gap + struct.pack("<hh", -1234 - number, 2345 + number) * (588 * audio_sectors)
                    raw = logical
                stream.write(raw)
                expected.append((mode, logical))
                frames = len(raw) // 2352
                file_sector += frames
                disc_sector += frames
    cue.write_text("\n".join(descriptor) + "\n", encoding="utf-8")
    return cue, expected
