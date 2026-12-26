# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Audio copy pipeline shared by every export: parallel copies, verification, Windows-safe file names and progress.

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import queue
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..model import Track
from .manifest import Cancelled, Manifest, replace, sha256_drive, sha256_file

# big writes are more sequential for a flash controller and cost fewer syscalls
COPY_BLOCK = 4 << 20
QUEUE = 8

_BAD = re.compile('[<>:"/\\\\|?*\x00-\x1f\ud800-\udfff]')
# Windows keeps these names for devices, with or without an extension, and a FAT key cannot hold them
_DEVICES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# ------------------------------------------------------------
@dataclass
class Report:
    tracks: int = 0
    missing: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    cached: int = 0
    reused: int = 0
    path: str = ""
    manifest: str = ""
    verified: int = 0  # files read back from the drive and found identical
    verified_size: int = 0
    kept: int = 0  # CDJ key: playlists already on the key that stay as they were
    replaced: list[str] = field(default_factory=list)
    added: int = 0  # CDJ key: playlists that were not on the key yet
    renamed: list[tuple[str, str]] = field(default_factory=list)  # CDJ key: names corrected on it, (old, new)
    skipped: list[str] = field(default_factory=list)  # lists that are never exported (names.exportable)
    # CDJ key: where the database this export replaced was saved, "" when there was none
    backup: str = ""
    # CDJ key: playlists none of whose files was found, not written
    left_out: list[str] = field(default_factory=list)
    # CDJ key: kept analysis files a player changed since the last export
    player_changed: list[str] = field(default_factory=list)
    # CDJ key: player settings files already on the key that fail a check, as (file, reason), left as they are
    settings_problems: list[tuple[str, str]] = field(default_factory=list)
    # CDJ key: player settings chosen in the program that were written to the file on the key
    settings_set: int = 0
    # CDJ key: tracks of playlists already on the key whose audio file is no longer on it, left out
    key_lost: list[str] = field(default_factory=list)
    # CDJ key, playlists taken off: their names, the files deleted with the bytes they held, and
    # the files that could not go (one line each)
    removed: list[str] = field(default_factory=list)
    deleted: int = 0
    freed: int = 0
    undeleted: list[str] = field(default_factory=list)

# the longest extension kept whole when a name is cut, in characters after the dot
EXT_LIMIT = 8

# ----------------------------------------------------------
# FAT32 friendly name, keeps the accents like rekordbox does
def safe_name(s: str, limit: int = 0) -> str:
    s = _BAD.sub("_", s).strip().rstrip(". ")
    if limit and len(s) > limit:
        stem, ext = os.path.splitext(s)
        # attention -> bug = "Dr. Dre & Snoop Dogg & ..." was read as the name "Dr" and an extension
        # of 56 characters, kept whole: the name went over the limit. An extension is short and
        # holds no space, anything else after a dot is part of the name
        if len(ext) - 1 > EXT_LIMIT or " " in ext:
            stem, ext = s, ""
        s = stem[: max(1, limit - len(ext))].rstrip(". ") + ext
    if s.split(".")[0].rstrip().upper() in _DEVICES:
        s = "_" + s
    return s or "_"

# ----------------------------------------------------------
# hands out destination names, never twice the same (case insensitive, FAT)
class Planner:
    def __init__(self):
        self.taken: set[str] = set()

    # the first name from rel, then rel (2), rel (3)... that nobody took in this export and
    # that fits(name) accepts. fits tells whether a file already sitting there may be used
    def claim(self, rel: str, fits=None) -> str:
        stem, ext = os.path.splitext(rel)
        cand, n = rel, 1
        while cand.lower() in self.taken or (fits is not None and not fits(cand)):
            n += 1
            cand = f"{stem} ({n}){ext}"
        self.taken.add(cand.lower())
        return cand

# ------------------------------------------------------
# USB key or card: one copy at a time, parallel writes fragment the FAT
# and the flash controller serialises them anyway
def removable(path: str) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    return ctypes.windll.kernel32.GetDriveTypeW(root) == 2

