# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Detects tempo and first beat of tracks without a beat grid, by autocorrelation of the onset curve.

#
# The kicks, snares and hats are looked for in three bands. Autocorrelation finds periods in their onset curve, a weighted
# score picks one, and a straight line through the beats of the whole track gives the tempo and the first beat.
# A band that drifts has no straight line: its result is said to be not reliable, and it needs a manual grid

from __future__ import annotations

import logging
import math
import os
import re
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, replace

from . import native
from .export.files import Cancelled
from .i18n import tr

log = logging.getLogger(__name__)

try:
    import numpy as np
except ImportError:  # numpy is a requirement  # pragma: no cover
    np = None

HOP = 32  # onset curve step, in samples of the decoded signal
# the envelope of each band (low, mid, high) is averaged over the first length, and its rise is measured over the second, in ms.
# A kick drum takes longer to rise in the low band
BAND_MS = ((14.5, 11.6), (8.7, 5.8), (8.7, 5.8))
# share of each band in the curve the tempo is looked for in. The mid band holds the attack of the kick and the snare
BAND_MIX = (0.3, 1.0, 0.3)
# a band 60 dB under the loudest one is not brought up to its level
BAND_FLOOR = 0.001
# from the middle of the rise in the mid band to where Traktor puts its marker, in seconds: the median gap is then 0.2 ms
ATTACK = 0.0030
MIN_BPM, MAX_BPM = 60.0, 200.0
OCTAVE_LIMIT = 185.0  # a faster result is the off-beat subdivision of the real tempo
# a tempo is preferred near 120, not at half or double
PRIOR_BPM = 120.0
# log compression of the amplitude, lower keeps loud kicks above quiet hats
COMPRESSION = 8.0
MIN_SECONDS = 8.0
PHASE_BINS = 96
REFINE_SPAN = 0.03  # candidate tempos around the autocorrelation peak, relative
# BPM: an integer tempo this close is taken when the track holds it
INTEGER_TOLERANCE = 0.05
# ms: the grid of the integer tempo may be this far from the measured one at both ends of the track
INTEGER_SLACK = 5.0
# the line through the beats: how far from its place a beat is looked for (share of a beat), and the distance in ms from which
# a beat starts to count less, wider for the first pass
FIT_REACH = 0.06
FIT_SCALES = (18.0, 6.0, 6.0, 6.0)
# how many times stronger the off-beat must be to be taken for the beat
KICK_RATIO = 2.0

# Reliability: fold concentration alone never passed 0.3 on real music, so a correct tempo was refused. A real grid stands out from neighbouring tempos (prominence).
# Every part of the track must give the same tempo (live bands drift 1 to 5 %). Thresholds from 132 tracks with a known tempo, 7 live recordings, 5 long pieces.
# Tempo spread between parts: full score up to OK, none from END.
STEADY_OK, STEADY_END = 0.004, 0.012
# full score when the chosen tempo leads the next candidate by this much in rank_candidates
CLEAR_LEAD = 3.0
RELIABLE_AT = 0.3
# from here a fast result can also be read at half the tempo, and the user may prefer it
HALF_OFFER_BPM = 135.0
# below it a result can be read at twice the tempo, which stays under OCTAVE_LIMIT
DOUBLE_OFFER_BPM = OCTAVE_LIMIT / 2
# styles counted near 174, never near 87
FAST_STYLES = re.compile(r"\b(drum\s*(&|and|n|'n'?|\+)\s*bass|d\s*(&|n|'n'?)\s*b|jungle|neurofunk|jump\s*up)\b", re.IGNORECASE)
# The grid of a band that drifts leaves the beat and comes back: each part of this many beats is laid on the usual shape of a beat,
# up to this share of a beat away. Too many parts further than DRIFT_MS from the others: not reliable.
# On 3173 tracks said to be reliable: 179 refused, 4 of them among the 1930 with a whole tempo
DRIFT_BEATS, DRIFT_REACH, DRIFT_MS, DRIFT_SHARE = 32, 0.2, 25.0, 0.2
KNOWN_LOW = 75.0
DRIFT_LIKE = 0.6  # a part that looks less than this like the others (a break, a solo voice) is not judged
# a part that is the usual shape itself, moved by more than the reach, comes after a cut. Near half a beat it may be hats alone
CUT_LIKE, CUT_REACH = 0.9, 0.42
# seconds: cut in 3 parts, in 2, or measured whole
LONG_TRACK, MEDIUM_TRACK = 45.0, 20.0

