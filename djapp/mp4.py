# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Reads an MP4 or M4A file: its atoms, sound track, length, tags and cover, for the tag, timing and check modules.

# An MP4 file is a tree of atoms: a size, a four letter name, then data or other atoms. All that is read here sits in
# moov, the sound itself (mdat) is never touched. This is the only place that knows the format: tags.py reads the tags,
# tagfile.py writes them, mp3time.py asks where the sound starts

from __future__ import annotations

import logging
import os
import struct
from typing import NamedTuple

log = logging.getLogger(__name__)

EXT = (".m4a", ".mp4", ".alac")
# attention -> bug = the size of an atom comes from the file, it is not a reason to allocate gigabytes
MAX_MOOV = 64 << 20

# the fields of the program and the atom of each. The ones without an atom of their own are free items, named in full
NAMES = {
    "title": b"\xa9nam",
    "artist": b"\xa9ART",
    "album": b"\xa9alb",
    "album_artist": b"aART",
    "genre": b"\xa9gen",
    "composer": b"\xa9wrt",
    "comment": b"\xa9cmt",
    "year": b"\xa9day",
}
NUMBERS = {"track_no": b"trkn", "disc_no": b"disk"}
CUSTOM = {"label": "LABEL", "remixer": "REMIXER", "bpm": "BPM", "key": "INITIALKEY"}
CUSTOM_READ = {"label": "label", "remixer": "remixer", "bpm": "bpm", "initialkey": "key", "key": "key"}
# what stands in front of the name of a free item
MEAN = "com.apple.iTunes"

class Damaged(ValueError):
    pass

# the sound track: its rate, the name of its codec (mp4a, alac) and the samples its edit list drops at the start
class Sound(NamedTuple):
    rate: int
    codec: bytes
    dropped: int

# ------------------------------------------------------------
# (size of the atom, size of its header) at p, None when they make no sense. A size of 1 is followed by the real one on
# 64 bits, 0 is an atom that goes to the end
def sizes(head: bytes, room: int) -> tuple[int, int] | None:
    size, header = struct.unpack_from(">I", head)[0], 8
    if size == 1:
        if len(head) < 16:
            return None
        size, header = struct.unpack_from(">Q", head, 8)[0], 16
    elif size == 0:
        size = room
    return (size, header) if size >= header else None

# (name, start, end) of the data of each atom between two places. strict is for a file that is written back: a damaged
# atom stops the writing there, while a reader keeps what came before it
def atoms(data: bytes, start: int = 0, end: int | None = None, strict: bool = False):
    end = len(data) if end is None else end
    p = start
    while p + 8 <= end:
        found = sizes(bytes(data[p : min(p + 16, end)]), end - p)
        if found is None or (strict and p + found[0] > end):
            if strict:
                raise Damaged("Damaged MP4 atom")
            return
        size, header = found
        yield bytes(data[p + 4 : p + 8]), p + header, min(p + size, end)
        p += size

# the atoms of the file itself: (name, place, header, size), only their headers are read
def top(f):
    f.seek(0, 2)
    end, p = f.tell(), 0
    while p + 8 <= end:
        f.seek(p)
        head = f.read(16)
        found = sizes(head, end - p)
        if found is None or p + found[0] > end:
            raise Damaged("Damaged MP4 atom")
        yield head[4:8], p, found[1], found[0]
        p += found[0]

# the moov of an open file, None when there is none. A file cut after its moov still gives it
def moov(f) -> bytes | None:
    try:
        for name, at, header, size in top(f):
            if name == b"moov":
                if size - header > MAX_MOOV:
                    return None
                f.seek(at + header)
                return f.read(size - header)
    except Damaged as e:
        log.debug("mp4: %s", e)
    return None

# ------------------------------------------------------------
# a meta atom has 4 bytes of version and flags before its children, but some files leave them out
def meta_header(meta: bytes) -> int:
    return 0 if bytes(meta[4:8]) in (b"hdlr", b"ilst", b"keys", b"free") else 4

# (start, end) of the data of the first atom at that path. A branch that does not hold the rest of the path is left for
# the next one of the same name: a file can have two udta, and the tags in the second
def find(data: bytes, path: tuple[bytes, ...], start: int = 0, end: int | None = None) -> tuple[int, int] | None:
    for name, a, b in atoms(data, start, end):
        if name != path[0]:
            continue
        if len(path) == 1:
            return a, b
        hit = find(data, path[1:], a + meta_header(data[a : a + 8]) if name == b"meta" else a, b)
        if hit:
            return hit
    return None

