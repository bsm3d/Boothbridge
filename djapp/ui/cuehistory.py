# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.0
# Fonction du fichier : Undo and redo history of cue edits per track, shared by the player and the cue timeline.

from __future__ import annotations

from ..model import Cue, Track

DEPTH = 100  # steps kept per track
TRACKS = 32  # tracks whose history is kept

_hist: dict[int, tuple[Track, list, list]] = {}  # id(track) -> (track, undo, redo)
_edits: dict[int, int] = {}  # id(track) -> edits recorded so far

# Edit counter, unchanged by undo/redo so windows can distinguish new edits
def edits(t: Track) -> int:
    return _edits.get(id(t), 0)

# attention -> bug = the palette code of a hot cue read from a key was not kept, an undo turned its colour into the nearest one
def snap(t: Track) -> tuple:
    cues = tuple((c.name, c.kind, c.start, c.length, c.hotcue, c.color, c.palette) for c in t.cues)
    return cues, t.bpm, t.grid

# ----------------------------------------
def _entry(t: Track):
    e = _hist.pop(id(t), None) or (t, [], [])
    _hist[id(t)] = e  # Reinsertion keeps the most recently used track last.
    while len(_hist) > TRACKS:
        _edits.pop(id(_hist.pop(next(iter(_hist)))[0]), None)
    return e

# ----------------------------------------------------------
# call with snap(t) taken before an edit; unchanged timing states are ignored
def record(t: Track, before: tuple):
    if before == snap(t):
        return
    _, undo, redo = _entry(t)
    undo.append(before)
    del undo[:-DEPTH]
    redo.clear()
    _edits[id(t)] = edits(t) + 1

# call right before an edit, when the whole edit happens after it
def mark(t: Track):
    _, undo, redo = _entry(t)
    now = snap(t)
    if not undo or undo[-1] != now:
        undo.append(now)
        del undo[:-DEPTH]
        _edits[id(t)] = edits(t) + 1
    redo.clear()

# ----------------------------------------------------------
# A cue that the step does not change stays the same object: the loop that runs, the selection and the pad that is
# lit point to it.
# attention -> bug = every cue was made again: an undo of anything else switched the running loop off
def _restore(t: Track, state: tuple):
    cues, t.bpm, t.grid = state
    now = snap(t)[0]
    if cues == now:
        return
    left = list(zip(now, t.cues, strict=True))
    out = []
    for values in cues:
        at = next((i for i, (v, _c) in enumerate(left) if v == values), None)
        if at is None:
            n, k, s, ln, h, c, p = values
            out.append(Cue(name=n, kind=k, start=s, length=ln, hotcue=h, color=c, palette=p))
        else:
            out.append(left.pop(at)[1])
    t.cues[:] = out

# --------------------------------------------------------
def undo(t: Track) -> bool:
    _, u, r = _entry(t)
    if not u:
        return False
    r.append(snap(t))
    _restore(t, u.pop())
    return True

# ------------------------------------------------------------------
def redo(t: Track) -> bool:
    _, u, r = _entry(t)
    if not r:
        return False
    u.append(snap(t))
    _restore(t, r.pop())
    return True
