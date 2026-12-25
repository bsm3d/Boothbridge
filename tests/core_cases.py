# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.3
# Fonction du fichier : Fixed inputs for the native core, whose outputs are compared with the SHA-256 recorded in core_prints.json.

# The prints were taken on 2026-12-21 from the Python writers, before they left the program: the core must keep giving those bytes.
# Everything here is made of random.Random().random() and of literal numbers, so the inputs are the same on every computer.

from __future__ import annotations

import hashlib
import random

import numpy as np
from djapp.analysis import Bands
from djapp.export.cdj import reference
from djapp.export.cdj.pdbwrite import Item
from djapp.model import CUE, LOAD, LOOP, Cue, Node, Track

TODAY = "2026-10-16"
WORDS = ("Night", "Röyksopp", "中文", "العربية", "Café", "\U0001F3A7 mix", "a", "It's", "x" * 126, "y" * 127, "é" * 90, "Tab\there", "")
EXTENSIONS = (".mp3", ".MP3", ".m4a", ".flac", ".wav", ".aif", ".aiff", ".ogg", "")
# second order sections of the low and the high band, at two rates (scipy.signal.butter)
SOS = {
    11025: (
        (0.0030028859801922276, 0.006005771960384455, 0.0030028859801922276, 1.0, -1.8391167973252027, 0.8511283412459717),
        (0.3370006890204033, -0.6740013780408066, 0.3370006890204033, 1.0, -0.17124139038429184, 0.17676136569732126)),
    12000: (
        (0.0025505351585362918, 0.0051010703170725836, 0.0025505351585362918, 1.0, -1.852146485395936, 0.8623486260300812),
        (0.3739778801690636, -0.7479557603381272, 0.3739778801690636, 1.0, -0.30756635979220975, 0.18834516088404465)),
}


# ------------------------------------------------------------
class Dice(random.Random):
    def int(self, low: int, high: int) -> int:
        return low + int(self.random() * (high - low + 1))

    def pick(self, values):
        return values[self.int(0, len(values) - 1)]

    def name(self) -> str:
        return " ".join(self.pick(WORDS) for _ in range(self.int(0, 3))).strip()[:255]


# what analysis.Audio gives the writer, with columns that are multiples of 1/1024
class Sound:
    def __init__(self, seed: int, columns: int, ok: bool = True, level: float = 1.0):
        self.ok, self.seed, self.level, self.frames = ok, seed, level, columns * 294
        self.fine = [np.zeros(columns, dtype=np.float32)] * 3

    def at(self, n: int) -> Bands:
        if not self.ok:
            z = np.zeros(n, dtype=np.float32)
            return Bands(self.frames, z, z, z)
        dice = Dice(self.seed * 100_003 + n)
        rows = [np.array([dice.int(0, 1024) / 1024 * self.level for _ in range(n)], dtype=np.float32) for _ in range(3)]
        return Bands(self.frames, *rows)


# ------------------------------------------------------------
def track(dice: Dice, n: int) -> Track:
    cues = []
    for slot in range(dice.int(0, 10)):
        length = dice.random() * 9000 if dice.random() < 0.4 else 0.0
        cues.append(Cue(dice.name(), dice.pick((CUE, LOOP, LOAD)), dice.random() * 200_000 - 500, max(length, 600.0) if length else 0.0,
                        slot if dice.random() < 0.6 else -1, dice.pick(("", "#FF0000", "#12ab9F", "#3CEB50", "bad", "#FF1E8C5A"))))
    return Track(
        title=dice.name(), artist=dice.name(), album=dice.name(), album_artist=dice.name(), genre=dice.name(), label=dice.name(),
        comment=dice.name() * 3, remixer=dice.name(), composer=dice.name(), path=f"/music/{n}.wav", audio_id=f"id{n}",
        bitrate=dice.int(0, 1411), samplerate=dice.pick((0, 44100, 48000, 96000)), duration=dice.random() * 900,
        bpm=dice.pick((0.0, 120.0, 128.005, 174.995, dice.random() * 200)), key=dice.pick((None, dice.int(0, 23))), rating=dice.int(0, 5),
        plays=dice.int(0, 65535), color=dice.int(0, 8), year=dice.int(0, 2030), track_no=dice.int(0, 99), disc_no=dice.int(0, 9),
        added=dice.pick(("", "2024-05-17")), cues=cues, grid=dice.pick((None, 0.0, dice.random() * 5000 - 900)),
    )


