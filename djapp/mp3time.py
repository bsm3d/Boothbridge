# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.1.0
# Fonction du fichier : Moves MP3 cue and grid positions between the timelines of Traktor, rekordbox and Mixxx and the decoded audio.

# Traktor and rekordbox count an MP3 from its tag frame and keep the encoder and decoder delay. The
# decoder used here removes both, so a usual LAME file starts 2257 samples (51 ms) earlier.
# A file without a tag frame starts at the same place in all three. Mixxx is always one frame behind the decks.
# The other formats are not concerned
# The Mixxx offset was first reported, and a fix proposed, by leo-combes (issue 1, pull request 2 of the public repository)

from __future__ import annotations

import os
from dataclasses import replace

from .model import Track
from .tagfile import find_mpeg, mpeg_header, syncsafe

DECODER_DELAY = 529
LIMIT = 1000.0  # ms, a larger lead can only come from a damaged project

# ------------------------------------------------------------
# (samples the file starts with before the audio, rate). (0, rate) without a tag frame, (0, 0) when it cannot be read.
# isfile also refuses the Windows device names: opening con.mp3 waits for the keyboard
def lead_samples(path: str) -> tuple[int, int]:
    if not path.lower().endswith(".mp3") or not os.path.isfile(path):
        return 0, 0
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            start = 0
            if len(head) == 10 and head[:3] == b"ID3":
                start = 10 + syncsafe(head[6:10]) + (10 if head[5] & 0x10 else 0)
            first = find_mpeg(f, start)
            if first is None:
                return 0, 0
            f.seek(first)
            frame = f.read(220)
    except OSError:
        return 0, 0
    _version, _layer, _bitrate, rate, samples, _mono = mpeg_header(frame[:4])
    for tag in (b"Xing", b"Info"):
        i = frame.find(tag)
        if not 0 <= i < 40 or len(frame) < i + 8:
            continue
        flags = frame[i + 7]
        at = i + 8 + 4 * (flags & 1) + 2 * (flags & 2) + 25 * (flags & 4) + (flags & 8) // 2
        lame = frame[at : at + 24]
        # the decoder trusts the encoder delay only when the encoder wrote its name
        delay = (lame[21] << 4) | (lame[22] >> 4) if len(lame) == 24 and lame[0] else 0
        return samples + DECODER_DELAY + delay, rate
    return 0, rate

# the same in seconds
def lead_seconds(path: str) -> float:
    samples, rate = lead_samples(path)
    return samples / rate if samples else 0.0

# ----------------------------------------------------------------
# the positions just read from Traktor, brought onto the decoded audio. lead remembers what was removed, so an
# export gives the same numbers back even when the file is no longer there. A track read without positions (folder,
# playlist file) gets its lead too: the cues placed later on its waveform are on the decoded audio
def to_audio(t: Track):
    if t.lead:
        return
    samples, rate = lead_samples(t.path)
    if rate:
        t.samplerate = rate
    if not samples:
        return
    t.lead = samples * 1000 / rate
    for c in t.cues:
        c.start = max(0.0, c.start - t.lead)
    if t.grid is not None:
        t.grid -= t.lead
        # a first beat before the audio moves to the next bar, the grid stays the same
        if t.grid < 0:
            t.grid = t.grid + 240000 / t.bpm if t.bpm > 0 else 0.0
            t.grid = max(0.0, t.grid)

# ------------------------------------------------------
# a copy with the positions Traktor and rekordbox expect. A cue at 0 is the start of the file and stays there
def to_decks(t: Track) -> Track:
    if not 0 < t.lead <= LIMIT:
        return t
    cues = [replace(c, start=round(c.start + t.lead, 6) if c.start > 0 else c.start) for c in t.cues]
    grid = t.grid
    if grid is not None:
        grid += t.lead
        bar = 240000 / t.bpm if t.bpm > 0 else 0.0
        if bar and 0 <= round(grid - bar, 6) < t.lead:
            grid -= bar
        grid = round(grid, 6)
    return replace(t, cues=cues, grid=grid, lead=0.0)

# ------------------------------------------------------------
# Mixxx always drops the first frame, tag or not, and keeps the delays: one frame behind the decks, in ms
def frame_ms(rate: int) -> float:
    return (1152 if rate >= 32000 else 576) * 1000 / rate

# the cues just read from Mixxx, brought onto the decoded audio
def from_mixxx(t: Track):
    if t.lead:
        return
    samples, rate = lead_samples(t.path)
    if not rate:
        return
    t.lead = samples * 1000 / rate
    shift = frame_ms(rate) - t.lead
    for c in t.cues:
        # 0 is the start of the file for every program
        if c.start > 0:
            c.start = max(0.0, c.start + shift)

# what to add to a position for Mixxx. The frame is dropped whatever program the cues come from
def mixxx_shift(t: Track) -> float:
    lead = t.lead if 0 < t.lead <= LIMIT else 0.0
    rate = (t.samplerate or 44100) if lead else lead_samples(t.path)[1]
    return lead - frame_ms(rate) if rate else 0.0
