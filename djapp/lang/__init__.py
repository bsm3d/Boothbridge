# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.2
# Fonction du fichier : Collects the translation parts of the interface into one tuple used by the catalog checks.

# A part holds CATALOG = {"fr": {english text: translation}}.
# English is the text in the code, it has no catalog. tools/i18n_check.py lists what is missing.

import importlib

from .. import flavor
from . import core, ui_details, ui_dialogs, ui_edit, ui_library, ui_main

PARTS = (core, ui_details, ui_dialogs, ui_edit, ui_library, ui_main)
PARTS += tuple(importlib.import_module(f".{name}", __package__) for name in flavor.LANG_PARTS)