@dataclass(frozen=True)
class BeatResult:
    bpm: float
    first_beat_ms: float
    # 0..1, a pulse that stands out from its neighbours and holds on the whole track
    confidence: float
    # the beats stay on the grid from end to end. The tempo of a track that drifts is right, its grid is not
    steady: bool = True

    @property
    def reliable(self) -> bool:
        return self.confidence >= RELIABLE_AT and self.steady

# --------------------------------------------------------
# mean over size frames, centred, same length
def smoothed(x, size: int):
    return np.convolve(x, np.ones(size) / size, mode="same") if size > 1 else x

# how fast the level of a band rises, per frame. The rise over lag frames is put in its middle
def rise(envelope, size: int, lag: int):
    level = np.log1p(COMPRESSION * smoothed(envelope, size))
    up = np.zeros(len(level))
    first = lag - lag // 2
    up[first : first + len(level) - lag] = np.maximum(0.0, level[lag:] - level[:-lag])
    return up

# the onset curves of the low, mid and high band, their mix, and the time of the first value in seconds.
# attention -> bug = one curve of the whole signal hid the kick under a held bass: 1 reliable grid in 5 was more than 10 ms
# off the kicks. The attack of a kick is clear between 200 and 2500 Hz
def onset_curves(y, rate: int):
    from .analysis import filters

    y = np.asarray(y, dtype="float32")
    size = len(y) // HOP
    if size < 100 or float(np.abs(y).max()) <= 1e-9:
        raise ValueError("The track is silent")
    step = HOP / rate
    bands = []
    for envelope, (mean_ms, lag_ms) in zip(native.bands(y[: size * HOP], *filters(rate), size), BAND_MS):
        # the loudest band has its peak at 1
        reference = max(float(np.percentile(envelope, 99)), BAND_FLOOR)
        frames = max(1, round(mean_ms / 1000 / step)) | 1
        curve = rise(envelope / reference, frames, max(1, round(lag_ms / 1000 / step)))
        mean = float(curve.mean())
        bands.append(curve / mean if mean > 0 else curve)
    mix = sum(share * curve for share, curve in zip(BAND_MIX, bands))
    return mix, bands, 0.5 * step + ATTACK

# onset strength per HOP samples and the time offset of its first value, in seconds
def onset_curve(y, rate: int):
    mix, _bands, origin = onset_curves(y, rate)
    return mix, origin

def half_tempo(bpm: float) -> float | None:
    return round(bpm / 2, 4) if bpm >= HALF_OFFER_BPM else None

def double_tempo(bpm: float) -> float | None:
    return round(bpm * 2, 4) if HALF_OFFER_BPM / 2 <= bpm <= DOUBLE_OFFER_BPM else None

# 87 or 174: the sound does not say it, both are the same beats. The tempo the track already has says how it is counted, then its style
def settle_octave(r: BeatResult, known: float = 0.0, genre: str = "") -> BeatResult:
    other = half_tempo(r.bpm) or double_tempo(r.bpm)
    if other is None:
        return r
    # a tempo marked under KNOWN_LOW is a miscount more often than a choice (69 for a techno track at 138)
    if known >= KNOWN_LOW and min(abs(known / r.bpm - 1), abs(known / other - 1)) <= 0.02:
        return replace(r, bpm=other) if abs(known / other - 1) <= 0.02 else r
    return replace(r, bpm=other) if other > r.bpm and FAST_STYLES.search(genre or "") else r

# from these shares of balance between odd and even beats they count as equal, and what half the tempo then loses
EVEN_LOW, EVEN_MID, EVEN_DROP = 0.9, 0.95, 12.0