def items(dice: Dice, count: int) -> list[Item]:
    return [Item(track(dice, i), i, f"/Contents/{dice.name() or 'a'}/{i}{dice.pick(EXTENSIONS)}", f"/PIONEER/USBANLZ/P{i % 128:03X}/{i:08X}/ANLZ0000.DAT",
                 dice.int(0, 2**32 - 1), dice.pick((0, dice.int(1, 40)))) for i in range(1, count + 1)]


def tree(dice: Dice, tracks: list[Track], depth: int = 0) -> list[Node]:
    out = []
    for _ in range(dice.int(1, 4)):
        if depth < 3 and dice.random() < 0.4:
            out.append(Node("folder", dice.name(), children=tree(dice, tracks, depth + 1)))
        else:
            out.append(Node("playlist", dice.name(), tracks=[dice.pick(tracks) for _ in range(dice.int(0, 30))] if tracks else []))
    return out


def noise(seed: int, count: int) -> np.ndarray:
    dice = Dice(seed)
    return np.array([dice.int(-32768, 32767) / 32768 for _ in range(count)], dtype=np.float32)


# ------------------------------------------------------------
# the fixed pages of the file (day, column beside the title, categories, sorts), the choices that change them
FIXED = (
    (TODAY, "", "", ""),
    ("2000-01-01", "", "KEY,BPM,PLAYLIST", ""),
    (TODAY, "ALBUM", "", "ALBUM,ARTIST"),
    (TODAY, "KEY", "PLAYLIST,GENRE", "TITLE"),
    ("1999-12-31", "BPM", "ARTIST,ALBUM,TRACK", "BPM,ALPHABET,ARTIST"),
)


# name -> the bytes the engine gives for it. The engine has pdb(items, nodes, today, static, history), pages(tables, static, shifted),
# fixed(day, column, categories, sorts) (its pages by table),
# anlz(track, path, sound), fold(samples, channels), bands(samples, low, high, columns) and phases(flux, bits, bins, steps)
def outputs(engine):
    static = reference._table_pages(TODAY)
    for n, count in enumerate((0, 1, 2, 17, 60, 300, 700)):
        dice = Dice(n)
        rows = items(dice, count)
        nodes = tree(dice, [i.track for i in rows]) if n else []
        lists = [(i, dice.name()) for i in range(1, dice.int(1, 4))]
        plays = [(dice.int(1, max(1, count)), ident, p) for ident, _ in lists for p in range(1, dice.int(1, 400))]
        yield f"pdb {count} tracks", engine.pdb(rows, nodes, TODAY, static, (lists, plays) if n % 2 else None)
    for n in range(4):
        dice = Dice(100 + n)
        tables = {t: [bytes(dice.int(0, 255) for _ in range(4 * dice.int(2, 40))) for _ in range(dice.int(1, 900))] for t in (0, 2, 7, 8)}
        yield f"pages {n}", engine.pages(tables, static if n % 2 else {}, {0, 2, 3})
    for n, args in enumerate(FIXED):
        found = engine.fixed(*args)
        yield f"fixed {n}", b"".join(found[t] for t in sorted(found))
    for n in range(24):
        dice = Dice(200 + n)
        t = track(dice, n)
        sound = Sound(n, dice.int(1, 4000), ok=n % 6 != 5, level=dice.pick((0.0, 0.004, 0.5, 1.0)))
        dat, ext = engine.anlz(t, f"/Contents/{dice.name()}/{n}.wav", sound)
        yield f"anlz {n}", len(dat).to_bytes(8, "big") + dat + ext
    for n, channels in enumerate((1, 2, 3, 6)):
        yield f"fold {channels}", engine.fold(noise(300 + n, 10_007), channels).tobytes()
    for rate, (low, high) in SOS.items():
        for columns in (1, 7, 100, 1500, 20_011, 20_012):
            got = engine.bands(noise(rate, 20_011), low, high, columns)
            yield f"bands {rate} {columns}", b"".join(np.asarray(b, dtype=np.float32).tobytes() for b in got)
        yield f"bands {rate} silent", b"".join(np.asarray(b, dtype=np.float32).tobytes() for b in engine.bands(np.zeros(5000, dtype=np.float32), low, high, 300))
    for n, bins in enumerate((96, 96, 96, 50)):
        dice = Dice(400 + n)
        flux = np.array([dice.random() for _ in range(5_003)], dtype=np.float64)
        yield f"phases {n}", engine.phases(flux, 36, bins, [dice.int(2**30, 2**37) for _ in range((121, 41, 3, 6)[n])]).tobytes()


def prints(engine) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in outputs(engine)}
