import os
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QFormLayout, QMessageBox, QPushButton, QTabWidget

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.platform import AppPaths
from romprepper.processing.game_transfer import execute_transfer
from romprepper.processing.operations import State
from romprepper.transfer_page import TransferResultDialog
from romprepper.window import MainWindow


class TransferUiTests(unittest.TestCase):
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
        self.window.navigation.setCurrentItem(self.window.items["transfer"])
        self.tool = self.window.tools["transfer"]
        self.manager = self.window.operations
        self.source = self.root / "source"
        self.source.mkdir()
        for name in ("clear.zip", "pick.zip", "PICK.chd"):
            (self.source / name).write_bytes(name.encode())
        self.target = self.root / "target"
        self.csv = self.root / "games.csv"
        self.csv.write_text("clear\npick\nmissing\n")
        self.tool.paths["csv"].set_value(str(self.csv))
        self.tool.paths["source"].set_value(str(self.source))
        self.tool.paths["destination"].set_value(str(self.target))
        self.app.processEvents()

    def until(self, predicate):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f"Timed out: {self.manager.state}, {self.manager.result}")

    def preview(self):
        self.tool.actions[0].click()
        self.until(lambda: self.manager.state is State.READY)

    def test_individual_selection_responsive_themes_and_invalidation(self):
        self.assertFalse(self.tool.actions[1].isEnabled())
        self.preview()
        self.assertEqual(self.tool.model.selected, {0})
        self.tool.clear.click()
        self.assertFalse(self.tool.actions[1].isEnabled())
        index = self.tool.model.index(1, 0)
        self.assertTrue(self.tool.model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        self.tool.table.setCurrentIndex(index)
        self.assertIn("Multiple source candidates", self.tool.details.toPlainText())
        self.assertTrue(self.tool.details_toggle.isVisible())
        self.assertFalse(self.tool.details.isVisible())
        self.tool.details_toggle.click()
        self.assertTrue(self.tool.details.isVisible())
        self.assertTrue(self.tool.actions[1].isEnabled())
        for theme in ("Dark", "Light"):
            self.window.settings.appearance.setCurrentText(theme)
            for width in (759, 1500, 759):
                self.window.resize(width, 924)
                self.app.processEvents()
                self.assertEqual(self.tool.table.isColumnHidden(2), width == 759)
                self.assertEqual(self.tool.model.selected, {1})
                self.assertEqual(self.tool.page.horizontalScrollBar().maximum(), 0)
        self.tool.preserve.toggle()
        self.assertIsNone(self.tool.plan)
        self.assertFalse(self.tool.actions[1].isEnabled())

    def test_completion_and_missing_export(self):
        self.preview()
        self.tool.actions[1].click()
        self.until(lambda: self.manager.state is State.WARNINGS)
        self.assertEqual((self.target / "clear.zip").read_bytes(), b"clear.zip")
        self.assertIn("1 verified", self.tool.operation.summary.text())
        self.assertIn("1 missing", self.tool.operation.summary.text())
        dialog = self.result_dialog(State.WARNINGS)
        details = dialog.findChild(QTabWidget).widget(0).toPlainText()
        self.assertIn("Missing: missing", details)
        self.assertIn("Unresolved ambiguity: pick", details)
        dialog.reject()
        self.assertFalse(self.tool.operation.isVisible())
        report = self.root / "missing.csv"
        with (patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")),
              patch.object(QMessageBox, "information")):
            self.tool.export_missing.click()
        self.assertEqual(report.read_bytes(), b"\xef\xbb\xbfmissing\r\n")

    def test_replacement_decline_then_confirm(self):
        self.target.mkdir()
        target = self.target / "clear.zip"
        target.write_bytes(b"old")
        self.preview()
        self.assertFalse(self.tool.actions[1].isEnabled())
        self.tool.replace.setChecked(True)
        self.preview()
        with patch("romprepper.transfer_page._confirm_replacements", return_value=False) as confirm:
            self.tool.actions[1].click()
        self.assertEqual(confirm.call_args.args[1], (target,))
        self.assertEqual(target.read_bytes(), b"old")
        with patch("romprepper.transfer_page._confirm_replacements", return_value=True):
            self.tool.actions[1].click()
        self.until(lambda: self.manager.state is State.WARNINGS)
        self.assertEqual(target.read_bytes(), b"clear.zip")
        previous, = self.target.glob(".romprepper-recovery-*/previous")
        self.assertEqual(previous.read_bytes(), b"old")
        self.assertIn(str(previous), self.tool.operation.summary.text())
        dialog = self.result_dialog(State.WARNINGS)
        tabs = dialog.findChild(QTabWidget)
        tabs.setCurrentIndex(tabs.count() - 1)
        self.assertEqual(tabs.tabText(tabs.currentIndex()), "Recovery")
        button, = (item for item in dialog.findChildren(QPushButton) if item.text() == "Open recovery folder")
        with patch("romprepper.transfer_page.QDesktopServices.openUrl", return_value=True) as opener:
            button.click()
        self.assertEqual(opener.call_args.args[0].toLocalFile(), str(previous.parent))
        dialog.reject()


    def result_dialog(self, state):
        self.until(lambda: isinstance(self.app.activeModalWidget(), TransferResultDialog))
        dialog = self.app.activeModalWidget()
        self.assertIn(state.value, dialog.windowTitle())
        self.assertFalse(self.tool.operation.isVisible())
        return dialog

    def test_success_popup_actions_and_no_embedded_results(self):
        self.csv.write_text("clear\n")
        self.preview()
        self.assertFalse(self.tool.operation.isVisible())
        self.tool.actions[1].click()
        dialog = self.result_dialog(State.COMPLETED)
        buttons = {button.text().replace("&", ""): button for button in dialog.findChildren(QPushButton)}
        self.assertIn("Close", buttons)
        self.assertIn("Open destination folder", buttons)
        self.assertEqual(dialog.findChild(QTabWidget).tabText(0), "Activity log")
        report = self.root / "operation.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")):
            buttons["Export report…"].click()
        self.assertIn('"state": "Completed"', report.read_text())
        with patch("romprepper.transfer_page.QDesktopServices.openUrl", return_value=True) as opener:
            buttons["Open destination folder"].click()
        self.assertEqual(opener.call_args.args[0].toLocalFile(), str(self.target))
        buttons["Close"].click()
        self.assertFalse(self.tool.operation.isVisible())
        self.assertIsNone(self.app.activeModalWidget())

    def test_failed_and_cancelled_transfers_show_modal_results(self):
        self.preview()
        self.csv.write_text("clear\n")
        self.tool.actions[1].click()
        dialog = self.result_dialog(State.FAILED)
        self.assertIn("Game list changed", dialog.findChild(QTabWidget).widget(0).toPlainText())
        dialog.reject()
        self.preview()
        gate = Event()

        def wait_for_cancel(plan, indices, token, report, **kwargs):
            gate.wait(5)
            return execute_transfer(plan, indices, token, report, **kwargs)

        with patch("romprepper.transfer_page.execute_transfer", side_effect=wait_for_cancel):
            try:
                self.tool.actions[1].click()
                self.assertTrue(self.tool.operation.isVisible())
                self.tool.operation.cancel.click()
            finally:
                gate.set()
            dialog = self.result_dialog(State.CANCELLED)
            dialog.reject()
        self.assertFalse(self.target.exists())

    def test_replacement_path_list_releases_tab_focus_and_defaults_to_cancel(self):
        from PySide6.QtWidgets import QDialogButtonBox, QPlainTextEdit
        from romprepper.transfer_page import _confirm_replacements

        observed = []

        def dismiss():
            dialog = self.app.activeModalWidget()
            try:
                paths = dialog.findChild(QPlainTextEdit)
                cancel = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel)
                observed.append((paths.tabChangesFocus(), cancel.isDefault()))
                paths.setFocus()
                QTest.keyClick(paths, Qt.Key.Key_Tab)
                observed.append(dialog.focusWidget() is not paths)
                QTest.keyClick(dialog, Qt.Key.Key_Escape)
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, dismiss)
        self.assertFalse(_confirm_replacements(self.tool.page, (self.target / "old.zip",)))
        self.assertEqual(observed, [(True, True), True])

    def test_initial_compact_inputs_and_actions_fit_and_reflow(self):
        # The compact breakpoint invalidates the form during the first resize.
        # Deliver the layout request queued by that resize before reading geometry.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self.assertTrue(self.tool.form.geometry().isValid())
        self.assertEqual(self.tool.form.rowWrapPolicy(), QFormLayout.RowWrapPolicy.WrapLongRows)
        panel = self.tool.inputs
        for field in self.tool.paths.values():
            browse, = field.findChildren(QPushButton)
            self.assertTrue(browse.isVisible())
            caption = self.tool.form.labelForField(field)
            self.assertLess(caption.geometry().right(), field.geometry().left())
            self.assertGreaterEqual(field.edit.width(), field.edit.fontMetrics().horizontalAdvance("ROM collection folder"))
            self.assertLessEqual(browse.mapTo(panel, browse.rect().topRight()).x(), panel.width())
            self.assertEqual(field.edit.toolTip(), field.value())
        self.preview()
        for action in (*self.tool.actions, self.tool.export_missing):
            self.tool.page.ensureWidgetVisible(action)
            self.app.processEvents()
            viewport = self.tool.page.viewport()
            self.assertTrue(viewport.rect().contains(action.mapTo(viewport, action.rect().center())))
        self.assertTrue(self.tool.table.isColumnHidden(2))
        self.window.resize(1500, 924)
        self.app.processEvents()
        self.assertEqual(self.tool.form.rowWrapPolicy(), QFormLayout.RowWrapPolicy.WrapLongRows)
        self.assertFalse(self.tool.table.isColumnHidden(2))


    def test_compact_preview_keeps_ten_rows_and_actions_available(self):
        games = [f"Game {number:02d}" for number in range(24)]
        long_name = "W" * 74
        self.target.mkdir()
        (self.target / "Protected.zip").write_bytes(b"existing")
        for title in [*games, long_name, "Protected", "Ambiguous"]:
            (self.source / f"{title}.zip").write_bytes(b"fixture")
        (self.source / "Ambiguous.chd").touch()
        self.csv.write_text("\n".join(["Protected", long_name, "Ambiguous", "Missing", *games]) + "\n")
        self.preview()
        protected = self.tool.model.index(0, 0)
        self.assertEqual(self.tool.model.index(0, 1).data(), "Protected")
        self.assertFalse(self.tool.model.flags(protected) & Qt.ItemFlag.ItemIsUserCheckable)
        item = self.tool.model.index(1, 0)
        self.assertIn(long_name, item.data(Qt.ItemDataRole.ToolTipRole))
        self.tool.table.setCurrentIndex(item)
        selected = self.tool.model.selected.copy()
        for theme in ("Dark", "Light"):
            self.window.settings.appearance.setCurrentText(theme)
            self.app.processEvents()
            counts = self.tool.counts.text()
            self.assertEqual(len(counts.splitlines()), 2)
            self.assertIn("1 missing", counts)
            self.assertIn("1 ambiguous", counts)
            self.assertIn("1 protected", counts)
            self.assertIn("25 selected", counts)
            self.assertIn("required", counts)
            self.assertNotIn("duplicate requests", counts)
            self.assertNotIn("Available storage", counts)
            self.assertTrue(self.tool.details_toggle.isVisible())
            self.assertFalse(self.tool.details.isVisible())
            inner = self.tool.table.viewport()
            outer = self.tool.page.viewport()
            clip = inner.rect().intersected(outer.rect().translated(
                outer.mapToGlobal(QPoint()) - inner.mapToGlobal(QPoint()),
            ))
            rows = sum(
                self.tool.table.rowViewportPosition(row) >= clip.top()
                and self.tool.table.rowViewportPosition(row) + self.tool.table.rowHeight(row) <= clip.bottom() + 1
                for row in range(self.tool.model.rowCount())
            )
            self.assertGreaterEqual(rows, 10)
            self.assertEqual(self.tool.page.horizontalScrollBar().maximum(), 0)
            self.assertEqual(self.tool.page.verticalScrollBar().maximum(), 0)
            self.assertEqual(self.tool.table.horizontalScrollBar().maximum(), 0)
            self.assertGreaterEqual(self.tool.table.columnWidth(1),
                                    self.tool.table.fontMetrics().horizontalAdvance("Ambiguous"))
            for action in (*self.tool.actions, self.tool.export_missing, self.tool.select_all, self.tool.clear):
                self.assertTrue(outer.rect().contains(action.mapTo(outer, action.rect().center())))
        self.tool.details_toggle.click()
        self.assertIn("Available storage by filesystem:", self.tool.details.toPlainText())
        self.assertIn("28 requested", self.tool.details.toPlainText())
        self.tool.details_toggle.click()
        self.window.resize(1500, 960)
        self.app.processEvents()
        self.assertFalse(self.tool.table.isColumnHidden(2))
        self.assertIn("Available storage by filesystem:", self.tool.counts.text())
        self.assertTrue(self.tool.details.isVisible())
        self.window.resize(759, 924)
        self.app.processEvents()
        self.assertEqual(self.tool.model.selected, selected)
        self.assertEqual(self.tool.table.currentIndex(), item)
        self.assertFalse(self.tool.details.isVisible())

    def test_compact_summary_omits_zero_request_outcomes(self):
        self.csv.write_text("clear\n")
        self.preview()
        summary = self.tool.counts.text()
        self.assertIn("1 matched", summary)
        self.assertNotIn("missing", summary)
        self.assertNotIn("ambiguous", summary)
        self.assertNotIn("protected", summary)
        self.assertTrue(self.tool.details_toggle.isVisible())
        self.tool.details_toggle.click()
        self.assertIn("0 missing", self.tool.details.toPlainText())
