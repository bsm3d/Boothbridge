# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Decodes audio and gives the three-band waveform overviews of a track, computed by the native core.

# Traktor already did the musical analysis (bpm, grid, key, cues): only the waveforms need the audio.
# Three bands per column: low < 200 Hz < mid < 2500 Hz < high, peaks normalised on the whole track.
# The fine resolution (150 columns per second, what the players scroll) is computed once; the overviews (1200, 400, 100) come from it.

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache

from . import native
from .export.manifest import Cancelled
from .mp3time import lead_samples

log = logging.getLogger(__name__)

try:
    import numpy as np
    import soundfile as sf
    from scipy.signal import butter

    HAVE_AUDIO = True
except ImportError:
    HAVE_AUDIO = False

DETAIL = 150  # columns per second

# ------------------------------------------------------------
@dataclass
class Bands:
    frames: int  # sample count at the file rate, PVBR wants it
    low: np.ndarray
    mid: np.ndarray
    high: np.ndarray

    def __len__(self):
        return len(self.low)

# --------------------------------------------------------------
@lru_cache(maxsize=8)
def filters(rate: int):
    # a file at 11 kHz is 2.7 kHz once folded, the cut-offs must stay under Nyquist
    top = rate * 0.45
    return (
        butter(2, min(200, top), "lowpass", fs=rate, output="sos"),
        butter(2, min(2500, top), "highpass", fs=rate, output="sos"),
    )

# quarter rate (11 kHz for a CD rip) is plenty for a picture of the sound
FOLD = 4

# --------------------------------------------------------
# average FOLD frames across channels into reduced-rate mono
def fold(y, ch: int):
    return native.fold(y, FOLD * ch)

BLOCK = 1 << 16  # frames, a multiple of FOLD
QT_STALL_MS = 20000  # a decoder that gives nothing for this long is given up
MAX_FRAMES = 384000 * 3600 * 24  # a day at the highest rate: more is a damaged header
CANCEL_MS = 100  # how often a decode through Qt looks at its cancel

# the caller gave the decode up (the program quits, Cancel): Cancelled, not a failure of the file
def check(cancel):
    if cancel is not None and cancel():
        raise Cancelled()

