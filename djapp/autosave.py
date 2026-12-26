# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Timestamped copies of the project, like Traktor's Backup folder: one at open, one before a save replaces the file, one while there are unsaved changes, and the source of the last good copy when a project file is damaged.

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

# copies kept per project, the oldest go first. Traktor names its own collection_2026y12m20d_15h04m48s.nml
KEEP = 20
# a damaged original is set aside before a good copy takes its place
KEEP_DAMAGED = 5
# a project bigger than this is not copied
MAX_COPY = 64 << 20
# copies of one project that may be asked for within one second, each takes a second of its own
SAME_SECOND = 5

STAMP = "%Yy%mm%dd_%Hh%Mm%Ss"
STAMP_RX = r"\d{4}y\d{2}m\d{2}d_\d{2}h\d{2}m\d{2}s"

# ------------------------------------------------------------
# D:\Datas\Boothbridge\Backup\Project, or the home folder when BOOTHBRIDGE_HOME is set (the tests). When the data disk is not
# there the copies go to the program's own folder (beside it in a portable copy, else its settings folder), and they are read
# from both places once the disk is back
def places() -> list[Path]:
    from . import settings
    from .brand import APP_NAME, HOME_ENV

    out = []
    if os.environ.get(HOME_ENV):
        out.append(settings.home_dir() / "Backup" / "Project")
    else:
        # a PC with no data folder (most public users) keeps the copies with its settings
        root = settings.datas_root()
        if root is not None and (not root.anchor or Path(root.anchor).exists()):
            out.append(root / APP_NAME / "Backup" / "Project")
        out.append(settings.data_dir() / "Backup" / "Project")
    return out

# the folder a copy is written to: the first one that can be made
def folder() -> Path:
    err = None
    for d in places():
        try:
            d.mkdir(parents=True, exist_ok=True)
            return d
        except OSError as e:
            err = e
            log.warning("copy folder %s not usable: %s", d, e)
    raise err or OSError("no folder for the project copies")

# the copies of one project share a key: its name and a short hash of its full path, so two projects called the same
# in two folders do not take each other's copies
def key_of(path: str) -> str:
    if not path:
        return "untitled"
    stem = re.sub(r"[^\w.-]+", "_", Path(path).stem)[:40].strip("._") or "project"
    where = os.path.normcase(os.path.abspath(path)).encode("utf-8", "surrogatepass")
    return f"{stem}-{hashlib.sha256(where).hexdigest()[:6]}"

# newest first. The stamp sorts like the time does
def files(key: str, damaged: bool = False) -> list[Path]:
    rx = re.compile(re.escape(key) + ("_damaged" if damaged else "") + "_" + STAMP_RX + r"\.json")
    seen = {}
    for d in places():
        try:
            for p in d.iterdir():
                if rx.fullmatch(p.name):
                    seen.setdefault(p.name, p)
        except OSError:
            continue
    return sorted(seen.values(), key=lambda p: p.name, reverse=True)

def inside(path: str) -> bool:
    try:
        here = Path(path).resolve().parent
        return any(here == d.resolve() for d in places())
    except OSError:
        return False

# ------------------------------------------------------------
# attention -> bug = a second copy made in the same second as another one (the file a save replaces, then the file it writes)
# found the name taken and was dropped. It takes the next second: the names still sort as the copies were made
def put(key: str, data: bytes, damaged: bool = False) -> Path | None:
    from .export.manifest import write_atomic

    try:
        where, at = folder(), time.time()
        for _ in range(SAME_SECOND):
            target = where / f"{key}{'_damaged' if damaged else ''}_{time.strftime(STAMP, time.localtime(at))}.json"
            if not target.exists():
                write_atomic(str(target), data)
                break
            if target.read_bytes() == data:
                break
            at += 1
        else:
            raise OSError(f"{SAME_SECOND} copies of {key} in one second")
        for old in files(key, damaged)[KEEP_DAMAGED if damaged else KEEP :]:
            try:
                old.unlink()
            except OSError:
                pass
        return target
    except OSError as e:
        log.warning("project copy not written: %s", e)
        return None

# a copy of the file as it stands. Not when it is not a readable project (a damaged file is no copy worth keeping) or
# when one of the copies is already the same: a save copies what it wrote, the next save finds that copy
def keep_file(path: str) -> Path | None:
    from .sources import project

    try:
        if os.path.getsize(path) > MAX_COPY:
            return None
        with open(path, "rb") as f:
            data = f.read()
        project.loads(data)
    except (OSError, ValueError):
        return None
    key = key_of(path)
    for old in files(key):
        try:
            if old.stat().st_size == len(data) and old.read_bytes() == data:
                return old
        except OSError:
            pass
    return put(key, data)

# the state in memory, as a project. last is what the previous call returned: nothing is written again for a state
# that did not change since. Returns (the file written or None, the state's fingerprint)
def snapshot(nodes, cfg: dict, path: str, last: str = "") -> tuple[Path | None, str]:
    from .sources import project

    doc = project.dump(nodes, cfg)
    body = {k: v for k, v in doc.items() if k != "saved"}
    mark = hashlib.sha256(json.dumps(body, ensure_ascii=True).encode("ascii")).hexdigest()
    if mark == last:
        return None, last
    # attention -> bug = a copy that could not be written (disk full) counted as made: it was never tried again for that state
    made = put(key_of(path), project.encode(doc))
    return made, mark if made else last

# a project file that cannot be read is kept as it is next to the copies before anything replaces it
def keep_damaged(path: str) -> Path | None:
    try:
        if os.path.getsize(path) > MAX_COPY:
            return None
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    key = key_of(path)
    for old in files(key, True):
        try:
            if old.read_bytes() == data:
                return old
        except OSError:
            pass
    return put(key, data, True)
