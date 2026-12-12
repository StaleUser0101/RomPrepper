"""Preview and processing workspace for Convert to CHD."""

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QHeaderView, QHBoxLayout, QPushButton, QSizePolicy, QTableView, QToolButton,
)

from .operation_widgets import OperationPanel, ProcessingResultDialog, _read_only
from .processing.chd import ChdOptions, ChdPlan, execute_chd, prepare_chd
from .processing.disc_images import CUE_PLAYBACK_WARNING
from .processing.disc_ownership import source_boundary
from .processing.files import UnsafePath, absolute
from .processing.operations import State
from .tools import ToolForm
from .transfer_page import _confirm_replacements, _size
from .widgets import label


class DiscPreviewModel(QAbstractTableModel):
    changed = Signal()

    def __init__(self, parent, outputs, *, track_count=False):
        super().__init__(parent)
        self.track_count = track_count
        self.outputs = outputs
        self.items = ()
        self.selected = set()

    def reset(self, plan=None):
        self.beginResetModel()
        self.items = plan.candidates if plan else ()
        self.selected = plan.initial_selection if plan else set()
        self.endResetModel()
        self.changed.emit()

    def select(self, indices):
        self.selected = set(indices)
        if self.items:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, 0),
                                  [Qt.ItemDataRole.CheckStateRole])
        self.changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return ("Disc image", "Tracks" if self.track_count else "Type", "Status")[section]
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 0 and not self.items[index.row()].issue:
            return flags | Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        if role == Qt.ItemDataRole.CheckStateRole and self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable:
            return Qt.CheckState.Checked if index.row() in self.selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ToolTipRole:
            destinations = (str(path) for path, _ in self.outputs(item) if path is not None)
            return "\n".join(filter(None, (str(item.path), getattr(item, "classification", ""), item.issue, *destinations)))
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            issue = item.issue.casefold()
            if issue.startswith("protected"):
                status = "Protected"
            elif "conflict" in issue:
                status = "Conflict"
            elif "select cd or dvd" in issue:
                status = "Choose type"
            elif "chdman" in issue or issue.startswith("bchunk:"):
                status = "Dependency"
            elif issue:
                status = "Blocked"
            else:
                status = "Replace" if any(replacement for _, replacement in self.outputs(item)) else "Ready"
            detail = "—"
            if item.disc:
                detail = str(len(item.disc.tracks)) if self.track_count else item.disc.kind
            return (item.path.name, detail, status)[index.column()]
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
        self.changed.emit()
        return True


