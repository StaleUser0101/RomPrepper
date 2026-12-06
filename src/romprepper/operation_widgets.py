"""Reusable, engine-independent operation status and report controls."""

from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEvent, QRect, QStringListModel, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QListView, QMessageBox, QPlainTextEdit, QProgressBar, QTabWidget,
    QPushButton, QVBoxLayout, QWidget,
)

from .processing.cancellation import Cancellation
from .processing.files import UnsafePath
from .processing.operations import State, export_result
from .widgets import label


def confirm_output_replacement(parent, kind, path):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(f"Replace {kind}?")
    dialog.setIcon(QMessageBox.Icon.Question)
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(f"Replace the {kind} at {path}?")
    dialog.setInformativeText("The previous file will be preserved for recovery beside the output. "
                              "Cancel to choose another filename.")
    dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
    dialog.setEscapeButton(QMessageBox.StandardButton.Cancel)
    return dialog.exec() == QMessageBox.StandardButton.Yes


def export_operation_report(parent, result):
    filename, _ = QFileDialog.getSaveFileName(
        parent, "Export operation report", "romprepper-report.json", "JSON reports (*.json)",
        options=QFileDialog.Option.DontConfirmOverwrite,
    )
    if not filename:
        return

    try:
        recovery = []
        export_result(
            result, filename, Cancellation(), on_recovery=recovery.append,
            confirm_replace=lambda path: confirm_output_replacement(parent, "report", path),
        )
        if recovery:
            QMessageBox.information(parent, "Report replaced", f"Previous report preserved at {recovery[0]}")
    except (OSError, UnsafePath) as error:
        QMessageBox.warning(parent, "Report could not be saved", str(error))


def _read_only(name, content=""):
    view = QPlainTextEdit(content)
    view.setAccessibleName(name)
    view.setReadOnly(True)
    view.setTabChangesFocus(True)
    return view


