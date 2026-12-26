# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Moves MP3 and AAC cue and grid positions between the timelines of Traktor, rekordbox, Mixxx and VirtualDJ and the decoded audio.

# Traktor and rekordbox count an MP3 from its tag frame and keep the encoder and decoder delay. The
# decoder used here removes both, so a usual LAME file starts 2257 samples (51 ms) earlier.
# A file without a tag frame starts at the same place in all three. Mixxx is always one frame behind the decks.
# An AAC file in an MP4 container (M4A) is counted by Traktor from another start too, see aac_lead: its lead is
# often negative, the decks start after the decoded audio. AIFF, FLAC, WAV and ALAC start at the same place everywhere:
# measured against a Traktor collection, 0 to 2 ms on 83 files
# VirtualDJ and Engine DJ start where the decoder used here starts, with exceptions: see kept_delay and engine_shift
# The Mixxx offset was first reported, and a fix proposed, by leo-combes (issue 1, pull request 2 of the public repository)

from __future__ import annotations

import os
from dataclasses import replace

from . import mp4
from .model import Track
from .tagfile import find_mpeg, mpeg_header, syncsafe

DECODER_DELAY = 529
# samples a player drops at the start of an AAC track that says nothing of its own start (Apple, technical note 2258)
AAC_TRIM = 2112
LIMIT = 1000.0  # ms, a larger lead can only come from a damaged project

# ------------------------------------------------------------
# (samples, rate) of an MP4 file, (0, rate) for another codec than AAC (ALAC), (0, 0) when it cannot be read.
# The decoder used here drops what the edit list says, nothing for most files. Traktor drops 2112 samples less that
# amount. Measured on a collection of Traktor 3.11.1: its grid is 47 ms before the beat of the decoded audio on the files
# without an edit (8 files), 45 ms after it on those whose edit drops 2048 samples (2 files). No other value was met in
# a file that could be measured, and rekordbox was not measured: it is taken to count as Traktor does, as for an MP3
def aac_lead(path: str) -> tuple[int, int]:
    track = mp4.sound_of(path)
    if track is None:
        return 0, 0
    if track.codec != b"mp4a":
        return 0, track.rate
    return track.dropped - max(0, AAC_TRIM - track.dropped), track.rate

# (samples the decks count before the audio decoded here, rate): the tag frame and the delays of an MP3, the start of
# an AAC file (often negative). (0, rate) without a tag frame, (0, 0) when it cannot be read.
# isfile also refuses the Windows device names: opening con.mp3 waits for the keyboard
def lead_samples(path: str) -> tuple[int, int]:
    if path.lower().endswith(mp4.EXT):
        return aac_lead(path)
    return mp3_lead(path)[:2]

# the same for an MP3, and whether the tag frame names its encoder
def mp3_lead(path: str) -> tuple[int, int, bool]:
    if not path.lower().endswith(".mp3") or not os.path.isfile(path):
        return 0, 0, False
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            start = 0
            if len(head) == 10 and head[:3] == b"ID3":
                start = 10 + syncsafe(head[6:10]) + (10 if head[5] & 0x10 else 0)
            first = find_mpeg(f, start)
            if first is None:
                return 0, 0, False
            f.seek(first)
            frame = f.read(220)
    except OSError:
        return 0, 0, False
    _version, _layer, _bitrate, rate, samples, _mono = mpeg_header(frame[:4])
    for tag in (b"Xing", b"Info"):
        i = frame.find(tag)
        if not 0 <= i < 40 or len(frame) < i + 8:
            continue
        flags = frame[i + 7]
        at = i + 8 + 4 * (flags & 1) + 2 * (flags & 2) + 25 * (flags & 4) + (flags & 8) // 2
        lame = frame[at : at + 24]
        # the decoder trusts the encoder delay only when the encoder wrote its name
        named = len(lame) == 24 and bool(lame[0])
        delay = (lame[21] << 4) | (lame[22] >> 4) if named else 0
        return samples + DECODER_DELAY + delay, rate, named
    return 0, rate, False

# the same in seconds
def lead_seconds(path: str) -> float:
    samples, rate = lead_samples(path)
    return samples / rate if samples else 0.0

# attention -> bug = the positions of a file missing when its track was read were never put on its audio: found later, an MP3
# had its cues and its grid 51 ms late. The program they come from is kept until sources.settle can move them
def waits(t: Track, program: str) -> bool:
    if not t.path.lower().endswith((".mp3", *mp4.EXT)) or os.path.isfile(t.path):
        return False
    if t.cues or t.grid is not None:
        t.counted_by = program
    return True