class DiscConversionForm(ToolForm):
    def __init__(self, manager, key, description, file_filter):
        super().__init__(key, description, "Convert Files")
        self.format_name = key.upper()
        self.manager = manager
        self.plan = None
        self.pending = None
        self.path("source", "Source folder")
        self.path("disc", "Individual image", file_filter=file_filter,
                  hint="Optional. Overrides folder scanning.")
        default_destination = "Source system folder" if key == "chd" else "Alongside source"
        self.destination_mode = self.choices("Destination", default_destination, "Custom folder")
        self.path("destination", "Custom folder")
        self._format_inputs()
        self.resolved = label("", "muted", wrap=True)
        self.form.addRow(self.resolved)
        self.recursive = self.option("Scan subfolders", True)
        if key == "iso":
            self.preserve = self.option("Preserve folders", True)
        self._format_options()
        self.verify = self.option("Verify converted images", True)
        self.replace = self.option("Replace existing files")
        self.delete_sources = QCheckBox("Permanently delete source files\nafter successful processing")
        self.delete_sources.setToolTip(
            "Deletion is permanent and requires successful processing and verification. "
            "Known shared files are protected. References outside the scanned directory "
            "cannot be reliably detected."
        )
        self.options.layout().addWidget(self.delete_sources)
        self.form.setVerticalSpacing(3)
        self.layout.setSpacing(7)
        for layout in (self.inputs.layout(), self.options.layout(), self.preview_layout):
            layout.setSpacing(5)
            layout.setContentsMargins(15, 8, 15, 8)

        self.summary = label("Preview files to inspect formats, destinations, and verification options.", "muted", wrap=True)
        self.preview_layout.addWidget(self.summary)
        self.table = QTableView()
        self.table.setAccessibleName(f"{self.format_name} preview")
        self.table.setAccessibleDescription("Inclusion checkboxes are in the first column. Moving the current row does not change inclusion.")
        self.model = DiscPreviewModel(self.table, self._outputs, track_count=key == "iso")
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height() + 7)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().resizeSection(1, 52)
        self.table.horizontalHeader().resizeSection(2, 104)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setMinimumHeight(114)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview_layout.addWidget(self.table, 1)

        self.detail_toggle = QToolButton()
        self.detail_toggle.setText("Preview details")
        self.detail_toggle.setCheckable(True)
        self.preview_layout.addWidget(self.detail_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.details = _read_only("Disc paths and verification details")
        self.details.setMaximumHeight(103)
        self.preview_layout.addWidget(self.details)
        self.details.hide()
        self.detail_toggle.toggled.connect(self._detail)
        self.table.selectionModel().currentChanged.connect(self._detail)
        selector = QHBoxLayout()
        self.select = QPushButton("Select ready files")
        self.clear = QPushButton("Clear selection")
        selector.addWidget(self.select)
        selector.addWidget(self.clear)
        selector.addStretch()
        self.preview_layout.addLayout(selector)
        self.select.clicked.connect(lambda: self.model.select(self.plan.initial_selection))
        self.clear.clicked.connect(lambda: self.model.select(()))

        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        self.footer.insertStretch(0)
        self.operation = OperationPanel(manager, self.page, compact=True, moving_progress=True)
        self.operation.hide()
        self.layout.insertWidget(self.layout.indexOf(self.options), self.operation)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._execute)
        for field in self.paths.values():
            field.edit.textChanged.connect(self._inputs_changed)
        for checkbox in self.checkboxes:
            checkbox.toggled.connect(self._inputs_changed)
        self.delete_sources.toggled.connect(self._invalidate)
        self.destination_mode.currentIndexChanged.connect(self._inputs_changed)
        self.model.changed.connect(self._sync)
        manager.state_changed.connect(self._state)
        manager.finished.connect(self._finished)
        self._sync()

    def _format_inputs(self):
        pass

    def _format_options(self):
        pass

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
        if previous is not None:
            self.manager.discard_ready(previous)

    def _sync(self):
        busy = self.manager.active
        self.inputs.setEnabled(not busy)
        self.options.setEnabled(not busy)
        self.table.setEnabled(not busy)
        self.delete_sources.setEnabled(not busy and self.verify.isChecked())
        custom = bool(self.destination_mode.currentIndex())
        self.form.setRowVisible(self.paths["destination"], custom)
        individual = bool(self.paths["disc"].value())
        self.recursive.setEnabled(not busy and not individual)
        self.recursive.setToolTip("Individual selection overrides folder scanning.")
        if self.format_name == "ISO":
            self.preserve.setEnabled(not busy and custom)
            self.preserve.setToolTip("Applies when using a custom destination.")
        destination = self.paths["destination"].value() if custom else ""
        default = ("Single discs go to the system folder. Multi-disc sets get game folders."
                   if self.format_name == "CHD" else "Output beside each disc image.")
        self.resolved.setText(default if not custom else
                              "Output to the selected custom folder." if destination else "Choose a custom output folder.")
        self.resolved.setToolTip(destination or self.resolved.text())
        try:
            self._options()
            valid = True
        except UnsafePath:
            valid = False
        ready = self.plan is not None and self.manager.plan is self.plan and not busy
        self.actions[0].setEnabled(valid and not busy)
        self.actions[1].setEnabled(ready and bool(self.model.selected))
        self.select.setEnabled(ready and bool(self.plan.initial_selection))
        self.clear.setEnabled(ready and bool(self.model.selected))
        self.detail_toggle.setVisible(self.plan is not None)
        message = ""
        if self.plan:
            items = self.plan.candidates
            selected = {stamp.identity: stamp.size for index in self.model.selected for _, stamp in items[index].inputs}
            protected = sum(item.issue.startswith("Protected") or "conflict" in item.issue.lower() for item in items)
            self.summary.setText(f"{len(items):,} discs · {len(self.plan.initial_selection):,} ready · "
                                 f"{protected:,} protected/conflicting · "
                                 f"{len(items)-len(self.plan.initial_selection)-protected:,} other blocked\n"
                                 f"{len(self.model.selected):,} selected")
            summary = self.summary.text() + self._selection_summary(items, selected)
            if self.plan.options.delete_sources and any(
                    items[index].disc and items[index].disc.playback_warning for index in self.model.selected):
                summary += "\n" + CUE_PLAYBACK_WARNING
            self.summary.setText(summary)
            message = self.plan.tool.issue
        else:
            self.summary.setText("Preview files to inspect formats, destinations, and verification options.")
        self.footer_status.setText(message)
        self.footer_status.setVisible(bool(message))
        self._detail()

    def _detail(self, *_):
        self.details.setVisible(self.detail_toggle.isChecked() and self.plan is not None)
        if not self.details.isVisible():
            return
        rows = self._detail_rows(self.plan, self.table.currentIndex())
        self.details.setPlainText("\n".join(filter(None, rows)))

    def _state(self, state):
        if not self.manager.active:
            self.operation.hide()
        if state is State.READY and isinstance(self.manager.plan, self.plan_type):
            plan = self.manager.plan
            self.pending = None
            try:
                current = self._options()
            except UnsafePath:
                current = None
            if current != plan.options:
                self.manager.discard_ready(plan)
                return
            self.plan = plan
            self.model.reset(plan)
        self._sync()

    def _prepare(self):
        options = self._options()
        self._invalidate()
        self.pending = f"{self.format_name} preview", None
        self.operation.show()
        self.manager.prepare(lambda cancellation, report: self.prepare_plan(options, cancellation, report))

    def _execute(self):
        if not self.actions[1].isEnabled():
            return
        plan, selected = self.plan, tuple(sorted(self.model.selected))
        outputs = tuple((path, replacement) for index in selected
                        for path, replacement in self._outputs(plan.candidates[index]))
        paths = tuple(path for path, replacement in outputs if replacement)
        if paths and not _confirm_replacements(self.page, paths):
            self.delete_sources.setChecked(False)
            return
        if (self.manager.plan is not plan or self.plan is not plan or plan.options != self._options()
                or selected != tuple(sorted(self.model.selected))):
            self._invalidate()
            return
        authorization = plan.authorize(replacements=paths) if paths else None
        execution = self._execution_options(plan, selected)
        destinations = {path.parent for path, _ in outputs}
        self.pending = f"Convert to {self.format_name}", next(iter(destinations)) if len(destinations) == 1 else plan.root
        self.operation.show()
        self.manager.execute(lambda active, cancellation, report: self.execute_plan(
            active, selected, cancellation, report, authorization=authorization, **execution,
        ), authorization)

    def _finished(self, result):
        pending, self.pending = self.pending, None
        if pending is not None:
            self.delete_sources.setChecked(False)
        if pending is not None and self.page.window().isVisible():
            title, destination = pending
            ProcessingResultDialog(self.page.window(), result, self.operation.log.toPlainText(),
                                   action=title, destination=destination).open()

    def _execution_options(self, plan, selected):
        return {}


