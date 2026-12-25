# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.3
# Fonction du fichier : Regression tests from the review of the readers: project copies and repair, lost files found again, MP3 lead, Mixxx marks, network volumes, file URLs, settings.

import json
import os
import sqlite3
import time
import xml.etree.ElementTree as ET
from unittest.mock import patch

import pytest

from djapp import autosave, settings, sources
from djapp.export import manifest
from djapp.model import CUE, Cue, Node, Track
from djapp.sources import engine, itunes, nml, project, rbxml, vdj
from djapp.sources import mixxx as mixxx_reader
from tests.test_engine import make_library
from tests.test_mp3time import LAME, mixxx_db, mp3


def tracks(n: int) -> list[Track]:
    return [Track(title=f"t{i}", path=f"C:/Music/t{i}.wav", duration=100.0 + i) for i in range(n)]


def doc_of(n: int, saved: str) -> bytes:
    doc = project.dump([Node("playlist", "Set", tracks=tracks(n))], {})
    doc["saved"] = saved
    return project.encode(doc)


@pytest.fixture
def copies(tmp_path, monkeypatch):
    folder = tmp_path / "copies"
    monkeypatch.setattr(autosave, "places", lambda: [folder])
    return folder


# ------------------------------------------------------------ the copies of a project

def test_a_save_keeps_a_copy_of_what_it_wrote_and_a_damaged_project_comes_back_as_saved(tmp_path, copies):
    path = str(tmp_path / "set.json")
    project.save(path, [Node("playlist", "Set", tracks=tracks(3))], {})
    autosave.snapshot([Node("playlist", "Set", tracks=tracks(40))], {}, path)
    project.save(path, [Node("playlist", "Set", tracks=tracks(41))], {})
    with open(path, "rb") as f:
        written = f.read()
    held = [p.read_bytes() for p in autosave.files(autosave.key_of(path))]
    assert written in held
    with open(path, "wb") as f:
        f.write(written[: len(written) // 2])
    nodes, cfg = project.read(path)
    assert len(nodes[0].tracks) == 41
    with open(cfg["recovered_from"], "rb") as f:
        assert f.read() == written


# the copy of the old file made when a save replaced it is the youngest file, the work done since is in an older one
def test_the_repair_takes_the_project_written_last_not_the_file_made_last(tmp_path, copies):
    path = str(tmp_path / "set.json")
    key = autosave.key_of(path)
    copies.mkdir()
    old = copies / f"{key}_2026y12m22d_12h00m00s.json"
    work = copies / f"{key}_2026y12m22d_11h58m00s.json"
    old.write_bytes(doc_of(3, "2026-12-22T10:00:00"))
    work.write_bytes(doc_of(40, "2026-12-22T11:58:00"))
    now = time.time()
    os.utime(work, (now - 120, now - 120))
    os.utime(old, (now, now))
    with open(path, "wb") as f:
        f.write(b'{"format": "boothbridge-project", "tracks": [')
    nodes, cfg = project.read(path)
    assert len(nodes[0].tracks) == 40
    assert cfg["recovered_from"] == str(work)


def test_the_time_a_copy_was_written_is_read_at_its_head_and_a_copy_without_one_counts_by_its_file(tmp_path):
    f = tmp_path / "a.json"
    f.write_bytes(doc_of(1, "2026-12-22T11:58:00"))
    assert project.saved_at(f) == "2026-12-22T11:58:00"
    f.write_bytes(b"\0" * 64)
    assert project.saved_at(f) == ""
    assert project.saved_at(tmp_path / "none.json") == ""


def test_two_copies_asked_in_one_second_are_both_kept_in_the_order_they_were_made(copies):
    with patch.object(autosave.time, "time", return_value=1_800_000_000.0):
        first = autosave.put("set-abc", b"one")
        second = autosave.put("set-abc", b"two")
        again = autosave.put("set-abc", b"two")
    assert first != second and again == second
    assert [p.read_bytes() for p in autosave.files("set-abc")] == [b"two", b"one"]


def test_a_file_that_is_already_among_the_copies_is_not_copied_again(tmp_path, copies):
    path = str(tmp_path / "set.json")
    project.save(path, [Node("playlist", "Set", tracks=tracks(3))], {})
    key = autosave.key_of(path)
    autosave.snapshot([Node("playlist", "Set", tracks=tracks(4))], {}, path)
    before = autosave.files(key)
    assert len(before) == 2
    # the copy of the file is not the newest one any more
    kept = autosave.keep_file(path)
    assert autosave.files(key) == before
    assert kept in before


# ------------------------------------------------------------ files found again in the music folder

def test_a_lost_file_takes_the_file_of_its_own_album_among_those_of_the_same_name(tmp_path):
    for album, size in (("Album A", 111), ("Album B", 222)):
        (tmp_path / album).mkdir()
        (tmp_path / album / "01 Intro.mp3").write_bytes(b"x" * size)
    found = sources.index_folder(str(tmp_path))
    a = sources.relocate("X:/Music/Album A/01 Intro.mp3", found)
    b = sources.relocate("X:/Music/Album B/01 Intro.mp3", found)
    assert os.path.getsize(a) == 111 and os.path.getsize(b) == 222
    resolve = sources.relocator(str(tmp_path))
    assert os.path.getsize(resolve("X:\\Music\\ALBUM B\\01 Intro.mp3")) == 222


def test_a_lost_file_that_could_be_two_different_files_stays_missing(tmp_path):
    for album, size in (("Album A", 111), ("Album B", 222)):
        (tmp_path / album).mkdir()
        (tmp_path / album / "01 Intro.mp3").write_bytes(b"x" * size)
    lost = "X:/Old/Elsewhere/01 Intro.mp3"
    assert sources.relocate(lost, sources.index_folder(str(tmp_path))) == lost
    assert sources.relocator(str(tmp_path))(lost) == lost


def test_two_copies_of_one_file_are_one_file_and_a_single_file_is_taken_wherever_it_is(tmp_path):
    for album in ("Album A", "Album B"):
        (tmp_path / album).mkdir()
        (tmp_path / album / "same.mp3").write_bytes(b"x" * 300)
    (tmp_path / "Album A" / "only.flac").write_bytes(b"y")
    found = sources.index_folder(str(tmp_path))
    assert os.path.basename(sources.relocate("X:/Old/Elsewhere/same.mp3", found)) == "same.mp3"
    assert os.path.exists(sources.relocate("X:/Old/Elsewhere/same.mp3", found))
    assert sources.relocate("X:/Old/Elsewhere/only.flac", found) == os.path.normpath(str(tmp_path / "Album A" / "only.flac"))


def test_the_formats_a_collection_can_point_at_are_found_again_too(tmp_path):
    for name in ("song.aac", "take.ogg", "a.mp3", "old.m4a", "clip.mp4", "song.alac", ".bb-tags-song.mp3", "notes.txt"):
        (tmp_path / name).write_bytes(b"x")
    found = sources.index_folder(str(tmp_path))
    assert sorted(found) == ["a.mp3", "clip.mp4", "old.m4a", "song.aac", "song.alac", "take.ogg"]
    assert sources.relocate("X:/Gone/song.aac", found) == os.path.normpath(str(tmp_path / "song.aac"))


# ------------------------------------------------------------ the lead of an MP3

def test_a_virtualdj_mp3_gets_its_lead_and_keeps_its_positions(tmp_path):
    song = mp3(tmp_path)
    db = tmp_path / "database.xml"
    db.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><VirtualDJ_Database Version="2026">'
        f'<Song FilePath="{song}" FileSize="1"><Tags Title="t"/><Scan Bpm="0.5"/>'
        '<Poi Pos="0.25" Type="beatgrid"/><Poi Pos="1.0" Num="1" Type="cue"/></Song></VirtualDJ_Database>',
        encoding="utf-8",
    )
    t = vdj.load(str(db))[-1].tracks[0]
    assert t.lead == pytest.approx(LAME)
    assert [c.start for c in t.cues] == [1000.0]
    assert t.grid == 250.0
    listed = tmp_path / "list.m3u"
    listed.write_text(mp3(tmp_path, name="b.mp3") + "\n", encoding="utf-8")
    assert vdj.load(str(listed))[0].tracks[0].lead == pytest.approx(LAME)


def id3(**frames) -> bytes:
    body = b""
    for name, value in frames.items():
        text = b"\x00" + value.encode("latin-1")
        body += name.encode("ascii") + len(text).to_bytes(4, "big") + b"\x00\x00" + text
    n = len(body)
    return b"ID3\x03\x00\x00" + bytes([(n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127]) + body


# attention -> bug = a playlist file opened as a source gave tracks with a name and a time only
def test_a_playlist_file_opened_as_a_source_reads_the_tags_of_its_files(tmp_path):
    tagged = mp3(tmp_path, name="tagged.mp3")
    audio = open(tagged, "rb").read()
    with open(tagged, "wb") as f:
        f.write(id3(TIT2="Real Title", TPE1="Real Artist", TALB="Real Album", TBPM="126", TKEY="Am", TCON="Techno") + audio)
    mp3(tmp_path, name="plain.mp3")
    listed = tmp_path / "set.m3u8"
    listed.write_text(
        "#EXTM3U\n#EXTINF:321,Wrong Artist - Wrong Title\ntagged.mp3\n"
        "#EXTINF:200,Listed Artist - Listed Title\nplain.mp3\n"
        "#EXTINF:100,Gone Artist - Gone Title\ngone.mp3\nbare.mp3\n",
        encoding="utf-8",
    )
    said = []
    got = sources.load(str(listed), "", lambda pct, text: said.append(text))[0].tracks
    assert [(t.title, t.artist) for t in got] == [
        ("Real Title", "Real Artist"),
        ("Listed Title", "Listed Artist"),
        ("Gone Title", "Gone Artist"),
        ("bare", ""),
    ]
    assert (got[0].album, got[0].genre, got[0].bpm) == ("Real Album", "Techno", 126.0)
    assert got[0].key and got[0].size > 0 and got[0].lead == pytest.approx(LAME)
    assert (got[1].album, got[1].bpm, got[2].duration, got[2].size) == ("", 0.0, 100.0, 0)
    assert said[0] == "Reading tags 0/4" and said[-1] == "4 tracks"


def test_an_engine_mp3_gets_its_lead_and_keeps_its_positions(tmp_path):
    db = make_library(tmp_path)
    before = next(t for n in sources.load(str(db)) for t in sources_tracks(n) if t.title == "One")
    assert before.lead == 0.0
    os.makedirs(os.path.dirname(before.path), exist_ok=True)
    mp3(os.path.dirname(before.path), name=os.path.basename(before.path))
    after = next(t for n in engine.load(str(db)) for t in sources_tracks(n) if t.title == "One")
    assert after.lead == pytest.approx(LAME)
    assert [(c.start, c.length) for c in after.cues] == [(c.start, c.length) for c in before.cues]
    assert after.grid == before.grid


def sources_tracks(n: Node) -> list[Track]:
    return [t for c in n.children for t in sources_tracks(c)] if n.is_folder else list(n.tracks)


def test_a_project_track_found_again_gets_its_lead_only_while_it_has_no_position(tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    mp3(music, name="bare.mp3")
    mp3(music, name="cued.mp3")
    bare = Track(title="bare", path="X:/Gone/bare.mp3")
    cued = Track(title="cued", path="X:/Gone/cued.mp3", cues=[Cue("a", CUE, 1000.0, 0.0, 0)])
    path = str(tmp_path / "set.json")
    with open(path, "wb") as f:
        f.write(project.encode(project.dump([Node("playlist", "Set", tracks=[bare, cued])], {})))
    got = {t.title: t for t in project.load(path, str(music))[0].tracks}
    assert os.path.exists(got["bare"].path) and os.path.exists(got["cued"].path)
    assert got["bare"].lead == pytest.approx(LAME)
    assert got["cued"].lead == 0.0
    assert got["cued"].cues[0].start == 1000.0


# ------------------------------------------------------------ Mixxx marks

# type 7 is the outro: Mixxx keeps a mark that has an end and no start as position -1 and the end in length
@pytest.mark.parametrize("length, starts", [(88200 * 60, [1000.0, 60000.0]), (0, [1000.0])])
def test_a_mixxx_mark_without_a_start_is_its_end_or_nothing_and_never_before_the_track(tmp_path, length, starts):
    f = tmp_path / "a.flac"
    f.write_bytes(b"fLaC")
    db = mixxx_db(tmp_path / "in", str(f), [88200.0])
    with sqlite3.connect(db) as con:
        con.execute("insert into cues (track_id, type, position, length, hotcue) select track_id, 7, -1, ?, -1 from cues limit 1", (length,))
        con.execute("insert into cues (track_id, type, position, length, hotcue) select track_id, 1, -500, 0, 5 from cues limit 1")
    con.close()
    t = mixxx_reader.load(db)[0].tracks[0]
    assert sorted(c.start for c in t.cues) == starts
    assert all(c.start >= 0 for c in t.cues)


# ------------------------------------------------------------ paths

def test_a_traktor_location_on_a_network_share_keeps_its_share(tmp_path):
    loc = ET.Element("LOCATION", VOLUME="\\\\NAS\\music", DIR="/:House/:", FILE="a.mp3")
    assert nml.location_path(loc) == os.path.normpath("\\\\NAS\\music/House/a.mp3")
    loc = ET.Element("LOCATION", VOLUME="//NAS/music", DIR="/:House/:", FILE="a.mp3")
    assert nml.location_path(loc) == os.path.normpath("//NAS/music/House/a.mp3")
    loc = ET.Element("LOCATION", VOLUME="D:", DIR="/:House/:", FILE="a.mp3")
    assert nml.location_path(loc) == os.path.normpath("D:/House/a.mp3")
    loc = ET.Element("LOCATION", VOLUME="Macintosh HD", DIR="/:Users/:me/:", FILE="a.mp3")
    assert nml.location_path(loc) == "/Users/me/a.mp3"


@pytest.mark.parametrize(
    "url, path",
    [
        ("file://localhost/C:/Music/Track #1.mp3", "C:/Music/Track #1.mp3"),
        ("file://localhost/C:/Music/Why? #2.mp3", "C:/Music/Why? #2.mp3"),
        ("file://localhost/C:/Music/A;B.mp3", "C:/Music/A;B.mp3"),
        ("file://localhost/C:/Music/Track%20%231.mp3", "C:/Music/Track #1.mp3"),
        ("file://localhost/C:/Music/plain.mp3", "C:/Music/plain.mp3"),
    ],
)
def test_a_file_url_keeps_the_signs_a_file_name_may_hold(url, path):
    assert rbxml.url_to_path(url) == os.path.normpath(path)
    assert itunes.location_path(url) == os.path.normpath(path)


# ------------------------------------------------------------ settings

def test_the_settings_are_on_the_disk_before_they_take_their_name(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CONFIG", tmp_path / "boothbridge.json")
    cfg = dict(settings.DEFAULTS, music_root="D:/Music é")
    with patch.object(manifest, "write_atomic", wraps=manifest.write_atomic) as write:
        settings.save(cfg)
    write.assert_called_once()
    assert write.call_args.args[0] == str(tmp_path / "boothbridge.json")
    assert settings.load()["music_root"] == "D:/Music é"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["boothbridge.json"]


def test_settings_that_do_not_read_are_set_aside_before_a_save_writes_over_them(tmp_path, monkeypatch):
    file = tmp_path / "boothbridge.json"
    monkeypatch.setattr(settings, "CONFIG", file)
    broken = b'{"music_root": "D:/Music", '
    file.write_bytes(broken)
    cfg = settings.load()
    assert cfg["music_root"] == settings.DEFAULTS["music_root"]
    settings.save(cfg)
    assert (tmp_path / "boothbridge.unreadable.json").read_bytes() == broken
    assert json.loads(file.read_text(encoding="utf-8"))["music_root"] == settings.DEFAULTS["music_root"]
    # a file that reads, or none at all, sets nothing aside
    (tmp_path / "boothbridge.unreadable.json").unlink()
    settings.load()
    file.unlink()
    settings.load()
    assert not (tmp_path / "boothbridge.unreadable.json").exists()
