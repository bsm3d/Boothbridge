# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Asks for the name of a playlist or a folder, and lists the names of a collection a CDJ may not take.

from __future__ import annotations

from collections.abc import Collection

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..i18n import tr, trn
from ..names import Row, refused
from . import theme

# the reason stands under the field while the name is typed, OK does nothing as long as there is one
class NameBox(QDialog):
    def __init__(self, parent, title: str, text: str = "", taken: Collection[str] = (), folder: bool = False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.taken, self.folder = taken, folder
        self.edit = QLineEdit(text)
        self.edit.selectAll()
        self.why = QLabel("")
        self.why.setTextFormat(Qt.PlainText)
        self.why.setWordWrap(True)
        self.why.setMinimumWidth(320)
        self.why.setStyleSheet(f"color: {theme.ACCENT};")
        # two lines kept for it: the box does not jump at every key
        self.why.setMinimumHeight(2 * self.why.fontMetrics().lineSpacing())
        self.why.setAlignment(Qt.AlignTop)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("Name")))
        lay.addWidget(self.edit)
        lay.addWidget(self.why)
        lay.addWidget(buttons)
        self.edit.textChanged.connect(self.look)
        if text:
            self.look()

    def name(self) -> str:
        return self.edit.text().strip()

    def look(self, *_) -> str:
        why = refused(self.name(), self.taken, self.folder)
        self.why.setText(why)
        return why

    def accept(self):
        if not self.look():
            super().accept()

# the name typed and whether it was accepted, as QInputDialog.getText gives them
def ask_name(parent, title: str, text: str = "", taken: Collection[str] = (), folder: bool = False) -> tuple[str, bool]:
    box = NameBox(parent, title, text, taken, folder)
    done = box.exec() == QDialog.Accepted
    name = box.name()
    box.deleteLater()
    return name, done

# ------------------------------------------------------------
# One line a name: what it is, what it becomes, why. Closed without an answer it changes nothing, and comes back at the
# next opening
class NameCheck(QDialog):
    renamed = Signal(list)
    kept = Signal(list)

    def __init__(self, rows: list[Row], parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Playlist names"))
        self.rows = rows
        self.table = QTreeWidget()
        self.table.setHeaderLabels([tr("Name"), tr("New name"), tr("Why")])
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QTreeWidget.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        for row in rows:
            # a line end or a tab would break the line of the table
            QTreeWidgetItem(self.table, [" ".join(row.node.name.split()), row.name, row.why])
        for column, width in enumerate((210, 210, 150)):
            self.table.setColumnWidth(column, width)
        label = QLabel(
            trn(
                len(rows),
                "{n} playlist or folder name may not work on a CDJ.",
                "{n} playlist or folder names may not work on a CDJ.",
            )
        )
        self.rename_button = QPushButton(tr("Rename"))
        self.rename_button.setDefault(True)
        self.rename_button.setStyleSheet(f"background: {theme.ACCENT}; color: {theme.ON_ACCENT};")
        self.keep_button = QPushButton(tr("Keep the names"))
        self.keep_button.setAutoDefault(False)
        self.keep_button.setToolTip(tr("They are corrected on the CDJ key only, and not shown here again."))
        self.rename_button.clicked.connect(lambda *_: self.answer(self.renamed))
        self.keep_button.clicked.connect(lambda *_: self.answer(self.kept))
        line = QHBoxLayout()
        line.addWidget(self.rename_button)
        line.addWidget(self.keep_button)
        line.addStretch(1)
        lay = QVBoxLayout(self)
        lay.addWidget(label)
        lay.addWidget(self.table, 1)
        lay.addLayout(line)
        # as tall as its lines, up to 14 of them, then it scrolls
        self.table.setMinimumHeight(self.table.sizeHintForRow(0) * min(14, len(rows)) + 40)
        self.resize(620, self.minimumSizeHint().height())

    def answer(self, signal):
        self.accept()
        signal.emit(self.rows)
