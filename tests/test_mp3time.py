# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.3
# Fonction du fichier : Tests for the MP3 and AAC start correction between Traktor, rekordbox, Mixxx and the decoded audio.

import os
import struct
import sqlite3
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import soundfile as sf

from djapp.analysis import Audio
from djapp.export import mixxx, nml, rbxml
from djapp.export.cdj import usb
from djapp.model import CUE, LOOP, Cue, Node, Track
from djapp.mp3time import engine_shift, from_engine, from_mixxx, from_vdj, lead_samples, mixxx_shift, to_audio, to_decks, vdj_shift
from djapp.sources import mixxx as mixxx_reader
from djapp.sources import nml as reader
from djapp.sources import folder, m3u, note_lead, project
from djapp.sources import vdj as vdj_reader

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

def box(name: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), name) + body

# an MP4 file as far as the lead reads it. edits: the media times of its edit list, None for no edit list
def m4a(folder, name="a.m4a", edits=None, codec=b"mp4a", rate=44100, wide=False):
    elst = b""
    if edits is not None:
        rows = b"".join(struct.pack(">QqI" if wide else ">IiI", 1000, m, 0x10000) for m in edits)
        elst = box(b"edts", box(b"elst", bytes([1 if wide else 0, 0, 0, 0]), struct.pack(">I", len(edits)), rows))
    mdhd = box(b"mdhd", bytes(12), struct.pack(">II", rate, 0), bytes(4))
    hdlr = box(b"hdlr", bytes(8), b"soun", bytes(13))
    stsd = box(b"stsd", bytes(4), struct.pack(">I", 1), box(codec, bytes(28)))
    trak = box(b"trak", elst, box(b"mdia", mdhd, hdlr, box(b"minf", box(b"stbl", stsd))))
    p = os.path.join(str(folder), name)
    with open(p, "wb") as f:
        f.write(box(b"ftyp", b"M4A ", bytes(4)) + box(b"moov", trak) + box(b"mdat", bytes(64)))
    return p

AAC = 2112 * 1000 / 44100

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
    heard = type("Heard", (), {"ok": True})
    monkeypatch.setattr("djapp.analysis.Audio", lambda path, lead=0.0, **_: asked.append(lead) or heard)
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

# ----------------------------------------------------------------
# VirtualDJ starts where the decoded audio starts, but keeps the decoder delay on an MP3 whose tag frame names no encoder
DELAY = 529 * 1000 / 44100

@pytest.mark.parametrize(
    "fields, shift",
    [({}, 0.0), ({"encoder": b""}, DELAY), ({"tag": b"Xing", "encoder": b""}, DELAY), ({"tag": None}, 0.0), ({"encoder": b"Lavf"}, 0.0)],
)
def test_what_virtualdj_counts_after_the_audio(tmp_path, fields, shift):
    assert vdj_shift(mp3(tmp_path, **fields)) == pytest.approx(shift)

def test_virtualdj_counts_as_the_audio_on_other_files(tmp_path):
    assert vdj_shift(m4a(tmp_path)) == 0.0
    assert vdj_shift(str(tmp_path / "gone.mp3")) == 0.0
    assert vdj_shift(str(tmp_path / "a.wav")) == 0.0

def vdj_db(folder, song, phase=None):
    db = folder / "database.xml"
    scan = '<Scan Bpm="0.5"/>' if phase is None else f'<Scan Bpm="0.5" Phase="{phase}"/>'
    db.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><VirtualDJ_Database Version="2026">'
        f'<Song FilePath="{song}" FileSize="1"><Tags Title="t"/>{scan}'
        '<Poi Pos="0.25" Type="beatgrid"/><Poi Pos="1.0" Num="1" Type="cue"/><Poi Pos="0.0" Num="2" Type="cue"/>'
        "</Song></VirtualDJ_Database>",
        encoding="utf-8",
    )
    return vdj_reader.load(str(db))[-1].tracks[0]

def test_virtualdj_positions_of_an_unnamed_mp3_land_on_the_audio(tmp_path):
    t = vdj_db(tmp_path, mp3(tmp_path, encoder=b""))
    assert [c.start for c in t.cues] == [pytest.approx(1000 - DELAY), 0.0]
    assert t.grid == pytest.approx(250 - DELAY)
    assert t.lead == pytest.approx(1681 * 1000 / 44100)
    # Traktor gets them 1152 samples later than VirtualDJ has them
    assert to_decks(t).cues[0].start == pytest.approx(1000 + 1152 * 1000 / 44100, abs=1e-5)

