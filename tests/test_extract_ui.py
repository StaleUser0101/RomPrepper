import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPushButton, QTabWidget

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.operation_widgets import ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.operations import Result, State
from romprepper.window import MainWindow


class ExtractionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or create_application()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {f"XDG_{name.upper()}_HOME": str(self.root / name)
                                     for name in ("config", "data", "state")})
        env.start()
        self.addCleanup(env.stop)
        paths = AppPaths.from_environment()
        self.window = MainWindow(SettingsStore(paths.config / "settings.json"), paths)
        self.addCleanup(dispose_widget, self.window)
        self.addCleanup(self.window.close)
        self.window.setMinimumSize(0, 0)
        self.window.resize(759, 924)
        self.window.show()
        self.manager = self.window.operations
        self.source = self.root / "source"
        self.source.mkdir()
        self.output = self.root / "output"

    def until(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f"Timed out: {self.manager.state}; {self.manager.result}")

    def select(self, key):
        self.window.navigation.setCurrentItem(self.window.items[key])
        self.app.processEvents()
        return self.window.tools[key]

    def test_extract_read_only_preview_resize_and_completion(self):
        tool = self.select("extract")
        tool.system_selector.setCurrentIndex(next(i for i in range(tool.system_selector.count())
                                                  if "Nintendo Entertainment System" in tool.system_selector.itemText(i)))
        plan_dir = self.output / tool.system_definitions[tool.system_selector.currentData()].destination
        tool.paths["source"].set_value(str(self.source))
        tool.paths["destination"].set_value(str(self.output))
        with zipfile.ZipFile(self.source / "fixture.zip", "w") as archive:
            archive.writestr("a/game.nes", b"extract fixture")
            archive.writestr("a/notes.txt", b"excluded")
        tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)
        self.assertIsNone(self.app.activeModalWidget())
        self.assertFalse(self.output.exists())
        self.assertEqual(tool.model.selected, {0})
        index = tool.model.index(0, 0)
        tool.model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        self.assertFalse(tool.actions[1].isEnabled())
        tool.model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        for theme in ("Light", "Dark"):
            self.window.settings.appearance.setCurrentText(theme)
            for width in (759, 1500, 759):
                self.window.resize(width, 924)
                self.app.processEvents()
                self.assertEqual(tool.table.isColumnHidden(2), width == 759)
                self.assertEqual(tool.model.selected, {0})
                self.assertEqual(tool.page.horizontalScrollBar().maximum(), 0)
        tool.actions[1].click()
        self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
        modal = self.app.activeModalWidget()
        self.assertIn("Completed with warnings", modal.windowTitle())
        self.assertEqual((plan_dir / "a/game.nes").read_bytes(), b"extract fixture")
        self.assertFalse((plan_dir / "a/notes.txt").exists())
        self.assertTrue((self.source / "fixture.zip").is_file())
        modal.reject()
        self.app.processEvents()
        self.assertIsNone(self.app.activeModalWidget())
        self.assertFalse(tool.operation.isVisible())

    def test_progress_shows_current_file_counts_elapsed_and_cancel(self):
        tool = self.select("extract")
        tool.system_selector.setCurrentIndex(next(i for i in range(tool.system_selector.count())
                                                  if "Nintendo Entertainment System" in tool.system_selector.itemText(i)))
        tool.paths["source"].set_value(str(self.source))
        tool.paths["destination"].set_value(str(self.output))
        source = self.source / "fixture.nes"
        source.write_bytes(b"disposable")
        tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)

        def wait_for_cancel(plan, index, token, **kwargs):
            deadline = time.monotonic() + 8
            while not token.requested and time.monotonic() < deadline:
                time.sleep(0.01)
            token.check()
            raise AssertionError("Cancellation was not requested")

        with patch("romprepper.processing.extract_files.execute_copy", side_effect=wait_for_cancel):
            tool.actions[1].click()
            try:
                self.until(lambda: tool.operation.current.text() == "Publishing fixture.nes")
                self.assertEqual(tool.operation.progress.value(), 0)
                self.assertIn("0 / 1 files", tool.operation.timing.text())
                for width, height in ((759, 924), (1500, 1100)):
                    self.window.resize(width, height)
                    geometries = {}
                    for key in ("extract", "chd", "iso"):
                        form = self.select(key)
                        operation = form.operation
                        operation.show()
                        activity = next(button for button in operation.findChildren(QPushButton)
                                        if button.text() == "Activity log")
                        try:
                            for show_log in (False, True):
                                activity.setChecked(show_log)
                                self.app.processEvents()
                                form.layout.activate()
                                operation.layout().activate()
                                self.assertTrue(operation.isVisible())
                                self.assertEqual(operation.y() - form.inputs.geometry().bottom() - 1,
                                                 form.layout.spacing())
                                self.assertEqual(form.options.y() - operation.geometry().bottom() - 1,
                                                 form.layout.spacing())
                                self.assertEqual(operation.x(), form.inputs.x())
                                self.assertEqual(operation.width(), form.inputs.width())
                                self.assertEqual(operation.log.isVisible(), show_log)
                                geometry = (operation.size(), operation.progress.geometry(),
                                            operation.cancel.geometry(), operation.log.geometry() if show_log else None)
                                if key == "extract":
                                    geometries[show_log] = geometry
                                else:
                                    self.assertEqual(geometry, geometries[show_log])
                        finally:
                            activity.setChecked(False)
                            if key != "extract":
                                operation.hide()
                    self.select("extract")
                before = tool.operation.timing.text()
                self.until(lambda: tool.operation.timing.text() != before)
            finally:
                tool.operation.cancel.click()
            self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
        self.assertEqual(self.manager.result.state, State.CANCELLED)
        self.assertTrue(tool.operation.isHidden())
        self.assertEqual(source.read_bytes(), b"disposable")
        self.assertFalse(list(self.output.rglob("fixture.nes")))
        self.app.activeModalWidget().reject()

    def test_only_relevant_settings_discard_ready_extraction_plan(self):
        tool = self.select("extract")
        tool.system_selector.setCurrentIndex(next(i for i in range(tool.system_selector.count())
                                                  if "Nintendo Entertainment System" in tool.system_selector.itemText(i)))
        tool.paths["source"].set_value(str(self.source))
        tool.paths["destination"].set_value(str(self.output))
        (self.source / "fixture.nes").write_bytes(b"disposable")
        tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)
        before = self.manager.plan
        self.window.navigation.setCurrentItem(self.window.items["settings"])
        settings = self.window.settings
        settings.startup.setCurrentIndex(settings.startup.findData("m3u"))
        settings.dependencies.fields["bchunk"].set_value(str(self.root / "other utility"))
        self.assertTrue(settings.save())
        self.assertIs(self.manager.plan, before)
        self.assertTrue(tool.actions[1].isEnabled())
        settings.dependencies.fields["sevenzip"].set_value(str(self.root / "changed utility"))
        self.assertTrue(settings.save())
        self.assertIsNone(self.manager.plan)
        self.assertFalse(tool.actions[1].isEnabled())
        self.assertFalse(self.output.exists())

    def test_permanent_deletion_without_confirmation_and_result(self):
        tool = self.select("extract")
        tool.system_selector.setCurrentIndex(next(i for i in range(tool.system_selector.count())
                                                  if "Nintendo Entertainment System" in tool.system_selector.itemText(i)))
        self.assertFalse(tool.delete_sources.isChecked())
        self.assertEqual(" ".join(tool.delete_sources.text().split()),
                         "Permanently delete source archives after successful processing")
        self.assertEqual(tool.option_columns, 2)
        tool.paths["source"].set_value(str(self.source))
        tool.paths["destination"].set_value(str(self.output))
        path = self.source / "source.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("game.nes", b"fixture")
        original_size = path.stat().st_size
        with patch("romprepper.processing.source_recovery._check_filesystem"):
            tool.delete_sources.setChecked(True)
            tool.actions[0].click()
            self.until(lambda: self.manager.state is State.READY)
            tool.details_toggle.setChecked(True)
            self.assertIn(str(path), tool.details.toPlainText())
            unexpected = []

            def reject_unexpected_confirmation():
                dialog = self.app.activeModalWidget()
                if isinstance(dialog, QDialog) and not isinstance(dialog, ProcessingResultDialog):
                    unexpected.append(dialog.windowTitle())
                    dialog.reject()

            QTimer.singleShot(0, reject_unexpected_confirmation)
            tool.actions[1].click()
            self.assertFalse(unexpected)
            self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
        modal = self.app.activeModalWidget()
        self.assertFalse(tool.delete_sources.isChecked())
        self.assertFalse(tool.actions[1].isEnabled())
        self.assertFalse(path.exists())
        self.assertEqual(self.manager.result.deleted_sources, (str(path),))
        self.assertEqual(self.manager.result.deleted_source_bytes, original_size)
        self.assertFalse(self.manager.result.source_recoveries)
        self.assertFalse(list(self.source.glob(".romprepper-source-recovery-*")))
        self.assertIn("Permanently deleted", modal.findChild(QTabWidget).widget(0).toPlainText())
        modal.reject()
        self.app.processEvents()
        self.assertFalse(tool.operation.isVisible())

    def test_deletion_disarms_after_input_change_failure_and_cancellation(self):
        tool = self.select("extract")
        tool.system_selector.setCurrentIndex(next(i for i in range(tool.system_selector.count())
                                                  if "Nintendo Entertainment System" in tool.system_selector.itemText(i)))
        tool.paths["source"].set_value(str(self.source))
        archive = self.source / "original.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("game.nes", b"fixture")
        tool.delete_sources.setChecked(True)
        tool.paths["destination"].set_value(str(self.output))
        self.assertFalse(tool.delete_sources.isChecked())
        for state in (State.FAILED, State.CANCELLED):
            with self.subTest(state=state), patch("romprepper.processing.source_recovery._check_filesystem"):
                tool.delete_sources.setChecked(True)
                tool.actions[0].click()
                self.until(lambda: self.manager.state is State.READY)
                with patch("romprepper.extract_page.execute_extract", return_value=Result(state=state)) as run:
                    tool.actions[1].click()
                    self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
                self.assertTrue(run.call_args.kwargs["source_approval"].originals)
                self.assertFalse(tool.delete_sources.isChecked())
                self.assertFalse(tool.actions[1].isEnabled())
                self.assertTrue(archive.exists())
                self.app.activeModalWidget().reject()
                self.app.processEvents()

    def test_game_list_uses_same_modal_and_report(self):
        tool = self.select("lists")
        (self.source / "one.nes").touch()
        tool.paths["source"].set_value(str(self.source))
        tool.paths["lists"].set_value(str(self.output))
        tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)
        self.assertIsNone(self.app.activeModalWidget())
        tool.actions[1].click()
        self.until(lambda: isinstance(self.app.activeModalWidget(), ProcessingResultDialog))
        modal = self.app.activeModalWidget()
        self.assertEqual(modal.windowTitle(), "Game List Creator — Completed")
        report = self.root / "report.json"
        export, = [button for button in modal.findChildren(QPushButton) if button.text() == "Export report…"]
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")):
            export.click()
        self.assertIn('"state": "Completed"', report.read_text())
        self.window.hide()
        self.app.processEvents()
        self.assertIsNone(self.app.activeModalWidget())
        self.assertFalse(tool.operation.isVisible())