# block by block into one reused buffer: a whole track at once means ~150 MB of
# fresh pages per file, and Windows serialises those page faults across processes
def read_sf(path: str, cancel=None):
    with sf.SoundFile(path) as f:
        ch, sr, frames = f.channels, f.samplerate, f.frames
        buf = np.empty((BLOCK, ch), dtype="float32")
        # attention -> bug = a header that declares more frames than any file holds (a damaged
        # FLAC) raised MemoryError, which no reader of the chain expects
        if frames < 0 or frames > MAX_FRAMES:
            raise ValueError(f"The header declares {frames} frames, the file is damaged")
        try:
            out = np.empty(frames // FOLD + 1, dtype="float32")
        except MemoryError:
            raise ValueError("The audio does not fit in memory") from None
        pos = 0
        odd = False
        while True:
            check(cancel)
            try:
                n = f.read(BLOCK, dtype="float32", always_2d=True, out=buf).shape[0]
            except (OSError, RuntimeError) as e:
                # a damaged or cut file (mp3 mostly) that played for most of its length is
                # kept, the rest stays silent so the time scale holds. Less than half: refused
                if pos < max(1, len(out) // 2):
                    raise
                log.warning(
                    "%s is damaged after %d of %d frames: %s",
                    path,
                    pos * FOLD,
                    frames,
                    e,
                )
                last = max(pos, frames // FOLD)
                out[pos:last] = 0
                return out[:last], 1, frames, sr
            if n == 0:
                break
            block = buf[:n]
            # attention -> bug = a float WAV with samples that are not numbers was refused by
            # the native core, then by every other reader, and the error of the last one
            # (librosa) went up as it was. Such a sample is silence
            if not np.isfinite(block).all():
                np.nan_to_num(block, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
                odd = True
            m = fold(block.reshape(-1), ch)
            out[pos : pos + len(m)] = m
            pos += len(m)
            if n < BLOCK:
                break
    if odd:
        log.warning("%s holds samples that are not numbers, read as silence", path)
    # attention -> bug = an MP3 cut by a stopped download ends without an error: its waveform was stretched over the whole
    # length. Only the tag frame gives a length to trust, without it the length is a guess from the bitrate
    last = frames // FOLD
    if last - pos > sr // FOLD and lead_samples(path)[0] > 0:
        log.warning("%s is cut after %d of %d frames", path, pos * FOLD, frames)
        out[pos:last] = 0
        pos = last
    return out[:pos], 1, frames, sr

# a process with no Qt application (a pool worker) gets a core one the first time it needs the decoder
qt_core = None

# the decoder Qt ships for the player, for what libsndfile cannot read: AAC (m4a, aac), ALAC. It runs as
# fast as it can on the event loop of the calling thread, so any worker thread or process may use it
def read_qt(path: str, cancel=None):
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QUrl
    from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat

    global qt_core
    if QCoreApplication.instance() is None:
        qt_core = QCoreApplication([])
    formats = QAudioFormat.SampleFormat
    kinds = {
        formats.Float: ("float32", 1.0, 0.0),
        formats.Int16: ("int16", 1 / 32768, 0.0),
        formats.Int32: ("int32", 1 / 2147483648, 0.0),
        formats.UInt8: ("uint8", 1 / 128, -1.0),
    }
    decoder = QAudioDecoder()
    loop = QEventLoop()
    watch = QTimer()
    parts: list = []
    pending: list = []
    state = {
        "rate": 0,
        "channels": 0,
        "frames": 0,
        "waiting": 0,
        "seen": 0,
        "length": 0,
        "error": "",
    }

    def flush():
        data = np.concatenate(pending)
        pending.clear()
        w = FOLD * state["channels"]
        usable = len(data) // w * w
        if usable:
            parts.append(fold(data[:usable], state["channels"]))
        if usable < len(data):
            pending.append(data[usable:])
        state["waiting"] = sum(len(p) for p in pending) // state["channels"]

    def fail(text):
        state["error"] = state["error"] or text
        loop.quit()

    def take():
        # the length the container declares, in ms, is only known while the decoder runs
        state["length"] = max(state["length"], decoder.duration())
        if cancel is not None and cancel():
            return loop.quit()
        while decoder.bufferAvailable():
            block = decoder.read()
            fmt = block.format()
            kind = kinds.get(fmt.sampleFormat())
            rate, channels = fmt.sampleRate(), fmt.channelCount()
            if kind is None or rate <= 0 or channels < 1:
                return fail("The decoder gave a sample format that is not supported")
            if state["rate"] and (rate, channels) != (state["rate"], state["channels"]):
                return fail(
                    "The sample rate or the channel count changes inside the file"
                )
            state["rate"], state["channels"] = rate, channels
            data = np.frombuffer(bytes(block.constData()), dtype=kind[0])
            if kind[0] != "float32":
                data = data.astype("float32") * kind[1] + kind[2]
            pending.append(data)
            state["frames"] += len(data) // channels
            state["waiting"] += len(data) // channels
            if state["waiting"] >= BLOCK:
                flush()

    def stalled():
        if state["frames"] == state["seen"]:
            fail("The decoder stopped giving samples")
        state["seen"] = state["frames"]

    decoder.bufferReady.connect(take)
    decoder.finished.connect(loop.quit)
    decoder.error.connect(
        lambda code: fail(decoder.errorString() or "The decoder failed")
    )
    watch.timeout.connect(stalled)
    given_up = QTimer()
    if cancel is not None:
        given_up.timeout.connect(lambda: loop.quit() if cancel() else None)
        given_up.start(CANCEL_MS)
    decoder.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
    watch.start(QT_STALL_MS)
    decoder.start()
    # attention -> bug = a file that is not audio gets its error inside start(), before the
    # loop runs: the quit was lost and the function waited two turns of the stall timer, 40 s
    # for every such file
    if not state["error"]:
        loop.exec()
    watch.stop()
    given_up.stop()
    if cancel is not None and cancel():
        decoder.stop()
        raise Cancelled()
    take()
    decoder.stop()
    if state["error"] and not state["frames"]:
        raise RuntimeError(state["error"])
    if pending:
        flush()
    frames, sr = state["frames"], state["rate"]
    if not parts or not frames:
        raise RuntimeError(state["error"] or "The decoder gave no audio")
    out = np.concatenate(parts)
    # cut short, by an error or by a damaged stream: the same rule as a damaged mp3. At least half of
    # the length the container declares is kept and the rest is silence, less is refused
    declared = state["length"] * sr // 1000
    if state["error"] or declared - frames > sr // 4:
        if declared and frames < declared // 2:
            raise RuntimeError(
                state["error"] or "The audio stops after less than half of its length"
            )
        log.warning(
            "%s is damaged after %d of %d frames: %s",
            path,
            frames,
            declared,
            state["error"] or "it ends early",
        )
        last = max(len(out), declared // FOLD)
        out = np.concatenate((out, np.zeros(last - len(out), dtype="float32")))
        frames = max(frames, declared)
    return out, 1, frames, sr

def read_librosa(path: str, cancel=None):
    # mp3 / m4a when libsndfile can't, much slower
    import librosa

    # librosa and what it loads have errors of their own: here they are a reader that failed
    try:
        y, sr = librosa.load(path, sr=None, mono=True)
    except (OSError, RuntimeError, ValueError, ImportError):
        raise
    except Exception as e:
        raise RuntimeError(f"{type(e).__name__}: {e}") from e
    return fold(np.nan_to_num(y, copy=False, nan=0.0, posinf=0.0, neginf=0.0), 1), 1, len(y), sr

# ------------------------------------------------------------
# mono float32 samples at 1/FOLD of the file rate, that rate, and the frame count. cancel is a
# function that says the caller gave up: Cancelled is raised then, at the next block
def decode(path: str, cancel=None):
    if not HAVE_AUDIO:
        return None, 0, 0
    for reader in (read_sf, read_qt, read_librosa):
        check(cancel)
        try:
            y, _, frames, sr = reader(path) if cancel is None else reader(path, cancel)
            break
        except (OSError, RuntimeError, ValueError, ImportError) as e:
            failure = e
    else:
        log.warning("cannot decode %s: %s", path, failure)
        return None, 0, 0
    # the same for what another reader gave
    if not np.isfinite(y).all():
        log.warning("%s holds samples that are not numbers, read as silence", path)
        y = np.nan_to_num(y, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    return y, sr // FOLD, frames

# --------------------------------------------------------
# attention -> bug = columns took length // n samples and dropped the tail: 0.68 percent too slow, a sound at 5:50 was drawn 2.4 s late.
# Column c covers samples from c * length / n to (c + 1) * length / n, so the columns cover the whole signal at an even pace.
def column_starts(length: int, n: int):
    return (np.arange(n, dtype=np.int64) * length) // n

def peaks(sig, n: int):
    if n <= 0:
        return np.zeros(max(n, 0), dtype="float32")
    if len(sig) < n:
        return np.zeros(n, dtype="float32")
    return np.maximum.reduceat(np.abs(sig), column_starts(len(sig), n))

# peak of a over n columns, a being a finer column array
def shrink(a, n: int):
    idx = (np.arange(n + 1) * len(a)) // n
    idx[-1] = len(a)
    return (
        np.maximum.reduceat(a, np.minimum(idx[:-1], len(a) - 1))
        if len(a)
        else np.zeros(n)
    )

# ------------------------------------------------------------
class Audio:
    # lead: seconds of silence put in front, for a player that counts them. Negative: the player starts that much
    # after the audio decoded here (AAC), the start is cut
    def __init__(self, path: str, detail: int = DETAIL, cancel=None, lead: float = 0.0):
        y, self.rate, self.frames = decode(path, cancel)
        check(cancel)
        self.ok = y is not None and len(y) > self.rate // detail
        if not self.ok:
            self.seconds = 0.0
            return
        if lead > 0:
            y = np.concatenate((np.zeros(round(lead * self.rate), dtype=y.dtype), y))
        elif lead < 0:
            y = y[round(-lead * self.rate) :]
        self.seconds = len(y) / self.rate
        lo_sos, hi_sos = filters(self.rate)
        n = max(1, round(self.seconds * detail))
        self.fine = native.bands(y, lo_sos, hi_sos, n)

    def at(self, n: int) -> Bands:
        if not self.ok:
            z = np.zeros(n, dtype="float32")
            return Bands(self.frames, z, z, z)
        if n == len(self.fine[0]):
            return Bands(self.frames, *self.fine)
        return Bands(self.frames, *(shrink(b, n) for b in self.fine))
