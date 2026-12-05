import csv
import json
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.diagnostics import configure_logging
from romprepper.operation_widgets import ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.game_lists import FilterMode, REPLACEMENT_NOTICE
from romprepper.processing.operations import State
from romprepper.window import MainWindow


class GameListUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or create_application()

    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        isolated = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
        })
        isolated.start()
        self.addCleanup(isolated.stop)
        self.paths = AppPaths.from_environment()
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "Screen, title.ZIP").touch()
        (self.source / "Another.rom").touch()
        store = SettingsStore(self.paths.config / "settings.json")
        self.window = MainWindow(store, self.paths)
        self.addCleanup(dispose_widget, self.window)
        self.addCleanup(self.window.close)
        self.addCleanup(self._dismiss_result)
        self.window.setMinimumSize(0, 0)
        self.window.resize(759, 924)
        self.window.show()
        self.window.navigation.setCurrentItem(self.window.items["lists"])
        self.app.processEvents()
        self.tool = self.window.tools["lists"]
        self.manager = self.window.operations

    def _dismiss_result(self):
        for dialog in self.window.findChildren(ProcessingResultDialog):
            if dialog.isVisible():
                dialog.reject()
        self.app.processEvents()

    def until(self, test):
        stop = time.monotonic() + 5
        while time.monotonic() < stop:
            self.app.processEvents()
            if test():
                return
            time.sleep(0.01)
        self.fail("Timed out waiting for operation")

    def prepare(self):
        self.tool.paths["source"].set_value(str(self.source))
        self.tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)

    def test_preview_invalidation_then_filtered_creation_and_open(self):
        self.assertEqual(self.tool.paths["lists"].value(), "")
        self.assertFalse(self.tool.actions[0].isEnabled())
        self.assertFalse(self.tool.actions[1].isEnabled())
        self.prepare()
        self.assertTrue(self.tool.actions[1].isEnabled())
        self.assertEqual(self.tool.rows.rowCount(), 2)
        self.assertFalse(self.paths.lists.exists())
        self.tool.filter_mode.setCurrentText(FilterMode.INCLUDE.value)
        self.tool.filters.setText("zip")
        self.tool.extensions.setChecked(False)
        self.assertEqual(self.tool.rows.rowCount(), 0)
        self.assertIsNone(self.manager.plan)
        self.assertFalse(self.tool.actions[1].isEnabled())
        self.tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)
        self.tool.actions[1].click()
        self.until(lambda: self.manager.state is State.COMPLETED)
        path = self.paths.lists / "source.csv"
        with path.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), [["Screen, title"]])
        self.assertIn("Saved 1 verified entries", self.tool.operation.summary.text())
        self.assertTrue(self.tool.operation.export.isEnabled())
        self.assertFalse(self.tool.actions[1].isEnabled())
        with patch("romprepper.tools.QDesktopServices.openUrl", return_value=True) as opener:
            self.tool.open_lists.click()
        self.assertEqual(opener.call_args.args[0].toLocalFile(), str(self.paths.lists))

    def test_results_export_and_diagnostics_without_persistent_history(self):
        logger = logging.getLogger("romprepper")
        saved_handlers = logger.handlers[:]
        saved_level, saved_propagation = logger.level, logger.propagate
        # Keep the existing handlers open while this test uses isolated XDG state.
        for handler in saved_handlers:
            logger.removeHandler(handler)
        try:
            configure_logging(self.paths.state)
            self.prepare()
            self.assertIsNone(self.app.activeModalWidget())
            self.tool.actions[1].click()
            self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
            dialog = self.app.activeModalWidget()
            export = next(button for button in dialog.findChildren(QPushButton)
                          if button.text() == "Export report…")
            report = self.root / "manual-report.json"
            with patch("romprepper.operation_widgets.QFileDialog.getSaveFileName",
                       return_value=(str(report), "JSON reports (*.json)")):
                export.click()
            self.assertEqual(json.loads(report.read_text())["state"], "Completed")
            dialog.reject()
            self.app.processEvents()
            self.assertFalse(self.tool.operation.isVisible())
            diagnostic = self.paths.state / "romprepper.log"
            self.assertIn("Operation Completed", diagnostic.read_text())
            self.assertEqual(set(self.paths.state.iterdir()), {diagnostic})
            self.assertEqual(set(self.paths.data.iterdir()), {self.paths.lists})
            self.assertEqual(set(self.paths.lists.iterdir()), {self.paths.lists / "source.csv"})
        finally:
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
                handler.close()
            for handler in saved_handlers:
                logger.addHandler(handler)
            logger.setLevel(saved_level)
            logger.propagate = saved_propagation

    def test_settings_save_during_processing_keeps_frozen_output_and_updates_next_plan(self):
        from romprepper.processing.game_lists import create_list

        started, release = Event(), Event()
        self.addCleanup(release.set)
        active_options = []

        def delayed(plan, token, report, **kwargs):
            active_options.append(plan.output)
            started.set()
            while not release.wait(0.01):
                token.check()
            return create_list(plan, token, report, **kwargs)

        self.prepare()
        old_output = self.manager.plan.output
        new_lists = self.root / "New lists 雪"
        with patch("romprepper.tools.create_list", side_effect=delayed):
            self.tool.actions[1].click()
            try:
                self.until(started.is_set)
                self.window.navigation.setCurrentItem(self.window.items["settings"])
                settings = self.window.settings
                settings.path_fields["list_directory"].set_value(str(new_lists))
                settings.appearance.setCurrentText("Dark")
                self.assertTrue(settings.save())
                self.assertEqual(self.manager.state, State.RUNNING)
                self.assertFalse(self.tool.actions[1].isEnabled())
            finally:
                release.set()
            self.until(lambda: self.manager.state is State.COMPLETED)
        self._dismiss_result()
        self.assertEqual(active_options, [old_output])
        self.assertTrue(old_output.is_file())
        self.assertFalse(new_lists.exists())
        self.assertEqual(self.tool.paths["lists"].value(), str(new_lists))
        self.prepare()
        self.assertEqual(self.manager.plan.output.parent, new_lists)

    def test_existing_output_is_previewable_and_declining_keeps_it(self):
        self.paths.lists.mkdir(parents=True)
        path = self.paths.lists / "source.csv"
        path.write_bytes(b"user content")
        self.prepare()
        self.assertEqual(self.tool.rows.rowCount(), 2)
        self.assertTrue(self.tool.actions[1].isEnabled())
        self.assertEqual(self.tool.footer_status.text(), REPLACEMENT_NOTICE)
        with patch("romprepper.tools.confirm_output_replacement", return_value=False) as confirm:
            self.tool.actions[1].click()
        self.assertEqual(path, confirm.call_args.args[2])
        self.assertIs(self.manager.state, State.READY)
        self.assertEqual(path.read_bytes(), b"user content")
        self.tool.output_filename.setText("another-list")
        self.tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)
        self.assertTrue(self.tool.actions[1].isEnabled())

    def test_confirmed_replacement_reports_previous_file(self):
        self.paths.lists.mkdir(parents=True)
        path = self.paths.lists / "source.csv"
        path.write_bytes(b"old csv")
        self.prepare()
        with patch("romprepper.tools.confirm_output_replacement", return_value=True) as confirm:
            self.tool.actions[1].click()
        self.until(lambda: self.manager.state is State.COMPLETED)
        confirm.assert_called_once()
        recovered, = self.paths.lists.glob(".romprepper-recovery-*/previous")
        self.assertEqual(recovered.read_bytes(), b"old csv")
        self.assertIn(str(recovered), self.tool.operation.summary.text())
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_shared_cancel_while_busy(self):
        started = Event()

        def slow_preview(_options, token, report):
            started.set()
            while True:
                token.check()
                time.sleep(0.01)

        self.addCleanup(self.manager.shutdown)
        with patch("romprepper.tools.prepare_list", side_effect=slow_preview):
            self.tool.paths["source"].set_value(str(self.source))
            self.tool.actions[0].click()
            self.until(started.is_set)
            self.assertFalse(self.tool.actions[0].isEnabled())
            self.assertFalse(self.tool.inputs.isEnabled())
            self.assertTrue(self.tool.operation.cancel.isEnabled())
            self.tool.operation.cancel.click()
            self.until(lambda: self.manager.state is State.CANCELLED)
        self.assertTrue(self.tool.actions[0].isEnabled())
        self.assertFalse(self.paths.lists.exists())

    def test_large_preview_model_and_narrow_themes(self):
        rows = tuple(f"Game {number:06}.zip" for number in range(100_000))
        self.tool.rows.replace(rows)
        self.assertEqual(self.tool.rows.rowCount(), 100_000)
        end = self.tool.rows.index(99_999)
        self.assertEqual(end.data(Qt.ItemDataRole.DisplayRole), rows[-1])
        self.assertIn(rows[-1], end.data(Qt.ItemDataRole.ToolTipRole))
        for mode in ("Dark", "Light"):
            self.window.settings.appearance.setCurrentText(mode)
            self.app.processEvents()
            self.assertEqual(self.tool.page.horizontalScrollBar().maximum(), 0)
        for key, tool in self.window.tools.items():
            if key != "lists":
                self.assertTrue(all(not action.isEnabled() for action in tool.actions))

    def test_late_cancel_reports_already_published_csv(self):
        from romprepper.processing.game_lists import create_list

        self.prepare()

        def cancel_after_commit(plan, token, report, **kwargs):
            path = create_list(plan, token, report, **kwargs)
            token.cancel()
            return path

        with patch("romprepper.tools.create_list", side_effect=cancel_after_commit):
            self.tool.actions[1].click()
            self.until(lambda: self.manager.state is State.COMPLETED)
        self.assertTrue((self.paths.lists / "source.csv").exists())
        self.assertIn("Saved", self.tool.operation.summary.text())
