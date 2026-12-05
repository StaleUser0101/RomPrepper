import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import disc_ownership
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath, snapshot


class DiscOwnershipTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.child = self.root / "nested"
        self.child.mkdir()
        self.image = self.root / "data.iso"
        self.image.write_bytes(b"test")
        self.token = Cancellation()

    def scan(self):
        return disc_ownership.scan_ownership(self.root, self.token)

    def test_source_boundary(self):
        self.assertEqual(disc_ownership.source_boundary(None, self.child / "disc.cue"), self.child)
        self.assertEqual(disc_ownership.source_boundary(self.root, self.child / "disc.cue"), self.root)
        self.assertEqual(disc_ownership.source_boundary(self.root, None), self.root)
        with self.assertRaises(UnsafePath):
            disc_ownership.source_boundary(self.child, self.image)

    def test_recursive_nonconvertible_descriptor_references_iso(self):
        descriptor = self.child / "audio.cue"
        descriptor.write_text('FILE "../data.iso" WAVE\nTRACK 01 AUDIO\nINDEX 04 00:00:00\n')
        evidence = self.scan()
        self.assertFalse(evidence.issues)
        with self.assertRaisesRegex(UnsafePath, "Shared source reference"):
            evidence.originals(self.root, self.image, ((self.image, snapshot(self.image)),), self.token)

    def test_symbolic_link_and_escaping_reference_refuse(self):
        descriptor = self.child / "escape.cue"
        descriptor.write_text('FILE "../../outside.bin" BINARY\n')
        self.assertIn("escapes", self.scan().issues[0])
        descriptor.unlink()
        (self.root / "alias").symlink_to(self.child, target_is_directory=True)
        self.assertIn("Symbolic link", self.scan().issues[0])

    def test_incomplete_directory_scan_and_late_descriptor(self):
        evidence = self.scan()
        (self.child / "late.cue").write_text('FILE "../data.iso" BINARY\n')
        with self.assertRaisesRegex(UnsafePath, "changed"):
            evidence.revalidate(self.root, self.token, removed=set(), created={})
        actual = disc_ownership.open_directory

        def deny(path):
            if path == self.child:
                raise PermissionError("injected unreadable directory")
            return actual(path)

        with patch.object(disc_ownership, "open_directory", side_effect=deny):
            self.assertIn("unreadable", self.scan().issues[0])

    def test_unknown_directives_do_not_authorize_deletion(self):
        (self.child / "unknown.cue").write_text('INCLUDE weird.cue\n')
        self.assertIn("Unrecognized", self.scan().issues[0])
