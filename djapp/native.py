# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.1
# Fonction du fichier : Loader for the native fastcore library, which writes export.pdb and the ANLZ files and computes the waveform bands and tempo histograms.

# The program does not run without the library: there is no second version of what it does. From the sources it is built with
# python compile_core.py --native. Its outputs are checked against recorded ones (tests/core_prints.json).

from __future__ import annotations

import ctypes
import logging
import math
import sys
from pathlib import Path
from time import monotonic

log = logging.getLogger(__name__)

NAME = (
    "fastcore.dll"
    if sys.platform == "win32"
    else "libfastcore.dylib"
    if sys.platform == "darwin"
    else "libfastcore.so"
)
# 3: date added in track string 15, preview floors, pages of more than 255 rows, play history. 6: the pages and string rows of reference.py. 7: the sizes of the texts, the guards.
# A library of an older version writes the old bytes, it is refused
VERSION = 7
MAX_OUTPUT = 1 << 30
N_TABLES = 20
PAGE = 4096

u32 = ctypes.c_uint32

# the library exports neutral names, the code keeps the readable ones
NAMES = {
    "bb_version": "q0",
    "bb_pdb_build": "q1",
    "bb_pdb_write": "q2",
    "bb_anlz_build": "q3",
    "bb_fold": "q4",
    "bb_bands": "q5",
    "bb_phase_hist": "q6",
    "bb_page": "q7",
    "bb_string_row": "q8",
    "bb_faults": "q47",
}

# ------------------------------------------------------------
class Named:
    def __init__(self, dll):
        self.dll = dll

    def __getattr__(self, name: str):
        return getattr(self.dll, NAMES[name])

class TbTrack(ctypes.Structure):
    _fields_ = [
        (n, u32)
        for n in (
            "id",
            "art",
            "size",
            "samplerate",
            "bitrate",
            "track_no",
            "disc_no",
            "plays",
            "year",
            "color",
            "rating",
            "ftype",
        )
    ] + [
        ("bpm", ctypes.c_double),
        ("duration", ctypes.c_double),
        ("off", u32 * 14),
        ("len", u32 * 14),
    ]

class TbNode(ctypes.Structure):
    _fields_ = [(n, u32) for n in ("parent", "sort", "id", "folder", "off", "len")]

class TbEntry(ctypes.Structure):
    _fields_ = [(n, u32) for n in ("pos", "tid", "me")]

class TbWave(ctypes.Structure):
    _fields_ = [
        ("low", ctypes.c_void_p),
        ("mid", ctypes.c_void_p),
        ("high", ctypes.c_void_p),
        ("n", ctypes.c_int64),
    ]

class TbCue(ctypes.Structure):
    _fields_ = [
        ("hotcue", ctypes.c_int32),
        ("start", ctypes.c_double),
        ("length", ctypes.c_double),
        ("name_off", u32),
        ("name_len", u32),
        ("color_id", u32),
        ("rgb", u32),
    ]

class CoreError(RuntimeError):
    pass

BUILD_IT = "From the sources, build it with: python compile_core.py --native"

