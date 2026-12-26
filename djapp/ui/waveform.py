# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Waveform overview for the player and the timeline: background computation, a disk cache and a memory cache.

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from collections import OrderedDict
from time import monotonic

from PySide6.QtCore import QObject, QThread, Signal

from ..settings import cache_dir

COLS = 1200
# waves kept in memory (about 170 KB each as tuples) and tracks decoded ahead
KEEP = 48
AHEAD = 64
# the zoomed view: columns per second, computed when the user first zooms in on a track
HI_PER_SEC = 1000
KEEP_HI = 4

# (low, mid, high) 0..1 per column
Wave = list[tuple[float, float, float]]
log = logging.getLogger(__name__)

# raised when the waveform of a same file comes out different: the cache is made again
WAVE_VERSION = 2

def key(path: str) -> str:
    st = os.stat(path)
    raw = (
        f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{int(st.st_mtime)}"
        f"|{WAVE_VERSION}"
    )
    # attention -> bug = a file name with half a surrogate pair does not fit in UTF-8: the playlist that held it did not open
    return hashlib.sha1(raw.encode("utf-8", "surrogatepass")).hexdigest()

# what a file looks like from outside, None when it is not there
def stamp(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, int(st.st_mtime)

def cache_file(path: str):
    d = cache_dir() / "wave"
    d.mkdir(exist_ok=True)
    return d / (key(path) + ".bin")

# ------------------------------------------------------------
def load(path: str) -> Wave | None:
    try:
        raw = cache_file(path).read_bytes()
    except OSError:
        return None
    if len(raw) != COLS * 3:
        return None
    return [
        (raw[i] / 255, raw[i + 1] / 255, raw[i + 2] / 255)
        for i in range(0, len(raw), 3)
    ]

# ------------------------------------------------------------
def write_cache(path, raw: bytes):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
    ) as stream:
        tmp = stream.name
        try:
            stream.write(raw)
        except BaseException:
            stream.close()
            os.unlink(tmp)
            raise
    try:
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

# attention -> bug = with the disk of the cache full a track was read whole, then its waveform was thrown away: none showed
# until the program was started again. What cannot be kept is shown all the same
def store(path, raw: bytes):
    try:
        write_cache(path, raw)
    except OSError as e:
        log.warning("waveform not kept: %s", e)

# ------------------------------------------------------------
def compute(path: str, cancel=None) -> Wave:
    import numpy as np

    from ..analysis import Audio

    b = Audio(path, cancel=cancel).at(COLS)
    wave = list(zip(b.low.tolist(), b.mid.tolist(), b.high.tolist(), strict=True))
    if b.low.any() or b.mid.any() or b.high.any():
        f = cache_file(path)
        store(
            f,
            np.rint(np.stack([b.low, b.mid, b.high], axis=1) * 255)
            .astype(np.uint8)
            .tobytes(),
        )
    return wave

def hi_file(path: str):
    d = cache_dir() / "wave"
    d.mkdir(exist_ok=True)
    return d / (key(path) + f".hi{HI_PER_SEC}")

# ------------------------------------------------------------
# (n, 3) float array 0..1, None when not computed yet
def load_hi(path: str):
    import numpy as np

    try:
        raw = hi_file(path).read_bytes()
    except OSError:
        return None
    if len(raw) % 3 or len(raw) < COLS * 3:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.float32)
    arr /= 255
    return arr

# ------------------------------------------------------------
def compute_hi(path: str, cancel=None):
    import numpy as np

    from ..analysis import Audio

    a = Audio(path, detail=HI_PER_SEC, cancel=cancel)
    b = a.at(max(COLS, round(a.seconds * HI_PER_SEC)))
    arr = np.stack([b.low, b.mid, b.high], axis=1).astype(np.float32)
    if arr.any():
        f = hi_file(path)
        store(f, np.rint(arr * 255).astype(np.uint8).tobytes())
    return arr

# ------------------------------------------------------------
class _HiThread(QThread):
    ready = Signal(str, object)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self.halt = False

    def run(self):
        from ..analysis import Cancelled

        try:
            h = load_hi(self.path)
            self.ready.emit(
                self.path,
                h if h is not None else compute_hi(self.path, lambda: self.halt),
            )
        except Cancelled:
            return
        except Exception:
            log.warning(
                "cannot load detailed waveform for %s", self.path, exc_info=True
            )
            self.ready.emit(self.path, None)

class _Thread(QThread):
    ready = Signal(str, object)

    def __init__(self, paths: list[str]):
        super().__init__()
        self.paths = paths
        self.halt = False

    def run(self):
        from ..analysis import Cancelled

        for p in self.paths:
            if self.halt:
                return
            try:
                self.ready.emit(p, load(p) or compute(p, lambda: self.halt))
            except Cancelled:
                return
            except Exception:
                log.warning("cannot load waveform for %s", p, exc_info=True)
                self.ready.emit(p, None)

