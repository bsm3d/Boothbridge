# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.1.0
# Fonction du fichier : Background job thread for collection loading and exports, kept alive until it ends and stopped at exit.

from __future__ import annotations

import logging
import threading
import traceback
from time import monotonic

from PySide6.QtCore import QThread, Signal

from ..export.files import Cancelled

log = logging.getLogger(__name__)

# Keep running threads alive even if their owning dialog closes.
# Qt aborts if a QThread is collected before it finishes.
_alive: set[Job] = set()

def has_active_jobs() -> bool:
    return bool(_alive)

# ------------------------------------------------------------
# asks every running job to stop and waits for them, at exit
def stop_all(ms: int = 5000) -> bool:
    jobs = list(_alive)
    for j in jobs:
        j.stop.set()
    deadline = monotonic() + max(0, ms) / 1000
    stopped = True
    for j in jobs:
        remaining = max(0, int((deadline - monotonic()) * 1000))
        if j.wait(remaining):
            _alive.discard(j)
        else:
            stopped = False
    return stopped

# what a job hands to its function as progress: called with (percent, message), and .phase(name) starts a stage
class Say:
    def __init__(self, job):
        self.job = job

    def __call__(self, pct, msg):
        self.job.progress.emit(pct, msg)

    def phase(self, name):
        self.job.phase.emit(name)

# --------------------------------------------------------------
# runs fn(progress=..., cancel=...) away from the GUI, reports through signals
class Job(QThread):
    progress = Signal(int, str)
    # a job with two stages says when the second one starts ("verify"): the window shows a gauge for each
    phase = Signal(str)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, fn, *args, **kw):
        super().__init__()
        self.fn, self.args, self.kw = fn, args, kw
        self.stop = threading.Event()

    def start(self, *args):
        _alive.add(self)
        self.finished.connect(self._over)
        super().start(*args)

    def _over(self):
        self.wait(2000)
        _alive.discard(self)

    def run(self):
        try:
            res = self.fn(
                *self.args, progress=Say(self), cancel=self.stop, **self.kw
            )
        except Cancelled:
            self.cancelled.emit()
        # a job boundary must report failures through its signal
        except Exception as e:  # noqa: BLE001
            if getattr(e, "expected", False):
                log.warning("%s", e)
            else:
                log.error("%s\n%s", e, traceback.format_exc())
            self.failed.emit(str(e))
        else:
            self.done.emit(res)
