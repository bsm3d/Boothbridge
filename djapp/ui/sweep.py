# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.4
# Fonction du fichier : Keeps Python out of the threads of Qt: collector of cycles on the interface thread only, players that stop without it.

import gc

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

# attention -> bug = the collector of cycles ran in whatever thread reached its count: a waveform thread, a job. The Qt objects
# left in a cycle (a player and its timer, a closed window) were destroyed there. Their timers stayed known to the interface
# thread, which called them after their memory was given back: the program died without a word, now and then.
# The collector is put off and asked from the interface thread, at the same count

EVERY = 1000  # ms between two looks at the count
FULL = 10  # one pass in FULL looks at every object, the others at the new ones

ONE = None

# as many new objects as the collector waits for
def due() -> bool:
    return gc.get_count()[0] >= gc.get_threshold()[0]

# ------------------------------------------------------------
class Sweep(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        gc.disable()
        self.passes = 0
        self.timer = QTimer(self)
        self.timer.setInterval(EVERY)
        self.timer.timeout.connect(self.run)
        self.timer.start()

    # True: a pass was made
    def run(self) -> bool:
        if not due():
            return False
        self.passes += 1
        if self.passes % FULL:
            gc.collect(0)
        else:
            gc.collect()
        return True

# the one of the program, owned by the application: asked again, it is the same
def start() -> Sweep:
    global ONE
    if ONE is None or not isValid(ONE):
        ONE = Sweep(QApplication.instance())
    return ONE

# ------------------------------------------------------------
def nothing(*_):
    pass

# attention -> bug = the first stop of a player could freeze the program for good. The audio thread of Qt undid its connections
# to the player and its output, and asked Python whether disconnectNotify was overridden: it waited for the lock of Python with
# a mutex of Qt in hand, and the interface thread held that lock and wanted that mutex. PySide asks once per object and keeps
# the answer: one connection undone here, before anything plays, and the audio thread has nothing left to ask
def prime(*objects):
    for o in objects:
        o.objectNameChanged.connect(nothing)
        o.objectNameChanged.disconnect(nothing)
