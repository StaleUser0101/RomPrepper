"""Dependency preferences and asynchronous availability display."""

import logging

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from .dependencies import UTILITIES, Availability, detect, detect_archive_readers
from .processing.cancellation import Cancellation, Cancelled
from .widgets import PathField, label

LOG = logging.getLogger("romprepper.dependencies")


class ProbeSignals(QObject):
    finished = Signal(object, object)


class Probe(QRunnable):
    def __init__(self, paths, cancellation, signals):
        super().__init__()
        self.paths = paths
        self.cancellation = cancellation
        self.signals = signals

    def run(self):
        try:
            result = (*detect_archive_readers(self.cancellation), *detect(self.paths, self.cancellation))
        except Cancelled:
            result = ()
        except Exception as error:
            LOG.warning("Dependency check failed (%s)", type(error).__name__)
            result = ()
        self.signals.finished.emit(self.cancellation, result)


class DependenciesPage(QWidget):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.statuses = {}
        self.results = {}
        self._token = None
        self._checked = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = ProbeSignals(self)
        self._signals.finished.connect(self._show_results, Qt.ConnectionType.QueuedConnection)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for key, title in (("zip", "Python ZIP support · ZIP inspection and extraction"),
                           ("libarchive", "libarchive · Required for 7z inspection and extraction")):
            layout.addWidget(label(title, "section", wrap=True))
            self.statuses[key] = label("Not checked", "muted", wrap=True)
            layout.addWidget(self.statuses[key])
        layout.addWidget(label("ZIP extraction and intact archive copying are available without libarchive "
                               "or the 7-Zip executable.", "muted", wrap=True))
        for utility in UTILITIES:
            layout.addWidget(label(f"{utility.name} · {utility.purpose}", "section", wrap=True))
            status = self.statuses[utility.key] = label("Not checked", "muted", wrap=True)
            status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(status)
            field = self.fields[utility.key] = PathField(
                f"{utility.name} executable", file_filter="All files (*)", hint="Automatic detection"
            )
            field.edit.textChanged.connect(lambda _text, key=utility.key: self._changed(key))
            layout.addWidget(field)

        self.recheck = QPushButton("Recheck dependencies")
        self.recheck.clicked.connect(self.refresh)
        layout.addWidget(self.recheck)
        automatic = QPushButton("Restore automatic detection")
        automatic.clicked.connect(lambda: self.load_paths({}))
        layout.addWidget(automatic)
        layout.addWidget(label("Use Save settings to keep executable overrides.", "muted", wrap=True))
        layout.addWidget(label(
            "For 7z decoding, install a current libarchive providing libarchive.so.13.",
            "muted", wrap=True,
        ))
        layout.addStretch()

    def paths(self):
        return {key: field.value() for key, field in self.fields.items() if field.value()}

    def load_paths(self, paths):
        if paths == self.paths():
            return
        for key, field in self.fields.items():
            field.set_value(paths.get(key, ""))
        if self.isVisible():
            self.refresh()

    def _changed(self, key):
        if self._token is not None:
            self._token.cancel()
            self._token = None
            self.recheck.setEnabled(True)
            self.results.clear()
            for status in self.statuses.values():
                status.setText("Recheck required")
        self._checked = False
        self.statuses[key].setText("Recheck required")
        self.results.pop(key, None)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._checked and self._token is None:
            self.refresh()

    def refresh(self):
        if self._token is not None:
            return
        self._token = Cancellation()
        self.recheck.setEnabled(False)
        for status in self.statuses.values():
            status.setText("Checking…")
        self._pool.start(Probe(self.paths(), self._token, self._signals))

    @Slot(object, object)
    def _show_results(self, token, results):
        if token is not self._token:
            return
        self._token = None
        self._checked = bool(results)
        self.recheck.setEnabled(True)
        self.results = {result.key: result for result in results}
        for key, status in self.statuses.items():
            result = self.results.get(key)
            if result is None:
                status.setText("Check did not complete. Recheck to retry.")
                continue
            title = result.status.value
            if key == "sevenzip" and result.status is Availability.MISSING:
                title = "Optional — not installed"
            if key == "sevenzip" and result.status is not Availability.AVAILABLE:
                title += " · Built-in archive verification still runs"
            if result.version:
                title = f"{title} · {result.version}"
            status.setText("\n".join(filter(None, (title, result.path, result.detail))))

    def shutdown(self):
        if self._token is not None:
            self._token.cancel()
            self._token = None
        self._pool.waitForDone()
