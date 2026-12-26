# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : M3U and M3U8 playlist reader that resolves track paths, with BOM-aware text decoding.

from __future__ import annotations

import os

from ..model import Node, Track
from ..mp3time import to_audio
from . import COLLECTION_AUDIO_EXT, MAX_TRACKS, Progress, check_size, num, relocator
from .folder import make_track
from .rbxml import url_to_path
from ..i18n import tr

# ------------------------------------------------------------
def read_text(path: str) -> str:
    check_size(path, 64 << 20)  # 100 000 lines is about 10 MB
    with open(path, "rb") as f:
        raw = f.read()
    # PowerShell 5 and the Unicode choice of Notepad write UTF-16 with a BOM, as cp1252 every line is garbage
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # plain .m3u from older players is usually the Windows codepage
        return raw.decode("cp1252", errors="replace")

# attention -> bug = a playlist file opened as a source gave tracks with a name and a time only: no album, genre,
# tempo nor key, and a key written from it had empty columns. A file that is there is read like a dropped one;
# what #EXTINF says serves only where the file says nothing
def entry(listed: str, real: str, info: tuple[float, str] | None) -> Track:
    stem = os.path.splitext(os.path.basename(listed))[0]
    there = os.path.splitext(real)[1].lower() in COLLECTION_AUDIO_EXT and os.path.isfile(real)
    if there:
        t = make_track(real)
        tagged = t.title != os.path.splitext(os.path.basename(real))[0]
    else:
        t, tagged = Track(path=real), False
    if info:
        t.duration = t.duration or info[0]
        artist, sep, title = info[1].partition(" - ")
        if not tagged:
            t.title = title if sep else info[1]
        t.artist = t.artist or (artist if sep else "")
    if not t.title or (not tagged and not info):
        t.title = stem
    if not there:
        to_audio(t)
    return t

def load(
    path: str, music_root: str = "", progress: Progress | None = None
) -> list[Node]:
    base = os.path.dirname(os.path.abspath(path))
    resolve = relocator(music_root)
    node = Node("playlist", os.path.splitext(os.path.basename(path))[0])

    info = None
    found = []
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            dur, _, label = line[8:].partition(",")
            info = (max(0.0, num(dur)), label.strip())
            continue
        if line.startswith("#"):
            continue
        if "://" in line and not line.startswith("file:"):
            info = None
            continue

        # 64 MB of one letter lines would be 30 million tracks
        if len(found) >= MAX_TRACKS:
            raise ValueError(
                f"{os.path.basename(path)} holds too many tracks to be a playlist (more than {MAX_TRACKS:,})".replace(
                    ",", " "
                )
            )
        p = url_to_path(line)
        if not os.path.isabs(p):
            p = os.path.normpath(os.path.join(base, p))
        found.append((p, info))
        info = None

    for n, (p, info) in enumerate(found):
        if progress and n % 25 == 0:
            progress(min(99, 100 * n // len(found)), tr("Reading tags {done}/{total}", done=n, total=len(found)))
        node.tracks.append(entry(p, resolve(p), info))

    if progress:
        progress(100, tr("{n} tracks", n=len(node.tracks)))
    return [node] if node.tracks else []