# Each candidate tempo gets a weighted sum: fold concentration and prominence, distance from 120 BPM, regularity of odd and even pulses
# and strength of the off-beat, in the mix and in each band. Also support from the other candidates (double, half, 3:2 or 4:3 away)
# and the autocorrelation at it and its multiples. Weights fitted on 3712 tracks of a Traktor collection.
# Judged on the shop left out of the fit: 92.8 % right, against 91.3 % for the one curve and the weights this replaces
RANK_LAGS = (1 / 3, 0.5, 2 / 3, 0.75, 1.5, 4 / 3, 2.0, 3.0, 4.0)
RANK_WEIGHTS = {
    "octaves": -0.03429,
    "octaves2": -2.82437,
    "octaves3": 1.77406,
    "octaves4": -3.72559,
    "log_peak": 0.71106,
    "log_prominence": 0.13100,
    "alternation": -0.92511,
    "alternation2": -1.34230,
    "peak_share": 1.78469,
    "prominence_share": 0.35173,
    "fast": 0.21568,
    "very_fast": -0.78117,
    "double_support": 4.96767,
    "three_two_support": 6.29684,
    "four_three_support": 4.24877,
    "double_prominence": 0.25791,
    "half_prominence": 0.03459,
    "first": 1.38842,
    "second": 1.66209,
    "third": 0.75881,
    "lag": 1.11190,
    "lag_share": 1.51248,
    "lag_x0.333": -1.46861,
    "lag_x0.5": 3.14835,
    "lag_x0.667": -1.68923,
    "lag_x0.75": 0.98684,
    "lag_x1.5": 1.90793,
    "lag_x1.333": -0.61160,
    "lag_x2": 1.26438,
    "lag_x3": 0.78456,
    "lag_x4": 0.44914,
    "low_peak": 0.67046,
    "low_alternation": -0.75761,
    "low_offbeat": -1.38717,
    "mid_peak": 0.61871,
    "mid_alternation": -0.63052,
    "mid_offbeat": 0.43836,
    "high_peak": 1.02893,
    "high_alternation": 0.64546,
    "high_offbeat": -0.23148,
}

# --------------------------------------------------------
def autocorrelation(flux):
    n = len(flux)
    # wider peaks: an integer lag must not miss a beat period that falls between two frames
    kernel = np.hanning(9)
    wide = np.convolve(flux, kernel / kernel.sum(), mode="same")
    centred = wide - wide.mean()
    size = 1 << (2 * n - 1).bit_length()
    spectrum = np.fft.rfft(centred, size)
    ac = np.fft.irfft(spectrum * np.conj(spectrum), size)[:n]
    ac /= np.maximum(1, n - np.arange(n))
    return ac

def candidate_periods(flux, step: float, count: int = 8, ac=None) -> list[float]:
    n = len(flux)
    if ac is None:
        ac = autocorrelation(flux)
    lo, hi = int(60 / MAX_BPM / step), int(60 / MIN_BPM / step) + 1
    if hi * 4 >= n:
        raise ValueError("The track is too short to measure a tempo")
    lags = np.arange(lo, hi)
    score = ac[lags].copy()
    for multiple, weight in ((2, 0.5), (4, 0.25)):
        score += weight * ac[np.minimum(lags * multiple, n - 1)]
    peaks = [
        i
        for i in range(1, len(lags) - 1)
        if score[i] >= score[i - 1] and score[i] > score[i + 1]
    ]
    peaks.sort(key=lambda i: -score[i])
    chosen: list[float] = []
    for i in peaks:
        lag = int(lags[i])
        if any(abs(lag - other) < 0.04 * other for other in chosen):
            continue
        # parabolic interpolation of the plain autocorrelation around the peak
        window = ac[lag - 1 : lag + 2]
        denominator = window[0] - 2 * window[1] + window[2]
        shift = 0.5 * (window[0] - window[2]) / denominator if denominator < 0 else 0.0
        chosen.append(lag + max(-1.0, min(1.0, float(shift))))
        if len(chosen) == count:
            break
    if not chosen:
        raise ValueError("No regular beat found")
    return chosen

# the peak strength of the other candidates that sit at one of the ratios of candidate i
def support(peaks, bpms, i: int, *ratios: float) -> float:
    return sum(
        peaks[j]
        for j in range(len(bpms))
        if j != i and any(abs(bpms[j] / (bpms[i] * r) - 1) <= 0.03 for r in ratios)
    )

# the histograms of the onsets over a lattice of beats beats, for each period: PHASE_BINS bins a beat
def beat_folds(flux, periods, beats: int):
    bins = PHASE_BINS * beats
    bits = min(36, 62 - (len(flux) * bins).bit_length())
    return native.phase_hist(flux, bits, bins, [math.ceil((1 << bits) * PHASE_BINS / p) for p in periods])

# each bin with its two neighbours, on a circle
def around(hist):
    return hist + np.roll(hist, 1) + np.roll(hist, -1)

# weaker over stronger of two pulses that sit half the histogram apart, at the stronger place of a beat: close to 0 when every other
# pulse is an off-beat, close to 1 when they weigh the same
def balance(hist) -> float:
    half = len(hist) // 2
    wide = around(hist)
    at = int(np.argmax(wide[:half] + wide[half:]))
    a, b = float(wide[at]), float(wide[at + half])
    return min(a, b) / max(a, b, 1e-12)

