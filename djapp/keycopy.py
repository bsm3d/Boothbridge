# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Duplicates a USB key onto another one, file by file, and reads the copy back to compare it.

import contextlib
import logging
import os
import shutil
import sys
from dataclasses import dataclass, field

from . import drives
from .export import files, manifest
from .export.cdj import keymerge
from .export.manifest import Cancelled
from .i18n import tr
from .sources import COLLECTION_AUDIO_EXT

log = logging.getLogger(__name__)

# what the systems write for themselves on a key, of no use on the copy: folders at its root, and files anywhere
SYSTEM = frozenset((
    "system volume information", "$recycle.bin", "recycler", "found.000", ".trashes", ".spotlight-v100",
    ".fseventsd", ".temporaryitems", ".documentrevisions-v100", "lost+found",
))
JUNK = frozenset((".ds_store", "thumbs.db", "desktop.ini"))
# where the players and Boothbridge keep what belongs to a key: the only places an exact copy deletes from
KEY_FOLDERS = ("contents", "pioneer")
DATABASE = "pioneer/rekordbox/export.pdb"
# the databases of rekordbox that Boothbridge does not write. Recent players read them first
OTHERS = ("pioneer/rekordbox/exportlibrary.db", "pioneer/rekordbox/exportext.pdb")
FAT_LIMIT = (4 << 30) - 1

READABLE = ("FAT", "FAT32", "HFS+")

# a key that is plugged in, as the window lists it
@dataclass
class Key:
    path: str
    title: str
    used: int
    free: int
    playlists: int = -1  # -1 without a database that can be read
    system: str = ""  # file system and partition table, as drives.py names them
    style: str = ""

    # why some players would refuse this key, "" when nothing says so. The manuals of the CDJ-2000NXS2 and of the XDJ-700
    # name FAT, FAT32 and HFS+, only later players add exFAT. GPT is not in the manuals, owners report keys refused for it
    @property
    def trouble(self) -> str:
        if self.system == "exFAT":
            return tr("exFAT: only some recent players read it, not the CDJ-2000NXS2 nor the XDJ-700. FAT32 is the safe choice.")
        if self.system and self.system not in READABLE:
            return tr("{system}: the players do not read it. Format this key as FAT32.", system=self.system)
        if self.style in ("GPT", "APM"):
            return tr("{style} partition table: some players do not read it. MBR is the safe choice.", style=self.style)
        return ""

# where each file of the copy stands, what the grid of the window draws
WAITING, SAME, WRITTEN, VERIFIED, FAILED = range(5)

@dataclass
class Plan:
    src: str
    dst: str
    files: dict[str, int] = field(default_factory=dict)  # path in the key -> size
    todo: list[str] = field(default_factory=list)  # to write, the databases last
    extra: list[str] = field(default_factory=list)  # in the key folders of the copy, not on the source
    others: list[str] = field(default_factory=list)  # databases of rekordbox that stay on the copy, not on the source
    need: int = 0  # free bytes the copy takes at its fullest
    free: int = 0
    freed: int = 0  # bytes the extra files hold
    replaces: bool = False  # the copy holds other playlists
    # filled by the copy while the window looks at them: the files read on the source, the state of each on the copy
    read: set[str] = field(default_factory=set)
    state: dict[str, int] = field(default_factory=dict)

    @property
    def size(self) -> int:
        return sum(self.files.values())

    # no room for both: the old files go before the new ones are written
    @property
    def tight(self) -> bool:
        return bool(self.extra) and self.need > self.free

    # the source has playlists and the copy has none (yet)
    @property
    def bare(self) -> bool:
        return any(r.lower() == DATABASE for r in self.files) and not os.path.isfile(at(self.dst, DATABASE))

@dataclass
class Result:
    total: int = 0
    copied: int = 0
    same: int = 0  # already on the copy
    size: int = 0  # bytes written
    deleted: int = 0
    verified: int = 0
    damaged: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    kept: int = 0  # old files an exact copy left in place, because something went wrong before
    worn: list[str] = field(default_factory=list)  # no longer on the source what Boothbridge wrote there

    @property
    def good(self) -> bool:
        return not self.errors and not self.damaged

# --------------------------------------------------------------
# the volumes of the removable drives. One with no file system that can be read is left out
def keys(progress=None, cancel=None) -> list[Key]:
    found = []
    for d in drives.list_drives():
        named = d.volumes if len(d.volumes) == len(d.mounts) else [d.name] * len(d.mounts)
        for path, name in zip(d.mounts, named, strict=True):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                room = shutil.disk_usage(path)
                summary = keymerge.key_summary(path, cancel)
            except OSError as e:
                log.warning("%s left out: %s", path, e)
                continue
            count = summary.playlists if summary is not None and summary.readable else -1
            found.append(Key(path, f"{path}  {name}", room.used, room.free, count, d.systems.get(path, ""), d.style))
    return found

