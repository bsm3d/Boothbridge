# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.2
# Fonction du fichier : Gives the tests one section at a time of the analysis files the native core writes, and puts sections back into a file.

import struct

import numpy as np
from djapp.analysis import Bands
from djapp.export.cdj import anlz
from djapp.model import Track


# ------------------------------------------------------------
class Silence:
    ok = True

    def __init__(self):
        self.fine = [np.zeros(150)]

    def at(self, count):
        values = np.zeros(count, dtype=np.float32)
        return Bands(44100, values, values, values)


# the sections of a file with their name, header included
def split(data: bytes) -> list[tuple[bytes, bytes]]:
    out, at = [], 28
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 8)[0]
        out.append((data[at : at + 4], data[at : at + size]))
        at += size
    return out


def pmai(sections) -> bytes:
    body = b"".join(sections)
    return b"PMAI" + struct.pack(">IIIIII", 28, 28 + len(body), 1, 0x10000, 0x10000, 0) + body


def section(track: Track, name: bytes, audio=None, path: str = "/Contents/a.wav") -> bytes:
    for data in anlz.build(track, path, audio or Silence()):
        for found, raw in split(data):
            if found == name:
                return raw
    raise AssertionError(f"no {name} section")


# hot cues then memory cues, without (DAT) or with (EXT) their names and colours
def cue_lists(track: Track, ext: bool) -> list[bytes]:
    data = anlz.build(track, "/Contents/a.wav", Silence())[1 if ext else 0]
    return [raw for name, raw in split(data) if name == (b"PCO2" if ext else b"PCOB")]


def ppth(path: str) -> bytes:
    return section(Track(), b"PPTH", path=path)


def pqtz(track: Track) -> bytes:
    return section(track, b"PQTZ")


# (beat in bar 1 to 4, time in ms)
def beats(track: Track) -> list[tuple[int, int]]:
    raw = pqtz(track)
    return [struct.unpack_from(">HxxI", raw, 24 + 8 * i) for i in range(struct.unpack_from(">I", raw, 20)[0])]
