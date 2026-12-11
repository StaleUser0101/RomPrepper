"""Settings view for RomPrepper preferences."""

from copy import deepcopy

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QListWidget, QMessageBox,
    QPushButton, QScrollArea, QStackedWidget, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from . import APP_NAME, RELEASE_STATUS, __version__
from .catalog import TOOLS
from .config import APPEARANCES, Preferences, absolute_path
from .dependencies_page import DependenciesPage
from .systems import encode_systems
from .systems_page import SystemsPage
from .widgets import PathField, label, labeled, panel, workspace


class SettingsCategoryDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # The view must budget for the padding that the stylesheet paints.
        size.setHeight(max(34, option.fontMetrics.height() + 16))
        return size

    def paint(self, painter, option, index):
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        super().paint(painter, option, index)
        painter.restore()


class SettingsPage(QWidget):
    appearance_changed = Signal(str)
    preferences_applied = Signal()
    reset_done = Signal()

    def __init__(self, store, paths, icon):
        super().__init__()
        self.store = store
        scroll, body = workspace("Settings", "Manage RomPrepper’s appearance, startup behavior and folders.")
        view = QVBoxLayout(self)
        view.setContentsMargins(0, 0, 0, 0)
        view.addWidget(scroll)
        split = QHBoxLayout()
        split.setSpacing(14)
        body.addLayout(split, 1)
        self.sections = QListWidget()
        self.sections.setProperty("nav", True)
        self.sections.setObjectName("settingsCategories")
        self.sections.setItemDelegate(SettingsCategoryDelegate(self.sections))
        self.sections.setUniformItemSizes(True)
        self.sections.setSpacing(2)
        self.sections.setAccessibleName("Settings sections")
        self.sections.setFixedWidth(154)
        self.sections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        split.addWidget(self.sections)
        self.stack = QStackedWidget()
        split.addWidget(self.stack, 1)

        general = self._section("General")
        self.remember_folders = QCheckBox("Remember folders")
        self.remember_size = QCheckBox("Remember window size")
        self.remember_tool = QCheckBox("Remember last tool")
        self.remember_folders.setToolTip("Remember the last-used folder for each tool.")
        self.remember_tool.setToolTip("Use the last-opened tool when RomPrepper starts.")
        for checkbox in (self.remember_folders, self.remember_size, self.remember_tool):
            general.addWidget(checkbox)
        self.startup = QComboBox()
        for key, text in TOOLS.items():
            self.startup.addItem(text, key)
        startup_form = QFormLayout()
        startup_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        labeled(startup_form, "Startup tool", self.startup)
        self.startup.setAccessibleDescription("The remembered tool takes priority when that preference is enabled.")
        general.addLayout(startup_form)
        general.addWidget(label("When enabled, the last-used tool takes priority at startup.", "muted", wrap=True))
        general.addStretch()

        appearance = self._section("Appearance")
        mode_form = QFormLayout()
        mode_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.appearance = QComboBox()
        self.appearance.addItems(APPEARANCES)
        labeled(mode_form, "Appearance mode", self.appearance)
        appearance.addLayout(mode_form)
        appearance.addWidget(label("System follows the desktop light or dark preference when Qt can read it. Otherwise Light is used.", "muted", wrap=True))
        appearance.addStretch()

        folder_page = self._section("Paths")
        folder_form = QFormLayout()
        folder_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.path_fields = {}
        for key, title, hint in (
            ("source_directory", "Default source folder", "No default source"),
            ("destination_directory", "Default destination", "No default destination"),
            ("list_directory", "Game-list output folder", "Use the XDG data folder"),
        ):
            field = self.path_fields[key] = PathField(title, hint=hint)
            labeled(folder_form, title, field, buddy=field.edit)
        folder_page.addLayout(folder_form)
        folder_page.addWidget(label("Leave the game-list folder blank to use the default user data location.", "muted", wrap=True))
        folder_page.addStretch()

        systems = self._section("Game Systems")
        self.systems = SystemsPage(store.path, store.preferences.systems())
        systems.addWidget(self.systems, 1)

        dependencies = self._section("Dependencies")
        self.dependencies = DependenciesPage()
        dependency_scroll = QScrollArea()
        dependency_scroll.setFrameShape(QFrame.Shape.NoFrame)
        dependency_scroll.setWidgetResizable(True)
        dependency_scroll.setWidget(self.dependencies)
        dependencies.addWidget(dependency_scroll)

        about = self._section("About")
        artwork = label("")
        artwork.setPixmap(icon.pixmap(QSize(64, 64), self.devicePixelRatioF()))
        artwork.setAccessibleName("Original RP cartridge icon")
        about.addWidget(artwork)
        about.addWidget(label(APP_NAME, "section"))
        about.addWidget(label("Prepare. Convert. Organize.", "muted", wrap=True))
        about.addWidget(label(f"Version {__version__}"))
        about.addWidget(label(RELEASE_STATUS, "muted"))
        about.addWidget(label("Developed by StaleUser0101", wrap=True))
        about.addWidget(label("Copyright © 2026 StaleUser0101", wrap=True))
        about.addWidget(label("Licensed under the MIT License", wrap=True))
        repository = label('<a href="https://github.com/StaleUser0101/RomPrepper">GitHub Repository</a>')
        repository.setTextFormat(Qt.TextFormat.RichText)
        repository.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        repository.setOpenExternalLinks(True)
        about.addWidget(repository)
        about.addStretch()

        self.message = label("", "error", wrap=True)
        self.message.hide()
        body.addWidget(self.message)
        footer = QHBoxLayout()
        reset = QPushButton("Restore defaults…")
        reset.clicked.connect(self._reset)
        footer.addWidget(reset)
        footer.addStretch()
        apply = QPushButton("Save settings")
        apply.setProperty("primary", True)
        apply.clicked.connect(self.save)
        footer.addWidget(apply)
        body.addLayout(footer)
        self.sections.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.sections.setCurrentRow(0)
        self.load_controls()
        self.appearance.currentTextChanged.connect(self._appearance)

    def _section(self, title):
        section, layout = panel(title)
        self.sections.addItem(title)
        self.stack.addWidget(section)
        return layout

    def load_controls(self):
        prefs = self.store.preferences
        self.remember_folders.setChecked(prefs.remember_folders)
        self.remember_size.setChecked(prefs.remember_size)
        self.remember_tool.setChecked(prefs.remember_tool)
        self.startup.setCurrentIndex(self.startup.findData(prefs.startup_tool))
        self.appearance.setCurrentText(prefs.appearance)
        for key, field in self.path_fields.items():
            field.set_value(getattr(prefs, key))
        self.dependencies.load_paths(prefs.executable_paths)

    def _appearance(self, mode):
        self.store.preferences.appearance = mode
        self.appearance_changed.emit(mode)

    def _report(self, message):
        self.message.setText(message)
        self.message.setVisible(bool(message))

    def _values(self):
        return {
            "remember_folders": self.remember_folders.isChecked(),
            "remember_size": self.remember_size.isChecked(),
            "remember_tool": self.remember_tool.isChecked(),
            "startup_tool": self.startup.currentData(),
            "executable_paths": self.dependencies.paths(),
            **{key: field.value() for key, field in self.path_fields.items()},
        }

    def has_unapplied_changes(self):
        prefs = self.store.preferences
        return self.systems.is_dirty() or any(
            getattr(prefs, key) != value for key, value in self._values().items()
        )

    def save(self):
        if not all(absolute_path(field.value()) for field in self.path_fields.values()):
            self._report("Enter absolute folder paths or leave the fields blank.")
            return False
        if not all(absolute_path(path, False) for path in self.dependencies.paths().values()):
            self._report("Enter absolute executable paths or leave the fields blank.")
            return False
        previous = self.store.preferences
        prefs = deepcopy(previous)
        values = self._values()
        systems_changed = self.systems.is_dirty()
        if systems_changed:
            try:
                prefs.game_systems = encode_systems(self.systems.draft)
            except ValueError as error:
                self._report(str(error))
                return False
        for key, value in values.items():
            setattr(prefs, key, value)
        if not prefs.remember_folders:
            prefs.last_folders.clear()
        if not prefs.remember_size:
            prefs.window_size.clear()
        if not prefs.remember_tool:
            prefs.last_tool = Preferences().last_tool
        self.store.preferences = prefs
        if not self._persist():
            self.store.preferences = previous
            return False
        if systems_changed:
            self.systems.mark_saved()
        self.preferences_applied.emit()
        return True

    def _persist(self, *, reset=False):
        try:
            self.store.save(reset=reset)
        except OSError as error:
            self._report(f"Could not save settings. {error.strerror or error}")
            return False
        self._report("")
        return True

    def _reset(self):
        answer = QMessageBox.question(
            self, "Restore default preferences",
            "Restore General, Appearance, Paths and Dependencies defaults? Remembered folders, window size and tool will be cleared. Game systems will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        previous = self.store.preferences
        self.store.preferences = Preferences(game_systems=previous.game_systems)
        if not self._persist(reset=True):
            self.store.preferences = previous
            return
        self.load_controls()
        self.reset_done.emit()
        self.preferences_applied.emit()
