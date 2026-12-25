# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.4
# Fonction du fichier : Qt dialog that duplicates a USB key, with one grid of cells for the source and one for the copy, as X-Copy did.

import logging
import random
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtMultimedia import QAudioSink, QMediaDevices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import keycopy
from ..export.files import megabytes
from ..i18n import tr, trn
from . import theme
from .metronome import pcm
from .worker import Job

log = logging.getLogger(__name__)

NAME = "K-Copy"

# ten by eight, the eighty tracks of a floppy
COLUMNS, ROWS = 10, 8
CELLS = COLUMNS * ROWS
# a small file costs the key almost as much time as this many bytes: without it the thousands of analysis files would
# share the last cell
OVERHEAD = 256 << 10
READ = "#8fb8d8"
GOOD = "#3fdc4a"
LINES = "#5f7f86"
LABELS = "#a9c7c9"
EMPTY, LIT, DONE, WRONG = range(4)

# --------------------------------------------------------------
# the cells between thin lines, numbered along the top and the left, and a line of figures under them
class Grid(QWidget):
    def __init__(self, lit: str, name: str):
        super().__init__()
        self.lit = lit
        self.name = name
        self.cells = [EMPTY] * CELLS
        self.now = -1
        self.foot = ""
        self.setMinimumSize(self.sizeHint())
        self.setAccessibleName(name)

    def sizeHint(self) -> QSize:
        return QSize(COLUMNS * 29 + 34, (ROWS + 1) * 27 + 32)

    def show_cells(self, cells: list[int], now: int = -1, foot: str = ""):
        if (cells, now, foot) != (self.cells, self.now, self.foot):
            self.cells, self.now, self.foot = cells, now, foot
            filled = sum(c != EMPTY for c in cells)
            self.setAccessibleName(f"{self.name}: {100 * filled // CELLS}%")
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        wide = max(14, (self.width() - 34) // COLUMNS)
        high = max(14, (self.height() - 32) // (ROWS + 1))
        left = (self.width() - wide * COLUMNS - 24) // 2 + 22
        top = 23
        # the font of the program, at the size of the cells
        font = self.font()
        size = min(wide, high)

        def write(text: str, x: int, y: int, w: int, h: int, colour: str, align=Qt.AlignCenter):
            p.setPen(QColor(colour))
            p.drawText(x, y, w, h, align, text)

        font.setPixelSize(max(9, size * 11 // 20))
        p.setFont(font)
        for i in range(COLUMNS):
            write(str(i), left + i * wide, 0, wide, top, LABELS)
        for i in range(ROWS + 1):
            write(str(i), left - 22, top + i * high, 20, high, LABELS)
        if self.foot:
            write(
                self.foot, left, top + ROWS * high, COLUMNS * wide - 8, high,
                theme.FG, Qt.AlignRight | Qt.AlignVCenter,
            )
        line = QColor(LINES)
        for i in range(COLUMNS + 1):
            # the last row is one long cell for the figures
            rows = ROWS + 1 if i in (0, COLUMNS) else ROWS
            p.fillRect(left + i * wide, top, 1, rows * high + 1, line)
        for i in range(ROWS + 2):
            p.fillRect(left, top + i * high, COLUMNS * wide + 1, 1, line)
        colours = {LIT: self.lit, DONE: GOOD, WRONG: theme.RED}
        font.setPixelSize(max(10, size * 14 // 20))
        font.setBold(True)
        p.setFont(font)
        for i, cell in enumerate(self.cells):
            x, y = left + i % COLUMNS * wide, top + i // COLUMNS * high
            if i == self.now:
                p.fillRect(x + 1, y + 1, wide - 1, high - 1, QColor(theme.BG_LIGHT))
            if cell != EMPTY:
                write("E" if cell == WRONG else "0", x + 1, y + 1, wide - 1, high - 1, colours[cell])

# --------------------------------------------------------------
# the head of a real Amiga 600 drive, recorded by asie (OpenGameArt, CC0): three long bursts, then a short one that comes
# up now and then. Four clips of the same length in one file
STEPS = Path(__file__).parent / "res" / "steps.ogg"
LONG = 3
SHORT_ODDS = 0.2
LOUD = 0.35

def step_sounds(rate: int) -> list[np.ndarray]:
    wave, had = sf.read(STEPS, dtype="float32")
    if rate != had:
        n = len(wave) * rate // had
        wave = np.interp(np.arange(n) * had / rate, np.arange(len(wave)), wave).astype(np.float32)
    size = len(wave) // (LONG + 1)
    clips = [wave[i * size : (i + 1) * size] for i in range(LONG + 1)]
    return [c * (LOUD / np.abs(c).max()) for c in clips]

# --------------------------------------------------------------
# the sound card is opened at the first click, never when the window is muted. Without a card, or when it refuses, the
# copy goes on in silence
class Clicks(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self.sink = self.out = None
        self.clips: list[bytes] = []
        self.last = 0
        self.until = 0.0
        self.dead = False

    # the next long burst, or the short one
    def pick(self) -> int:
        if random.random() < SHORT_ODDS:
            return LONG
        self.last = (self.last + 1) % LONG
        return self.last

    def play(self):
        # a burst is heard to its end: the ones that come faster are left out, they would queue and run on after the copy
        if self.dead or time.monotonic() < self.until:
            return
        if self.sink is None:
            device = QMediaDevices.defaultAudioOutput()
            if device.isNull():
                self.dead = True
                return
            fmt = device.preferredFormat()
            try:
                self.clips = [pcm(c, fmt) for c in step_sounds(fmt.sampleRate())]
            except (OSError, RuntimeError, ValueError) as e:
                log.warning("no click: %s", e)
                self.dead = True
                return
            self.sink = QAudioSink(device, fmt, self)
            # room for a click whole, whatever the default of the system is
            self.sink.setBufferSize(4 * len(self.clips[0]))
            self.out = self.sink.start()
            if self.out is None:
                log.warning("no click: %s", self.sink.error())
                self.dead = True
                return
        data = self.clips[self.pick()]
        if self.sink.bytesFree() >= len(data):
            self.out.write(data)
            self.until = time.monotonic() + self.sink.format().durationForBytes(len(data)) / 1e6

    def close(self):
        if self.sink is not None:
            self.sink.stop()
            self.sink = self.out = None

# --------------------------------------------------------------
# (file, its first cell, its last one): each file takes the room of its size
def spans(files: dict[str, int]) -> list[tuple[str, int, int]]:
    total = sum(files.values()) + OVERHEAD * len(files)
    out, start = [], 0
    for rel, size in files.items():
        end = start + size + OVERHEAD
        out.append((rel, CELLS * start // total, min(CELLS - 1, max(CELLS * start, CELLS * end - 1) // total)))
        start = end
    return out

# --------------------------------------------------------------
# what each cell shows: the state of the file that is the furthest behind, or an error
def picture(where: list[tuple[str, int, int]], state) -> list[int]:
    cells = [DONE] * CELLS
    for rel, first, last in where:
        s = state(rel)
        for i in range(first, last + 1):
            if s == WRONG or cells[i] == WRONG:
                cells[i] = WRONG
            else:
                cells[i] = min(cells[i], s)
    return cells

LOOK = {
    keycopy.WAITING: EMPTY,
    keycopy.SAME: LIT,
    keycopy.WRITTEN: LIT,
    keycopy.VERIFIED: DONE,
    keycopy.FAILED: WRONG,
}

# --------------------------------------------------------------
class DuplicateDialog(QDialog):
    # music() says that a track is playing: a click would go out with it
    def __init__(self, parent=None, cfg: dict | None = None, music=lambda: False):
        super().__init__(parent)
        self.cfg = cfg if cfg is not None else {}
        self.music = music
        self.clicks = Clicks(self)
        self.setStyleSheet(
            f"QPushButton#go:disabled {{ color: {theme.FG_MUTED}; background: {theme.BG_MED}; }}"
        )
        self.setWindowTitle(NAME)
        self.keys: list[keycopy.Key] = []
        self.job: Job | None = None
        self.copying = False
        self.plan: keycopy.Plan | None = None
        self.where: list[tuple[str, int, int]] = []
        self.verifying = False
        self.began = self.took = 0.0

        v = QVBoxLayout(self)
        g = QGridLayout()
        g.setHorizontalSpacing(18)
        self.combos, self.details, self.formats = [], [], []
        self.source = Grid(READ, tr("Source"))
        self.copy = Grid(theme.ACCENT, tr("Copy"))
        for col, (name, grid) in enumerate(((tr("Source"), self.source), (tr("Copy"), self.copy))):
            combo = QComboBox()
            combo.setAccessibleName(name)
            combo.currentIndexChanged.connect(self.choice_changed)
            detail = QLabel("")
            detail.setTextFormat(Qt.PlainText)  # the names on a key are not markup
            detail.setStyleSheet(f"color: {theme.FG_MUTED};")
            g.addWidget(QLabel(name), 0, col)
            g.addWidget(combo, 1, col)
            g.addWidget(detail, 2, col)
            players = QLabel("")
            players.setTextFormat(Qt.PlainText)
            players.setWordWrap(True)
            # room for the longest warning, or the grid slides over what is under it
            players.setMinimumHeight(2 * players.fontMetrics().lineSpacing() + 4)
            g.addWidget(players, 3, col, Qt.AlignTop)
            g.addWidget(grid, 4, col)
            g.setColumnStretch(col, 1)
            self.combos.append(combo)
            self.details.append(detail)
            self.formats.append(players)
        g.setRowStretch(4, 1)
        v.addLayout(g, 1)

        row = QHBoxLayout()
        for colour, text in (
            (READ, tr("Read")),
            (theme.ACCENT, tr("Written")),
            (GOOD, tr("Verified")),
            (theme.RED, tr("Error")),
        ):
            mark = QLabel()
            mark.setFixedSize(11, 11)
            mark.setStyleSheet(f"background: {colour};")
            row.addWidget(mark)
            row.addWidget(QLabel(text))
            row.addSpacing(10)
        row.addStretch(1)
        v.addLayout(row)

        self.verify = QCheckBox(tr("Read the copy back and compare"))
        self.verify.setChecked(True)
        self.exact = QCheckBox(tr("Exact copy: remove what the source does not have from Contents and PIONEER"))
        v.addWidget(self.verify)
        v.addWidget(self.exact)
        self.mute = QCheckBox(tr("Mute"))
        self.mute.setChecked(self.cfg.get("kcopy_mute", False))
        self.mute.toggled.connect(self.mute_changed)
        v.addWidget(self.mute)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        v.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        row = QHBoxLayout()
        self.refresh_btn = QPushButton(tr("Refresh"))
        self.refresh_btn.clicked.connect(self.refresh)
        self.go = QPushButton(tr("Duplicate"))
        self.go.setObjectName("go")
        self.go.clicked.connect(self.start)
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.clicked.connect(self.stop)
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.clicked.connect(self.reject)
        row.addWidget(self.refresh_btn)
        row.addStretch(1)
        for b in (self.go, self.stop_btn, self.close_btn):
            row.addWidget(b)
        v.addLayout(row)

        # the copy writes down the state of its files, the grids look at it eight times a second
        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.draw)
        self.refresh()

    # ---- the keys

    def refresh(self):
        if self.job is not None:
            return
        self.status.setText(tr("Looking for removable drives..."))
        self.run(Job(keycopy.keys), self.listed, self.list_failed)

    def list_failed(self, msg: str):
        self.status.setText(tr("Could not list the drives: {msg}", msg=msg))

    def listed(self, found):
        before = [self.chosen(i) for i in (0, 1)]
        self.keys = list(found)
        for combo in self.combos:
            combo.blockSignals(True)
            combo.clear()
            for k in self.keys:
                combo.addItem(k.title)
        paths = [k.path for k in self.keys]
        # the keys chosen before stay chosen, else the source is the first one that holds playlists
        src = paths.index(before[0].path) if before[0] and before[0].path in paths else next(
            (i for i, k in enumerate(self.keys) if k.playlists >= 0), 0
        )
        dst = paths.index(before[1].path) if before[1] and before[1].path in paths else -1
        if dst in (-1, src):
            dst = next((i for i in range(len(paths)) if i != src), -1)
        for combo, i in zip(self.combos, (src, dst), strict=True):
            combo.setCurrentIndex(i if paths else -1)
            combo.blockSignals(False)
        self.status.setText("" if len(paths) > 1 else tr("Plug in the key and the one that receives the copy, then press Refresh. "
            "A key that stays out of the list is formatted with Tools > Format a USB drive (FAT32)."))
        self.choice_changed()

    def chosen(self, side: int) -> keycopy.Key | None:
        i = self.combos[side].currentIndex()
        return self.keys[i] if 0 <= i < len(self.keys) else None

    def choice_changed(self, *_):
        for side, label in enumerate(self.details):
            k = self.chosen(side)
            if k is None:
                label.setText("")
                self.formats[side].setText("")
                continue
            lists = trn(k.playlists, "{n} playlist", "{n} playlists") if k.playlists >= 0 else tr("no playlist")
            label.setText(tr(
                "{lists}, {used} used, {free} free",
                lists=lists, used=megabytes(k.used), free=megabytes(k.free),
            ))
            self.formats[side].setStyleSheet(f"color: {theme.YELLOW if k.trouble else theme.FG_MUTED};")
            self.formats[side].setText(k.trouble or (
                tr("{system}: the players read it.", system=k.system) if k.system
                else tr("Format not known: check that it is FAT32.")
            ))
        # the grids of the last copy are not those of another key
        self.plan = None
        self.source.show_cells([EMPTY] * CELLS)
        self.copy.show_cells([EMPTY] * CELLS)
        self.bar.setValue(0)
        self.update_buttons()

    def mute_changed(self, on: bool):
        self.cfg["kcopy_mute"] = on
        if on:
            self.clicks.close()

    def update_buttons(self):
        idle = self.job is None
        a, b = self.chosen(0), self.chosen(1)
        self.go.setEnabled(idle and a is not None and b is not None and a.path != b.path)
        self.stop_btn.setEnabled(self.copying)
        for w in (*self.combos, self.verify, self.exact, self.refresh_btn, self.close_btn):
            w.setEnabled(idle)

    # ---- the work

    def run(self, job: Job, done, failed):
        self.job = job

        # the job is let go before its result is handled: that may open a box or start the next job
        def over(then, *args):
            self.job = None
            self.copying = False
            self.timer.stop()
            self.draw()
            self.update_buttons()
            then(*args)

        job.done.connect(lambda res=None, *_: over(done, res))
        job.failed.connect(lambda msg="", *_: over(failed, msg))
        job.cancelled.connect(lambda *_: over(self.stopped))
        job.progress.connect(self.on_progress)
        job.phase.connect(self.on_phase)
        job.start()
        self.update_buttons()

    def on_progress(self, pct: int, msg: str):
        if self.copying:
            self.bar.setValue(max(0, min(100, pct)))
        if msg:
            self.status.setText(msg)

    def on_phase(self, name: str):
        self.verifying = name == "verify"

    def start(self, *_):
        a, b = self.chosen(0), self.chosen(1)
        if self.job is not None or a is None or b is None:
            return
        self.choice_changed()
        self.verifying = False
        self.copying = True
        self.run(Job(keycopy.plan, a.path, b.path, self.exact.isChecked()), self.planned, self.copy_failed)

    # what the copy takes away and a format the players may refuse are said before it starts, else nothing is asked
    def planned(self, p: keycopy.Plan):
        lost = []
        k = self.chosen(1)
        if k is not None and k.trouble:
            lost.append(k.trouble)
        if p.replaces:
            lost.append(tr("The playlists on {path} are replaced by those of the source.", path=p.dst))
        if p.others:
            lost.append(tr(
                "{path} also holds a library written by rekordbox ({names}). Recent players may show it instead of the copy. "
                "Tick Exact copy to remove it.",
                path=p.dst, names=", ".join(r.rpartition("/")[2] for r in p.others),
            ))
        if p.extra:
            lost.append(trn(
                len(p.extra),
                "{n} file that the source does not have is deleted ({size}).",
                "{n} files that the source does not have are deleted ({size}).",
                size=megabytes(p.freed),
            ))
        if p.tight:
            lost.append(tr("There is no room for both: the old files go first, and the key has no playlists until the copy ends."))
        if lost:
            lost.append(tr("Duplicate {src} to {dst}?", src=p.src, dst=p.dst))
            r = QMessageBox.question(
                self, NAME, "\n\n".join(lost),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
            )
            if r != QMessageBox.Yes:
                self.bar.setValue(0)
                self.status.setText(tr("Nothing was changed on the copy."))
                return
        self.plan = p
        self.where = spans(p.files)
        self.began, self.took = time.monotonic(), 0.0
        self.copying = True
        self.timer.start()
        self.run(Job(keycopy.run, p, self.verify.isChecked()), self.finished_ok, self.copy_failed)

    def draw(self):
        p = self.plan
        if p is None or not p.state:
            return
        read = picture(self.where, lambda rel: LIT if rel in p.read else EMPTY)
        made = picture(self.where, lambda rel: LOOK[p.state[rel]])

        # the cell at work: the first one that is behind
        def first(cells, below):
            return next((i for i, c in enumerate(cells) if c < below), -1) if self.copying else -1

        if self.copying:
            self.took = time.monotonic() - self.began
        self.source.show_cells(read, first(read, LIT), f"{len(p.read)}/{len(p.files)}")
        # one step of the head for the cells that moved on since the last look
        moved = self.timer.isActive() and sum(made) > sum(self.copy.cells)
        minutes, seconds = divmod(int(self.took), 60)
        self.copy.show_cells(made, first(made, DONE if self.verifying else LIT), f"{minutes:02}:{seconds:02}")
        if moved and not self.mute.isChecked() and not self.music():
            self.clicks.play()

    def stop(self, *_):
        if self.job is not None and self.copying:
            self.status.setText(tr("Stopping..."))
            self.job.stop.set()

    def stopped(self):
        self.status.setText(self.bare(tr("Stopped. The next copy takes up from here.")))

    # a key left without its database shows nothing on a player: said, or it is found out at the gig
    def bare(self, text: str) -> str:
        if self.plan is not None and self.plan.state and self.plan.bare:
            text += " " + tr("The copy has no playlists until a duplication ends.")
        return text

    def finished_ok(self, res: keycopy.Result):
        self.bar.setValue(100)
        bad = [*res.errors, *res.damaged]
        if bad:
            text = trn(len(bad), "{n} file is not right on the copy", "{n} files are not right on the copy")
            for line in bad:
                log.error("duplicate: %s", line)
            lines = [text + ":", *bad[:10], *(["..."] if len(bad) > 10 else [])]
            lines += ["", tr("Duplicate again to write them again.")]
            if res.kept:
                lines.append(tr("The old files were not removed from the copy."))
            self.status.setText(self.bare(text))
            QMessageBox.critical(self, NAME, "\n".join(lines))
        elif res.verified:
            self.status.setText(tr("Done, every file is identical. Eject the key before you unplug it."))
        else:
            self.status.setText(tr("Done, not verified. Eject the key before you unplug it."))
        if res.worn:
            text = trn(
                len(res.worn),
                "{n} file of the source is damaged, and its copy too. Export it again to the source",
                "{n} files of the source are damaged, and their copies too. Export them again to the source",
            )
            for line in res.worn:
                log.error("duplicate, damaged on the source: %s", line)
            QMessageBox.critical(
                self, NAME, "\n".join([text + ":", *res.worn[:10], *(["..."] if len(res.worn) > 10 else [])]),
            )

    def copy_failed(self, msg: str):
        msg = self.bare(msg)
        self.status.setText(msg)
        QMessageBox.critical(self, NAME, msg)

    # ---- closing: never over a job, a copy is stopped first

    def reject(self):
        if self.job is None:
            self.clicks.close()
            super().reject()
        else:
            self.stop()

    def closeEvent(self, e):
        if self.job is None:
            self.clicks.close()
            super().closeEvent(e)
        else:
            self.stop()
            e.ignore()
