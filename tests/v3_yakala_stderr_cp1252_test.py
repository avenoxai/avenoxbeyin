"""Regression tests for cp1252 stderr handling in beyin_v3_yakala."""
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala


class _FakeTty(io.StringIO):
    def isatty(self):
        return True


class YakalaStderrCp1252Test(unittest.TestCase):
    def test_defuddle_non_tty_message_survives_cp1252_stderr(self):
        buf = io.BytesIO()
        stderr = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with patch.object(sys, "stdin", io.StringIO("")), patch.object(sys, "stderr", stderr):
                result = yakala._prompt_defuddle_approval(state)
            stderr.flush()
        self.assertFalse(result)
        text = buf.getvalue().decode("cp1252")
        self.assertIn("Defuddle", text)

    def test_defuddle_tty_approval_succeeds_on_cp1252_stderr(self):
        buf = io.BytesIO()
        stderr = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with patch.object(sys, "stdin", _FakeTty("e\n")), patch.object(sys, "stderr", stderr):
                result = yakala._prompt_defuddle_approval(state)
            stderr.flush()
            approved = yakala._defuddle_approval_path(state).is_file()
        self.assertTrue(result)
        self.assertTrue(approved)
        self.assertIn("Yakala", buf.getvalue().decode("cp1252"))

    def test_main_value_error_turkish_text_on_cp1252_stderr(self):
        script_path = SCRIPTS / "beyin_v3_yakala.py"
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            env["APPDATA"] = tmp
            env["PYTHONIOENCODING"] = "cp1252"
            # Execute the real __main__ block of beyin_v3_yakala.py with a Turkish ValueError.
            runner = (
                "import sys\n"
                "from pathlib import Path\n"
                f"script = Path({str(script_path)!r})\n"
                "src = script.read_text(encoding='utf-8')\n"
                "tail = src[src.index(\"if __name__ == '__main__':\"):]\n"
                "def _fail(): raise ValueError('Ek bağlantılar bir liste olmalı: kasa-Şule')\n"
                "exec(compile(tail, str(script), 'exec'), {'__name__': '__main__', 'main': _fail, 'sys': sys})\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", runner],
                env=env,
                capture_output=True,
                timeout=15,
            )
        self.assertEqual(proc.returncode, 1, proc.stderr.decode("cp1252", "replace"))
        self.assertNotIn(b"UnicodeEncodeError", proc.stderr)
        self.assertIn("kasa-", proc.stderr.decode("cp1252", "replace"))


if __name__ == "__main__":
    unittest.main()
