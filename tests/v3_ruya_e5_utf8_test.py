"""Tests for UTF-8 stdio reconfiguration in extras/ruya/e5.py."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "extras" / "ruya" / "e5.py"


class RuyaE5Utf8Test(unittest.TestCase):
    def _run_cp1252(self, code):
        with tempfile.TemporaryDirectory(prefix="avx-e5-utf8-") as tmp:
            env = {
                **os.environ,
                "HOME": tmp,
                "USERPROFILE": tmp,
                "APPDATA": tmp,
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            return subprocess.run(
                [sys.executable, "-B", "-c", code],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

    def test_main_reconfigures_stdio_to_utf8_on_cp1252_pipe(self):
        code = f"""
import runpy, sys, unittest.mock
script = {str(SCRIPT)!r}
with unittest.mock.patch.object(sys, "argv", [script, "--apply"]), \\
     unittest.mock.patch("subprocess.run", side_effect=lambda *a, **kw: None), \\
     unittest.mock.patch("urllib.request.urlopen") as m_url:
    import io, hashlib, tempfile, pathlib
    # Prepare fake ~/.ruya/venv/Scripts/python.exe + pyvenv.cfg + e5 files
    home = pathlib.Path.home() / ".ruya"
    env = home / "venv"
    scripts = env / "Scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (env / "pyvenv.cfg").write_text("home = x\\n", encoding="utf-8")
    (scripts / "python.exe").write_bytes(b"")
    e5_dir = home / "e5"
    e5_dir.mkdir(parents=True, exist_ok=True)
    # Run with real e5 module loaded via runpy by patching verify to skip network/hash
    import importlib.util
    spec = importlib.util.spec_from_file_location("e5", script)
    mod = importlib.util.module_from_spec(spec)
    with unittest.mock.patch("hashlib.file_digest") as m_digest:
        m_digest.side_effect = lambda stream, alg: type("D", (), {{"hexdigest": lambda self: ""}})()
        # Invoke __main__ after patching setup's verify check via patched file_digest per file
        digests = {{
            "model.onnx": "2523551878658b305550d8759443822dbfda9ed9c8012ef2c354ba2c5b9de503",
            "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
        }}
        for name in digests:
            (e5_dir / name).write_bytes(b"ok")
        def fake_digest(stream, alg):
            for n, d in digests.items():
                if stream.name.endswith(n):
                    return type("D", (), {{"hexdigest": lambda self, v=d: v}})()
            return type("D", (), {{"hexdigest": lambda self: ""}})()
        m_digest.side_effect = fake_digest
        with unittest.mock.patch.object(sys, "platform", "win32"):
            runpy.run_path(script, run_name="__main__")
"""
        proc = self._run_cp1252(code)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("E5 dosyaları doğrulandı", proc.stdout)


if __name__ == "__main__":
    unittest.main()