def load():
    path = Path(__file__).resolve().with_name(NAME)
    if not path.is_file():
        raise CoreError(f"{NAME} is missing from {path.parent}. {BUILD_IT}")
    try:
        # Restrict dependency lookup to the DLL's directory and Windows system DLLs.
        lib = Named(
            ctypes.CDLL(str(path), winmode=0x00000100 | 0x00000800)
            if sys.platform == "win32"
            else ctypes.CDLL(str(path))
        )
        lib.bb_version.argtypes = []
        lib.bb_version.restype = ctypes.c_int32
        if lib.bb_version() != VERSION:
            raise OSError(f"version {lib.bb_version()}, {VERSION} expected")
        log.info("native core loaded: %s", path.name)
        u8p, u32p = ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32)
        lib.bb_pdb_build.restype = ctypes.c_int64
        lib.bb_pdb_build.argtypes = [
            ctypes.POINTER(u8p),
            ctypes.POINTER(u32p),
            u32p,
            ctypes.POINTER(u8p),
            u8p,
            ctypes.c_void_p,
            ctypes.c_int64,
        ]
        lib.bb_page.restype = ctypes.c_int64
        lib.bb_page.argtypes = [u32, u32, u32, u32, ctypes.c_char_p, u32p, u32, ctypes.c_uint8, ctypes.c_void_p]
        lib.bb_string_row.restype = ctypes.c_int64
        lib.bb_string_row.argtypes = [ctypes.c_char_p, u32, ctypes.c_char_p, u32, ctypes.c_void_p, ctypes.c_int64]
        lib.bb_pdb_write.restype = ctypes.c_int64
        lib.bb_pdb_write.argtypes = [
            ctypes.POINTER(TbTrack),
            u32,
            ctypes.c_void_p,
            u32,
            ctypes.c_char_p,
            u32,
            ctypes.POINTER(TbNode),
            u32,
            ctypes.POINTER(TbEntry),
            u32,
            ctypes.POINTER(TbNode),
            u32,
            ctypes.POINTER(TbEntry),
            u32,
            ctypes.POINTER(u8p),
            ctypes.c_void_p,
            ctypes.c_int64,
        ]
        lib.bb_anlz_build.restype = ctypes.c_int32
        lib.bb_anlz_build.argtypes = (
            [
                ctypes.c_char_p,
                u32,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                u32,
                ctypes.POINTER(TbCue),
                u32,
                ctypes.POINTER(TbCue),
                u32,
                ctypes.c_void_p,
                u32,
            ]
            + [ctypes.POINTER(TbWave)] * 4
            + [
                ctypes.c_void_p,
                ctypes.c_int64,
                ctypes.c_void_p,
                ctypes.c_int64,
                ctypes.POINTER(ctypes.c_int64),
            ]
        )
        lib.bb_faults.restype = ctypes.c_int32
        lib.bb_faults.argtypes = [u32p, ctypes.c_int32]
        lib.bb_fold.restype = ctypes.c_int64
        lib.bb_fold.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_int32,
            ctypes.c_void_p,
        ]
        lib.bb_bands.restype = ctypes.c_int32
        lib.bb_bands.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lib.bb_phase_hist.restype = ctypes.c_int32
        lib.bb_phase_hist.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_void_p,
        ]
        return lib
    # AttributeError: a build with other export names
    except (OSError, AttributeError) as e:
        raise CoreError(f"{path} cannot be used: {e}. {BUILD_IT}") from e

LIB = load()

# what the guards of the core count, in the order of guard::Fault (core/fastcore.cpp)
FAULTS = [
    "a pointer, a size or a value was refused",
    "not enough memory",
    "a thread could not be started",
    "unexpected error",
]
KINDS = 8  # guard::FAULTS
_told = [0] * KINDS
_when = [0.0] * KINDS
QUIET = 60.0  # seconds between two lines about the same thing

# The core never writes the log itself, its threads must not wait: what it counted since the last look is said here
def report():
    now = (u32 * KINDS)()
    LIB.bb_faults(now, KINDS)
    for i, (what, n) in enumerate(zip(FAULTS, now)):
        if n != _told[i] and (not _told[i] or monotonic() - _when[i] > QUIET):
            log.error("native core: %s (%d since the start)", what, n)
            _told[i], _when[i] = n, monotonic()

# the error of a call the core refused, with its line in the log when a guard did it
def refused(error: Exception) -> Exception:
    report()
    return error

def _output_size(size: int) -> int:
    if not 0 < size <= MAX_OUTPUT:
        raise ValueError(f"Native output size is invalid or exceeds 1 GiB: {size}")
    return size

def _samples(y):
    import numpy as np

    array = np.ascontiguousarray(y, dtype=np.float32)
    if array.ndim != 1 or not np.isfinite(array).all():
        raise ValueError("Native audio input must be a finite one-dimensional array")
    return array

