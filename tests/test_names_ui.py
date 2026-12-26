# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Checks the two boxes of the names: the one typed in and the list shown when a collection is opened.

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from djapp import settings
from djapp.model import Node, Track, playlists
from djapp.ui.dialogs import LogWindow
from djapp.ui.main_window import MainWindow
from djapp.ui.namebox import NameBox, NameCheck
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


class NameBoxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_the_reason_shows_and_ok_waits_for_a_right_name(self):
        box = NameBox(None, "New playlist", taken={"fine"})
        self.addCleanup(box.deleteLater)
        box.show()
        for text in ("", "a/b", "Fine", "\U0001f525", "Favorites", "*x", "x" * 256):
            with self.subTest(text=ascii(text)[:20]):
                box.edit.setText(text)
                box.accept()
                self.assertTrue(box.why.text())
                self.assertTrue(box.isVisible())
        box.edit.setText("  Поезд ")
        self.assertEqual((box.why.text(), box.name()), ("", "Поезд"))
        box.accept()
        self.assertFalse(box.isVisible())


class NameCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.track = Track(title="x", path=str(self.base / "x.mp3"))
        saving = patch.object(settings, "save")
        saving.start()
        self.addCleanup(saving.stop)
        self.main = MainWindow(dict(settings.DEFAULTS, auto_load=False, confirm_exit=False), LogWindow())
        self.main.show()
        self.addCleanup(self.close)

    def close(self):
        self.main.dirty = False
        self.main.close()
        self.main.deleteLater()
        flush(self.app)

    def nodes(self) -> list[Node]:
        one = lambda name: Node("playlist", name, tracks=[self.track])
        return [Node("folder", "Summer", children=[one("Été"), one("Été"), one("House / Techno")]), one("*Preparation")]

    def load(self, nodes) -> list[NameCheck]:
        self.main.loading = str(self.base / "collection.nml")
        self.main.loaded((nodes, 0, {}))
        for _ in range(4):
            QTest.qWait(30)
        return [box for box in self.main.findChildren(NameCheck) if box.isVisible()]

    def names(self) -> list[str]:
        return [p.name for p in playlists(self.main.nodes)]

    def test_rename_changes_the_names_of_the_session(self):
        boxes = self.load(self.nodes())
        self.assertEqual(len(boxes), 1)
        table = boxes[0].table
        lines = [[table.topLevelItem(i).text(c) for c in (0, 1)] for i in range(table.topLevelItemCount())]
        self.assertEqual(lines, [["Été", "Été-2"], ["House / Techno", "House - Techno"]])
        boxes[0].rename_button.click()
        flush(self.app)
        self.assertEqual(self.names(), ["Été", "Été-2", "House - Techno", "*Preparation"])
        self.assertTrue(self.main.dirty)
        self.assertEqual(self.load(self.main.nodes), [])

    def test_kept_names_are_not_asked_again(self):
        self.load(self.nodes())[0].keep_button.click()
        flush(self.app)
        self.assertEqual(self.main.cfg["names_kept"], ["Été", "House / Techno"])
        self.assertEqual(self.names()[2], "House / Techno")
        self.assertEqual(self.load(self.nodes()), [])

    def test_a_damaged_setting_is_not_a_crash(self):
        self.main.cfg["names_kept"] = 5
        self.assertEqual(len(self.load(self.nodes())), 1)

    def test_nothing_but_the_favorites_is_said_not_exported(self):
        self.main.out.setText(str(self.base / "out"))
        self.main.selected = lambda: [Node("playlist", "Favorites", tracks=[self.track])]
        with patch.object(QMessageBox, "information") as said, patch.object(self.main, "start_export") as go:
            self.main.convert()
        said.assert_called_once()
        go.assert_not_called()


if __name__ == "__main__":
    unittest.main()