def test_virtualdj_positions_of_a_named_mp3_stay(tmp_path):
    t = vdj_db(tmp_path, mp3(tmp_path))
    assert [c.start for c in t.cues] == [1000.0, 0.0]
    assert t.grid == 250.0

def test_a_virtualdj_first_beat_inside_the_delay_moves_to_the_next_bar(tmp_path):
    p = mp3(tmp_path, encoder=b"")
    t = track(p, grid=5.0)
    from_vdj(t)
    assert t.grid == pytest.approx(5 - DELAY + 2000)
    # a beat VirtualDJ already puts before the file stays before it
    early = vdj_db(tmp_path, p, phase=-0.361)
    assert early.grid == pytest.approx(-361 - DELAY)

# Engine DJ keeps the same delay, and drops the edit of an AAC file once more
def test_what_engine_counts_after_the_audio(tmp_path):
    assert engine_shift(mp3(tmp_path)) == 0.0
    assert engine_shift(mp3(tmp_path, name="b.mp3", encoder=b"")) == pytest.approx(DELAY)
    assert engine_shift(m4a(tmp_path)) == 0.0
    assert engine_shift(m4a(tmp_path, name="b.m4a", edits=[2048])) == pytest.approx(-2048 / 44.1)
    assert engine_shift(m4a(tmp_path, name="c.m4a", codec=b"alac", edits=[2048])) == 0.0
    assert vdj_shift(m4a(tmp_path, name="d.m4a", edits=[2048])) == 0.0

def test_engine_positions_land_on_the_audio(tmp_path):
    late = track(mp3(tmp_path, encoder=b""))
    from_engine(late)
    assert late.grid == pytest.approx(500 - DELAY)
    t = track(m4a(tmp_path, edits=[2048]))
    note_lead(t)
    from_engine(t)
    assert [c.start for c in t.cues] == pytest.approx([1000 + 2048 / 44.1, 2000 + 2048 / 44.1])
    assert t.grid == pytest.approx(500 + 2048 / 44.1)

# AAC in an MP4 file: the decoder drops what the edit list says, the decks 2112 samples less that amount
@pytest.mark.parametrize(
    "fields, samples",
    [
        ({}, -2112),
        ({"edits": [0]}, -2112),
        ({"edits": [2048]}, 1984),
        ({"edits": [1024]}, -64),
        ({"edits": [-1, 2048]}, 1984),
        ({"edits": [2048], "wide": True}, 1984),
        ({"edits": [4096]}, 4096),
        ({"edits": []}, -2112),
        ({"name": "a.mp4"}, -2112),
        ({"codec": b"alac"}, 0),
        ({"codec": b"alac", "name": "a.alac", "edits": [2048]}, 0),
    ],
)
def test_lead_of_each_aac_file(tmp_path, fields, samples):
    assert lead_samples(m4a(tmp_path, **fields)) == (samples, 44100)

def test_the_lead_of_an_aac_file_is_in_samples_at_its_own_rate(tmp_path):
    p = m4a(tmp_path, rate=48000)
    assert lead_samples(p) == (-2112, 48000)
    t = track(p)
    to_audio(t)
    assert t.lead == pytest.approx(-44.0) and t.samplerate == 48000

def test_a_real_aac_file_and_files_that_are_not_one(tmp_path):
    assert lead_samples(os.path.join(os.path.dirname(__file__), "media", "tone.m4a")) == (-64, 44100)
    junk = tmp_path / "junk.m4a"
    junk.write_bytes(b"x" * 64)
    cut = tmp_path / "cut.m4a"
    cut.write_bytes(open(m4a(tmp_path, edits=[2048]), "rb").read()[:70])
    raw = tmp_path / "raw.aac"
    raw.write_bytes(b"\xff\xf1" + bytes(64))
    for p in (str(junk), str(cut), str(raw), str(tmp_path / "gone.m4a"), str(tmp_path / "con.m4a")):
        assert lead_samples(p) == (0, 0)

