# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.0
# Fonction du fichier : Reader for the Mixxx library database (mixxxdb.sqlite): tracks, cue points and playlists.

from __future__ import annotations

import sqlite3

from ..model import CUE, LOAD, LOOP, Cue, Node, Track
from ..mp3time import from_mixxx
from . import Progress, index_folder, num, position, relocate, sqlite_uri
from ..i18n import tr

# Mixxx cue types: 1 hotcue, 2 main cue, 4 loop, 5 jump, 6 intro, 7 outro
# 0 invalid, 3 beat and 8 audible are internal markers
_KEEP = {1, 2, 4, 5, 6, 7}

_TRACKS = """
SELECT l.id, l.artist, l.title, l.album, l.year, l.genre, l.comment, l.composer,
       l.bpm, l.duration, l.rating, l.timesplayed, l.datetime_added, l.bitrate,
       l.samplerate, l.key_id, l.tracknumber, tl.location, tl.filesize
FROM library l JOIN track_locations tl ON l.location = tl.id
WHERE l.mixxx_deleted = 0 AND tl.fs_deleted = 0
"""

# ----------------------------------------------------------------
# SQLite keeps whatever type it is given in any column, a BLOB or a number can sit in a TEXT one
def text(value) -> str:
    return value if isinstance(value, str) else ""

# ----------------------------------------------------------------
def read_track(r: sqlite3.Row) -> Track:
    t = Track(
        title=text(r["title"]),
        artist=text(r["artist"]),
        album=text(r["album"]),
        genre=text(r["genre"]),
        comment=text(r["comment"]),
        composer=text(r["composer"]),
    )
    t.path = text(r["location"])
    # a REAL column can hold inf, which must not reach the track
    t.size = int(num(r["filesize"]))
    t.bpm = num(r["bpm"])
    t.duration = num(r["duration"])
    t.bitrate = int(num(r["bitrate"]))
    t.samplerate = int(num(r["samplerate"])) or 44100
    t.rating = int(num(r["rating"]))
    t.plays = int(num(r["timesplayed"]))
    t.added = text(r["datetime_added"])[:10]
    # ChromaticKey: 1-12 C..B major, 13-24 Cm..Bm, same order as Traktor
    kid = int(num(r["key_id"]))
    t.key = kid - 1 if 1 <= kid <= 24 else None
    try:
        t.year = int(str(r["year"] or "")[:4])
    except ValueError:
        pass
    try:
        t.track_no = int(str(r["tracknumber"] or "").split("/")[0])
    except ValueError:
        pass
    return t

# ----------------------------------------------------------------
def read_cues(con: sqlite3.Connection, tracks: dict[int, Track]):
    for r in con.execute(
        "SELECT track_id, type, position, length, hotcue, label FROM cues"
    ):
        t = tracks.get(r["track_id"])
        if t is None or r["type"] not in _KEEP:
            continue
        # positions are interleaved stereo samples at the file rate
        per_ms = 2 * t.samplerate / 1000
        pos = position(r["position"])
        # attention -> bug = an intro or outro mark that has an end and no start (position -1, the end in length) became a
        # cue 0.011 ms before the track on every analysed track. Its end is the place it marks, and nothing negative is kept
        if r["type"] in (6, 7) and (pos is None or pos < 0):
            pos = num(r["length"], None) or None
        if pos is None or pos < 0:
            continue
        start = pos / per_ms
        length = num(r["length"]) / per_ms if r["type"] == 4 else 0.0
        kind = LOOP if length > 0 else LOAD if r["type"] == 2 else CUE
        hot = max(-1, int(num(r["hotcue"], -1)))
        t.cues.append(
            Cue(
                name=text(r["label"]), kind=kind, start=start, length=length, hotcue=hot
            )
        )

def read_list(con, sql: str, lid: int, tracks: dict[int, Track]) -> list[Track]:
    return [tracks[r[0]] for r in con.execute(sql, (lid,)) if r[0] in tracks]

def load(
    path: str, music_root: str = "", progress: Progress | None = None
) -> list[Node]:
    cb = progress or (lambda pct, msg: None)
    con = sqlite3.connect(sqlite_uri(path) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        found = index_folder(music_root) if music_root else {}
        cb(10, tr("Reading library..."))
        tracks = {}
        for r in con.execute(_TRACKS):
            t = read_track(r)
            t.path = relocate(t.path, found)
            tracks[r["id"]] = t
        read_cues(con, tracks)
        for t in tracks.values():
            from_mixxx(t)

        out = []
        # hidden 0 = user playlists, the others are Auto DJ and the history
        for r in con.execute(
            "SELECT id, name FROM Playlists WHERE hidden = 0 ORDER BY position"
        ):
            tl = read_list(
                con,
                "SELECT track_id FROM PlaylistTracks WHERE playlist_id = ? ORDER BY position",
                r["id"],
                tracks,
            )
            if tl:
                out.append(Node("playlist", text(r["name"]), tracks=tl))

        crates = []
        for r in con.execute(
            "SELECT id, name FROM crates WHERE show = 1 ORDER BY name"
        ):
            tl = read_list(
                con,
                "SELECT track_id FROM crate_tracks WHERE crate_id = ? ORDER BY track_id",
                r["id"],
                tracks,
            )
            if tl:
                crates.append(Node("playlist", text(r["name"]), tracks=tl))
        if crates:
            out.append(Node("folder", "Crates", children=crates))
        # attention -> bug = a library without playlist or crate opened empty, and the tracks in neither were lost
        if tracks:
            out.append(Node("playlist", "All tracks", tracks=list(tracks.values())))
    finally:
        con.close()
    cb(100, tr("{n} tracks", n=len(tracks)))
    return out
