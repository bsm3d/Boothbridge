# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.4.0
# Fonction du fichier : Reads artwork, comments and stream information from audio files that the collection does not provide.

# artwork and DJ objects read from ID3v2, FLAC and MP4 containers.
# soundfile supplies missing stream information when available

from __future__ import annotations

import logging
import os
import struct

from . import mp4
from .model import Track
from .mp3time import lead_samples
from .tagfile import ogg_comments

# Bound embedded objects before allocating from an untrusted size field.
MAX_TAG = 64 << 20

log = logging.getLogger(__name__)

try:
    import soundfile
except ImportError:
    soundfile = None

# The sample rate written in the header of the file, 0 when it cannot be read. Nothing is decoded: the first frame of an
# MP3 (libsndfile would read the whole file), the sound track of an MP4 (libsndfile does not open one), libsndfile for
# the rest. isfile also refuses the Windows device names
def rate(path: str) -> int:
    ext = os.path.splitext(path)[1].lower()
    if not os.path.isfile(path):
        return 0
    try:
        if ext == ".mp3":
            return lead_samples(path)[1]
        if ext in mp4.EXT:
            track = mp4.sound_of(path)
            return track.rate if track else 0
        if soundfile is not None:
            return int(soundfile.info(path).samplerate)
    except (OSError, RuntimeError, ValueError, IndexError, struct.error) as e:
        log.debug("rate %s: %s", path, e)
    return 0

# duration and sample rate when the source had none (M3U, some XML; a Traktor collection gives no rate)
def fill(t: Track):
    if t.duration and t.samplerate:
        return
    # the rate alone is in the header
    if t.duration:
        t.samplerate = rate(t.path)
        return
    if t.path.lower().endswith(mp4.EXT):
        t.duration = mp4_length(t.path)
    elif soundfile is not None:
        try:
            i = soundfile.info(t.path)
        except (OSError, RuntimeError, ValueError) as e:
            log.debug("soundfile %s: %s", t.path, e)
        else:
            t.duration = i.duration
            t.samplerate = i.samplerate or t.samplerate
    if t.duration and not t.bitrate:
        t.bitrate = round(os.path.getsize(t.path) * 8 / t.duration / 1000)
    if not t.samplerate:
        t.samplerate = rate(t.path)

# seconds of an MP4, 0 when it cannot be read: libsndfile does not open one
def mp4_length(path: str) -> float:
    if not os.path.isfile(path):
        return 0.0
    try:
        with open(path, "rb") as f:
            return mp4.length(mp4.moov(f) or b"")
    except (OSError, IndexError, struct.error) as e:
        log.debug("length %s: %s", path, e)
        return 0.0

# ----------------------------------------------------------------
# ID3 (mp3, and the ID3 chunk of aiff / wav)
# ----------------------------------------------------------------

def syncsafe(b: bytes) -> int:
    return b[0] << 21 | b[1] << 14 | b[2] << 7 | b[3]

# past a NUL terminated string, 2 byte NUL for the UTF-16 encodings
def skip_text(buf: bytes, pos: int, enc: int) -> int:
    if enc in (1, 2):
        while pos + 1 < len(buf) and buf[pos : pos + 2] != b"\0\0":
            pos += 2
        return pos + 2
    end = buf.find(b"\0", pos)
    return (end if end >= 0 else len(buf)) + 1

# ID3v2 at the start of MP3, or inside an AIFF/WAV ID3 chunk
def id3_block(f) -> bytes | None:
    head = f.read(12)
    if head[:3] == b"ID3":
        n = 10 + syncsafe(head[6:10])
        if n > MAX_TAG:
            return None
        f.seek(0)
        return f.read(n)
    riff = head[:4] == b"RIFF"
    if not (head[:4] == b"FORM" or riff):
        return None
    pos = 12
    while True:
        f.seek(pos)
        ch = f.read(8)
        if len(ch) < 8:
            return None
        size = struct.unpack("<I" if riff else ">I", ch[4:])[0]
        if ch[:4].lower() == b"id3 ":
            return f.read(size) if size <= MAX_TAG else None
        pos += 8 + size + (size & 1)

