import errno
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from romprepper.dependencies import Availability, detect_archive_readers
from romprepper.processing import archive_worker, files, replacement
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.operations import Result, export_result


class ArchiveDependencyTests(unittest.TestCase):
    def test_runtime_status_and_builtin_zip(self):
        builtin, runtime = detect_archive_readers(Cancellation())
        self.assertIs(builtin.status, Availability.BUILTIN)
        direct, version, _ = archive_worker.libarchive_status()
        self.assertIs(runtime.status, {
            "available": Availability.AVAILABLE, "unavailable": Availability.REQUIRED,
            "incompatible": Availability.INCOMPATIBLE,
        }[direct])
        self.assertEqual(runtime.version, version)

    def test_worker_starts_from_packaged_import_path(self):
        package_root = Path(archive_worker.__file__).resolve().parents[2]
        probe = """
import sys
sys.path.insert(0, sys.argv[1])
from romprepper.dependencies import detect_archive_readers
from romprepper.processing.cancellation import Cancellation
_, runtime = detect_archive_readers(Cancellation())
print(runtime.status.name, runtime.version)
"""
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", probe, str(package_root)],
                cwd=cwd, env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
                capture_output=True, text=True, check=True, timeout=10,
            )
        status, version, _ = archive_worker.libarchive_status()
        expected = {"available": "AVAILABLE", "unavailable": "REQUIRED", "incompatible": "INCOMPATIBLE"}
        self.assertEqual(result.stdout.strip(), f"{expected[status]} {version}".strip())

    def test_missing_native_library_leaves_zip_reader_available(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "fixture.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("game.rom", b"fixture")
            with patch.object(archive_worker.C, "CDLL", side_effect=OSError("missing")) as load:
                self.assertEqual(archive_worker.read_archive(archive), [["game.rom", 7, False]])
                load.assert_not_called()
                self.assertEqual(archive_worker.libarchive_status(), ("unavailable", "", "missing"))
                with self.assertRaisesRegex(OSError, "missing"), archive_worker._seven():
                    pass

    def test_missing_symbol_and_version_are_different_states(self):
        with patch.object(archive_worker.C, "CDLL", return_value=object()):
            self.assertEqual(archive_worker.libarchive_status()[0], "incompatible")
        library = Mock(spec=[])
        with patch.object(archive_worker.C, "CDLL", return_value=library), patch.object(archive_worker, "_seven"):
            self.assertEqual(archive_worker.libarchive_status(), ("available", "", ""))


class ReplacementCapabilityTests(unittest.TestCase):
    def test_export_refuses_before_staging_and_can_use_unused_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "report.json"
            target.write_bytes(b"previous")
            link = files.os.link

            def no_links(source, target, **kwargs):
                if source == "probe":
                    raise OSError(errno.EOPNOTSUPP, "no hard links")
                return link(source, target, **kwargs)

            with patch.object(files.os, "link", side_effect=no_links):
                with self.assertRaisesRegex(files.UnsafePath, "Choose an unused filename"):
                    export_result(Result(summary="new"), target, Cancellation(), confirm_replace=lambda _: True)
                self.assertEqual(list(root.iterdir()), [target])
                self.assertEqual(target.read_bytes(), b"previous")
                self.assertTrue(export_result(Result(summary="new"), root / "unused.json", Cancellation()))

    def test_exclusive_rename_refusal_leaves_no_probe_or_staged_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "output"
            target.write_bytes(b"old")
            writer = Mock()
            with files.open_directory(root) as fd, patch.object(
                replacement, "rename_noreplace", side_effect=OSError(errno.EINVAL, "unsupported flags"),
            ):
                with self.assertRaisesRegex(files.UnsafePath, "Protected replacement is unavailable"):
                    files.publish_output(target, files.snapshot(target), files.directory_identity(fd),
                                         Cancellation(), writer, replacement=True)
            writer.assert_not_called()
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(target.read_bytes(), b"old")

    def test_late_hard_link_failure_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "output"
            target.write_bytes(b"old")
            link = files.os.link

            def changed(source, target, **kwargs):
                if target == "staged":
                    raise OSError(errno.EOPNOTSUPP, "capability changed")
                return link(source, target, **kwargs)

            with files.open_directory(root) as fd, patch.object(files.os, "link", side_effect=changed):
                with self.assertRaisesRegex(files.UnsafePath, "Displacement did not complete"):
                    files.publish_output(target, files.snapshot(target), files.directory_identity(fd),
                                         Cancellation(), lambda stream: stream.write(b"new"), replacement=True)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertFalse(list(root.rglob("previous")))
            self.assertFalse(list(root.glob(".romprepper-*.tmp")))

    def test_extract_refusal_precedes_decoding_or_recovery(self):
        from romprepper.processing import extract_files
        from romprepper.systems import ArchiveMethod, GameSystem

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            source.mkdir()
            archive = source / "fixture.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("game.rom", b"new")
            original = archive.read_bytes()
            destination = root / "out" / "games"
            destination.mkdir(parents=True)
            target = destination / "game.rom"
            target.write_bytes(b"old")
            system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                                (".rom",), ArchiveMethod.EXTRACT)
            options = extract_files.ExtractOptions(source, destination.parent, system, replace_existing=True)
            plan = extract_files.prepare_extract(options, Cancellation())
            self.assertEqual(list(destination.iterdir()), [target])
            with patch.object(files.os, "link", side_effect=OSError(errno.EPERM, "unavailable")), patch.object(
                extract_files, "_archive",
            ) as decode:
                with self.assertRaisesRegex(files.UnsafePath, "Choose an unused filename"):
                    extract_files.execute_extract(
                        plan, plan.initial_selection, Cancellation(), lambda _: None,
                        authorization=plan.authorize(replacements=[target]),
                    )
            decode.assert_not_called()
            self.assertEqual(list(destination.iterdir()), [target])
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(archive.read_bytes(), original)
