# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Collection model shared by every source and export: tracks, cues, playlist nodes, and the units of each field.

# units are fixed here once, so parsers convert on the way in and exporters on the way
# out: durations in seconds, positions in ms, bitrate in kbps, size in bytes, rating 0-5,
# key as a Traktor key index (0-23, see keys.py), dates as ISO YYYY-MM-DD

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

# Traktor CUE_V2 TYPE values
CUE, FADE_IN, FADE_OUT, LOAD, GRID, LOOP = range(6)
LOOP_BEATS = (1, 2, 4, 8)

# --------------------------------------------------
@dataclass(slots=True)
class Cue:
    name: str = ""
    kind: int = CUE
    start: float = 0.0  # ms
    length: float = 0.0  # ms, a loop when > 0
    hotcue: int = -1  # slot 0-7, -1 = memory cue
    color: str = ""
    # a hot cue read from a CDJ key: its palette code << 24 | 0xRRGGBB, written back while the colour is that RGB. 0 = none
    palette: int = field(default=0, compare=False)

    @property
    def is_loop(self) -> bool:
        return self.length > 0

# ----------------------------------------------------------------
@dataclass(slots=True, eq=False)
class Track:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    genre: str = ""
    label: str = ""
    comment: str = ""
    remixer: str = ""
    composer: str = ""

    path: str = ""  # absolute source file
    size: int = 0
    bitrate: int = 0
    # 0 while it is not known: a Traktor collection, VirtualDJ and a playlist file do not give it
    # attention -> bug = 44100 by default passed for a rate that had been read, and the cues of a 48 or 96 kHz file
    # went to Mixxx at 44100. The exports that must write a rate put 44100 in place of 0
    samplerate: int = 0
    duration: float = 0.0
    bpm: float = 0.0
    key: int | None = None
    gain: float = 0.0
    energy: float | None = None  # project-only estimated/manual energy, 1..10

    rating: int = 0
    plays: int = 0
    color: int = 0
    year: int = 0
    track_no: int = 0
    disc_no: int = 0

    added: str = ""
    modified: str = ""
    last_played: str = ""

    cues: list[Cue] = field(default_factory=list)
    grid: float | None = None  # first beat, ms
    lead: float = 0.0  # ms Traktor and rekordbox count before the audio of an MP3 or an AAC file (negative: after), see mp3time.py
    # the program that counted the cues and the grid, while they wait for a missing file to be put on its audio (mp3time.waits)
    counted_by: str = ""
    audio_id: str = ""  # Traktor AUDIO_ID, stable across relocations
    locked: bool = False
    # what a Traktor entry holds that nothing here uses (the cover art id, the flags, the loudness): kept as
    # JSON {"INFO@COVERARTID": "012/..."} and written back, so a collection that goes through the program
    # and back to Traktor keeps its artwork (sources/nml.py EXTRA says which)
    nml_extra: str = ""

    @property
    def uid(self) -> str:
        return self.audio_id or self.path

    # attention -> bug = the fade-in and fade-out cues of Traktor were left out: their pads were empty on the key, without a word
    def hot_cues(self) -> list[Cue]:
        return sorted(
            (c for c in self.cues if c.hotcue >= 0 and c.kind != GRID),
            key=lambda c: c.hotcue,
        )

    def memory_cues(self) -> list[Cue]:
        return [c for c in self.cues if c.hotcue < 0 and c.kind != GRID]

# ----------------------------------------------------------------
@dataclass(slots=True, eq=False)
class Node:
    kind: str  # 'folder' | 'playlist' | 'smartlist'
    name: str
    tracks: list[Track] = field(default_factory=list)
    children: list[Node] = field(default_factory=list)
    uuid: str = ""
    query: str = ""  # smartlist search expression

    @property
    def is_folder(self) -> bool:
        return self.kind == "folder"

# ------------------------------------------------------------
def playlists(nodes: list[Node]) -> Iterator[Node]:
    for n in nodes:
        if n.is_folder:
            yield from playlists(n.children)
        else:
            yield n

# the folder of what was played on the decks, read from a CDJ key, is told by this identifier: it stays one in a
# project saved and opened again
HISTORY = "players-history"

# an export of everything leaves that folder out: it is what was played, not a playlist that was made. The list itself
# comes back when there is no such folder, the windows tell "everything" by it
def without_history(nodes: list[Node]) -> list[Node]:
    if not any(n.uuid == HISTORY for n in nodes):
        return nodes
    return [n for n in nodes if n.uuid != HISTORY]

def unique_tracks(nodes: list[Node]) -> list[Track]:
    seen, out = set(), []
    for pl in playlists(nodes):
        for t in pl.tracks:
            if t.uid not in seen:
                seen.add(t.uid)
                out.append(t)
    return out

# ----------------------------------------------------------------
# takes node out of the tree, wherever it sits. False when it is not there. Its tracks are
# shared with other playlists and stay as they are
def detach(nodes: list[Node], node: Node) -> bool:
    for i, n in enumerate(nodes):
        if n is node:
            del nodes[i]
            return True
        if n.is_folder and detach(n.children, node):
            return True
    return False

# ----------------------------------------------------------------
# the folders with nothing in them
def empty_folders(nodes: list[Node]) -> Iterator[Node]:
    for n in nodes:
        if n.is_folder:
            if n.children:
                yield from empty_folders(n.children)
            else:
                yield n

# ----------------------------------------------------------------
# copy of the tree reduced to the playlists and empty folders whose id() is in keep, the other folders kept
# only when something survives below them
def prune(nodes: list[Node], keep: set[int]) -> list[Node]:
    out = []
    for n in nodes:
        if n.is_folder:
            sub = prune(n.children, keep)
            if sub or (not n.children and id(n) in keep):
                out.append(Node("folder", n.name, children=sub, uuid=n.uuid))
        elif id(n) in keep:
            out.append(n)
    return out
