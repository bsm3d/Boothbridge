# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.2.0
# Fonction du fichier : Tests for the MP3 start correction between Traktor, rekordbox, Mixxx and the decoded audio.

import os
import sqlite3
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import soundfile as sf

from djapp.analysis import Audio
from djapp.export import mixxx, nml, rbxml
from djapp.export.cdj import usb
from djapp.model import CUE, LOOP, Cue, Node, Track
from djapp.mp3time import lead_samples, to_audio, to_decks
from djapp.sources import mixxx as mixxx_reader
from djapp.sources import nml as reader
from djapp.sources import folder, m3u, project

FRAME = 417  # 128 kbps, 44.1 kHz, stereo
LAME = (1152 + 529 + 576) * 1000 / 44100

# ------------------------------------------------------------
def mp3(folder, name="a.mp3", tag=b"Info", encoder=b"LAME3.100", delay=576, id3=0):
    plain = b"\xff\xfb\x90\x00".ljust(FRAME, b"\0")
    first = bytearray(plain)
    if tag:
        first[36:44] = tag + b"\0\0\0\x0f"
        first[156:165] = encoder.ljust(9, b"\0")
        first[177:180] = (delay << 12).to_bytes(3, "big")
    head = b"ID3\x04\0\0" + bytes([0, 0, id3 >> 7, id3 & 127]) + bytes(id3) if id3 else b""
    p = os.path.join(str(folder), name)
    with open(p, "wb") as f:
        f.write(head + bytes(first) + plain * 4)
    return p

def track(path, grid=500.0, bpm=120.0, **fields):
    t = Track(title="t", path=path, bpm=bpm, duration=200.0, grid=grid, **fields)
    t.cues = [Cue("a", CUE, 1000.0, 0.0, 0), Cue("b", LOOP, 2000.0, 500.0, 1)]
    return t

def starts(el):
    return [float(c.get("START")) for c in el.findall("CUE_V2")]

# ------------------------------------------------------------
@pytest.mark.parametrize(
    "fields, samples",
    [
        ({}, 2257),
        ({"tag": b"Xing"}, 2257),
        ({"id3": 1000}, 2257),
        ({"encoder": b"Lavf"}, 2257),
        ({"encoder": b""}, 1681),
        ({"tag": b""}, 0),
    ],
)
def test_lead_of_each_header(tmp_path, fields, samples):
    assert lead_samples(mp3(tmp_path, **fields)) == (samples, 44100)

def test_no_lead_without_a_readable_mp3(tmp_path):
    other = tmp_path / "a.flac"
    other.write_bytes(b"fLaC")
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"x" * 64)
    for p in (str(other), str(junk), str(tmp_path / "gone.mp3"), str(tmp_path / "con.mp3"), ""):
        assert lead_samples(p) == (0, 0)

# ----------------------------------------------------------------
def test_traktor_round_trip_gives_the_same_numbers(tmp_path):
    p = mp3(tmp_path)
    t = track(p)
    nml.export([Node("playlist", "p", tracks=[t])], str(tmp_path / "in"))
    src = str(tmp_path / "in" / "collection.nml")
    nodes = reader.load(src)
    got = nodes[0].tracks[0]
    assert got.grid == pytest.approx(500 - LAME)
    assert [c.start for c in got.cues] == pytest.approx([1000 - LAME, 2000 - LAME])
    assert got.cues[1].length == 500
    # the file can be unplugged before the export
    os.remove(p)
    nml.export(nodes, str(tmp_path / "out"))
    back = ET.parse(tmp_path / "out" / "collection.nml").find(".//ENTRY")
    assert starts(back) == [500.0, 1000.0, 2000.0]

def test_rekordbox_gets_the_traktor_positions(tmp_path):
    t = track(mp3(tmp_path))
    before = ET.tostring(rbxml.track_el(t, 1, t.path))
    to_audio(t)
    assert t.grid != 500.0
    assert ET.tostring(rbxml.track_el(t, 1, t.path)) == before

# ------------------------------------------------------------
def test_first_beat_and_cue_inside_the_lead(tmp_path):
    t = track(mp3(tmp_path), grid=20.0)
    t.cues = [Cue("", CUE, 0.0, 0.0, 0), Cue("", CUE, 30.0, 0.0, 1)]
    to_audio(t)
    assert t.grid == pytest.approx(2020 - LAME)
    assert [c.start for c in t.cues] == [0.0, 0.0]
    back = to_decks(t)
    assert back.grid == 20.0 and back.cues[0].start == 0.0

def test_a_track_is_corrected_once_and_others_are_left_alone(tmp_path):
    t = track(mp3(tmp_path))
    to_audio(t)
    grid = t.grid
    to_audio(t)
    assert t.grid == grid
    plain = track(mp3(tmp_path, "b.mp3", tag=b""))
    to_audio(plain)
    assert plain.grid == 500.0 and to_decks(plain) is plain

