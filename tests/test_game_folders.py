import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath
from romprepper.processing.game_lists import ListOptions, prepare_list
from romprepper.processing.game_transfer import TransferOptions, execute_transfer, prepare_transfer
from romprepper.processing.operations import State


class GameFolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source = root / "source"
        self.output = root / "output"
        self.csv = root / "games.csv"
        self.game = self.source / "Title (USA).m3u"
        (self.game / "empty").mkdir(parents=True)
        (self.game / "discs").mkdir()
        self.playlist = self.game / self.game.name
        self.playlist.write_text("#EXTM3U\ndiscs/disc 1.chd\ndiscs/disc 2.chd\n")
        chd = b"MComprHD" + (124).to_bytes(4, "big") + (5).to_bytes(4, "big") + bytes(128)
        (self.game / "discs/disc 1.chd").write_bytes(chd)
        (self.game / "discs/disc 2.chd").write_bytes(chd + b"two")
        (self.game / "art.png").write_bytes(b"fixture")
        with self.csv.open("w", newline="") as stream:
            csv.writer(stream).writerow((self.game.name,))
        self.token = Cancellation()

    def plan(self, **kwargs):
        return prepare_transfer(TransferOptions(self.csv, self.source, self.output, recursive=False, **kwargs),
                                self.token)

    def execute(self, plan, report=lambda _: None):
        return execute_transfer(plan, plan.initial_selection, self.token, report)

    def test_lists_preserve_complete_folder_names_and_flag_invalid_games(self):
        bad = self.source / "Broken.m3u"
        bad.mkdir()
        (bad / bad.name).write_text("../escape.chd\n")
        (bad / "hidden.bin").touch()
        for recursive in (False, True):
            plan = prepare_list(ListOptions(self.source, self.output, recursive=recursive,
                                            include_extensions=False), self.token)
            self.assertEqual(plan.rows, (self.game.name,))
            self.assertIn("Invalid game folder", plan.warnings[0])
        root_plan = prepare_list(ListOptions(self.game, self.output), self.token)
        self.assertEqual(root_plan.rows, (self.game.name,))

    def test_complete_transfer_is_one_verified_game_even_when_optional_verification_is_off(self):
        (self.source / (self.game.name + ".zip")).touch()
        plan = self.plan(verify=False)
        self.assertEqual(len(plan.initial_selection), 1)
        result = self.execute(plan)
        copied = self.output / self.game.name
        self.assertEqual(result.completed, (str(copied),))
        self.assertIn("1 verified", result.summary)
        for member in self.game.rglob("*"):
            target = copied / member.relative_to(self.game)
            if member.is_dir():
                self.assertTrue(target.is_dir())
            else:
                self.assertEqual(target.read_bytes(), member.read_bytes())

    def test_existing_folder_and_symbolic_links_are_refused(self):
        destination = self.output / self.game.name
        destination.mkdir(parents=True)
        sentinel = destination / "keep"
        sentinel.write_bytes(b"original")
        self.assertFalse(self.plan(replace_existing=True).initial_selection)
        self.assertEqual(sentinel.read_bytes(), b"original")
        (self.game / "symbolic").symlink_to(sentinel)
        row, = self.plan().candidates
        self.assertIn("symbolic links", row.entry.issue)

    def test_changed_membership_cancel_and_publish_failure_keep_sources(self):
        plan = self.plan()
        extra = self.game / "late"
        extra.touch()
        with self.assertRaisesRegex(UnsafePath, "stale"):
            self.execute(plan)
        extra.unlink()
        plan = self.plan()
        with patch("romprepper.processing.game_transfer.rename_noreplace",
                   side_effect=OSError("publication unavailable")):
            self.assertEqual(self.execute(plan).state, State.FAILED)
        self.assertEqual(list(self.output.iterdir()), [])
        result = self.execute(self.plan(), lambda p: self.token.cancel() if p.bytes else None)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertTrue(self.playlist.is_file())
