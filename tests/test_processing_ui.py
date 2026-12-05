import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QThread, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPlainTextEdit, QScrollArea, QTabWidget, QWidget

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.dependencies import Availability
from romprepper.diagnostics import configure_logging
from romprepper.operation_widgets import OperationPanel, ProcessingResultDialog
from romprepper.platform import AppPaths
from romprepper.processing.cancellation import Cancellation
from romprepper.processing.operations import OperationManager, Progress, Result, State, export_result
from romprepper.processing.plans import preview
from romprepper.window import MainWindow


class ProcessingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        isolation = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
        })
        isolation.start()
        self.addCleanup(isolation.stop)

    def until(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Timed out waiting for Qt event")

    def prepare(self, manager):
        manager.prepare(lambda token, _report: preview([], None, token))
        self.until(lambda: manager.state is State.READY)

    def test_single_worker_and_gui_thread_delivery(self):
        manager = OperationManager()
        release = Event()
        self.addCleanup(manager.shutdown)
        self.addCleanup(release.set)
        states = []
        updates = []
        manager.state_changed.connect(states.append)
        manager.progress_changed.connect(lambda progress: updates.append((progress, QThread.currentThread())))
        self.prepare(manager)

        def worker(_plan, token, report):
            report(Progress("Fixture", 1, 2))
            while not release.wait(0.01):
                token.check()
            return Result(completed=("Fixture",), warnings=("Sample warning",))

        manager.execute(worker)
        with self.assertRaises(RuntimeError):
            manager.execute(worker)
        with self.assertRaises(RuntimeError):
            manager.prepare(lambda *_: None)
        self.until(lambda: bool(updates))
        self.assertEqual(updates[0][0].fraction, 0.5)
        self.assertEqual(updates[0][1], self.app.thread())
        release.set()
        self.until(lambda: manager.state is State.WARNINGS)
        self.assertEqual(states, [State.PLANNING, State.READY, State.RUNNING, State.WARNINGS])
        self.assertEqual(manager.result.completed, ("Fixture",))

    def test_worker_failure_then_restart_and_shutdown(self):
        manager = OperationManager()
        self.addCleanup(manager.shutdown)
        self.prepare(manager)

        def failure(*_):
            raise RuntimeError("synthetic worker error")

        with self.assertLogs("romprepper.operations", "ERROR"):
            manager.execute(failure)
            self.until(lambda: manager.state is State.FAILED)
        self.assertEqual(manager.result.errors, ("Unexpected worker error",))
        self.prepare(manager)
        closed = Event()

        def wait(_plan, token, _report):
            try:
                while True:
                    token.check()
                    time.sleep(0.01)
            finally:
                closed.set()

        manager.execute(wait)
        manager.shutdown()
        self.until(lambda: manager.state is State.CANCELLED)
        self.assertTrue(closed.is_set())
        with self.assertRaises(RuntimeError):
            manager.prepare(lambda *_: None)

    def test_progress_panel_indeterminate_determinate_and_cancel(self):
        manager = OperationManager()
        self.addCleanup(manager.shutdown)
        panel = OperationPanel(manager)
        self.addCleanup(dispose_widget, panel)
        panel.show()
        self.addCleanup(panel.close)
        gate = Event()
        self.addCleanup(gate.set)
        self.prepare(manager)

        def worker(_plan, token, report):
            report(Progress("Inspecting fixture"))
            while not gate.wait(0.01):
                token.check()
            time.sleep(0.06)
            report(Progress("Reading fixture", bytes=4, total_bytes=10))
            while True:
                token.check()
                time.sleep(0.01)

        manager.execute(worker)
        self.until(lambda: panel.current.text() == "Inspecting fixture")
        self.assertEqual(panel.progress.maximum(), 0)
        self.assertTrue(panel.cancel.isEnabled())
        gate.set()
        self.until(lambda: panel.progress.value() == 40)
        panel.cancel.click()
        manager.cancel()
        self.until(lambda: manager.state is State.CANCELLED and panel.export.isEnabled())
        self.assertFalse(panel.cancel.isEnabled())
        self.assertIn("Reading fixture", panel.log.toPlainText())

    def test_long_result_summary_stays_readable_and_keyboard_dismissible(self):
        parent = QWidget()
        self.addCleanup(dispose_widget, parent)
        parent.show()
        summary = "Failed path /雪-" + "x" * 200 + "<literal>&.chd"
        dialog = ProcessingResultDialog(parent, Result(summary=summary, state=State.FAILED), "",
                                        action="Convert to CHD")
        dialog.open()
        self.app.processEvents()
        self.assertLessEqual(dialog.width(), parent.screen().availableGeometry().width())
        view = next(view for view in dialog.findChildren(QPlainTextEdit)
                    if view.accessibleName() == "Operation summary")
        self.assertEqual(view.toPlainText(), summary)
        self.assertTrue(view.tabChangesFocus())
        self.assertTrue(QAccessible.queryAccessibleInterface(view).state().readOnly)
        buttons = dialog.findChild(QDialogButtonBox)
        details = dialog.findChild(QTabWidget)
        self.assertFalse(details.geometry().intersects(buttons.geometry()))
        self.assertTrue(dialog.rect().contains(buttons.geometry()))
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        self.assertEqual(QAccessible.queryAccessibleInterface(close).role(), QAccessible.Role.Button)
        self.assertIs(dialog.focusWidget(), close)
        QTest.keyClick(close, Qt.Key.Key_Escape)
        self.assertIsNone(self.app.activeModalWidget())

    def test_report_needs_replace_confirmation(self):
        path = self.root / "report.json"
        self.assertTrue(export_result(Result(completed=("example",)), path, Cancellation()))
        self.assertEqual(json.loads(path.read_bytes())["completed"], ["example"])
        self.assertFalse(export_result(Result(), path, Cancellation()))
        self.assertTrue(export_result(Result(), path, Cancellation(), confirm_replace=lambda p: p == path))
        self.assertEqual(json.loads(path.read_bytes())["completed"], [])

    def test_dependencies_page_status_recheck_and_persistence(self):
        paths = AppPaths.from_environment()
        path = paths.config / "settings.json"
        window = MainWindow(SettingsStore(path), paths)
        self.addCleanup(dispose_widget, window)
        self.addCleanup(window.close)
        window.setMinimumSize(0, 0)
        window.resize(759, 924)
        window.show()
        self.app.processEvents()
        window.navigation.setCurrentItem(window.items["settings"])
        window.settings.sections.setCurrentRow(4)
        page = window.settings.dependencies
        self.until(lambda: page.recheck.isEnabled() and bool(page.results))
        self.assertEqual(set(page.results), {"zip", "libarchive", "sevenzip", "chdman", "bchunk"})
        self.assertIs(page.results["zip"].status, Availability.BUILTIN)
        self.assertEqual(set(page.fields), {"sevenzip", "chdman", "bchunk"})
        executable = self.root / "test bchunk"
        executable.write_text(f"#!{sys.executable}\n"
                              "print('bchunk 1.2.2')\n"
                              "print('Usage: bchunk [-w] <image.bin> <image.cue> <basename>')\n")
        executable.chmod(0o700)
        page.fields["bchunk"].set_value(str(executable))
        page.recheck.click()
        self.until(lambda: page.recheck.isEnabled())
        self.assertIs(page.results["bchunk"].status, Availability.AVAILABLE)
        self.assertEqual(page.results["bchunk"].version, "1.2.2")
        self.assertTrue(window.settings.save())
        self.assertEqual(SettingsStore(path).preferences.executable_paths, {"bchunk": str(executable)})
        for mode in ("Light", "Dark"):
            window.settings.appearance.setCurrentText(mode)
            self.app.processEvents()
            self.assertEqual(window.settings.findChild(QScrollArea).horizontalScrollBar().maximum(), 0)
        page.fields["bchunk"].set_value(str(self.root / "bad"))
        page.recheck.click()
        self.until(lambda: page.recheck.isEnabled())
        self.assertIs(page.results["bchunk"].status, Availability.INVALID)
        page.load_paths({"bchunk": str(executable)})
        window.close()

    def test_window_waits_for_active_worker_before_close(self):
        paths = AppPaths.from_environment()
        window = MainWindow(SettingsStore(paths.config / "settings.json"), paths)
        self.addCleanup(dispose_widget, window)
        self.addCleanup(window.shutdown_workers)
        window.show()
        self.prepare(window.operations)

        def worker(_plan, token, _report):
            while True:
                token.check()
                time.sleep(0.01)

        window.operations.execute(worker)
        self.assertFalse(window.close())
        self.until(lambda: not window.isVisible())
        self.assertIs(window.operations.state, State.CANCELLED)

    def test_diagnostics_location_rotation_and_disabled_debug(self):
        root = AppPaths.from_environment().state
        logger = configure_logging(root)
        self.addCleanup(self._clear_logging)
        logger.debug("suppressed")
        for _ in range(8):
            logger.info("event %s", "x" * 40000)
        path = root / "romprepper.log"
        self.assertTrue(path.exists())
        self.assertTrue((root / "romprepper.log.1").exists())
        self.assertNotIn("suppressed", path.read_text())
        self.assertLess(path.stat().st_size, 256 * 1024)

    def test_diagnostics_degrade_when_path_unavailable(self):
        path = self.root / "file"
        path.touch()
        self.addCleanup(self._clear_logging)
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            logger = configure_logging(path)
        logger.info("ignored")
        self.assertIn("logging is unavailable", output.getvalue())

    @staticmethod
    def _clear_logging():
        logger = logging.getLogger("romprepper")
        for handler in tuple(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
