# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Checks the playlist and folder names: what is refused, how it is corrected, what an export leaves out.

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from djapp import export, names
from djapp.export.cdj import keymerge, pdbread, usb
from djapp.model import HISTORY, Node

from tests.test_key_support import cfg, export_to, inline, make_track

# what is typed or imported, what goes on the key
CORRECTED = {
    "House / Techno": "House - Techno",
    "A/B": "A-B",
    "Set: one": "Set - one",
    "Who?": "Who",
    '"Best" <of>': "Best of",
    "\U0001f525 Feu": "Feu",
    "Love \u2764\ufe0f": "Love \u2764",
    "\U0001f468\u200d\U0001f469 fam": "fam",
    "a\tb\nc": "a b c",
    "\u200bx": "x",
    "a\ud800b": "ab",
    "???": "Playlist",
    "x" * 300: "x" * 255,
}
KEPT = ["Été 2026", "Поезд", "夜", "𠮷野家", "R&B + Soul (140)", "n°1", "Drum'n'Bass", "Peak ☆", "می‌خواهم", "Björk ©",
        "Set.", "100%", "#1", "العربية"]


def playlist(name, *tracks) -> Node:
    return Node("playlist", name, tracks=list(tracks))


def folder(name, *children) -> Node:
    return Node("folder", name, children=list(children))


class RuleTests(unittest.TestCase):
    def test_what_a_key_does_not_take_is_corrected(self):
        for name, wanted in CORRECTED.items():
            with self.subTest(name=ascii(name)[:30]):
                self.assertTrue(names.problem(name))
                self.assertEqual(names.fixed(name), wanted)
                self.assertEqual(names.problem(wanted), "")

    def test_unicode_and_symbols_stay(self):
        for name in KEPT:
            with self.subTest(name=ascii(name)):
                self.assertEqual(names.problem(name), "")
                self.assertEqual(names.fixed(name), name)
                self.assertEqual(names.refused(name), "")

    def test_same_name_in_one_level_gets_a_number(self):
        self.assertEqual(
            names.level([("Été", False), ("été", False), ("Été", True), ("E\u0301te\u0301", False), ("Été-2", False)]),
            ["Été", "été-3", "Été", "E\u0301te\u0301-4", "Été-2"])

    def test_a_corrected_name_never_takes_the_one_of_a_clean_name(self):
        self.assertEqual(names.level([("A/B", False), ("A-B", False)]), ["A-B-2", "A-B"])
        self.assertEqual(names.free("x" * 255, {"x" * 255}), "x" * 253 + "-2")

    def test_a_typed_name_is_refused_with_its_reason(self):
        for name in ("", "  ", "a/b", "*x", "\U0001f525", "a\x00", "x" * 256, "Favorites", " favoris "):
            with self.subTest(name=ascii(name)[:30]):
                self.assertTrue(names.refused(name))
        self.assertTrue(names.refused("alpha", {names.same("Alpha")}))
        self.assertTrue(names.refused("alpha", {names.same("Alpha")}, folder=True))
        # a folder is exported whatever it is called
        self.assertEqual(names.refused("Favorites", folder=True), "")

    def test_tidy_leaves_the_collection_alone(self):
        nodes = [folder("A: b", playlist("C/D"), playlist("C-D"))]
        renamed = []
        out = names.tidy(nodes, renamed)
        self.assertEqual((out[0].name, [n.name for n in out[0].children]), ("A - b", ["C-D-2", "C-D"]))
        self.assertEqual(renamed, [("A: b", "A - b"), ("C/D", "C-D-2")])
        self.assertEqual((nodes[0].name, nodes[0].children[0].name), ("A: b", "C/D"))

    def test_lists_of_a_program_are_left_out_and_named_when_they_held_tracks(self):
        nodes = [
            playlist("*Preparation", 1), playlist("*Empty"), playlist("Favorites", 1),
            folder("Only", playlist("Favourites", 1)), folder("Bare"), folder("Mixed", playlist("*x"), playlist("Kept", 1)),
        ]
        out, left = names.exportable(nodes)
        self.assertEqual([n.name for n in out], ["Bare", "Mixed"])
        self.assertEqual([n.name for n in out[1].children], ["Kept"])
        self.assertEqual(left, ["*Preparation", "Favorites", "Favourites"])
        self.assertEqual(len(nodes), 6)

    def test_check_skips_the_kept_names_the_left_out_lists_and_the_history(self):
        history = Node("folder", "HISTORY", uuid=HISTORY, children=[playlist("A/B")])
        nodes = [playlist("*Preparation"), playlist("C/D"), playlist("E?"), folder("F", playlist("G"), playlist("g")), history]
        rows = names.check(nodes, {"E?"})
        self.assertEqual([(r.node.name, r.name) for r in rows], [("C/D", "C-D"), ("g", "g-2")])


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.a = make_track(self.root, "one", 1)
        self.tree = [
            folder("Dossier: été", playlist("House / Techno", self.a), playlist("House - Techno", self.a)),
            playlist("*Preparation", self.a), playlist("Favorites", self.a), playlist("\U0001f525 Feu", self.a),
        ]
        self.before = [n.name for n in self.tree]

    def on_key(self, out: Path) -> list[str]:
        return [row.name for row in pdbread.tree(pdbread.read((out / "PIONEER/rekordbox/export.pdb").read_bytes()))]

    def test_key_takes_corrected_names_and_the_report_says_so(self):
        out = self.root / "key"
        report = export_to(self.tree, out, self.cache)
        self.assertEqual(report.errors, [])
        rows = self.on_key(out)
        self.assertEqual(sorted(rows), sorted(["Dossier - été", "House - Techno-2", "House - Techno", "Feu"]))
        self.assertEqual(report.skipped, ["*Preparation", "Favorites"])
        self.assertIn(("House / Techno", "House - Techno-2"), report.renamed)
        self.assertEqual([n.name for n in self.tree], self.before)

    def test_a_key_with_the_old_names_has_them_replaced_and_none_twice(self):
        fresh = self.root / "fresh"
        export_to(self.tree, fresh, self.cache)
        out = self.root / "old"
        with patch.object(usb, "tidy", lambda nodes, *_: nodes):
            export_to(self.tree, out, self.cache)
        self.assertIn("House / Techno", self.on_key(out))
        export_to(self.tree, out, self.cache, key_mode="keep")
        self.assertEqual(self.on_key(out), self.on_key(fresh))
        export_to(self.tree, out, self.cache, key_mode="keep")
        self.assertEqual(self.on_key(out), self.on_key(fresh))
        # a playlist in a folder is named with its path
        with inline(self.cache):
            removed = export.remove(str(out), [keymerge.SEP.join(("Dossier - été", "House - Techno-2"))], cfg()).removed
        self.assertEqual(len(removed), 1)
        self.assertNotIn("House - Techno-2", self.on_key(out))

    def test_other_formats_keep_the_names_and_leave_the_lists_out(self):
        for fmt in ("M3U", "Traktor NML"):
            with self.subTest(fmt=fmt):
                out = self.root / fmt[:3]
                report = export.run(fmt, self.tree, str(out), cfg())
                self.assertEqual(report.skipped, ["*Preparation", "Favorites"])
                self.assertEqual(report.renamed, [])
                self.assertNotIn("Favorites.m3u8", [p.name for p in out.rglob("*.m3u8")])

    def test_nothing_but_such_lists_writes_nothing(self):
        out = self.root / "none"
        with self.assertRaises(ValueError):
            export.run("M3U", [playlist("Favorites", self.a)], str(out), cfg())
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