class ProcessingResultDialog(QDialog):
    def __init__(self, parent, result, activity, *, action, destination=None, context=(),
                 summary=None, show_generic_counts=False, detail_name="Processing details"):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        parent.installEventFilter(self)
        self.setWindowTitle(f"{action} — {result.state.value}")
        short = result.state is State.COMPLETED and not getattr(result, "deleted_sources", ())
        width, height = (590, 350) if short else (640, 420)
        screen = parent.screen().availableGeometry()
        self.resize(min(width, screen.width()), min(height, screen.height()))
        layout = QVBoxLayout(self)
        layout.addWidget(label(result.state.value, "section"))
        counts = (f"Elapsed {result.elapsed:.1f} s", *context)
        layout.addWidget(label(" · ".join(counts), wrap=True))
        recoveries = getattr(result, "recoveries", ())
        summary = result.summary if summary is None else summary
        if summary:
            summary_label = label(summary, wrap=True)
            margins = layout.contentsMargins()
            available = self.width() - margins.left() - margins.right()
            if summary_label.minimumSizeHint().width() > available:
                # A long unbroken path can otherwise dictate the dialog's width.
                # Scroll and copy the exact original text in the read-only view.
                summary_label.deleteLater()
                summary_view = _read_only("Operation summary", summary)
                summary_view.setMaximumHeight(100)
                layout.addWidget(summary_view)
            else:
                layout.addWidget(summary_label)
        issues = f"{len(result.warnings):,} warnings · {len(result.errors):,} errors"
        if show_generic_counts:
            issues = f"{len(result.completed):,} copied · {len(result.skipped):,} skipped · {issues}"
        layout.addWidget(label(issues, wrap=True))

        tabs = QTabWidget()
        tabs.setAccessibleName("Result details and activity")
        tabs.setMinimumHeight(112)
        sections = []
        for title, messages in (("Errors", result.errors), ("Warnings", result.warnings), ("Skipped", result.skipped), ("Verification", getattr(result, "verification", ())), ("Permanently deleted", getattr(result, "deleted_sources", ())),
                                ("Sources not deleted", getattr(result, "kept_sources", ()))):
            if messages:
                lines = [title, *messages[:100]]
                if len(messages) > 100:
                    lines.append(f"{len(messages) - 100:,} more in the exported report.")
                sections.append("\n".join(lines))
        if sections:
            tabs.addTab(_read_only(detail_name, "\n\n".join(sections)), "Details")
        if activity:
            tabs.addTab(_read_only("Operation activity", activity), "Activity log")
        else:
            tabs.addTab(_read_only("Operation activity", "No activity recorded."), "Activity log")
        for title, paths in (("Recovery", recoveries), ("Source recovery", getattr(result, "source_recoveries", ()))):
            if not paths:
                continue
            container = QWidget()
            recovery_layout = QVBoxLayout(container)
            files = QListView()
            files.setAccessibleName("Recovery file paths")
            files.setModel(QStringListModel(paths, files))
            files.setCurrentIndex(files.model().index(0, 0))
            files.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
            recovery_layout.addWidget(files)
            open_recovery = QPushButton("Open recovery folder")
            open_recovery.clicked.connect(
                lambda _checked=False, files=files: self._open_folder(Path(files.currentIndex().data()).parent)
                if files.currentIndex().isValid() else None
            )
            recovery_layout.addWidget(open_recovery, alignment=Qt.AlignmentFlag.AlignRight)
            tabs.addTab(container, title)
        layout.addWidget(tabs, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        export = buttons.addButton("Export report…", QDialogButtonBox.ButtonRole.ActionRole)
        export.clicked.connect(lambda: export_operation_report(self, result))
        if destination is not None and result.completed:
            open_output = buttons.addButton("Open destination folder", QDialogButtonBox.ButtonRole.ActionRole)
            open_output.clicked.connect(lambda: self._open_folder(destination))
        if buttons.sizeHint().width() + layout.contentsMargins().left() + layout.contentsMargins().right() > self.width():
            buttons.setOrientation(Qt.Orientation.Vertical)
        layout.addWidget(buttons)
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setDefault(True)
        close.setFocus()

    def eventFilter(self, watched, event):
        if watched is self.parentWidget() and event.type() == QEvent.Type.Hide:
            self.reject()
        return super().eventFilter(watched, event)

    def _open_folder(self, path):
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "Folder unavailable", f"Could not open {path}.")