# ------------------------------------------------------------
# the export.pdb file from finished rows, see devicesql.build
def pdb_build(
    tables: dict[int, list[bytes]], static: dict[int, bytes], shifted: set[int]
) -> bytes:
    for page in static.values():
        if len(page) != PAGE:
            raise ValueError("a static page is not 4096 bytes")
    u8p, u32p = ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32)
    keep = []  # buffers must outlive the call
    rows = (u8p * N_TABLES)()
    lens = (u32p * N_TABLES)()
    counts = (ctypes.c_uint32 * N_TABLES)()
    stat = (u8p * N_TABLES)()
    flags = (ctypes.c_uint8 * N_TABLES)()
    for t in range(N_TABLES):
        if t in static:
            buf = ctypes.create_string_buffer(static[t], PAGE)
            keep.append(buf)
            stat[t] = ctypes.cast(buf, u8p)
        elif tables.get(t):
            blob = ctypes.create_string_buffer(
                b"".join(tables[t]), sum(len(r) for r in tables[t]) or 1
            )
            ln = (ctypes.c_uint32 * len(tables[t]))(*[len(r) for r in tables[t]])
            keep += [blob, ln]
            rows[t] = ctypes.cast(blob, u8p)
            lens[t] = ctypes.cast(ln, u32p)
            counts[t] = len(tables[t])
        flags[t] = 1 if t in shifted else 0
    size = LIB.bb_pdb_build(rows, lens, counts, stat, flags, None, 0)
    if size == 0:
        raise refused(ValueError("a row does not fit in a page"))
    out = ctypes.create_string_buffer(_output_size(size))
    if LIB.bb_pdb_build(rows, lens, counts, stat, flags, out, size) != size:
        raise RuntimeError("native pdb build changed its size")
    return out.raw

# ------------------------------------------------------------
# a data page of table `kind` from finished rows: its number, the next page and the sequence are given, `shifted` is the 0x20 stride of the rows
def page(number: int, kind: int, following: int, sequence: int, rows: list[bytes], shifted: bool) -> bytes:
    lens = (u32 * max(1, len(rows)))(*[len(r) for r in rows])
    out = ctypes.create_string_buffer(PAGE)
    if LIB.bb_page(number, kind, following, sequence, b"".join(rows), lens, len(rows), 1 if shifted else 0, out) != PAGE:
        raise refused(ValueError("the rows do not fit in one page"))
    return out.raw

# a row made of a fixed part and one string, as the rows of export.pdb are
def string_row(fixed: bytes, text: str) -> bytes:
    raw = text.encode("utf-8")
    size = LIB.bb_string_row(fixed, len(fixed), raw, len(raw), None, 0)
    if size < 0:
        raise refused(ValueError("the string cannot be written in a row"))
    out = ctypes.create_string_buffer(_output_size(size))
    if LIB.bb_string_row(fixed, len(fixed), raw, len(raw), out, size) != size:
        raise RuntimeError("native string row changed its size")
    return out.raw

