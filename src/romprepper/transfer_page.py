"""Responsive Game Transfer workspace and selection model."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QMessageBox, QPushButton, QSizePolicy, QStyle, QTableView,
    QToolButton, QVBoxLayout, QWidget,
)

from .operation_widgets import OperationPanel, ProcessingResultDialog, _read_only, confirm_output_replacement
from .processing.cancellation import Cancellation
from .processing.files import UnsafePath, absolute
from .processing.game_transfer import (
    TransferOptions, TransferPlan, TransferResult, conflicting_paths, execute_transfer, export_missing, prepare_transfer,
)
from .processing.operations import State
from .tools import ToolForm
from .widgets import label


def _size(value):
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    for unit in units[:-1]:
        if value < 1024:
            return f"{value:g} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} {units[-1]}"


class TransferModel(QAbstractTableModel):
    selection_changed = Signal()
    headers = ("Matching file / request", "Status", "Destination", "Size")

    def __init__(self, parent):
        super().__init__(parent)
        self.plan = None
        self.missing = ()
        self.selected = set()

    def reset(self, plan=None):
        self.beginResetModel()
        self.plan = plan
        self.missing = plan.missing if plan else ()
        self.selected = plan.initial_selection if plan else set()
        self.endResetModel()
        self.selection_changed.emit()

    def reset_selection(self, selected):
        self.selected = selected
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or not self.plan else len(self.plan.candidates) + len(self.missing)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return None

    def candidate(self, row):
        if self.plan and 0 <= row < len(self.plan.candidates):
            return self.plan.candidates[row]
        return None

    def status(self, candidate):
        if candidate.entry.issue:
            return "Protected" if candidate.entry.issue == "Existing file protected" else "Invalid"
        if candidate.conflict:
            return "Conflict"
        if any(len(self.plan.matches[group]) > 1 for group in candidate.groups):
            return "Ambiguous"
        return "Replace" if candidate.replacement else "Match"

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not self.plan:
            return None
        row, column = index.row(), index.column()
        candidate = self.candidate(row)
        if role == Qt.ItemDataRole.CheckStateRole:
            if column == 0 and candidate and not candidate.entry.issue:
                return Qt.CheckState.Checked if row in self.selected else Qt.CheckState.Unchecked
            return None
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return None
        if candidate:
            values = (candidate.entry.request.source.name, self.status(candidate), str(candidate.path),
                      _size(candidate.entry.source.size))
        else:
            values = (self.missing[row - len(self.plan.candidates)], "Missing", "", "")
        return f"<qt>{escape(values[column])}</qt>" if role == Qt.ItemDataRole.ToolTipRole else values[column]

    def flags(self, index):
        flags = super().flags(index)
        candidate = self.candidate(index.row())
        if index.column() == 0 and candidate and not candidate.entry.issue:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid():
            return False
        candidate = self.candidate(index.row())
        if not candidate or candidate.entry.issue or index.column() != 0:
            return False
        checked = getattr(value, "value", value) == Qt.CheckState.Checked.value
        if checked:
            self.selected.add(index.row())
        else:
            self.selected.discard(index.row())
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()
        return True


def _confirm_replacements(parent, paths):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Replace destination files?")
    layout = QVBoxLayout(dialog)
    layout.addWidget(label(
        f"Selected for replacement: {len(paths):,}. Previous files will be preserved for recovery.", wrap=True,
    ))
    listing = _read_only("Affected destination paths", "\n".join(map(str, paths)))
    layout.addWidget(listing)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.Cancel)
    layout.addWidget(buttons)
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    cancel.setDefault(True)
    cancel.setFocus()
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    dialog.resize(550, 250)
    return dialog.exec() == QDialog.DialogCode.Accepted


class TransferResultDialog(ProcessingResultDialog):
    """Preserve Game Transfer's result counts and titles on the shared dialog."""

    def __init__(self, parent, result, activity, run):
        plan, selected = run
        context = []
        if plan is not None:
            context.extend((f"{len(plan.requests):,} requested", f"{selected:,} selected"))
            if not isinstance(result, TransferResult):
                context.append(f"{len(plan.missing):,} missing from preview")
        summary = result.summary
        if isinstance(result, TransferResult) and result.recoveries:
            summary = result.summary.splitlines()[0]
        super().__init__(
            parent, result, activity, action="Game Transfer" if plan else "Transfer preview",
            destination=plan.options.destination if plan else None, context=context, summary=summary,
            show_generic_counts=plan is not None and not isinstance(result, TransferResult),
            detail_name="Transfer details",
        )


