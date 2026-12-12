import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.operation_widgets import ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.operations import State
from romprepper.window import MainWindow

from test_chd import FAKE, fixture_iso


class ChdUiTests(unittest.TestCase):
    def test_preview_resize_and_simulated_completion(self):
        app = QApplication.instance() or create_application()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, {f"XDG_{name.upper()}_HOME": str(root / name)
                                         for name in ("config", "data", "state", "cache")}):
                paths = AppPaths.from_environment()
                store = SettingsStore(paths.config / "settings.json")
                executable = root / "chdman fixture"
                executable.write_text(f"#!{sys.executable}\n" + FAKE)
                executable.chmod(0o700)
                store.preferences.executable_paths["chdman"] = str(executable)
                (root / "game.bin").write_bytes(b"a" * 2352 * 24)
                descriptor = root / "game.cue"
                descriptor.write_text('FILE "game.bin" BINARY\nTRACK 01 MODE1/2352\nINDEX 01 00:00:00\n')
                window = MainWindow(store, paths)
                self.addCleanup(dispose_widget, window)
                try:
                    window.resize(759, 924)
                    window.show()
                    window.navigation.setCurrentItem(window.items["chd"])
                    app.processEvents()
                    tool = window.tools["chd"]
                    self.assertTrue(tool.recursive.isChecked())
                    self.assertTrue(tool.verify.isChecked())
                    self.assertFalse(tool.replace.isChecked())
                    self.assertFalse(tool.delete_sources.isChecked())
                    self.assertTrue(tool.delete_sources.isEnabled())
                    self.assertFalse(tool.operation.isVisible())
                    self.assertFalse(tool.actions[1].isEnabled())
                    tool.paths["disc"].set_value(str(descriptor))
                    self.assertFalse(tool.recursive.isEnabled())
                    original_cue = descriptor.read_text()
                    descriptor.write_text(original_cue.replace("MODE1/2352", "AUDIO\nFLAGS PRE"))
                    tool.delete_sources.setChecked(True)
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertIn("Clear source deletion", tool.summary.text())
                    tool.clear.click()
                    self.assertNotIn("Clear source deletion", tool.summary.text())
                    tool.delete_sources.setChecked(False)
                    descriptor.write_text(original_cue)
                    tool.actions[0].click()
                    self.wait_for(app, lambda: window.operations.state is State.READY)
                    self.assertEqual(tool.model.rowCount(), 1)
                    self.assertEqual(tool.model.selected, {0})
                    for width, theme in ((759, "Dark"), (1440, "Light"), (759, "System")):
                        window.resize(width, 924)
                        window.theme.set_mode(theme)
                        app.processEvents()
                        self.assertGreater(tool.table.viewport().width(), 150)
                        self.assertEqual(tool.page.horizontalScrollBar().maximum(), 0)
                        self.assertEqual(tool.model.selected, {0})
                        self.assertTrue(tool.actions[1].isVisible())
                    tool.model.setData(tool.model.index(0, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
                    self.assertFalse(tool.actions[1].isEnabled())
                    tool.select.click()
                    tool.actions[1].click()
                    self.wait_for(app, lambda: any(dialog.isVisible() for dialog in
                                                   window.findChildren(ProcessingResultDialog)))
                    dialogs = [dialog for dialog in window.findChildren(ProcessingResultDialog) if dialog.isVisible()]
                    self.assertEqual(len(dialogs), 1)
                    self.assertEqual(window.operations.state, State.COMPLETED)
                    self.assertTrue((root / "game.chd").exists())
                    self.assertTrue(descriptor.exists())
                    dialogs[0].close()
                    app.processEvents()
                    self.assertFalse(tool.operation.isVisible())

                    image = fixture_iso(root / "verified.iso")
                    tool.paths["disc"].set_value(str(image))
                    tool.media.setCurrentText("DVD")
                    tool.delete_sources.setChecked(True)
                    with patch("romprepper.processing.source_recovery._check_filesystem"):
                        tool.actions[0].click()
                        self.wait_for(app, lambda: window.operations.state is State.READY)
                        self.assertEqual(tool.plan.deletion_approval({0}).originals[0].path, image)
                        unexpected = []

                        def reject_unexpected_confirmation():
                            active = app.activeModalWidget()
                            if isinstance(active, QDialog) and not isinstance(active, ProcessingResultDialog):
                                unexpected.append(active.windowTitle())
                                active.reject()

                        QTimer.singleShot(0, reject_unexpected_confirmation)
                        tool.actions[1].click()
                        self.assertFalse(unexpected)
                        self.wait_for(app, lambda: isinstance(app.activeModalWidget(), ProcessingResultDialog))
                    self.assertFalse(tool.delete_sources.isChecked())
                    self.assertFalse(tool.actions[1].isEnabled())
                    self.assertEqual(window.operations.result.deleted_sources, (str(image),))
                    self.assertFalse(image.exists())
                    self.assertTrue(image.with_suffix(".chd").is_file())
                    self.assertTrue(descriptor.exists())
                    app.activeModalWidget().reject()
                    app.processEvents()
                finally:
                    window.close()

    def wait_for(self, app, predicate):
        until = time.monotonic() + 10
        while time.monotonic() < until:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Timed out waiting for CHD operation")
