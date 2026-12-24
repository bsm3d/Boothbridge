# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.4.0
# Fonction du fichier : Checks the fixes of the export review: damaged covers, long names with a dot, one row per file of a key, audio that cannot be read.

import io
import struct
import unittest
import zlib
from pathlib import Path

from djapp.export.cdj import pdbread, usb
from djapp.export.files import safe_name
from djapp.model import Node, Track, playlists
from djapp.sources import key

from tests.test_key_support import export_to, make_track, tmp

try:
    from PIL import Image

    from tests.witness import FLAC, Picture
except ImportError:  # optional libraries  # pragma: no cover
    Image = None


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


# ------------------------------------------------------------
# A PNG whose header is right and whose data holds a chunk that is none: it opens, and breaks when it is read
def broken_png() -> bytes:
    rows = zlib.compress(b"".join(b"\x00" + b"\xff\x00\x00" * 16 for _ in range(16)))
    head = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
    return head + chunk(b"IDAT", rows[:10]) + chunk(b"\x00\x01\x02\x03", b"zz") + chunk(b"IDAT", rows[10:]) + chunk(b"IEND", b"")


def track_rows(out) -> list:
    raw = Path(key.locate(str(out))[1]).read_bytes()
    return [pdbread.track_row(r) for r in pdbread.rows(pdbread.read(raw), pdbread.TRACKS)]


# ------------------------------------------------------------
class KeyCase(unittest.TestCase):
    def setUp(self):
        self.dir, self.root = tmp()
        self.addCleanup(self.dir.cleanup)
        self.music, self.cache, self.out = self.root / "music", self.root / "cache", self.root / "key"
        self.music.mkdir()
        self.cache.mkdir()

    def export(self, nodes):
        return export_to(nodes, self.out, self.cache, key_mode="replace")


# ------------------------------------------------------------
@unittest.skipIf(Image is None, "Pillow or the tag witness library missing")
class BrokenCoverTests(KeyCase):
    def test_a_cover_broken_past_its_header_is_skipped(self):
        self.assertIsNone(usb._decode_picture(broken_png(), "cover.flac"))

    def test_a_sound_cover_is_still_read(self):
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), (255, 0, 0)).save(buffer, "PNG")
        self.assertEqual(usb._decode_picture(buffer.getvalue(), "cover.flac").size, (16, 16))

    def test_an_export_goes_to_its_end_with_a_broken_cover(self):
        bad, good = make_track(self.music, "bad", 2), make_track(self.music, "good", 3)
        audio = FLAC(bad.path)
        picture = Picture()
        picture.data, picture.type, picture.mime = broken_png(), 3, "image/png"
        audio.add_picture(picture)
        audio.save()
        rep = self.export([Node("playlist", "P", tracks=[bad, good])])
        self.assertEqual(rep.errors, [])
        rows = track_rows(self.out)
        self.assertEqual(len(rows), 2)
        self.assertEqual([row.art for row in rows], [0, 0])


# ------------------------------------------------------------
class LongNameTests(unittest.TestCase):
    def test_a_name_with_a_dot_is_cut_to_the_limit(self):
        name = safe_name("Dr. Dre & Snoop Dogg & Eminem & 50 Cent & Nate Dogg & Xzibit", 48)
        self.assertLessEqual(len(name), 48)
        self.assertTrue(name.startswith("Dr. Dre & Snoop Dogg"), name)

    def test_what_follows_a_dot_and_is_too_long_is_no_extension(self):
        self.assertLessEqual(len(safe_name("A" * 10 + ". " + "B" * 300, 48)), 48)
        self.assertLessEqual(len(safe_name("A" * 10 + "." + "B" * 300, 48)), 48)

    def test_a_real_extension_is_kept_whole(self):
        for ext in (".mp3", ".flac", ".aiff", ".m4a"):
            name = safe_name("x" * 90 + ext, 48)
            self.assertEqual(len(name), 48)
            self.assertTrue(name.endswith(ext), name)

    def test_a_short_name_is_left_alone(self):
        self.assertEqual(safe_name("Dr. Dre - Still D.R.E..mp3", 48), "Dr. Dre - Still D.R.E..mp3")


# ------------------------------------------------------------
# A file of the key listed itself, with its copy on the computer, in one export that replaces the key
class OneFileOneRowTests(KeyCase):
    def setUp(self):
        super().setUp()
        self.pc = make_track(self.music, "song", 3, artist="Art", album="Alb")
        self.export([Node("playlist", "P", tracks=[self.pc])])
        self.folder = self.out / "Contents" / "Art" / "Alb"
        self.on_key = Track(title="song", artist="Art", album="Alb", path=str(self.folder / "song.flac"),
                            duration=self.pc.duration, samplerate=self.pc.samplerate)

    def check(self, first, second):
        rep = self.export([Node("playlist", "P1", tracks=[first]), Node("playlist", "P2", tracks=[second])])
        self.assertEqual(rep.errors, [])
        self.assertEqual(len(track_rows(self.out)), 1)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["song.flac"])
        listed = {pl.name: [Path(t.path).name for t in pl.tracks] for pl in playlists(key.read(str(self.out), "").nodes)}
        self.assertEqual(listed, {"P1": ["song.flac"], "P2": ["song.flac"]})

    def test_the_copy_then_the_file_of_the_key(self):
        self.check(self.pc, self.on_key)

    def test_the_file_of_the_key_then_the_copy(self):
        self.check(self.on_key, self.pc)

    def test_another_song_with_the_same_name_still_gets_its_own_file(self):
        other_folder = self.root / "other"
        other_folder.mkdir()
        other = make_track(other_folder, "song", 9, artist="Art", album="Alb")
        self.export([Node("playlist", "P1", tracks=[self.on_key]), Node("playlist", "P2", tracks=[other])])
        self.assertEqual(len(track_rows(self.out)), 2)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["song (2).flac", "song.flac"])


# ------------------------------------------------------------
class UnreadableAudioTests(KeyCase):
    def setUp(self):
        super().setUp()
        empty, text = self.music / "empty.mp3", self.music / "text.mp3"
        empty.write_bytes(b"")
        text.write_text("this is not audio at all\n" * 50)
        self.tracks = [Track(title="Empty", artist="X", path=str(empty)), Track(title="Text", artist="X", path=str(text)),
                       make_track(self.music, "good", 5)]

    def test_a_file_that_holds_no_audio_is_named(self):
        rep = self.export([Node("playlist", "P", tracks=self.tracks)])
        self.assertEqual(len(rep.errors), 2, rep.errors)
        self.assertEqual(sorted(e.split(":")[0] for e in rep.errors), ["Empty", "Text"])
        for line in rep.errors:
            self.assertIn("its audio cannot be read", line)

    def test_it_is_said_again_at_the_next_export(self):
        self.export([Node("playlist", "P", tracks=self.tracks)])
        rep = self.export([Node("playlist", "P", tracks=self.tracks)])
        self.assertEqual(len(rep.errors), 2, rep.errors)
        self.assertEqual(rep.cached, 1)

    def test_sound_audio_raises_nothing(self):
        rep = self.export([Node("playlist", "P", tracks=self.tracks[2:])])
        self.assertEqual(rep.errors, [])


if __name__ == "__main__":
    unittest.main()
