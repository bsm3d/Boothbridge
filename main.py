# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.2.0
# Fonction du fichier : Launcher for the program: checks the processor and the compiled files, then starts the application through djapp.app.

import sys
from multiprocessing import freeze_support

if __name__ == "__main__":
    try:
        freeze_support()
    except OSError:
        # a worker whose parent is already gone cannot finish starting (Windows refuses it the handles
        # of the parent): leave quietly, a windowed program would show a dialog about it
        sys.exit(1)
    # these two are plain Python, nothing compiled is loaded before the checks
    from djapp import floor, integrity

    command = any(a.startswith("--") for a in sys.argv[1:])
    if not floor.ready():
        sys.exit(floor.tell(quiet=command))
    problems = integrity.check()
    if problems:
        sys.exit(integrity.stop(problems, quiet=command))
    from djapp.app import main

    sys.exit(main())