class ChdForm(DiscConversionForm):
    plan_type = ChdPlan

    @staticmethod
    def prepare_plan(*args):
        return prepare_chd(*args)

    @staticmethod
    def execute_plan(*args, **kwargs):
        return execute_chd(*args, **kwargs)

    def __init__(self, manager):
        super().__init__(manager, "chd", "Convert supported disc images to CHD with chdman.",
                         "Disc images (*.cue *.gdi *.iso *.CUE *.GDI *.ISO)")

    def _format_inputs(self):
        self.media = self.choices("Disc type", "Automatic", "CD", "DVD")
        self.media.currentIndexChanged.connect(self._inputs_changed)

    def _outputs(self, item):
        return ((item.output, item.replacement),)

    def _execution_options(self, plan, selected):
        return {"deletion": plan.deletion_approval(selected) if plan.options.delete_sources else None}

    def _selection_summary(self, items, selected):
        result = f" · {_size(sum(selected.values()))} source data"
        if self.plan.ownership:
            proposed = self.plan.deletion_approval(self.model.selected).originals
            result += f" · {len(proposed):,} proposed for deletion"
        return result

    def _detail_rows(self, plan, index):
        rows = ["Storage is a conservative staging reserve. Compressed size varies."]
        if plan.ownership:
            proposed = plan.deletion_approval(self.model.selected).originals
            rows.extend((f"Ownership boundary (scanned recursively): {plan.options.source}",
                         f"Provisional deletion: {len(proposed):,} files · {sum(o.stamp.size for o in proposed):,} logical bytes",
                         "Requires a supported source filesystem, verified CHD integrity, matching readback and no shared references."))
            rows.extend(plan.ownership.issues[:8])
        if plan.tool.path:
            rows.append(f"chdman {plan.tool.version or 'version unknown'}: {plan.tool.path}")
        if index.isValid():
            item = plan.candidates[index.row()]
            rows.extend((f"Source: {item.path}", item.issue, item.classification,
                         f"Destination: {item.output}" if item.output else "",
                         item.disc.rationale if item.disc else "",
                         f"Required working space: {_size(item.storage)}" if item.storage else ""))
            if item.disc:
                rows.extend(f"Track input: {path}" for path, _ in item.disc.files)
                rows.extend(f"Shared track: {path}" for path in item.shared)
                if item.deletion_issue:
                    rows.append(f"Deletion refused: {item.deletion_issue}")
                rows.extend(f"Proposed original: {original.path}" for original in item.originals)
        else:
            rows.extend(f"{item.path.name}: {item.issue or item.deletion_issue or item.output}"
                        for item in plan.candidates[:100])
        rows.extend(plan.warnings[:20])
        return rows


    def _options(self):
        individual = self.paths["disc"].value()
        individual = absolute(individual) if individual else None
        source = self.paths["source"].value()
        destination = self.paths["destination"].value()
        return ChdOptions(
            source_boundary(source, individual), individual,
            absolute(destination) if self.destination_mode.currentIndex() else None,
            self.media.currentText(), self.recursive.isChecked(),
            self.verify.isChecked(), self.replace.isChecked(),
            self.store.preferences.executable_paths.get("chdman", "") if hasattr(self, "store") else "",
            delete_sources=self.delete_sources.isChecked(),
        )
