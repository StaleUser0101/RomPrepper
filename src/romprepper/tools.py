"""Tool-specific forms for the processing workspaces."""

from dataclasses import dataclass
from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QObject, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGridLayout, QHBoxLayout, QLineEdit, QListView,
    QPushButton, QSizePolicy,
)

from .catalog import TOOLS
from .config import absolute_path
from .operation_widgets import OperationPanel, ProcessingResultDialog, confirm_output_replacement
from .processing.files import UnsafePath, open_directory
from .processing.game_lists import (
    FilterMode, ListOptions, ListPlan, REPLACEMENT_NOTICE, create_list, prepare_list,
)
from .processing.operations import Progress, Result, State
from .widgets import PathField, label, labeled, panel, suggested_name, workspace


class ToolForm(QObject):
    def __init__(self, key, description, action):
        super().__init__()
        self.key = key
        self.page, self.layout = workspace(TOOLS[key], description)
        inputs, input_layout = panel("Inputs and output")
        self.inputs = inputs
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setHorizontalSpacing(15)
        self.form.setVerticalSpacing(7)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        input_layout.addLayout(self.form)
        self.layout.addWidget(inputs)
        self.paths = {}

        self.options, options_layout = panel("Options")
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(3)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        options_layout.addLayout(self.grid)
        self.layout.addWidget(self.options)
        self.checkboxes = []
        self.option_columns = 2
        self.page.viewport().installEventFilter(self)

        preview, preview_layout = panel("Preview")
        self.preview_layout = preview_layout
        self.layout.addWidget(preview, 1)

        footer = QHBoxLayout()
        self.footer = footer
        self.footer_status = label("", "warning", wrap=True)
        footer.addWidget(self.footer_status, 1)
        self.actions = (QPushButton("Preview Files"), QPushButton(action))
        self.actions[1].setProperty("primary", True)
        for button in self.actions:
            button.setEnabled(False)
            footer.addWidget(button)
        self.layout.addLayout(footer)

    def path(self, key, title, *, file_filter=None, hint=""):
        field = self.paths[key] = PathField(title, file_filter=file_filter, hint=hint)
        labeled(self.form, title, field, buddy=field.edit)
        if not hint:
            field.edit.setPlaceholderText("Choose a file" if file_filter else "Choose a folder")
        return field

    def option(self, text, checked=False):
        option = QCheckBox(text)
        option.setChecked(checked)
        row, column = divmod(len(self.checkboxes), self.option_columns)
        self.grid.addWidget(option, row, column)
        self.checkboxes.append(option)
        return option

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and self.checkboxes:
            widths = [
                max((box.minimumSizeHint().width() for box in self.checkboxes[column::2]), default=0)
                for column in range(2)
            ]
            # Allow for the workspace and panel margins before choosing two columns.
            required = sum(widths) + self.grid.horizontalSpacing() + 82
            columns = 2 if event.size().width() >= required else 1
            if columns != self.option_columns:
                self.option_columns = columns
                for index, box in enumerate(self.checkboxes):
                    self.grid.removeWidget(box)
                    self.grid.addWidget(box, *divmod(index, columns))
        return super().eventFilter(watched, event)

    def choices(self, title, *items):
        combo = QComboBox()
        combo.addItems(items)
        labeled(self.form, title, combo)
        return combo

    def filename(self, title, source, extension):
        edit = QLineEdit()
        labeled(self.form, title, edit)
        source.edit.textChanged.connect(
            lambda directory: edit.setPlaceholderText(suggested_name(directory, extension))
        )
        edit.setPlaceholderText(suggested_name("", extension))
        return edit

    def connect_preferences(self, store, paths):
        self.store = store
        self.app_paths = paths
        self._automatic_paths = {}
        self._explicit_paths = set()
        for key, field in self.paths.items():
            if key in {"source", "destination", "output", "lists"}:
                field.edit.textEdited.connect(lambda _value, key=key: self._explicit_paths.add(key))
                field.path_changed.connect(lambda value, key=key: self._choose_path(key, value))
        self.reload_paths()

    def _choose_path(self, key, value):
        self._explicit_paths.add(key)
        self.remember(key, value)

    def reset_paths(self):
        self._explicit_paths.clear()
        self._automatic_paths.clear()
        for field in self.paths.values():
            field.set_value("")

    def remember(self, key, value):
        prefs = self.store.preferences
        if prefs.remember_folders and absolute_path(value):
            name = f"{self.key}.{key}"
            if value:
                prefs.last_folders[name] = value
            else:
                prefs.last_folders.pop(name, None)

    def reload_paths(self):
        prefs = self.store.preferences
        defaults = {
            "source": prefs.source_directory,
            "destination": prefs.destination_directory,
            "output": "",
            "lists": prefs.list_directory,
        }
        # Explicit selections stay in their page during the current session.
        for key, default in defaults.items():
            if key in self.paths:
                field = self.paths[key]
                remembered = prefs.last_folders.get(f"{self.key}.{key}") if prefs.remember_folders else None
                prior = self._automatic_paths.get(key, "")
                if key not in self._explicit_paths and field.value() == prior:
                    chosen = remembered or default
                    self._automatic_paths[key] = chosen
                    field.set_value(chosen)


