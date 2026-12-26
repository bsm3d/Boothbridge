# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Reads and writes the Boothbridge project file (JSON) that keeps playlists, track metadata, cues and export settings.

# ordered playlist trees, track metadata, cues, grids and export settings.
# Tracks are stored once and referenced by number to preserve shared edits on reload

from __future__ import annotations

import json
import os
import re
import time
import zlib
from dataclasses import fields
from pathlib import Path

from ..model import Cue, Node, Track
from . import Progress, check_size, index_folder, relocate, sane, settle
from ..i18n import tr

FORMAT = "boothbridge-project"
VERSION = 1
MAX_DEPTH = 32
# what a playlist or a folder holds in the file, for this program
NODE_KEYS = frozenset(("kind", "name", "uuid", "query", "children", "tracks"))

# the settings a project carries: where things are and how to export them
SETTING_KEYS = (
    "source_path",
    "music_root",
    "output_path",
    "export_format",
    "copy_music",
    "verify_copy",
    "key_format",
    "waveform_color",
    "crossfade",
)
PATH_KEYS = ("source_path", "music_root", "output_path")

TRACK_FIELDS = [f.name for f in fields(Track) if f.name != "cues"]
CUE_FIELDS = [f.name for f in fields(Cue)]
OPTIONAL = {"key": int, "grid": float, "energy": float}

# a project file that cannot be used as it is: a copy can take its place. A file saved by a newer program is a plain
# ValueError, it is not damaged
class Damaged(ValueError):
    pass

