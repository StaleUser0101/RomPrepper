"""Opt-in tests with the installed chdman. No emulator or root access is required."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from chd_fixtures import make_fixtures
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.chd import ChdOptions, execute_chd, prepare_chd
from romprepper.processing.disc_images import SECTOR_BYTES, read_disc
from romprepper.processing.files import snapshot
from romprepper.processing.operations import State


def track_contents(disc):
    """Normalize split CUE files to original track boundaries without changing sectors."""
    for index, track in enumerate(disc.tracks):
        path, _ = disc.files[track.file]
        if track.lba is not None:
            yield (track.number, track.mode, track.lba, path.read_bytes())
            continue
        sector = SECTOR_BYTES[track.mode]
        origin = track.indexes[0][1]
        following = disc.tracks[index + 1:index + 2]
        end = (following[0].indexes[0][1] * sector
               if following and following[0].file == track.file else None)
        indexes = tuple((key, offset - origin) for key, offset in track.indexes)
        yield (track.number, track.mode, indexes, track.pregap or 0, track.postgap or 0,
               path.read_bytes()[origin * sector:end])


class NativeChdTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("chdman"), "Install chdman to run native CHD integration")
    def test_dreamcast_cue_matches_legacy_gdrom(self):
        executable = shutil.which("chdman")
        with tempfile.TemporaryDirectory(prefix="romprepper-native-gd-cue-") as folder:
            root = Path(folder)
            cue = root / "Dreamcast.cue"
            cue.write_text(
                'REM SINGLE-DENSITY AREA\nFILE "low.bin" BINARY\n'
                'TRACK 01 MODE1/2352\nINDEX 01 00:00:00\n'
                'FILE "audio.bin" BINARY\nTRACK 02 AUDIO\nINDEX 00 00:00:00\nINDEX 01 00:02:00\n'
                'REM HIGH-DENSITY AREA\nFILE "high.bin" BINARY\n'
                'TRACK 03 MODE1/2352\nINDEX 00 00:00:00\nINDEX 01 00:02:00\n'
            )
            for name, pattern in (("low.bin", b"a"), ("audio.bin", b"bc"), ("high.bin", b"def")):
                (root / name).write_bytes(pattern * (2352 * 300 // len(pattern)))
            originals = {path: path.read_bytes() for path in root.iterdir()}

            def invoke(*args):
                return subprocess.run([executable, *args], cwd=root, check=True,
                                      capture_output=True, timeout=60).stdout

            invoke("createcd", "-i", str(cue), "-o", "legacy.chd")
            token = Cancellation()
            plan = prepare_chd(ChdOptions(root, individual=cue, executable=executable), token)
            result = execute_chd(plan, {0}, token, lambda _: None)
            self.assertEqual(result.state, State.COMPLETED, result.errors)
            output = cue.with_suffix(".chd")
            info = invoke("info", "-i", output.name)
            self.assertEqual(info.count(b"Tag='CHGD'"), 3)
            self.assertIn("chdman integrity passed", result.verification[0])
            self.assertEqual(output.read_bytes(), (root / "legacy.chd").read_bytes())
            self.assertEqual({path: path.read_bytes() for path in originals}, originals)

    @unittest.skipUnless(shutil.which("chdman"), "Install chdman to run native CHD integration")
    def test_generated_layouts(self):
        executable = shutil.which("chdman")
        with tempfile.TemporaryDirectory(prefix="romprepper-native-chd-") as folder:
            for case, path in make_fixtures(Path(folder) / "fixtures").items():
                with self.subTest(case=case):
                    token = Cancellation()
                    original = {p: p.read_bytes() for p in path.parent.iterdir()}
                    media = {"iso_cd": "CD", "iso_dvd": "DVD"}.get(case, "Automatic")
                    plan = prepare_chd(ChdOptions(path.parent, individual=path, media=media,
                                                  executable=executable), token)
                    expected = path.with_suffix(".chd")
                    self.assertEqual(set(path.parent.iterdir()), set(original))
                    self.assertEqual(plan.initial_selection, {0}, plan.candidates)
                    self.assertEqual(plan.candidates[0].output, expected)
                    result = execute_chd(plan, {0}, token, lambda _: None)
                    self.assertEqual(result.state, State.COMPLETED, result.errors)
                    self.assertEqual(result.completed, (str(expected),))
                    self.assertEqual({p: p.read_bytes() for p in original}, original)

                    def invoke(*args):
                        call = subprocess.run([executable, *args], cwd=path.parent, check=True,
                                              capture_output=True, timeout=60)
                        return call.stdout + call.stderr

                    info = invoke("info", "-i", expected.name)
                    self.assertIn(b"File Version: 5", info)
                    verified = invoke("verify", "-i", expected.name)
                    self.assertIn(b"Raw SHA1 verification successful!", verified)
                    self.assertIn(b"Overall SHA1 verification successful!", verified)
                    if media == "DVD":
                        invoke("extractdvd", "-i", expected.name, "-o", "readback.iso")
                        self.assertEqual((path.parent / "readback.iso").read_bytes(), original[path])
                    else:
                        output_name = "readback.gdi" if case == "gdi" else "readback.cue"
                        invoke("extractcd", "-i", expected.name, "-o", output_name,
                               "-ob", "readback-%t.bin", "-sb")
                        readback = path.parent / output_name
                        converted = read_disc(path.parent, readback, snapshot(readback), "CD")
                        self.assertTrue(list(track_contents(converted)) == list(track_contents(plan.candidates[0].disc)),
                                        f"{case}: track geometry or content differs")


if __name__ == "__main__":
    unittest.main()
