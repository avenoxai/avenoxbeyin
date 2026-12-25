"""engine.py __main__ cp1252 borusunda Türkçe JSON çıktısını çökmeden yazmalı."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"


class RuyaEngineUtf8Test(unittest.TestCase):
    def test_main_outputs_turkish_json_under_cp1252_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "user"
            home.mkdir(parents=True)
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "AppData" / "Roaming"),
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
            }
            code = (
                "import runpy, sys, types; "
                f"sys.path.insert(0, {str(RESEARCH_DIR)!r}); "
                "fake = types.ModuleType('ruya_settings'); "
                "fake.ROOT = __import__('pathlib').Path('.'); "
                "fake.SETTINGS = {}; "
                "fake.path = lambda k: __import__('pathlib').Path(k); "
                "fake.allowed = lambda k: k in ('research', 'astra'); "
                "sys.modules['ruya_settings'] = fake; "
                "orig_open = open; "
                "import trial; "
                "orig_cycle = None; "
                "import sys as _s; _s.argv = ['engine.py', 'cycle']; "
                "import importlib.util; "
                f"spec = importlib.util.spec_from_file_location('__main__', {str(RESEARCH_DIR / 'engine.py')!r}); "
                "mod = importlib.util.module_from_spec(spec); "
                "mod.cycle = lambda: {'status': 'ok', 'reason': 'kasa-Şule güncel'}; "
                "source = __import__('pathlib').Path(spec.origin).read_text(encoding='utf-8'); "
                "source = source.replace('out=cycle()', 'out={\"status\": \"ok\", \"reason\": \"kasa-Şule güncel\"}'); "
                "exec(compile(source, spec.origin, 'exec'), {'__name__': '__main__', '__file__': spec.origin})"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
            )
            stderr = proc.stderr.decode("utf-8", errors="replace")
            self.assertEqual(proc.returncode, 0, msg=f"rc={proc.returncode} stderr={stderr}")
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["reason"], "kasa-Şule güncel")


if __name__ == "__main__":
    unittest.main()
