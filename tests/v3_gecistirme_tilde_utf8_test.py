"""Regression tests for ~ expansion and UTF-8 stdio in extras/gecistirme-denetcisi/gecistirme.py."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "gecistirme-denetcisi" / "gecistirme.py"


class GecistirmeTildeUtf8Test(unittest.TestCase):
    def _env(self, home: Path, io_encoding: str = "utf-8") -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["PYTHONIOENCODING"] = io_encoding
        env.pop("PYTHONUTF8", None)
        return env

    def test_durum_expands_tilde(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            home.mkdir()
            work.mkdir()
            # Provide empty PATH so claude isn't found -> FileNotFoundError logged cleanly to olaylar.jsonl.
            env = self._env(home)
            env["PATH"] = ""
            payload = {"session_id": "s1", "last_assistant_message": "Test hata verdi."}

            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--durum", "~/.claude/gecistirme-test"],
                input=json.dumps(payload),
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            expected = home / ".claude" / "gecistirme-test" / "olaylar.jsonl"
            literal_tilde = work / "~" / ".claude" / "gecistirme-test" / "olaylar.jsonl"
            self.assertTrue(
                expected.is_file(),
                f"expected olaylar.jsonl under HOME ({expected}), literal_tilde_exists={literal_tilde.is_file()}",
            )
            self.assertFalse(literal_tilde.exists())

    def test_cp1252_stderr_with_turkish_error_path_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            home.mkdir()
            work.mkdir()
            # Pass a Turkish character in --durum that is a regular file so mkdir fails with FileExistsError
            # containing the Turkish path, triggering the stderr error handler under cp1252.
            blocker = root / "kasa-Şule-engel"
            blocker.write_text("file", encoding="utf-8")
            env = self._env(home, io_encoding="cp1252")
            env["PATH"] = ""
            payload = {"session_id": "s2", "last_assistant_message": "Test hata verdi."}

            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--durum", str(blocker)],
                input=json.dumps(payload).encode("utf-8"),
                cwd=str(work),
                env=env,
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"cp1252 stderr crash: rc={proc.returncode} stderr={proc.stderr!r}",
            )
            self.assertNotIn(b"UnicodeEncodeError", proc.stderr)


if __name__ == "__main__":
    unittest.main()
