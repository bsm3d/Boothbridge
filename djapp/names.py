# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Says which playlist and folder names a CDJ key can take, and gives the corrected ones.

# A key holds its names in Unicode: accents, Cyrillic, Japanese and symbols such as & or + stay. What goes is what a file
# name cannot hold (a playlist is a file too), the emoji and the characters nobody sees

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass, replace

from .i18n import tr
from .model import HISTORY, Node

# as many as the database of a key is given
LIMIT = 255
FORBIDDEN = '<>:"/\\|?*'
# the emoji blocks, then the older characters drawn as one everywhere. The CJK letters above them are not in it
_EMOJI = re.compile(
    "(?:["
    "\U0001f000-\U0001faff\U000e0020-\U000e007f\ufe0f\u20e3"
    "\u231a\u231b\u23e9-\u23ec\u23f0\u23f3\u25fd\u25fe\u2614\u2615\u2648-\u2653\u267f\u2693\u26a1\u26aa\u26ab\u26bd\u26be"
    "\u26c4\u26c5\u26ce\u26d4\u26ea\u26f2\u26f3\u26f5\u26fa\u26fd\u2705\u270a\u270b\u2728\u274c\u274e\u2753-\u2755\u2757"
    "\u2795-\u2797\u27b0\u27bf\u2b1b\u2b1c\u2b50\u2b55"
    "]\u200d?)+"  # and the joiner that makes one emoji of two
)
_HIDDEN = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
# the two joiners some scripts are written with
_JOINERS = "\u200c\u200d"
# the lists a DJ program makes for itself, never exported: those of Traktor start with *
FAVORITES = ("favorites", "favourites", "favoris")

def _hidden(c: str) -> bool:
    return c not in _JOINERS and unicodedata.category(c) in _HIDDEN

def same(a: str) -> str:
    return unicodedata.normalize("NFC", a).casefold()

# ------------------------------------------------------------
# what is wrong with a name, in a few words, "" when a key takes it
def problem(name: str) -> str:
    bad = "".join(dict.fromkeys(c for c in name if c in FORBIDDEN))
    if bad:
        return tr("{characters} not allowed", characters=" ".join(bad))
    if _EMOJI.search(name):
        return tr("Emoji")
    if any(_hidden(c) for c in name):
        return tr("Invisible character")
    if not name.strip():
        return tr("Empty name")
    return tr("Too long") if len(name) > LIMIT else ""

# "House / Techno" gives "House - Techno", a name with nothing wrong comes back as it is
def fixed(name: str, folder: bool = False) -> str:
    if not problem(name):
        return name
    s = _EMOJI.sub("", name)
    s = "".join(" " if c in "\t\r\n" else c for c in s if c in "\t\r\n" or not _hidden(c))
    s = re.sub(r"\s*:\s*", " - ", s)
    s = re.sub(r"[/\\|]+", "-", s)
    s = re.sub(r'[<>"?*]+', "", s)
    s = re.sub(r"\s+", " ", s).strip(" -")[:LIMIT].rstrip(" -")
    return s or ("Folder" if folder else "Playlist")

# the name, or name-2, name-3... when taken holds it already (as same() gives them)
def free(name: str, taken: Collection[str]) -> str:
    found, n = name, 1
    while same(found) in taken:
        n += 1
        found = f"{name[: LIMIT - len(str(n)) - 1]}-{n}"
    return found

# ------------------------------------------------------------
# The names of one level as a key takes them, in the same order: entries are (name, folder or not). The names with nothing
# wrong come first, so one corrected into the same never takes theirs
def level(entries: list[tuple[str, bool]]) -> list[str]:
    out = [""] * len(entries)
    taken: dict[bool, set[str]] = {False: set(), True: set()}
    late = []
    for i, (name, folder) in enumerate(entries):
        if problem(name) or same(name) in taken[folder]:
            late.append(i)
            continue
        out[i] = name
        taken[folder].add(same(name))
    for i in late:
        name, folder = entries[i]
        out[i] = free(fixed(name, folder), taken[folder])
        taken[folder].add(same(out[i]))
    return out

# the same tree with these names, the nodes given are not changed. renamed gets the (old, new) names
def tidy(nodes: list[Node], renamed: list[tuple[str, str]] | None = None) -> list[Node]:
    out = []
    for node, name in zip(nodes, level([(n.name, n.is_folder) for n in nodes]), strict=True):
        if renamed is not None and name != node.name:
            renamed.append((node.name, name))
        out.append(replace(node, name=name, children=tidy(node.children, renamed)))
    return out

# ------------------------------------------------------------
def reserved(name: str) -> bool:
    return name.lstrip().startswith("*") or same(name.strip()) in FAVORITES

# The tree without the lists a program makes for itself, and the names of those that held tracks. A folder that held
# nothing else goes too
def exportable(nodes: list[Node]) -> tuple[list[Node], list[str]]:
    out, left = [], []
    for node in nodes:
        if node.is_folder:
            children, names = exportable(node.children)
            left += names
            if children or not node.children:
                out.append(node if len(children) == len(node.children) and not names else replace(node, children=children))
        elif not reserved(node.name):
            out.append(node)
        elif node.tracks:
            left.append(node.name)
    return out, left

# ------------------------------------------------------------
@dataclass
class Row:
    node: Node
    name: str
    why: str

# The names to correct in a collection, those of kept left out: the user chose to keep them. The lists that are never
# exported and the play history of a key are not looked at
def check(nodes: list[Node], kept: Collection[str] = ()) -> list[Row]:
    rows = []
    for node, name in zip(nodes, level([(n.name, n.is_folder) for n in nodes]), strict=True):
        if node.uuid == HISTORY:
            continue
        if name != node.name and node.name not in kept and (node.is_folder or not reserved(node.name)):
            rows.append(Row(node, name, problem(node.name) or tr("Same name twice")))
        rows += check(node.children, kept)
    return rows

# why a name typed by the user is refused, "" when it can be used. taken: the names in the way, as same() gives them
def refused(name: str, taken: Collection[str] = (), folder: bool = False) -> str:
    name = name.strip()
    if not name:
        return tr("The name cannot be empty.")
    bad = "".join(dict.fromkeys(c for c in name if c in FORBIDDEN))
    if bad:
        return tr("A name cannot hold {characters}", characters=" ".join(bad))
    if _EMOJI.search(name):
        return tr("A name cannot hold an emoji.")
    if any(_hidden(c) for c in name):
        return tr("A name cannot hold an invisible character.")
    if len(name) > LIMIT:
        return tr("The name is too long.")
    if not folder and reserved(name):
        return tr("A playlist with this name is not exported.")
    if same(name) in taken:
        if folder:
            return tr('A folder named "{name}" already exists here.', name=name)
        return tr('A playlist named "{name}" already exists.', name=name)
    return ""