def test_a_project_keeps_the_lead(tmp_path):
    t = track(mp3(tmp_path))
    to_audio(t)
    f = str(tmp_path / "p.json")
    project.save(f, [Node("playlist", "p", tracks=[t])], {})
    nodes, _ = project.read(f)
    assert to_decks(nodes[0].tracks[0]).grid == 500.0

# ------------------------------------------------------------
def test_mixxx_counts_the_delay_but_not_the_tag_frame(tmp_path):
    t = track(mp3(tmp_path))
    to_audio(t)
    mixxx.export([Node("playlist", "p", tracks=[t])], str(tmp_path / "out"))
    with sqlite3.connect(tmp_path / "out" / "mixxxdb.sqlite") as con:
        pos = con.execute("select position from cues where hotcue = 0").fetchone()[0]
    assert pos / 88.2 == pytest.approx(1000 - 1152 / 44.1)

# ----------------------------------------------------------------
def mixxx_db(folder, path, positions):
    t = Track(title="t", path=path, duration=200.0)
    t.cues = [Cue(str(i), CUE, 1.0, 0.0, i) for i in range(len(positions))]
    mixxx.export([Node("playlist", "p", tracks=[t])], str(folder))
    f = str(folder / "mixxxdb.sqlite")
    with sqlite3.connect(f) as con:
        for i, pos in enumerate(positions):
            con.execute("update cues set position = ? where hotcue = ?", (pos, i))
    con.close()
    return f

@pytest.mark.parametrize(
    "fields, ahead", [({}, 1105), ({"encoder": b""}, 529), ({"tag": b""}, -1152)]
)
def test_mixxx_cues_land_on_the_audio_and_go_back(tmp_path, fields, ahead):
    positions = [88200.0, 0.0]
    nodes = mixxx_reader.load(mixxx_db(tmp_path / "in", mp3(tmp_path, **fields), positions))
    t = nodes[0].tracks[0]
    cues = sorted(t.cues, key=lambda c: c.hotcue)
    assert cues[0].start == pytest.approx(1000 - ahead / 44.1)
    assert cues[1].start == 0.0
    mixxx.export(nodes, str(tmp_path / "out"))
    with sqlite3.connect(tmp_path / "out" / "mixxxdb.sqlite") as con:
        back = [r[0] for r in con.execute("select position from cues order by hotcue")]
    assert back == pytest.approx(positions)

# Traktor is one whole frame later than Mixxx, with or without a tag
@pytest.mark.parametrize("tag", [b"Info", b""])
def test_mixxx_to_traktor(tmp_path, tag):
    nodes = mixxx_reader.load(mixxx_db(tmp_path / "in", mp3(tmp_path, tag=tag), [88200.0]))
    el = nml.entry(nodes[0].tracks[0], "C:/a.mp3")
    assert starts(el) == pytest.approx([1000 + 1152 / 44.1], abs=1e-5)

def test_a_lossless_file_is_the_same_in_mixxx(tmp_path):
    f = tmp_path / "a.flac"
    f.write_bytes(b"fLaC")
    nodes = mixxx_reader.load(mixxx_db(tmp_path / "in", str(f), [88200.0]))
    assert nodes[0].tracks[0].cues[0].start == 1000.0

# ----------------------------------------------------------------
def click(folder, at=1.0):
    y = np.zeros(44100 * 3, dtype="float32")
    y[round(at * 44100) : round(at * 44100) + 60] = 0.9
    p = str(folder / "click.wav")
    sf.write(p, y, 44100)
    return p

@pytest.mark.parametrize("lead", [0.0, 2257 / 44100])
def test_the_key_waveform_is_drawn_after_the_lead(tmp_path, lead):
    audio = Audio(click(tmp_path), lead=lead)
    assert audio.seconds == pytest.approx(3 + lead, abs=0.001)
    top = np.max([audio.at(len(audio.fine[0])).low, audio.fine[1], audio.fine[2]], axis=0)
    assert int(np.argmax(top)) / 150 == pytest.approx(1 + lead, abs=0.01)

def test_the_analysis_of_a_key_asks_for_the_lead(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr("djapp.analysis.Audio", lambda path, lead=0.0, **_: asked.append(lead))
    monkeypatch.setattr(usb.anlz, "build", lambda *_: (b"", b""))
    usb.anlz_job(Track(path=mp3(tmp_path)), "/a.mp3")
    usb.anlz_job(Track(path=mp3(tmp_path, "b.mp3", tag=b"")), "/b.mp3")
    assert asked == [pytest.approx(LAME / 1000), 0.0]

# a cue placed on the waveform of a file that came without any position
def test_folder_and_m3u_tracks_know_their_lead(tmp_path):
    p = mp3(tmp_path)
    (tmp_path / "l.m3u8").write_text("a.mp3\n", encoding="utf-8")
    for t in (folder.make_track(p), m3u.load(str(tmp_path / "l.m3u8"))[0].tracks[0]):
        t.cues = [Cue("", CUE, 1000.0, 0.0, 0)]
        assert to_decks(t).cues[0].start == pytest.approx(1000 + LAME, abs=1e-5)