def update_extract_systems(tool, systems):
    combo = tool.system_selector
    previous = combo.currentData()
    initial = not getattr(tool, "systems_loaded", False)
    tool.systems_loaded = True
    combo.blockSignals(True)
    try:
        combo.clear()
        for system in systems:
            combo.addItem(system.name, system.id)
            combo.setItemData(combo.count() - 1, system.name, Qt.ItemDataRole.ToolTipRole)
        selected = combo.findData(previous) if previous is not None else -1
        combo.setCurrentIndex(0 if initial and systems else selected)
    finally:
        combo.blockSignals(False)
    tool.system_definitions = {system.id: system for system in systems}
    combo.setEnabled(bool(systems))
    combo.setPlaceholderText("Choose a game system" if systems else "No game systems available")
    describe_system(tool)
    if hasattr(tool, 'systems_changed'):
        tool.systems_changed()


def describe_system(tool):
    combo = tool.system_selector
    system = getattr(tool, "system_definitions", {}).get(combo.currentData())
    if system is not None:
        extensions = ", ".join(system.extensions) or "Any format"
        tool.system_info.setText(f"Destination: {system.destination} · {extensions} · {system.method.label}")
        combo.setToolTip(system.name)
    else:
        tool.system_info.setText("Choose a game system." if combo.count() else "Add or import systems in Settings → Game Systems.")
        combo.setToolTip("")


