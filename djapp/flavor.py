# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Defaults and extension points: play mode, extra settings, command line options and catalogs.

from __future__ import annotations

# the play mode a key is written with when the player settings do not choose one (0x80 continue, 0x81 single)
PLAY_MODE = 0x80

# extra settings, added to the defaults of settings.py
EXTRA_DEFAULTS: dict = {}

# extra command line options: option -> function(argv) that returns the exit code, and the lines the help shows for them
COMMANDS: dict = {}
USAGE_NOTES = ""

# modules of djapp/lang added to the translation catalogs
LANG_PARTS: tuple = ()

# called once, when the application object exists and before its style sheet is set
def start(app) -> None:
    pass
