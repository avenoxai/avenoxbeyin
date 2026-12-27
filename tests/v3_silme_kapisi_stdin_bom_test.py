"""Regression tests: silme-kapisi/kapi.py accepts UTF-8 BOM on stdin."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from v3_package_helpers import inherited_env

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "silme-kapisi" / "kapi.py"


class SilmeKapisiStdinBomTest(unittest.TestCase):
    def test_hook_blocks_rm_when_stdin_has_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Never executed. The hook exempts files under /tmp.
            payload = {"tool_name": "Bash", "tool_input": {"command": 'rm "/srv/kasa-Şule/not.md"'}, "cwd": tmp}
            proc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, timeout=15,
                                  input=json.dumps(payload, ensure_ascii=False).encode("utf-8-sig"),
                                  env=inherited_env(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp))
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn(b"DURDU", proc.stderr)