def test_traktor_round_trip_of_an_aac_file_gives_the_same_numbers(tmp_path):
    p = m4a(tmp_path)
    t = track(p)
    nml.export([Node("playlist", "p", tracks=[t])], str(tmp_path / "in"))
    nodes = reader.load(str(tmp_path / "in" / "collection.nml"))
    got = nodes[0].tracks[0]
    # Traktor starts after the decoded audio: its positions are later on the waveform
    assert got.lead == pytest.approx(-AAC)
    assert got.grid == pytest.approx(500 + AAC)
    assert [c.start for c in got.cues] == pytest.approx([1000 + AAC, 2000 + AAC])
    assert got.cues[1].length == 500
    os.remove(p)
    nml.export(nodes, str(tmp_path / "out"))
    back = ET.parse(tmp_path / "out" / "collection.nml").find(".//ENTRY")
    assert starts(back) == [500.0, 1000.0, 2000.0]

def test_an_aac_file_whose_edit_drops_its_start_goes_the_other_way(tmp_path):
    t = track(m4a(tmp_path, edits=[2048]))
    to_audio(t)
    assert t.grid == pytest.approx(500 - 1984 / 44.1)
    assert to_decks(t).grid == 500.0

def test_rekordbox_gets_the_traktor_positions_of_an_aac_file(tmp_path):
    t = track(m4a(tmp_path))
    before = ET.tostring(rbxml.track_el(t, 1, t.path))
    to_audio(t)
    assert t.grid != 500.0
    assert ET.tostring(rbxml.track_el(t, 1, t.path)) == before

def test_first_beat_and_cue_in_the_start_the_decks_drop(tmp_path):
    t = Track(title="t", path=m4a(tmp_path), bpm=120.0, duration=200.0, grid=20.0)
    t.cues = [Cue("", CUE, 0.0, 0.0, 0), Cue("", CUE, 30.0, 0.0, 1), Cue("", CUE, 1000.0, 0.0, 2)]
    note_lead(t)
    assert t.lead == pytest.approx(-AAC) and t.grid == 20.0
    back = to_decks(t)
    assert back.grid == pytest.approx(2020 - AAC, abs=1e-5)
    assert [c.start for c in back.cues] == pytest.approx([0.0, 0.0, 1000 - AAC], abs=1e-5)
    assert back.lead == 0.0

def test_a_project_keeps_a_negative_lead(tmp_path):
    t = track(m4a(tmp_path))
    to_audio(t)
    f = str(tmp_path / "p.json")
    project.save(f, [Node("playlist", "p", tracks=[t])], {})
    nodes, _ = project.read(f)
    assert nodes[0].tracks[0].lead == pytest.approx(-AAC)
    assert to_decks(nodes[0].tracks[0]).grid == 500.0

def test_mixxx_counts_an_aac_file_from_before_its_edit(tmp_path):
    t = track(m4a(tmp_path))
    from_mixxx(t)
    assert t.lead == pytest.approx(-AAC) and [c.start for c in t.cues] == [1000.0, 2000.0]
    assert mixxx_shift(t) == 0.0
    cut = track(m4a(tmp_path, name="b.m4a", edits=[2048]))
    from_mixxx(cut)
    assert [c.start for c in cut.cues] == pytest.approx([1000 - 2048 / 44.1, 2000 - 2048 / 44.1])
    assert mixxx_shift(cut) == pytest.approx(2048 / 44.1)

def test_alac_and_lossless_files_have_no_lead(tmp_path):
    t = track(m4a(tmp_path, codec=b"alac"))
    to_audio(t)
    assert t.lead == 0.0 and t.grid == 500.0 and to_decks(t) is t

def test_the_key_waveform_of_an_aac_file_loses_the_start_the_decks_drop(tmp_path):
    audio = Audio(click(tmp_path), lead=-AAC / 1000)
    assert audio.seconds == pytest.approx(3 - AAC / 1000, abs=0.001)
    top = np.max([audio.at(len(audio.fine[0])).low, audio.fine[1], audio.fine[2]], axis=0)
    assert int(np.argmax(top)) / 150 == pytest.approx(1 - AAC / 1000, abs=0.01)

def test_the_analysis_of_a_key_asks_for_the_lead_of_an_aac_file(tmp_path, monkeypatch):
    asked = []
    heard = type("Heard", (), {"ok": True})
    monkeypatch.setattr("djapp.analysis.Audio", lambda path, lead=0.0, **_: asked.append(lead) or heard)
    monkeypatch.setattr(usb.anlz, "build", lambda *_: (b"", b""))
    usb.anlz_job(Track(path=m4a(tmp_path)), "/a.m4a")
    assert asked == [pytest.approx(-AAC / 1000)]

