"""Kiro hook subprocess byte-decoding and fail-open error handling tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_kiro as kiro


class KiroSubprocessBytesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_context_uses_bytes_mode_for_subprocess(self):
        seen = {}

        def fake_run(command, **kwargs):
            seen["kwargs"] = dict(kwargs)
            payload = json.dumps({"hookSpecificOutput": {"additionalContext": "merhaba"}}).encode("utf-8")
            return subprocess.CompletedProcess(command, 0, stdout=payload, stderr=b"")

        with mock.patch.object(kiro.subprocess, "run", side_effect=fake_run):
            text = kiro.context(self.vault, self.state, "UserPromptSubmit", {"prompt": "selam"})

        self.assertEqual(text, "merhaba")
        self.assertFalse(seen["kwargs"].get("text", False))
        self.assertIsInstance(seen["kwargs"].get("input"), bytes)

    def test_context_fails_open_on_invalid_utf8_stdout(self):
        # Simulate a hook process exiting 0 while emitting invalid UTF-8 bytes
        # (e.g., locale-encoded output on Windows).
        def fake_run(command, **kwargs):
            if kwargs.get("text"):
                # On Windows subprocess decodes in a reader thread and leaves stdout=None.
                return subprocess.CompletedProcess(command, 0, stdout=None, stderr="")
            return subprocess.CompletedProcess(command, 0, stdout=b"\xff\xfe{bad}", stderr=b"")

        with mock.patch.object(kiro.subprocess, "run", side_effect=fake_run):
            text = kiro.context(self.vault, self.state, "UserPromptSubmit", {"prompt": "selam"})

        self.assertEqual(text, "")

    def test_context_fails_open_on_none_stdout_and_non_utf8_real_subprocess(self):
        # Real child process emitting raw non-UTF-8 bytes with exit status 0.
        fake_hook = self.root / "fake_kiro_hook.py"
        fake_hook.write_text(
            "import sys\nsys.stdout.buffer.write(b'\\xff\\xfe{\"hookSpecificOutput\":{\"additionalContext\":\"x\"}}')\n",
            encoding="utf-8",
        )
        orig_with_name = Path.with_name

        def fake_with_name(self, name):
            if name == "beyin_v3_hook.py" and self == Path(kiro.__file__):
                return fake_hook
            return orig_with_name(self, name)

        with mock.patch.object(Path, "with_name", fake_with_name):
            text = kiro.context(self.vault, self.state, "SessionStart", {})

        self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()
