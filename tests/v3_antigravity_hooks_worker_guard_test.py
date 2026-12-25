"""Security regression tests for antigravity_hooks worker and junction guards."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import antigravity_hooks as agy


def _make_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and link.exists()


class AntigravityHooksWorkerGuardTests(unittest.TestCase):
    def test_worker_refuses_to_read_or_unlink_file_outside_state_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            victim = root / "victim.json"
            victim.write_text(json.dumps({"conversationId": "c1", "transcriptPath": ""}), encoding="utf-8")
            with mock.patch.object(agy, "STATE_DIR", state):
                agy._worker_from_path(victim)
            self.assertTrue(victim.exists(), "worker must not unlink files outside STATE_DIR")

    def test_worker_refuses_junction_state_dir(self):
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            payload_file = outside / "antigravity-stop-abc.json"
            payload_file.write_text(json.dumps({"conversationId": "c1"}), encoding="utf-8")
            state_link = root / "state"
            if not _make_junction(state_link, outside):
                self.skipTest("Could not create NTFS junction")
            try:
                with mock.patch.object(agy, "STATE_DIR", state_link):
                    agy._worker_from_path(state_link / "antigravity-stop-abc.json")
                self.assertTrue(payload_file.exists(), "worker must not unlink through junction STATE_DIR")
            finally:
                if state_link.exists():
                    os.rmdir(state_link)

    def test_pre_invocation_sets_no_default_cwd_in_exe_path_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            vault = root / "vault"
            vault.mkdir()
            captured = {}

            def fake_runner(cmd, **kwargs):
                captured["env"] = kwargs.get("env", {})
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"hookSpecificOutput": {"additionalContext": "ok"}}),
                    stderr="",
                )

            with mock.patch.object(agy, "STATE_DIR", state), \
                 mock.patch.object(agy, "VAULT_ROOT", vault), \
                 mock.patch.object(os, "name", "nt"), \
                 mock.patch.dict(os.environ, {"BEYIN_INVOKED_BY": ""}, clear=False):
                agy.pre_invocation({"invocationNum": 0, "conversationId": "conv-1"}, runner=fake_runner)
            self.assertEqual(captured.get("env", {}).get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_run_worker_rejects_transcript_inside_junction(self):
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            outside = root / "outside"
            outside.mkdir()
            transcript = outside / "chat.jsonl"
            transcript.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")
            link = root / "linked-transcripts"
            if not _make_junction(link, outside):
                self.skipTest("Could not create NTFS junction")
            try:
                with mock.patch.object(agy, "STATE_DIR", state), \
                     mock.patch.object(agy.subprocess, "run") as mock_run:
                    agy._run_worker({"conversationId": "c1", "transcriptPath": str(link / "chat.jsonl")})
                mock_run.assert_not_called()
            finally:
                if link.exists():
                    os.rmdir(link)


if __name__ == "__main__":
    unittest.main()