# --------------------------------------------------------------
# attention -> bug = the folders of the system were left out at any depth: the songs of an artist named Recycler were not
# on the copy, and the copy was said to be good
def ours(name: str, rel: str, folder: bool) -> bool:
    low = name.lower()
    if folder:
        return bool(rel) or low not in SYSTEM
    return low not in JUNK and not low.startswith("._") and not low.endswith(".part")

# --------------------------------------------------------------
# every file of a key as path -> size. A folder that cannot be read is an error: a copy without it would look complete
def scan(root: str, cancel=None) -> dict[str, int]:
    found = {}

    def walk(folder: str, rel: str):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        with os.scandir(folder) as entries:
            for e in sorted(entries, key=lambda e: e.name.lower()):
                if e.is_symlink() or e.is_junction() or not ours(e.name, rel, e.is_dir()):
                    continue
                if e.is_dir():
                    walk(e.path, f"{rel}{e.name}/")
                else:
                    found[rel + e.name] = e.stat().st_size

    walk(root, "")
    return found

def at(root: str, rel: str) -> str:
    return os.path.join(root, *rel.split("/"))

def audio(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in COLLECTION_AUDIO_EXT

# --------------------------------------------------------------
# audio first, the databases next to last and the checksums at the end: a copy that is cut has no database naming files
# that are not there
def rank(rel: str) -> int:
    low = rel.lower()
    if low == manifest.NAME.lower():
        return 3
    if low.endswith((".pdb", ".db")):
        return 2
    return 0 if audio(rel) else 1

# --------------------------------------------------------------
# already on the copy: an audio file by its size, its date and its two ends, the rest by its whole content, read from the
# key itself. A cue moved in an analysis file changes neither its size nor its ends
def same(src: str, dst: str) -> bool:
    try:
        a, b = os.stat(src), os.stat(dst)
        if a.st_size != b.st_size:
            return False
        if audio(src):
            # FAT keeps times to 2 seconds
            return abs(a.st_mtime - b.st_mtime) <= 2 and files.ends_match(src, dst, a.st_size)
        return manifest.sha256_file(src) == manifest.sha256_drive(dst)
    except OSError:
        return False

# --------------------------------------------------------------
# (file system, bytes of a cluster): a small file takes a whole cluster, and a key holds thousands of them
def volume(path: str) -> tuple[str, int]:
    if sys.platform != "win32":
        return "", os.statvfs(path).f_frsize
    import ctypes
    from ctypes import wintypes

    k = ctypes.windll.kernel32
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    name = ctypes.create_unicode_buffer(32)
    if not k.GetVolumeInformationW(root, None, 0, None, None, None, name, 32):
        return "", 4096
    n = [wintypes.DWORD() for _ in range(4)]
    if not k.GetDiskFreeSpaceW(root, *(ctypes.byref(x) for x in n)):
        return name.value, 4096
    return name.value, (n[0].value * n[1].value) or 4096

# --------------------------------------------------------------
# what the copy would do, nothing written. Raises ValueError when it cannot be done
def plan(src: str, dst: str, exact: bool = False, progress=None, cancel=None) -> Plan:
    cb = progress or (lambda pct, msg: None)
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    for folder in (src, dst):
        if not os.path.isdir(folder):
            raise ValueError(tr("{path} is not there. Plug the key in.", path=folder))
    a, b = (os.path.normcase(os.path.realpath(p)).rstrip("\\/") + os.sep for p in (src, dst))
    if a.startswith(b) or b.startswith(a):
        raise ValueError(tr("The key and its copy are the same place."))
    cb(0, tr("Reading the key"))
    p = Plan(src, dst)
    # the saved database is the past of the source, the copy keeps its own
    p.files = {r: n for r, n in scan(src, cancel).items() if not r.lower().startswith(DATABASE + ".bak")}
    # the order everything is done in, read back too: the grids fill from one end to the other
    p.files = dict(sorted(p.files.items(), key=lambda e: rank(e[0])))
    if not p.files:
        raise ValueError(tr("There is nothing to copy on {path}.", path=src))
    there = {r.lower(): (r, n) for r, n in scan(dst, cancel).items()}
    system, cluster = volume(dst)
    if system.upper().startswith("FAT"):
        big = next((r for r, n in p.files.items() if n > FAT_LIMIT), "")
        if big:
            raise ValueError(tr("{name} is over 4 GB, a FAT32 key cannot hold it.", name=big))

    def taken(n: int) -> int:
        return -(-n // cluster) * cluster

    # what the copy takes before its first file: the folders, one cluster or more each, and the old database saved aside
    held = {r.rpartition("/")[0] for r in there}
    names: dict[str, set[str]] = {}
    for rel in p.files:
        folder, _, name = rel.lower().rpartition("/")
        while folder and folder not in held:
            names.setdefault(folder, set()).add(name)
            folder, _, name = folder.rpartition("/")
    folders = sum(taken(64 + sum(32 * (1 + -(-len(n) // 13)) for n in inside)) for inside in names.values())
    saved = 0
    total = p.need = folders
    for i, (rel, size) in enumerate(p.files.items()):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if i % 50 == 0:
            cb(100 * i // len(p.files), tr("Comparing {i}/{n}", i=i, n=len(p.files)))
        old = there.get(rel.lower())
        if old is not None and old[1] == size and same(at(src, rel), at(dst, rel)):
            continue
        p.todo.append(rel)
        # the new file is written beside the old one, which goes after
        p.need = max(p.need, total + taken(size))
        total += taken(size) - (taken(old[1]) if old else 0)
        if old and rel.lower() == DATABASE:
            saved = taken(old[1])
    p.need += saved
    p.replaces = DATABASE in there and any(r.lower() == DATABASE for r in p.todo)
    if exact:
        wanted = {r.lower() for r in p.files}
        p.extra = [
            r for low, (r, _) in there.items()
            if low not in wanted and low.split("/")[0] in KEY_FOLDERS and not low.startswith(DATABASE + ".bak")
        ]
        p.freed = sum(taken(there[r.lower()][1]) for r in p.extra)
    here = {r.lower() for r in (*p.files, *p.extra)}
    p.others = [there[r][0] for r in OTHERS if r in there and r not in here]
    p.free = shutil.disk_usage(dst).free
    # when the old files go first, their database is not saved: it would name files that are gone
    if p.need > p.free and (not p.extra or p.need - saved > p.free + p.freed):
        raise files.NoRoom(tr(
            "Not enough room on {path}: the copy needs {need} and it has {free}.",
            path=dst, need=files.megabytes(p.need - (saved if p.extra else 0)), free=files.megabytes(p.free + p.freed),
        ))
    return p

# --------------------------------------------------------------
# stands for the checksum list in the copy: it keeps the hash of what was written, and gives the copy the date of the
# source, which the checksum list of the key and the next duplication compare
class Written:
    def __init__(self, p: Plan):
        self.src = {at(p.dst, r): at(p.src, r) for r in p.files}
        self.sha: dict[str, str] = {}

    def add(self, path: str, sha: str = ""):
        self.sha[path] = sha
        try:
            when = os.stat(self.src[path]).st_mtime
            os.utime(path, (when, when))
        except OSError as e:
            log.warning("date of %s not set: %s", path, e)

    def known(self, path: str) -> str:
        return ""

# --------------------------------------------------------------
def delete_extra(p: Plan, res: Result):
    for rel in p.extra:
        path = at(p.dst, rel)
        try:
            os.remove(path)
            res.deleted += 1
        except OSError as e:
            res.errors.append(f"{rel}: {e}")
            continue
        # the folders it leaves empty go, up to Contents or PIONEER
        folder = os.path.dirname(rel)
        while "/" in folder:
            try:
                os.rmdir(at(p.dst, folder))
            except OSError:
                break
            folder = os.path.dirname(folder)

# --------------------------------------------------------------
# a key pulled out in the middle: one clear reason instead of one error per file left
def plugged(p: Plan):
    for root in (p.src, p.dst):
        if not os.path.isdir(root):
            raise OSError(tr("{path} was unplugged, the copy is not complete.", path=root))

# --------------------------------------------------------------
# runs a plan. Files of the copy that are not on the source stay, unless the plan was made exact
def run(p: Plan, verify: bool = True, progress=None, cancel=None) -> Result:
    cb = progress or (lambda pct, msg: None)
    phase = getattr(progress, "phase", None)
    res = Result(total=len(p.files), same=len(p.files) - len(p.todo))
    plugged(p)
    todo = set(p.todo)
    p.state = {rel: WAITING if rel in todo else SAME for rel in p.files}
    p.read = {rel for rel in p.files if rel not in todo}
    database = at(p.dst, DATABASE)
    # the checksums of what the copy held are no longer true
    if (p.todo or manifest.NAME not in p.files) and os.path.isfile(at(p.dst, manifest.NAME)):
        os.remove(at(p.dst, manifest.NAME))
        if manifest.NAME in p.files and manifest.NAME not in p.todo:
            p.todo.append(manifest.NAME)
            res.same -= 1
    first = p.tight
    if not first and DATABASE in (r.lower() for r in p.todo):
        keymerge.backup(database)
    # no room for both: the old files go first, with their database, so that it never names a file that is gone
    if first:
        if os.path.isfile(database):
            os.remove(database)
            # attention -> bug = a source without a database: the old one was deleted a second time with the others, and a
            # copy that was right was said to be wrong
            old = [r for r in p.extra if r.lower() == DATABASE]
            if old:
                p.extra = [r for r in p.extra if r not in old]
                res.deleted += 1
            elif DATABASE not in (r.lower() for r in p.todo):
                p.todo = sorted([*p.todo, *(r for r in p.files if r.lower() == DATABASE)], key=rank)
                res.same -= 1
        delete_extra(p, res)

    out = Written(p)
    total = max(1, sum(p.files[r] for r in p.todo))
    done = 0
    # the databases wait for the rest to be there
    for last in (False, True):
        if last:
            settled(p)
        part = [r for r in p.todo if (rank(r) >= 2) == last]
        ends, n = [], done
        for r in part:
            n += p.files[r]
            ends.append(n)

        def copied(i, count, info="", ends=ends, part=part):
            rel = part[i - 1]
            p.state[rel] = WRITTEN if at(p.dst, rel) in out.sha else FAILED
            cb(100 * ends[i - 1] // total, tr("Copying {i}/{n} {info}", i=i, n=count, info=info).strip())

        # compared whole when the size is the same: an analysis file can differ in the middle only
        failed = files.copy_all(
            [(at(p.src, r), at(p.dst, r)) for r in part], True, cancel, copied, out,
            lambda i, part=part: p.read.add(part[i]),
        )
        plugged(p)
        res.errors += failed
        done = n
    res.copied = len(out.sha)
    res.size = sum(p.files[r] for r in p.todo if at(p.dst, r) in out.sha)
    settled(p)
    if verify:
        if phase:
            phase("verify")
        check(p, out, res, cb, cancel)
    # attention -> bug = they went even when the copy had failed: the old database was still there, without its files
    if p.extra and not first:
        if res.good:
            delete_extra(p, res)
            settled(p)
        else:
            res.kept = len(p.extra)
    log.info("key %s duplicated to %s: %s", p.src, p.dst, res)
    return res

# what was written is on the key, names of the files included, before the database that counts on it and before the end
def settled(p: Plan):
    if files.removable(p.dst) and not drives.flush(p.dst):
        log.info("%s: the system does not flush the whole drive for this user, eject it", p.dst)

# --------------------------------------------------------------
# the list of checksums the source carries, for what neither a player nor another program changed since: a source that is
# damaged gives a copy that is identical, and just as bad
def listed(p: Plan) -> dict[str, str]:
    try:
        known = manifest.read(p.src).get("files", {})
    except (OSError, ValueError):
        return {}
    found = {}
    for rel in p.files:
        e = known.get(rel)
        if e and not manifest.player_mutable(rel):
            with contextlib.suppress(OSError):
                if manifest.same_stat(e, os.stat(at(p.src, rel))):
                    found[rel] = e["sha256"]
    return found

# --------------------------------------------------------------
# the copy read back from the drive itself, against what was written or, for a file that was already there, the source
def check(p: Plan, out: Written, res: Result, cb, cancel):
    total, done = max(1, p.size), 0
    todo = set(p.todo)
    known = listed(p)
    for i, (rel, size) in enumerate(p.files.items(), 1):
        path = at(p.dst, rel)
        # one that failed is in the errors already
        if rel not in todo or path in out.sha:
            try:
                sha = out.sha.get(path) or manifest.sha256_file(at(p.src, rel), cancel)
                if known.get(rel, sha) != sha:
                    res.worn.append(rel)
                if manifest.sha256_drive(path, cancel) == sha:
                    res.verified += 1
                    p.state[rel] = VERIFIED
                else:
                    res.damaged.append(rel)
                    p.state[rel] = FAILED
                    # attention -> bug = with the size, the date and the ends of the source, a bad file was taken for good
                    # by each copy that followed. Another date has it written again
                    with contextlib.suppress(OSError):
                        when = os.stat(at(p.src, rel)).st_mtime - 86400
                        os.utime(path, (when, when))
            except OSError as e:
                plugged(p)
                res.damaged.append(rel)
                p.state[rel] = FAILED
                log.warning("%s: %s", rel, e)
        done += size
        cb(100 * done // total, tr("Verifying {i}/{n}", i=i, n=len(p.files)))

# --------------------------------------------------------------
def duplicate(src: str, dst: str, exact: bool = False, verify: bool = True, progress=None, cancel=None) -> Result:
    return run(plan(src, dst, exact, progress, cancel), verify, progress, cancel)
