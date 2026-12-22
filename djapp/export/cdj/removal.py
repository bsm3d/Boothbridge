# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.2.0
# Fonction du fichier : Takes playlists off a CDJ key, and the audio and analysis files of the tracks that no other playlist holds.

# The database of a key is written whole, so a removal is a rewrite of it without the playlists.
# trim() is pure tree handling, the files go only once the new database is on the key.

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field, replace

from ...model import Node, Track, unique_tracks
from ...sources import key
from . import keymerge

AUDIO_DIR = "/contents/"
# a track's analysis files, DAT then EXT and the 2EX rekordbox may have written
ANLZ_PREFIX = "anlz0000."

@dataclass
class Trim:
    # the key as it will be: the tree without the playlists, the history without the lost tracks
    data: key.KeyData
    # the playlists taken off, as Folder / Name, and the asked names that were not on the key
    removed: list[str] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)
    # tracks of the removed playlists that no playlist left on the key holds
    orphans: list[Track] = field(default_factory=list)

# ------------------------------------------------------------
# names are Folder / Name, as the key summary lists them, case ignored. A name asked twice
# takes two playlists of that name
def trim(old: key.KeyData, names: list[str]) -> Trim:
    asked = Counter(n.casefold() for n in names)
    removed: list[str] = []
    gone: list[Track] = []

    def walk(level: list[Node], path: list[str]) -> list[Node]:
        out = []
        for node in level:
            if node.is_folder:
                out.append(
                    Node(
                        node.kind,
                        node.name,
                        children=walk(node.children, [*path, node.name]),
                        uuid=node.uuid,
                        query=node.query,
                    )
                )
                continue
            shown = keymerge.SEP.join([*path, node.name])
            if asked[shown.casefold()] > 0:
                asked[shown.casefold()] -= 1
                removed.append(shown)
                gone.extend(node.tracks)
            else:
                out.append(node)
        return out

    tree = walk(old.nodes, [])
    # what stays on the key: the tracks of the playlists left and those in no playlist
    kept = {
        key.key_path(old.root, t.path).lower() for t in [*unique_tracks(tree), *old.extra]
    }
    orphans, seen = [], set()
    for t in gone:
        where = key.key_path(old.root, t.path).lower()
        if where and where not in kept and where not in seen:
            seen.add(where)
            orphans.append(t)
    # a play history that lists a lost track would bring it back into the database
    lost = {key.key_path(old.root, t.path).lower() for t in orphans}
    history = [
        (ident, name, [t for t in tracks if key.key_path(old.root, t.path).lower() not in lost])
        for ident, name, tracks in old.history
    ]
    absent = [n for n in names if asked[n.casefold()] > 0]
    return Trim(replace(old, nodes=tree, history=history), removed, absent, orphans)

# ------------------------------------------------------------
# audio and analysis of the orphans, once the database no longer lists them. Only what the
# database named is touched: a file inside Contents, the ANLZ0000 files of its own analysis
# folder. Returns (files deleted, bytes freed, problems as lines)
def delete_files(root: str, orphans: list[Track], anlz: dict[str, str]) -> tuple[int, int, list[str]]:
    count, freed, problems = 0, 0, []

    def remove(path: str):
        nonlocal count, freed
        try:
            size = os.path.getsize(path)
            os.remove(path)
        except FileNotFoundError:
            return
        except OSError as err:
            problems.append(f"{os.path.basename(path)}: {err}")
            return
        count += 1
        freed += size

    def tidy(folder: str, stop: str):
        # empty folders go, up to the one that stays
        while os.path.normcase(folder) != os.path.normcase(stop):
            try:
                os.rmdir(folder)
            except OSError:
                return
            folder = os.path.dirname(folder)

    for t in orphans:
        usb = key.key_path(root, t.path)
        audio = key.on_disk(root, usb)
        if audio and usb.lower().startswith(AUDIO_DIR):
            remove(audio)
            tidy(os.path.dirname(audio), os.path.join(root, "Contents"))
        else:
            problems.append(f"{os.path.basename(t.path)}: outside Contents, left on the key")
        recorded = anlz.get(usb.lower(), "")
        dat = key.on_disk(root, recorded) if key.ANLZ_PATH.match(recorded) else ""
        if dat:
            folder = os.path.dirname(dat)
            try:
                names = os.listdir(folder)
            except OSError:
                names = []
            for name in names:
                if name.lower().startswith(ANLZ_PREFIX):
                    remove(os.path.join(folder, name))
            tidy(folder, os.path.join(root, "PIONEER", "USBANLZ"))
    return count, freed, problems
