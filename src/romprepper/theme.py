"""Shared Qt palettes and appearance policy."""

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QPalette

ACCENT = "#FDB602"
ACCENT_TEXT = "#191919"

THEMES = {
    "Light": {
        "background": "#FFFFFF", "surface": "#F5F6F8", "input": "#FFFFFF",
        "border": "#CED2DA", "text": "#20232A", "muted": "#515B6A",
        "hover": "#E9EBEF", "focus": "#865800", "selected": "#FFF0CB",
        "warning": "#724B00", "error": "#A82737", "selection_cue": "#865800",
        "progress_track": "#515B6A",
    },
    "Dark": {
        "background": "#1B1D23", "surface": "#22252D", "input": "#191B20",
        "border": "#424753", "text": "#F5F6F8", "muted": "#BBC2CF",
        "hover": "#30343E", "focus": "#FDB602", "selected": "#41331D",
        "warning": "#FFCF74", "error": "#FF9DA8", "selection_cue": "#FDB602",
        "progress_track": "#424753",
    },
}


class Theme(QObject):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.app = app
        self.mode = "System"
        self.effective = None
        app.styleHints().colorSchemeChanged.connect(self.refresh)

    def set_mode(self, mode):
        self.mode = mode
        self.refresh()

    def refresh(self, *_):
        effective = self.mode
        if effective == "System":
            effective = "Dark" if self.app.styleHints().colorScheme() == Qt.ColorScheme.Dark else "Light"
        if effective == self.effective:
            return
        self.effective = effective
        colors = THEMES[effective]
        palette = QPalette()
        roles = {
            "Window": "background", "Base": "input", "AlternateBase": "surface",
            "WindowText": "text", "Text": "text", "Button": "surface",
            "ButtonText": "text", "PlaceholderText": "muted", "ToolTipBase": "surface",
            "ToolTipText": "text", "Mid": "progress_track", "Link": "focus",
        }
        for role, key in roles.items():
            palette.setColor(getattr(QPalette.ColorRole, role), QColor(colors[key]))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(ACCENT_TEXT))
        for role in ("Text", "WindowText", "ButtonText"):
            palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(colors["muted"]))
        self.app.setPalette(palette)
        self.app.setStyleSheet(stylesheet(colors))


def stylesheet(colors):
    return """
QMainWindow, QScrollArea, QWidget#workspace { background: %(background)s; }
QWidget#sidebar { background: %(surface)s; border-right: 1px solid %(border)s; }
QFrame[panel="true"] { background: %(surface)s; border: 1px solid %(border)s; border-radius: 8px; }
QLabel[role="brand"] { font-size: 17px; font-weight: 700; }
QLabel[role="title"] { font-size: 28px; font-weight: 700; }
QLabel[role="section"] { font-size: 15px; font-weight: 700; }
QLabel[role="muted"], QLabel[role="group"] { color: %(muted)s; }
QLabel[role="group"] { font-size: 11px; font-weight: 700; }
QLabel[role="warning"] { color: %(warning)s; }
QLabel[role="error"] { color: %(error)s; }
QPushButton, QLineEdit, QComboBox, QListWidget {
    border: 1px solid %(border)s; border-radius: 5px; padding: 5px 9px;
    background: %(input)s; color: %(text)s; min-height: 21px;
}
QPushButton { background: %(surface)s; font-weight: 600; }
QPushButton:hover, QComboBox:hover { background: %(hover)s; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QListWidget:focus,
QToolButton:focus, QTableView:focus, QListView:focus, QPlainTextEdit:focus {
    border: 1px solid %(focus)s;
}
QCheckBox { spacing: 7px; border: 1px solid transparent; padding: 2px; }
QCheckBox:focus { border: 1px solid %(focus)s; border-radius: 4px; }
QPushButton[primary="true"]:enabled { background: #FDB602; color: #191919; }
QPushButton[primary="true"]:enabled:focus { border-color: #191919; }
QPushButton:disabled, QComboBox:disabled, QLineEdit:disabled {
    background: %(surface)s; color: %(muted)s;
}
QListWidget[nav="true"] {
    background: transparent; border: 1px solid transparent; padding: 0;
}
QListWidget[nav="true"]::item {
    padding: 7px 8px; border: 1px solid transparent; border-radius: 5px;
}
QListWidget[nav="true"]::item:hover { background: %(hover)s; }
QListWidget[nav="true"]::item:selected {
    color: %(text)s; background: %(selected)s; border-left: 3px solid %(selection_cue)s;
}
QListWidget[nav="true"]::item:focus { border: 1px solid %(focus)s; }
QListWidget#settingsCategories::item { border-left: 3px solid transparent; }
QListWidget#settingsCategories::item:focus { border-left: 3px solid %(focus)s; }
QListWidget#settingsCategories::item:selected { border-left: 3px solid %(selection_cue)s; }
""" % colors
