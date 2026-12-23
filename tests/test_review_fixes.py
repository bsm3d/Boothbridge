# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.3.0
# Fonction du fichier : Tests for the defects found by the review of Engine, VirtualDJ, rekordbox XML, list exports and drives.

import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from djapp import backup, drives, export
from djapp.export.fit import text
from djapp.ui import details
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QTreeWidgetItem
from djapp.export.files import keep_original
from djapp.model import Node, Track
from djapp.sources import engine, rbxml, vdj


def test_an_engine_grid_keeps_its_downbeat():
    sys.path.insert(0, str(Path(__file__).parent))
    from test_engine import beat_data

    bpm, first = engine.read_beat_data(beat_data(bpm=120.0, first_beat_ms=1250.0))
    assert first == pytest.approx(1250.0, abs=0.1)


@pytest.mark.parametrize("beat,grid", [(1, 100.0), (2, 1600.0), (3, 1100.0), (4, 600.0)])
def test_battito_gives_the_first_beat_of_a_bar(tmp_path, beat, grid):
    xml = tmp_path / "rekordbox.xml"
    xml.write_text(
        '<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="1"><TRACK TrackID="1" Name="t" Location="file://localhost/C:/nowhere/a.wav">'
        f'<TEMPO Inizio="0.100" Bpm="120.00" Metro="4/4" Battito="{beat}"/></TRACK></COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="1"><NODE Name="p" Type="1" KeyType="0" Entries="1"><TRACK Key="1"/></NODE></NODE></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    assert rbxml.load(str(xml))[0].tracks[0].grid == pytest.approx(grid)


def test_virtualdj_reads_mylists_and_leaves_streams_out(tmp_path):
    (tmp_path / "database.xml").write_text(
        '<VirtualDJ_Database><Song FilePath="netsearch://dz123"/><Song FilePath="C:\\nowhere\\a.mp3"/></VirtualDJ_Database>', encoding="utf-8"
    )
    lists = tmp_path / "MyLists"
    lists.mkdir()
    (lists / "friday.m3u").write_text("C:\\nowhere\\a.mp3\nnetsearch://dz123\n", encoding="utf-8")
    nodes = vdj.load(str(tmp_path / "database.xml"))
    assert nodes[0].name == "MyLists" and len(nodes[0].children[0].tracks) == 1
    assert [len(n.tracks) for n in nodes[1:]] == [1]


def test_the_list_a_program_left_in_the_export_folder_is_kept(tmp_path):
    xml = tmp_path / "Library.xml"
    keep_original(str(xml))
    assert not list(tmp_path.iterdir())
    for body in ("theirs", "ours"):
        xml.write_text(body)
        keep_original(str(xml))
    assert (tmp_path / "Library.xml.bak").read_text() == "theirs"


@pytest.mark.parametrize("fmt", ["Traktor NML", "Rekordbox XML", "iTunes XML"])
def test_an_export_over_its_own_list_leaves_no_copy(tmp_path, fmt):
    song = tmp_path / "a.mp3"
    song.write_bytes(bytes(100))
    nodes = [Node("playlist", "p", tracks=[Track(path=str(song), title="a")])]
    out = tmp_path / "out"
    cfg = {"copy_music": False, "verify_copy": False}
    for _ in range(2):
        export.run(fmt, nodes, str(out), cfg)
    assert not list(out.glob("*.bak"))


def test_a_key_swapped_after_the_listing_is_refused():
    shown = drives.Drive("3", "Key", 8_000_000_000, volumes=["OLD (FAT32, 8.0 GB)"])
    now = drives.Drive("3", "Key", 8_000_000_000, volumes=["OTHER (FAT32, 8.0 GB)"])
    with patch.object(drives, "list_drives", return_value=[now]), pytest.raises(OSError):
        drives.check(shown)


def table(n=3):
    app = QApplication.instance() or QApplication([])
    w = details.Table()
    w.resize(400, 400)
    for i in range(n):
        w.addTopLevelItem(QTreeWidgetItem([str(i)]))
    w.show()
    app.processEvents()
    return w


def test_a_track_dragged_out_is_only_offered_as_a_copy(tmp_path):
    w = table()
    w.path_of = lambda t: str(tmp_path / "a.mp3")
    w.topLevelItem(0).setSelected(True)
    with patch.object(details, "QDrag") as drag:
        w.startDrag(Qt.MoveAction | Qt.CopyAction)
    drag.return_value.exec.assert_called_once_with(Qt.CopyAction)


@pytest.mark.parametrize("picked,onto,lower,order", [([0], 2, True, "120"), ([2], 0, False, "201"), ([0, 1], 1, False, "012"), ([0], None, False, "120")])
def test_rows_are_moved_without_the_move_action(picked, onto, lower, order):
    w = table()
    for i in picked:
        w.topLevelItem(i).setSelected(True)
    if onto is None:
        pos = QPoint(10, 390)
    else:
        r = w.visualItemRect(w.topLevelItem(onto))
        pos = QPoint(10, r.bottom() - 1 if lower else r.top() + 1)
    w.move_rows(pos)
    assert "".join(w.topLevelItem(i).text(0) for i in range(w.topLevelItemCount())) == order


def test_a_backup_takes_half_a_surrogate_pair_and_a_long_playlist(tmp_path):
    song = tmp_path / "a.wav"
    song.write_bytes(bytes(100))
    doc = {
        "format": backup.project.FORMAT,
        "settings": {},
        "tracks": [{"path": str(song), "artist": "x", "title": "abc\udcff", "duration": 1.0}],
        "tree": [{"kind": "playlist", "name": "p\udc80", "tracks": [0] * 400}],
    }
    zipped = tmp_path / "b.zip"
    backup.create(str(zipped), doc)
    with patch.object(backup.project, "read"):
        backup.restore(str(zipped), str(tmp_path / "back"))


def test_a_long_comment_of_emoji_fits_the_key():
    assert len(text("\U0001f600" * 1000, 1000).encode("utf-16-le")) == 2000
    assert text("a" * 999 + "\U0001f600", 1000) == "a" * 999
    assert text("\U0001f600" * 200) == "\U0001f600" * 200


def test_a_damaged_database_does_not_replace_the_good_copy(tmp_path):
    from djapp.export.cdj import keymerge

    db = tmp_path / "export.pdb"
    db.write_bytes(bytes(4097))
    (tmp_path / "export.pdb.bak").write_bytes(b"GOOD")
    with patch.object(keymerge, "readable", side_effect=lambda c: c == b"GOOD"):
        assert keymerge.backup(str(db)).endswith(".bak.damaged")
    assert (tmp_path / "export.pdb.bak").read_bytes() == b"GOOD"
    assert (tmp_path / "export.pdb.bak.damaged").read_bytes() == bytes(4097)
