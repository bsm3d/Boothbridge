# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.3
# Fonction du fichier : Checks the processor test at the start and the text of the system requirements window, which is never shown here.

import ctypes
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from djapp import floor
from djapp.brand import APP_NAME, HOME_ENV, SETTINGS_FILE

from tests import APP_ROOT, child_env


# ------------------------------------------------------------
# a Windows whose calls are recorded: states is what GetEnabledXStateFeatures answers
def windows(states: int):
    return SimpleNamespace(kernel32=SimpleNamespace(GetEnabledXStateFeatures=Mock(return_value=states), GetUserDefaultLocaleName=Mock()),
                           user32=SimpleNamespace(MessageBoxW=Mock(return_value=1)))


class FloorTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.home = Path(holder.name)
        patcher = patch.dict(os.environ, {HOME_ENV: str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def language(self, code):
        (self.home / SETTINGS_FILE).write_text(json.dumps({"language": code}), encoding="utf-8")

    def test_avx_is_asked_of_windows(self):
        with patch.object(floor.sys, "platform", "win32"), patch.object(floor.platform, "machine", return_value="AMD64"):
            # 3: the old registers only, 7: AVX too, 0xE7: AVX-512 on top
            for states, expected in ((3, False), (7, True), (0xE7, True)):
                with self.subTest(states=states), patch.object(ctypes, "windll", windows(states), create=True):
                    self.assertIs(floor.ready(), expected)

    def test_avx_is_read_from_the_flags_on_linux(self):
        with patch.object(floor.sys, "platform", "linux"), patch.object(floor.platform, "machine", return_value="x86_64"):
            for flags, expected in (("fpu sse4_2", False), ("fpu sse4_2 avx", True), ("", True)):
                with self.subTest(flags=flags), patch.object(floor, "_cpuinfo", return_value=flags):
                    self.assertIs(floor.ready(), expected)

    def test_another_kind_of_processor_is_not_asked_for_avx(self):
        with patch.object(floor.platform, "machine", return_value="arm64"):
            self.assertTrue(floor.ready())

    def test_the_text_is_in_the_language_of_the_interface(self):
        with patch.object(floor, "cpu_name", return_value="Old CPU"):
            self.language("en")
            self.assertEqual(floor.message(floor.language()), (
                f"{APP_NAME} - System requirements",
                f"To run {APP_NAME}, this computer needs:\n\n"
                "64-bit processor with AVX (Intel Core i7-4930K or equivalent, or newer)\n\nProcessor found: Old CPU"))
            self.language("fr")
            self.assertEqual(floor.message(floor.language()), (
                f"{APP_NAME} - Configuration requise",
                f"Pour lancer {APP_NAME}, il faut :\n\n"
                "Un processeur 64 bits avec AVX (Intel Core i7-4930K ou équivalent, ou plus récent)\n\nProcesseur détecté : Old CPU"))

    def test_without_a_setting_the_language_is_the_one_of_the_computer(self):
        for name, expected in (("fr-BE", "fr"), ("de-DE", "en"), ("", "en")):
            system = windows(3)
            system.kernel32.GetUserDefaultLocaleName.side_effect = lambda buffer, _size, name=name: setattr(buffer, "value", name)
            with self.subTest(name=name), patch.object(floor.sys, "platform", "win32"), patch.object(ctypes, "windll", system, create=True):
                self.assertEqual(floor.language(), expected)

    def test_a_window_is_information_and_a_command_line_gets_the_text(self):
        self.language("en")
        system = windows(3)
        with patch.object(floor.sys, "platform", "win32"), patch.object(ctypes, "windll", system, create=True), \
             patch.object(floor, "cpu_name", return_value=""):
            self.assertEqual(floor.tell(), 0)
            _owner, text, title, kind = system.user32.MessageBoxW.call_args.args
            self.assertEqual((title, kind), (f"{APP_NAME} - System requirements", 0x40))
            self.assertNotIn("Processor found", text)
            with patch.object(sys, "stderr", io.StringIO()) as err:
                self.assertEqual(floor.tell(quiet=True), 3)
            self.assertIn("with AVX", err.getvalue())
            self.assertEqual(system.user32.MessageBoxW.call_count, 1)

    def test_the_launchers_stop_before_anything_compiled(self):
        for path in (APP_ROOT / "main.py", APP_ROOT / "djapp" / "__main__.py"):
            for argv, quiet in (([str(path)], False), ([str(path), "--export", "a", "b"], True)):
                with self.subTest(launcher=path.name, argv=argv[1:]), patch.object(sys, "argv", argv), \
                     patch.object(floor, "ready", return_value=False), patch.object(floor, "tell", return_value=0) as tell, \
                     patch("multiprocessing.freeze_support"), patch.dict(sys.modules, {"djapp.app": None}), \
                     self.assertRaises(SystemExit) as stopped:
                    runpy.run_path(str(path), run_name="__main__")
                self.assertEqual(stopped.exception.code, 0)
                tell.assert_called_once_with(quiet=quiet)

    # what runs before the check: the modules that compile_core.py leaves in plain Python, and nothing else of the program
    def test_the_check_loads_only_plain_modules(self):
        import compile_core

        code = "import sys; from djapp import floor, integrity; print(*sorted(m for m in sys.modules if m.startswith('djapp.')))"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=child_env(), check=True, timeout=60).stdout.split()
        self.assertEqual(out, ["djapp.brand", "djapp.floor", "djapp.integrity"])
        self.assertTrue({m.split(".")[1] + ".py" for m in out} <= set(compile_core.KEEP))


if __name__ == "__main__":
    unittest.main()
