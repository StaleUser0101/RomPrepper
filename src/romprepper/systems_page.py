"""Editable game system collection with explicit import and export."""

from math import ceil
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QAbstractTableModel, QEvent, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGridLayout, QHeaderView, QLineEdit, QMessageBox, QPushButton, QSizePolicy, QStyle, QTableView,
    QVBoxLayout, QWidget,
)

from .operation_widgets import confirm_output_replacement
from .systems import (
    ArchiveMethod, GameSystem, SystemDefinitionError, collection_conflicts, default_systems,
    export_systems, match_key, read_import, split_extensions, validate_system,
)
from .widgets import label, labeled

COLUMNS = ("Game System", "Destination Folder", "Preferred Formats", "Processing Method")
COLUMN_SHARES = (0.39, 0.20, 0.17, 0.24)


class SystemTable(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def replace(self, systems):
        self.beginResetModel()
        self.rows = tuple(systems)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                return COLUMNS[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        system = self.rows[index.row()]
        values = (system.name, system.destination, ", ".join(system.extensions) or "Any", system.method.label)
        return values[index.column()]


class SystemDialog(QDialog):
    def __init__(self, parent, systems, original=None):
        super().__init__(parent)
        self.setWindowTitle("Edit game system" if original else "Add game system")
        self.systems = systems
        self.identity = original.id if original else str(uuid4())
        self.definition = None
        self.name = QLineEdit(original.name if original else "")
        self.destination = QLineEdit(original.destination if original else "")
        self.extensions = QLineEdit(", ".join(original.extensions) if original else "")
        self.extensions.setPlaceholderText(".zip, .7z")
        self.method = QComboBox()
        for method in ArchiveMethod:
            self.method.addItem(method.label, method)
        if original:
            self.method.setCurrentIndex(self.method.findData(original.method))

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for title, field in (("Game system name", self.name), ("Destination folder", self.destination),
                             ("Preferred extensions", self.extensions), ("Processing method", self.method)):
            labeled(form, title, field)
        layout.addLayout(form)
        layout.addWidget(label("Leave extensions blank to allow any format.", "muted", wrap=True))
        self.explanation = label("", "muted", wrap=True)
        layout.addWidget(self.explanation)
        self.method.currentIndexChanged.connect(self._explain)
        self._explain()
        self.error = label("", "error", wrap=True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(520, self.sizeHint().height())
        self.name.setFocus()

    def _explain(self):
        if ArchiveMethod(self.method.currentData()) is ArchiveMethod.KEEP:
            self.explanation.setText("Intact archives are copied by default. Source deletion requires separate authorization and verification.")
        else:
            self.explanation.setText("Archive contents are extracted for systems using this method.")

    def accept(self):
        candidate = GameSystem(self.identity, self.name.text(), self.destination.text(),
                               split_extensions(self.extensions.text()), ArchiveMethod(self.method.currentData()))
        try:
            validate_system(candidate)
            conflicts = collection_conflicts([*(s for s in self.systems if s.id != self.identity), candidate])
            if conflicts:
                raise SystemDefinitionError("\n".join(conflicts))
        except SystemDefinitionError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        self.definition = candidate
        super().accept()


class SystemsPage(QWidget):
    def __init__(self, settings_path, systems):
        super().__init__()
        self.settings_path = settings_path
        self.draft = tuple(systems)
        self.saved = self.draft
        self._restore_pending = False
        self.compact = None
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(7)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search systems")
        self.search.setAccessibleName("Search game systems")
        self.search.setClearButtonEnabled(True)
        self.layout.addWidget(self.search)
        self.table = QTableView()
        self.table.setAccessibleName("Game system definitions")
        self.table.setModel(SystemTable(self.table))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setMinimumSectionSize(35)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(130)
        self.layout.addWidget(self.table, 1)
        self.count = label("", "muted", wrap=True)
        self.layout.addWidget(self.count)
        self.selection_info = label("", "muted", wrap=True)
        self.selection_info.hide()
        self.layout.addWidget(self.selection_info)
        self.no_selection = label("Select a game system to see its details.", "muted", wrap=True)
        self.no_selection.hide()
        self.layout.addWidget(self.no_selection)
        self.details = QWidget()
        details_form = QFormLayout(self.details)
        details_form.setContentsMargins(0, 0, 0, 0)
        details_form.setHorizontalSpacing(10)
        details_form.setVerticalSpacing(2)
        details_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.detail_values = {}
        for key, title in (("name", "Game system"), ("destination", "Folder"),
                           ("formats", "Formats"), ("method", "Method")):
            value = self.detail_values[key] = label("", wrap=True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            details_form.addRow(label(title, "muted"), value)
        self.details.hide()
        self.layout.addWidget(self.details)
        self.message = label("", "warning", wrap=True)
        self.message.hide()
        self.layout.addWidget(self.message)
        actions = QGridLayout()
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(1, 1)
        self.layout.addLayout(actions)
        self.add = self._button(actions, 0, 0, "Add…", self._add)
        self.edit = self._button(actions, 0, 1, "Edit…", self._edit)
        self.remove = self._button(actions, 1, 0, "Remove…", self._remove)
        self.import_button = self._button(actions, 1, 1, "Import…", self._import)
        self.up = self._button(actions, 2, 0, "Move up", lambda: self._move(-1))
        self.down = self._button(actions, 2, 1, "Move down", lambda: self._move(1))
        self.export_button = self._button(actions, 3, 0, "Export…", self._export)
        self.restore = self._button(actions, 3, 1, "Restore…", self._restore)
        self.add.setAccessibleName("Add game system")
        self.restore.setAccessibleName("Restore default game systems")
        self.restore.setToolTip("Restore the bundled game systems.")
        self.search.textChanged.connect(self.refresh)
        self.table.selectionModel().selectionChanged.connect(self._update_actions)
        self.table.doubleClicked.connect(self._edit)
        self.table.viewport().installEventFilter(self)
        self.table.installEventFilter(self)
        self.table.horizontalHeader().installEventFilter(self)
        self.refresh()

    def eventFilter(self, watched, event):
        table = self.table
        if ((watched is table.viewport() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show))
                or (watched in (table, table.horizontalHeader()) and event.type() == QEvent.Type.FontChange)):
            self._layout_table(table.viewport().width())
        return super().eventFilter(watched, event)

    def _wide_width(self):
        header = self.table.horizontalHeader().fontMetrics()
        body = self.table.fontMetrics()
        widths = [header.horizontalAdvance(title) for title in COLUMNS]
        widths[0] = max(widths[0], 20 * body.averageCharWidth())
        widths[3] = max(widths[3], *(body.horizontalAdvance(method.label) for method in ArchiveMethod))
        return max(ceil((width + 16) / share) for width, share in zip(widths, COLUMN_SHARES))

    def _layout_table(self, width):
        breakpoint = self._wide_width()
        # The gap exceeds the vertical scrollbar's width, so showing details
        # cannot immediately send the layout back across the breakpoint.
        gap = self.table.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent) + 8
        compact = width < breakpoint + (gap if self.compact else 0)
        if compact != self.compact:
            self.compact = compact
            current = self.table.currentIndex()
            scroll = self.table.verticalScrollBar()
            position = scroll.value()
            if compact and current.isValid() and current.column() != 0:
                self.table.selectionModel().setCurrentIndex(
                    current.siblingAtColumn(0), QItemSelectionModel.SelectionFlag.NoUpdate
                )
            for column in range(1, len(COLUMNS)):
                self.table.setColumnHidden(column, compact)
            self._update_details()
            scroll.setValue(position)
        if not compact:
            for column, share in enumerate(COLUMN_SHARES[1:], 1):
                self.table.setColumnWidth(column, int(width * share))

    def is_dirty(self):
        return self._restore_pending or self.draft != self.saved

    def _button(self, layout, row, column, title, action):
        button = QPushButton(title)
        button.clicked.connect(action)
        layout.addWidget(button, row, column)
        return button

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.table.model().rows[rows[0].row()] if rows else None

    def refresh(self, _text=None, *, identity=None):
        current = self.selected()
        identity = identity if identity is not None else (current.id if current else None)
        query = match_key(self.search.text().strip())
        visible = tuple(system for system in self.draft if query in system.search_text)
        self.table.model().replace(visible)
        self.table.clearSelection()
        self.table.setCurrentIndex(QModelIndex())
        for index, system in enumerate(visible):
            if system.id == identity:
                self.table.selectRow(index)
                break
        count = f"{len(self.draft)} systems"
        if not self.draft:
            count = "No systems. Add a system or import definitions."
        elif query:
            count = (f"{len(visible)} of {len(self.draft)} systems" if visible
                     else f"No systems match your search ({len(self.draft)} total).")
        if self.is_dirty():
            count += " · Unsaved changes"
        self.count.setText(count)
        self._update_actions()

    def _update_actions(self, *_):
        current = self.selected()
        self.edit.setEnabled(current is not None)
        self.remove.setEnabled(current is not None)
        self._update_details()
        position = next((i for i, system in enumerate(self.draft) if system == current), -1)
        unfiltered = not self.search.text().strip()
        self.up.setEnabled(unfiltered and position > 0)
        self.down.setEnabled(unfiltered and 0 <= position < len(self.draft) - 1)
        for button in (self.up, self.down):
            button.setToolTip("Clear the search to reorder systems." if not unfiltered else "")

    def _update_details(self):
        current = self.selected()
        self.selection_info.setVisible(not self.compact and current is not None)
        self.details.setVisible(bool(self.compact) and current is not None)
        self.no_selection.setVisible(bool(self.compact) and current is None)
        if current is not None:
            values = (current.name, current.destination, ", ".join(current.extensions) or "Any format",
                      current.method.label)
            if self.compact:
                for widget, value in zip(self.detail_values.values(), values):
                    widget.setText(value)
            else:
                self.selection_info.setText(" · ".join(values))

    def _replace_draft(self, systems, *, identity=None, reveal=False):
        self.draft = tuple(systems)
        if reveal:
            self.search.clear()
        self.message.hide()
        self.refresh(identity=identity)

    def mark_saved(self):
        self._restore_pending = False
        self.saved = self.draft
        self.refresh()

    def _add(self):
        dialog = SystemDialog(self, self.draft)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._replace_draft((*self.draft, dialog.definition), identity=dialog.definition.id, reveal=True)

    def _edit(self, *_):
        current = self.selected()
        if current is None:
            return
        dialog = SystemDialog(self, self.draft, current)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._replace_draft((dialog.definition if row.id == current.id else row for row in self.draft),
                                identity=current.id, reveal=True)

    def _confirm(self, title, message):
        box = QMessageBox(QMessageBox.Icon.Question, title, message,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _remove(self):
        current = self.selected()
        if current is not None and self._confirm(
            "Remove game system?", f"Remove {current.name} from this collection? ROM files and folders are unaffected."
        ):
            self._replace_draft(row for row in self.draft if row.id != current.id)

    def _move(self, delta):
        current = self.selected()
        if current is None or self.search.text().strip():
            return
        rows = list(self.draft)
        original = rows.index(current)
        target = original + delta
        if 0 <= target < len(rows):
            rows[original], rows[target] = rows[target], rows[original]
            self._replace_draft(rows, identity=current.id)

    def _warn(self, message):
        self.message.setText(str(message))
        self.message.show()

    def _import(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Import game systems", "", "System definitions (*.json *.ini);;All files (*)"
        )
        if not filename:
            return
        try:
            review = read_import(filename)
        except (OSError, ValueError) as error:
            self._warn(error)
            return
        count = len(review.systems)
        conflicts = collection_conflicts((*self.draft, *review.systems)) if not review.issues else ()
        status = f"{count} valid individual definitions · {review.invalid_count} invalid definitions"
        if review.issues:
            status += "\nImport blocked until all issues are corrected."
        elif conflicts:
            status += "\nAdding would conflict with the current collection. Review details."
        else:
            status += "\nChoose whether to add these definitions or replace the collection."
        box = QMessageBox(QMessageBox.Icon.Information, "Review system import", status,
                          QMessageBox.StandardButton.Cancel, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        details = (*review.issues, *conflicts)
        if details:
            box.setDetailedText("\n".join(details))
        if review.issues:
            box.exec()
            return
        add = box.addButton("Add to collection", QMessageBox.ButtonRole.AcceptRole)
        add.setEnabled(not conflicts and count > 0)
        replace = box.addButton("Replace collection…", QMessageBox.ButtonRole.ActionRole)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is add and add.isEnabled():
            self._replace_draft((*self.draft, *review.systems), reveal=True)
        elif box.clickedButton() is replace and self._confirm(
            "Replace system collection?",
            f"Replace all {len(self.draft)} current definitions with {count} imported definitions? "
            "Use Save settings to apply the replacement.",
        ):
            self._replace_draft(review.systems, reveal=True)

    def _export(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export game systems", "romprepper-systems.json", "System definitions (*.json)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".json")
        if (path.suffix.casefold() != ".json" or path == self.settings_path
                or path == Path(__file__).resolve().with_name("default-systems.json")):
            self._warn("Choose a separate .json export file.")
            return
        try:
            recovery = []
            saved = export_systems(
                self.draft, path, on_recovery=recovery.append,
                confirm_replace=lambda target: confirm_output_replacement(self, "export", target),
            )
        except (OSError, ValueError) as error:
            self._warn(error)
            return
        if recovery:
            QMessageBox.information(self, "Export replaced", f"Previous export preserved at {recovery[0]}")
        if saved:
            self.message.hide()

    def _restore(self):
        if self._confirm(
            "Restore default game systems?",
            "Replace your customized collection with the 27 bundled definitions? "
            "Use Save settings to apply the defaults. Other preferences and ROM folders are unaffected.",
        ):
            self._restore_pending = True
            self._replace_draft(default_systems(), reveal=True)
