# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.2
# Fonction du fichier : Read-only scans of a music folder and exact-file duplicate detection by hash, with cancel support.

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from datetime import date

from .export.files import Cancelled
from .i18n import tr
from .model import Track
from .sources import added_formats, is_audio, left_out
from .sources.folder import make_track, natural


@dataclass
class LibraryScan:
    tracks: list[Track] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped: int = 0  # files of a format that is not added


@dataclass
class DuplicateScan:
    groups: list[list[str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# attention -> bug = a drop or an import that left files out because of their format said nothing: such a file
# dropped alone looked like a drop that did not work
def left_out_note(n: int) -> str:
    if not n:
        return ""
    return tr("{n} file(s) left out: only {formats} are added.", n=n, formats=added_formats())


# a track that comes into the collection here gets today as its date added, unless the collection already holds it.
# attention -> bug = music added here had no date: the rule "Added, in the last N days" never found it, and a key
# showed a new date at every export
def stamp(tracks: list[Track], held: list[Track] = ()) -> None:
    ids = {id(t) for t in held}
    files = {os.path.normcase(os.path.abspath(t.path)) for t in held if t.path}
    today = date.today().isoformat()
    for t in tracks:
        if t.added or id(t) in ids or (t.path and os.path.normcase(os.path.abspath(t.path)) in files):
            continue
        t.added = today


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


# symlinks and Windows junctions. islink() is False for a junction and os.walk enters it
def is_link(path):
    if os.path.islink(path):
        return True
    junction = getattr(os.path, "isjunction", None)
    if junction is not None:
        return junction(path)
    try:
        # Python before 3.12 has no isjunction; a junction is a mount-point reparse point
        return os.lstat(path).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except (AttributeError, OSError):
        return False


# --------------------------------------------------------------
# recursively read tags off the GUI thread; never follow symlinks or junctions
def scan(root: str, progress=None, cancel=None) -> LibraryScan:
    check_cancel(cancel)
    if not root or not os.path.isdir(root):
        raise FileNotFoundError(
            f"Music library folder is unavailable: {root or '(not configured)'}"
        )
    result = LibraryScan()

    def failed(error):
        result.errors.append(str(error))

    for folder, dirs, files in os.walk(
        os.path.abspath(root), onerror=failed, followlinks=False
    ):
        check_cancel(cancel)
        dirs[:] = sorted(
            (d for d in dirs if not is_link(os.path.join(folder, d))), key=natural
        )
        for name in sorted(files, key=natural):
            check_cancel(cancel)
            path = os.path.join(folder, name)
            if not is_audio(name) or is_link(path):
                result.skipped += left_out(name)
                continue
            try:
                with open(path, "rb"):
                    pass
                result.tracks.append(make_track(path))
            except OSError as error:
                result.errors.append(f"{path}: {error}")
            if progress and len(result.tracks) % 25 == 0:
                progress(0, tr("Reading music library: {n} tracks...", n=len(result.tracks)))
    check_cancel(cancel)
    if progress:
        progress(100, tr("{n} tracks", n=len(result.tracks)))
    return result


# ----------------------------------------------------------
# Equal size and SHA-256 identify exact file copies, not different encodings. Empty files, hardlinks and aliases of one file are not copies of each other.
# A dropped or picked file is one track, a folder is scanned like the music folder, anything else is left out. A track is listed once whatever its path spelling.
def collect(paths: list[str], progress=None, cancel=None) -> LibraryScan:
    result = LibraryScan()
    seen = set()
    for path in paths:
        check_cancel(cancel)
        path = os.path.abspath(path)
        found: list[Track] = []
        if os.path.isdir(path):
            try:
                scanned = scan(path, progress, cancel)
            except FileNotFoundError as error:
                result.errors.append(str(error))
                continue
            result.errors += scanned.errors
            result.skipped += scanned.skipped
            found = scanned.tracks
        elif os.path.isfile(path) and is_audio(os.path.basename(path)) and not is_link(path):
            try:
                with open(path, "rb"):
                    pass
                found = [make_track(path)]
            except OSError as error:
                result.errors.append(f"{path}: {error}")
        elif os.path.isfile(path):
            result.skipped += left_out(os.path.basename(path))
        for track in found:
            key = os.path.normcase(os.path.normpath(track.path))
            if key not in seen:
                seen.add(key)
                result.tracks.append(track)
    return result


def duplicates(paths: list[str], progress=None, cancel=None) -> DuplicateScan:
    result = DuplicateScan()
    sizes: dict[int, list[str]] = {}
    seen = set()
    files = set()
    for path in paths:
        check_cancel(cancel)
        identity = os.path.normcase(os.path.abspath(path))
        if identity in seen:
            continue
        seen.add(identity)
        try:
            info = os.stat(path)
            if info.st_size == 0:
                continue
            # Same device and inode is one physical file; some filesystems report 0 for both
            ident = (info.st_dev, info.st_ino)
            if all(ident):
                if ident in files:
                    continue
                files.add(ident)
            sizes.setdefault(info.st_size, []).append(path)
        except OSError as error:
            result.errors.append(f"{path}: {error}")
    candidates = [path for group in sizes.values() if len(group) > 1 for path in group]
    hashes: dict[tuple[int, str], list[str]] = {}
    for index, path in enumerate(candidates):
        check_cancel(cancel)
        if progress:
            progress(
                100 * index // max(1, len(candidates)),
                tr("Checking duplicates: {i}/{n}", i=index + 1, n=len(candidates)),
            )
        try:
            before = os.stat(path)
            digest = hashlib.sha256()
            with open(path, "rb") as audio:
                while chunk := audio.read(1 << 20):
                    check_cancel(cancel)
                    digest.update(chunk)
            after = os.stat(path)
            if (before.st_size, before.st_mtime_ns) != (
                after.st_size,
                after.st_mtime_ns,
            ):
                raise OSError(
                    "File changed while checking duplicates; refresh and scan again"
                )
            hashes.setdefault((before.st_size, digest.hexdigest()), []).append(path)
        except OSError as error:
            result.errors.append(f"{path}: {error}")
    check_cancel(cancel)
    result.groups = [group for group in hashes.values() if len(group) > 1]
    if progress:
        progress(100, tr("{n} exact duplicate groups", n=len(result.groups)))
    return result
