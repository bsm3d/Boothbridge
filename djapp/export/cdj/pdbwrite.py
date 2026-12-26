# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Hands the tracks, the playlist tree and the play history to the native core, which writes export.pdb.

# The row layouts are in core/rows.inc, from a byte level study of rekordbox 6 exports and the crate-digger notes.

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

from ... import keys, native
from ...model import Node, Track, playlists
from ..fit import text

(TRACKS, GENRES, ARTISTS, ALBUMS, LABELS, KEYS, COLORS, PL_TREE, PL_ENTRIES) = range(9)
PLAYED_LISTS, PLAYED_ENTRIES = 11, 12
ARTWORK, COLUMNS, T17, T18, HISTORY = 13, 16, 17, 18, 19

# rows carry a growing "index shift" in their second u16
SHIFTED_TABLES = {TRACKS, ARTISTS, ALBUMS}

# extension to the file type code of a track row
FILE_TYPES = {
    ".mp3": 1,
    ".m4a": 4,
    ".mp4": 4,
    ".aac": 4,
    ".flac": 5,
    ".wav": 11,
    ".aif": 12,
    ".aiff": 12,
}
DEFAULT_FILE_TYPE = 1

# attention -> bug = a file of a format the database has no type for (.ogg) was written there as an MP3 without a
# word: the tracks of these playlists that are in that case, a file once
def untyped(nodes: list[Node]) -> list[Track]:
    out, seen = [], set()
    for p in playlists(nodes):
        for t in p.tracks:
            key = os.path.normcase(t.path)
            if t.path and key not in seen and os.path.splitext(t.path)[1].lower() not in FILE_TYPES:
                seen.add(key)
                out.append(t)
    return out

# their formats, as they are told to the user
def formats_of(tracks: list[Track]) -> str:
    return ", ".join(sorted({os.path.splitext(t.path)[1][1:].upper() or "?" for t in tracks}))
DEFAULT_SAMPLE_RATE = 44100

PLAYLIST_NAME_LIMIT = 255

# ------------------------------------------------------------
# a track as it lands on the key
@dataclass(slots=True)
class Item:
    track: Track
    id: int
    path: str  # /Contents/..., as the player sees it
    anlz: str  # /PIONEER/USBANLZ/P.../ANLZ0000.DAT
    size: int
    art: int = 0

# ------------------------------------------------------------
# Returns the bytes, the manifest keeps them.
def write(
    items: list[Item],
    nodes: list[Node],
    path: str | os.PathLike,
    today: str = "",
    static: dict[int, bytes] | None = None,
    history: tuple[list, list] | None = None,
) -> bytes:
    today = today or datetime.now().astimezone().date().isoformat()
    # menu tables and empty history are identical in every export, see reference.py
    if static is None:
        from . import reference

        static = reference.pages()
    data = build(items, nodes, today, static, history)
    from .validate import pdb, write_verified

    write_verified(str(path), data, pdb)
    return data

# ----------------------------------------------------------------
# the bytes of the file. static: kind to a ready made data page (reference.py)
def build(
    items: list[Item],
    nodes: list[Node],
    today: str,
    static: dict[int, bytes],
    history: tuple[list, list] | None = None,
) -> bytes:
    tracks, tree, entries = native_inputs(items, nodes)
    return native.pdb_write(tracks, tree, entries, today, static, played(history))

# The play history kept from the key: lists (id, name), entries (track id, list id, place from 1).
# Rows as rekordbox and rbxport write them, see pdbread.history. Names cut like playlist names.
def played(history: tuple[list, list] | None) -> tuple[list, list]:
    if not history:
        return [], []
    lists, plays = history
    return [(ident, text(name, PLAYLIST_NAME_LIMIT)) for ident, name in lists], list(plays)

# ------------------------------------------------------------
# depth first, nodes numbered 1, 2, 3... as met. Returns tree_row arguments per node and
# (position from 1, track id, playlist id) per entry. A track without an id is skipped
# and takes no position.
def _flatten_playlists(
    nodes: list[Node], track_ids: dict[str, int]
) -> tuple[list[tuple], list[tuple]]:
    folders: list[tuple] = []
    entries: list[tuple] = []
    next_id = iter(range(1, 1 << 31))

    def visit(level: list[Node], parent: int) -> None:
        for sort, node in enumerate(level):
            node_id = next(next_id)
            name = text(node.name, PLAYLIST_NAME_LIMIT)
            folders.append((parent, sort, node_id, int(node.is_folder), name))
            if node.is_folder:
                visit(node.children, node_id)
                continue
            position = 0
            for track in node.tracks:
                track_id = track_ids.get(track.uid)
                if track_id:
                    position += 1
                    entries.append((position, track_id, node_id))

    visit(nodes, 0)
    return folders, entries

# ------------------------------------------------------------
# the tracks and the tree as the plain values the native core takes
def native_inputs(items: list[Item], nodes: list[Node]):
    tracks = []
    for item in items:
        track = item.track
        extension = os.path.splitext(item.path)[1].lower()
        tracks.append(
            (
                item.id,
                item.art,
                item.size,
                track.samplerate or DEFAULT_SAMPLE_RATE,
                track.bitrate,
                track.track_no,
                track.disc_no,
                track.plays,
                track.year,
                track.color,
                track.rating,
                FILE_TYPES.get(extension, DEFAULT_FILE_TYPE),
                track.bpm,
                track.duration,
                [
                    track.title,
                    track.artist,
                    track.album_artist,
                    track.album,
                    track.genre,
                    track.label,
                    track.remixer,
                    track.composer,
                    track.comment,
                    keys.name(track.key),
                    track.added,
                    item.path,
                    item.anlz,
                    os.path.basename(item.path),
                ],
            )
        )
    folders, entries = _flatten_playlists(nodes, {i.track.uid: i.id for i in items})
    return tracks, folders, entries
