"""Main window, persistent sidebar and session preferences."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QStackedWidget, QVBoxLayout, QWidget,
)

from . import APP_NAME, __version__
from .catalog import DISC_TOOLS, FILE_TOOLS, TOOLS
from .config import DEFAULT_SIZE, MINIMUM_SIZE
from .navigation_icons import navigation_icon
from .settings_page import SettingsPage
from .processing.operations import OperationManager
from .theme import Theme
from .tools import build_tools, update_extract_systems
from .widgets import label


class MainWindow(QMainWindow):
    def __init__(self, store, paths):
        super().__init__()
        self.store = store
        self.operations = OperationManager(self)
        self._closing_after_operation = False
        self.operations.finished.connect(self._operation_finished)
        app = QApplication.instance()
        self.theme = Theme(app, self)
        self.theme.set_mode(store.preferences.appearance)
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.setWindowIcon(app.windowIcon())
        self.setMinimumSize(*MINIMUM_SIZE)
        self._restore_size()
        self._first_paint = True

        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 15, 12, 14)
        side.setSpacing(12)
        layout.addWidget(sidebar)

        brand = QHBoxLayout()
        brand.setSpacing(7)
        artwork = label("")
        artwork.setPixmap(self.windowIcon().pixmap(QSize(42, 42), self.devicePixelRatioF()))
        artwork.setAccessibleName("Original RP cartridge icon")
        brand.addWidget(artwork)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        identity.addWidget(label(APP_NAME, "brand"))
        identity.addWidget(label(__version__, "muted"))
        brand.addLayout(identity)
        brand.addStretch()
        side.addLayout(brand)

        self.navigation = QListWidget()
        self.navigation.setProperty("nav", True)
        self.navigation.setAccessibleName("Application navigation")
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation.setIconSize(QSize(17, 17))
        self.navigation.setSpacing(2)
        side.addWidget(self.navigation, 1)

        workspace_container = QWidget()
        workspace_container.setObjectName("workspace")
        workspace_layout = QVBoxLayout(workspace_container)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.setSpacing(0)
        self.notice = label(store.warning, "warning", wrap=True)
        self.notice.setContentsMargins(25, 8, 25, 2)
        self.notice.setVisible(bool(store.warning))
        workspace_layout.addWidget(self.notice)
        self.stack = QStackedWidget()
        workspace_layout.addWidget(self.stack, 1)
        layout.addWidget(workspace_container, 1)

        self.tools = build_tools(self.operations, paths)
        for tool in self.tools.values():
            tool.connect_preferences(store, paths)
        self.settings = SettingsPage(store, paths, self.windowIcon())
        self.settings.appearance_changed.connect(self.theme.set_mode)
        self._applied_systems = None
        self._applied_executables = store.preferences.executable_paths.copy()
        self.settings.preferences_applied.connect(self._apply_preferences)
        self._reload_systems()
        self.settings.reset_done.connect(self._reset_session)
        self.items = {}
        self.pages = {}
        self._group("FILE MANAGEMENT")
        self._add_group(FILE_TOOLS)
        self._group("DISC TOOLS")
        self._add_group(DISC_TOOLS)
        self._group("APPLICATION")
        self._add_page("settings", "Settings", self.settings)
        self.navigation.currentItemChanged.connect(self._navigate)
        prefs = store.preferences
        self.current_tool = prefs.last_tool if prefs.remember_tool else prefs.startup_tool
        self.navigation.setCurrentItem(self.items[self.current_tool])
        self.navigation.setFocus()

    def _restore_size(self):
        prefs = self.store.preferences
        width, height = prefs.window_size if prefs.remember_size and prefs.window_size else DEFAULT_SIZE
        screen = self.screen()
        if screen:
            available = screen.availableGeometry()
            width = min(width, available.width())
            height = min(height, available.height())
        self.resize(max(width, MINIMUM_SIZE[0]), max(height, MINIMUM_SIZE[1]))
        self.initial_size = self.size()

    def _group(self, name):
        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setSizeHint(QSize(180, 29))
        self.navigation.addItem(item)
        item.setText(name)
        font = QFont(item.font())
        font.setPixelSize(11)
        font.setBold(True)
        item.setFont(font)

    def _add_group(self, tools):
        for key, title in tools:
            self._add_page(key, title, self.tools[key].page)

    def _add_page(self, key, title, widget):
        item = QListWidgetItem(navigation_icon(key), title)
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.navigation.addItem(item)
        self.items[key] = item
        self.pages[key] = widget
        self.stack.addWidget(widget)

    def _navigate(self, item, _previous):
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        if key in self.pages:
            self.stack.setCurrentWidget(self.pages[key])
            if key in TOOLS:
                self.current_tool = key

    def _reload_systems(self):
        systems = tuple(self.settings.systems.saved)
        if systems != self._applied_systems:
            self._applied_systems = systems
            update_extract_systems(self.tools["extract"], systems)

    def _apply_preferences(self):
        self._reload_systems()
        executables = self.store.preferences.executable_paths
        for tool, dependency in (("extract", "sevenzip"), ("chd", "chdman"), ("iso", "bchunk")):
            if executables.get(dependency) != self._applied_executables.get(dependency):
                self.tools[tool].dependency_changed()
        self._applied_executables = executables.copy()
        for tool in self.tools.values():
            tool.reload_paths()
        self.notice.setText(self.store.warning)
        self.notice.setVisible(bool(self.store.warning))

    def _reset_session(self):
        self._restore_size()
        self.current_tool = self.store.preferences.startup_tool
        for tool in self.tools.values():
            tool.reset_paths()

    def paintEvent(self, event):
        if self._first_paint:
            # The compositor may assign a tile before the initial paint.
            self.initial_size = self.size()
            self._first_paint = False
        super().paintEvent(event)

    def _operation_finished(self, _result):
        if self._closing_after_operation:
            self._closing_after_operation = False
            self.close()

    def shutdown_workers(self):
        self.operations.shutdown()
        self.settings.dependencies.shutdown()

    def closeEvent(self, event):
        if self.operations.active:
            self._closing_after_operation = True
            self.operations.cancel()
            event.ignore()
            return
        # Commit any folder edit still focused when the user closes the window.
        focus = self.focusWidget()
        if focus:
            focus.clearFocus()
        if self.settings.has_unapplied_changes():
            choice = QMessageBox.question(
                self, "Unsaved settings", "Save changes to settings before closing?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if choice == QMessageBox.StandardButton.Cancel or (
                choice == QMessageBox.StandardButton.Save and not self.settings.save()
            ):
                event.ignore()
                return
        prefs = self.store.preferences
        if prefs.remember_tool:
            prefs.last_tool = self.current_tool
        size = self.normalGeometry().size() if self.isMaximized() or self.isFullScreen() else self.size()
        if (prefs.remember_size and size != self.initial_size
                and size.width() >= MINIMUM_SIZE[0] and size.height() >= MINIMUM_SIZE[1]):
            prefs.window_size = [size.width(), size.height()]
        try:
            self.store.save()
        except OSError as error:
            answer = QMessageBox.question(
                self, "Preferences could not be saved",
                f"{error.strerror or error}\n\nClose and discard unsaved preference changes?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.shutdown_workers()
        super().closeEvent(event)