# share of the onsets at the beat, balance of odd and even beats, and onsets half a beat later against those on the beat
def beat_shape(hist):
    beat = around(hist[:PHASE_BINS] + hist[PHASE_BINS:])
    at = int(np.argmax(beat))
    middle = PHASE_BINS // 2
    off = float(beat[(at + np.arange(middle - 4, middle + 5)) % PHASE_BINS].max())
    top = max(float(beat[at]), 1e-12)
    return top / max(float(hist.sum()), 1e-12), balance(hist), off / top

# what the score of each candidate is made of (lags from candidate_periods), in the same order. Each one is measured
# again around its lag, then compared with the others
def candidate_measures(flux, step: float, ac, lags: list[float], bands=()):
    scan = [refine_scan(flux, lag) for lag in lags]
    periods = [s[0] for s in scan]
    bpms = [60 / (p * step) for p in periods]
    peaks = np.array([s[1] for s in scan])
    prominences = np.array([s[2] for s in scan])
    base = max(float(ac[0]), 1e-12)
    pairs, fours = beat_folds(flux, periods, 2), beat_folds(flux, periods, 4)
    shapes = [[beat_shape(h) for h in beat_folds(band, periods, 2)] for band in bands]

    # the autocorrelation around the lag of each candidate and its multiples
    def at_lag(lag):
        k = int(lag)
        return float(ac[max(0, k - 1) : k + 3].max()) / base if k + 3 < len(ac) else 0.0

    at = [{r: at_lag(lag * r) for r in (1.0, *RANK_LAGS)} for lag in lags]
    best_lag = max(max(a[1.0] for a in at), 1e-12)
    top_peak, top_prominence = max(peaks.max(), 1e-12), max(prominences.max(), 1e-12)
    found = []
    for i, bpm in enumerate(bpms):
        octaves = math.log2(bpm / PRIOR_BPM)
        four = fours[i]
        m = {
            "octaves": octaves,
            "octaves2": octaves**2,
            "octaves3": octaves**3,
            "octaves4": octaves**4,
            "log_peak": math.log(peaks[i] + 1e-6),
            "log_prominence": math.log(prominences[i] + 1e-6),
            "alternation": balance(pairs[i]),
            "alternation2": balance(four),
            "peak_share": peaks[i] / top_peak,
            "prominence_share": prominences[i] / top_prominence,
            "fast": bpm > 140.0,
            "very_fast": bpm > OCTAVE_LIMIT,
            "double_support": support(peaks, bpms, i, 2.0, 0.5),
            "three_two_support": support(peaks, bpms, i, 1.5, 1 / 1.5),
            "four_three_support": support(peaks, bpms, i, 4 / 3, 0.75),
            "double_prominence": support(prominences, bpms, i, 2.0),
            "half_prominence": support(prominences, bpms, i, 0.5),
            "first": i == 0,
            "second": i == 1,
            "third": i == 2,
            "lag": at[i][1.0],
            "lag_share": at[i][1.0] / best_lag,
        }
        for r in RANK_LAGS:
            m[lag_key(r)] = at[i][r]
        for name, shape in zip(("low", "mid", "high"), shapes):
            share, balanced, off = shape[i]
            m[name + "_peak"] = math.log(share + 1e-6)
            m[name + "_alternation"] = balanced
            m[name + "_offbeat"] = off
        found.append({k: float(v) for k, v in m.items()})
    return periods, found

# the score of each candidate, in the same order. Without the bands, what they measure does not count
def rank_candidates(flux, step: float, ac, lags: list[float], bands=()):
    periods, found = candidate_measures(flux, step, ac, lags, bands)
    scores = [sum(RANK_WEIGHTS[k] * v for k, v in m.items()) for m in found]
    # pulses that all weigh the same, kick drum included, are the beat: half their tempo is not a rival
    for fast, m in zip(periods, found):
        low, mid = (m.get(band + "_alternation", m["alternation"]) for band in ("low", "mid"))
        if 60 / (fast * step) <= OCTAVE_LIMIT and low >= EVEN_LOW and mid >= EVEN_MID:
            for i, slow in enumerate(periods):
                if abs(slow / (2 * fast) - 1) <= 0.02:
                    scores[i] -= EVEN_DROP
    return periods, scores

def lag_key(ratio: float) -> str:
    return "lag_x" + f"{ratio:.3f}".rstrip("0").rstrip(".")

