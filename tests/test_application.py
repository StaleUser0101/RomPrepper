import hashlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox, QScrollArea

from qt_cleanup import dispose_widget

from romprepper import __version__
from romprepper.app import create_application
from romprepper.config import MINIMUM_SIZE, SCHEMA_VERSION, SettingsStore
from romprepper.platform import AppPaths, icon_bytes
from romprepper.window import MainWindow

ROOT = Path(__file__).resolve().parents[1]


class ApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths = tempfile.TemporaryDirectory()
        cls.addClassCleanup(paths.cleanup)
        env = {
            "QT_QPA_PLATFORM": "offscreen",
            "XDG_CONFIG_HOME": paths.name + "/config",
            "XDG_DATA_HOME": paths.name + "/data",
            "XDG_STATE_HOME": paths.name + "/state",
        }
        isolation = patch.dict(os.environ, env)
        isolation.start()
        cls.addClassCleanup(isolation.stop)
        cls.app = create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.paths = AppPaths(root / "config", root / "data", root / "state")
        self.path = self.paths.config / "settings.json"

    def window(self, store=None):
        window = MainWindow(store or SettingsStore(self.path), self.paths)
        self.addCleanup(dispose_widget, window)
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        return window

    def test_cli_version_and_dynamic_project_metadata(self):
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(metadata["tool"]["setuptools"]["dynamic"]["version"]["attr"], "romprepper.__version__")
        self.assertEqual(metadata["project"]["scripts"]["romprepper"], "romprepper.app:main")
        self.assertEqual(__version__, "2.1.0")
        process = subprocess.run(
            [sys.executable, "-m", "romprepper", "--version"],
            check=True, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(process.stdout.strip(), f"RomPrepper {__version__}")

    def test_about_release_content_and_repository_link(self):
        window = self.window()
        window.navigation.setCurrentItem(window.items["settings"])
        settings = window.settings
        settings.sections.setCurrentRow(settings.sections.count() - 1)
        about = settings.stack.currentWidget()
        labels = {widget.text(): widget for widget in about.findChildren(QLabel)}
        repository = '<a href="https://github.com/StaleUser0101/RomPrepper">GitHub Repository</a>'
        self.assertEqual(list(labels), [
            "About", "", "RomPrepper", "Prepare. Convert. Organize.", f"Version {__version__}",
            "Stable Release", "Developed by StaleUser0101", "Copyright © 2026 StaleUser0101",
            "Licensed under the MIT License", repository,
        ])
        self.assertTrue(labels[repository].openExternalLinks())
        self.assertEqual(labels[repository].textInteractionFlags(), Qt.TextInteractionFlag.TextBrowserInteraction)
        for appearance in ("Light", "Dark"):
            with self.subTest(appearance=appearance):
                settings.appearance.setCurrentText(appearance)
                window.resize(*MINIMUM_SIZE)
                self.app.processEvents()
                for widget in labels.values():
                    self.assertTrue(widget.isVisible())
                    self.assertTrue(about.rect().contains(widget.geometry()))

    def test_original_icon(self):
        self.assertEqual(
            hashlib.sha256(icon_bytes()).hexdigest(),
            "e113900737feebcf4b9a725d6ff5610dddbba8551066f21c1cadb3211b74da83",
        )
        icon = self.window().windowIcon()
        self.assertEqual(icon.availableSizes(), [QSize(256, 256)])
        about_icon = icon.pixmap(QSize(64, 64), 2)
        self.assertEqual(about_icon.size(), QSize(128, 128))
        self.assertEqual(about_icon.devicePixelRatio(), 2)

    def test_all_pages_and_keyboard_navigation(self):
        window = self.window()
        self.assertIs(window.stack.currentWidget(), window.pages["extract"])
        QTest.keyClick(window.navigation, Qt.Key.Key_Down)
        self.assertIs(window.stack.currentWidget(), window.pages["transfer"])
        window.navigation.setCurrentItem(window.items["lists"])
        QTest.keyClick(window.navigation, Qt.Key.Key_Down)
        self.assertIs(window.stack.currentWidget(), window.pages["chd"])
        self.assertEqual(tuple(window.items), ("extract", "transfer", "lists", "chd", "iso", "m3u", "settings"))
        for key, item in window.items.items():
            window.navigation.setCurrentItem(item)
            self.assertIs(window.stack.currentWidget(), window.pages[key])
        for row in range(window.settings.sections.count()):
            window.settings.sections.setCurrentRow(row)
            self.assertEqual(window.settings.stack.currentIndex(), row)

    def test_processing_unavailable_with_empty_path(self):
        # PATH is empty and imports above exercise application startup without external tools.
        with patch.dict(os.environ, {"PATH": ""}):
            window = self.window()
            self.assertTrue(window.isVisible())
            self.assertEqual(len(window.tools), 6)
            for tool in window.tools.values():
                self.assertTrue(all(not action.isEnabled() for action in tool.actions))

    def test_workspace_preview_actions_and_path_tooltips_use_shared_presentation(self):
        window = self.window()
        for key, tool in window.tools.items():
            with self.subTest(tool=key):
                self.assertEqual(tool.actions[0].text(), "Preview Files")
                self.assertFalse(bool(tool.actions[0].property("primary")))
                self.assertTrue(tool.actions[1].property("primary"))
                self.assertFalse(tool.actions[1].isEnabled())
                source = tool.paths["source"]
                source.set_value("/example/<game>& track")
                self.assertIn("/example/&lt;game&gt;&amp; track", source.edit.toolTip())
                source.set_value("")
                self.assertEqual(source.edit.toolTip(), "")

    def test_appearance_applies_and_persists(self):
        window = self.window()
        window.settings.appearance.setCurrentText("Dark")
        self.assertEqual(window.theme.effective, "Dark")
        window.settings.appearance.setCurrentText("Light")
        self.assertEqual(window.theme.effective, "Light")
        window.settings.appearance.setCurrentText("System")
        self.assertIn(window.theme.effective, ("Light", "Dark"))
        window.settings.appearance.setCurrentText("Dark")
        window.close()
        self.assertEqual(SettingsStore(self.path).preferences.appearance, "Dark")

    def test_startup_tool_and_remembered_tool(self):
        store = SettingsStore(self.path)
        store.preferences.startup_tool = "chd"
        window = self.window(store)
        self.assertIs(window.stack.currentWidget(), window.pages["chd"])
        window.settings.remember_tool.setChecked(True)
        window.settings.save()
        window.navigation.setCurrentItem(window.items["m3u"])
        window.navigation.setCurrentItem(window.items["settings"])
        window.close()
        reopened = self.window()
        self.assertIs(reopened.stack.currentWidget(), reopened.pages["m3u"])

    def test_obsolete_history_workspace_falls_back_without_resetting_preferences(self):
        self.path.parent.mkdir()
        obsolete = self.paths.data / "history" / "old.json"
        obsolete.parent.mkdir(parents=True)
        obsolete.write_bytes(b"existing user-owned history data")
        for remember, startup, last in ((False, "history", "m3u"), (True, "iso", "history")):
            with self.subTest(remember=remember):
                document = {
                    "schema_version": SCHEMA_VERSION, "appearance": "Dark",
                    "remember_tool": remember, "startup_tool": startup, "last_tool": last,
                    "history_retention_days": 90, "source_directory": "/example/source",
                    "last_folders": {"m3u.source": "/example/game"},
                    "executable_paths": {"chdman": "/example/chdman"},
                }
                raw = json.dumps(document)
                self.path.write_text(raw)
                store = SettingsStore(self.path)
                self.assertEqual(store.warning, "")
                self.assertEqual(self.path.read_text(), raw)
                window = self.window(store)
                try:
                    self.assertIs(window.stack.currentWidget(), window.pages["extract"])
                    self.assertEqual(window.tools["m3u"].paths["source"].value(), "/example/game")
                    self.assertEqual(store.preferences.executable_paths["chdman"], "/example/chdman")
                    self.assertFalse(hasattr(store.preferences, "history_retention_days"))
                    self.assertEqual(store.preferences.appearance, "Dark")
                    self.assertEqual(store.preferences.source_directory, "/example/source")
                    store.save()
                    self.assertEqual(self.path.read_text(), raw)
                    window.settings.path_fields["source_directory"].set_value("/example/updated")
                    store.preferences.source_directory = "/example/updated"
                    store.save()
                finally:
                    window.close()
                saved = json.loads(self.path.read_text())
                self.assertEqual(saved["startup_tool"], "extract" if startup == "history" else startup)
                self.assertEqual(saved["last_tool"], "extract" if last == "history" else last)
                self.assertEqual(saved["history_retention_days"], 90)
                self.assertEqual(saved["source_directory"], "/example/updated")
                self.assertEqual(obsolete.read_bytes(), b"existing user-owned history data")
                self.assertFalse(list(self.path.parent.glob("settings.invalid-*")))

    def test_window_size_and_folders_persist(self):
        window = self.window()
        window.resize(MINIMUM_SIZE[0] + 13, MINIMUM_SIZE[1] + 24)
        self.app.processEvents()
        window.tools["extract"].remember("source", "/example/source")
        window.close()
        stored = SettingsStore(self.path)
        self.assertEqual(stored.preferences.window_size, [913, 624])
        reopened = self.window(stored)
        self.assertEqual(reopened.tools["extract"].paths["source"].value(), "/example/source")

    def test_paths_save_and_confirmed_reset(self):
        window = self.window()
        window.settings.path_fields["source_directory"].set_value("/example/source")
        window.settings.save()
        self.assertEqual(window.tools["extract"].paths["source"].value(), "/example/source")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.settings._reset()
        self.assertEqual(window.tools["extract"].paths["source"].value(), "")
        self.assertEqual(SettingsStore(self.path).preferences.source_directory, "")

    def test_automatic_folder_precedence_and_explicit_default_selection(self):
        store = SettingsStore(self.path)
        prefs = store.preferences
        prefs.source_directory = "/default/source"
        prefs.last_folders["lists.source"] = "/missing/remembered source 雪"
        window = self.window(store)
        tools = window.tools
        settings = window.settings
        self.assertEqual(tools["lists"].paths["source"].value(), "/missing/remembered source 雪")
        self.assertEqual(tools["transfer"].paths["source"].value(), "/default/source")
        # Choosing the same spelling as a default is still an explicit choice.
        tools["transfer"].paths["source"].path_changed.emit("/default/source")
        settings.remember_folders.setChecked(False)
        settings.path_fields["source_directory"].set_value("/new/default")
        self.assertTrue(settings.save())
        self.assertEqual(tools["lists"].paths["source"].value(), "/new/default")
        self.assertEqual(tools["transfer"].paths["source"].value(), "/default/source")
        self.assertEqual(tools["m3u"].paths["source"].value(), "/new/default")
        self.assertEqual(SettingsStore(self.path).preferences.last_folders, {})

    def test_all_six_startup_choices_and_defaults(self):
        from romprepper.catalog import TOOLS

        store = SettingsStore(self.path)
        for key in TOOLS:
            with self.subTest(key=key):
                store.preferences.startup_tool = key
                store.save()
                window = self.window(SettingsStore(self.path))
                try:
                    self.assertIs(window.stack.currentWidget(), window.pages[key])
                    self.assertEqual(window.settings.startup.currentData(), key)
                    self.assertFalse(window.settings.remember_tool.isChecked())
                    self.assertTrue(window.settings.remember_folders.isChecked())
                    self.assertTrue(window.settings.remember_size.isChecked())
                    self.assertEqual(window.settings.appearance.currentText(), "System")
                finally:
                    window.close()

    def test_fresh_config_leaves_all_paths_blank(self):
        window = self.window()
        for tool in window.tools.values():
            self.assertTrue(all(not field.value() for field in tool.paths.values()))
            self.assertFalse(tool.actions[0].isEnabled())
        self.assertTrue(all(not field.value() for field in window.settings.path_fields.values()))
        self.assertEqual(window.settings.dependencies.paths(), {})
        self.assertEqual(window.store.preferences.last_folders, {})
        self.assertFalse(self.paths.lists.exists())

    def test_reset_decline_and_confirm_preserve_user_files(self):
        from romprepper.config import Preferences

        store = SettingsStore(self.path)
        store.preferences.appearance = "Dark"
        store.preferences.executable_paths = {"bchunk": "/missing/bchunk"}
        store.preferences.window_size = [1000, 700]
        store.preferences.source_directory = "/saved/source"
        store.preferences.destination_directory = "/saved/destination"
        store.preferences.list_directory = "/saved/lists"
        store.preferences.last_folders = {"lists.lists": "/saved/per-tool-lists"}
        store.save()
        window = self.window(store)
        self.assertEqual(window.tools["lists"].paths["lists"].value(), "/saved/per-tool-lists")
        self.assertEqual(window.settings.path_fields["list_directory"].value(), "/saved/lists")
        files = (
            self.paths.lists / "keep.csv", self.paths.data / "keep.m3u",
            self.paths.data / "history" / "old.json", self.paths.state / "romprepper.log",
            self.paths.data / ".romprepper-recovery-fixture" / "previous",
        )
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"keep")
        raw = self.path.read_bytes()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            window.settings._reset()
        self.assertEqual(self.path.read_bytes(), raw)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.settings._reset()
        self.assertEqual(SettingsStore(self.path).preferences, Preferences())
        self.assertEqual(window.settings.appearance.currentText(), "System")
        self.assertEqual(window.settings.dependencies.paths(), {})
        for tool in window.tools.values():
            self.assertTrue(all(not field.value() for field in tool.paths.values()))
        self.assertTrue(all(not field.value() for field in window.settings.path_fields.values()))
        for path in files:
            self.assertEqual(path.read_bytes(), b"keep")

    def test_unsaved_settings_can_cancel_or_save_on_close(self):
        window = self.window()
        window.settings.path_fields["source_directory"].set_value("/example/edited")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(window.close())
        self.assertTrue(window.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            self.assertTrue(window.close())
        self.assertEqual(SettingsStore(self.path).preferences.source_directory, "/example/edited")

    def test_pages_do_not_scroll_horizontally_at_minimum_size(self):
        window = self.window()
        window.resize(*MINIMUM_SIZE)
        for key, page in window.pages.items():
            with self.subTest(page=key):
                window.navigation.setCurrentItem(window.items[key])
                self.app.processEvents()
                scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_size_below_minimum_does_not_create_preferences(self):
        window = self.window()
        # Wayland tiling compositors can send a size smaller than the application minimum.
        window.setMinimumSize(0, 0)
        window.resize(759, 924)
        self.app.processEvents()
        window.close()
        self.assertFalse(self.path.exists())

    def test_settings_forms_fit_on_first_show_in_a_narrow_tile(self):
        # Recreate the pre-theme font setup of a fresh process.
        original_style = self.app.styleSheet()
        self.app.setStyleSheet("")
        self.addCleanup(self.app.setStyleSheet, original_style)
        original_font = self.app.font()
        large_font = self.app.font()
        large_font.setPointSize(15)
        self.app.setFont(large_font)
        self.addCleanup(self.app.setFont, original_font)

        for direct in (False, True):
            with self.subTest(settings_visible_at_startup=direct):
                window = MainWindow(SettingsStore(self.path), self.paths)
                self.addCleanup(dispose_widget, window)
                try:
                    # Emulate a compositor assigning a tile below Qt's requested minimum.
                    window.setMinimumSize(0, 0)
                    window.resize(759, 924)
                    if direct:
                        window.navigation.setCurrentItem(window.items["settings"])
                    window.show()
                    self.app.processEvents()
                    window.navigation.setCurrentItem(window.items["settings"])
                    settings = window.settings
                    scroll = settings.findChild(QScrollArea)
                    for row in range(settings.sections.count()):
                        settings.sections.setCurrentRow(row)
                        self.app.processEvents()
                        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                        item = settings.sections.item(row)
                        self.assertTrue(settings.sections.viewport().rect().contains(
                            settings.sections.visualItemRect(item)
                        ))
                    for row, combo in ((0, settings.startup), (1, settings.appearance)):
                        settings.sections.setCurrentRow(row)
                        section = settings.stack.currentWidget()
                        form = next(
                            section.layout().itemAt(i).layout()
                            for i in range(section.layout().count())
                            if section.layout().itemAt(i).layout() is not None
                        )
                        caption = form.labelForField(combo)
                        self.assertTrue(section.contentsRect().contains(combo.geometry()))
                        self.assertFalse(caption.geometry().intersects(combo.geometry()))
                finally:
                    window.close()

    def test_settings_category_rows_keep_their_geometry_across_states(self):
        window = self.window()
        sections = window.settings.sections
        window.navigation.setCurrentItem(window.items["settings"])
        window.setMinimumSize(0, 0)  # A compositor can assign a tile narrower than the minimum.
        expected_labels = (
            "General", "Appearance", "Paths", "Game Systems", "Dependencies", "About"
        )
        self.assertEqual(tuple(sections.item(i).text() for i in range(sections.count())), expected_labels)
        default_font = sections.font()
        large_font = sections.font()
        large_font.setPointSize(18)

        def bounds():
            return [sections.visualItemRect(sections.item(i)) for i in range(sections.count())]

        for width in (759, 1100):
            window.resize(width, 760)
            for mode in ("Light", "Dark"):
                window.settings.appearance.setCurrentText(mode)
                for font in (default_font, large_font):
                    with self.subTest(width=width, mode=mode, points=font.pointSize()):
                        sections.setFont(font)
                        sections.clearFocus()
                        self.app.processEvents()
                        rows = bounds()
                        self.assertEqual({rect.height() for rect in rows},
                                         {max(34, sections.fontMetrics().height() + 16)})
                        for top, bottom in zip(rows, rows[1:]):
                            self.assertEqual(bottom.top() - top.bottom() - 1, 4)
                            self.assertFalse(top.intersects(bottom))

                        sections.setFocus()
                        for row, rect in enumerate(rows):
                            QTest.mouseMove(sections.viewport(), rect.center())
                            self.app.processEvents()
                            self.assertEqual(bounds(), rows)
                            QTest.mouseClick(sections.viewport(), Qt.MouseButton.LeftButton,
                                             pos=rect.center())
                            self.app.processEvents()
                            self.assertEqual(sections.currentRow(), row)
                            self.assertEqual(window.settings.stack.currentIndex(), row)
                            self.assertEqual(bounds(), rows)
                        QTest.keyClick(sections, Qt.Key.Key_Up)
                        self.assertEqual(sections.currentRow(), len(rows) - 2)
                        self.assertEqual(bounds(), rows)