# a disk with moving heads (a hard disk, in the PC or in a USB box), which Windows calls a disk that "incurs a seek penalty".
# Two copies at once on it make the heads travel between them; one copy at a time is faster. False when it cannot be told:
# a flash disk, a network path, a volume Windows does not answer for
def has_heads(path: str) -> bool:
    if sys.platform != "win32":
        return False
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    return len(drive) == 2 and drive[1] == ":" and _heads(drive[0].upper())

# not kept in memory: a drive letter changes hands when a key or a box is plugged in or out
def _heads(letter: str) -> bool:
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    k.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    # no access rights asked: the volume is only questioned
    h = k.CreateFileW(f"\\\\.\\{letter}:", 0, 3, None, 3, 0, None)
    if h in (None, ctypes.c_void_p(-1).value):
        return False
    try:
        # STORAGE_PROPERTY_QUERY: StorageDeviceSeekPenaltyProperty (7), PropertyStandardQuery (0), one byte of extra
        query = (ctypes.c_ubyte * 12)(7, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        # DEVICE_SEEK_PENALTY_DESCRIPTOR: version, size, IncursSeekPenalty
        answer = (ctypes.c_ubyte * 12)()
        got = wintypes.DWORD()
        if not k.DeviceIoControl(h, 0x2D1400, query, 12, answer, 12, ctypes.byref(got), None) or got.value < 9:
            return False
        return answer[8] != 0
    finally:
        k.CloseHandle(h)

def same_drive(a: str, b: str) -> bool:
    return os.path.splitdrive(os.path.abspath(a))[0].upper() == os.path.splitdrive(os.path.abspath(b))[0].upper()

# --------------------------------
def same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False

SAMPLE = 64 << 10

# ----------------------------------------------------------
# same size, and the same bytes at the start, in the middle and at the end. 192 KB of
# each, not the whole audio, so a key full of tracks is not read twice. Two different
# songs of the same size do not match in practice
def same_content(a: str, b: str) -> bool:
    try:
        size = os.path.getsize(a)
        if size != os.path.getsize(b):
            return False
        if same_file(a, b):
            return True
        with open(a, "rb") as fa, open(b, "rb") as fb:
            for at in (0, max(0, (size - SAMPLE) // 2), max(0, size - SAMPLE)):
                fa.seek(at)
                fb.seek(at)
                if fa.read(SAMPLE) != fb.read(SAMPLE):
                    return False
    except OSError:
        return False
    return True

# ----------------------------------------------------------
def _todo(jobs) -> int:
    n = 0
    for s, d in jobs:
        try:
            size = os.path.getsize(s)
            if not (os.path.exists(d) and os.path.getsize(d) == size):
                n += size
        except OSError:
            pass
    return n

# ----------------------------------------------------------
# the first and the last 4 KB of both files are the same. A copy cut by a pulled key or a power failure keeps its size but
# is zeros where the data never reached the disk, and the end is the part that comes last
END = 4096

def ends_match(src: str, dst: str, size: int) -> bool:
    try:
        with open(src, "rb") as a, open(dst, "rb") as b:
            for at in (0, max(0, size - END)):
                a.seek(at)
                b.seek(at)
                if a.read(END) != b.read(END):
                    return False
    except OSError:
        return False
    return True

# the data of a file is on the disk before it takes its name. Some systems cannot be asked (a share): that is not a failure
def flushed(f):
    f.flush()
    try:
        os.fsync(f.fileno())
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise

# ----------------------------------------------------------
# (True, sha) when dst is already a good copy. The sha is None when it was trusted
# without reading, the manifest then keeps what it knows
def _already(src: str, dst: str, size: int, verify: bool) -> tuple[bool, str | None]:
    # attention -> bug = a track already on the key is its own source, opening it for writing empties
    # it. Nothing to copy
    # attention -> bug = it was hashed again when verifying, and a file damaged on the key since gave its own hash to the
    # checksum list: the check then found it intact. The hash of the last export stays, as long as size and date do
    if same_file(src, dst):
        return True, None
    # same size already there: a previous export, trusted unless verifying. Its two ends are looked at: a copy that was
    # cut keeps its size and is written again
    if os.path.exists(dst) and os.path.getsize(dst) == size:
        if not verify:
            return ends_match(src, dst, size), None
        # from the drive: a bad copy can still be good in the memory of the system
        sha = sha256_drive(dst)
        if sha256_file(src) == sha:
            return True, sha
    return False, None

# ----------------------------------------------------------
# bytes actually written, 0 when the file was already there. The copy is hashed
# on the way for the manifest, no second read
def copy_one(src: str, dst: str, verify: bool, man: Manifest | None = None) -> int:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    size = os.path.getsize(src)
    hit, sha = _already(src, dst, size, verify)
    if hit:
        if man:
            man.add(dst, man.known(dst) if sha is None else sha)
        return 0
    tmp = dst + ".part"
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                b = fi.read(COPY_BLOCK)
                if not b:
                    break
                h.update(b)
                fo.write(b)
            flushed(fo)
        replace(tmp, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    if man:
        man.add(dst, h.hexdigest())
    return size

# ------------------------------------------------------------------
# reads the sources in order, ahead of the writer, into a bounded queue. The
# source drive and the key are busy at the same time instead of taking turns.
# seen(i) is told each source read to its end, ahead of the writer
def _read_ahead(jobs, verify: bool, q: queue.Queue, stop: threading.Event, seen=None):
    def put(item) -> bool:
        while not stop.is_set():
            try:
                q.put(item, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    for i, (src, dst) in enumerate(jobs):
        try:
            size = os.path.getsize(src)
            hit, sha = _already(src, dst, size, verify)
            if hit:
                if not put((i, "skip", sha)):
                    return
                if seen:
                    seen(i)
                continue
            with open(src, "rb") as fi:
                if not put((i, "start", size)):
                    return
                while True:
                    b = fi.read(COPY_BLOCK)
                    if not b:
                        break
                    if not put((i, "data", b)):
                        return
            if not put((i, "end", None)):
                return
            if seen:
                seen(i)
        except OSError as e:
            if not put((i, "err", e)):
                return

# ----------------------------------------------------------
# the copy needs more room than the drive has: raised before the first byte is written
class NoRoom(ValueError):
    pass

def megabytes(n: int) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.2f} GB"
    return f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"

# a key too small is told before the copy, not after an hour of it: the bytes still to write
# against the free space of the drive of the first destination. extra is what a file adds
# beside its audio (analysis files on a CDJ key). A drive whose free space cannot be read is
# not refused
# attention -> bug = extra was counted for every file, the ones already on the key too: a
# key that holds 2000 tracks asked for 1 GB free to take one more, and taking a playlist off
# a full key was refused. A file already there with the same size costs nothing
def check_room(jobs: list[tuple[str, str]], extra: int = 0):
    if not jobs:
        return
    folder = os.path.dirname(os.path.abspath(jobs[0][1]))
    while folder and not os.path.isdir(folder):
        parent = os.path.dirname(folder)
        if parent == folder:
            return
        folder = parent
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    need = 0
    for src, dst in jobs:
        try:
            size = os.path.getsize(src)
            if not (os.path.exists(dst) and os.path.getsize(dst) == size):
                need += size + extra
        except OSError:
            pass
    if need > free:
        root = os.path.splitdrive(folder)[0] or folder
        raise NoRoom(
            f"Not enough room on {root}: the copy needs {megabytes(need)} and the drive has "
            f"{megabytes(free)} free. No audio was copied."
        )

# ----------------------------------------------------------
# one writer fed by a reader thread: for a removable drive, where parallel writes
# do not help but waiting for each read before writing does
def copy_pipelined(
    jobs: list[tuple[str, str]],
    verify: bool,
    cancel: threading.Event | None = None,
    progress=None,
    man: Manifest | None = None,
    seen=None,
) -> list[str]:
    errors, written = [], 0
    todo = _todo(jobs)
    q: queue.Queue = queue.Queue(maxsize=QUEUE)
    stop = threading.Event()
    reader = threading.Thread(
        target=_read_ahead, args=(jobs, verify, q, stop, seen), daemon=True
    )
    t0 = time.monotonic()
    reader.start()

    fo, h, tmp, failed, size = None, None, "", None, 0

    def drop():
        nonlocal fo
        if fo is not None:
            # attention -> bug = closing writes what is left in memory and fails again: one small file refused by the key
            # ended the whole copy
            with contextlib.suppress(OSError):
                fo.close()
            fo = None
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    try:
        done = 0
        while done < len(jobs):
            try:
                i, kind, payload = q.get(timeout=0.5)
            except queue.Empty:
                if cancel is not None and cancel.is_set():
                    raise Cancelled() from None
                # its last item may have come between the wait and this line: only an empty queue says it stopped short
                if not reader.is_alive() and q.empty():
                    raise RuntimeError("read-ahead thread stopped") from None
                continue
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            src, dst = jobs[i]
            finished = True
            if kind == "skip":
                if man:
                    man.add(dst, man.known(dst) if payload is None else payload)
            elif kind == "start":
                finished = False
                size, failed, h, tmp = payload, None, hashlib.sha256(), dst + ".part"
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    fo = open(tmp, "wb")  # noqa: SIM115
                except OSError as e:
                    failed, tmp = e, ""
            elif kind == "data":
                finished = False
                if failed is None:
                    try:
                        h.update(payload)
                        fo.write(payload)
                    except OSError as e:
                        failed = e
                        drop()
            elif kind == "end":
                if failed is None:
                    try:
                        flushed(fo)
                        fo.close()
                        fo = None
                        replace(tmp, dst)
                        written += size
                        if man:
                            man.add(dst, h.hexdigest())
                    except OSError as e:
                        failed = e
                        drop()
                tmp = ""
            else:
                failed = payload
                drop()
                tmp = ""
            if finished:
                # a full drive refuses all the files that follow
                if failed is not None and failed.errno == errno.ENOSPC:
                    raise failed
                if failed is not None:
                    errors.append(f"{os.path.basename(src)}: {failed}")
                    failed = None
                done += 1
                if progress:
                    progress(done, len(jobs), eta(written, todo, t0))
    except BaseException:
        drop()
        raise
    finally:
        stop.set()
        reader.join(timeout=5)
    return errors

# ----------------------------------------------------------
def eta(done: int, total: int, t0: float) -> str:
    dt = time.monotonic() - t0
    if done <= 0 or dt < 1:
        return ""
    rate = done / dt
    left = (total - done) / rate
    return f"{rate / 1e6:.1f} MB/s, {int(left // 60)}:{int(left % 60):02d} left"

# ----------------------------------------------------------
# jobs: (src, dst). progress(i, n, info) with the speed and time left.
# Returns the errors, one line each
def copy_all(
    jobs: list[tuple[str, str]],
    verify: bool,
    cancel: threading.Event | None = None,
    progress=None,
    man: Manifest | None = None,
    seen=None,
) -> list[str]:
    heads = bool(jobs) and has_heads(jobs[0][1])
    # a key, or a disk with moving heads that is not the one the audio is read from: one writer, one reader ahead
    if jobs and (removable(jobs[0][1]) or (heads and not same_drive(jobs[0][0], jobs[0][1]))):
        return copy_pipelined(jobs, verify, cancel, progress, man, seen)
    errors, done, written = [], 0, 0
    todo = _todo(jobs)
    # on one disk with moving heads, reading and writing at once makes the heads travel: one file at a time
    workers = 1 if heads else 4
    t0 = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(copy_one, s, d, verify, man): (s, d) for s, d in jobs}
        for f, (s, _) in futs.items():
            if cancel is not None and cancel.is_set():
                pool.shutdown(cancel_futures=True)
                raise Cancelled()
            try:
                written += f.result()
                if seen:
                    seen(done)
            except OSError as e:
                errors.append(f"{os.path.basename(s)}: {e}")
            done += 1
            if progress:
                progress(done, len(jobs), eta(written, todo, t0))
    return errors

def present(t: Track) -> bool:
    return bool(t.path) and os.path.isfile(t.path)

# ----------------------------------------------------------------
# collection.nml, rekordbox.xml and Library.xml are the names the programs give their own list: an
# export into that folder must not destroy it. The file replaced by the first export there is kept. man knows the files the last export wrote: those, left as they were, are not
def keep_original(path: str, man: Manifest | None = None):
    kept = path + ".bak"
    if os.path.isfile(path) and not os.path.lexists(kept) and not (man and man.known(path)):
        shutil.copy2(path, kept + ".tmp")
        replace(kept + ".tmp", kept)
