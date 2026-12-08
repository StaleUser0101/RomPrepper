"""Preview and organize one game folder or a system's multi-disc library."""

from pathlib import Path

from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QSizePolicy, QTableWidget, QTableWidgetItem

from .operation_widgets import OperationPanel, ProcessingResultDialog, _read_only
from .processing.files import UnsafePath, absolute
from .processing.library_playlists import LibraryPlaylistPlan, execute_library_playlists, prepare_library_playlists
from .processing.operations import Progress, State
from .tools import ToolForm
from .transfer_page import _confirm_replacements
from .widgets import label


class M3uForm(ToolForm):
    def __init__(self, manager):
        super().__init__("m3u", "Organize multi-disc games and create playlists.", "Create M3U")
        self.manager = manager
        self.plan = None
        self._pending = None
        self.options.hide()
        folder = self.path("source", "Game or system folder")
        folder.edit.textChanged.connect(self._invalidate)

        self.status = label("Preview the folder to discover multi-disc games.", "muted", wrap=True)
        self.preview_layout.addWidget(self.status)
        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName("Game folder organization preview")
        self.table.setHorizontalHeaderLabels(("Game folder", "Discs", "Status"))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 132)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.table.setMinimumHeight(122)
        self.preview_layout.addWidget(self.table, 2)

        self.preview_layout.addWidget(label("Destination and playlist preview", "group"))
        self.contents = _read_only("Destination and exact playlist contents")
        self.contents.setMinimumHeight(90)
        self.contents.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.preview_layout.addWidget(self.contents, 1)

        self.operation = OperationPanel(manager, self.page, compact=True)
        self.layout.addWidget(self.operation)
        self.operation.hide()
        self.footer.removeWidget(self.footer_status)
        self.layout.insertWidget(self.layout.indexOf(self.footer), self.footer_status)
        self.footer.insertStretch(0)
        self.actions[0].clicked.connect(self._prepare)
        self.actions[1].clicked.connect(self._create)
        self.table.currentCellChanged.connect(self._details)
        manager.state_changed.connect(self._state_changed)
        manager.finished.connect(self._finished)
        self._sync()

    def _sync(self):
        busy = self.manager.active
        self.inputs.setEnabled(not busy)
        self.table.setEnabled(not busy)
        error = ""
        try:
            absolute(self.paths["source"].value())
        except UnsafePath as problem:
            error = str(problem) if self.paths["source"].value() else "Choose a game or system folder."
        self.footer_status.setText(error)
        self.footer_status.setVisible(bool(error))
        self.actions[0].setEnabled(not busy and not error)
        self.actions[1].setEnabled(not busy and not error and self.plan is not None
                                   and self.manager.plan is self.plan and bool(self.plan.ready))

    def _invalidate(self, *_):
        previous, self.plan = self.plan, None
        if previous is not None:
            self.manager.discard_ready(previous)
        self.table.setRowCount(0)
        self.contents.clear()
        self.status.setText("Preview the folder to discover multi-disc games.")
        self._sync()

    def _details(self, *_):
        row = self.table.currentRow()
        if self.plan is None or not 0 <= row < len(self.plan.games):
            self.contents.clear()
            return
        game = self.plan.games[row]
        lines = [f"Source folder   {game.folder}"]
        if game.destination:
            lines.append(f"Destination   {game.destination / game.destination.name}")
        if game.issue:
            lines.append(game.issue)
        if game.playlist:
            lines.extend(("", game.playlist.content))
        self.contents.setPlainText("\n".join(lines))

    def _prepare(self):
        if not self.actions[0].isEnabled():
            return
        root = absolute(self.paths["source"].value())
        self._invalidate()
        self._pending = "preview"
        self.operation.show()

        def planner(token, report):
            report(Progress("Discovering and validating game folders", immediate=True))
            return prepare_library_playlists(root, token)

        self.manager.prepare(planner)

    def _state_changed(self, state):
        if not self.manager.active:
            self.operation.hide()
        plan = self.manager.plan
        if state is State.READY and isinstance(plan, LibraryPlaylistPlan) and self._pending == "preview":
            self._pending = None
            self.plan = plan
            self.table.setRowCount(len(plan.games))
            for row, game in enumerate(plan.games):
                status = ("Already organized" if game.issue == "Already organized" else
                          "Skipped" if game.issue else "Replace playlist" if game.replacement else "Ready")
                for column, value in enumerate((game.folder.name, str(len(game.membership)), status)):
                    item = QTableWidgetItem(value)
                    item.setToolTip(game.issue or str(game.destination))
                    self.table.setItem(row, column, item)
            if plan.games:
                self.table.setCurrentCell(0, 0)
            self.status.setText(f"{len(plan.ready)} ready · {len(plan.games) - len(plan.ready)} skipped")
        self._sync()

    def _create(self):
        if not self.actions[1].isEnabled():
            return
        plan = self.plan
        authorization = None
        if plan.replacements:
            paths = tuple(sorted(plan.replacements))
            if not _confirm_replacements(self.page, paths) or self.manager.plan is not plan:
                return
            authorization = plan.authorize(replacements=paths)
        self._pending = plan.root.parent if len(plan.games) == 1 and plan.games[0].folder == plan.root else plan.root
        self.operation.show()

        def worker(plan, token, report):
            return execute_library_playlists(plan, token, report, authorization=authorization)

        self.manager.execute(worker, authorization)

    def _finished(self, result):
        pending, self._pending = self._pending, None
        if pending == "preview":
            self.status.setText((result.errors or (result.summary,))[0])
        if isinstance(pending, Path) and self.page.window().isVisible():
            if len(result.completed) == 1 and self.plan and self.plan.root == self.plan.games[0].folder:
                completed = Path(result.completed[0])
                if completed.parent != self.plan.root:
                    self.paths["source"].set_value(str(completed.parent))
            ProcessingResultDialog(self.page.window(), result, self.operation.log.toPlainText(),
                                   action="M3U Creator", destination=pending).open()
