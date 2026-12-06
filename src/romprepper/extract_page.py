"""Responsive preview and shared processing results for Extract Files."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHeaderView, QHBoxLayout, QPushButton, QSizePolicy,
    QTableView, QToolButton,
)

from .operation_widgets import OperationPanel, ProcessingResultDialog, _read_only
from .processing.extract_files import ARCHIVES, ExtractOptions, ExtractPlan, execute_extract, prepare_extract
from .processing.files import UnsafePath, absolute
from .processing.operations import State
from .tools import ToolForm, describe_system
from .transfer_page import _confirm_replacements, _size
from .widgets import label


class ExtractModel(QAbstractTableModel):
    selection_changed = Signal()
    headers = ("Source file", "Status", "Action", "Outputs")

    def __init__(self, parent):
        super().__init__(parent)
        self.items = ()
        self.selected = set()

    def reset(self, plan=None):
        self.beginResetModel()
        self.items = plan.candidates if plan else ()
        self.selected = plan.initial_selection if plan else set()
        self.endResetModel()
        self.selection_changed.emit()

    def select(self, indices):
        self.selected = set(indices)
        if self.items:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, 0),
                                  [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 0 and not self.items[index.row()].issue:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        if role == Qt.ItemDataRole.CheckStateRole and self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable:
            return Qt.CheckState.Checked if index.row() in self.selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ToolTipRole:
            details = [str(item.source)]
            if item.issue:
                details.append(item.issue)
            if item.recovery_issue:
                details.append(f"Source kept: {item.recovery_issue}")
            elif item.original is not None:
                details.append("Eligible for permanent deletion if selected with permanent deletion enabled.")
            return "<qt>" + "<br>".join(map(escape, details)) + "</qt>"
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            issue = item.issue.casefold()
            if issue.startswith("protected"):
                status = "Protected"
            elif "conflict" in issue:
                status = "Conflict"
            elif "libarchive" in issue:
                status = "Unavailable"
            elif "unsupported" in issue:
                status = "Unsupported"
            else:
                status = "Invalid" if issue else "Replace" if any(output.replacement for output in item.outputs) else (
                    "Review" if item.warning else "Ready"
                )
            return (item.source.name, status, item.action, f"{len(item.outputs):,}")[index.column()]
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or not self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable:
            return False
        row = index.row()
        if getattr(value, "value", value) == Qt.CheckState.Checked.value:
            self.selected.add(row)
        else:
            self.selected.discard(row)
        self.dataChanged.emit(index, index, [role])
        self.selection_changed.emit()
        return True


class ExtractForm(ToolForm):
    def __init__(self, manager):
        super().__init__("extract", "Preview and safely process files for a game system.", "Process Files")
        self.manager = manager
        self.workspace_viewport = self.page.viewport()
        self.plan = self._pending = None
        self.system_definitions = {}
        self.system_selector = self.choices("Game system")
        self.system_selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.system_selector.setMinimumContentsLength(12)
        self.path("source", "Source folder")
        self.path("archive", "Individual archive", file_filter="Archives (*.zip *.7z)", hint="Optional ZIP or 7z")
        self.path("destination", "Destination root")
        self.system_info = label("", "muted")
        self.system_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.form.addRow(self.system_info)
        self.recursive = self.option("Scan subfolders")
        self.preserve = self.option("Preserve folders", True)
        self.preserve.setToolTip("Preserve archive member paths and source subfolders.")
        self.roms = self.option("Copy loose ROMs", True)
        self.roms.setToolTip("Copy supported uncompressed ROM files.")
        self.txt = self.option("Exclude extracted TXT", True)
        self.txt.setToolTip("Exclude TXT files from new extraction output.")
        self.replace_files = self.option("Replace existing files")
        # The permanent deletion option has its own row so the compact grid can
        # retain two columns for shorter choices in a half-screen tile.
        self.delete_sources = QCheckBox("Permanently delete source archives\nafter successful processing")
        self.options.layout().addWidget(self.delete_sources)
        self.delete_sources.setToolTip(
            "Deletion is permanent and requires successful processing and verification. "
            "Known shared files are protected. References outside the scanned directory "
            "cannot be reliably detected."
        )
        self.form.setVerticalSpacing(3)
        self.layout.setSpacing(7)
        for layout in (self.inputs.layout(), self.options.layout(), self.preview_layout):
            layout.setSpacing(5)
            layout.setContentsMargins(15, 8, 15, 8)

        self.summary = label("Preview files to see eligible inputs and planned output.", "muted", wrap=True)
        self.preview_layout.addWidget(self.summary)
        self.table = QTableView()
        self.model = ExtractModel(self.page)
        self.table.setModel(self.model)
        self.table.setAccessibleName("Extract Files preview")
        self.table.setAccessibleDescription("Inclusion checkboxes are in the first column. Moving the current row does not change inclusion.")
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height() + 7)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultSectionSize(98)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setMinimumHeight(120)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview_layout.addWidget(self.table, 1)
        self.table_viewport = self.table.viewport()
        self.table_viewport.installEventFilter(self)
        self.details_toggle = QToolButton()
        self.details_toggle.setText("Preview details")
        self.details_toggle.setCheckable(True)
        self.details_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.preview_layout.addWidget(self.details_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.details = _read_only("Planned destinations and archive details")
        self.details.setMaximumHeight(self.details.fontMetrics().lineSpacing() * 5 + 14)
        self.details.hide()
        self.preview_layout.addWidget(self.details)
        self.details_toggle.toggled.connect(self._details)
        self.table.selectionModel().currentChanged.connect(self._details)

        selection = QHBoxLayout()
        self.select = QPushButton("Select ready files")
        self.clear = QPushButton("Clear selection")
        self.select.clicked.connect(lambda: self.model.select(self.plan.initial_selection))
        self.clear.clicked.connect(lambda: self.model.select(()))
        selection.addWidget(self.select)
        selection.addWidget(self.clear)
        selection.addStretch(1)
        self.preview_layout.addLayout(selection)
        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        self.footer.insertStretch(0)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._execute)
        self.operation = OperationPanel(manager, self.page, compact=True, moving_progress=True, file_progress=True)
        self.operation.log.setMaximumHeight(85)
        self.operation.hide()
        self.layout.addWidget(self.operation)
        for field in self.paths.values():
            field.edit.textChanged.connect(self._inputs_changed)
        for option in self.checkboxes:
            option.toggled.connect(self._inputs_changed)
        self.delete_sources.toggled.connect(self._invalidate)
        self.system_selector.currentIndexChanged.connect(self.systems_changed)
        self.model.selection_changed.connect(self._sync)
        manager.state_changed.connect(self._state)
        manager.finished.connect(self._finished)
        self._sync()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is getattr(self, "table_viewport", None):
            compact = event.size().width() < self.table.fontMetrics().horizontalAdvance("M" * 47)
            self.table.setColumnHidden(2, compact)
            self.table.setColumnHidden(3, compact)
            return False
        if event.type() == QEvent.Type.Resize and hasattr(self, "details") and watched is self.workspace_viewport:
            try:
                options = self._options()
                self._destination_info(options, options.system.destination_under(options.destination))
            except (UnsafePath, ValueError):
                pass
        return super().eventFilter(watched, event)

    def systems_changed(self, *_):
        describe_system(self)
        self._inputs_changed()

    def _options(self):
        system = self.system_definitions.get(self.system_selector.currentData())
        if system is None:
            raise UnsafePath("Choose a game system")
        archive = self.paths["archive"].value()
        individual = absolute(archive) if archive else None
        source = self.paths["source"].value()
        if not source and individual:
            source = individual.parent
        return ExtractOptions(absolute(source), absolute(self.paths["destination"].value()), system, individual,
                              self.recursive.isChecked(), self.preserve.isChecked(), self.roms.isChecked(),
                              self.txt.isChecked(), self.replace_files.isChecked(),
                              self.store.preferences.executable_paths.get('sevenzip', '') if hasattr(self, 'store') else '',
                              delete_sources=self.delete_sources.isChecked())

    def _details(self, *_):
        expanded = self.details_toggle.isChecked() and self.plan is not None
        self.details_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.details.setVisible(expanded)
        if not expanded:
            return
        plan = self.plan
        checks = [f"Destination: {plan.root}", "Available destination storage: "
                  + (", ".join(_size(size) for _, size in plan.capacity) or "Unknown"),
                  f"Peak staging data for selection: {_size(max((plan.candidates[index].expanded for index in self.model.selected), default=0))}",
                  plan.backend]
        if plan.options.delete_sources:
            checks.append("Permanent deletion runs after successful, verified processing.")
            recovery_details = [
                f"Proposed permanent deletion: {item.source}" if item.original
                else f"Source kept: {item.source} — {item.recovery_issue}"
                for row, item in enumerate(plan.candidates)
                if (item.original and row in self.model.selected) or item.recovery_issue
            ]
            checks.extend(recovery_details[:100])
            if len(recovery_details) > 100:
                checks.append("More source deletion details are available in the preview row tooltips.")
        else:
            checks.append("Source archives are retained.")
        checks.extend(plan.warnings)
        index = self.table.currentIndex()
        if index.isValid():
            item = plan.candidates[index.row()]
            checks.extend((f"Source: {item.source}", f"Action: {item.action} · {item.source.suffix}"))
            checks.extend(message for message in (item.issue, item.warning) if message)
            checks.extend(f"{'Replace' if output.replacement else 'Output'}: {output.path}" for output in item.outputs[:100])
            checks.extend(f"Excluded TXT: {name}" for name in item.excluded[:100])
            checks.extend(f"Member: {name} · {_size(size)}" for name, size, directory in item.manifest[:100] if not directory)
            if len(item.manifest) > 100:
                checks.append(f"{len(item.manifest) - 100:,} more archive members")
        self.details.setPlainText("\n".join(checks))

    def _destination_info(self, options, destination):
        formats = ", ".join(options.system.extensions) or "Any format"
        prefix = f"{options.system.method.label} · {formats} · "
        metrics = self.system_info.fontMetrics()
        width = max(100, self.page.viewport().width() - 82)
        path = metrics.elidedText(str(destination), Qt.TextElideMode.ElideMiddle,
                                  max(60, width - metrics.horizontalAdvance(prefix)))
        self.system_info.setText(metrics.elidedText(prefix + path, Qt.TextElideMode.ElideRight, width))
        self.system_info.setToolTip(f"{prefix}{destination}")

    def _sync(self):
        busy = self.manager.active
        self.inputs.setEnabled(not busy)
        self.options.setEnabled(not busy)
        self.table.setEnabled(not busy)
        try:
            options = self._options()
            destination = options.system.destination_under(options.destination)
            self._destination_info(options, destination)
            valid = True
        except (UnsafePath, ValueError):
            valid = False
            system = self.system_definitions.get(self.system_selector.currentData())
            if system is not None:
                describe_system(self)
        ready = self.plan is not None and self.manager.plan is self.plan and not busy
        self.actions[0].setEnabled(valid and not busy)
        self.select.setEnabled(ready)
        self.clear.setEnabled(ready and bool(self.model.selected))
        self.details_toggle.setVisible(self.plan is not None)
        self._details()
        message = "" if valid else "Choose a system, source or archive, and destination root."
        shortage = False
        if self.plan is not None:
            shortage = self.plan.shortage(self.model.selected)
            items = self.plan.candidates
            archives = sum(item.source.suffix.casefold() in ARCHIVES for item in items)
            protected = sum(item.issue.startswith("Protected:") for item in items)
            selected_bytes = sum(items[index].allocated for index in self.model.selected)
            self.summary.setText(
                f"{archives:,} archives · {len(items) - archives:,} ROMs · {protected:,} protected\n"
                f"{len(self.model.selected):,} selected · {_size(selected_bytes)} output storage"
            )
            if self.plan.options.delete_sources:
                proposed = sum(items[index].original is not None for index in self.model.selected)
                self.summary.setText(self.summary.text() + f" · {proposed:,} proposed for permanent deletion")
            if shortage:
                message = "Insufficient storage for staged and published output."
            if not items and not message:
                message = "No supported files were found."
        self.footer_status.setText(message)
        self.footer_status.setVisible(bool(message))
        self.actions[1].setEnabled(ready and bool(self.model.selected) and not shortage)

    def dependency_changed(self):
        self._inputs_changed()
        self._sync()

    def _inputs_changed(self, *_):
        if self.delete_sources.isChecked():
            self.delete_sources.setChecked(False)
        else:
            self._invalidate()

    def _invalidate(self, *_):
        previous, self.plan = self.plan, None
        self.model.reset()
        self.summary.setText("Preview files to see eligible inputs and planned output.")
        if previous is not None:
            self.manager.discard_ready(previous)

    def _state(self, state):
        if not self.manager.active:
            self.operation.hide()
        if state is State.READY and isinstance(self.manager.plan, ExtractPlan):
            plan, self._pending = self.manager.plan, None
            try:
                current = self._options()
            except (UnsafePath, ValueError):
                current = None
            if current != plan.options:
                self.manager.discard_ready(plan)
                return
            self.plan = plan
            self.model.reset(plan)
        self._sync()

    def _prepare(self):
        if not self.actions[0].isEnabled():
            return
        options = self._options()
        self._invalidate()
        self._pending = ("Extract Files preview", None)
        self.operation.show()
        self.manager.prepare(lambda token, report: prepare_extract(options, token, report))

    def _execute(self):
        if not self.actions[1].isEnabled():
            return
        plan, selection = self.plan, tuple(sorted(self.model.selected))
        paths = tuple(output.path for index in selection for output in plan.candidates[index].outputs
                      if output.replacement)
        if paths and not _confirm_replacements(self.page, paths):
            self.delete_sources.setChecked(False)
            return
        if (self.plan is not plan or self.manager.plan is not plan or set(selection) != self.model.selected
                or plan.options != self._options()):
            return
        authorization = plan.authorize(replacements=paths) if paths else None
        source_approval = plan.source_approval(selection) if plan.options.delete_sources else None
        self._pending = ("Extract Files", plan.root)
        self.operation.show()
        self.manager.execute(lambda planned, token, report: execute_extract(
            planned, selection, token, report, authorization=authorization, source_approval=source_approval),
            authorization)

    def _finished(self, result):
        pending, self._pending = self._pending, None
        if pending is not None:
            self.delete_sources.setChecked(False)
        if pending is not None and self.page.window().isVisible():
            action, destination = pending
            ProcessingResultDialog(self.page.window(), result, self.operation.log.toPlainText(),
                                   action=action, destination=destination).open()