def fold(flux, period: float, bins: int, offset: int = 0):
    phase = ((np.arange(len(flux)) + offset) % period) / period
    return np.bincount((phase * bins).astype(int) % bins, weights=flux, minlength=bins)

def concentration(hist) -> float:
    total = float(hist.sum())
    if total <= 0:
        return 0.0
    smoothed = hist.copy()
    smoothed[1:] += hist[:-1]
    smoothed[0] += hist[-1]
    smoothed[:-1] += hist[1:]
    smoothed[-1] += hist[0]
    return float(smoothed.max()) / total

# --------------------------------------------------------
# the tempo, around period, that folds the onsets the most. Returns (period, concentration)
def refine_period(flux, period: float):
    best, peak, _ = refine_scan(flux, period)
    return best, peak

# same search, plus how far the best tempo stands out: its fold concentration over the median
# of the neighbouring tempos. Near 1 when no tempo is better than another
def refine_scan(flux, period: float):
    # the phase of each frame in whole bins, by integer multiply and shift: much faster than a float
    # remainder. The shift is kept low enough for the product to stay inside 63 bits. The step is
    # rounded up so a frame that sits exactly on a bin edge stays in the upper bin, as in floats
    bits = min(36, 62 - (len(flux) * PHASE_BINS).bit_length())

    def step_of(candidate):
        return math.ceil((1 << bits) * PHASE_BINS / candidate)

    # the native core makes the histograms of all the candidates in one call
    def scores_of(candidates):
        hists = native.phase_hist(flux, bits, PHASE_BINS, [step_of(c) for c in candidates])
        return [concentration(h) for h in hists]

    candidates = period / (1 + np.linspace(-REFINE_SPAN, REFINE_SPAN, 121))
    scores = scores_of(candidates)
    best = candidates[int(np.argmax(scores))]
    spread = candidates[1] / candidates[0] - 1
    fine = best / (1 + np.linspace(-spread, spread, 41))
    fine_scores = scores_of(fine)
    index = int(np.argmax(fine_scores))
    median = float(np.median(scores))
    return (
        float(fine[index]),
        fine_scores[index],
        (max(scores) / median if median > 0 else 0.0),
    )

# --------------------------------------------------------
# how well the lattice holds on the whole track: the tempo is measured again in each part, and the
# result is how far those tempos are apart (relative) and how clear the weakest part is
def consistency(flux, period: float, parts: int):
    if parts <= 1:
        _, _, prominence = refine_scan(flux, period)
        return 0.0, prominence
    size = len(flux) // parts
    periods, clarity = [], []
    for k in range(parts):
        p, _, prominence = refine_scan(flux[k * size : (k + 1) * size], period)
        periods.append(p)
        clarity.append(prominence)
    return (max(periods) - min(periods)) / (sum(periods) / parts), min(clarity)