# ------------------------------------------------------------
# mean of w consecutive samples, float32 in, float32 out
def fold(y, w: int):
    import numpy as np

    if not isinstance(w, int) or isinstance(w, bool) or not 0 < w <= 0x7FFFFFFF:
        raise ValueError("Native fold width must be a positive int32")
    y = _samples(y)
    out = np.empty(len(y) // w, dtype=np.float32)
    n = LIB.bb_fold(y.ctypes.data, len(y), w, out.ctypes.data)
    if n != len(out):
        raise refused(RuntimeError("Native fold returned an unexpected sample count"))
    return out[:n]

# ------------------------------------------------------------
# three float32 arrays of cols peaks, normalised.
# Zeros when the signal has fewer samples than columns
def bands(y, lo_sos, hi_sos, cols: int):
    import numpy as np

    if (
        not isinstance(cols, int)
        or isinstance(cols, bool)
        or not 0 <= cols <= MAX_OUTPUT // 12
    ):
        raise ValueError("Native waveform column count is invalid or too large")
    y = _samples(y)
    lo = np.ascontiguousarray(lo_sos, dtype=np.float64).reshape(-1)
    hi = np.ascontiguousarray(hi_sos, dtype=np.float64).reshape(-1)
    if lo.size != 6 or hi.size != 6:
        raise ValueError("Native filters must be one second order section")
    if (
        not np.isfinite(lo).all()
        or not np.isfinite(hi).all()
        or lo[3] != 1
        or hi[3] != 1
    ):
        raise ValueError("Native filters must be finite with normalized a0")
    out = [np.zeros(cols, dtype=np.float32) for _ in range(3)]
    if len(y) >= cols > 0:
        status = LIB.bb_bands(
            y.ctypes.data,
            len(y),
            lo.ctypes.data,
            hi.ctypes.data,
            cols,
            out[0].ctypes.data,
            out[1].ctypes.data,
            out[2].ctypes.data,
        )
        if status != 1:
            raise refused(RuntimeError(f"Native waveform calculation failed: {status}"))
    return out

# ------------------------------------------------------------
# One histogram of the onset weights per candidate tempo (the phase of each frame in bins, as numpy.bincount sums them).
# steps: the phase step of each candidate, in 1 / 2^bits of a bin
def phase_hist(flux, bits: int, bins: int, steps):
    import numpy as np

    flux = np.ascontiguousarray(flux, dtype=np.float64)
    steps = np.ascontiguousarray(steps, dtype=np.int64)
    if flux.ndim != 1 or steps.ndim != 1 or not 0 < bins <= 4096 or not 0 <= bits <= 62:
        raise ValueError("Native phase histogram inputs are out of range")
    out = np.empty((len(steps), bins), dtype=np.float64)
    if len(steps) == 0:
        return out
    ok = LIB.bb_phase_hist(
        flux.ctypes.data, len(flux), bits, bins, steps.ctypes.data, len(steps), out.ctypes.data
    )
    if ok != 1:
        raise refused(ValueError("Native phase steps are out of range"))
    return out

# ------------------------------------------------------------
def _u32(v) -> int:
    v = int(v)
    if not 0 <= v <= 0xFFFFFFFF:
        raise ValueError(f"{v} does not fit in an export.pdb field")
    return v

# ------------------------------------------------------------
def _blob(strings: list[str]):
    raw = [s.encode("utf-8") for s in strings]
    spans, pos = [], 0
    for r in raw:
        spans.append((_u32(pos), _u32(len(r))))
        pos += len(r)
        _u32(pos)
    return ctypes.create_string_buffer(b"".join(raw), pos + 1), spans

# ------------------------------------------------------------
# Builds the whole export.pdb. ValueError when a value is out of range or a row does not fit in a page.
# tracks: (id, art, size, samplerate, bitrate, track_no, disc_no, plays, year, color, rating, filetype, bpm, duration, [14 strings]);
# nodes: (parent, sort, id, folder, name); entries: (pos, track id, playlist id); history: (id, name) lists and (track id, list id, place) entries.
def pdb_write(
    tracks: list,
    nodes: list,
    entries: list,
    today: str,
    static: dict[int, bytes],
    history: tuple[list, list] = ([], []),
) -> bytes:
    if any(len(track) != 15 or len(track[14]) != 14 for track in tracks):
        raise ValueError("Native tracks require exactly 14 metadata strings")
    lists, plays = history
    for count in (len(tracks), len(nodes), len(entries), len(lists), len(plays)):
        _u32(count)
    for page in static.values():
        if len(page) != PAGE:
            raise ValueError("a static page is not 4096 bytes")
    strings = (
        [x for t in tracks for x in t[14]] + [n[4] for n in nodes] + [h[1] for h in lists]
    )
    blob, spans = _blob(strings)
    arr = (TbTrack * max(1, len(tracks)))()
    for i, t in enumerate(tracks):
        c = arr[i]
        (
            c.id,
            c.art,
            c.size,
            c.samplerate,
            c.bitrate,
            c.track_no,
            c.disc_no,
            c.plays,
            c.year,
            c.color,
            c.rating,
            c.ftype,
        ) = (_u32(v) for v in t[:12])
        c.bpm, c.duration = float(t[12]), float(t[13])
        if not math.isfinite(c.bpm) or not math.isfinite(c.duration):
            raise ValueError("Native track timing must be finite")
        for k in range(14):
            c.off[k], c.len[k] = spans[i * 14 + k]
    base = len(tracks) * 14
    narr = (TbNode * max(1, len(nodes)))()
    for i, n in enumerate(nodes):
        c = narr[i]
        c.parent, c.sort, c.id, c.folder = (_u32(v) for v in n[:4])
        c.off, c.len = spans[base + i]
    earr = (TbEntry * max(1, len(entries)))()
    for i, e in enumerate(entries):
        earr[i].pos, earr[i].tid, earr[i].me = (_u32(v) for v in e)
    # a history list rides in a TbNode (id and name), an entry in a TbEntry, its three u32 in row order
    base += len(nodes)
    harr = (TbNode * max(1, len(lists)))()
    for i, h in enumerate(lists):
        harr[i].id = _u32(h[0])
        harr[i].off, harr[i].len = spans[base + i]
    parr = (TbEntry * max(1, len(plays)))()
    for i, e in enumerate(plays):
        parr[i].pos, parr[i].tid, parr[i].me = (_u32(v) for v in e)
    u8p = ctypes.POINTER(ctypes.c_uint8)
    stat = (u8p * N_TABLES)()
    keep = []
    for t, page in static.items():
        buf = ctypes.create_string_buffer(page, PAGE)
        keep.append(buf)
        stat[t] = ctypes.cast(buf, u8p)
    day = today.encode("utf-8")
    args = (
        arr,
        len(tracks),
        blob,
        len(blob),
        day,
        len(day),
        narr,
        len(nodes),
        earr,
        len(entries),
        harr,
        len(lists),
        parr,
        len(plays),
        stat,
    )
    size = LIB.bb_pdb_write(*args, None, 0)
    if size == 0:
        raise refused(ValueError("a row does not fit in a page"))
    if size < 0:
        raise refused(ValueError("a value is out of range or a text cannot be written in export.pdb"))
    out = ctypes.create_string_buffer(_output_size(size))
    if LIB.bb_pdb_write(*args, out, size) != size:
        raise RuntimeError("native pdb write changed its size")
    return out.raw

# --------------------------------------------------
# ANLZ0000.DAT and .EXT of one track. hot / mem: (hotcue, start, length, stripped name, colour id, rgb);
# waves: the detail, 400, 100 and 1200 column Bands. ValueError for a value the files cannot hold
def anlz_build(
    path: str,
    bpm: float,
    duration: float,
    anchor: float,
    frames: int,
    hot: list,
    mem: list,
    waves: list,
) -> tuple[bytes, bytes]:
    if len(waves) != 4:
        raise ValueError("Native ANLZ requires exactly four waveforms")
    if not all(math.isfinite(value) for value in (bpm, duration, anchor)):
        raise ValueError("Native ANLZ timing must be finite")
    raw = path.encode("utf-8")
    for count in (len(raw), len(hot), len(mem)):
        _u32(count)
    blob, spans = _blob([c[3] for c in hot + mem])

    def cues(lst, first):
        arr = (TbCue * max(1, len(lst)))()
        for i, c in enumerate(lst):
            arr[i].hotcue, arr[i].start, arr[i].length = (
                int(c[0]),
                float(c[1]),
                float(c[2]),
            )
            if (
                not -0x80000000 <= int(c[0]) <= 0x7FFFFFFF
                or not math.isfinite(arr[i].start)
                or not math.isfinite(arr[i].length)
            ):
                raise ValueError("Native cue values are out of range")
            arr[i].name_off, arr[i].name_len = spans[first + i]
            arr[i].color_id, arr[i].rgb = _u32(c[4]), _u32(c[5])
        return arr

    harr, marr = cues(hot, 0), cues(mem, len(hot))
    keep, tw = [], []
    for b in waves:
        low, mid, high = (_samples(v) for v in (b.low, b.mid, b.high))
        if len(low) != len(mid) or len(low) != len(high):
            raise ValueError("Native waveform bands must have matching lengths")
        keep += [low, mid, high]
        tw.append(TbWave(low.ctypes.data, mid.ctypes.data, high.ctypes.data, len(low)))
    sizes = (ctypes.c_int64 * 2)()
    args = (
        raw,
        len(raw),
        float(bpm),
        float(duration),
        float(anchor),
        _u32(frames),
        harr,
        len(hot),
        marr,
        len(mem),
        blob,
        len(blob),
        *[ctypes.byref(w) for w in tw],
    )
    if LIB.bb_anlz_build(*args, None, 0, None, 0, sizes) != 0:
        raise refused(ValueError("a time or a text of the track does not fit in the analysis files"))
    dat, ext = (ctypes.create_string_buffer(_output_size(size)) for size in sizes)
    if LIB.bb_anlz_build(*args, dat, sizes[0], ext, sizes[1], sizes) != 0:
        raise RuntimeError("native analysis build failed on its second pass")
    return dat.raw, ext.raw
