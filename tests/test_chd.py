import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import chd, disc_images, files
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import MSDOS_SUPER_MAGIC, UnsafePath, snapshot
from romprepper.processing.operations import State

# Fake executable used only by tests. It models command responses and a v5
# header/metadata envelope; its outputs are deliberately not real CHD media.
FAKE = r'''
import os, re, shutil, struct, sys
from pathlib import Path
if len(sys.argv) == 1:
    print("chdman - MAME Compressed Hunks of Data (CHD) manager 0.289 (fixture)")
    for cmd in ("createcd", "createdvd", "info", "verify", "extractdvd"):
        print(f"   {cmd}: fixture")
    sys.exit(0)
assert sys.argv[2] == "-i"
command, source = sys.argv[1], Path(sys.argv[3])
assert not source.is_absolute() and "/" not in str(source)
if command in ("createcd", "createdvd"):
    assert sys.argv[4:] == ["-o", "output.chd"]
    if Path(__file__ + ".fail").exists():
        sys.exit(19)
    header = bytearray(124)
    header[:8] = b"MComprHD"
    struct.pack_into(">II", header, 8, 124, 5)
    if command == "createdvd":
        tags = [(b"DVD ", b"\0")]
        unit, logical = 2048, source.stat().st_size
    else:
        descriptor = source.read_text()
        if source.suffix == ".gdi":
            tracks = [(int(n), "AUDIO" if t == "0" else "MODE1_RAW" if s == "2352" else "MODE1")
                      for n,t,s in re.findall(r"(?m)^(\d+) \d+ ([04]) (\d+)", descriptor)]
        else:
            kinds = {"MODE1/2048": "MODE1", "MODE1/2352": "MODE1_RAW", "MODE2/2352": "MODE2_RAW"}
            tracks = [(int(n), kinds.get(t,t)) for n,t in re.findall(r"TRACK (\d+) ([^\s]+)", descriptor)]
        tags = [(b"CHT2", f"TRACK:{n} TYPE:{kind} SUBTYPE:NONE FRAMES:1 PREGAP:0 POSTGAP:0".encode())
                for n,kind in tracks]
        unit, logical = 2448, 2448 * len(tracks)
        for name in re.findall(r'"([^"]+)"', descriptor):
            assert re.fullmatch(r"track-\d+\.bin", name) and Path(name).is_file()
    struct.pack_into(">QQQII", header, 32, logical, 124, 125, unit, unit)
    result = header + b"x"
    for count, (tag, data) in enumerate(tags):
        following = len(result) + 16 + len(data) if count < len(tags) - 1 else 0
        result += struct.pack(">4sIQ", tag, len(data), following) + data
    Path("output.chd").write_bytes(result)
elif command == "verify":
    if Path(__file__ + ".reject").exists():
        print("Error: checksum mismatch", file=sys.stderr)
    else:
        print("Raw SHA1 verification successful!")
        print("Overall SHA1 verification successful!")
elif command == "extractdvd":
    assert sys.argv[4:] == ["-o", "readback.iso"]
    shutil.copyfile("track-01.bin", "readback.iso")
'''


def fixture_iso(path):
    sector = 2048
    content = bytearray(24 * sector)
    pvd = memoryview(content)[16 * sector:17 * sector]
    pvd[:7] = b"\x01CD001\x01"
    pvd[80:88] = (24).to_bytes(4, "little") + (24).to_bytes(4, "big")
    pvd[128:132] = b"\x00\x08\x08\x00"
    root = pvd[156:190]
    root[0], root[25] = 34, 2
    root[2:10] = (20).to_bytes(4, "little") + (20).to_bytes(4, "big")
    root[10:18] = (sector).to_bytes(4, "little") + (sector).to_bytes(4, "big")
    content[17 * sector:17 * sector + 7] = b"\xffCD001\x01"
    path.write_bytes(content)
    return path


class ChdTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.tool = self.root / "fixture chdman"
        self.tool.write_text(f"#!{sys.executable}\n" + FAKE)
        self.tool.chmod(0o700)
        self.options = chd.ChdOptions(self.source, executable=str(self.tool))
        self.token = Cancellation()

    def cue(self, name="Game.cue", *, folder=None):
        folder = folder or self.source
        path = folder / name
        track = folder / "雪 ; $(literal).bin"
        track.write_bytes(b"x" * 2352 * 24)
        path.write_text(f'FILE "{track.name}" BINARY\n TRACK 01 MODE1/2352\n INDEX 01 00:00:00\n')
        return path, track

    def plan(self, **kwargs):
        return chd.prepare_chd(replace(self.options, **kwargs), self.token)

    def execute(self, plan, **kwargs):
        return chd.execute_chd(plan, plan.initial_selection, self.token, lambda _: None, **kwargs)

    def test_missing_and_incompatible_configured_executable(self):
        self.cue()
        self.assertIn("Invalid custom path", self.plan(executable=str(self.root / "missing")).tool.issue)
        self.tool.write_text("#!/bin/sh\nprintf '%s\\n' 'chdman - fixture 0.1'\n")
        self.assertIn("compatible", self.plan().tool.issue)

    def test_chdman_progress_is_current_file_only(self):
        seen = []
        parse = chd._conversion_progress(seen.append, "fixture.cue")
        for line in (b"Compressing, 0.0% complete... (ratio=100.0%)  ",
                     b"Verifying, 80.0% complete...", b"ratio=30%",
                     b"Compressing, 41.6% complete... (ratio=89.0%)  ",
                     b"Compressing, 30.0% complete... (ratio=20.0%)",
                     b"Compressing, 100.0% complete... (ratio=20.0%)"):
            parse(line)
        self.assertEqual([event.fraction for event in seen], [0, 0.416])
        self.assertTrue(all("current file" in event.current for event in seen))
        self.assertTrue(all(event.remaining is None for event in seen))

    def test_real_help_style_accepts_absolute_invocation_with_spaces(self):
        self.cue()
        source = FAKE.replace('f"   {cmd}: fixture"', 'f"   {sys.argv[0]} {cmd}: fixture"')
        self.tool.write_text(f"#!{sys.executable}\n" + source)
        plan = self.plan()
        self.assertEqual(plan.tool.path, self.tool)
        self.assertEqual(plan.tool.commands, {"createcd", "createdvd", "info", "verify", "extractdvd"})
        self.assertEqual(plan.initial_selection, {0})

    def test_iso_referenced_as_track_is_not_classified_as_a_disc(self):
        image = fixture_iso(self.source / "payload.iso")
        (self.source / "Shared.cue").write_text(
            'FILE "payload.iso" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\n')
        plan = self.plan(individual=image, media="DVD")
        self.assertEqual(plan.candidates[0].shared, (image,))
        self.assertFalse(plan.initial_selection)
        self.assertIn("shared track", plan.candidates[0].issue)
        self.assertTrue(image.is_file())

    def test_canonical_mixed_and_multiple_file_cue(self):
        cue, track = self.cue()
        audio = self.source / "sound.bin"
        audio.write_bytes(b"a" * 2352 * 24)
        cue.write_text('TITLE "Disc title"\n' + cue.read_text() +
                       ' TRACK 02 AUDIO\n FLAGS DCP\n INDEX 00 00:00:10\n INDEX 01 00:00:12\n'
                       'FILE "sound.bin" BINARY\n TRACK 03 AUDIO\n PREGAP 00:00:02\n INDEX 01 00:00:00\n')
        disc = disc_images.read_disc(self.source, cue, snapshot(cue), "Automatic")
        self.assertEqual([item.mode for item in disc.tracks], ["MODE1/2352", "AUDIO", "AUDIO"])
        self.assertEqual([path for path, _ in disc.files], [track, audio])
        canonical = disc.descriptor(".cue", ["track-01.bin", "track-02.bin"])
        self.assertIn("INDEX 00 00:00:10", canonical)
        self.assertIn("PREGAP 00:00:02", canonical)
        self.assertIn("FLAGS DCP", canonical)
        self.assertFalse(disc.playback_warning)
        self.assertNotIn(track.name, canonical)
        result = self.execute(self.plan())
        self.assertEqual(result.state, State.COMPLETED, result.errors)

    def test_cue_flags_reject_unknown_values_and_missing_track(self):
        cue, _ = self.cue()
        text = cue.read_text()
        for invalid in (f"FLAGS PRE\n{text}", text.replace(" INDEX", " FLAGS UNKNOWN\n INDEX"),
                        text.replace(" INDEX", " FLAGS PRE PRE\n INDEX")):
            with self.subTest(cue=invalid):
                cue.write_text(invalid)
                with self.assertRaisesRegex(UnsafePath, "CUE FLAGS"):
                    disc_images.read_disc(self.source, cue, snapshot(cue), "Automatic")

    def test_gd_cue_refuses_chd_with_plain_cd_metadata(self):
        cue, track = self.cue()
        (self.source / "high.bin").write_bytes(track.read_bytes())
        cue.write_text("REM SINGLE-DENSITY AREA\n" + cue.read_text() +
                       'REM HIGH-DENSITY AREA\nFILE "high.bin" BINARY\n'
                       'TRACK 02 MODE1/2352\nINDEX 01 00:00:00\n')
        result = self.execute(self.plan())
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("GD-ROM density boundary", result.errors[0])
        self.assertFalse(cue.with_suffix(".chd").exists())
        self.assertTrue(cue.is_file())
        self.assertTrue(track.is_file())

    def test_unsafe_invalid_and_alias_tracks_are_blocked(self):
        cue, track = self.cue()
        alias = self.source / "alias.bin"
        os.link(track, alias)
        cases = (
            ('FILE "../escape.bin" BINARY', "Unsafe"),
            (f'FILE "{track}" BINARY', "Unsafe"),
            ('FILE "missing.bin" BINARY', "Missing"),
            (f'FILE "{track.name}" WAVE', "BINARY"),
            ('FILE "link.bin" BINARY', "symbolic"),
        )
        (self.source / "link.bin").symlink_to(track)
        for declaration, message in cases:
            cue.write_text(declaration + "\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n")
            with self.subTest(declaration=declaration), self.assertRaisesRegex(UnsafePath, message):
                disc_images.read_disc(self.source, cue, snapshot(cue), "CD")
        cue.write_text(f'FILE "{track.name}" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
                       'FILE "alias.bin" BINARY\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n')
        self.assertIn("hard-link", self.plan().candidates[0].issue)

    def test_gdi_and_shared_track_relationship(self):
        cue, track = self.cue()
        gdi = self.source / "Disc.GDI"
        gdi.write_text(f'1\n1 0 4 2352 "{track.name}" 0\n')
        plan = self.plan(individual=gdi)
        self.assertEqual(len(plan.candidates), 1)
        self.assertEqual(plan.candidates[0].shared, (track,))
        self.assertEqual(self.execute(plan).state, State.COMPLETED)
        gdi.write_text(gdi.read_text().replace(' 0\n', ' 1\n'))
        self.assertIn("zero file offsets", self.plan(individual=gdi).candidates[0].issue)

    def test_iso_automatic_boundary_and_overrides(self):
        iso = fixture_iso(self.source / "Disc.iso")
        for size, expected in ((1024**3 - 2048, "CD"), (1024**3, "DVD"), (1024**3 + 2048, "DVD")):
            with iso.open("r+b") as stream:
                stream.truncate(size)
            for media in ("Automatic", "CD", "DVD"):
                with self.subTest(size=size, media=media):
                    item = self.plan(media=media).candidates[0]
                    self.assertFalse(item.issue)
                    self.assertEqual(item.disc.kind, expected if media == "Automatic" else media)

    def test_iso_manual_dvd_checks_readback(self):
        iso = fixture_iso(self.source / "Disc.iso")
        result = self.execute(self.plan(media="DVD"))
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertIn("DVD logical SHA-256 matched", result.verification[0])
        self.assertTrue(iso.exists())
        iso.write_bytes(b"not an ISO")
        self.assertIn("logical sectors", self.plan(media="DVD").candidates[0].issue)

    def test_read_only_destination_planning_and_collisions(self):
        first, second = self.source / "one", self.source / "two"
        first.mkdir()
        second.mkdir()
        self.cue("Game.CUE", folder=first)
        self.cue("game.cue", folder=second)
        private = self.source / (".romprepper-source-recovery-" + "a" * 32)
        private.mkdir()
        self.cue(folder=private)
        dest = self.root / "new"
        self.assertFalse(self.plan(recursive=False).candidates)
        collision = self.plan(destination=dest)
        self.assertEqual(len(collision.candidates), 2)
        self.assertTrue(all("Conflicting" in row.issue for row in collision.candidates))
        self.assertFalse(dest.exists())
        (second / "game.cue").rename(second / "Other.cue")
        organized = self.plan(destination=dest)
        self.assertEqual(self.execute(organized).state, State.COMPLETED)
        self.assertTrue((dest / "Game.chd").is_file() and (dest / "Other.chd").is_file())
        self.assertFalse((dest / "one").exists())

    def test_multi_disc_labels_from_folders_keep_edition_and_protect_incomplete_sets(self):
        title = "Game (USA) (Rev 1)"
        for number in (1, 2):
            folder = self.source / title / f"Disk {number}"
            folder.mkdir(parents=True)
            self.cue("image.cue", folder=folder)
        incomplete = self.source / "Game (Japan) (CD 1 of 2).cue"
        self.cue(incomplete.name)
        plan = self.plan(delete_sources=True)
        game = [item for item in plan.candidates if not item.issue]
        self.assertEqual(len(game), 2)
        self.assertEqual({item.output for item in game},
                         {self.source / title / f"{title} (Disc {n}).chd" for n in (1, 2)})
        blocked = next(item for item in plan.candidates if item.path == incomplete)
        self.assertIn("Incomplete", blocked.issue)
        self.assertFalse(blocked.originals)
        first = min(plan.initial_selection)
        self.assertFalse(plan.deletion_approval({first}).originals)

    def test_existing_organized_game_protects_chds_on_repeat(self):
        title = "Game (USA)"
        inputs = self.source / title
        inputs.mkdir()
        for n in (1, 2):
            self.cue(f"{title} (Disc {n}).cue", folder=inputs)
        organized = self.source / f"{title}.m3u"
        organized.mkdir()
        names = [f"{title} (Disc {n}).chd" for n in (1, 2)]
        (organized / organized.name).write_text("\n".join(names) + "\n")
        for name in names:
            (organized / name).write_bytes(b"existing")
        plan = self.plan()
        self.assertFalse(plan.initial_selection)
        self.assertEqual({item.output for item in plan.candidates}, {organized / name for name in names})
        self.assertTrue(all("Protected" in item.issue for item in plan.candidates))
        self.assertFalse(list(inputs.glob("*.chd")))

    def test_default_protects_existing_and_replacement_verifies(self):
        cue, track = self.cue()
        target = cue.with_suffix(".chd")
        target.write_bytes(b"previous")
        self.assertIn("Protected", self.plan().candidates[0].issue)
        plan = self.plan(replace_existing=True, verify=False)
        with self.assertRaisesRegex(UnsafePath, "Confirm"):
            self.execute(plan)
        auth = plan.authorize(replacements=(target,))
        result = self.execute(plan, authorization=auth)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertFalse(result.recoveries)
        self.assertIn("integrity passed", result.verification[0])
        self.assertTrue(cue.exists() and track.exists())

    def test_refuses_zero_exit_without_confirmed_integrity_and_cleans_stage(self):
        cue, track = self.cue()
        Path(str(self.tool) + ".reject").touch()
        result = self.execute(self.plan())
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("did not confirm", result.errors[0])
        self.assertEqual(set(self.source.iterdir()), {cue, track})

    def test_nonzero_and_stale_source_never_publish(self):
        cue, track = self.cue()
        plan = self.plan()
        track.write_bytes(b"changed")
        self.assertIn("source changed", self.execute(plan).errors[0])
        cue, track = self.cue()
        Path(str(self.tool) + ".fail").touch()
        self.assertIn("createcd failed", self.execute(self.plan()).errors[0])
        self.assertEqual(set(self.source.iterdir()), {cue, track})

    def test_committed_output_with_sync_failure_is_reported(self):
        cue, _ = self.cue()
        target = cue.with_suffix(".chd")
        sync = files._sync_destination

        def fail_after_publication(directory):
            if target.exists():
                raise OSError("Injected directory sync failure")
            sync(directory)

        with patch.object(files, "_sync_destination", side_effect=fail_after_publication):
            result = self.execute(self.plan())
        self.assertEqual(result.state, State.WARNINGS)
        self.assertEqual(result.completed, (str(target),))
        self.assertIn("could not be synced", result.warnings[0])
        self.assertTrue(cue.exists())
        self.assertTrue(target.exists())

    def test_storage_and_fat_bounds(self):
        self.cue()
        with patch.object(chd, "free_bytes", return_value=1):
            self.assertIn("Insufficient space", self.plan().candidates[0].issue)
        with patch.object(chd, "_filesystem_type", return_value=MSDOS_SUPER_MAGIC), patch.object(
            chd, "_staging_bytes", return_value=(2**34, 2**33),
        ):
            self.assertIn("FAT file size", self.plan().candidates[0].issue)

    def test_concurrent_target_and_cancellation_preserve_originals(self):
        cue, track = self.cue()
        plan = self.plan()
        target = cue.with_suffix(".chd")
        actual = chd.publish_output
        def race(*args, **kwargs):
            target.write_bytes(b"external")
            return actual(*args, **kwargs)
        with patch.object(chd, "publish_output", side_effect=race):
            self.assertEqual(self.execute(plan).state, State.FAILED)
        self.assertEqual(target.read_bytes(), b"external")
        target.unlink()
        plan = self.plan()
        def cancel(progress):
            if progress.current.startswith("Converting"):
                self.token.cancel()
        result = chd.execute_chd(plan, plan.initial_selection, self.token, cancel)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertEqual(set(self.source.iterdir()), {cue, track})
