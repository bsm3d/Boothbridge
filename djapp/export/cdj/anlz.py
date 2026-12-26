# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Prepares the ANLZ0000.DAT and .EXT analysis files of a CDJ export: folder, waveforms and cue colours, handed to the native core that writes them.

# The sections are written by core/anlz.inc and core/anlz_build.inc, from rekordbox exports checked against the track content.
# Left out on purpose: PQT2, PSSI and .2EX (newest players only).

from __future__ import annotations

import struct

from ... import native
from ...analysis import Audio
from ...model import FADE_IN, FADE_OUT, Cue, Track
from ...sources.rbxml import RB_COLORS
from ..rbxml import HOT_RGB

# tempo is BPM x 100 in 16 bits
MAX_BPM = 655.35

# detail wave: 150 columns per second
DETAIL_PER_SECOND = 150
PREVIEW_COLUMNS = 400
TINY_COLUMNS = 100
COLOR_PREVIEW_COLUMNS = 1200

MAX_HOT_CUES = 8

# --------------------------------------------------------
# Folder rekordbox picks: hash of the track path, one UTF-16 unit at a time, and the
# players look there first. On a collision the next number is tried, hence `used`.
FOLDER_COUNT = 200003

def _folder_hash(usb_path: str) -> int:
    acc = 0
    raw = usb_path.encode("utf-16-le", "surrogatepass")
    # attention -> bug = an emoji in a file name counted for one unit, it is two: the folder was not the one looked for
    for (unit,) in struct.iter_unpack("<H", raw):
        acc = ((acc * 0x5BC9 + unit) * 0x93B5 + unit) & 0xFFFFFFFF
    return acc

# the P0xx parent folder is seven bits picked out of the folder number
def _parent_number(num: int) -> int:
    return (
        (num & 1)
        | (num >> 1 & 2)
        | (num >> 4 & 4)
        | (num >> 4 & 8)
        | (num >> 5 & 0x10)
        | (num >> 8 & 0x20)
        | (num >> 10 & 0x40)
    )

def anlz_dir(usb_path: str, used: set[str] | None = None) -> str:
    start = _folder_hash(usb_path)
    for step in range(FOLDER_COUNT):
        num = (start + step) % FOLDER_COUNT
        folder = f"/PIONEER/USBANLZ/P{_parent_number(num):03X}/{num:08X}"
        if used is None:
            return folder
        if folder not in used:
            used.add(folder)
            return folder
    raise ValueError(
        "Too many tracks: Pioneer analysis directory allocation is exhausted"
    )

def _detail_wave(track: Track, audio: Audio):
    if audio.ok:
        columns = len(audio.fine[0])
    else:
        columns = round(track.duration * DETAIL_PER_SECOND)
    return audio.at(columns)

# --------------------------------------------------------
# The 62 hot cue colours of a CDJ, in palette grid order. The code in the file is
# index + 1 (0 = old default, green). A colour outside this table is not shown, so the
# nearest entry is used.
HOT_PALETTE = [
    0x305AFF,
    0x5073FF,
    0x508CFF,
    0x50A0FF,
    0x50B4FF,
    0x50B0F2,
    0x50AEE8,
    0x45ACDB,
    0x00E0FF,
    0x19DAF0,
    0x32D2E6,
    0x21B4B9,
    0x20AAA0,
    0x1FA392,
    0x19A08C,
    0x14A584,
    0x14AA7D,
    0x10B176,
    0x30D26E,
    0x37DE5A,
    0x3CEB50,
    0x28E214,
    0x7DC13D,
    0x8CC832,
    0x9BD723,
    0xA5E116,
    0xA5DC0A,
    0xAAD208,
    0xB4C805,
    0xB4BE04,
    0xBAB404,
    0xC3AF04,
    0xE1AA00,
    0xFFA000,
    0xFF9600,
    0xFF8C00,
    0xFF7500,
    0xE0641B,
    0xE0461E,
    0xE0301E,
    0xE02823,
    0xE62828,
    0xFF376F,
    0xFF2D6F,
    0xFF127B,
    0xF51E8C,
    0xEB2DA0,
    0xE637B4,
    0xDE44CF,
    0xDE448D,
    0xE630B4,
    0xE619DC,
    0xE600FF,
    0xDC00FF,
    0xCC00FF,
    0xB432FF,
    0xB93CFF,
    0xC542FF,
    0xAA5AFF,
    0xAA72FF,
    0x8272FF,
    0x6473FF,
]

