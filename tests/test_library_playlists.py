import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from romprepper.processing import library_playlists as engine
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.files import UnsafePath
from romprepper.processing.operations import State
from test_playlists import HEADER


class LibraryPlaylistTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.token = Cancellation()

    def game(self, title, numbers=(1, 2), *, nested=False):
        root = self.root / title
        root.mkdir()
        for number in numbers:
            if nested:
                directory = root / f"Disk {number}"
                directory.mkdir()
                path = directory / "image.chd"
            else:
                path = root / f"{title} (Disc {number}).chd"
            path.write_bytes(HEADER)
        return root

    def plan(self, root=None):
        return engine.prepare_library_playlists(root or self.root, self.token)

    def execute(self, plan, authorization=None):
        return engine.execute_library_playlists(plan, self.token, lambda _: None, authorization=authorization)

    def test_batch_nested_relative_numeric_order_and_repeat(self):
        title = "雪 Game (USA) (Rev 2)"
        game = self.game(title, tuple(reversed(range(1, 11))), nested=True)
        incomplete = self.game("Incomplete", (1, 3))
        duplicate = self.game("Duplicate")
        (duplicate / "Duplicate (Disk 01).chd").write_bytes(HEADER)
        plan = self.plan()
        self.assertEqual(len(plan.ready), 1)
        self.assertFalse((game / f"{title}.m3u").exists())
        result = self.execute(plan)
        self.assertEqual(result.state, State.WARNINGS, result.errors)
        target = game.with_name(f"{title}.m3u")
        self.assertEqual(Path(result.completed[0]).read_text().splitlines(),
                         [f"Disk {n}/image.chd" for n in range(1, 11)])
        self.assertFalse(game.exists())
        self.assertTrue(incomplete.is_dir() and duplicate.is_dir())
        self.assertTrue(all(path.read_bytes() == HEADER for path in target.rglob("*.chd")))
        repeat = self.plan()
        self.assertFalse(repeat.ready)
        self.assertIn("Already organized", {item.issue for item in repeat.games})

    def test_destination_conflict_and_failed_rename_leave_bytes_in_place(self):
        game = self.game("Game")
        protected = game.with_suffix(".M3U")
        protected.mkdir()
        (protected / "keep").write_text("existing")
        self.assertFalse(self.plan(game).ready)
        self.assertEqual((protected / "keep").read_text(), "existing")
        (protected / "keep").unlink()
        protected.rmdir()
        plan = self.plan(game)
        with patch.object(engine, "rename_noreplace", side_effect=OSError(errno.EIO, "fixture error")):
            failed = self.execute(plan)
        self.assertEqual(failed.state, State.FAILED)
        self.assertTrue((game / "Game.m3u").is_file())
        self.assertEqual(len(tuple(game.glob("*.chd"))), 2)
        retry = self.plan(game)
        self.assertTrue(retry.ready[0].matching)
        self.assertFalse(retry.replacements)
        self.assertEqual(self.execute(retry).state, State.COMPLETED)

    def test_external_descriptor_in_system_blocks_folder_rename(self):
        game = self.game("Game")
        (game / "track.bin").write_bytes(bytes(2048))
        external = self.root / "Reference.cue"
        external.write_text('FILE "Game/track.bin" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\n')
        plan = self.plan()
        self.assertFalse(plan.ready)
        self.assertIn("External descriptor", plan.games[0].issue)
        self.assertTrue(game.is_dir() and external.is_file())

    def test_destination_created_at_rename_is_preserved(self):
        game = self.game("Game")
        plan = self.plan(game)
        move = engine.rename_noreplace
        destination = game.with_suffix(".m3u")

        def competing_folder(*args):
            destination.mkdir()
            (destination / "other").write_text("existing")
            return move(*args)

        with patch.object(engine, "rename_noreplace", side_effect=competing_folder):
            result = self.execute(plan)
        self.assertEqual(result.state, State.FAILED)
        self.assertEqual((destination / "other").read_text(), "existing")
        self.assertTrue((game / "Game.m3u").is_file())

    def test_stale_and_protected_playlist_require_fresh_exact_authorization(self):
        game = self.game("Game")
        output = game / "Game.m3u"
        output.write_text("previous")
        plan = self.plan(game)
        with self.assertRaisesRegex(UnsafePath, "Confirm exact"):
            self.execute(plan)
        approval = plan.authorize(replacements=plan.replacements)
        (game / "Game (Disc 2).chd").write_bytes(b"changed")
        failed = self.execute(plan, approval)
        self.assertEqual(failed.state, State.FAILED)
        self.assertEqual(output.read_text(), "previous")
        (game / "Game (Disc 2).chd").write_bytes(HEADER)
        fresh = self.plan(game)
        result = self.execute(fresh, fresh.authorize(replacements=fresh.replacements))
        self.assertEqual(result.state, State.COMPLETED, result.errors)
        self.assertEqual(Path(result.recoveries[0]).read_text(), "previous")

    def test_cancellation_after_publication_keeps_game_and_playlist(self):
        game = self.game("Game")
        plan = self.plan(game)
        publish = engine.create_playlist

        def stop(*args, **kwargs):
            result = publish(*args, **kwargs)
            self.token.cancel()
            return result

        with patch.object(engine, "create_playlist", side_effect=stop):
            result = self.execute(plan)
        self.assertEqual(result.state, State.CANCELLED)
        self.assertTrue((game / "Game.m3u").is_file())
        self.assertFalse(game.with_suffix(".m3u").exists())
        self.assertEqual(len(tuple(game.glob("*.chd"))), 2)
