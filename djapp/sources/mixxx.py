# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.0.0
# Fonction du fichier : Reader for the Mixxx library database, with its tracks, hot cues, loops and playlists.

from __future__ import annotations

import sqlite3

from ..model import CUE, LOAD, LOOP, Cue, Node, Track
from ..tagfile import mixxx_mp3_shift
from . import Progress, index_folder, num, position, relocate, sqlite_uri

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
# ms a Mixxx position of this track is ahead of Boothbridge's timeline, 0 for anything but MP3
def mp3_shift_ms(t: Track, cache: dict) -> float:
    if not t.path.lower().endswith(".mp3"):
        return 0.0
    if t.path not in cache:
        frames, rate = mixxx_mp3_shift(t.path)
        cache[t.path] = frames * 1000 / rate if rate else 0.0
    return cache[t.path]

def read_cues(con: sqlite3.Connection, tracks: dict[int, Track]):
    shifts: dict[str, float] = {}
    for r in con.execute(
        "SELECT track_id, type, position, length, hotcue, label FROM cues"
    ):
        t = tracks.get(r["track_id"])
        if t is None or r["type"] not in _KEEP:
            continue
        # positions are interleaved stereo samples at the file rate
        per_ms = 2 * t.samplerate / 1000
        pos = position(r["position"])
        if pos is None:
            continue
        # an MP3 position counts from where Mixxx's libmad decoder starts, not from the first
        # gapless sample: bring it onto the timeline the waveform, the player and the exports use
        start = max(0.0, pos / per_ms - mp3_shift_ms(t, shifts))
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
        cb(10, "Reading library...")
        tracks = {}
        for r in con.execute(_TRACKS):
            t = read_track(r)
            t.path = relocate(t.path, found)
            tracks[r["id"]] = t
        read_cues(con, tracks)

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
    finally:
        con.close()
    cb(100, f"{len(tracks)} tracks")
    return out