# ------------------------------------------------------------
# one decoding thread at a time, requests queue up, the newest first
class Loader(QObject):
    ready = Signal(str, object)
    hi_ready = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.queue: list[str] = []
        self.th: _Thread | None = None
        self.mem: OrderedDict[str, Wave] = OrderedDict()
        # attention -> bug = a file that cannot be decoded was decoded again at each opening of a playlist
        self.failed: set[str] = set()
        # the files that gave nothing (not read, or silent), with what each looked like then
        self.flat: dict[str, tuple | None] = {}
        self.hi: OrderedDict = OrderedDict()
        self.hi_queue: list[str] = []
        self.hi_th: _HiThread | None = None

    def keep(self, path: str, wave: Wave):
        self.mem[path] = wave
        self.mem.move_to_end(path)
        while len(self.mem) > KEEP:
            self.mem.popitem(last=False)

    # ------------------------------------------------------------
    # attention -> bug = a file that could not be read once (its drive not plugged yet) kept a flat waveform until the
    # program was started again. It is read again once the file is there, or has changed
    def retry(self, path: str):
        if path in self.flat and self.flat[path] != stamp(path):
            del self.flat[path]
            self.mem.pop(path, None)
            self.failed.discard(path)

    def get(self, path: str) -> Wave | None:
        self.retry(path)
        if path in self.mem:
            self.mem.move_to_end(path)
            return self.mem[path]
        if path in self.failed:
            return None
        if self.th is not None and path in self.th.paths:
            return None
        w = load(path)
        if w:
            self.keep(path, w)
            return w
        if path in self.queue:
            self.queue.remove(path)
        self.queue.insert(0, path)
        self.pump()
        return None

    # ------------------------------------------------------------
    # the detailed wave now when it is there, else None and hi_ready comes later
    def get_hi(self, path: str):
        if path in self.hi:
            self.hi.move_to_end(path)
            return self.hi[path]
        if self.hi_th is not None and path == self.hi_th.path:
            return None
        h = load_hi(path)
        if h is not None:
            self.keep_hi(path, h)
            return h
        if path in self.hi_queue:
            self.hi_queue.remove(path)
        self.hi_queue.insert(0, path)
        self.pump_hi()
        return None

    def keep_hi(self, path: str, arr):
        self.hi[path] = arr
        self.hi.move_to_end(path)
        while len(self.hi) > KEEP_HI:
            self.hi.popitem(last=False)

    def pump_hi(self):
        if self.hi_th is not None or not self.hi_queue:
            return
        self.hi_th = _HiThread(self.hi_queue.pop(0))
        self.hi_th.ready.connect(self.hi_got)
        self.hi_th.finished.connect(self.hi_next)
        self.hi_th.start()

    def hi_got(self, path: str, arr):
        if arr is not None:
            self.keep_hi(path, arr)
        self.hi_ready.emit(path, arr)

    def hi_next(self):
        self.hi_th.deleteLater()
        self.hi_th = None
        self.pump_hi()

    # ------------------------------------------------------------
    # warm the disk cache for the first tracks; decode the rest on selection
    def prefetch(self, paths: list[str]):
        for p in paths[:AHEAD]:
            self.retry(p)
            if p in self.mem or p in self.queue or p in self.failed or (self.th is not None and p in self.th.paths):
                continue
            try:
                cached = cache_file(p).exists()
            except OSError:
                continue  # the file went away since its path was resolved
            if not cached:
                self.queue.append(p)
        self.pump()

    def pump(self):
        if self.th is not None or not self.queue:
            return
        p = self.queue.pop(0)
        self.th = _Thread([p])
        self.th.ready.connect(self.got)
        self.th.finished.connect(self.next)
        self.th.start()

    def got(self, path: str, wave):
        if wave:
            self.keep(path, wave)
        else:
            self.failed.add(path)
        if wave and any(max(c) > 0 for c in wave):
            self.flat.pop(path, None)
        else:
            self.flat[path] = stamp(path)
        self.ready.emit(path, wave)

    def next(self):
        self.th.deleteLater()
        self.th = None
        self.pump()

    # the decode of a running thread is given up at its next block, so this returns at once
    # attention -> bug = quitting froze the window up to 5 s while a long file was decoded, then refused to quit
    def stop(self, ms: int = 5000) -> bool:
        self.queue.clear()
        self.hi_queue.clear()
        deadline = monotonic() + max(0, ms) / 1000
        stopped = True
        for thread in (self.th, self.hi_th):
            if thread is not None:
                thread.halt = True
        for thread in (self.th, self.hi_th):
            if thread is not None:
                remaining = max(0, int((deadline - monotonic()) * 1000))
                if not thread.wait(remaining):
                    stopped = False
        return stopped
