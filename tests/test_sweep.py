# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.3.0
# Fonction du fichier : Checks that the collector of reference cycles of Python runs on the interface thread only.

import gc
import inspect
import subprocess
import sys
import threading
import unittest
import weakref
from unittest.mock import call, patch

from djapp import app as program
from djapp.ui import sweep
from PySide6.QtWidgets import QApplication

from tests import child_env

# Qt objects that hold a running timer are left in cycles while a thread fills the count of the collector, ten times over.
# Each collection says which thread it runs in
PROBE = """
import gc, threading
from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication
from djapp.ui import sweep

app = QApplication([])
sweep.start()
where = []
main = threading.main_thread()
gc.callbacks.append(lambda phase, info: phase == "start" and where.append(threading.current_thread() is main))


class Thing(QObject):
    def __init__(self):
        super().__init__()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1)
        self.me = self

    def tick(self):
        pass


def busy():
    for _ in range(40):
        held = [[i] for i in range(3 * gc.get_threshold()[0])]


for _ in range(10):
    for _ in range(200):
        Thing()
    t = threading.Thread(target=busy)
    t.start()
    while t.is_alive():
        app.processEvents()
    sweep.start().run()
    for _ in range(50):
        app.processEvents()
print("alive", where.count(False), where.count(True))
"""


class Knot:
    pass


class SweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(gc.enable if gc.isenabled() else gc.disable)
        gc.enable()
        self.sweep = sweep.Sweep(self.app)
        self.sweep.timer.stop()
        self.addCleanup(self.sweep.deleteLater)

    def test_the_collector_no_longer_runs_by_itself(self):
        self.assertFalse(gc.isenabled())

    def test_a_thread_that_reaches_the_count_destroys_nothing_and_the_next_pass_does(self):
        k = Knot()
        k.me = k
        ref = weakref.ref(k)
        del k
        held = []
        t = threading.Thread(target=lambda: held.extend([i] for i in range(3 * gc.get_threshold()[0])))
        t.start()
        t.join()
        self.assertIsNotNone(ref())
        self.assertTrue(sweep.due())
        self.assertTrue(self.sweep.run())
        self.assertIsNone(ref())

    def test_under_the_count_a_pass_does_nothing(self):
        gc.collect()
        with patch.object(sweep.gc, "collect") as collect:
            self.assertFalse(self.sweep.run())
        collect.assert_not_called()

    def test_one_pass_in_ten_looks_at_every_object(self):
        with patch.object(sweep, "due", return_value=True), patch.object(sweep.gc, "collect") as collect:
            for _ in range(sweep.FULL):
                self.sweep.run()
        self.assertEqual(collect.call_args_list, [call(0)] * (sweep.FULL - 1) + [call()])

    def test_the_program_has_one_sweep_owned_by_the_application(self):
        one = sweep.start()
        self.assertIs(sweep.start(), one)
        self.assertIs(one.parent(), self.app)
        self.assertTrue(one.timer.isActive())

    def test_the_program_starts_it_with_its_application(self):
        self.assertIn("sweep.start()", inspect.getsource(program.main))

    def test_qt_objects_left_in_cycles_are_destroyed_on_the_interface_thread_while_a_thread_works(self):
        done = subprocess.run(
            [sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=300,
            env=child_env(QT_QPA_PLATFORM="offscreen"),
        )
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        word, away, here = done.stdout.split()[-3:]
        self.assertEqual((word, int(away)), ("alive", 0))
        self.assertGreater(int(here), 0)


if __name__ == "__main__":
    unittest.main()