class MovingProgressBar(QProgressBar):
    """Paint a moving segment for busy stages instead of the platform's full-width fill."""

    def __init__(self):
        super().__init__()
        self._phase = 0
        self._timer = QTimer(self, interval=35)
        self._timer.timeout.connect(self._animate)

    def _animate(self):
        self._phase = (self._phase + 2) % 100
        self.update()

    def paintEvent(self, event):
        if self.maximum() != 0:
            self._timer.stop()
            super().paintEvent(event)
            return
        if not self._timer.isActive():
            self._timer.start()
        painter = QPainter(self)
        area = self.rect().adjusted(0, 2, 0, -2)
        painter.fillRect(area, self.palette().mid())
        width = max(1, area.width() // 4)
        left = area.x() + (area.width() - width) * (50 - abs(self._phase - 50)) // 50
        painter.fillRect(QRect(left, area.y(), width, area.height()), self.palette().highlight())

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


class OperationPanel(QWidget):
    def __init__(self, manager, parent=None, *, compact=False, moving_progress=False, file_progress=False):
        super().__init__(parent)
        self.manager = manager
        self.compact = compact
        self.file_progress = file_progress
        if file_progress:
            self._elapsed = QElapsedTimer()
            self._timing_details = ""
            self._clock = QTimer(self, interval=100)
            self._clock.timeout.connect(self._update_elapsed)
        self.result = None
        layout = QVBoxLayout(self)
        self.status = label(manager.state.value, "section")
        self.current = label("", "muted", wrap=True)
        self.timing = label("", "muted", wrap=True)
        self.counts = label("", wrap=True)
        self.summary = label("", wrap=True)
        self.progress = MovingProgressBar() if moving_progress else QProgressBar()
        self.progress.setAccessibleName("Operation progress")
        self.log = _read_only("Operation activity")
        self.log.document().setMaximumBlockCount(200)
        for widget in (self.status, self.current, self.progress, self.timing, self.log, self.counts, self.summary):
            layout.addWidget(widget)
        actions = QHBoxLayout()
        actions.addStretch()
        if compact:
            self.log.hide()
            activity = QPushButton("Activity log")
            activity.setCheckable(True)
            activity.toggled.connect(self.log.setVisible)
            actions.addWidget(activity)
        self.cancel = QPushButton("Cancel operation")
        self.export = QPushButton("Export report…")
        actions.addWidget(self.cancel)
        actions.addWidget(self.export)
        layout.addLayout(actions)
        self.cancel.clicked.connect(manager.cancel)
        self.export.clicked.connect(self._export)
        manager.state_changed.connect(self._state_changed)
        manager.progress_changed.connect(self._progress_changed)
        manager.activity.connect(self.log.appendPlainText)
        manager.finished.connect(self._finished)
        self.export.setEnabled(False)
        self._state_changed(manager.state)

    def _state_changed(self, state):
        if self.file_progress:
            if state in (State.PLANNING, State.RUNNING):
                self._timing_details = ""
                self._elapsed.start()
                self._clock.start()
            elif not self.manager.active:
                self._clock.stop()
        self.status.setText(state.value)
        self.cancel.setEnabled(state in (State.PLANNING, State.RUNNING))
        if self.compact:
            self.cancel.setVisible(self.manager.active)
            self.current.setVisible(self.manager.active)
            self.export.hide()
        if state in (State.PLANNING, State.RUNNING):
            self.result = None
            self.export.setEnabled(False)
            for widget in (self.current, self.timing, self.counts, self.summary, self.log):
                widget.clear()
            self.progress.setRange(0, 0)
            self.progress.setAccessibleDescription("")
        elif state is not State.CANCELLING:
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 100)
                self.progress.setValue(0)
        self.progress.setVisible(self.manager.active or (not self.compact and self.progress.value() > 0))

    def _progress_changed(self, progress):
        fraction = progress.fraction
        self.progress.setRange(0, 0 if fraction is None else 100)
        if fraction is not None:
            self.progress.setValue(int(fraction * 100))
        self.current.setText(progress.current)
        if self.progress.accessibleDescription() != progress.current:
            self.progress.setAccessibleDescription(progress.current)
        details = ""
        if progress.total_bytes is not None:
            details += f" · {progress.bytes:,} / {progress.total_bytes:,} bytes"
        if progress.total_items is not None and (self.file_progress or progress.total_bytes is not None):
            details += f" · {progress.items:,} / {progress.total_items:,} files"
        if progress.remaining is not None:
            details += f" · About {progress.remaining:.1f} s remaining"
        if self.file_progress:
            self._timing_details = details
            self._update_elapsed()
        else:
            self.timing.setText(f"Elapsed {progress.elapsed:.1f} s{details}")

    def _update_elapsed(self):
        self.timing.setText(f"Elapsed {self._elapsed.elapsed() / 1000:.1f} s{self._timing_details}")

    def _finished(self, result):
        self.result = result
        self.timing.setText(f"Elapsed {result.elapsed:.1f} s")
        self.counts.setText(f"{len(result.completed)} completed · {len(result.skipped)} skipped · "
                            f"{len(result.warnings)} warnings · {len(result.errors)} errors")
        summary = result.summary or result.state.value
        if self.compact and result.errors:
            summary += "\n" + result.errors[0]
        self.summary.setText(summary)
        for message in (*result.warnings, *result.errors):
            self.log.appendPlainText(message)
        self.export.setEnabled(True)
        self.export.show()

    def _export(self):
        export_operation_report(self, self.result)
