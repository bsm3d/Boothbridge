# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.2
# Fonction du fichier : Records paths, sizes and SHA-256 sums of every file an export writes, and verifies them by reading the drive back.

# paths, sizes, modification times and SHA-256 of every file an export writes.
# Hashes are collected during writes, and reused only for audio left in place. Verification
# reads the drive back rather than trusting those cached entries

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field

from .. import APP_NAME, VERSION
from ..brand import CHECKSUMS_FILE
from ..i18n import tr

NAME = CHECKSUMS_FILE
FORMAT = 1
BLOCK = 1 << 20
MAX_MANIFEST = 256 << 20  # 1 million files is about 150 MB of JSON

class Cancelled(Exception):
    pass

# Fix erreur = Windows refuses a file for a moment while an antivirus or the indexer
# looks at it, and one scan used to stop a whole export
LOCK_TRIES = 10
LOCK_PAUSE = 0.2

# ----------------------------------------------------------------
# true when Windows refused the file the way it does while another program holds it:
# access denied, sharing violation or lock violation. open() reports the same refusals
# with an errno and no Windows code. Elsewhere a refusal is final
def busy(error: OSError) -> bool:
    return os.name == "nt" and getattr(error, "winerror", None) in (None, 5, 32, 33)

# ------------------------------------------------------------------
# runs a file operation again when it is refused for a moment, up to about two seconds.
# hopeless() says when waiting cannot help, so a real refusal fails at once
def settle(action, cancel: threading.Event | None = None, hopeless=None):
    for attempt in range(LOCK_TRIES):
        try:
            return action()
        except PermissionError as e:
            if (
                attempt == LOCK_TRIES - 1
                or not busy(e)
                or (hopeless is not None and hopeless())
            ):
                raise
            if cancel is not None and cancel.is_set():
                raise Cancelled() from None
            time.sleep(LOCK_PAUSE)

# ----------------------------------------------------------------
# os.replace that waits out a short lock on either file. A read-only destination or a folder in
# the way will not let go, so those fail at once
def replace(src: str, dst: str, cancel: threading.Event | None = None):
    def hopeless():
        return os.path.isdir(dst) or (
            os.path.exists(dst) and not os.access(dst, os.W_OK)
        )

    settle(lambda: os.replace(src, dst), cancel, hopeless)

