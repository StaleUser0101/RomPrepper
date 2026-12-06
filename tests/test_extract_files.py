import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import warnings
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import extract_files as engine
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath
from romprepper.processing.operations import State
from romprepper.systems import ArchiveMethod, GameSystem


class ExtractFilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.destination = self.root / "output"
        self.options = engine.ExtractOptions(
            self.source, self.destination, GameSystem("fixture", "Fixture", "game-system", (".rom",), ArchiveMethod.EXTRACT),
        )
        # Game system IDs are canonical UUIDs.
        self.options = replace(self.options, system=replace(
            self.options.system, id="12345678-1234-4234-8234-123456789abc",
        ))
        self.target = self.destination / "game-system"
        self.token = Cancellation()

    def zip(self, *members, name="fixture.zip"):
        archive = self.source / name
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as stream:
            for filename, data in members:
                stream.writestr(filename, data)
        return archive

    def prepare(self, **changes):
        return engine.prepare_extract(replace(self.options, **changes), self.token)

    def execute(self, plan, selection=None, **kwargs):
        return engine.execute_extract(plan, plan.initial_selection if selection is None else selection,
                                      self.token, lambda _progress: None, **kwargs)

    def test_verified_zip_uncompressed_txt_and_nested_archive(self):
        source_zip = self.zip(("folder/-argument.rom", b"game"), ("folder/readme.TXT", b"excluded"),
                              ("folder/other.bin", b"unrelated but preserved"),
                              ("folder/archive.zip", b"nested payload is retained as data"))
        (self.source / "plain.rom").write_bytes(b"copy")
        (self.source / "ignore.bin").touch()
        self.target.mkdir(parents=True)
        (self.target / "existing.txt").write_bytes(b"unchanged")
        plan = self.prepare()
        self.assertEqual(sorted(path.name for path in self.target.iterdir()), ["existing.txt"])
        self.assertEqual(len(plan.initial_selection), 2)
        result = self.execute(plan)
        self.assertEqual(len(result.completed), 4)
        self.assertIn("1 TXT members excluded", result.summary)
        self.assertIn("1 source archives preserved", result.summary)
        self.assertNotIn("moved to recovery", result.summary)
        self.assertEqual((self.target / "folder/-argument.rom").read_bytes(), b"game")
        self.assertEqual((self.target / "folder/other.bin").read_bytes(), b"unrelated but preserved")
        self.assertEqual((self.target / "folder/archive.zip").read_bytes(), b"nested payload is retained as data")
        self.assertEqual((self.target / "plain.rom").read_bytes(), b"copy")
        self.assertEqual((self.target / "existing.txt").read_bytes(), b"unchanged")
        self.assertFalse((self.target / "folder/readme.TXT").exists())
        self.assertTrue(source_zip.exists())

    def test_progress_counts_published_files_and_stops_on_cancellation(self):
        archive = self.zip(("first.rom", b"1"), ("second.rom", b"2"))
        original = archive.read_bytes()
        plan = self.prepare()
        updates = []

        def report(progress):
            updates.append(progress)
            if progress.items == 1:
                self.token.cancel()

        result = engine.execute_extract(plan, plan.initial_selection, self.token, report)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertEqual(len(result.completed), 1)
        self.assertTrue(all(update.total_items == 2 for update in updates))
        self.assertEqual(updates[-1].fraction, 0.5)
        self.assertEqual(updates[-1].current, "Publishing first.rom")
        self.assertFalse((self.target / "second.rom").exists())
        self.assertEqual(archive.read_bytes(), original)

    def test_preferred_is_warning_blank_allows_any_and_keep_is_copy(self):
        archive = self.zip(("file.bin", b"keep this"), ("notes.txt", b"preserve for intact"))
        plan = self.prepare()
        self.assertIn("No preferred format", plan.candidates[0].warning)
        result = self.execute(plan)
        self.assertEqual(result.state, State.WARNINGS)
        self.assertEqual((self.target / "file.bin").read_bytes(), b"keep this")
        system = replace(self.options.system, method=ArchiveMethod.KEEP, extensions=())
        plan = self.prepare(system=system)
        result = self.execute(plan)
        self.assertEqual((self.target / archive.name).read_bytes(), archive.read_bytes())
        self.assertEqual(result.state, State.COMPLETED)

    def test_recursive_discovery_individual_and_symlink_containment(self):
        subdir = self.source / "subfolder"
        subdir.mkdir()
        archive = self.zip(("game.rom", b"nested folder"), name="subfolder/game.zip")
        (self.source / "link").symlink_to(subdir, target_is_directory=True)
        self.assertFalse(self.prepare().candidates)
        plan = self.prepare(recursive=True)
        self.assertEqual(len(plan.candidates), 1)
        flat = self.prepare(individual=archive, preserve=False)
        self.execute(flat)
        self.assertEqual((self.target / "game.rom").read_bytes(), b"nested folder")
        self.assertTrue(archive.exists())
        with self.assertRaisesRegex(UnsafePath, "separate"):
            self.prepare(destination=self.source)

    def test_unsafe_zip_members_conflicts_and_empty_archive(self):
        symlink = zipfile.ZipInfo("link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        special = zipfile.ZipInfo("pipe")
        special.create_system = 3
        special.external_attr = stat.S_IFIFO << 16
        asi = zipfile.ZipInfo("unixlink")
        asi.extra = b"nu\x00\x00"
        cases = [
            (("../escape", b"bad"),), (("/absolute", b"bad"),), (("C:/drive", b"bad"),),
            (("\\\\server\\file", b"bad"),), (("dir\\file", b"bad"),), ((symlink, b"../target"),),
            ((special, b""),), ((asi, b""),), (("A.rom", b"x"), ("a.rom", b"y")),
            (("file", b"x"), ("file/child", b"y")), (("A/one", b"x"), ("a/two", b"y")),
            (("duplicate", b"x"), ("duplicate", b"y")), (),
        ]
        for members in cases:
            with self.subTest(members=members), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                self.zip(*members)
                plan = self.prepare()
                self.assertFalse(plan.initial_selection)
                self.assertTrue(plan.candidates[0].issue)
                self.assertFalse(self.destination.exists())

    def test_protected_replacement_keeps_recovery_and_stale_source_refused(self):
        archive = self.zip(("inside.rom", b"new"))
        self.target.mkdir(parents=True)
        target = self.target / "inside.rom"
        target.write_bytes(b"before")
        self.assertIn("Protected", self.prepare().candidates[0].issue)
        plan = self.prepare(replace_existing=True)
        with self.assertRaisesRegex(UnsafePath, "replacement"):
            self.execute(plan)
        result = self.execute(plan, authorization=plan.authorize(replacements=[target]))
        self.assertEqual(target.read_bytes(), b"new")
        self.assertEqual(Path(result.recoveries[0]).read_bytes(), b"before")
        plan = self.prepare(replace_existing=True)
        archive.write_bytes(b"changed")
        with self.assertRaisesRegex(UnsafePath, "Source changed"):
            self.execute(plan, authorization=plan.authorize(replacements=[target]))
        self.assertEqual(target.read_bytes(), b"new")

    def test_storage_corruption_and_output_conflicts(self):
        self.zip(("game.rom", b"required"), name="one.zip")
        duplicate = self.zip(("game.rom", b"conflict"), name="two.zip")
        self.assertFalse(self.prepare().initial_selection)
        duplicate.unlink()
        plan = self.prepare()
        with patch.object(engine, "_capacity", return_value=(0, 4096)):
            with self.assertRaisesRegex(UnsafePath, "storage"):
                self.execute(plan)
        self.assertFalse(self.destination.exists())
        path = self.source / "one.zip"
        payload = bytearray(path.read_bytes())
        payload[38] ^= 0x80  # Corrupt member payload without removing the central directory.
        path.write_bytes(payload)
        plan = self.prepare()
        if plan.initial_selection:
            self.assertEqual(self.execute(plan).state, State.FAILED)
        self.assertFalse(self.destination.exists())

    def test_cancellation_and_unexpected_worker_files(self):
        self.zip(("game.rom", b"preserve"))
        plan = self.prepare()
        def cancelled_archive(*_):
            self.token.cancel()
            self.token.check()
        with patch.object(engine, "_archive", side_effect=cancelled_archive):
            result = self.execute(plan)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertFalse(self.destination.exists())
        self.token = Cancellation()
        def unexpected(_source, _token, stage):
            (stage / "unexpected").touch()
            return {"0": "unused"}
        with patch.object(engine, "_archive", side_effect=unexpected):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("Unexpected", result.errors[0])

    @unittest.skipUnless(shutil.which("bsdtar"), "real 7z fixture writer unavailable")
    def test_real_7z_and_zip_with_optional_standalone_integrity_tool(self):
        fixture = self.root / "a.rom"
        fixture.write_bytes(b"7z fixture" * 500)
        source = self.source / "real.7z"
        subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(source),
                        "-C", str(self.root), fixture.name], check=True)
        original = source.read_bytes()
        self.zip(("zipped.rom", b"zip fixture"))
        program = os.environ.get("ROMPREPPER_TEST_7ZIP", "")
        plan = self.prepare(sevenzip_path=program)
        self.assertEqual(len(plan.initial_selection), 2)
        self.assertFalse(self.destination.exists())
        if program:
            self.assertEqual(plan.sevenzip, program)
        result = self.execute(plan)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertEqual((self.target / "a.rom").read_bytes(), fixture.read_bytes())
        self.assertEqual((self.target / "zipped.rom").read_bytes(), b"zip fixture")
        self.assertEqual(source.read_bytes(), original)

    def test_encrypted_7z_and_links_refused_by_real_decoders(self):
        program = os.environ.get("ROMPREPPER_TEST_7ZIP") or shutil.which("7zz")
        if program is None or not shutil.which("bsdtar"):
            self.skipTest("7-Zip and bsdtar required to create malicious 7z fixtures")
        fixture = self.root / "a.rom"
        fixture.write_bytes(b"disposable encrypted payload")
        subprocess.run([program, "a", "-pfixture-only", "-mhe=on", str(self.source / "encrypted.7z"),
                        fixture.name], cwd=self.root, check=True, stdout=subprocess.DEVNULL)
        (self.root / "escape-link").symlink_to("../outside")
        subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(self.source / "link.7z"),
                        "-C", str(self.root), "escape-link"], check=True)
        plan = self.prepare(sevenzip_path=program)
        self.assertFalse(plan.initial_selection)
        self.assertEqual(len(plan.candidates), 2)
        self.assertFalse(self.destination.exists())

    def test_publication_failure_keeps_committed_member_and_original(self):
        archive = self.zip(("one.rom", b"first"), ("two.rom", b"second"))
        plan = self.prepare()
        with self.assertRaisesRegex(UnsafePath, "Authorization"):
            plan.authorize(deletions=[archive])
        publish = engine.publish_output

        def refuse_second(path, *args, **kwargs):
            if path.name == "two.rom":
                raise PermissionError("fixture refuses second publication")
            return publish(path, *args, **kwargs)

        with patch.object(engine, "publish_output", side_effect=refuse_second):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertEqual(result.completed, (str(self.target / "one.rom"),))
        self.assertEqual((self.target / "one.rom").read_bytes(), b"first")
        self.assertFalse((self.target / "two.rom").exists())
        self.assertTrue(archive.exists())

    def test_resource_limits_and_staged_hash_mismatch(self):
        from romprepper.processing import archive_worker

        archive = self.zip(("one.rom", b"large enough"), ("two.rom", b"more data"))
        with patch.object(archive_worker, "MAX_EXPANSION", 8):
            with self.assertRaisesRegex(ValueError, "expansion"):
                archive_worker.read_archive(archive)
        with patch.object(archive_worker, "MAX_MEMBERS", 1):
            with self.assertRaisesRegex(ValueError, "count"):
                archive_worker.read_archive(archive)
        plan = self.prepare()
        reader = engine._archive

        def corrupt_staging(source, cancellation, stage):
            checksums = reader(source, cancellation, stage)
            (stage / "0").write_bytes(b"X" * len(b"large enough"))
            return checksums

        with patch.object(engine, "_archive", side_effect=corrupt_staging):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertIn("SHA-256", result.errors[0])
        self.assertFalse((self.target / "one.rom").exists())
        self.assertTrue(archive.exists())