def sniff(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return FORMAT.encode() in f.read(2048)
    except OSError:
        return False

# a file that no longer says what it is, but a copy of it is kept: it was a project, and it is repaired when it opens
def has_copy(path: str) -> bool:
    from .. import autosave

    return os.path.isfile(path + ".tmp") or bool(autosave.files(autosave.key_of(path)))

# ------------------------------------------------------------------------
def dump(nodes: list[Node], cfg: dict) -> dict:
    ids: dict[int, int] = {}
    tracks: list[dict] = []

    def track_id(t: Track) -> int:
        k = id(t)
        if k not in ids:
            ids[k] = len(tracks)
            d = {n: getattr(t, n) for n in TRACK_FIELDS}
            if not t.counted_by:
                del d["counted_by"]  # rare: without it, older programs open the project without a word
            d["cues"] = [{n: getattr(c, n) for n in CUE_FIELDS} for c in t.cues]
            tracks.append(d)
        return ids[k]

    def node(n: Node) -> dict:
        d = {"kind": n.kind, "name": n.name, "uuid": n.uuid}
        if n.query:
            d["query"] = n.query
        if n.is_folder:
            d["children"] = [node(c) for c in n.children]
        else:
            d["tracks"] = [track_id(t) for t in n.tracks]
        return d

    tree = [node(n) for n in nodes]
    return {
        "format": FORMAT,
        "version": VERSION,
        "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "settings": {k: cfg[k] for k in SETTING_KEYS if k in cfg},
        "tracks": tracks,
        "tree": tree,
    }

# the bytes of a project. Half a surrogate pair, from a file name Windows allows, does not fit in UTF-8: escaped, it
# comes back as it was
def encode(doc: dict) -> bytes:
    try:
        return json.dumps(doc, indent=1, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(doc, indent=1, ensure_ascii=True).encode("ascii")

# what a project holds that a lost file cannot give back: tracks, playlists and folders, cues, places in playlists
def counts(doc: dict) -> tuple[int, int, int, int]:
    nodes = places = 0
    todo = list(doc.get("tree") or [])
    while todo:
        n = todo.pop()
        nodes += 1
        places += len(n.get("tracks") or [])
        todo.extend(n.get("children") or [])
    cues = sum(len(t.get("cues") or []) for t in doc.get("tracks") or [])
    return len(doc.get("tracks") or []), nodes, cues, places

# The file is read back before it replaces anything: a project that would not come back whole is not written. The one
# it replaces is kept first as a copy (a Backup folder like Traktor's), the swap is atomic, and the data is on the disk
# before the name changes
def save(path: str, nodes: list[Node], cfg: dict):
    from .. import autosave
    from ..export.manifest import write_atomic

    doc = dump(nodes, cfg)
    data = encode(doc)
    try:
        back = loads(data)
    except ValueError as e:
        raise OSError(f"The project would not read back ({e}), nothing was written") from e
    if counts(back) != counts(doc):
        raise OSError("The project would not read back whole, nothing was written")
    autosave.keep_file(path)
    try:
        with open(path, "rb") as f:
            previous = f.read()
    except OSError:
        previous = b""
    for attempt in (1, 2):
        write_atomic(path, data)
        if written_ok(path, data):
            # attention -> bug = only the file a save replaced was copied: when the saved file was damaged later, the
            # newest copy held the project as it was before the session and the work of the session was lost
            autosave.put(autosave.key_of(path), data)
            return
    # the file on the disk is not what was sent: the previous version goes back, and the user is told
    if previous:
        try:
            write_atomic(path, previous)
        except OSError:
            pass
    raise OSError("The project file does not match what was written (checksum), the previous version was kept")

# the file is read again from the disk and its CRC32 compared with the bytes that were sent: a full disk, a failing drive or a
# share that cut the write shows here, not at the next open
def written_ok(path: str, data: bytes) -> bool:
    try:
        with open(path, "rb") as f:
            back = f.read()
    except OSError:
        return False
    return len(back) == len(data) and zlib.crc32(back) == zlib.crc32(data)

# load
# --------------------------------------------------------------
def _coerce(value, default):
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        try:
            number = type(default)(value)
        except (OverflowError, ValueError):
            return default
        return default if isinstance(number, float) and not sane(number) else number
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    return default

# A list from the file, empty when missing. Anything else is a damaged project
def _list(value, what: str) -> list:
    if isinstance(value, list):
        return value
    if value is not None:
        raise ValueError(f"{what} must be a list")
    return []

# ------------------------------------------------------------
def _track(d: dict) -> Track:
    t = Track()
    for n in TRACK_FIELDS:
        if n not in d:
            continue
        v = d[n]
        if n in OPTIONAL:
            ok = (
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and (not isinstance(v, float) or sane(v))
            )
            if n == "energy":
                ok = ok and 1 <= v <= 10
            if n == "key":
                ok = ok and 0 <= v <= 23
            try:
                setattr(t, n, OPTIONAL[n](v) if ok else None)
            except OverflowError:
                setattr(t, n, None)
        else:
            setattr(t, n, _coerce(v, getattr(t, n)))
    for c in _list(d.get("cues"), "the cues of a track"):
        if not isinstance(c, dict):
            continue
        cue = Cue()
        for n in CUE_FIELDS:
            if n in c:
                setattr(cue, n, _coerce(c[n], getattr(cue, n)))
        t.cues.append(cue)
    return t

# ------------------------------------------------------------------
# The document in the bytes of a file. Lenient on what a crash or a sync tool leaves: a byte order mark, zeros or blanks
# around the document, text after it, bytes that are not UTF-8 (they become a replacement character in a name)
def loads(raw: bytes) -> dict:
    text = raw.decode("utf-8-sig", errors="replace").strip("\x00 \t\r\n")
    try:
        doc, _ = json.JSONDecoder().raw_decode(text)
    except (ValueError, RecursionError) as e:
        raise Damaged(f"it is not valid JSON: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise Damaged("it is not a Boothbridge project")
    version = doc.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise Damaged("its version is missing")
    if version > VERSION:
        raise ValueError("this project was saved by a newer Boothbridge")
    return doc

# ------------------------------------------------------------------
# What a cut-short file still holds. The reader goes through the text and keeps every value that is whole, and the part of
# the one that was open when the file stopped (an array of tracks cut after its 40th). A number at the very end is not
# trusted (12 may have been 123), a string cut in the middle is dropped
_DEC = json.JSONDecoder()

def _gap(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i

# an element of a list that is worth keeping when it is cut: a track with its path, a playlist or folder with its name
def _worth(v) -> bool:
    return isinstance(v, dict) and ("path" in v or ("kind" in v and "name" in v))

def _part(text: str, i: int, depth: int = 0):
    try:
        v, end = _DEC.raw_decode(text, i)
        if isinstance(v, (int, float)) and _gap(text, end) >= len(text):
            return None, end
        return v, end
    except (ValueError, RecursionError):
        pass
    c = text[i : i + 1]
    if depth > 40 or c not in ("[", "{"):
        return None, len(text)
    i += 1
    if c == "[":
        out: list = []
        while True:
            i = _gap(text, i)
            if i >= len(text) or text[i] == "]":
                break
            v, i = _part(text, i, depth + 1)
            if v is None:
                break
            if _worth(v) or not isinstance(v, (dict, list)) or _whole(text, i):
                out.append(v)
            i = _gap(text, i)
            if i < len(text) and text[i] == ",":
                i += 1
            else:
                break
        return out, len(text)
    out2: dict = {}
    while True:
        i = _gap(text, i)
        if i >= len(text) or text[i] != '"':
            break
        try:
            key, i = _DEC.raw_decode(text, i)
        except (ValueError, RecursionError):
            break
        i = _gap(text, i)
        if i >= len(text) or text[i] != ":":
            break
        i = _gap(text, i + 1)
        if i >= len(text):
            break
        v, i = _part(text, i, depth + 1)
        if v is not None:
            out2[key] = v
        i = _gap(text, i)
        if i < len(text) and text[i] == ",":
            i += 1
        else:
            break
    return out2, len(text)

# True when the value that ended at i was followed by something: it was whole
def _whole(text: str, i: int) -> bool:
    return _gap(text, i) < len(text)

# the document of a file that stops short, with every track and playlist that can still be read. Tracks no playlist
# claims any more (the end of the tree is gone) are put in a playlist of their own, so nothing readable is lost
def salvage(raw: bytes) -> dict:
    text = raw.decode("utf-8-sig", errors="replace").strip("\x00 \t\r\n")
    if not text.startswith("{"):
        raise Damaged("it is not valid JSON")
    # a file that parses whole is not cut short: what is wrong with it is said as it is, not patched over
    try:
        _DEC.raw_decode(text)
    except (ValueError, RecursionError):
        pass
    else:
        raise Damaged("it is not cut short")
    doc, _ = _part(text, 0)
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise Damaged("it is not a Boothbridge project")
    version = doc.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise Damaged("its version is missing")
    if version > VERSION:
        raise ValueError("this project was saved by a newer Boothbridge")
    tracks = [t for t in doc.get("tracks") or [] if isinstance(t, dict)] if isinstance(doc.get("tracks"), list) else []
    tree = doc.get("tree") if isinstance(doc.get("tree"), list) else []
    if not tracks and not tree:
        raise Damaged("nothing in it can be read")
    doc["tracks"], doc["tree"] = tracks, tree
    used: set = set()
    todo = [n for n in tree if isinstance(n, dict)]
    while todo:
        n = todo.pop()
        ids = n.get("tracks")
        for i in ids if isinstance(ids, list) else []:
            if isinstance(i, int) and not isinstance(i, bool):
                used.add(i)
        kids = n.get("children")
        todo.extend(c for c in (kids if isinstance(kids, list) else []) if isinstance(c, dict))
    lost = [i for i in range(len(tracks)) if i not in used]
    if lost:
        tree.append({"kind": "playlist", "name": "Recovered tracks", "tracks": lost})
    return doc

# the tree and the saved settings. Files that moved are looked up in music_root, or in
# the music folder of the project. file is what is read, home the project the paths are relative to
def build(
    doc: dict, home: str, music_root: str
) -> tuple[list[Node], dict]:
    raw = doc.get("settings") if isinstance(doc.get("settings"), dict) else {}
    cfg = {
        k: raw[k]
        for k in SETTING_KEYS
        if k in raw
        and isinstance(raw[k], (str, int, float, bool))
        and (not isinstance(raw[k], float) or sane(raw[k]))
    }
    for name in PATH_KEYS:
        if not isinstance(cfg.get(name, ""), str):
            del cfg[name]
    try:
        tracks = [
            _track(d) for d in _list(doc.get("tracks"), "tracks") if isinstance(d, dict)
        ]
    except ValueError as e:
        raise Damaged(str(e)) from e

    base = os.path.dirname(os.path.abspath(home))
    for t in tracks:
        if t.path and not os.path.isabs(t.path):
            t.path = os.path.normpath(os.path.join(base, t.path))
    for name in PATH_KEYS:
        if cfg.get(name) and not os.path.isabs(cfg[name]):
            cfg[name] = os.path.normpath(os.path.join(base, cfg[name]))
    root = music_root or str(cfg.get("music_root") or "")
    if (
        root
        and os.path.isdir(root)
        and any(t.path and not os.path.exists(t.path) for t in tracks)
    ):
        found = index_folder(root)
        for t in tracks:
            lost = t.path
            t.path = relocate(t.path, found)
            if t.path != lost:
                settle(t)
    for t in tracks:
        # the drive came back since the project was saved
        if t.counted_by:
            settle(t)

    # attention -> bug = a project saved by another edition of the program was opened without a word, and the next
    # save here dropped what this one does not read. The names of what is not read go back with the settings
    unknown: set[str] = set()

    def node(d, depth: int) -> Node | None:
        if not isinstance(d, dict) or depth > MAX_DEPTH:
            return None
        unknown.update(k for k in d if k not in NODE_KEYS)
        kind = (
            d.get("kind")
            if d.get("kind") in ("folder", "playlist", "smartlist")
            else "playlist"
        )
        n = Node(
            kind,
            str(d.get("name") or "Untitled"),
            uuid=str(d.get("uuid") or ""),
            query=str(d.get("query") or ""),
        )
        if kind == "folder":
            kids = _list(d.get("children"), "the children of a folder")
            n.children = [c for c in (node(x, depth + 1) for x in kids) if c]
        else:
            n.tracks = [
                tracks[i]
                for i in _list(d.get("tracks"), "the tracks of a playlist")
                if isinstance(i, int)
                and not isinstance(i, bool)
                and 0 <= i < len(tracks)
            ]
        return n

    try:
        nodes = [n for n in (node(x, 0) for x in _list(doc.get("tree"), "tree")) if n]
    except ValueError as e:
        raise Damaged(str(e)) from e
    if unknown:
        cfg["unknown"] = sorted(unknown)[:8]
    return nodes, cfg

# when the project in a file was written, as dump wrote it at the head of the file, or "" when it cannot be read there
def saved_at(file) -> str:
    try:
        with open(file, "rb") as f:
            head = f.read(4096)
    except OSError:
        return ""
    m = re.search(rb'"saved":\s*"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)"', head)
    return m.group(1).decode("ascii") if m else ""

def read_file(file: str, home: str, music_root: str) -> tuple[list[Node], dict]:
    check_size(file, 256 << 20)
    with open(file, "rb") as f:
        raw = f.read()
    return build(loads(raw), home, music_root)

# ------------------------------------------------------------------
# When the file is damaged, the newest copy that reads takes its place: the leftover of an interrupted save, or a copy
# from the Backup folder. The damaged file is set aside there first. recovered_from in the settings says which one
def recover(
    path: str, music_root: str, first: Damaged
) -> tuple[list[Node], dict]:
    from .. import autosave

    spare = path + ".tmp"
    found = ([Path(spare)] if os.path.isfile(spare) else []) + autosave.files(autosave.key_of(path))

    # attention -> bug = the copies were tried by the date of their file: the copy of an old project made when a save
    # replaced it is the youngest file and won over the copies of the work done since. What counts is when the project
    # in the copy was written, which the copy says itself (saved), the date of the file only when it does not
    def age(p: Path) -> tuple[str, float]:
        try:
            made = p.stat().st_mtime
        except OSError:
            made = 0.0
        return saved_at(p) or time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(made)), made

    for c in sorted(found, key=age, reverse=True):
        try:
            nodes, cfg = read_file(str(c), path, music_root)
        except (ValueError, OSError):
            continue
        autosave.keep_damaged(path)
        cfg["recovered_from"] = str(c)
        return nodes, cfg
    # no copy reads whole: what can still be read is taken from the file itself, or from the leftover or the copies if
    # one of them holds more
    best = None
    for c in [Path(path)] + sorted(found, key=age, reverse=True):
        try:
            check_size(str(c), 256 << 20)
            with open(c, "rb") as f:
                nodes, cfg = build(salvage(f.read()), path, music_root)
        except (ValueError, OSError):
            continue
        size = len(set(id(t) for n in _flat(nodes) for t in n.tracks)) + len(_flat(nodes))
        if best is None or size > best[0]:
            best = (size, nodes, cfg, c)
    if best:
        _, nodes, cfg, c = best
        autosave.keep_damaged(path)
        cfg["recovered_from"] = str(c)
        cfg["recovered_part"] = [len({id(t) for n in _flat(nodes) for t in n.tracks}), len(_flat(nodes))]
        return nodes, cfg
    raise Damaged(f"{first} (and nothing in it or in a copy can be read)") from first

def _flat(nodes) -> list:
    out, todo = [], list(nodes)
    while todo:
        n = todo.pop()
        out.append(n)
        todo.extend(n.children)
    return out

def read(
    path: str, music_root: str = "", progress: Progress | None = None
) -> tuple[list[Node], dict]:
    name = os.path.basename(path)
    try:
        try:
            nodes, cfg = read_file(path, path, music_root)
        except Damaged as e:
            nodes, cfg = recover(path, music_root, e)
    except Damaged as e:
        raise ValueError(f"{name} is not a valid project: {e}") from e
    if progress:
        progress(100, tr("Project read"))
    return nodes, cfg

def load(
    path: str, music_root: str = "", progress: Progress | None = None
) -> list[Node]:
    return read(path, music_root, progress)[0]
