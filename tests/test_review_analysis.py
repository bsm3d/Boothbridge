# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.0
# Fonction du fichier : Regression tests from the review of the analysis and the tags: sample rate of a file the collection gives no rate for, integer tempo checked on the track, unreadable sub-folder in the audio check, FLAC behind an ID3 tag.

import os
import sqlite3
import struct
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from djapp import audiocheck, beatdetect, tagfile, tags, tagwrite
from djapp.export import mixxx, rbxml
from djapp.model import CUE, Cue, Node, Track
from tests.test_mp3time import mp3


def audio(folder, name: str, rate: int, seconds: float = 1.0) -> str:
    path = os.path.join(str(folder), name)
    sf.write(path, np.zeros((int(rate * seconds), 2), dtype="float32"), rate)
    return path


def atom(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


# a sound track with its media header (version 0 or 1), after a video track that has a timescale of its own
def m4a(folder, name: str, rate: int, version: int = 0) -> str:
    def trak(handler: bytes, scale: int, v: int) -> bytes:
        dates = bytes(16) if v else bytes(8)
        mdhd = atom(b"mdhd", bytes([v, 0, 0, 0]) + dates + struct.pack(">I", scale) + bytes(12 if v else 8))
        hdlr = atom(b"hdlr", bytes(8) + handler + bytes(13))
        return atom(b"trak", atom(b"tkhd", bytes(84)) + atom(b"mdia", mdhd + hdlr))

    moov = atom(b"moov", atom(b"mvhd", bytes(100)) + trak(b"vide", 600, 0) + trak(b"soun", rate, version))
    path = os.path.join(str(folder), name)
    with open(path, "wb") as f:
        f.write(atom(b"ftyp", b"M4A \0\0\0\0") + moov + atom(b"mdat", bytes(64)))
    return path


# ---- 1. the sample rate of a file the collection gives no rate for

def test_a_track_claims_no_rate_before_one_is_read():
    assert Track().samplerate == 0


def test_the_rate_is_read_in_the_header_of_each_format(tmp_path):
    assert tags.rate(audio(tmp_path, "a.wav", 48000)) == 48000
    assert tags.rate(audio(tmp_path, "a.flac", 96000)) == 96000
    assert tags.rate(audio(tmp_path, "a.aiff", 32000)) == 32000
    assert tags.rate(m4a(tmp_path, "a.m4a", 48000)) == 48000
    assert tags.rate(m4a(tmp_path, "b.m4a", 96000, version=1)) == 96000
    assert tags.rate(mp3(tmp_path)) == 44100


def test_a_file_that_is_not_there_or_not_audio_has_no_rate(tmp_path):
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not a wave file at all")
    short = tmp_path / "short.m4a"
    short.write_bytes(atom(b"ftyp", b"M4A \0\0\0\0") + atom(b"moov", atom(b"trak", b"\0\0\0\x09mdia\0")))
    assert tags.rate(str(tmp_path / "gone.wav")) == 0
    assert tags.rate(str(broken)) == 0
    assert tags.rate(str(short)) == 0
    assert tags.rate("con.wav") == 0


def test_fill_reads_the_rate_of_a_track_that_only_lacks_it(tmp_path):
    t = Track(path=audio(tmp_path, "a.wav", 48000), duration=20.0, bitrate=1411)
    tags.fill(t)
    assert (t.samplerate, t.duration, t.bitrate) == (48000, 20.0, 1411)
    known = Track(path=t.path, duration=20.0, samplerate=22050)
    with patch.object(tags, "rate") as read:
        tags.fill(known)
    read.assert_not_called()
    assert known.samplerate == 22050
    m = Track(path=m4a(tmp_path, "a.m4a", 48000))
    tags.fill(m)
    assert m.samplerate == 48000
    gone = Track(path=str(tmp_path / "gone.flac"), duration=10.0)
    tags.fill(gone)
    assert gone.samplerate == 0


def test_a_track_with_nothing_known_still_gets_its_duration(tmp_path):
    t = Track(path=audio(tmp_path, "a.flac", 96000, 2.0))
    tags.fill(t)
    assert (t.samplerate, round(t.duration, 3)) == (96000, 2.0)
    assert t.bitrate > 0


# the stored rate is 0 after a Traktor import, 44100 in a project saved before
@pytest.mark.parametrize("stored", [0, 44100])
@pytest.mark.parametrize("name, rate", [("a.wav", 48000), ("a.flac", 96000), ("a.aiff", 44100)])
def test_the_cues_go_to_mixxx_at_the_rate_of_the_file(tmp_path, name, rate, stored):
    t = Track(title="t", path=audio(tmp_path, name, rate), duration=20.0, samplerate=stored)
    t.cues.append(Cue(kind=CUE, start=500.0, hotcue=0))
    out = tmp_path / "out"
    mixxx.export([Node("playlist", "P", tracks=[t])], str(out))
    con = sqlite3.connect(str(out / mixxx.DB_NAME))
    try:
        row = con.execute(
            "select l.samplerate, c.position from cues c join library l on l.id = c.track_id where c.hotcue = 0"
        ).fetchone()
    finally:
        con.close()
    assert row == (rate, 0.5 * 2 * rate)
    assert t.samplerate == stored


def test_the_rate_for_mixxx_when_the_header_cannot_tell(tmp_path):
    assert mixxx.rate_of(Track(path=str(tmp_path / "gone.wav"))) == 44100
    assert mixxx.rate_of(Track(path=str(tmp_path / "gone.wav"), samplerate=48000)) == 48000
    assert mixxx.rate_of(Track(path=m4a(tmp_path, "a.m4a", 48000), samplerate=44100)) == 48000
    # the rate of an MP3 was read in its header when the collection was opened
    with patch.object(tags, "rate") as read:
        assert mixxx.rate_of(Track(path=str(tmp_path / "a.mp3"), samplerate=48000)) == 48000
    read.assert_not_called()
    assert mixxx.rate_of(Track(path=mp3(tmp_path))) == 44100


def test_rekordbox_xml_never_gets_a_rate_of_zero(tmp_path):
    el = rbxml.track_el(Track(title="t", path=str(tmp_path / "a.wav")), 1, str(tmp_path / "a.wav"))
    assert el.get("SampleRate") == "44100"
    el = rbxml.track_el(Track(title="t", path=str(tmp_path / "a.wav"), samplerate=96000), 1, str(tmp_path / "a.wav"))
    assert el.get("SampleRate") == "96000"


# ---- 2. the integer tempo is taken only when it holds on the track

def kicks(bpm: float, seconds: float, jitter: float = 0.0, rate: int = 11025, first: float = 0.1):
    rng = np.random.default_rng(7)
    y = np.zeros(int(seconds * rate), dtype="float32")
    n = int(0.08 * rate)
    kick = (np.exp(-np.arange(n) / (0.015 * rate)) * np.sin(2 * np.pi * 60 * np.arange(n) / rate + 0.5)).astype("float32")
    h = int(0.02 * rate)
    hat = (np.exp(-np.arange(h) / (0.004 * rate)) * rng.standard_normal(h) * 0.3).astype("float32")
    period, count = 60 / bpm, 0
    while first + count * period < seconds - 0.3:
        at = first + count * period
        i = max(0, int(round((at + rng.normal(0, jitter / 1000) if jitter else at) * rate)))
        y[i : i + n] += kick
        j = int(round((at + period / 2) * rate))
        y[j : j + h] += hat[: len(y[j : j + h])]
        count += 1
    return y, rate, count


@pytest.mark.parametrize("true", [127.96, 128.04, 99.97])
def test_a_tempo_a_few_hundredths_beside_an_integer_is_kept(true):
    y, rate, count = kicks(true, 300)
    r = beatdetect.detect(y, rate)
    assert abs(r.bpm - true) < 0.005
    assert r.first_beat_ms < 250
    last = 100 + (count - 1) * 60000 / true
    assert abs(r.first_beat_ms + (count - 1) * 60000 / r.bpm - last) < 10


@pytest.mark.parametrize("true, seconds, jitter", [(128.0, 60, 8.0), (128.0, 300, 20.0), (174.0, 60, 8.0), (90.0, 60, 20.0), (100.0, 300, 8.0)])
def test_a_whole_tempo_played_loosely_is_still_whole(true, seconds, jitter):
    y, rate, _count = kicks(true, seconds, jitter)
    assert beatdetect.detect(y, rate).bpm == true


def test_the_integer_is_weighed_against_the_measured_tempo():
    y, rate, _count = kicks(127.96, 300)
    flux, _origin = beatdetect.onset_curve(y, rate)
    step = beatdetect.HOP / rate
    measured = 60 / (127.96 * step)
    whole = 60 / (128 * step)
    assert beatdetect.snap_tempo(flux, measured, step) == measured
    # outside the tolerance nothing is weighed
    assert beatdetect.snap_tempo(flux, 60 / (127.9 * step), step) == 60 / (127.9 * step)
    y, rate, _count = kicks(128.0, 300)
    flux, _origin = beatdetect.onset_curve(y, rate)
    assert beatdetect.snap_tempo(flux, 60 / (127.98 * step), step) == whole


# ---- 3. a sub-folder that cannot be listed

def test_an_unreadable_sub_folder_is_a_line_of_the_results_and_the_check_goes_on(tmp_path):
    for name in ("ok", "locked", "zz"):
        (tmp_path / name).mkdir()
    one, three = audio(tmp_path / "ok", "one.wav", 44100), audio(tmp_path / "zz", "three.wav", 44100)
    audio(tmp_path / "locked", "two.wav", 44100)
    locked = str(tmp_path / "locked")
    scandir = os.scandir

    def refuse(path):
        if os.path.normcase(str(path)) == os.path.normcase(locked):
            raise PermissionError(13, "Access is denied", str(path))
        return scandir(path)

    with (
        patch.object(os, "scandir", refuse),
        patch.object(audiocheck, "isolated_check", lambda path, *a: audiocheck.Result(path, "Decoded", "")),
    ):
        results = audiocheck.scan([], str(tmp_path), False)
    found = {(os.path.normcase(r.path), r.status) for r in results}
    assert found == {
        (os.path.normcase(os.path.abspath(one)), "Decoded"),
        (os.path.normcase(os.path.abspath(three)), "Decoded"),
        (os.path.normcase(locked), "Unreadable"),
    }
    assert results[-1].status == "Unreadable" and "denied" in results[-1].detail


def test_a_folder_that_is_not_there_is_still_refused(tmp_path):
    with pytest.raises(OSError):
        audiocheck.scan([], str(tmp_path / "gone"), False)


# ---- 4. a FLAC behind an ID3v2 tag

def flac(folder, name: str = "a.flac") -> str:
    path = audio(folder, name, 44100, 2.0)
    with open(path, "rb") as f:
        body = f.read()
    info, rest = body[4:42], body[42:]
    text = b"TITLE=Hello"
    comment = struct.pack("<I", 4) + b"test" + struct.pack("<I", 1) + struct.pack("<I", len(text)) + text
    block = bytes([4 | (info[0] & 0x80)]) + len(comment).to_bytes(3, "big") + comment
    with open(path, "wb") as f:
        f.write(b"fLaC" + bytes([info[0] & 0x7F]) + info[1:] + block + rest)
    return path


def id3(version: int, footer: bool = False) -> bytes:
    frame = b"TIT2" + (6).to_bytes(4, "big") + b"\0\0" + b"\x03Other"
    pad = frame + bytes(90)
    size = bytes([0, 0, len(pad) >> 7, len(pad) & 127])
    return b"ID3" + bytes([version, 0, 0x10 if footer else 0]) + size + pad + (b"3DI" + bytes([version, 0, 0x10]) + size if footer else b"")


@pytest.mark.parametrize("version, footer", [(3, False), (4, False), (4, True)])
def test_a_flac_behind_an_id3_tag_is_read_as_the_flac_it_is(tmp_path, version, footer):
    plain = flac(tmp_path)
    with open(plain, "rb") as f:
        body = f.read()
    front = str(tmp_path / "front.flac")
    with open(front, "wb") as f:
        f.write(id3(version, footer) + body)
    assert tagfile.identify(plain) == tagfile.identify(front) == tagfile.Info("FLAC", 2.0)
    assert tags.basic(plain) == tags.basic(front) == {"title": "Hello"}
    assert tags.comments(front) == {"TITLE": "Hello"}
    assert audiocheck.check_file(front, False).status == "Headers readable"
    # with a v2.4 footer the decoder itself does not open the file: "Not checked", which is not a fault of the file
    assert audiocheck.check_file(front, True).status == ("Not checked" if footer else "Decoded")


def test_writing_into_such_a_flac_is_still_refused_and_leaves_it_alone(tmp_path):
    path = flac(tmp_path)
    with open(path, "rb") as f:
        body = id3(3) + f.read()
    with open(path, "wb") as f:
        f.write(body)
    with pytest.raises(ValueError, match="Not a FLAC file"):
        tagwrite.write(path, {"title": "New"})
    with open(path, "rb") as f:
        assert f.read() == body
    assert [n for n in os.listdir(tmp_path) if n != "a.flac"] == []


def test_an_id3_tag_in_front_of_something_else_is_not_a_flac(tmp_path):
    assert tagfile.identify(mp3(tmp_path, id3=300)).format == "MP3"
    junk = tmp_path / "junk.flac"
    junk.write_bytes(id3(3) + bytes(4000))
    assert tagfile.identify(str(junk)) is None
    assert tags.basic(str(junk)) == {}
    assert audiocheck.check_file(str(junk), False).status == "Suspect"
