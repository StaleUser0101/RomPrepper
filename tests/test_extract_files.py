import errno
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

    def test_individual_archive_can_extract_into_missing_subfolder(self):
        archive = self.zip(("nested/game.rom", b"game"))
        original = archive.read_bytes()
        destination = self.source / "nested-output"
        with self.assertRaisesRegex(UnsafePath, "separate source"):
            self.prepare(destination=destination, recursive=True)
        plan = self.prepare(destination=destination, individual=archive)
        self.assertFalse(destination.exists())
        result = self.execute(plan)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertEqual((plan.root / "nested/game.rom").read_bytes(), b"game")
        self.assertEqual(archive.read_bytes(), original)

    def test_new_members_reuse_verified_destination_staging(self):
        self.zip(("nested/game.rom", b"game"))
        plan = self.prepare()
        reader = engine._archive
        staged = []

        def record(source, cancellation, stage):
            digests = reader(source, cancellation, stage)
            metadata = (stage / "0").stat()
            staged.append((metadata.st_dev, metadata.st_ino))
            self.assertEqual(Path(os.readlink(stage)).parent, plan.candidates[0].outputs[0].anchor)
            return digests

        with (patch.object(engine, "_archive", side_effect=record),
              patch.object(engine, "_write_member", side_effect=AssertionError("Unexpected publication copy"))):
            result = self.execute(plan)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        published = (self.target / "nested/game.rom").stat()
        self.assertEqual(staged, [(published.st_dev, published.st_ino)])
        self.assertFalse(list(self.root.glob(".romprepper-extract-*")))

    def test_cross_mount_publication_falls_back_to_verified_copy(self):
        self.zip(("game.rom", b"safe copy"))
        plan = self.prepare()
        publish = engine.publish_output

        def cross_mount(*args, **kwargs):
            if kwargs.get("prepared"):
                raise OSError(errno.EXDEV, "Fixture mount boundary")
            return publish(*args, **kwargs)

        with patch.object(engine, "publish_output", side_effect=cross_mount) as attempts:
            result = self.execute(plan)
        self.assertEqual(attempts.call_count, 2)
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertEqual((self.target / "game.rom").read_bytes(), b"safe copy")
        self.assertFalse(list(self.root.glob(".romprepper-extract-*")))

    def test_destination_conflict_after_staging_preserves_existing_bytes(self):
        archive = self.zip(("game.rom", b"output"))
        original = archive.read_bytes()
        self.target.mkdir(parents=True)
        output = self.target / "game.rom"
        plan = self.prepare()

        def occupy(progress):
            if progress.current == "Publishing game.rom":
                output.write_bytes(b"existing")

        result = engine.execute_extract(plan, plan.initial_selection, self.token, occupy)
        self.assertEqual(result.state, State.FAILED, result.errors)
        self.assertFalse(result.completed)
        self.assertEqual(output.read_bytes(), b"existing")
        self.assertEqual(archive.read_bytes(), original)
        self.assertFalse(list(self.target.glob(".romprepper-extract-*")))

    def test_corrupt_excluded_zip_member_blocks_publication(self):
        archive = self.source / "stored.zip"
        payload = b"fixture TXT payload for CRC test"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as stream:
            stream.writestr("game.rom", b"valid ROM")
            stream.writestr("excluded.txt", payload)
        corrupt = archive.read_bytes().replace(payload, b"X" * len(payload))
        archive.write_bytes(corrupt)
        plan = self.prepare()
        result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED, result.errors)
        self.assertIn("CRC", result.errors[0])
        self.assertFalse(self.destination.exists())
        self.assertEqual(archive.read_bytes(), corrupt)

    def test_nonstandard_7z_rejected_before_decoding_and_supplemental_check(self):
        from romprepper.processing import archive_worker
        from romprepper.processing.processes import archive_worker_command

        archive = self.source / "fixture.7z"
        stage = self.root / "stage"
        stage.mkdir()
        (stage / "manifest.json").write_text('{"selected":[],"members":[]}')
        for payload, message in (
            (b"MZ fixture", "Self-extracting executables are unsupported"),
            (b"\x7fELF fixture", "Self-extracting executables are unsupported"),
            (b"7z", "Invalid 7z signature"),
        ):
            with self.subTest(payload=payload):
                archive.write_bytes(payload)
                with patch.object(archive_worker.C, "CDLL", side_effect=AssertionError("Decoder opened")):
                    for output in (None, stage):
                        with self.assertRaisesRegex(ValueError, message):
                            archive_worker.read_archive(archive, output)
                plan = self.prepare(individual=archive)
                self.assertFalse(plan.initial_selection)
                self.assertIn(message, plan.candidates[0].issue)
                result = subprocess.run(
                    archive_worker_command("--test-tool", "/nonexistent/7z", str(archive)),
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(archive.read_bytes(), payload)
                self.assertFalse(self.destination.exists())
                self.assertCountEqual(stage.iterdir(), [stage / "manifest.json"])

    @unittest.skipUnless(shutil.which("7z"), "real 7z fixture writer unavailable")
    def test_corrupt_7z_blocks_publication_without_standalone_check(self):
        payload = b"fixture ROM payload for 7z CRC test"
        (self.root / "game.rom").write_bytes(payload)
        archive = self.source / "stored.7z"
        subprocess.run(["7z", "a", "-mx=0", str(archive), "game.rom"], cwd=self.root,
                       check=True, stdout=subprocess.DEVNULL)
        original = archive.read_bytes()
        corrupt = original.replace(payload, b"X" * len(payload))
        self.assertNotEqual(corrupt, original)
        archive.write_bytes(corrupt)
        plan = self.prepare()
        self.assertEqual(plan.initial_selection, {0})
        result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED, result.errors)
        self.assertIn("CRC", result.errors[0])
        self.assertFalse(self.destination.exists())
        self.assertEqual(archive.read_bytes(), corrupt)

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

    def test_authorized_replacement_and_stale_source_refusal(self):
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
        self.assertFalse(result.recoveries)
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
    def test_real_7z_and_zip_without_redundant_integrity_tool(self):
        fixture = self.root / "a.rom"
        fixture.write_bytes(b"7z fixture" * 500)
        source = self.source / "real.7z"
        subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(source),
                        "-C", str(self.root), fixture.name], check=True)
        original = source.read_bytes()
        self.zip(("zipped.rom", b"zip fixture"))
        program = os.environ.get("ROMPREPPER_TEST_7ZIP", "")
        with patch.object(engine, "detect", side_effect=AssertionError("Ordinary extraction must not probe 7-Zip")):
            plan = self.prepare(sevenzip_path=program)
        self.assertEqual(len(plan.initial_selection), 2)
        self.assertFalse(self.destination.exists())
        self.assertFalse(plan.sevenzip)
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

    def test_large_archive_metadata(self):
        from contextlib import nullcontext
        from romprepper.processing import archive_worker

        archive = self.zip(("game.rom", b""))
        entries = [("game.rom", 17 * 1024**3, False, None)]
        with patch.object(archive_worker, "_zip", return_value=nullcontext(entries)):
            self.assertEqual(archive_worker.read_archive(archive), [["game.rom", 17 * 1024**3, False]])

    def test_worker_failure_diagnostics_and_no_deadline(self):
        from romprepper.processing.processes import ProcessResult

        for response, message in (
            (ProcessResult(-9, "", "", False), "signal 9"),
            (ProcessResult(1, "", "", False), "read permissions"),
            (ProcessResult(0, "", "", True), "metadata exceeds"),
        ):
            with patch.object(engine, "run_process", return_value=response) as run:
                with self.assertRaisesRegex(UnsafePath, message):
                    engine._archive(self.source / "game.7z", self.token)
                self.assertIsNone(run.call_args.kwargs.get("timeout"))

    def test_member_limit_and_staged_hash_mismatch(self):
        from romprepper.processing import archive_worker

        archive = self.zip(("one.rom", b"large enough"), ("two.rom", b"more data"))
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
