"""Opt-in tests with the installed chdman. No emulator or root access is required."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from chd_fixtures import make_fixtures
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.chd import ChdOptions, execute_chd, prepare_chd
from romprepper.processing.library_playlists import execute_library_playlists, prepare_library_playlists
from romprepper.processing.files import _filesystem_type, open_directory
from romprepper.processing.source_recovery import BTRFS_SUPER_MAGIC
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
    def test_convert_complete_game_remove_empty_source_folders_and_organize_playlist(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "System"
            root.mkdir()
            with open_directory(root) as handle:
                if _filesystem_type(handle) != BTRFS_SUPER_MAGIC:
                    self.skipTest("Set TMPDIR to a disposable directory on Btrfs")
            source = root / "Game (USA) (Rev 1)"
            originals = []
            for n in (1, 2):
                folder = source / f"Disc {n}"
                folder.mkdir(parents=True)
                cue = folder / "source.cue"
                track = folder / "Track 01.bin"
                cue.write_text('FILE "Track 01.bin" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n')
                track.write_bytes(bytes([n]) * (2352 * 128))
                originals.extend((cue, track))
            keep = source / "Disc 2" / "artwork.png"
            keep.write_bytes(b"fixture artwork")
            unrelated = root / "Unrelated"
            unrelated.mkdir()
            token = Cancellation()
            plan = prepare_chd(ChdOptions(root, delete_sources=True), token)
            self.assertEqual(plan.initial_selection, {0, 1}, plan.candidates)
            self.assertFalse(plan.deletion_approval({0}).originals)
            approval = plan.deletion_approval({0, 1})
            result = execute_chd(plan, {0, 1}, token, lambda _: None, deletion=approval)
            self.assertEqual(result.state, State.COMPLETED, result)
            self.assertEqual(set(result.deleted_sources), set(map(str, originals)))
            self.assertFalse((source / "Disc 1").exists())
            self.assertEqual(keep.read_bytes(), b"fixture artwork")
            self.assertTrue(root.is_dir() and unrelated.is_dir())
            plan = prepare_library_playlists(root, token)
            result = execute_library_playlists(plan, token, lambda _: None)
            self.assertEqual(result.state, State.COMPLETED, result)
            playlist = Path(result.completed[0])
            self.assertEqual(playlist.name, playlist.parent.name)
            self.assertEqual(playlist.read_text().splitlines(),
                             [f"Game (USA) (Rev 1) (Disc {n}).chd" for n in (1, 2)])
            for entry in playlist.read_text().splitlines():
                subprocess.run(["chdman", "verify", "-i", str(playlist.parent / entry)],
                               check=True, capture_output=True, timeout=60)
            self.assertFalse(prepare_library_playlists(root, token).ready)

    @unittest.skipUnless(shutil.which("chdman"), "Install chdman to run native CHD integration")
    def test_cue_flags_allow_keep_or_authorized_source_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            source.mkdir()
            cue = source / "Mixed Mode.cue"
            cue.write_text(
                'CATALOG 1234567890123\nTITLE "Disc title"\nPERFORMER "Disc performer"\n'
                'SONGWRITER "Writer"\nCDTEXTFILE "Disc text.cdt"\n'
                'FILE "Data track.bin" BINARY\nTRACK 01 MODE1/2048\nFLAGS DCP\nINDEX 01 00:00:00\n'
                'FILE "Audio track.bin" BINARY\nTRACK 02 AUDIO\nFLAGS PRE 4CH SCMS\n'
                'TITLE "Audio track"\nISRC USABC2600001\nINDEX 01 00:00:00\n'
            )
            (source / "Disc text.cdt").write_bytes(b"\0" * 18)
            (source / "Data track.bin").write_bytes(b"data" * (2048 * 180 // 4))
            (source / "Audio track.bin").write_bytes(b"sound!" * (2352 * 180 // 6))
            originals = {path: path.read_bytes() for path in source.iterdir()}
            disc = read_disc(source, cue, snapshot(cue), "Automatic")
            expected_tracks = tuple(track_contents(disc))
            self.assertIn("FLAGS PRE 4CH SCMS", disc.descriptor(".cue", ["one.bin", "two.bin"]))
            token = Cancellation()
            keep = prepare_chd(ChdOptions(source, individual=cue, destination=root / "keep"), token)
            self.assertIn("audio pre-emphasis and four-channel audio", keep.warnings[0])
            result = execute_chd(keep, {0}, token, lambda _: None)
            self.assertEqual(len(result.completed), 1, result.errors)
            self.assertFalse(result.deleted_sources)
            self.assertEqual({path: path.read_bytes() for path in source.iterdir()}, originals)

            with open_directory(source) as handle:
                if _filesystem_type(handle) != BTRFS_SUPER_MAGIC:
                    self.skipTest("Set TMPDIR to a disposable directory on Btrfs")
            options = ChdOptions(source, individual=cue, destination=root / "delete", delete_sources=True)
            other = source / "Other.cue"
            other_track = source / "Other.bin"
            other_track.write_bytes(b"other".ljust(2048, b"\0"))
            other.write_text('CDTEXTFILE "Disc text.cdt"\nFILE "Other.bin" BINARY\n'
                             'TRACK 01 MODE1/2048\nINDEX 01 00:00:00\n')
            shared = prepare_chd(options, token)
            self.assertFalse(shared.deletion_approval({0}).originals)
            self.assertIn("Shared source reference", shared.candidates[0].deletion_issue)
            other.unlink()
            other_track.unlink()

            plan = prepare_chd(options, token)
            self.assertFalse(plan.ownership.issues)
            self.assertEqual(plan.initial_selection, {0}, plan.candidates)
            approval = plan.deletion_approval({0})
            self.assertEqual({original.path for original in approval.originals}, set(originals))
            result = execute_chd(plan, {0}, token, lambda _: None, deletion=approval)
            self.assertEqual(len(result.completed), 1, result.errors)
            self.assertEqual(set(result.deleted_sources), set(map(str, originals)))
            self.assertFalse(any(path.exists() for path in originals))
            readback = root / "readback.cue"
            subprocess.run(["chdman", "extractcd", "-i", result.completed[0], "-o", str(readback),
                            "-ob", str(root / "track-%t.bin"), "-sb"],
                           check=True, capture_output=True, timeout=60)
            actual = read_disc(root, readback, snapshot(readback), "Automatic")
            self.assertEqual(tuple(track_contents(actual)), expected_tracks)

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
