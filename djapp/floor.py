# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.2.0
# Fonction du fichier : Checks at the start that the processor has AVX, and shows what the program needs when it does not.

# Every compiled file of a build uses AVX (compile_core.py): this module stays plain Python and imports none of them,
# so that an older processor gets a window with the requirements, not a crash.

from __future__ import annotations

import json
import os
import platform
import sys
from pathlib import Path

from .brand import APP_NAME, HOME_ENV, ORG_FOLDER, PORTABLE_FLAG, SETTINGS_FILE

# the bit of the AVX registers among the states Windows saves. It is set when the processor has AVX and the system uses it
AVX_STATE = 0x4
INFORMATION = 0x40

TEXTS = {
    "en": (
        "{app} - System requirements",
        "To run {app}, this computer needs:",
        "64-bit processor with AVX (Intel Core i7-4930K or equivalent, or newer)",
        "Processor found: {cpu}",
    ),
    "fr": (
        "{app} - Configuration requise",
        "Pour lancer {app}, il faut :",
        "Un processeur 64 bits avec AVX (Intel Core i7-4930K ou équivalent, ou plus récent)",
        "Processeur détecté : {cpu}",
    ),
}

# ------------------------------------------------------------
# a line of /proc/cpuinfo, "" elsewhere than on Linux
def _cpuinfo(field: str) -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            for line in f:
                name, _, value = line.partition(":")
                if name.strip() == field:
                    return value.strip()
    except OSError:
        pass
    return ""

# other processors than x86-64 (a Mac with an Apple chip) have no AVX and their build does not use it
def ready() -> bool:
    if platform.machine().lower() not in ("amd64", "x86_64"):
        return True
    if sys.platform == "win32":
        import ctypes

        states = ctypes.windll.kernel32.GetEnabledXStateFeatures
        states.restype = ctypes.c_uint64
        return bool(states() & AVX_STATE)
    if sys.platform.startswith("linux"):
        flags = _cpuinfo("flags").split()
        return not flags or "avx" in flags
    return True

def cpu_name() -> str:
    if sys.platform != "win32":
        return _cpuinfo("model name")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return " ".join(str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).split())
    except OSError:
        return ""

# ------------------------------------------------------------
# the language of the interface: the one of the settings, else the one of the computer. settings.py and i18n.py know it, but they are compiled
def language() -> str:
    beside = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    if os.environ.get(HOME_ENV):
        home = Path(os.environ[HOME_ENV])
    elif (beside / PORTABLE_FLAG).is_file():
        home = beside
    else:
        home = Path(os.environ.get("APPDATA") or os.path.expanduser("~/.config")) / ORG_FOLDER / APP_NAME
    try:
        code = json.loads((home / SETTINGS_FILE).read_text(encoding="utf-8-sig"))["language"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        code = ""
    if code in ("en", "fr"):
        return code
    if sys.platform == "win32":
        import ctypes

        name = ctypes.create_unicode_buffer(85)
        ctypes.windll.kernel32.GetUserDefaultLocaleName(name, 85)
        code = name.value
    else:
        code = os.environ.get("LC_ALL") or os.environ.get("LANG") or ""
    return "fr" if code.lower().startswith("fr") else "en"

def message(code: str) -> tuple[str, str]:
    title, need, processor, found = TEXTS[code]
    cpu = cpu_name()
    lines = [need.format(app=APP_NAME), processor] + ([found.format(cpu=cpu)] if cpu else [])
    return title.format(app=APP_NAME), "\n\n".join(lines)

# ------------------------------------------------------------
# quiet: command line use, a window would block a script. The window is information, the program then closes as usual
def tell(quiet: bool = False) -> int:
    title, text = message(language())
    if sys.platform == "win32" and not quiet:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, INFORMATION)
        return 0
    if sys.stderr is not None:
        print(f"{title}\n\n{text}", file=sys.stderr)
    return 3