class ListPreviewModel(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def replace(self, rows=()):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return row
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"<qt>{escape(row)}</qt>"
        return None


@dataclass(frozen=True)
class ListResult(Result):
    recoveries: tuple[str, ...] = ()


class GameListForm(ToolForm):
    def __init__(self, manager, default_list_directory):
        super().__init__("lists", "Create a sorted, headerless CSV from exact filenames in a folder.",
                         "Create Game List")
        self.manager = manager
        self.default_list_directory = default_list_directory
        self._pending_output = None
        self.plan = None
        source = self.path("source", "Source folder")
        directory = self.path("lists", "Output folder")
        directory.edit.setPlaceholderText(str(default_list_directory))
        directory.edit.setAccessibleDescription(f"Default output folder: {default_list_directory}")
        directory.edit.textChanged.connect(
            lambda text: directory.edit.setToolTip(f"<qt>{escape(str(default_list_directory))}</qt>") if not text else None
        )
        directory.edit.setToolTip(f"<qt>{escape(str(default_list_directory))}</qt>")
        self.output_filename = self.filename("CSV filename", source, "csv")
        self.filter_mode = self.choices("Extension filter", *(mode.value for mode in FilterMode))
        self.filters = QLineEdit()
        self.filters.setPlaceholderText(".zip, .chd")
        labeled(self.form, "Extensions", self.filters)
        self.recursive = self.option("Scan subfolders")
        self.extensions = self.option("Include file extensions", True)
        self.deduplicate = self.option("Remove duplicates")

        self.rows = ListPreviewModel(self.page)
        self.preview = QListView()
        self.preview.setModel(self.rows)
        self.preview.setAccessibleName("Game list preview")
        self.preview.setUniformItemSizes(True)
        self.preview.setLayoutMode(QListView.LayoutMode.Batched)
        self.preview.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.preview.setMinimumHeight(95)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.preview_summary = label("Preview the source to review the planned entries.", "muted", wrap=True)
        self.preview_path = label("", "muted", wrap=True)
        self.preview_layout.addWidget(self.preview_summary)
        self.preview_layout.addWidget(self.preview_path)
        self.preview_path.hide()
        self.preview_layout.addWidget(self.preview, 1)
        self.operation = OperationPanel(manager, self.page, compact=True)
        self.operation.log.setMaximumHeight(85)
        self.layout.addWidget(self.operation)
        self.operation.hide()
        self.open_lists = QPushButton("Open Lists")
        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        self.footer.insertWidget(0, self.open_lists)
        self.footer.insertStretch(0)
        self.open_lists.clicked.connect(self._open_lists)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._create)
        for edit in (source.edit, directory.edit, self.output_filename, self.filters):
            edit.textChanged.connect(self._invalidate)
        for option in (self.recursive, self.extensions, self.deduplicate):
            option.toggled.connect(self._invalidate)
        self.filter_mode.currentTextChanged.connect(self._invalidate)
        manager.state_changed.connect(self._state_changed)
        manager.finished.connect(self._finished)
        self._sync_controls()

    def _list_directory(self):
        value = self.paths["lists"].value()
        return Path(value) if value else self.default_list_directory

    def _options(self):
        return ListOptions(
            Path(self.paths["source"].value()), self._list_directory(),
            self.output_filename.text(), self.recursive.isChecked(), self.extensions.isChecked(),
            self.deduplicate.isChecked(), FilterMode(self.filter_mode.currentText()), self.filters.text(),
        )

    def _sync_controls(self):
        busy = self.manager.active
        self.inputs.setEnabled(not busy)
        self.options.setEnabled(not busy)
        filtering = self.filter_mode.currentText() != FilterMode.OFF.value
        self.filters.setEnabled(not busy and filtering)
        self.form.setRowVisible(self.filters, filtering)
        try:
            options = self._options()
            options.output
            options.extensions()
        except (UnsafePath, ValueError) as error:
            valid = False
            self.footer_status.setText("Choose source and output folders." if not self.paths["source"].value() else str(error))
        else:
            valid = True
            self.footer_status.setText("")
        self.actions[0].setEnabled(valid and not busy)
        self.open_lists.setEnabled(not busy and absolute_path(str(self._list_directory()), False))
        self.actions[1].setEnabled(
            valid and not busy and self.plan is not None and self.manager.plan is self.plan
        )
        if self.plan is not None and self.manager.plan is self.plan and self.plan.replacement is not None:
            self.footer_status.setText(REPLACEMENT_NOTICE)
        self.footer_status.setVisible(bool(self.footer_status.text()))

    def _invalidate(self, *_):
        previous, self.plan = self.plan, None
        self.rows.replace()
        self.preview_summary.setText("Preview the source to review the planned entries.")
        self.preview_summary.setToolTip("")
        self.preview_summary.setAccessibleDescription("")
        self.preview_path.clear()
        self.preview_path.hide()
        if not self.manager.active:
            self.operation.hide()
        if previous is not None:
            self.manager.discard_ready(previous)
        self._sync_controls()

    def _state_changed(self, state):
        if not self.manager.active:
            self.operation.hide()
        if state is State.READY and isinstance(self.manager.plan, ListPlan):
            plan = self.manager.plan
            if plan.options != self._options():
                self.manager.discard_ready(plan)
                return
            self._pending_output = None
            self.plan = plan
            self.rows.replace(plan.rows)
            self.preview_summary.setText(
                f"{plan.discovered:,} games or files discovered · {len(plan.rows):,} entries · "
                f"{plan.duplicates:,} duplicates ({plan.removed:,} removed)\n"
                f"{plan.filtered:,} filtered · {plan.skipped:,} skipped"
            )
            self.preview_path.setText(f"Output: {plan.output}")
            self.preview_path.show()
            if plan.warnings:
                self.preview_summary.setToolTip("<qt>" + "<br>".join(map(escape, plan.warnings)) + "</qt>")
                self.preview_summary.setAccessibleDescription("\n".join(plan.warnings))
                self.preview_summary.setText(self.preview_summary.text() + f" · {plan.warnings[0]}")
            else:
                self.operation.hide()
        self._sync_controls()

    def _prepare(self):
        if not self.actions[0].isEnabled():
            return
        options = self._options()
        self._invalidate()
        self.operation.show()
        self._pending_output = False
        self.manager.prepare(lambda token, report: prepare_list(
            options, token, lambda count: report(Progress("Scanning files", items=count)),
        ))

    def _create(self):
        if not self.actions[1].isEnabled():
            return
        plan = self.plan
        authorization = None
        if plan.replacement is not None:
            if not confirm_output_replacement(self.page, "game list", plan.output):
                return
            if self.plan is not plan or self.manager.plan is not plan or plan.options != self._options():
                return
            authorization = plan.approve_replacement()
        self._pending_output = plan.output
        self.operation.show()

        def worker(plan, token, report):
            recovery = []
            output = create_list(plan, token, lambda phase, items, total: report(
                Progress(phase, items=items, total_items=total, estimate_remaining=False)
            ), authorization=authorization, on_recovery=recovery.append)
            preserved = f"\nPrevious file preserved at {recovery[0]}" if recovery else ""
            return ListResult(
                recoveries=tuple(str(path) for path in recovery),
                completed=(str(output),), warnings=plan.warnings, committed=True,
                summary=f"Saved {len(plan.rows):,} verified entries to {output}\n"
                        f"{plan.removed:,} duplicates removed · {plan.filtered:,} filtered · {plan.skipped:,} skipped"
                        f"{preserved}",
            )

        self.manager.execute(worker, authorization)

    def _finished(self, result):
        output, self._pending_output = self._pending_output, None
        # Only this tool's worker may open its results dialog.
        if output is not None and self.page.window().isVisible():
            ProcessingResultDialog(self.page.window(), result, self.operation.log.toPlainText(),
                                   action="Game List Creator" if output else "Game list preview",
                                   destination=output.parent if output else None).open()

    def _open_lists(self):
        try:
            path = self._list_directory()
            with open_directory(path):
                pass
        except (OSError, UnsafePath):
            self.footer_status.setText("The output folder is unavailable. Create a list or choose an existing folder.")
            self.footer_status.show()
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.footer_status.setText("The desktop could not open the output folder.")
            self.footer_status.show()


def build_tools(operations, paths):
    from .chd_page import ChdForm
    from .extract_page import ExtractForm
    from .iso_page import IsoForm
    from .m3u_page import M3uForm
    from .transfer_page import TransferForm

    return {
        "extract": ExtractForm(operations),
        "transfer": TransferForm(operations),
        "lists": GameListForm(operations, paths.lists),
        "chd": ChdForm(operations),
        "iso": IsoForm(operations),
        "m3u": M3uForm(operations),
    }