# --------------------------------
def sha256_file(path: str, cancel: threading.Event | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            b = f.read(BLOCK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

# ----------------------------------------------------------------
# Windows: the file read around the system cache, so the bytes come from the drive
# and not from what was just written. Sector aligned buffer, as that mode requires
def _direct_blocks(path: str):
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    k.ReadFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    # read, share all, open existing, no buffering + sequential scan
    h = k.CreateFileW(os.path.abspath(path), 0x80000000, 7, None, 3, 0x28000000, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), "cannot open uncached")
    try:
        raw = ctypes.create_string_buffer(BLOCK + 4096)
        addr = ctypes.addressof(raw)
        off = -addr % 4096
        view = memoryview(raw)[off : off + BLOCK]
        n = wintypes.DWORD()
        while True:
            if not k.ReadFile(h, addr + off, BLOCK, ctypes.byref(n), None):
                raise OSError(ctypes.get_last_error(), "read error")
            if n.value == 0:
                return
            yield view[: n.value]
    finally:
        k.CloseHandle(h)

# ----------------------------------------------------------------
# SHA-256 of what the drive holds, not of the system cache. Falls back to a normal
# read where that is not possible; a read error that happens halfway is raised
def sha256_drive(path: str, cancel: threading.Event | None = None) -> str:
    if sys.platform == "win32":
        h = hashlib.sha256()
        try:
            for b in _direct_blocks(path):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                h.update(b)
            return h.hexdigest()
        except OSError as e:
            if "uncached" not in str(e):
                raise
        return sha256_file(path, cancel)
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as f:
        if sys.platform == "darwin":
            import fcntl

            fcntl.fcntl(f.fileno(), 48, 1)  # F_NOCACHE
        elif hasattr(os, "posix_fadvise"):
            # what was just written is still in memory: let go of it, so that the drive answers
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        while b := f.read(BLOCK):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            h.update(b)
    return h.hexdigest()

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

# ----------------------------------------------------------------
# whole file or nothing, a power cut or a pulled key leaves the old one
def write_atomic(path: str, data: bytes):
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            # the data is on the disk before the name changes: a cut of the power leaves the old file, not an empty one
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        # Fix erreur = a full drive or a pulled key left a .tmp file next to what was kept
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise

# ----------------------------------------------------------------
# straight into the final name, parents created on demand. A rename costs a directory
# entry removed and another created, for a small file on FAT that is most of the work.
# Only for files an export rewrites in full anyway, a cut leaves one to write again
def write_direct(path: str, data: bytes):
    def dump():
        with open(path, "wb") as f:
            f.write(data)

    try:
        try:
            dump()
        except FileNotFoundError:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            dump()
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise

# ----------------------------------------------------------------
# A path inside the drive: no drive letter, no absolute path, no '..'
def safe_rel(rel) -> bool:
    return (
        isinstance(rel, str)
        and bool(rel)
        and ":" not in rel
        and "\\" not in rel
        and not any(part in ("", ".", "..") for part in rel.split("/"))
    )

# ----------------------------------------------------------------
# checksum of the list itself, a manifest edited or cut short is refused
def seal(files: dict) -> str:
    return sha256_bytes(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )

def same_stat(entry: dict, st: os.stat_result) -> bool:
    # FAT keeps times to 2 seconds
    return (
        entry.get("size") == st.st_size
        and abs(entry.get("mtime", 0) - int(st.st_mtime)) <= 2
    )

# reading

# ----------------------------------------------------------------
# whole manifest, {} when absent, ValueError when damaged
def read(base: str) -> dict:
    p = os.path.join(base, NAME)
    if not os.path.isfile(p):
        return {}
    if os.path.getsize(p) > MAX_MANIFEST:
        raise ValueError(f"{NAME} is damaged (too large)")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except RecursionError:
        raise ValueError(f"{NAME} is damaged") from None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or data.get("seal") != seal(files):
        raise ValueError(f"{NAME} is damaged")
    # the seal only proves the list was not cut or edited by accident: the content is still checked
    for rel, e in files.items():
        if (
            not safe_rel(rel)
            or not isinstance(e, dict)
            or type(e.get("size")) is not int
            or type(e.get("mtime", 0)) is not int
            or not isinstance(e.get("sha256"), str)
        ):
            raise ValueError(f"{NAME} is damaged (entry {rel!r})")
    return data

# ------------------------------------------------------------------
# filled by an export, saved at its end. The previous one is read and then
# removed at the start, a cancelled export must not leave an outdated list behind
class Manifest:
    def __init__(self, base: str):
        self.base = base
        self.files: dict[str, dict] = {}
        self.carried: set[str] = set()
        self.lock = threading.Lock()
        try:
            self.old = read(base).get("files", {})
        except (OSError, ValueError):
            self.old = {}
        # the list as it was, for an export that is refused before it writes anything
        self.raw = b""
        if self.old:
            try:
                with open(os.path.join(base, NAME), "rb") as f:
                    self.raw = f.read()
            except OSError:
                pass
        try:
            os.remove(os.path.join(base, NAME))
        except OSError:
            pass

    # the export stopped before it changed a file: the list of the last one is still true
    def restore(self):
        if self.raw:
            write_atomic(os.path.join(self.base, NAME), self.raw)

    def rel(self, path: str) -> str:
        return os.path.relpath(path, self.base).replace("\\", "/")

    # ----------------------------------------
    # hash of an audio file left in place, from the previous manifest when the file did
    # not change since, '' when it has to be read. Only for files this export does not
    # write: a rewritten file can keep its size and, on FAT, its time stamp
    def known(self, path: str) -> str:
        e = self.old.get(self.rel(path))
        try:
            return e["sha256"] if e and same_stat(e, os.stat(path)) else ""
        except OSError:
            return ""

    # ----------------------------------------
    # a file this export leaves as it is. The hash of the last export goes on, and the file is noted: a
    # player may have changed it since, and the check after the export must not call that damage
    def keep(self, path: str):
        sha = self.known(path)
        self.add(path, sha)
        if sha:
            self.carried.add(self.rel(path))

    # ----------------------------------------------------------------
    # sha is the hash of the bytes written. Without it the file is read, a carried over
    # entry is the caller's choice (known)
    def add(self, path: str, sha: str = ""):
        st = os.stat(path)
        sha = sha or sha256_file(path)
        with self.lock:
            self.files[self.rel(path)] = {
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "sha256": sha,
            }

    # a file listed on the way that is not there at the end of the export
    def drop(self, path: str):
        rel = self.rel(path)
        with self.lock:
            self.files.pop(rel, None)
        self.carried.discard(rel)

    def save(self) -> str:
        files = dict(sorted(self.files.items()))
        # attention -> bug = an export that wrote nothing (no file found, cancelled before the database) replaced the
        # list of the last export, still true, by an empty one
        if not files and self.raw:
            self.restore()
            return os.path.join(self.base, NAME)
        data = {
            "format": FORMAT,
            "program": f"{APP_NAME} {VERSION}",
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "algorithm": "sha256",
            "files": files,
            "seal": seal(files),
        }
        path = os.path.join(self.base, NAME)
        write_atomic(
            path, json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8")
        )
        return path

# ----------------------------------------------------------------
@dataclass
class Check:
    base: str = ""
    created: str = ""
    total: int = 0
    ok: int = 0
    size: int = 0
    damaged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    error: str = ""
    modified: list[str] = field(default_factory=list)
    category_totals: dict[str, int] = field(default_factory=dict)
    category_ok: dict[str, int] = field(default_factory=dict)

    @property
    def good(self) -> bool:
        return (
            not self.error
            and not self.damaged
            and not self.missing
            and not self.modified
        )

    def summary(self) -> str:
        if self.error:
            return self.error
        s = f"{self.ok} of {self.total} files intact ({self.size / 1e9:.2f} GB read)"
        if self.damaged:
            s += f", {len(self.damaged)} damaged"
        if self.missing:
            s += f", {len(self.missing)} missing"
        if self.modified:
            s += f", {len(self.modified)} Pioneer files modified since export (integrity unconfirmed)"
        return s

    # ----------------------------------------------------------------
    def report(self) -> str:
        if self.error:
            return self.error
        lines = []
        for category in CATEGORIES:
            total = self.category_totals.get(category, 0)
            if total:
                lines.append(
                    f"{category}: {self.category_ok.get(category, 0)} / {total} verified, checksums match."
                )
        if self.modified:
            lines.append(f"Pioneer files: {len(self.modified)} modified since export.")
            lines.append(
                "If the key was used on a CDJ, updates to its database and analysis files are normal; "
                "changed files are not checksum-validated."
            )
        if self.damaged or self.missing:
            lines.append(
                f"Problems: {len(self.damaged)} different or unreadable, {len(self.missing)} missing. "
                "See the log (Ctrl+L) for file details."
            )
        return "\n\n".join(lines) if lines else self.summary()

# ----------------------------------------------------------------
def file_category(rel: str) -> str:
    from ..sources import COLLECTION_AUDIO_EXT

    parts = rel.casefold().split("/")
    if os.path.splitext(parts[-1])[1] in COLLECTION_AUDIO_EXT:
        return "Audio"
    if parts[:2] == ["pioneer", "artwork"]:
        return "Artwork"
    if player_mutable(rel):
        return "Pioneer database / analysis"
    # the settings the players read (MYSETTING.DAT and the others), written beside the database
    if parts[0] == "pioneer" and len(parts) == 2 and parts[1] in SETTINGS_FILES:
        return "Preference files"
    return "Other files"

# the order the files are read back in, and what the message calls each kind
CATEGORIES = ("Audio", "Artwork", "Pioneer database / analysis", "Preference files", "Other files")
WORDS = {
    "Audio": "audio files",
    "Artwork": "cover pictures",
    "Pioneer database / analysis": "database and analysis files",
    "Preference files": "preference files",
    "Other files": "other files",
}
# the same words in the language of the interface, for the progress of the verification
def word(category: str) -> str:
    return {
        "Audio": tr("audio files"),
        "Artwork": tr("cover pictures"),
        "Pioneer database / analysis": tr("database and analysis files"),
        "Preference files": tr("preference files"),
        "Other files": tr("other files"),
    }[category]

SETTINGS_FILES = frozenset(n.casefold() for n in ("MYSETTING.DAT", "MYSETTING2.DAT", "DJMMYSETTING.DAT", "DEVSETTING.DAT"))

# ----------------------------------------
# only known player-written database and analysis locations
def player_mutable(rel: str) -> bool:
    parts = rel.casefold().split("/")
    return parts == ["pioneer", "rekordbox", "export.pdb"] or (
        len(parts) >= 4
        and parts[:2] == ["pioneer", "usbanlz"]
        and parts[-1] in ("anlz0000.dat", "anlz0000.ext", "anlz0000.2ex")
    )

# ----------------------------------------------------------------
# A changed file that a player may rewrite is not certified healthy: its checksum cannot establish who changed it.
# Immediate export verification stays strict, except for the files in lenient: the export left those as they were, and their hash is the one of the export before.
def verify(
    base: str,
    progress=None,
    cancel: threading.Event | None = None,
    *,
    allow_player_changes: bool = False,
    lenient: set[str] | frozenset = frozenset(),
) -> Check:
    cb = progress or (lambda pct, msg: None)
    res = Check(base=base)
    try:
        data = settle(lambda: read(base), cancel)
    except (OSError, ValueError) as e:
        res.error = f"Cannot read the checksums: {e}"
        return res
    if not data:
        res.error = f"No {NAME} in {base}, export again to create it."
        return res
    res.created = data.get("created", "")
    # the audio first, then the rest, each kind with its own count in the message
    files = dict(sorted(data["files"].items(), key=lambda kv: CATEGORIES.index(file_category(kv[0]))))
    res.total = len(files)
    todo = sum(e["size"] for e in files.values())
    per = {}
    for rel in files:
        per[file_category(rel)] = per.get(file_category(rel), 0) + 1
    seen = {}
    done, t0 = 0, time.monotonic()
    phase = getattr(progress, "phase", None)
    if phase:
        phase("verify")
    for i, (rel, e) in enumerate(files.items()):
        category = file_category(rel)
        seen[category] = seen.get(category, 0) + 1
        res.category_totals[category] = res.category_totals.get(category, 0) + 1
        p = os.path.join(base, *rel.split("/"))
        if not os.path.isfile(p):
            res.missing.append(rel)
            continue
        try:
            size = os.path.getsize(p)
            digest = settle(lambda p=p: sha256_drive(p, cancel), cancel)
            bad = size != e["size"] or digest != e["sha256"]
        except OSError:
            res.damaged.append(rel)
        else:
            if bad:
                if (allow_player_changes or rel in lenient) and player_mutable(rel):
                    res.modified.append(rel)
                else:
                    res.damaged.append(rel)
            else:
                res.ok += 1
                res.category_ok[category] = res.category_ok.get(category, 0) + 1
        done += e["size"]
        res.size = done
        dt = time.monotonic() - t0
        rate = f", {done / dt / 1e6:.0f} MB/s" if dt > 1 else ""
        cb(100 * done // max(1, todo), tr("Verifying {what} {i}/{n}{rate}", what=word(category), i=seen[category], n=per[category], rate=rate))
    return res
