import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from romprepper.dependencies import Availability, detect_archive_readers
from romprepper.processing import archive_worker
from romprepper.processing.cancellation import Cancellation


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
