"""Regression tests: kanit.py stop hook accepts UTF-8 BOM on stdin."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "kanit-denetcisi" / "kanit.py"


class KanitStdinBomTest(unittest.TestCase):
    def test_stop_blocks_when_stdin_has_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            rules = root / "kurallar.json"
            transcript = root / "session.jsonl"

            rules.write_text(
                json.dumps(
                    {
                        "kurallar": [
                            {
                                "ad": "posta-kontrol",
                                "kanit": "posta-kanit",
                                "mod": "engelle",
                                "niyet": [r"posta"],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            transcript.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": "2026-12-25T10:00:00.000Z",
                        "message": {"content": "posta kutusunu kontrol et"},
                    },
                    ensure_ascii=False,
                )
                + "\n"
                + json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-25T10:00:05.000Z",
                        "message": {"content": "Bakiyorum."},
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            payload = {
                "session_id": "bom-test-session",
                "transcript_path": str(transcript),
                "stop_hook_active": False,
            }
            raw = b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8")

            env = dict(os.environ)
            env["HOME"] = str(root)
            env["USERPROFILE"] = str(root)
            env["APPDATA"] = str(root)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "stop",
                    "--durum",
                    str(state_dir),
                    "--kurallar",
                    str(rules),
                ],
                input=raw,
                capture_output=True,
                env=env,
                timeout=15,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            self.assertEqual(proc.stderr, b"")
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data.get("decision"), "block")


if __name__ == "__main__":
    unittest.main()
