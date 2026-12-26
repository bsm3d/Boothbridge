# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Qt preview player with two decks for the crossfade, waveform display and cue pads.

from __future__ import annotations

import logging
import os

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import keys, tags
from ..i18n import tr
from ..model import CUE, LOOP, LOOP_BEATS, Cue, Track
from . import cuehistory, theme
from .metronome import Metronome, MetronomeControls
from .sweep import prime
from .waveform import Loader
from .zoomwave import (  # re-exported  # noqa: F401
    ZoomControls,
    ZoomWave,
    clock,
    cue_color,
    paint_cues,
    paint_wave,
    quantize_to_beat,
)

log = logging.getLogger(__name__)

# ---- audio

# deck A plays, deck B only exists during a crossfade
class Engine(QObject):
    metadata_changed = Signal(object)

    # ------------------------------------------------------------
    def __init__(self):
        super().__init__(QApplication.instance())
        self.decks = []
        for _ in range(2):
            pl, out = QMediaPlayer(self), QAudioOutput(self)
            prime(pl, out)
            pl.setAudioOutput(out)
            self.decks.append((pl, out))
        self.volume = 0.7
        self._closed = False
        self.path = ""
        self.next_path = ""
        self.loop: tuple[Track, Cue] | None = None
        self.snap_to_beat = False
        self.timing_track: Track | None = None
        self.next_track: Track | None = None
        self.metronome = Metronome(self)
        self.metronome.setParent(self)
        # a position asked while the media still loads: the backend drops it, so it is kept
        # and set once the media is there
        self.pending_seek: int | None = None
        for pl, _ in self.decks:
            pl.positionChanged.connect(self.position_changed)
            pl.playbackStateChanged.connect(self.state_changed)
            pl.mediaStatusChanged.connect(self.status_changed)

    @Slot(int)
    def position_changed(self, ms):
        if self.sender() is self.a:
            self.metronome.sync(ms)

    @Slot(QMediaPlayer.PlaybackState)
    def state_changed(self, _state):
        if self.sender() is self.a:
            self.metronome.transport()

    @Slot(QMediaPlayer.MediaStatus)
    def status_changed(self, status):
        if (
            self.sender() is self.a
            and self.pending_seek is not None
            and status
            in (
                QMediaPlayer.LoadedMedia,
                QMediaPlayer.BufferingMedia,
                QMediaPlayer.BufferedMedia,
            )
        ):
            at, self.pending_seek = self.pending_seek, None
            self.a.setPosition(at)
            self.metronome.transport()

    @property
    def a(self) -> QMediaPlayer:
        return self.decks[0][0]

    def set_volume(self, v: float):
        self.volume = max(0.0, min(1.0, v))
        self.decks[0][1].setVolume(self.volume)

    # ------------------------------------------------------------
    def play(self, path: str, track: Track | None = None) -> bool:
        if not os.path.isfile(path):
            return False
        source = QUrl.fromLocalFile(path)
        if (
            self.path == path
            and not self.next_path
            and self.a.source() == source
            and self.a.mediaStatus() != QMediaPlayer.InvalidMedia
        ):
            self.a.stop()
            self.a.setPosition(0)
            self.timing_track = track
            self.decks[0][1].setVolume(self.volume)
            self.a.play()
            return True
        self.stop()
        self.timing_track = track
        self.path = path
        self.a.setSource(source)
        self.decks[0][1].setVolume(self.volume)
        self.a.play()
        return True

    # attention -> bug = pause during a crossfade stopped the old track only: the next one was heard on, and took over
    def toggle(self):
        decks = [pl for pl, _ in self.decks] if self.next_path else [self.a]
        going = [pl for pl in decks if pl.playbackState() == QMediaPlayer.PlayingState]
        for pl in going or [pl for pl in decks if pl.playbackState() == QMediaPlayer.PausedState] or [self.a]:
            if going:
                pl.pause()
            else:
                pl.play()

    # a crossfade that was paused waits
    @property
    def held(self) -> bool:
        return any(pl.playbackState() == QMediaPlayer.PausedState for pl, _ in self.decks)

    def stop(self):
        self.pending_seek = None
        for pl, _ in self.decks:
            pl.stop()
            pl.setSource(QUrl())
        self.decks[1][1].setVolume(0)
        self.path = self.next_path = ""
        self.timing_track = self.next_track = None
        self.metronome.stop_audio()

    # attention -> bug = a cue or a needle set before play started the track from 0:00: the
    # FFmpeg backend ignores a position set while the media loads
    def seek(self, ms: float):
        at = max(0, int(ms))
        if self.a.mediaStatus() in (QMediaPlayer.LoadingMedia, QMediaPlayer.NoMedia):
            self.pending_seek = at
        else:
            self.pending_seek = None
        self.a.setPosition(at)
        self.metronome.transport()

    @property
    def playing(self) -> bool:
        return self.a.playbackState() == QMediaPlayer.PlayingState

    def fade_to(self, path: str, track: Track | None = None):
        b, out = self.decks[1]
        out.setVolume(0)
        b.setSource(QUrl.fromLocalFile(path))
        b.play()
        self.next_path = path
        self.next_track = track
        self.metronome.stop_audio()

    # ------------------------------------------------------------
    # k 0..1, returns True once B took over
    def fade(self, k: float) -> bool:
        self.decks[0][1].setVolume(self.volume * (1 - k))
        self.decks[1][1].setVolume(self.volume * k)
        if k < 1:
            return False
        self.a.stop()
        self.a.setSource(QUrl())
        self.decks.reverse()
        self.path, self.next_path = self.next_path, ""
        self.timing_track, self.next_track = self.next_track, None
        self.metronome.transport()
        return True

    def close(self):
        if self._closed:
            return
        self._closed = True
        for pl, _ in self.decks:
            pl.positionChanged.disconnect(self.position_changed)
            pl.playbackStateChanged.disconnect(self.state_changed)
        self.metronome.close()
        for pl, _ in self.decks:
            pl.stop()
            pl.setSource(QUrl())

