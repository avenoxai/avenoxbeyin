"""Regression tests: silme-kapisi/kapi.py accepts UTF-8 BOM on stdin."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "silme-kapisi" / "kapi.py"


class SilmeKapisiStdinBomTest(unittest.TestCase):
    def test_hook_blocks_rm_when_stdin_has_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "kasa-Şule" / "not.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("merhaba\n", encoding="utf-8")

            payload = {
                "tool_name": "Bash",
                "tool_input": {"command": f'rm "{target}"'},
                "cwd": str(root),
            }
            raw = b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8")

            env = dict(os.environ)
            env["HOME"] = str(root)
            env["USERPROFILE"] = str(root)
            env["APPDATA"] = str(root)

            proc = subprocess.run(
                [sys.executable, str(SCRIPT)],
                input=raw,
                capture_output=True,
                env=env,
                timeout=15,
            )

            stderr = proc.stderr.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 2, stderr)
            self.assertIn("DURDU", stderr)


if __name__ == "__main__":
    unittest.main()