# --------------------------------------------------------
# share of the parts of the track whose beats are away from the grid, the usual place of the beats being the middle one.
# 0.0 when there are not three parts to compare
# attention -> bug = the tempos of three parts were compared, never the places: a band that slows down and comes back kept the same
# tempo in each, its grid 60 ms off the beats in places and still said to be reliable
def drift_share(flux, period: float, phase: float, step: float) -> float:
    span = period * DRIFT_BEATS
    parts = int((len(flux) - phase) // span)
    loud = flux[flux > 0]
    if parts < 3 or not len(loud):
        return 0.0
    first = math.ceil(phase)
    places = np.arange(first, len(flux)) - phase
    part = (places // span).astype(int)
    kept = part < parts
    bins = ((places % period) / period * PHASE_BINS).astype(int) % PHASE_BINS
    # one loud hit must not stand for its whole part
    weights = np.minimum(flux[first:], float(np.percentile(loud, 98)))
    hists = np.bincount(
        part[kept] * PHASE_BINS + bins[kept], weights=weights[kept], minlength=parts * PHASE_BINS
    ).reshape(parts, PHASE_BINS)
    kernel = np.hanning(9)[1:-1]
    shapes = sum(k * np.roll(hists, i - 3, axis=1) for i, k in enumerate(kernel))
    shapes = shapes - shapes.mean(axis=1, keepdims=True)
    shapes /= np.maximum(np.linalg.norm(shapes, axis=1, keepdims=True), 1e-9)
    reach, far = round(DRIFT_REACH * PHASE_BINS), round(CUT_REACH * PHASE_BINS)
    moves = np.arange(-far, far + 1)
    near = np.abs(moves) <= reach
    # from the part the most like the others: a mean of the two sides of a cut would have the beats of both
    usual = shapes[int((shapes @ shapes.T).sum(axis=1).argmax())]
    # the usual shape is blurred by the drift itself: made again from the parts once they are put together
    for turn in range(3):
        usual = usual / max(float(np.linalg.norm(usual)), 1e-9)
        like = shapes @ np.stack([np.roll(usual, m) for m in moves], axis=1)
        best = np.where(near, like, -1.0).argmax(axis=1)
        top = like[np.arange(parts), best]
        # the part it started from is one of them, there is always one
        if turn < 2:
            usual = np.mean([np.roll(s, -moves[b]) for s, b, t in zip(shapes, best, top) if t >= DRIFT_LIKE], axis=0)
    cut = (like.max(axis=1) >= CUT_LIKE) & (top < DRIFT_LIKE)
    best = np.where(cut, like.argmax(axis=1), best)
    judged = moves[best][cut | (top >= DRIFT_LIKE)] / PHASE_BINS * period * step * 1000
    if len(judged) < 3:
        return 0.0
    return float((np.abs(judged - np.median(judged)) > DRIFT_MS).mean())

# --------------------------------------------------------
def confidence_of(spread: float, prominence: float, lead: float = CLEAR_LEAD) -> float:
    strength = max(0.0, min(1.0, prominence - 1.0))
    steadiness = (
        1.0
        if spread <= STEADY_OK
        else max(0.0, 1.0 - (spread - STEADY_OK) / (STEADY_END - STEADY_OK))
    )
    return strength * steadiness * max(0.0, min(1.0, lead / CLEAR_LEAD))

# where the beats fall in the onset curve, in frames, within [0, period). offset is the
# index of flux[0] in the whole curve, so that parts of a track share one lattice
def beat_phase(flux, period: float, offset: int = 0) -> float:
    bins = 512
    hist = fold(flux, period, bins, offset)
    kernel = max(3, bins // 48) | 1
    smooth = np.convolve(np.tile(hist, 3), np.ones(kernel), mode="same")[
        bins : 2 * bins
    ]
    peak = int(np.argmax(smooth))
    half = bins // 32
    offsets = np.arange(-half, half + 1)
    weights = hist[(peak + offsets) % bins]
    if weights.sum() <= 0:
        return peak / bins * period
    centre = peak + float((offsets * weights).sum() / weights.sum())
    return (centre + 0.5) / bins * period % period

# --------------------------------------------------------
# where the onset nearest to each beat of the lattice peaks: the beat numbers, the distances in frames and the strengths
def beat_offsets(flux, period: float, phase: float):
    beats = np.arange(int((len(flux) - 1 - phase) // period) + 1)
    places = phase + period * beats
    reach = max(3, int(period * FIT_REACH))
    index = np.clip(
        np.rint(places).astype(int)[:, None] + np.arange(-reach, reach + 1), 1, len(flux) - 2
    )
    peak = index[np.arange(len(beats)), flux[index].argmax(axis=1)]
    before, top, after = flux[peak - 1], flux[peak], flux[peak + 1]
    centre = peak + (after - before) / np.maximum(before + top + after, 1e-12)
    return beats, centre - places, top

# The tempo and the phase of a straight line through the beats of the whole track: (period, phase, slack), slack being how far, in
# frames, the ends of the line may move by the scatter of the beats. A beat far from the line hardly counts (Cauchy weights), so a
# break, a fill or an edit does not pull it.
# attention -> bug = the tempo was corrected by the shift between the two halves of the track: a part cut half a beat short looked
# like a drift, and 1 reliable track in 14 came out more than 0.02 BPM off
def fit_beats(flux, period: float, step: float):
    phase = beat_phase(flux, period)
    slack = 0.0
    loud = flux[flux > 0]
    if len(flux) < 8 * period or not len(loud):
        return period, phase, slack
    ceiling = float(np.percentile(loud, 98))
    for scale in FIT_SCALES:
        beats, gaps, strength = beat_offsets(flux, period, phase)
        strength = np.minimum(strength, ceiling)
        x = beats - beats.mean()
        shift = slope = 0.0
        for _ in range(6):
            weight = strength / (1 + ((gaps - shift - slope * x) * step * 1000 / scale) ** 2) ** 2
            total = float(weight.sum())
            if total <= 0:
                return period, phase, slack
            mean_x, mean_gap = float((weight * x).sum()) / total, float((weight * gaps).sum()) / total
            spread = float((weight * (x - mean_x) ** 2).sum())
            if spread <= 0:
                return period, phase, slack
            slope = float((weight * (x - mean_x) * (gaps - mean_gap)).sum()) / spread
            shift = mean_gap - slope * mean_x
        noise = float((weight * (gaps - shift - slope * x) ** 2).sum()) / total
        count = total**2 / float((weight**2).sum())
        slack = math.sqrt(noise * total / (spread * max(count, 1.0))) * len(beats) / 2
        phase += shift - slope * float(beats.mean())
        period += slope
        phase %= period
    return period, phase, slack

# ----------------------------------------------------------
# first beat of the lattice with a real onset under it, in frames
def first_audible_beat(flux, period: float, phase: float) -> float:
    count = int((len(flux) - phase) // period) + 1
    centres = phase + period * np.arange(count)
    radius = max(1, int(period * 0.08))
    index = np.clip(
        centres.astype(int)[:, None] + np.arange(-radius, radius + 1), 0, len(flux) - 1
    )
    strength = flux[index].max(axis=1)
    reference = float(np.percentile(strength, 75))
    audible = np.nonzero(strength >= 0.3 * reference)[0] if reference > 0 else []
    return float(centres[audible[0]]) if len(audible) else phase

# A track made in a studio has a whole tempo and the measure lands a few thousandths beside it: the integer is taken when its
# grid stays with the measured one from end to end
# attention -> bug = the integer was taken without a look at the track: a rip at 127.96 came out at 128.000 with full
# confidence, its grid 100 ms off the kicks at one end, its first beat found minutes into the track
def snap_tempo(flux, period: float, step: float) -> float:
    bpm = 60 / (period * step)
    nearest = round(bpm)
    if abs(bpm - nearest) > INTEGER_TOLERANCE:
        return period
    whole = 60 / (nearest * step)
    fitted, _phase, slack = fit_beats(flux, period, step)
    allowed = max(INTEGER_SLACK / 1000 / step, 3 * slack)
    return whole if abs(whole / fitted - 1) * len(flux) / 2 <= allowed else period

# The beat or the off-beat: a hat between two kicks can have the sharper attack. The grid moves by half a beat when the low band and
# the mid band together are much stronger there.
# On 3038 tracks with a Traktor grid: 10 put right, 3 put wrong
def on_kick(low, sharp, period: float, phase: float, step: float) -> float:
    beat_ms = period * step * 1000

    def strength(curve, before: float, after: float, move: int):
        hist = fold(curve, period, PHASE_BINS)
        near = np.arange(round(before / beat_ms * PHASE_BINS), round(after / beat_ms * PHASE_BINS) + 1)
        return float(hist[(int(phase / period * PHASE_BINS) + move + near) % PHASE_BINS].sum())

    # the low band rises later than the attack
    here, there = (strength(low, -10, 30, m) * strength(sharp, -15, 15, m) for m in (0, PHASE_BINS // 2))
    return (phase + period / 2) % period if there > KICK_RATIO * here else phase

# the phase of a lattice whose period changes, the beat in the middle of the track staying where it is
def pivot(phase: float, period: float, new: float, length: int) -> float:
    middle = phase + period * round((length / 2 - phase) / period)
    return middle % new

# --------------------------------------------------------
def detect(y, rate: int) -> BeatResult:
    if np is None:
        raise RuntimeError("Beat detection needs numpy")
    if len(y) < MIN_SECONDS * rate:
        raise ValueError(f"The track is shorter than {MIN_SECONDS:g} seconds")
    pad = round(rate * 0.1)  # a beat at the very start still has a rising edge
    flux, bands, origin = onset_curves(np.concatenate((np.zeros(pad), y)), rate)
    origin -= pad / rate
    step = HOP / rate
    if float(flux.max()) <= 0:
        raise ValueError("No rhythmic content found")
    ac = autocorrelation(flux)
    periods, scores = rank_candidates(
        flux, step, ac, candidate_periods(flux, step, ac=ac), bands
    )
    period = periods[int(np.argmax(scores))]
    ranked = sorted(scores, reverse=True)
    lead = ranked[0] - ranked[1] if len(ranked) > 1 else CLEAR_LEAD
    if 60 / (period * step) > OCTAVE_LIMIT:
        period *= 2  # every other pulse is the off-beat of the real tempo
    # the attack is sharpest in the mid band
    sharp = bands[1] if float(bands[1].max()) > 0 else flux
    period, phase, _slack = fit_beats(sharp, period, step)
    whole = snap_tempo(sharp, period, step)
    phase = pivot(phase, period, whole, len(flux))
    period = whole
    phase = on_kick(bands[0], sharp, period, phase, step)
    first = (first_audible_beat(flux, period, phase) * step + origin) * 1000
    # attention -> bug = a file cut just after a beat had its first beat put at 0: the whole grid up to 40 ms beside the
    # kicks. A beat before the audio moves to the next bar, the grid stays the same (one hop or so is only the measure)
    if first < -5:
        first += 4 * period * step * 1000
    seconds = len(y) / rate
    parts = 3 if seconds >= LONG_TRACK else 2 if seconds >= MEDIUM_TRACK else 1
    spread, prominence = consistency(flux, period, parts)
    return BeatResult(
        bpm=round(60 / (period * step), 4),
        first_beat_ms=max(0.0, round(first, 3)),
        confidence=round(confidence_of(spread, prominence, lead), 3),
        steady=drift_share(sharp, period, phase, step) < DRIFT_SHARE,
    )

# a batch of this many tracks or more is shared between processes, up to BATCH_WORKERS of them. A smaller one runs here:
# a new process starts numpy and scipy again, which costs more than it saves on a few tracks
BATCH_SHARED = 4
BATCH_WORKERS = 4

# job entry point for a batch of (key, path). Returns (key, BeatResult or error text) for each, in the order given
def analyze_many(
    items: list[tuple[object, str]], progress=lambda *_: None, cancel=None, workers=None
) -> list[tuple]:
    count = min(workers or BATCH_WORKERS, max(1, (os.cpu_count() or 2) // 2), len(items))
    if count > 1 and len(items) >= BATCH_SHARED:
        return analyze_shared(items, progress, cancel, count)
    done = []
    for n, (key, path) in enumerate(items):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        progress(
            int(100 * n / max(1, len(items))), tr("Analysing: {n} of {total} done, {left} left", n=n, total=len(items), left=len(items) - n)
        )
        try:
            done.append((key, analyze(path, cancel=cancel)))
        except Cancelled:
            raise
        # one odd file must not end the batch
        except Exception as e:  # noqa: BLE001
            done.append((key, str(e) or type(e).__name__))
    progress(100, tr("Done"))
    return done

# runs in a worker process: the result, or why the file gave none (one odd file must not end the batch)
def analyze_one(path: str):
    try:
        return analyze(path)
    except Exception as e:  # noqa: BLE001
        return str(e) or type(e).__name__

# petite optimisation: a batch was analysed one track at a time, on one processor. The tracks are shared between
# processes, as the analysis of an export to a key is. Cancel drops the tracks that wait; the few that are being decoded
# end first, their results are not kept
def analyze_shared(items, progress, cancel, count: int) -> list[tuple]:
    total, found = len(items), {}
    progress(0, tr("Analysing: {n} of {total} done, {left} left", n=0, total=total, left=total))
    with ProcessPoolExecutor(count) as pool:
        futures = {pool.submit(analyze_one, path): n for n, (_key, path) in enumerate(items)}
        waiting = set(futures)
        try:
            while waiting:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                ended, waiting = wait(waiting, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in ended:
                    try:
                        found[futures[future]] = future.result()
                    # a worker process that died takes its track with it, not the batch
                    except Exception as e:  # noqa: BLE001
                        found[futures[future]] = str(e) or type(e).__name__
                if ended:
                    progress(
                        int(100 * len(found) / total),
                        tr("Analysing: {n} of {total} done, {left} left", n=len(found), total=total, left=total - len(found)),
                    )
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    progress(100, tr("Done"))
    return [(key, found[n]) for n, (key, _path) in enumerate(items)]

# --------------------------------------------------------
def analyze(path: str, progress=lambda *_: None, cancel=None) -> BeatResult:
    from .analysis import HAVE_AUDIO, decode

    if not HAVE_AUDIO:
        raise RuntimeError("Beat detection needs numpy, scipy and soundfile")

    def check():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    check()
    progress(5, tr("Decoding the audio..."))
    # Cancel stops the decode of a long file at its next block, not after it
    y, rate, _frames = decode(path, cancel.is_set if cancel is not None else None)
    if y is None or rate <= 0:
        raise ValueError("The audio file cannot be decoded")
    check()
    progress(60, tr("Detecting the tempo..."))
    result = detect(y, rate)
    check()
    progress(100, tr("Done"))
    return result