# attention -> bug = the colours of HOT_PALETTE went after the code, rekordbox writes these.
# The RGB after the code (0 to 64) is rekordbox's device palette (docs/reference/usb-export-db.md, Cue record tables), a hue ramp. Codes 1 to 62 follow HOT_PALETTE's order.
DEVICE_PALETTE = [
    0x000000,
    0x0000FF,
    0x001CFF,
    0x0038FF,
    0x0054FF,
    0x0070FF,
    0x008CFF,
    0x00A8FF,
    0x00C4FF,
    0x00E0FF,
    0x00FFFF,
    0x00FFE8,
    0x00FFD1,
    0x00FFBA,
    0x00FFA3,
    0x00FF8C,
    0x00FF75,
    0x00FF5E,
    0x00FF47,
    0x00FF30,
    0x00FF1A,
    0x00FF00,
    0x1AFF00,
    0x33FF00,
    0x4DFF00,
    0x66FF00,
    0x80FF00,
    0x99FF00,
    0xB3FF00,
    0xCCFF00,
    0xE6FF00,
    0xFFFF00,
    0xFFE800,
    0xFFD100,
    0xFFBA00,
    0xFFA300,
    0xFF8C00,
    0xFF7500,
    0xFF5E00,
    0xFF4700,
    0xFF3000,
    0xFF1A00,
    0xFF0000,
    0xFF0017,
    0xFF002E,
    0xFF0045,
    0xFF005C,
    0xFF0073,
    0xFF008A,
    0xFF00A1,
    0xFF00B8,
    0xFF00CF,
    0xFF00E6,
    0xFF00FF,
    0xE600FF,
    0xCC00FF,
    0xB300FF,
    0x9900FF,
    0x8000FF,
    0x6600FF,
    0x4D00FF,
    0x3300FF,
    0x1A00FF,
    0x000000,
    0xFFFFFF,
]

def _rgb_parts(value: int) -> tuple[int, int, int]:
    return value >> 16 & 255, value >> 8 & 255, value & 255

# squared distance, first wins on a tie
def nearest(rgb: tuple[int, int, int], palette) -> int:
    def distance(index: int) -> int:
        candidate = _rgb_parts(palette[index])
        return sum((a - b) ** 2 for a, b in zip(rgb, candidate, strict=True))

    return min(range(len(palette)), key=distance)

# (palette code, 0xRRGGBB): the cue's own #RRGGBB or the slot default, snapped to the palette.
# A cue read from a key keeps its code and colour while its colour is unchanged, since this palette would move rekordbox's own codes.
def hot_color(c: Cue) -> tuple[int, int]:
    wanted = HOT_RGB[c.hotcue % 8]
    text = c.color.lstrip("#")
    if len(text) in (6, 8):
        try:
            wanted = _rgb_parts(int(text[-6:], 16))
        except ValueError:
            pass
    kept = c.palette if isinstance(c.palette, int) and 0 < c.palette <= 0xFFFFFFFF else 0
    if kept >> 24 and _rgb_parts(kept & 0xFFFFFF) == wanted:
        return kept >> 24, kept & 0xFFFFFF
    # the code whose shown or written colour is the nearest: a colour read back from a key
    # (the written one) finds its own code again
    code = nearest(wanted, HOT_PALETTE + DEVICE_PALETTE[1:63]) % len(HOT_PALETTE) + 1
    return code, DEVICE_PALETTE[code]

# (rekordbox colour id, word = palette code << 24 | 0xRRGGBB), memory cues (0, 0). The native core unpacks the word itself.
def cue_color(c: Cue) -> tuple[int, int]:
    if c.hotcue < 0:
        return 0, 0
    code, rgb = hot_color(c)
    known = [int(h, 16) for h in RB_COLORS]
    # from the colour shown for the code, as before the device palette
    shown = HOT_PALETTE[code - 1] if 1 <= code <= len(HOT_PALETTE) else rgb
    color_id = nearest(_rgb_parts(shown), known) + 1
    return color_id, code << 24 | rgb

# the player has pads A to H only: a slot past H has nowhere to go, and the key reader drops it
def hot_cues(t: Track) -> list[Cue]:
    return [c for c in t.hot_cues() if c.hotcue < MAX_HOT_CUES][:MAX_HOT_CUES]

# a player has cues and loops only: a fade is written as a cue, and never as a loop
def _native_cue(c: Cue):
    return c.hotcue, c.start, 0.0 if c.kind in (FADE_IN, FADE_OUT) else c.length, c.name.strip(), *cue_color(c)

# (DAT, EXT). A track without a grid, or without a tempo, goes with no beat
def build(t: Track, usb_path: str, audio: Audio) -> tuple[bytes, bytes]:
    if t.grid is not None and t.bpm > MAX_BPM:
        raise ValueError("CDJ beat grids support at most 655.35 BPM")
    detail = _detail_wave(t, audio)
    return native.anlz_build(
        usb_path,
        t.bpm if t.grid is not None and t.bpm > 0 else 0.0,
        t.duration,
        t.grid or 0.0,
        detail.frames,
        [_native_cue(c) for c in hot_cues(t)],
        [_native_cue(c) for c in t.memory_cues()],
        [
            detail,
            audio.at(PREVIEW_COLUMNS),
            audio.at(TINY_COLUMNS),
            audio.at(COLOR_PREVIEW_COLUMNS),
        ],
    )