# ----------------------------------------------------------------
# the positions just read from Traktor, brought onto the decoded audio. lead remembers what was removed, so an
# export gives the same numbers back even when the file is no longer there. A track read without positions (folder,
# playlist file) gets its lead too: the cues placed later on its waveform are on the decoded audio
def to_audio(t: Track):
    if t.lead or waits(t, "decks"):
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
# a copy with the positions Traktor and rekordbox expect. A cue at 0 is the start of the file and stays there.
# With a negative lead (AAC) the decks start after the decoded audio: a cue in the part they drop goes to 0, a first
# beat there moves to the next bar
def to_decks(t: Track) -> Track:
    if not t.lead or abs(t.lead) > LIMIT:
        return t
    cues = [replace(c, start=max(0.0, round(c.start + t.lead, 6)) if c.start > 0 else c.start) for c in t.cues]
    grid = t.grid
    if grid is not None:
        grid += t.lead
        bar = 240000 / t.bpm if t.bpm > 0 else 0.0
        if grid < 0:
            grid = grid + bar if bar else 0.0
        elif t.lead > 0 and bar and 0 <= round(grid - bar, 6) < t.lead:
            grid -= bar
        grid = round(grid, 6)
    return replace(t, cues=cues, grid=grid, lead=0.0)

# ------------------------------------------------------------
# Mixxx always drops the first frame, tag or not, and keeps the delays: one frame behind the decks, in ms
def frame_ms(rate: int) -> float:
    return (1152 if rate >= 32000 else 576) * 1000 / rate

# the cues just read from Mixxx, brought onto the decoded audio. On an AAC file Mixxx does not apply the edit list
# (measured on Mixxx 2.6.0 for Windows, each file beside a WAV of what the decoder here gives: 0.0 ms on 3 files
# without an edit, 2051 samples later on a file whose edit drops 2048; a second such file, 71 ms, had two different
# tempos). The MP3 rule was measured the same way: 25.0, -26.1 and 11.2 ms for the three kinds of tag frame
def from_mixxx(t: Track):
    aac = t.path.lower().endswith(mp4.EXT)
    if t.lead or not (aac or t.path.lower().endswith(".mp3")) or waits(t, "mixxx"):
        return
    samples, rate = lead_samples(t.path)
    if not rate:
        return
    t.lead = samples * 1000 / rate
    shift = -edit_ms(t.path) if aac else frame_ms(rate) - t.lead
    for c in t.cues:
        # 0 is the start of the file for every program
        if c.start > 0:
            c.start = max(0.0, c.start + shift)

# what to add to a position for Mixxx. The frame is dropped whatever program the cues come from
def mixxx_shift(t: Track) -> float:
    if t.path.lower().endswith(mp4.EXT):
        return edit_ms(t.path)
    if not t.path.lower().endswith(".mp3"):
        return 0.0
    lead = t.lead if 0 < t.lead <= LIMIT else 0.0
    rate = (t.samplerate or 44100) if lead else lead_samples(t.path)[1]
    return lead - frame_ms(rate) if rate else 0.0

# ms the edit list of an AAC file drops at its start in the decoder used here, 0 for any other file
def edit_ms(path: str) -> float:
    track = mp4.sound_of(path)
    return track.dropped * 1000 / track.rate if track and track.codec == b"mp4a" and track.rate else 0.0

# ms VirtualDJ and Engine DJ count after the decoded audio on an MP3. Both start where the decoder used here starts,
# except on an MP3 whose tag frame does not name its encoder: there they keep the decoder delay (529 samples, 12 ms).
# Measured on VirtualDJ 2026 (8.5) and Engine DJ 5.4.0, each file beside a WAV of what the decoder here gives, by the
# grid the program finds in both: 0.0 ms on MP3 with a named tag frame (3 files), MP3 without a tag frame (3) and
# AIFF (2); on the unnamed ones (3 files) 11.6, 12.0 and 15.7 ms in VirtualDJ, 13.4, 12.3 and 11.1 ms in Engine DJ
def kept_delay(path: str) -> float:
    lead, rate, named = mp3_lead(path)
    return DECODER_DELAY * 1000 / rate if lead and not named else 0.0

# what VirtualDJ counts after the decoded audio, in ms. On AAC it counts as the decoder here, edit list or not (4 files)
def vdj_shift(path: str) -> float:
    return kept_delay(path)

# the same for Engine DJ. On an AAC file it drops what the edit list says once more: nothing on the files without an
# edit (3 files, 0.0 ms), 46.4 and 51.6 ms before the decoded audio on the two files whose edit drops 2048 samples
def engine_shift(path: str) -> float:
    return kept_delay(path) - edit_ms(path)

# the positions just read from VirtualDJ or Engine DJ, brought onto the decoded audio
def from_vdj(t: Track):
    if not waits(t, "vdj"):
        move(t, vdj_shift(t.path))

def from_engine(t: Track):
    if not waits(t, "engine"):
        move(t, engine_shift(t.path))

# a first beat that goes before the audio moves to the next bar, as in to_audio
def move(t: Track, shift: float):
    if not shift:
        return
    for c in t.cues:
        # 0 is the start of the file for every program
        if c.start > 0:
            c.start = max(0.0, c.start - shift)
    if t.grid is not None:
        was = t.grid
        t.grid -= shift
        if was >= 0 > t.grid:
            t.grid = max(0.0, t.grid + 240000 / t.bpm) if t.bpm > 0 else 0.0