# ------------------------------------------------------------
class WaveView(ZoomWave):
    dropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.dropped.emit(u.toLocalFile())
                return

# ------------------------------------------------------------
# needs a playlist context to continue; resolve(track) gives the file to play
class Player(QFrame):
    dropped = Signal(str)
    changed = Signal()  # the track moved on (continue mode) or its cues changed
    touched = Signal()  # the cues were edited here (a project has to be saved)

    # ------------------------------------------------------------
    def __init__(self, engine: Engine, loader: Loader, cfg: dict, parent=None):
        super().__init__(parent)
        self.engine, self.loader, self.cfg = engine, loader, cfg
        self.track: Track | None = None
        self._shown_loop: Cue | None = None
        self.path = ""
        self.tracks: list[Track] = []
        self.place = 0  # where the track sits in the list, a playlist can hold it twice
        self.resolve = lambda t: t.path
        self.loop: Cue | None = None
        self.fading = 0.0
        # Cue position when this track is not playing.
        self.mark = 0.0
        self.refused = ""  # the path the player said it cannot play

        self.setStyleSheet("QFrame { background: #12121c; }")
        self.setAcceptDrops(True)
        top = QHBoxLayout()
        self.art = QLabel("")
        self.art.setFixedSize(52, 52)
        self.art.setStyleSheet(f"background: {theme.BG_MED};")
        info = QVBoxLayout()
        self.title = QLabel(tr("No track loaded, pick one in the list or drop a file"))
        self.title.setStyleSheet("font-weight: bold;")
        self.meta = QLabel("")
        self.meta.setStyleSheet(f"color: {theme.FG_MUTED}; font-size: 9pt;")
        self.view = WaveView()
        self.view.setMinimumHeight(86)
        info.addWidget(self.title)
        info.addWidget(self.meta)
        wave_row = QHBoxLayout()
        wave_row.addWidget(self.view, 1)
        self.zoom_controls = ZoomControls(self.view)
        wave_row.addWidget(self.zoom_controls)
        info.addLayout(wave_row, 1)
        top.addWidget(self.art)
        top.addLayout(info, 1)

        self.transport_controls = QWidget()
        bar = QHBoxLayout(self.transport_controls)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(5)
        self.btn = QToolButton()
        self.btn.setText("▶")
        self.btn.setFixedWidth(34)
        self.btn.setAccessibleName(tr("Play or pause playback"))
        self.btn.setToolTip(tr("Start or pause preview playback (Space/P)"))
        self.btn.clicked.connect(self.toggle)
        self.time = QLabel(clock(0))
        self.time.setStyleSheet("font-family: Consolas, monospace;")
        bar.addWidget(self.btn)
        bar.addWidget(self.time)
        bar.addWidget(QLabel(tr("Hot cues")))
        self.pads = []
        for i in range(8):
            b = QPushButton("ABCDEFGH"[i])
            b.setFixedSize(26, 26)
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.clicked.connect(lambda _=False, *_rest, s=i: self.pad(s))
            b.customContextMenuRequested.connect(
                lambda pos=None, *_, s=i: self.show_pad_menu(s, pos)
            )
            self.pads.append(b)
            bar.addWidget(b)
        self.snap_btn = QPushButton("S")
        self.snap_btn.setFixedSize(30, 26)
        self.snap_btn.setAccessibleName(tr("Snap to beat"))
        self.snap_btn.setCheckable(True)
        self.snap_btn.setChecked(engine.snap_to_beat)
        self.snap_btn.setToolTip(tr("Snap new and moved cues to the nearest beat (S)"))
        self.snap_btn.toggled.connect(self.set_snap_to_beat)
        self.set_snap_to_beat(engine.snap_to_beat)
        bar.addWidget(self.snap_btn)
        self.metronome_controls = MetronomeControls(
            engine, lambda: self.track, compact=True
        )
        bar.addWidget(self.metronome_controls)
        playback = QHBoxLayout()
        playback.addStretch(1)
        self.mode = QComboBox()
        self.mode.addItems([tr("Single"), tr("Continue")])
        self.fade_box = QSpinBox()
        self.fade_box.setRange(0, 10)
        self.fade_box.setSuffix(tr(" s"))
        self.fade_box.setValue(int(cfg.get("crossfade", 3)))
        self.fade_box.valueChanged.connect(lambda v=None, *_: cfg.__setitem__("crossfade", v))
        playback.addWidget(self.mode)
        playback.addWidget(QLabel(tr("Fade")))
        playback.addWidget(self.fade_box)
        self.toolbar = QGridLayout()
        self.toolbar.setColumnStretch(1, 1)
        self.toolbar.addWidget(self.transport_controls, 0, 0)
        self.toolbar.addLayout(playback, 0, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 4)
        lay.addLayout(top, 1)
        lay.addLayout(self.toolbar)

        self.view.seek.connect(self.seek)
        self.view.need_hi.connect(self.want_hi)
        self.view.cue_moved.connect(self.cue_moved)
        self.view.grid_moved.connect(self.grid_moved)
        self.view.dropped.connect(self.dropped)
        loader.ready.connect(self.wave_ready)
        loader.hi_ready.connect(self.hi_ready)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(40)
        self.refresh_pads()

    # ---- loading

    def load(self, t: Track, path: str):
        self.engine.loop = None
        self.place = 0
        self.track, self.path, self.mark = t, path, 0.0
        if self.here():
            self.engine.timing_track = t
        self.refused = ""
        self.title.setText(f"{t.artist}  -  {t.title}" if t.artist else t.title)
        self.refresh_meta()
        self.metronome_controls.refresh()
        self.view.mode = self.cfg.get("waveform_color", "RGB")
        self.view.show_track(t, self.loader.get(path) if path else None)
        self.view.set_pos(0.0)
        self.set_art(path)
        self.refresh_pads()

    def refresh_meta(self):
        if not self.track:
            self.meta.clear()
            return
        t = self.track
        k = keys.name(t.key, self.cfg.get("key_format", "Open Key"))
        self.meta.setText(
            "  |  ".join(
                s
                for s in (
                    f"BPM {t.bpm:.2f}" if t.bpm else "",
                    k,
                    f"{t.gain:+.1f} dB" if t.gain else "",
                    clock(t.duration * 1000),
                )
                if s
            )
        )

    def set_art(self, path: str):
        img = tags.artwork(path) if path else None
        pm = QPixmap()
        if img and pm.loadFromData(img):
            self.art.setPixmap(
                pm.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        else:
            self.art.clear()

    def wave_ready(self, path: str, wave):
        if path == self.path:
            self.view.show_track(self.track, wave)

    def want_hi(self):
        if self.path:
            h = self.loader.get_hi(self.path)
            if h is not None:
                self.view.set_hi(h)

    def hi_ready(self, path: str, arr):
        if path == self.path and arr is not None:
            self.view.set_hi(arr)

    # ---- transport

    # attention -> bug = a track whose file was not found has an empty path, and an idle engine has one too: the
    # two matched, the needle went back to 0 at each tick and a cue was set at 0:00
    def here(self) -> bool:
        return bool(self.path) and self.engine.path == self.path

    # ------------------------------------------------------------
    # the playing position, or the needle where the user put it
    def position(self) -> float:
        return (
            float(self.engine.a.position())
            if self.here()
            else self.mark
        )

    # moves the needle, without playing when the track is not the one playing
    def seek(self, ms: float):
        self.mark = max(0.0, ms)
        if self.here():
            self.engine.seek(ms)
        self.view.set_pos(self.mark)

    def play(self):
        if not self.track:
            return
        if self.here():
            self.engine.timing_track = self.track
            if not self.engine.playing:
                self.engine.toggle()
        elif self.engine.play(self.path, self.track):
            if self.mark > 0:
                self.engine.seek(self.mark)
        else:
            self.title.setText(tr("File not found: {path}", path=self.path))

    def toggle(self):
        if self.here() and self.engine.playing:
            self.engine.toggle()
        else:
            self.play()

    def stop(self):
        self.engine.stop()
        self.loop = None

    # ------------------------------------------------------------
    def tick(self):
        self.metronome_controls.refresh()
        self.snap_btn.setChecked(self.engine.snap_to_beat)
        self.view.snap_to_beat = self.engine.snap_to_beat
        if self.loop is not self._shown_loop:
            self.refresh_pads()
        on = self.engine.playing and self.here()
        self.btn.setText("⏸" if on else "▶")
        if not self.here():
            self.time.setText(f"{clock(self.mark)} / {clock(self.view.dur)}")
            return
        # attention -> bug = a file the player cannot read (damaged, a format it does not know)
        # stayed there without a word, the play button doing nothing
        if (
            self.engine.a.mediaStatus() == QMediaPlayer.InvalidMedia
            and self.refused != self.path
        ):
            self.refused = self.path
            why = self.engine.a.errorString() or tr("the file cannot be read")
            log.warning("cannot play %s: %s", self.path, why)
            self.title.setText(
                tr("Cannot play {name}: {why}", name=os.path.basename(self.path), why=why)
            )
        pos = self.engine.a.position()
        # the length the player reads wins over the one of the tags, which can be wrong (a VBR
        # MP3 without its header): the waveform, the needle and the time left follow the audio
        # attention -> bug = a tag of 291.9 s on 251.6 s of audio put the needle 14 percent off
        known = self.engine.a.duration()
        if known > 0 and abs(known - self.view.dur) > 500:
            if self.view.start == 0.0 and self.view.span == self.view.dur:
                self.view.span = float(known)  # not zoomed: the whole track stays in view
            self.view.dur = float(known)
            self.view.update()
        self.time.setText(f"{clock(pos)} / {clock(self.view.dur)}")
        if pos != self.view.needle:
            self.view.set_pos(pos)
        if self.engine.timing_track is not self.track:
            self.fading = 0.0
            return
        if self.loop and on and pos >= self.loop.start + self.loop.length:
            self.engine.seek(self.loop.start)
            return
        if self.fading:
            # attention -> bug = another track was played or the engine stopped during the crossfade:
            # stepping the stale fade would cut the new track and load the old next one
            if self.engine.next_path:
                if not self.engine.held:
                    self.step_fade()
            else:
                self.fading = 0.0
        elif on and self.mode.currentIndex() == 1 and self.view.dur > 0:
            fade_ms = self.fade_box.value() * 1000
            if pos >= self.view.dur - max(fade_ms, 300):
                self.start_next(fade_ms)

    # --------------------------------------------------------------
    def start_next(self, fade_ms: int):
        if not self.track or self.track not in self.tracks:
            return
        # attention -> bug = a track that is twice in the playlist sent it back to the first one: A B A C played
        # A B A B for ever and never reached C
        i = self.place
        if i >= len(self.tracks) or self.tracks[i] is not self.track:
            i = self.tracks.index(self.track)
        for place, t in enumerate(self.tracks[i + 1 :], i + 1):
            p = self.resolve(t)
            if p and os.path.isfile(p):
                break
        else:
            return
        self.next = (t, p, place)
        if fade_ms <= 0:
            self.load(t, p)
            self.place = place
            self.engine.play(p, t)
            self.changed.emit()
            return
        self.engine.fade_to(p, t)
        self.fading = 0.001
        self.fade_len = fade_ms

    def step_fade(self):
        self.fading += 40 / self.fade_len
        if self.engine.fade(min(1.0, self.fading)):
            self.fading = 0.0
            t, p, place = self.next
            self.load(t, p)
            self.place = place
            self.changed.emit()

    # ---- cues

    # ------------------------------------------------------
    # A pad or key: sets the cue when the slot is free, otherwise goes to it (and plays
    # from it when play is set). delete: remove it, by default when ctrl is held
    def pad(self, slot: int, play: bool = False, delete: bool | None = None):
        if not self.track:
            return
        c = next((c for c in self.track.cues if c.hotcue == slot), None)
        if delete is None:
            delete = bool(QApplication.keyboardModifiers() & Qt.ControlModifier)
        if c is not None and delete:
            cuehistory.mark(self.track)
            self.track.cues.remove(c)
            if self.loop is c:
                self.loop = None
        elif c is None:
            cuehistory.mark(self.track)
            pos = (
                quantize_to_beat(self.track, self.position())
                if self.engine.snap_to_beat
                else self.position()
            )
            self.track.cues.append(Cue(kind=CUE, start=pos, hotcue=slot))
        elif c.is_loop:
            self.loop = None if self.loop is c else c
            if self.loop:
                self.seek(c.start)
                if play:
                    self.play()
            self.refresh_pads()
            return
        else:
            # a pad only moves the needle, a key also plays from the cue
            self.seek(c.start)
            if play:
                self.play()
            return
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()

    def cue_moved(self, _c: Cue):
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()

    def grid_moved(self, _track: Track):
        self.refresh_meta()
        self.metronome_controls.refresh()
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()

    # ------------------------------------------------------------
    # Ctrl+Z / Ctrl+Y on the cues of the loaded track
    def undo(self, redo: bool = False) -> bool:
        if not self.track or not (cuehistory.redo if redo else cuehistory.undo)(
            self.track
        ):
            return False
        self.refresh_meta()
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()
        return True

    # ------------------------------------------------------------
    def pad_menu(self, slot: int) -> QMenu:
        menu = QMenu(self.pads[slot])
        for beats in LOOP_BEATS:
            menu.addAction(
                tr("Set {beats}-beat loop", beats=beats),
                lambda _checked=False, *_, s=slot, n=beats: self.set_loop(s, n),
            )
        if self.track and any(c.hotcue == slot for c in self.track.cues):
            menu.addSeparator()
            menu.addAction(
                tr("Remove cue {letter}", letter=chr(ord("A") + slot)),
                lambda _checked=False, *_, s=slot: self.remove_pad(s),
            )
        return menu

    def show_pad_menu(self, slot: int, pos):
        menu = self.pad_menu(slot)
        try:
            menu.exec(self.pads[slot].mapToGlobal(pos))
        finally:
            menu.deleteLater()

    # --------------------------------------------------------------
    def remove_pad(self, slot: int):
        if not self.track:
            return
        cue = next((c for c in self.track.cues if c.hotcue == slot), None)
        if cue is None:
            return
        cuehistory.mark(self.track)
        self.track.cues.remove(cue)
        if self.loop is cue:
            self.loop = None
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()

    # ------------------------------------------------------------
    def set_loop(self, slot: int, beats: int = 4):
        if not self.track:
            return
        if beats not in LOOP_BEATS:
            raise ValueError(f"Loop length must be one of {LOOP_BEATS} beats")
        pos = self.position()
        if self.engine.snap_to_beat:
            pos = quantize_to_beat(self.track, pos)
        beat = 60000 / self.track.bpm if self.track.bpm else 500
        cuehistory.mark(self.track)
        previous = next((c for c in self.track.cues if c.hotcue == slot), None)
        was_active = previous is not None and self.loop is previous
        self.track.cues = [c for c in self.track.cues if c.hotcue != slot]
        cue = Cue(kind=LOOP, start=pos, length=beats * beat, hotcue=slot)
        self.track.cues.append(cue)
        if was_active:
            self.loop = cue
        self.refresh_pads()
        self.changed.emit()
        self.touched.emit()

    def set_snap_to_beat(self, enabled: bool):
        self.engine.snap_to_beat = enabled
        self.view.snap_to_beat = enabled
        self.snap_btn.setText("S")
        self.snap_btn.setStyleSheet(
            "QPushButton { padding: 0; }"
            f"QPushButton:checked {{ background: {theme.ACCENT}; font-weight: bold; }}"
        )

    # ------------------------------------------------------------
    def refresh_pads(self):
        active_loop = self.loop
        if (
            self.engine.loop is not None
            and self.engine.loop[0] is self.track
            and active_loop is None
        ):
            self.engine.loop = None
        self._shown_loop = active_loop
        if active_loop is not None and not (
            self.track and any(c is active_loop for c in self.track.cues)
        ):
            self.loop = None
        self.view.update()
        used = {c.hotcue: c for c in self.track.cues} if self.track else {}
        for i, b in enumerate(self.pads):
            c = used.get(i)
            if c is None:
                b.setStyleSheet(
                    f"background: {theme.BG_MED}; color: {theme.FG_MUTED}; padding: 0;"
                )
                b.setToolTip(
                    tr(
                        "click or key {key}: set a cue at the needle (playing or not), right-click: create a 1, 2, 4 or 8 beat loop",
                        key="ABCDEFGH"[i],
                    )
                )
            else:
                col = cue_color(c)
                active = c.is_loop and active_loop is c
                border = (
                    " border: 2px solid white;"
                    if active
                    else f" border: 1px solid {theme.FG_MUTED};"
                    if c.is_loop
                    else ""
                )
                b.setStyleSheet(
                    f"background: {col}; color: black; font-weight: bold; padding: 0;{border}"
                )
                fields = {
                    "name": c.name or tr("Cue"),
                    "time": clock(c.start),
                    "length": clock(c.length),
                    "key": chr(ord("A") + i),
                }
                if not c.is_loop:
                    text = tr(
                        "{name} at {time}; key {key}: jump/play; right-click: loop length or remove; ctrl+click or shift+key: delete",
                        **fields,
                    )
                elif active:
                    text = tr(
                        "{name} at {time} ({length}, click to deactivate loop); key {key}: jump/play; right-click: loop length or remove; ctrl+click or shift+key: delete",
                        **fields,
                    )
                else:
                    text = tr(
                        "{name} at {time} ({length}, click to activate loop); key {key}: jump/play; right-click: loop length or remove; ctrl+click or shift+key: delete",
                        **fields,
                    )
                b.setToolTip(text)
        self.view.update()

    @property
    def loop(self) -> Cue | None:
        state = self.engine.loop
        if state is None or state[0] is not self.track:
            return None
        return state[1]

    @loop.setter
    def loop(self, cue: Cue | None):
        if cue is None:
            if self.engine.loop is not None and self.engine.loop[0] is self.track:
                self.engine.loop = None
        elif self.track is not None:
            self.engine.loop = (self.track, cue)

    # ---- drops

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.dropped.emit(u.toLocalFile())
                return

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)