class TransferForm(ToolForm):
    EMPTY_PREVIEW = "Preview the transfer to see matches and missing entries."

    def __init__(self, manager):
        super().__init__("transfer", "Match a CSV game list to local files and copy selected matches.",
                         "Transfer Games")
        self.manager = manager
        self.workspace_viewport = self.page.viewport()
        self.plan = None
        self._pending = None
        self.path("csv", "Game list CSV", file_filter="CSV files (*.csv)")
        self.path("source", "Source folder")
        self.path("destination", "Destination folder")
        self.recursive = self.option("Scan subfolders", True)
        self.preserve = self.option("Preserve folder structure")
        self.verify = self.option("Verify copied files", True)
        self.replace = self.option("Replace existing files")

        self._wide_counts = self._compact_counts = self.EMPTY_PREVIEW
        self._match_details = ""
        self.counts = label(self.EMPTY_PREVIEW, "muted", wrap=True)
        self.preview_layout.addWidget(self.counts)
        self.model = TransferModel(self.page)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAccessibleName("Transfer preview")
        self.table.setAccessibleDescription("Inclusion checkboxes are in the first column. Moving the current row does not change inclusion.")
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self._wide_row_height = self.table.verticalHeader().defaultSectionSize()
        self.table.horizontalHeader().setMinimumSectionSize(32)
        self.table.horizontalHeader().setDefaultSectionSize(105)
        for column in (0, 2):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setMinimumHeight(135)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview_layout.addWidget(self.table, 1)
        self.table_viewport = self.table.viewport()
        self.table_viewport.installEventFilter(self)
        self.table.selectionModel().currentChanged.connect(self._details)
        self.details_toggle = QToolButton()
        self.details_toggle.setText("Selected match details")
        self.details_toggle.setCheckable(True)
        self.details_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.details_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.details_toggle.toggled.connect(self._sync_details)
        self.details_toggle.hide()
        self.preview_layout.addWidget(self.details_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.details = _read_only("Selected match details")
        self.details.setMaximumHeight(self.details.fontMetrics().lineSpacing() * 5 + 14)
        self.details.hide()
        self.preview_layout.addWidget(self.details)
        selection = QHBoxLayout()
        self.select_all = QPushButton("Select clear matches")
        self.clear = QPushButton("Clear selection")
        self.select_all.clicked.connect(lambda: self.model.reset_selection(self.plan.initial_selection))
        self.clear.clicked.connect(lambda: self.model.reset_selection(set()))
        selection.addWidget(self.select_all)
        selection.addWidget(self.clear)
        selection.addStretch(1)
        self.preview_layout.addLayout(selection)

        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        footer_widget = QWidget()
        self.action_group = QBoxLayout(QBoxLayout.Direction.LeftToRight, footer_widget)
        self.action_group.setContentsMargins(0, 0, 0, 0)
        self.layout.removeItem(self.footer)
        self.footer.insertStretch(0)
        self.action_group.addLayout(self.footer)
        self.export_missing = QPushButton("Export Missing Games")
        self.action_group.addWidget(self.export_missing, alignment=Qt.AlignmentFlag.AlignRight)
        self.layout.addWidget(footer_widget)
        self.export_missing.clicked.connect(self._export)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._transfer)
        self.operation = OperationPanel(manager, self.page, compact=True)
        self.operation.log.setMaximumHeight(85)
        self.operation.hide()
        self.layout.addWidget(self.operation)

        for field in self.paths.values():
            field.edit.textChanged.connect(self._invalidate)
        for option in self.checkboxes:
            option.toggled.connect(self._invalidate)
        self.model.selection_changed.connect(self._sync)
        manager.state_changed.connect(self._state_changed)
        manager.finished.connect(self._finished)
        self._wide_spacing = self.layout.spacing()
        self._wide_form_spacing = self.form.verticalSpacing()
        self._compact_layouts = (
            self.inputs.layout(), self.options.layout(), self.preview_layout,
        )
        self._wide_layout_metrics = tuple(
            (layout.contentsMargins(), layout.spacing()) for layout in self._compact_layouts
        )
        self._adapt(self.workspace_viewport.width())
        self._sync()

    def reload_paths(self):
        super().reload_paths()
        self.paths["csv"].browse_directory = self.store.preferences.list_directory or str(self.app_paths.lists)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is getattr(self, "table_viewport", None):
            table = self.table
            metrics = table.fontMetrics()
            required = metrics.horizontalAdvance("M" * 43) + 210
            was_compact = table.isColumnHidden(2)
            compact = event.size().width() < required + (18 if was_compact else 0)
            if compact != was_compact:
                for column in (2, 3):
                    table.setColumnHidden(column, compact)
                if hasattr(self, "_compact_layouts"):
                    self._adapt(self.workspace_viewport.width())
                    self._refresh_preview_text()
            return False
        if event.type() == QEvent.Type.Resize and hasattr(self, "action_group") and watched is self.workspace_viewport:
            self._adapt(event.size().width())
        return super().eventFilter(watched, event)

    def _adapt(self, width):
        available = width - self.layout.contentsMargins().left() - self.layout.contentsMargins().right()
        compact = self.table.isColumnHidden(2)
        # The field minimum already budgets for Browse and a short editable path.
        text_room = self.page.fontMetrics().horizontalAdvance("M" * (8 if compact else 25))
        label_width = max(self.form.labelForField(field).sizeHint().width() for field in self.paths.values())
        field_width = max(field.minimumSizeHint().width() for field in self.paths.values())
        wrap = label_width + field_width + text_room + self.form.horizontalSpacing() + 30 > available
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows if wrap
                                   else QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setVerticalSpacing(4 if compact else self._wide_form_spacing)
        self.layout.setSpacing(7 if compact else self._wide_spacing)
        for panel_layout, (margins, spacing) in zip(self._compact_layouts, self._wide_layout_metrics):
            if compact:
                panel_layout.setContentsMargins(margins.left(), 8, margins.right(), 8)
            else:
                panel_layout.setContentsMargins(margins)
            panel_layout.setSpacing(5 if compact else spacing)
        indicator = self.table.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorHeight, widget=self.table)
        row_height = max(self.table.fontMetrics().height(), indicator) + 7
        self.table.verticalHeader().setDefaultSectionSize(row_height if compact else self._wide_row_height)
        buttons = (*self.actions, self.export_missing)
        needed = sum(button.sizeHint().width() for button in buttons) + 3 * self.action_group.spacing()
        self.action_group.setDirection(QBoxLayout.Direction.TopToBottom if needed > available
                                       else QBoxLayout.Direction.LeftToRight)
        primary_needed = sum(button.sizeHint().width() for button in self.actions) + self.footer.spacing()
        self.footer.setDirection(QBoxLayout.Direction.TopToBottom if primary_needed > available
                                 else QBoxLayout.Direction.LeftToRight)

    def _options(self):
        csv_path, source, destination = (absolute(self.paths[field].value()) for field in ("csv", "source", "destination"))
        return TransferOptions(csv_path, source, destination, self.recursive.isChecked(), self.preserve.isChecked(),
                               self.verify.isChecked(), self.replace.isChecked())

    def _refresh_preview_text(self):
        self.counts.setText(self._compact_counts if self.table.isColumnHidden(2) else self._wide_counts)
        self._sync_details()

    def _sync_details(self):
        selected = self.table.currentIndex().isValid()
        compact = self.table.isColumnHidden(2)
        expanded = self.details_toggle.isChecked()
        self.details_toggle.setText("Selected match details" if selected else "Preview statistics")
        self.details_toggle.setToolTip("Includes the complete preview totals and available storage.")
        self.details_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.details_toggle.setVisible(compact and self.plan is not None)
        self.details.setVisible((compact and self.plan is not None and expanded) or (not compact and selected))
        sections = [self._match_details] if selected else []
        if compact and self.plan is not None:
            sections.append(self._wide_counts)
        text = "\n\n".join(sections)
        if text != self.details.toPlainText():
            self.details.setPlainText(text)

    def _details(self, current, _previous):
        row = self.model.candidate(current.row())
        if row is None:
            self._match_details = ""
            if current.isValid():
                self._match_details = f"No source match for {self.model.data(self.model.index(current.row(), 0))}"
            self._sync_details()
            return
        details = [f"Source: {row.entry.request.source}", f"Destination: {row.path}",
                   f"Size: {_size(row.entry.source.size)}"]
        requests = tuple(dict.fromkeys(self.plan.requests[group] for group in row.groups))
        details.append("Requested: " + ", ".join(requests[:5]))
        if len(requests) > 5:
            details[-1] += f" and {len(requests) - 5:,} more"
        if row.entry.issue:
            details.append(row.entry.issue)
        if row.conflict:
            details.append("Select only a combination with distinct destination paths.")
        if any(len(self.plan.matches[group]) > 1 for group in row.groups):
            details.append("Multiple source candidates match this request. Check the files you want to copy.")
        if row.replacement:
            details.append("Replacing this file requires confirmation. Its previous version will be retained.")
        self._match_details = "\n".join(details)
        self._sync_details()

    def _sync(self):
        busy = self.manager.active
        for widget in (self.inputs, self.options, self.table):
            widget.setEnabled(not busy)
        try:
            self._options()
            valid = True
        except UnsafePath:
            valid = False
        self.actions[0].setEnabled(valid and not busy)
        self.export_missing.setEnabled(self.plan is not None and not busy)
        ready = self.plan is not None and self.manager.plan is self.plan and not busy
        self.select_all.setEnabled(ready and bool(self.plan.candidates))
        self.clear.setEnabled(ready and bool(self.model.selected))
        message = "" if valid else "Choose a CSV, source folder and destination folder."
        conflict = shortage = False
        if self.plan:
            chosen = [self.plan.candidates[index] for index in self.model.selected]
            conflict = bool(conflicting_paths(row.path for row in chosen))
            shortage = self.plan.shortage(self.model.selected)
            selected_size = sum(row.entry.source.size for row in chosen)
            allocated = sum(row.allocated for row in chosen)
            free = ", ".join(_size(value) for _, value in self.plan.capacity) or "Unavailable"
            self._wide_counts = (
                f"{len(self.plan.requests):,} requested · {self.matched:,} matched · {len(self.model.missing):,} missing · "
                f"{self.ambiguous:,} ambiguous · {self.plan.duplicates:,} duplicate requests\n"
                f"{len(chosen):,} selected · {_size(selected_size)} to copy · {_size(allocated)} estimated required\n"
                f"Available storage by filesystem: {free}"
            )
            counts = [f"{self.matched:,} matched"]
            for total, name in ((len(self.model.missing), "missing"), (self.ambiguous, "ambiguous"),
                                (self.protected, "protected")):
                if total:
                    counts.append(f"{total:,} {name}")
            self._compact_counts = " · ".join(counts) + f"\n{len(chosen):,} selected · {_size(allocated)} required"
            self._refresh_preview_text()
            if conflict:
                message = "Selected files have conflicting destinations. Clear one of the conflicting choices."
            elif shortage:
                message = "Insufficient destination storage for the current selection."
            elif self.plan.warnings and ready:
                message = self.plan.warnings[0]
        self.footer_status.setToolTip("\n".join(self.plan.warnings) if self.plan and self.plan.warnings else "")
        self.footer_status.setText(message)
        self.footer_status.setVisible(bool(message))
        self.actions[1].setEnabled(ready and bool(self.model.selected) and not (conflict or shortage))

    def _invalidate(self, *_):
        previous, self.plan = self.plan, None
        self.model.reset()
        self._match_details = ""
        self._wide_counts = self._compact_counts = self.EMPTY_PREVIEW
        self._refresh_preview_text()
        if not self.manager.active:
            self.operation.hide()
        if previous is not None:
            self.manager.discard_ready(previous)

    def _state_changed(self, state):
        if not self.manager.active:
            self.operation.hide()
        if state is State.READY and isinstance(self.manager.plan, TransferPlan):
            self._pending = None
            self.plan = self.manager.plan
            self.ambiguous = sum(len(matches) > 1 for matches in self.plan.matches)
            self.matched = sum(bool(matches) for matches in self.plan.matches)
            self.protected = sum(row.entry.issue == "Existing file protected" for row in self.plan.candidates)
            self.model.reset(self.plan)
        self._sync()

    def _finished(self, result):
        run, self._pending = self._pending, None
        parent = self.page.window()
        if run is not None and parent.isVisible():
            TransferResultDialog(parent, result, self.operation.log.toPlainText(), run).open()

    def _show_progress(self):
        self.operation.show()
        # Wait for the scroll area to incorporate the active controls into its geometry.
        QTimer.singleShot(0, self.page, lambda: self.page.ensureWidgetVisible(self.operation)
                          if self.operation.isVisible() else None)

    def _prepare(self):
        if self.actions[0].isEnabled():
            options = self._options()
            self._invalidate()
            self._pending = (None, 0)
            self._show_progress()
            self.manager.prepare(lambda token, report: prepare_transfer(options, token, report))

    def _transfer(self):
        if not self.actions[1].isEnabled():
            return
        plan = self.plan
        indices = tuple(sorted(self.model.selected))
        affected = tuple(plan.candidates[index].path for index in indices if plan.candidates[index].replacement)
        authorization = None
        if affected:
            if not _confirm_replacements(self.page, affected):
                return
            if self.plan is not plan or self.manager.plan is not plan or set(indices) != self.model.selected:
                return
            authorization = plan.authorize(replacements=affected)
        self._pending = (plan, len(indices))
        self._show_progress()
        self.manager.execute(lambda planned, token, report: execute_transfer(
            planned, indices, token, report, authorization=authorization,
        ), authorization)

    def _export(self):
        plan = self.plan
        if plan is None or self.manager.active:
            return
        initial = Path(self.paths["csv"].browse_directory or plan.options.csv_path.parent) / "missing-games.csv"
        filename, _ = QFileDialog.getSaveFileName(self.page, "Export missing games", str(initial),
                                                  "CSV files (*.csv)", QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        if not filename.lower().endswith(".csv"):
            filename += ".csv"
        recovered = []
        try:
            written = export_missing(
                plan, filename, Cancellation(), on_recovery=recovered.append,
                confirm_replace=lambda path: confirm_output_replacement(self.page, "missing-games CSV", path),
            )
        except (OSError, UnsafePath) as error:
            QMessageBox.warning(self.page, "Missing games could not be exported", str(error))
            return
        if written:
            message = f"Saved {len(plan.missing):,} missing entries to {filename}."
            if recovered:
                message += f"\nPrevious report preserved at {recovered[0]}"
            QMessageBox.information(self.page, "Missing games exported", message)
