import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QScrollArea

from qt_cleanup import dispose_widget

from romprepper.app import create_application
from romprepper.config import SettingsStore
from romprepper.platform import AppPaths
from romprepper.systems import ArchiveMethod, GameSystem, default_systems, export_systems, read_import
from romprepper.systems_page import SystemDialog
from romprepper.window import MainWindow


class SystemUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or create_application()

    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        root = Path(sandbox.name)
        isolation = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
        })
        isolation.start()
        self.addCleanup(isolation.stop)
        self.paths = AppPaths.from_environment()
        self.store = SettingsStore(self.paths.config / "settings.json")
        self.window = MainWindow(self.store, self.paths)
        self.addCleanup(dispose_widget, self.window)
        self.addCleanup(self.window.close)
        self.window.setMinimumSize(0, 0)
        self.window.resize(759, 924)
        self.window.show()
        self.window.navigation.setCurrentItem(self.window.items["settings"])
        self.window.settings.sections.setCurrentRow(3)
        self.app.processEvents()
        self.page = self.window.settings.systems
        self.root = root

    def test_dialog_validation_and_cancel(self):
        dialog = SystemDialog(self.page, self.page.draft)
        dialog.name.setText("新ゲーム")
        dialog.destination.setText("../escape")
        dialog.accept()
        self.assertIsNone(dialog.definition)
        self.assertIn("relative folder", dialog.error.text())
        dialog.destination.setText("custom")
        dialog.method.setCurrentIndex(1)
        dialog.accept()
        self.assertIs(dialog.definition.method, ArchiveMethod.KEEP)
        self.assertEqual(dialog.definition.extensions, ())
        self.assertEqual(len(self.page.draft), 27)
        edit = SystemDialog(self.page, self.page.draft, self.page.draft[0])
        edit.show()
        QTest.keyClick(edit, Qt.Key.Key_Escape)
        self.assertEqual(edit.result(), QDialog.DialogCode.Rejected)
        self.assertEqual(self.page.draft[0], default_systems()[0])

    def test_add_edit_filter_reorder_remove_and_selector(self):
        selector = self.window.tools["extract"].system_selector
        original = selector.currentData()

        def enter_add(dialog):
            dialog.name.setText("Fixture System")
            dialog.destination.setText("fixture")
            dialog.extensions.setText(".ZIP")
            dialog.accept()
            return dialog.result()

        with patch.object(SystemDialog, "exec", enter_add):
            self.page.add.click()
        self.assertEqual(len(self.page.draft), 28)
        self.assertTrue(self.window.settings.has_unapplied_changes())
        self.assertEqual(selector.count(), 27)
        fixture_id = self.page.draft[-1].id
        self.page.search.setText(".zip")
        self.assertFalse(self.page.up.isEnabled())
        self.assertEqual(self.page.selected().id, fixture_id)

        def enter_edit(dialog):
            dialog.name.setText("Edited Fixture")
            dialog.accept()
            return dialog.result()

        with patch.object(SystemDialog, "exec", enter_edit):
            self.page.edit.click()
        self.assertEqual(self.page.selected().id, fixture_id)
        self.assertEqual(self.page.selected().name, "Edited Fixture")
        self.page.up.click()
        self.assertEqual(self.page.draft[-2].id, fixture_id)
        self.assertTrue(self.window.settings.save())
        self.assertEqual(selector.currentData(), original)
        self.assertEqual(selector.itemText(26), "Edited Fixture")
        self.assertEqual(SettingsStore(self.store.path).preferences.systems(), self.page.draft)
        selector.setCurrentIndex(selector.findData(fixture_id))
        self.page.search.setText("edited")
        self.assertEqual(self.page.table.model().rowCount(), 1)
        with patch.object(self.page, "_confirm", return_value=False):
            self.page.remove.click()
        self.assertEqual(len(self.page.draft), 28)
        with patch.object(self.page, "_confirm", return_value=True):
            self.page.remove.click()
        self.assertIn("No systems match", self.page.count.text())
        self.page.search.clear()
        self.assertEqual(self.page.table.model().rowCount(), 27)
        self.assertTrue(self.window.settings.save())
        self.assertIsNone(selector.currentData())

    def test_empty_restore_cancel_and_general_reset_preservation(self):
        selector = self.window.tools["extract"].system_selector
        self.page._replace_draft(())
        self.assertTrue(self.window.settings.save())
        self.assertFalse(selector.isEnabled())
        self.assertIn("No game systems", selector.placeholderText())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.settings._reset()
        self.assertEqual(SettingsStore(self.store.path).preferences.systems(), ())
        self.window.settings.appearance.setCurrentText("Dark")
        with patch.object(self.page, "_confirm", return_value=False):
            self.page._restore()
        self.assertEqual(self.page.draft, ())
        with patch.object(self.page, "_confirm", return_value=True):
            self.page._restore()
        self.assertEqual(selector.count(), 0)
        self.assertTrue(self.window.settings.save())
        self.assertEqual(selector.count(), 27)
        restored = SettingsStore(self.store.path).preferences
        self.assertEqual(restored.appearance, "Dark")
        self.assertEqual(restored.systems(), default_systems())

    def test_failed_save_leaves_extract_and_persistence_unchanged(self):
        self.page._replace_draft(())
        with patch.object(self.store, "save", side_effect=OSError("test failure")):
            self.assertFalse(self.window.settings.save())
        self.assertEqual(len(self.store.preferences.systems()), 27)
        self.assertEqual(self.window.tools["extract"].system_selector.count(), 27)
        self.assertTrue(self.window.settings.has_unapplied_changes())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.window.close()
        self.assertEqual(len(SettingsStore(self.store.path).preferences.systems()), 27)

    def test_import_cancelled_replacement_and_successful_import(self):
        path = self.root / "import.json"
        fixture = GameSystem(str(uuid4()), "Example", "example", (), ArchiveMethod.EXTRACT)
        export_systems((fixture,), path, confirm_replace=lambda _: False)

        def click_replace(box):
            next(button for button in box.buttons() if button.text().startswith("Replace")).click()
            return 0

        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "exec", click_replace):
            with patch.object(self.page, "_confirm", return_value=False):
                self.page._import()
            self.assertEqual(len(self.page.draft), 27)
            with patch.object(self.page, "_confirm", return_value=True):
                self.page._import()
            self.assertEqual(self.page.draft, (fixture,))
        self.assertEqual(len(self.store.preferences.systems()), 27)
        self.assertTrue(self.window.settings.save())
        self.assertEqual(self.store.preferences.systems(), (fixture,))

    def test_legacy_add_failed_import_and_export(self):
        path = self.root / "example.ini"
        path.write_text("[system.00]\nname=Extra\ndestination=extra\npreferred_types=.zip\n"
                        "special_instructions=no_extract\n")

        def click_add(box):
            next(button for button in box.buttons() if button.text() == "Add to collection").click()
            return 0

        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "exec", click_add):
            self.page._import()
        self.assertEqual(len(self.page.draft), 28)
        self.assertIs(self.page.draft[-1].method, ArchiveMethod.KEEP)
        draft = self.page.draft
        path.write_text("[malformed")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            self.page._import()
        self.assertEqual(self.page.draft, draft)
        self.assertIn("Invalid legacy INI", self.page.message.text())
        exported = self.root / "systems.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(exported), "")):
            self.page._export()
        self.assertEqual(read_import(exported).require_valid(), draft)
        self.window.settings.save()

    def test_narrow_both_themes_preserve_category_spacing(self):
        for theme in ("Dark", "Light"):
            with self.subTest(theme=theme):
                self.window.settings.appearance.setCurrentText(theme)
                self.app.processEvents()
                self.assertEqual(self.window.settings.findChild(QScrollArea).horizontalScrollBar().maximum(), 0)
                self.assertEqual(self.page.table.horizontalScrollBar().maximum(), 0)
                nav = self.window.settings.sections
                rows = [nav.visualItemRect(nav.item(i)) for i in range(nav.count())]
                self.assertTrue(all(second.top() - first.bottom() == 5 for first, second in zip(rows, rows[1:])))
                self.assertTrue(all(btn.isVisible() for btn in (self.page.add, self.page.import_button)))

    def _visible_columns(self, page):
        return [column for column in range(4) if not page.table.isColumnHidden(column)]

    def test_initial_compact_layout_and_selected_details(self):
        self.assertEqual(self._visible_columns(self.page), [0])
        self.assertTrue(self.page.no_selection.isVisible())
        self.assertFalse(self.page.details.isVisible())
        self.assertEqual(self.page.count.text(), "27 systems")
        model = self.page.table.model()
        self.assertEqual(model.index(0, 0).data(Qt.ItemDataRole.ToolTipRole), default_systems()[0].name)
        self.page.table.selectRow(0)
        expected = ("FBNeo - Arcade Games", "fbneo", ".zip, .7z", "Keep archives intact")
        self.assertEqual(tuple(value.text() for value in self.page.detail_values.values()), expected)
        self.assertTrue(self.page.details.isVisible())
        self.assertFalse(self.page.no_selection.isVisible())
        self.assertEqual(self.page.table.columnWidth(0), self.page.table.viewport().width())

    def test_initial_wide_layout(self):
        window = MainWindow(self.store, self.paths)
        self.addCleanup(dispose_widget, window)
        self.addCleanup(window.close)
        window.resize(1536, 900)
        window.navigation.setCurrentItem(window.items["settings"])
        window.settings.sections.setCurrentRow(3)
        window.show()
        self.app.processEvents()
        page = window.settings.systems
        self.assertEqual(self._visible_columns(page), [0, 1, 2, 3])
        self.assertFalse(page.details.isVisible())
        self.assertFalse(page.no_selection.isVisible())

    def test_resize_preserves_filtered_selection_and_unsaved_order(self):
        self.addCleanup(self.page._replace_draft, self.page.saved, reveal=True)
        fixture = GameSystem(str(uuid4()), "Nintendo Fixture", "fixture", (".ZIP",), ArchiveMethod.EXTRACT)
        collection = (fixture, *self.page.draft[::-1])
        self.page._replace_draft(collection)
        self.page.search.setText("Nintendo")
        self.page.table.selectRow(0)
        expected_rows = self.page.table.model().rows
        for theme in ("Light", "Dark"):
            self.window.settings.appearance.setCurrentText(theme)
            for width, columns in ((1536, [0, 1, 2, 3]), (759, [0]), (1536, [0, 1, 2, 3])):
                self.window.resize(width, 900)
                self.app.processEvents()
                self.assertEqual(self._visible_columns(self.page), columns)
                self.assertEqual(self.page.selected().id, fixture.id)
                self.assertEqual(self.page.search.text(), "Nintendo")
                self.assertEqual(self.page.table.model().rows, expected_rows)
                self.assertEqual(self.page.draft, collection)
                self.assertTrue(self.page.is_dirty())
                self.assertTrue(self.page.edit.isEnabled())
                self.assertFalse(self.page.up.isEnabled())
                self.assertEqual(self.page.table.horizontalScrollBar().maximum(), 0)
        self.page._replace_draft(self.page.saved, reveal=True)

    def test_breakpoint_keeps_mode_in_dead_band_and_responds_to_font(self):
        page = self.page
        table = page.table
        edge = page._wide_width()
        page._layout_table(edge + 100)
        self.assertFalse(page.compact)
        page._layout_table(edge)
        self.assertFalse(page.compact)
        page._layout_table(edge - 1)
        self.assertTrue(page.compact)
        page._layout_table(edge + 1)
        self.assertTrue(page.compact)
        page._layout_table(edge + 100)
        self.assertFalse(page.compact)

        font = table.font()
        font.setPointSize(18)
        table.setFont(font)
        table.horizontalHeader().setFont(font)
        self.app.processEvents()
        self.assertGreater(page._wide_width(), edge)
        self.assertEqual(self._visible_columns(page), [0])

    def test_empty_collection_stays_empty_across_layout_changes(self):
        self.page._replace_draft(())
        self.assertTrue(self.window.settings.save())
        for width, columns in ((1536, [0, 1, 2, 3]), (759, [0])):
            self.window.resize(width, 900)
            self.app.processEvents()
            self.assertEqual(self._visible_columns(self.page), columns)
            self.assertEqual(self.page.table.model().rowCount(), 0)
            self.assertIn("No systems", self.page.count.text())
            self.assertFalse(self.page.edit.isEnabled())
