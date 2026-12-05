import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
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

    def test_order_controls_exact_preview_and_replacement(self):
        app = QApplication.instance() or create_application()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "雪 Game.m3u"
            folder.mkdir()
            names = [f"雪 Game (Disc {number}).chd" for number in (1, 2, 10)]
            for name in names:
                (folder / name).write_bytes(HEADER)
            with patch.dict(os.environ, {f"XDG_{key}_HOME": str(root / key.lower())
                                         for key in ("CONFIG", "DATA", "STATE", "CACHE")}):
                paths = AppPaths.from_environment()
                store = SettingsStore(paths.config / "settings.json")
                store.preferences.executable_paths["chdman"] = "/missing/chdman"
                store.preferences.executable_paths["bchunk"] = "/missing/bchunk"
                window = MainWindow(store, paths)
                self.addCleanup(dispose_widget, window)
                window.resize(759, 924)
                window.show()
                try:
                    window.navigation.setCurrentItem(window.items["m3u"])
                    tool = window.tools["m3u"]
                    self.assertFalse(tool.actions[1].isEnabled())
                    tool.paths["source"].set_value(str(folder))
                    self.assertEqual(tool.output_filename.placeholderText(), "雪 Game.m3u")
                    tool.output_filename.setText("Custom playlist")
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertEqual(tool.contents.toPlainText(), "\n".join(names) + "\n")
                    self.assertIn("absent", tool.warning.text())
                    tool.table.setCurrentCell(1, 0)
                    tool.table.setFocus()
                    QTest.keyClick(tool.table, Qt.Key.Key_Space)
                    self.assertNotIn(names[1], tool.contents.toPlainText())
                    tool.table.setCurrentCell(2, 0)
                    QTest.keyClick(tool.table, Qt.Key.Key_Space)
                    tool.auto.click()
                    tool.table.setCurrentCell(1, 0)
                    tool.up.click()
                    manual = "\n".join([names[1], names[0], names[2]]) + "\n"
                    self.assertEqual(tool.contents.toPlainText(), manual)
                    tool.down.click()
                    self.assertEqual(tool.contents.toPlainText(), "\n".join(names) + "\n")
                    tool.up.click()
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertEqual(tool.contents.toPlainText(), manual)
                    for width, theme in ((759, "Dark"), (1440, "Light"), (759, "System")):
                        window.resize(width, 924)
                        window.theme.set_mode(theme)
                        app.processEvents()
                        self.assertEqual(tool.page.horizontalScrollBar().maximum(), 0)
                        self.assertGreater(tool.table.columnWidth(2), 100)
                        self.assertTrue(tool.actions[1].isEnabled())

                    tool.actions[1].click()
                    self.wait_for(app, lambda: isinstance(app.activeModalWidget(), ProcessingResultDialog))
                    output = folder / "Custom playlist.m3u"
                    self.assertEqual(output.read_text(), manual)
                    app.activeModalWidget().reject()
                    app.processEvents()
                    self.assertFalse(tool.operation.isVisible())
                    self.assertFalse(tool.actions[1].isEnabled())

                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertIn("protected", tool.warning.text())
                    tool.auto.click()
                    with patch("romprepper.m3u_page.confirm_output_replacement", return_value=False) as confirm:
                        tool.actions[1].click()
                        confirm.assert_called_once_with(tool.page, "playlist", output)
                    self.assertEqual(output.read_text(), manual)
                    with patch("romprepper.m3u_page.confirm_output_replacement", return_value=True):
                        tool.actions[1].click()
                    self.wait_for(app, lambda: isinstance(app.activeModalWidget(), ProcessingResultDialog))
                    previous = Path(window.operations.result.recoveries[0])
                    self.assertEqual(previous.read_text(), manual)
                    self.assertEqual(output.read_text(), "\n".join(names) + "\n")
                    app.activeModalWidget().reject()
                    tool.output_filename.setText("Other")
                    self.assertFalse(tool.actions[1].isEnabled())
                    self.assertEqual(tool.contents.toPlainText(), "")
                finally:
                    window.close()