# ----------------------------------------------------------------
# (frame id, body) for every frame of an ID3v2 tag
def id3_frames(tag: bytes):
    ver, flags = tag[3], tag[5]
    buf = tag[10 : 10 + syncsafe(tag[6:10])]
    if flags & 0x80 and ver < 4:
        buf = buf.replace(b"\xff\x00", b"\xff")
    pos = 0
    if flags & 0x40:  # extended header
        pos = syncsafe(buf[:4]) if ver == 4 else 4 + struct.unpack(">I", buf[:4])[0]
    while pos + 10 <= len(buf):
        if ver == 2:
            fid, size, hl = (
                buf[pos : pos + 3],
                int.from_bytes(buf[pos + 3 : pos + 6], "big"),
                6,
            )
        else:
            fid, hl = buf[pos : pos + 4], 10
            size = (
                syncsafe(buf[pos + 4 : pos + 8])
                if ver == 4
                else struct.unpack(">I", buf[pos + 4 : pos + 8])[0]
            )
        if not fid.strip(b"\0") or size <= 0:
            break
        body = buf[pos + hl : pos + hl + size]
        if ver == 4 and buf[pos + 9] & 0x01:
            body = body[4:]  # data length indicator
        if ver == 4 and (flags & 0x80 or buf[pos + 9] & 0x02):
            body = body.replace(b"\xff\x00", b"\xff")
        pos += hl + size
        yield fid, body

# ----------------------------------------------------------------
def id3_picture(tag: bytes) -> bytes | None:
    pics = []
    for fid, body in id3_frames(tag):
        if fid not in (b"APIC", b"PIC"):
            continue
        enc = body[0]
        p = 4 if fid == b"PIC" else body.find(b"\0", 1) + 1
        kind = body[p]
        p = skip_text(body, p + 1, enc)
        pics.append((kind, body[p:]))
    front = [d for k, d in pics if k == 3]
    return (front or [d for _, d in pics] or [None])[0]

# ------------------------------------------------------
# GEOB frame by its description (the cue and grid objects other DJ programs write), the object data only
def id3_geob(tag: bytes, desc: str) -> bytes | None:
    for fid, body in id3_frames(tag):
        if fid != b"GEOB":
            continue
        enc = body[0]
        p = body.find(b"\0", 1) + 1  # mime, always latin-1
        p = skip_text(body, p, enc)  # file name
        end = skip_text(body, p, enc)  # description
        text = (
            body[p:end]
            .decode("utf-16" if enc in (1, 2) else "latin-1", "replace")
            .rstrip("\0")
        )
        if text == desc:
            return body[end:]
    return None

# --------------------------------------------------
# FLAC
# --------------------------------------------------

# attention -> bug = a FLAC behind an ID3v2 tag (old taggers write one) gave no tag and no artwork, while every
# decoder plays it: the tag in front is stepped over
def flac_blocks(f):
    head = f.read(10)
    start = 0
    if len(head) == 10 and head[:3] == b"ID3":
        start = 10 + syncsafe(head[6:10]) + (10 if head[3] == 4 and head[5] & 0x10 else 0)
    f.seek(start)
    if f.read(4) != b"fLaC":
        return
    while True:
        h = f.read(4)
        if len(h) < 4:
            return
        last, kind, size = h[0] & 0x80, h[0] & 0x7F, int.from_bytes(h[1:4], "big")
        yield kind, f.read(size)
        if last:
            return

# ------------------------------------------------------
def flac_picture(f) -> bytes | None:
    pics = []
    for kind, data in flac_blocks(f):
        if kind == 6:
            ptype, mlen = struct.unpack_from(">II", data, 0)
            p = 8 + mlen
            dlen = struct.unpack_from(">I", data, p)[0]
            p += 4 + dlen + 16
            n = struct.unpack_from(">I", data, p)[0]
            pics.append((ptype, data[p + 4 : p + 4 + n]))
    front = [d for k, d in pics if k == 3]
    return (front or [d for _, d in pics] or [None])[0]

