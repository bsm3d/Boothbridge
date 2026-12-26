# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Checks that the native core still gives the recorded bytes for fixed inputs: export.pdb, analysis files, waveforms and tempo.

import json
import unittest
from pathlib import Path

import numpy as np
from djapp import analysis, native
from djapp.export.cdj import anlz, devicesql, pdbwrite, reference

from tests import core_cases


# ------------------------------------------------------------
class Core:
    pdb = staticmethod(pdbwrite.build)
    pages = staticmethod(devicesql.build)
    fixed = staticmethod(reference._table_pages)
    anlz = staticmethod(anlz.build)
    fold = staticmethod(analysis.fold)
    phases = staticmethod(native.phase_hist)

    @staticmethod
    def bands(samples, low, high, columns):
        return native.bands(samples, np.array([low]), np.array([high]), columns)


class CorePrintTests(unittest.TestCase):
    def test_every_output_is_the_recorded_one(self):
        wanted = json.loads(Path(__file__).with_name("core_prints.json").read_text(encoding="utf-8"))
        found = core_cases.prints(Core)
        self.assertEqual(sorted(found), sorted(wanted))
        for name, digest in wanted.items():
            with self.subTest(case=name):
                self.assertEqual(found[name], digest)

    # the pages and rows of reference.py come from the core, which refuses what it cannot write
    def test_a_page_and_a_row_the_core_cannot_write_are_errors(self):
        with self.assertRaises(ValueError):
            native.page(0, 8, 0, 0, [bytes(4052)], False)
        with self.assertRaises(ValueError):
            native.page(0, 8, 0, 0, [bytes(12)] * 400, False)
        with self.assertRaises(ValueError):
            native.page(0, native.N_TABLES, 0, 0, [], False)
        with self.assertRaises(ValueError):
            native.string_row(b"", "x" * 70000)
        with self.assertRaises(ValueError):
            native.string_row(b"", "\ud800")
        self.assertEqual(len(native.page(0, 8, 0, 0, [], False)), 4096)

    # a tempo under zero with a first beat: no grid, not an error
    def test_a_track_without_a_tempo_has_no_beat(self):
        from tests import anlz_parts as parts

        for bpm in (0.0, -5.0):
            with self.subTest(bpm=bpm):
                self.assertEqual(parts.beats(core_cases.Track(bpm=bpm, grid=100.0, duration=60)), [])

    def test_values_the_files_cannot_hold_are_refused(self):
        track = core_cases.Track(duration=10, cues=[core_cases.Cue("x", start=2.0**40)])
        with self.assertRaises(ValueError):
            anlz.build(track, "/Contents/a.wav", core_cases.Sound(1, 100))
        item = pdbwrite.Item(core_cases.Track(duration=70_000.0), 1, "/Contents/a.wav", "/a.DAT", 10)
        with self.assertRaises(ValueError):
            pdbwrite.build([item], [], core_cases.TODAY, {})


if __name__ == "__main__":
    unittest.main()
