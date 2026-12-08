import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.operation_widgets import ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.operations import State
from romprepper.window import MainWindow

from test_playlists import HEADER


class M3uUiTests(unittest.TestCase):
    def wait_for(self, app, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail("The playlist workspace did not reach the expected state")

    def test_batch_preview_replacement_confirmation_and_repeat(self):
        app = QApplication.instance() or create_application()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            system = root / "System"
            folder = system / "雪 Game (USA)"
            folder.mkdir(parents=True)
            names = [f"雪 Game (USA) (Disc {number}).chd" for number in (1, 2)]
            for name in reversed(names):
                (folder / name).write_bytes(HEADER)
            old = folder / "雪 Game (USA).m3u"
            old.write_text("previous")
            with patch.dict(os.environ, {f"XDG_{key}_HOME": str(root / key.lower())
                                         for key in ("CONFIG", "DATA", "STATE", "CACHE")}):
                paths = AppPaths.from_environment()
                window = MainWindow(SettingsStore(paths.config / "settings.json"), paths)
                self.addCleanup(dispose_widget, window)
                window.resize(759, 924)
                window.show()
                try:
                    window.navigation.setCurrentItem(window.items["m3u"])
                    tool = window.tools["m3u"]
                    self.assertFalse(tool.actions[1].isEnabled())
                    tool.paths["source"].set_value(str(system))
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertIn("\n".join(names) + "\n", tool.contents.toPlainText())
                    self.assertIn("Replace playlist", tool.table.item(0, 2).text())
                    self.assertEqual(tool.page.horizontalScrollBar().maximum(), 0)
                    with patch("romprepper.m3u_page._confirm_replacements", return_value=False) as confirm:
                        tool.actions[1].click()
                        confirm.assert_called_once_with(tool.page, (old,))
                    self.assertEqual(old.read_text(), "previous")
                    with patch("romprepper.m3u_page._confirm_replacements", return_value=True):
                        tool.actions[1].click()
                    self.wait_for(app, lambda: isinstance(app.activeModalWidget(), ProcessingResultDialog))
                    destination = system / "雪 Game (USA).m3u" / "雪 Game (USA).m3u"
                    self.assertEqual(destination.read_text(), "\n".join(names) + "\n")
                    self.assertFalse(folder.exists())
                    previous = Path(window.operations.result.recoveries[0])
                    self.assertEqual(previous.read_text(), "previous")
                    app.activeModalWidget().reject()
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertFalse(tool.actions[1].isEnabled())
                    self.assertEqual(tool.table.item(0, 2).text(), "Already organized")
                finally:
                    window.close()