# Vorbis comments, keys upper case
def flac_comments(f) -> dict[str, str]:
    out = {}
    for kind, data in flac_blocks(f):
        if kind != 4:
            continue
        p = 4 + struct.unpack_from("<I", data, 0)[0]
        count = struct.unpack_from("<I", data, p)[0]
        p += 4
        # every comment takes at least its 4 length bytes, a bigger count is a lie
        for _ in range(min(count, (len(data) - p) // 4)):
            ln = struct.unpack_from("<I", data, p)[0]
            k, _, v = data[p + 4 : p + 4 + ln].decode("utf-8", "replace").partition("=")
            # the first of several values, the one the tag writer compares with
            out.setdefault(k.upper(), v)
            p += 4 + ln
    return out

# ----------------------------------------------------------------
# entry points
# ----------------------------------------------------------------

# ----------------------------------------------------------------
def artwork(path: str) -> bytes | None:
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, "rb") as f:
            if ext == ".flac":
                return flac_picture(f)
            if ext in mp4.EXT:
                return mp4.picture(mp4.moov(f) or b"")
            tag = id3_block(f)
            return id3_picture(tag) if tag else None
    except (OSError, IndexError, struct.error) as e:
        log.debug("artwork %s: %s", path, e)
        return None

# ----------------------------------------------------------------
def geob(path: str, desc: str) -> bytes | None:
    if os.path.splitext(path)[1].lower() in (".flac", ".ogg", *mp4.EXT):
        return None
    try:
        with open(path, "rb") as f:
            tag = id3_block(f)
            return id3_geob(tag, desc) if tag else None
    except (OSError, IndexError, struct.error) as e:
        log.debug("geob %s: %s", path, e)
        return None

# ----------------------------------------------------------------
def comments(path: str) -> dict[str, str]:
    if os.path.splitext(path)[1].lower() != ".flac":
        return {}
    try:
        with open(path, "rb") as f:
            return flac_comments(f)
    except (OSError, IndexError, struct.error) as e:
        log.debug("comments %s: %s", path, e)
        return {}

# --------------------------------------------------------------
# Basic tags, for a folder of music with no collection
# ------------------------------------------------------------

ID3_TEXT = {
    b"TIT2": "title",
    b"TPE1": "artist",
    b"TALB": "album",
    b"TCON": "genre",
    b"TBPM": "bpm",
    b"TKEY": "key",
    b"TDRC": "year",
    b"TYER": "year",
    b"TRCK": "track_no",
    b"TPE2": "album_artist",
    b"TT2": "title",
    b"TP1": "artist",
    b"TAL": "album",
    b"TCO": "genre",
    b"TBP": "bpm",
    b"TKE": "key",
    b"TYE": "year",
    b"TRK": "track_no",
    b"TP2": "album_artist",
    b"TPUB": "label",
    b"TPE4": "remixer",
    b"TCOM": "composer",
    b"TPOS": "disc_no",
}
VORBIS = {
    "TITLE": "title",
    "ARTIST": "artist",
    "ALBUM": "album",
    "GENRE": "genre",
    "BPM": "bpm",
    "INITIALKEY": "key",
    "KEY": "key",
    "DATE": "year",
    "YEAR": "year",
    "TRACKNUMBER": "track_no",
    "ALBUMARTIST": "album_artist",
    "COMMENT": "comment",
    "ORGANIZATION": "label",
    "REMIXER": "remixer",
    "COMPOSER": "composer",
    "DISCNUMBER": "disc_no",
}

# ----------------------------------------------------------------
def id3_text(body: bytes, skip: int = 0) -> str:
    enc = body[0] if body else 0
    raw = body[1 + skip :]
    codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(enc, "latin-1")
    return raw.decode(codec, "replace").split("\0")[0].strip()

def id3_tags(tag: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    for fid, body in id3_frames(tag):
        if fid in ID3_TEXT:
            out.setdefault(ID3_TEXT[fid], id3_text(body))
        elif fid in (b"COMM", b"COM") and len(body) > 4:
            # past the language and the short description
            p = skip_text(body, 4, body[0])
            enc = body[0]
            codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(
                enc, "latin-1"
            )
            if body[4:p].decode(codec, "replace").rstrip("\0"):
                continue
            value = body[p:].decode(codec, "replace").split("\0")[0].strip()
            if "comment" not in out or body[1:4] == b"eng":
                out["comment"] = value
    return out

# ----------------------------------------------------------------
# title, artist, album, album_artist, genre, year, comment, track_no, bpm and key as
# written in the file, only the ones that are there. Empty when the file can't be read
def basic(path: str) -> dict[str, str]:
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".ogg":
            return {
                VORBIS[k]: values[0]
                for k, values in ogg_comments(path).items()
                if k in VORBIS and values
            }
        with open(path, "rb") as f:
            if ext == ".flac":
                return {
                    VORBIS[k]: v
                    for k, v in flac_comments(f).items()
                    if k in VORBIS and v
                }
            if ext in mp4.EXT:
                return mp4.tags(mp4.moov(f) or b"")
            tag = id3_block(f)
            return {k: v for k, v in id3_tags(tag).items() if v} if tag else {}
    except (OSError, IndexError, struct.error, ValueError) as e:
        log.debug("basic tags %s: %s", path, e)
        return {}
