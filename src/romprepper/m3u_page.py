"""Disc selection, ordering and exact playlist preview."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLineEdit, QPushButton, QSizePolicy,
    QTableWidget, QTableWidgetItem,
)

from .operation_widgets import OperationPanel, ProcessingResultDialog, _read_only, confirm_output_replacement
from .processing.files import UnsafePath, absolute
from .processing.operations import Progress, State
from .processing.playlists import PlaylistPlan, create_playlist, playlist_name, prepare_playlist, sort_key
from .tools import ToolForm
from .widgets import label, labeled


class M3uForm(ToolForm):
    def __init__(self, manager):
        super().__init__("m3u", "Create a playlist for one multi-disc game.", "Create M3U")
        self.manager = manager
        self.plan = None
        self.order = []
        self._pending = None
        self._preserve_order = None
        self.options.hide()
        folder = self.path("source", "Game folder")
        self.output_filename = QLineEdit()
        labeled(self.form, "Playlist name", self.output_filename)
        folder.edit.textChanged.connect(self._update_default)
        self._update_default("")
        note = label("Saved inside the selected game folder.", "muted", wrap=True)
        self.form.addRow(note)
        folder.edit.textChanged.connect(self._invalidate)
        self.output_filename.textChanged.connect(self._invalidate)

        self.status = label("", "muted", wrap=True)
        self.preview_layout.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName("Discs and playlist positions")
        self.table.setAccessibleDescription("Use Space in the Include column. Use Move up or Move down to change playlist order.")
        self.table.setHorizontalHeaderLabels(("Include", "Order", "Disc filename", "Disc", "Status"))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.table.setMinimumHeight(122)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(0)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 64), (1, 57), (3, 47), (4, 103)):
            header.resizeSection(column, width)
        self.preview_layout.addWidget(self.table, 2)

        buttons = QHBoxLayout()
        self.up = QPushButton("Move &up")
        self.down = QPushButton("Move &down")
        self.auto = QPushButton("&Auto sort")
        for button in (self.up, self.down, self.auto):
            buttons.addWidget(button)
        buttons.addStretch()
        self.preview_layout.addLayout(buttons)

        self.contents = _read_only("Exact playlist contents")
        self.contents.setPlaceholderText("Selected relative paths appear here in playlist order.")
        self.contents.setMinimumHeight(79)
        self.contents.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview_layout.addWidget(label("Playlist contents", "group"))
        self.preview_layout.addWidget(self.contents, 1)
        self.warning = label("", "warning", wrap=True)
        self.preview_layout.addWidget(self.warning)
        self.warning.hide()

        self.operation = OperationPanel(manager, self.page, compact=True)
        self.layout.addWidget(self.operation)
        self.operation.hide()
        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        self.footer.insertStretch(0)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._create)
        self.table.itemChanged.connect(self._toggle)
        self.table.currentCellChanged.connect(self._sync)
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        self.auto.clicked.connect(self._auto_sort)
        manager.state_changed.connect(self._state_changed)
        manager.finished.connect(self._finished)
        self._sync()

    def _update_default(self, value):
        try:
            default = playlist_name(Path(value), "") if value else "Folder name.m3u"
        except UnsafePath:
            default = "Choose a playlist name"
        self.output_filename.setPlaceholderText(default)

    def _inputs(self):
        folder = absolute(self.paths["source"].value())
        return folder, playlist_name(folder, self.output_filename.text())

    def _sync(self, *_):
        busy = self.manager.active
        self.inputs.setEnabled(not busy)
        self.table.setEnabled(not busy)
        message = ""
        try:
            self._inputs()
        except UnsafePath as error:
            message = str(error) if self.paths["source"].value() else "Choose one multi-disc game folder."
        self.footer_status.setText(message)
        self.footer_status.setVisible(bool(message))
        self.actions[0].setEnabled(not busy and not message)
        ready = self.plan is not None and self.manager.plan is self.plan and not busy
        self.actions[1].setEnabled(ready and not self.plan.validation and not message)
        row = self.table.currentRow()
        self.up.setEnabled(ready and row > 0 and row < len(self.plan.selected))
        self.down.setEnabled(ready and 0 <= row < len(self.plan.selected) - 1)
        self.auto.setEnabled(ready and len(self.plan.selected) > 1)

    def _invalidate(self, *_):
        previous, self.plan = self.plan, None
        self.order = []
        if previous is not None:
            self.manager.discard_ready(previous)
        self._render()

    def _render(self, active=None):
        plan = self.plan
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.order))
            positions = {entry: number for number, entry in enumerate(plan.selected, 1)} if plan else {}
            for row, entry in enumerate(self.order):
                position = positions.get(entry)
                conflict = entry.slot is not None and (entry.group, entry.slot) in self.competing
                cells = ("", str(position or "—"), entry.name, str(entry.number or "—"),
                         "Invalid" if entry.issue else "Competing" if conflict else
                         "Unnumbered" if entry.number is None else "Ready")
                for column, value in enumerate(cells):
                    item = QTableWidgetItem(value)
                    flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    if column == 0 and not entry.issue:
                        flags |= Qt.ItemFlag.ItemIsUserCheckable
                        item.setCheckState(Qt.CheckState.Checked if position else Qt.CheckState.Unchecked)
                    item.setFlags(flags)
                    description = entry.issue or ("Competing disc label" if conflict else "")
                    tooltip = f"{escape(entry.name)}<br>{escape(description)}" if description else escape(entry.name)
                    item.setToolTip(f"<qt>{tooltip}</qt>")
                    self.table.setItem(row, column, item)
            if active in self.order:
                self.table.setCurrentCell(self.order.index(active), 0)
        self.contents.setPlainText(plan.content if plan else "")
        if plan:
            self.status.setText(f"{len(plan.discs)} candidates · {len(plan.selected)} selected · {plan.output.name}")
            self.status.setToolTip(f"<qt>{escape(str(plan.output))}</qt>")
            notices = [*plan.warnings, *plan.ordering_warnings, plan.validation]
            if plan.replacement is not None:
                notices.append("Existing playlist protected. Creation requires replacement confirmation.")
            notice = "\n".join(item for item in notices if item)
        else:
            self.status.setText("Preview the game folder to discover discs.")
            self.status.setToolTip("")
            notice = ""
        self.warning.setText(notice)
        self.warning.setVisible(bool(notice))
        self._sync()

    def _prepare(self):
        if not self.actions[0].isEnabled():
            return
        folder, filename = self._inputs()
        if self.plan is not None and self.plan.root == folder:
            self._preserve_order = tuple(entry.name for entry in self.plan.selected)
        else:
            self._preserve_order = None
        self._invalidate()
        self._pending = "preview"
        self.operation.show()

        def planner(token, report):
            report(Progress("Discovering and validating discs", immediate=True))
            return prepare_playlist(folder, filename, token)

        self.manager.prepare(planner)

    def _state_changed(self, state):
        if not self.manager.active:
            self.operation.hide()
        plan = self.manager.plan
        if state is State.READY and isinstance(plan, PlaylistPlan) and self._pending == "preview":
            self._pending = None
            self.plan = plan
            counts = {}
            for entry in plan.discs:
                if not entry.issue:
                    key = entry.group, entry.slot
                    counts[key] = counts.get(key, 0) + 1
            self.competing = {key for key, count in counts.items() if count > 1}
            if self._preserve_order is not None:
                valid = {entry.name: entry for entry in plan.discs if not entry.issue}
                self._select([valid[name] for name in self._preserve_order if name in valid])
            else:
                self._show_order()
            self._preserve_order = None
        self._sync()

    def _show_order(self, active=None):
        selected = set(self.plan.selected)
        self.order = [*self.plan.selected, *(entry for entry in self.plan.discs if entry not in selected)]
        self._render(active)

    def _select(self, selected, active=None):
        plan = self.plan.select(selected)
        self.manager.revise_ready(self.plan, plan)
        self.plan = plan
        self._show_order(active)

    def _toggle(self, item):
        if self.plan is None or item.column() != 0 or self.manager.plan is not self.plan or self.manager.active:
            return
        entry = self.order[item.row()]
        if entry.issue:
            return
        selected = list(self.plan.selected)
        if item.checkState() == Qt.CheckState.Checked and entry not in selected:
            selected.append(entry)
        elif item.checkState() == Qt.CheckState.Unchecked and entry in selected:
            selected.remove(entry)
        self._select(selected, entry)

    def _move(self, offset):
        row = self.table.currentRow()
        selected = list(self.plan.selected)
        target = row + offset
        if 0 <= row < len(selected) and 0 <= target < len(selected):
            entry = selected.pop(row)
            selected.insert(target, entry)
            self._select(selected, entry)

    def _auto_sort(self):
        self._select(sorted(self.plan.selected, key=sort_key))

    def _create(self):
        if not self.actions[1].isEnabled():
            return
        plan = self.plan
        authorization = None
        if plan.replacement is not None:
            if not confirm_output_replacement(self.page, "playlist", plan.output):
                return
            if self.manager.plan is not plan or self.plan is not plan:
                return
            authorization = plan.approve_replacement()
        self._pending = plan.output
        self.operation.show()

        def worker(plan, token, report):
            report(Progress("Verifying and publishing playlist", immediate=True))
            return create_playlist(plan, token, authorization=authorization)

        self.manager.execute(worker, authorization)

    def _finished(self, result):
        pending, self._pending = self._pending, None
        if pending == "preview":
            details = result.errors or (result.summary,)
            self.status.setText(details[0])
        if isinstance(pending, Path) and self.page.window().isVisible():
            ProcessingResultDialog(self.page.window(), result, self.operation.log.toPlainText(),
                                   action="M3U Creator", destination=pending.parent,
                                   detail_name="Playlist order and validation").open()
