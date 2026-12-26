# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Checks the message the export shows the user after a run, for each target format.

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from djapp.export.cdj import pdbwrite
from djapp.model import Node, Track
from djapp import settings
from djapp.export.files import Report
from djapp.ui.dialogs import LogWindow
from djapp.ui.main_window import MainWindow
from PySide6.QtWidgets import QApplication, QGroupBox, QMessageBox


# what the window says once an export is done, and what it counts
class ExportMessageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        cfg = dict(settings.DEFAULTS, auto_load=False, confirm_exit=False, source_path="", output_path="")
        self.window = MainWindow(cfg, LogWindow())
        self.addCleanup(self.window.close)

    def said(self, fmt: str, report: Report) -> str:
        self.window.fmt.setCurrentText(fmt)
        shown = []
        with patch.object(QMessageBox, "warning", lambda *a: shown.append(a[2])), \
                patch.object(QMessageBox, "information", lambda *a: shown.append(a[2])), \
                patch.object(self.window, "offer_eject", create=True):
            self.window.exported(report)
        return shown[-1]

    def test_the_export_format_sits_in_the_destination_with_the_output(self):
        group = self.window.out.parentWidget()
        self.assertIsInstance(group, QGroupBox)
        self.assertEqual(group.title(), "Destination")
        for widget in (self.window.fmt, self.window.fmt_btn, self.window.copy, self.window.verify):
            self.assertIs(widget.parentWidget(), group)
        self.assertIsNot(self.window.src.parentWidget(), group)
        self.assertEqual(self.window.fmt_btn.text(), "Format drive...")

    def test_a_file_format_writes_every_track_and_says_so(self):
        text = self.said("Rekordbox XML", Report(tracks=5, path="out", missing=["a.aiff", "b.aiff"]))
        self.assertIn("5 tracks exported", text)
        self.assertIn("2 of these tracks have no audio file", text)
        self.assertNotIn("skipped", text)

    def test_no_missing_file_no_remark(self):
        text = self.said("M3U", Report(tracks=3, path="out"))
        self.assertIn("3 tracks exported", text)
        self.assertNotIn("no audio file", text)

    def test_a_cdj_key_leaves_the_tracks_without_a_file_out(self):
        if self.window.fmt.findText("CDJ/USB") < 0:
            self.skipTest("no CDJ export in this build")
        text = self.said("CDJ/USB", Report(tracks=5, path="out", missing=["a.aiff", "b.aiff"]))
        self.assertIn("3 tracks exported", text)
        self.assertIn("2 missing files skipped", text)

    def test_the_files_that_were_not_found_are_named_with_what_to_do(self):
        missing = [f"D:/Music/track {n}.aiff" for n in range(11)]
        text = self.said("M3U", Report(tracks=12, path="out", missing=missing))
        self.assertIn("11 of these tracks have no audio file", text)
        self.assertIn("\ntrack 0.aiff\n", text)
        self.assertIn("\ntrack 7.aiff\n... and 3 more (see the log)\n", text)
        self.assertNotIn("track 8.aiff", text)
        self.assertNotIn("D:/Music", text)
        self.assertIn("Set the Music folder, or use Tools > Check collection, then export again.", text)
        self.assertNotIn("Set the Music folder", self.said("M3U", Report(tracks=3, path="out")))

    def test_a_format_the_key_cannot_declare_is_asked_about(self):
        tracks = [Track(path=p) for p in ("D:/m/a.ogg", "D:/m/A.OGG", "D:/m/b.mp3", "D:/m/c.opus", "")]
        nodes = [Node("folder", "F", children=[Node("playlist", "P", tracks=tracks)])]
        self.assertEqual([t.path for t in pdbwrite.untyped(nodes)], ["D:/m/a.ogg", "D:/m/c.opus"])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as asked:
            self.assertFalse(self.window.format_known(nodes))
        self.assertIn("2 tracks are in a format the key has no type for (OGG, OPUS)", asked.call_args.args[2])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.assertTrue(self.window.format_known(nodes))
        with patch.object(QMessageBox, "question") as asked:
            self.assertTrue(self.window.format_known([Node("playlist", "P", tracks=[Track(path="b.flac")])]))
        asked.assert_not_called()

    def test_the_message_follows_the_run_not_the_combo_changed_meanwhile(self):
        if self.window.fmt.findText("CDJ/USB") < 0:
            self.skipTest("no CDJ export in this build")
        self.window.fmt.setCurrentText("M3U")
        shown = []
        run = ("CDJ/USB", [], "out", dict(self.window.cfg, verify_copy=False))
        with patch.object(QMessageBox, "warning", lambda *a: shown.append(a[2])), \
                patch.object(self.window, "offer_eject", create=True):
            self.window.exported(Report(tracks=5, path="out", missing=["a.aiff", "b.aiff"]), run)
        self.assertIn("3 tracks exported", shown[-1])
        self.assertIn("2 missing files skipped", shown[-1])


if __name__ == "__main__":
    unittest.main()
