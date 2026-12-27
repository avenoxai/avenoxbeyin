import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import isolated_env

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "gecistirme-denetcisi" / "gecistirme.py"

class GecistirmeTildeUtf8Test(unittest.TestCase):
    def test_state_path_and_turkish_errors_on_a_windows_pipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home = Path(tmp), Path(tmp) / "home"
            blocker = root / "kasa-Şule-engel"
            blocker.touch()
            env = dict(isolated_env(home), PATH="")  # no real client
            for target, encoding in (("~/.claude/test", "utf-8"), (blocker, "cp1252")):
                with self.subTest(target=target):
                    env["PYTHONIOENCODING"] = encoding
                    payload = {"session_id": encoding, "last_assistant_message": "Test hata verdi."}
                    proc = subprocess.run([sys.executable, SCRIPT, "--durum", target], cwd=root, env=env,
                                          input=json.dumps(payload).encode(), capture_output=True, timeout=15)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertNotIn(b"UnicodeEncodeError", proc.stderr)
            self.assertTrue((home / ".claude/test/olaylar.jsonl").is_file())
            self.assertFalse((root / "~").exists())

if __name__ == "__main__":
    unittest.main()
