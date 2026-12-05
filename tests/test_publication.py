import errno
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from romprepper.processing import files
from romprepper.processing.cancellation import Cancellation, Cancelled
from romprepper.processing.extract_files import ExtractOptions, execute_extract, prepare_extract
from romprepper.processing.game_lists import ListOptions, create_list, prepare_list
from romprepper.processing.game_transfer import TransferOptions, execute_transfer, export_missing, prepare_transfer
from romprepper.processing.operations import Result, State, export_result
from romprepper.systems import ArchiveMethod, GameSystem, export_systems, read_import


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "result"
        self.token = Cancellation()
        with files.open_directory(self.root) as fd:
            self.identity = files.directory_identity(fd)

    def publish(self, *, expected=None, write=None, size=None):
        if write is None:
            write = lambda stream: stream.write(b"complete")
        return files.publish_output(self.output, expected, self.identity, self.token,
                                    write, replacement=expected is not None, expected_size=size)

    def without_links(self, code=errno.EOPNOTSUPP):
        return patch.object(os, "link", side_effect=OSError(code, os.strerror(code)))

    def assert_no_temporary(self):
        self.assertFalse(list(self.root.rglob(".romprepper-*.tmp")))

    def test_exclusive_rename_commits_verified_output_without_link(self):
        for code in (errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS):
            with self.subTest(code=code), self.without_links(code):
                self.publish()
                self.assertEqual(self.output.read_bytes(), b"complete")
                self.output.unlink()
        self.assert_no_temporary()

    def test_exclusive_rename_refuses_existing_at_syscall(self):
        self.output.write_bytes(b"existing")
        with self.assertRaisesRegex(files.UnsafePath, "Destination changed"):
            self.publish()
        self.output.unlink()
        original = files.rename_noreplace

        def contender(*args):
            self.output.write_bytes(b"external")
            original(*args)

        with self.without_links(), patch.object(files, "rename_noreplace", side_effect=contender):
            with self.assertRaises(FileExistsError):
                self.publish()
        self.assertEqual(self.output.read_bytes(), b"external")
        self.assert_no_temporary()

    def test_exclusive_rename_refuses_new_symlink(self):
        source = self.root / "outside"
        source.write_bytes(b"safe")
        original = files.rename_noreplace

        def contender(*args):
            self.output.symlink_to(source)
            original(*args)

        with self.without_links(), patch.object(files, "rename_noreplace", side_effect=contender):
            with self.assertRaises(FileExistsError):
                self.publish()
        self.assertTrue(self.output.is_symlink())
        self.assertEqual(source.read_bytes(), b"safe")
        self.assert_no_temporary()

    def test_only_capability_failure_allows_safe_fallback(self):
        for code in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            with (self.without_links(), patch.object(files, "rename_noreplace", side_effect=OSError(code, "unsupported")),
                  patch.object(os, "rename") as rename, patch.object(os, "replace") as replace):
                with self.assertRaisesRegex(files.UnsafePath, "exclusive rename"):
                    self.publish()
                rename.assert_not_called()
                replace.assert_not_called()
        for code in (errno.EIO, errno.ENOSPC, errno.EROFS, errno.EACCES, errno.EEXIST):
            with self.without_links(code), patch.object(files, "rename_noreplace") as rename:
                with self.assertRaises(OSError) as caught:
                    self.publish()
                self.assertEqual(caught.exception.errno, code)
                rename.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assert_no_temporary()

    def test_sync_failure_before_and_after_commit(self):
        original = os.fsync
        for failed_call in (1, 2):
            calls = 0

            def sync(fd):
                nonlocal calls
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    calls += 1
                    if calls == failed_call:
                        raise OSError(errno.EOPNOTSUPP, "directory sync unsupported")
                original(fd)

            with self.without_links(), patch.object(os, "fsync", side_effect=sync):
                error_type = OSError if failed_call == 1 else files.UnsafePath
                with self.assertRaisesRegex(error_type, "Cannot synchronize" if failed_call == 1 else
                                            "Output was published"):
                    self.publish()
            self.assertEqual(self.output.exists(), failed_call == 2)
        self.assertEqual(self.output.read_bytes(), b"complete")
        self.assert_no_temporary()

    def test_cancellation_before_fallback_and_after_commit(self):
        def cancelled_link(*_, **__):
            self.token.cancel()
            raise OSError(errno.EOPNOTSUPP, "link unsupported")

        with patch.object(os, "link", side_effect=cancelled_link):
            with self.assertRaises(Cancelled):
                self.publish()
        self.assertFalse(self.output.exists())
        self.token = Cancellation()
        original = files.rename_noreplace

        def committed(*args):
            original(*args)
            self.token.cancel()

        with self.without_links(), patch.object(files, "rename_noreplace", side_effect=committed):
            self.publish()
        self.assertEqual(self.output.read_bytes(), b"complete")
        self.assert_no_temporary()

    def test_fat_filename_and_size_validation(self):
        writer = Mock()
        for filesystem in (files.MSDOS_SUPER_MAGIC, files.EXFAT_SUPER_MAGIC):
            with patch.object(files, "_filesystem_type", return_value=filesystem):
                for name in ("a?.rom", "CON.txt", "COM².rom", "name. ", "bad\\name", "name\x01"):
                    with self.subTest(name=name), self.assertRaisesRegex(files.UnsafePath, "incompatible"):
                        self.output = self.root / name
                        self.publish(write=writer)
                self.output = self.root / "valid name.rom"
                self.publish()
                self.output.unlink()
        with patch.object(files, "_filesystem_type", return_value=files.MSDOS_SUPER_MAGIC):
            with self.assertRaisesRegex(files.UnsafePath, "4 GiB"):
                self.publish(write=writer, size=1 << 32)
            with self.assertRaisesRegex(files.UnsafePath, "incompatible"):
                files.create_destination_directory(self.root, self.root / "NUL" / "games", self.token)
            self.assertFalse((self.root / "NUL").exists())
            self.publish(size=(1 << 32) - 1)
        writer.assert_not_called()
        self.assert_no_temporary()

    def test_mount_ownership_and_writable_staging_are_rejected(self):
        original = os.open

        def unsafe_mode(path, flags, mode=0o777, *, dir_fd=None):
            descriptor = original(path, flags, mode, dir_fd=dir_fd)
            if str(path).endswith(".tmp"):
                os.fchmod(descriptor, 0o622)
            return descriptor

        writer = Mock()
        with patch.object(os, "open", side_effect=unsafe_mode):
            with self.assertRaisesRegex(files.UnsafePath, "other writers"):
                self.publish(write=writer)
        writer.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assert_no_temporary()

    def test_confirmed_replacement_without_links_retains_existing_output(self):
        self.output.write_bytes(b"original")
        with self.without_links():
            with self.assertRaisesRegex(files.UnsafePath, "Protected replacement is unavailable"):
                self.publish(expected=files.snapshot(self.output))
        self.assertEqual(self.output.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob(".romprepper-recovery-*")))
        self.assert_no_temporary()

    def test_processing_tools_and_exports_through_exclusive_rename(self):
        source, destination = self.root / "source", self.root / "dest"
        source.mkdir()
        game = source / "game.rom"
        game.write_bytes(b"original game")
        system = GameSystem("12345678-1234-4234-8234-123456789abc", "Games", "games",
                            (".rom",), ArchiveMethod.EXTRACT)
        with self.without_links():
            csv = self.root / "games.csv"
            plan = prepare_list(ListOptions(source, self.root, csv.name), self.token)
            create_list(plan, self.token)
            self.assertEqual(csv.read_bytes(), b"\xef\xbb\xbfgame.rom\r\n")
            plan = prepare_transfer(TransferOptions(csv, source, destination), self.token)
            result = execute_transfer(plan, plan.initial_selection, self.token, lambda _: None)
            self.assertEqual(result.state, State.COMPLETED, result.errors)
            self.assertEqual((destination / game.name).read_bytes(), game.read_bytes())
            self.assertIn("verified", result.summary)
            self.assertTrue(export_missing(plan, self.root / "missing.csv", self.token,
                                           confirm_replace=lambda _: False, on_recovery=lambda _: None))

            archive = source / "test.zip"
            with zipfile.ZipFile(archive, "w") as stream:
                stream.writestr("inside.rom", b"archive data")
            plan = prepare_extract(ExtractOptions(source, destination, system), self.token)
            result = execute_extract(plan, plan.initial_selection, self.token, lambda _: None)
            self.assertEqual(result.state, State.COMPLETED, result.errors)
            self.assertEqual((destination / "games/inside.rom").read_bytes(), b"archive data")
            self.assertEqual(game.read_bytes(), b"original game")
            self.assertTrue(archive.exists())

            self.assertTrue(export_result(Result(summary="complete"), self.root / "report.json", self.token))
            self.assertEqual(json.loads((self.root / "report.json").read_bytes())["summary"], "complete")
            self.assertTrue(export_systems((system,), self.root / "systems.json", confirm_replace=lambda _: False))
            self.assertEqual(read_import(self.root / "systems.json").require_valid(), (system,))
        self.assert_no_temporary()