# ------------------------------------------------------------
# what the decoder used here drops at the start of the sound track: the media time of the first edit of its edit list
def edit_start(data: bytes, a: int, b: int) -> int:
    hit = find(data, (b"edts", b"elst"), a, b)
    if not hit:
        return 0
    at, end = hit
    wide = data[at] == 1
    step = 20 if wide else 12
    count = struct.unpack_from(">I", data, at + 4)[0]
    for p in range(at + 8, min(at + 8 + step * min(count, 64), end - step + 1), step):
        media = struct.unpack_from(">q" if wide else ">i", data, p + (8 if wide else 4))[0]
        # -1 is an empty edit, a wait before the sound: the next one says where the sound starts
        if media >= 0:
            return media
    return 0

# The rate is the timescale of the media header, which AAC and ALAC files set to their sample rate: the rate field of
# the sample entry stops at 65535 Hz
def sound(data: bytes) -> Sound | None:
    for name, a, b in atoms(data):
        if name != b"trak":
            continue
        kind = find(data, (b"mdia", b"hdlr"), a, b)
        head = find(data, (b"mdia", b"mdhd"), a, b)
        if not kind or not head or data[kind[0] + 8 : kind[0] + 12] != b"soun":
            continue
        # version 1 has 64 bit dates before the timescale
        at = head[0] + (20 if data[head[0]] == 1 else 12)
        if at + 4 > head[1]:
            return None
        entry = find(data, (b"mdia", b"minf", b"stbl", b"stsd"), a, b)
        codec = data[entry[0] + 12 : entry[0] + 16] if entry else b""
        return Sound(struct.unpack_from(">I", data, at)[0], codec, edit_start(data, a, b))
    return None

# the same from a path. isfile also refuses the Windows device names: opening con.m4a waits for the keyboard
def sound_of(path: str) -> Sound | None:
    if not path.lower().endswith(EXT) or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            data = moov(f)
        return sound(data) if data else None
    except (OSError, struct.error, IndexError) as e:
        log.debug("sound of %s: %s", path, e)
        return None

# seconds, as the header of the file says them, 0 when it does not
def length(data: bytes) -> float:
    hit = find(data, (b"mvhd",))
    if not hit or hit[1] - hit[0] < 20:
        return 0.0
    a, b = hit
    if data[a] == 0:
        scale, duration = struct.unpack_from(">II", data, a + 12)
    elif data[a] == 1 and b - a >= 32:
        scale, duration = struct.unpack_from(">IQ", data, a + 20)
    else:
        return 0.0
    return duration / scale if scale else 0.0

# ------------------------------------------------------------
# the value of a tag item: what follows the type and the locale of its data atom
def value(data: bytes, a: int = 0, b: int | None = None) -> bytes | None:
    hit = find(data, (b"data",), a, b)
    return data[hit[0] + 8 : hit[1]] if hit and hit[1] - hit[0] >= 8 else None

# "mean" and "name" of a free item
def free_name(data: bytes, a: int = 0, b: int | None = None) -> tuple[str, str]:
    hits = [find(data, (part,), a, b) for part in (b"mean", b"name")]
    mean, name = (data[h[0] + 4 : h[1]].decode("utf-8", "replace") if h else "" for h in hits)
    return mean, name

def picture(data: bytes) -> bytes | None:
    hit = find(data, (b"udta", b"meta", b"ilst", b"covr"))
    return value(data, *hit) if hit else None

# the tags that are there, by field. A free item wins over the atom of the same field: tmpo holds a whole tempo only
def tags(data: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    hit = find(data, (b"udta", b"meta", b"ilst"))
    if not hit:
        return out
    text = {v: k for k, v in NAMES.items()}
    numbers = {v: k for k, v in NUMBERS.items()}
    custom = {}
    for name, a, b in atoms(data, *hit):
        val = value(data, a, b)
        if val is None:
            continue
        if name in text:
            out[text[name]] = val.decode("utf-8", "replace")
        elif name == b"tmpo" and len(val) >= 2:
            out["bpm"] = str(int.from_bytes(val[:2], "big"))
        elif name in numbers and len(val) >= 4:
            out[numbers[name]] = str(int.from_bytes(val[2:4], "big"))
        elif name == b"----":
            field = CUSTOM_READ.get(free_name(data, a, b)[1].lower())
            if field:
                custom[field] = val.decode("utf-8", "replace")
    return {k: v for k, v in (out | custom).items() if v}
