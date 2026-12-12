import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.files import UnsafePath
from romprepper.processing.operations import State
from romprepper.processing.playlists import (
    create_playlist, disc_identity, playlist_name, prepare_playlist,
)

HEADER = b"MComprHD" + (124).to_bytes(4, "big") + (5).to_bytes(4, "big") + b"\0" * 109


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "雪 Game"
        self.root.mkdir()

    def disc(self, name):
        path = self.root / name
        path.write_bytes(HEADER)
        return path

    def two_discs(self):
        return [self.disc(f"Game (Disc {number}).chd") for number in (1, 2)]

    def preview(self, filename=""):
        return prepare_playlist(self.root, filename, Cancellation())

    def cue(self, name, track, text=None):
        path = self.root / name
        path.write_text(text or f'FILE "{track}" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\n',
                        encoding="utf-8")
        return path

    def test_cue_cdtext_sidecar_is_a_reference_and_flags_are_not(self):
        track = self.root / "track.bin"
        track.write_bytes(bytes(2048))
        cdtext = self.root / "Disc text.cdt"
        cdtext.write_bytes(b"cdtext")
        cue = self.cue("Game.cue", track.name, 'CDTEXTFILE "Disc text.cdt"\n'
                       'FILE "track.bin" BINARY\nTRACK 01 MODE1/2048\nFLAGS DCP\nINDEX 01 00:00:00\n')
        entry, = self.preview().discs
        self.assertEqual({path for path, _ in entry.inputs}, {cue, track, cdtext})
        cdtext.unlink()
        self.assertIn("Missing", self.preview().discs[0].issue)

    def test_numeric_grouping_and_exact_read_only_preview(self):
        expected = [f"雪 Game (USA) (Disc {number}).CHD" for number in (1, 2, 10)]
        for filename in reversed(expected):
            self.disc(filename)
        unrelated = ("track.bin", "artwork.png", "documentation.txt", "game.iso", "existing.m3u")
        for name in unrelated:
            (self.root / name).touch()
        hidden = self.root / (".romprepper-recovery-" + "a" * 32)
        hidden.mkdir()
        (hidden / "private.chd").write_bytes(HEADER)
        (self.root / "other").mkdir()
        (self.root / "other" / "nested.chd").write_bytes(HEADER)
        before = set(self.root.iterdir())
        plan = self.preview()
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(plan.output, self.root / "雪 Game.m3u")
        self.assertEqual([entry.name for entry in plan.selected], expected)
        self.assertIn("3, 4", plan.ordering_warnings[0])
        manual = plan.select(tuple(reversed(plan.selected)))
        result = create_playlist(manual, Cancellation())
        self.assertTrue(result.committed)
        self.assertEqual(manual.output.read_bytes(), ("\n".join(reversed(expected)) + "\n").encode())
        self.assertTrue(all((self.root / name).read_bytes() == HEADER for name in expected))

    def test_disc_tokens_and_filename_rules(self):
        for name in ("Final Fantasy VII", "Resident Evil 2", "Street Fighter III", "Game Rev 2",
                     "Game 1999 (USA)", "Game 1.2", "Game CD-ROM"):
            self.assertIsNone(disc_identity(name)[1], name)
        for stem in ("Game (Disc 02)", "Game [DiSk-2]", "Game CD_2"):
            self.assertEqual(disc_identity(stem), ("game", 2))
        self.assertEqual(playlist_name(self.root, "My playlist.M3U"), "My playlist.M3U")
        self.assertEqual(playlist_name(self.root, "My playlist.m3u.m3u"), "My playlist.m3u")
        for name in ("../x", "/tmp/x", "D:/x", "x\\y", "..", ".m3u", "bad\nname", "a" * 256):
            with self.subTest(name=name), self.assertRaises(UnsafePath):
                playlist_name(self.root, name)

    def test_unrelated_regions_and_revisions_are_never_auto_mixed(self):
        for title in ("Game (USA)", "Game (Japan)", "Game (USA) (Rev 1)", "Other Game"):
            for number in (1, 2):
                self.disc(f"{title} (Disc {number}).chd")
        plan = self.preview()
        self.assertEqual(plan.selected, ())
        self.assertIn("Multiple game identities", plan.warnings[0])
        self.assertIn("conflicting", plan.select(plan.discs[:2]).validation)
        intended = [entry for entry in plan.discs if entry.group == "game (usa)"]
        self.assertFalse(plan.select(intended).validation)
        self.assertTrue(plan.select(intended[:1]).validation)

    def test_competing_representations_and_manual_unnumbered_discs(self):
        self.two_discs()
        (self.root / "track.bin").write_bytes(bytes(2048))
        self.cue("Game (Disk 1).cue", "track.bin")
        plan = self.preview()
        self.assertEqual([entry.number for entry in plan.selected], [2])
        self.assertIn("Competing", plan.warnings[0])
        self.assertIn("representation", plan.select(plan.discs).validation)
        self.assertFalse(plan.select([entry for entry in plan.discs if entry.name.endswith(".cue")
                                      or entry.number == 2]).validation)
        self.disc("Another Game (Disc A).chd")
        self.disc("Another Game (Disc B).chd")
        plan = self.preview()
        unnumbered = plan.select([entry for entry in plan.discs if entry.group == "another game"])
        self.assertFalse(unnumbered.validation)
        self.assertIn("no explicit number", unnumbered.ordering_warnings[0])

    def test_playlist_descriptor_validation_is_independent_of_conversion(self):
        tracks = self.root / "tracks"
        tracks.mkdir()
        (tracks / "雪 track.wav").write_bytes(b"fixture audio reference")
        (tracks / "data.bin").write_bytes(bytes(2048 * 3 + 4))
        self.cue("Game (Disc 1).cue", "", 'TITLE "Game"\nFILE "tracks/雪 track.wav" WAVE\n'
                 'TRACK 01 AUDIO\nINDEX 01 00:00:00\nINDEX 02 00:00:01\n')
        (self.root / "Game (Disc 2).gdi").write_text(
            '1\n1 0 4 2048 "tracks/data.bin" 4\n', encoding="utf-8")
        plan = self.preview()
        self.assertFalse(plan.validation)
        self.assertEqual({len(entry.inputs) for entry in plan.selected}, {2})
        create_playlist(plan, Cancellation())
        self.assertEqual(plan.output.read_text().splitlines(), [entry.name for entry in plan.selected])

    def test_invalid_references_symlinks_newlines_and_hard_links(self):
        one, _ = self.two_discs()
        os.link(one, self.root / "Z alias.chd")
        (self.root / "Symbolic.chd").symlink_to(one)
        self.disc("#Comment.chd")
        self.disc("Broken\nname.chd")
        (self.root / "null.chd").write_bytes(b"invalid")
        (self.root / "track.bin").symlink_to(one)
        for number, reference in enumerate(("missing.bin", "../outside.bin", "/outside.bin", "track.bin"), 1):
            self.cue(f"Invalid (Disc {number}).cue", reference)
        self.cue("Malformed.cue", "", "FILE \"missing\" BINARY\n")
        (self.root / "Missing.gdi").write_text("1\n1 0 4 2048 missing.bin 0\n")
        (self.root / "Malformed.gdi").write_text("2\n1 0 4 2048 missing.bin 0\n")
        plan = self.preview()
        self.assertEqual(len(plan.selected), 2)
        self.assertEqual(sum(bool(entry.issue) for entry in plan.discs), 12)

    def test_stale_source_destination_and_current_plan_authorization(self):
        one, _ = self.two_discs()
        plan = self.preview()
        one.write_bytes(HEADER + b"changed")
        with self.assertRaisesRegex(UnsafePath, "Source changed"):
            create_playlist(plan, Cancellation())
        fresh = self.preview()
        fresh.output.write_bytes(b"existing")
        with self.assertRaisesRegex(UnsafePath, "destination changed"):
            create_playlist(fresh, Cancellation())
        protected = self.preview()
        with self.assertRaisesRegex(UnsafePath, "confirmation"):
            create_playlist(protected, Cancellation())
        reordered = protected.select(reversed(protected.selected))
        with self.assertRaisesRegex(UnsafePath, "confirmation"):
            create_playlist(reordered, Cancellation(), authorization=protected.approve_replacement())
        self.assertEqual(fresh.output.read_bytes(), b"existing")
        with patch("romprepper.processing.files.os.replace", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(PermissionError, "denied"):
                create_playlist(protected, Cancellation(), authorization=protected.approve_replacement())
        self.assertEqual(fresh.output.read_bytes(), b"existing")

    def test_replacement_and_late_sync_warning(self):
        self.two_discs()
        protected = self.root / "Existing.m3u"
        protected.write_bytes(b"previous")
        plan = self.preview("Existing")
        result = create_playlist(plan, Cancellation(), authorization=plan.approve_replacement())
        self.assertFalse(result.recoveries)
        self.assertEqual(protected.read_bytes(), plan.content.encode())
        fresh = self.preview()
        with patch("romprepper.processing.files._sync_destination",
                   side_effect=[None, OSError(errno.EIO, "forced sync failure")]):
            result = create_playlist(fresh, Cancellation())
        self.assertTrue(result.committed)
        self.assertEqual(result.state, State.WARNINGS)
        self.assertIn("was published", result.errors[0])
        self.assertEqual(fresh.output.read_text(), fresh.content)

    def test_cancellation_permission_and_publication_race_leave_inputs_intact(self):
        sources = self.two_discs()
        plan = self.preview()
        token = Cancellation()
        token.cancel()
        with self.assertRaises(Cancelled):
            create_playlist(plan, token)
        with patch("romprepper.processing.playlists.publish_output", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                create_playlist(plan, Cancellation())
        from romprepper.processing.files import _publish_new
        def race(src, name, dst, output, token):
            plan.output.write_text("concurrent")
            _publish_new(src, name, dst, output, token)
        with patch("romprepper.processing.files._publish_new", side_effect=race):
            with self.assertRaises(FileExistsError):
                create_playlist(plan, Cancellation())
        self.assertEqual(plan.output.read_text(), "concurrent")
        self.assertTrue(all(path.read_bytes() == HEADER for path in sources))
        self.assertFalse(list(self.root.glob(".romprepper-*.tmp")))
