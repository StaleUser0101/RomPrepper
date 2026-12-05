"""Shared accessible layout, selectors and workspace widgets."""

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .config import absolute_path


def label(text, role=None, *, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if role:
        widget.setProperty("role", role)
    return widget


def panel(title):
    widget = QFrame()
    widget.setProperty("panel", True)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(15, 11, 15, 12)
    layout.setSpacing(8)
    layout.addWidget(label(title, "section"))
    return widget, layout


def workspace(title, description):
    page = QWidget()
    page.setObjectName("workspace")
    content = QVBoxLayout(page)
    content.setContentsMargins(23, 16, 23, 16)
    content.setSpacing(10)
    content.addWidget(label(title, "title"))
    content.addWidget(label(description, "muted", wrap=True))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(page)
    return scroll, content


class PathField(QWidget):
    path_changed = Signal(str)

    def __init__(self, title, *, file_filter=None, hint=""):
        super().__init__()
        self.title = title
        self.file_filter = file_filter
        self.browse_directory = ""
        self.edit = QLineEdit()
        self.edit.setAccessibleName(title)
        self.edit.setPlaceholderText(hint)
        self.edit.editingFinished.connect(self._edited)
        self.edit.textChanged.connect(
            lambda text: self.edit.setToolTip(f"<qt>{escape(text)}</qt>" if "<" in text or "&" in text else text)
        )
        browse = QPushButton("Browse…")
        browse.setAccessibleName(f"Browse for {title.lower()}")
        browse.clicked.connect(self._browse)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        layout.addWidget(self.edit, 1)
        layout.addWidget(browse)

    def _edited(self):
        self.path_changed.emit(self.edit.text())

    def _browse(self):
        current = self.edit.text()
        initial = current if absolute_path(current, False) else self.browse_directory
        if self.file_filter:
            selected, _ = QFileDialog.getOpenFileName(self, self.title, initial, self.file_filter)
        else:
            selected = QFileDialog.getExistingDirectory(self, self.title, initial)
        if selected:
            self.edit.setText(selected)
            self._edited()

    def value(self):
        return self.edit.text()

    def set_value(self, value):
        self.edit.setText(value)


def labeled(layout, title, widget, *, buddy=None):
    caption = label(title)
    caption.setBuddy(buddy or widget)
    if buddy is None:
        widget.setAccessibleName(title)
    layout.addRow(caption, widget)


def suggested_name(directory, extension):
    name = Path(directory).name if directory else ""
    return f"{name}.{extension}" if name else f"Folder name.{extension}"
