import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.operation_widgets import ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.operations import State
from romprepper.window import MainWindow

import test_chd_ui
from test_iso import fake_executable, image


class IsoUiTests(unittest.TestCase):
    @patch("romprepper.processing.source_recovery._check_filesystem")
    def test_defaults_narrow_preview_and_checkbox_only_deletion(self, _filesystem):
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or create_application()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cue, binary, _ = image(root / "source")
            with patch.dict(os.environ, {f"XDG_{name.upper()}_HOME": str(root / name)
                                         for name in ("config", "data", "state", "cache")}):
                paths = AppPaths.from_environment()
                settings = SettingsStore(paths.config / "settings.json")
                executable = root / "bchunk fixture"
                settings.preferences.executable_paths["bchunk"] = str(executable)
                window = MainWindow(settings, paths)
                self.addCleanup(dispose_widget, window)
                try:
                    window.resize(759, 924)
                    window.show()
                    window.navigation.setCurrentItem(window.items["iso"])
                    form = window.tools["iso"]
                    wait = lambda predicate: test_chd_ui.ChdUiTests.wait_for(self, app, predicate)
                    self.assertTrue(all(box.isChecked() for box in (form.recursive, form.preserve, form.wav, form.verify)))
                    self.assertTrue(not form.replace.isChecked() and not form.delete_sources.isChecked())
                    self.assertFalse(form.actions[1].isEnabled())
                    form.paths["disc"].set_value(str(cue))
                    form.actions[0].click()
                    wait(lambda: window.operations.state is State.READY)
                    self.assertIn("bchunk", form.footer_status.text())
                    self.assertFalse(form.actions[1].isEnabled())
                    fake_executable(executable)
                    form.delete_sources.setChecked(True)
                    form.actions[0].click()
                    wait(lambda: window.operations.state is State.READY)
                    self.assertEqual(form.model.selected, {0})
                    self.assertEqual(form.model.data(form.model.index(0, 1)), "2")
                    self.assertIn("2 provisionally eligible", form.summary.text())
                    form.table.setCurrentIndex(form.model.index(0, 0))
                    form.detail_toggle.setChecked(True)
                    self.assertIn(".wav", form.details.toPlainText())
                    self.assertIn("Proposed source deletion", form.details.toPlainText())
                    for width, theme in ((759, "Dark"), (1440, "Light"), (759, "System")):
                        window.resize(width, 924)
                        window.theme.set_mode(theme)
                        app.processEvents()
                        self.assertEqual(form.page.horizontalScrollBar().maximum(), 0)
                        self.assertEqual(form.model.selected, {0})
                    form.model.setData(form.model.index(0, 0), Qt.CheckState.Unchecked,
                                       Qt.ItemDataRole.CheckStateRole)
                    self.assertFalse(form.actions[1].isEnabled())
                    form.select.click()
                    form.actions[1].click()
                    wait(lambda: any(dialog.isVisible() for dialog in window.findChildren(ProcessingResultDialog)))
                    self.assertEqual(window.operations.state, State.COMPLETED)
                    self.assertFalse(form.delete_sources.isChecked())
                    self.assertFalse(binary.exists() or cue.exists())
                    for dialog in window.findChildren(ProcessingResultDialog):
                        dialog.close()
                    app.processEvents()
                    self.assertFalse(form.operation.isVisible())
                finally:
                    window.close()
