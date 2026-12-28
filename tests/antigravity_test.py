#!/usr/bin/env python3
"""Regression tests for the Antigravity adapter and shared model runner."""

from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import flush  # noqa: E402
import antigravity_hooks as hooks  # noqa: E402
import render_antigravity_hooks as renderer  # noqa: E402


def _load_compile():
    spec = importlib.util.spec_from_file_location("beyin_compile_antigravity_test", SCRIPTS / "compile.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("compile module could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COMPILE = _load_compile()


class AntigravityTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def vault(self, name):
        vault = self.root / name
        scripts = vault / ".claude/scripts"
        scripts.mkdir(parents=True)
        (scripts / "antigravity_hooks.py").touch()
        return vault

    def test_transcript_extracts_only_user_and_planner_text(self) -> None:
        transcript = self.root / "transcript.jsonl"
        records = [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "ilk soru"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "ilk cevap"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "toolCall": {"name": "x"}},
            {"type": "TOOL_RESULT", "content": "gizli araç çıktısı"},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "son soru"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "son cevap"},
        ]
        transcript.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
        turns = flush.read_transcript(transcript)
        self.assertEqual(
            turns,
            [("user", "ilk soru"), ("assistant", "ilk cevap"), ("user", "son soru"), ("assistant", "son cevap")],
        )
        self.assertEqual(hooks._latest_exchange(turns), turns[-2:])

    def test_renderer_is_absolute_idempotent_and_preserves_unrelated(self) -> None:
        vault = self.vault("vault with spaces")
        resolved_vault = vault.resolve()
        agents = vault / ".agents"
        agents.mkdir()
        existing = {"user-hook": {"Stop": [{"command": "keep-me"}]}}
        (agents / "hooks.json").write_text(json.dumps(existing), encoding="utf-8")

        first = renderer.write(vault, "posix", Path(sys.executable))
        first_body = first.read_text(encoding="utf-8")
        second = renderer.write(vault, "posix", Path(sys.executable))
        second_body = second.read_text(encoding="utf-8")
        payload = json.loads(second.read_text(encoding="utf-8"))

        self.assertEqual(first_body, second_body)
        self.assertEqual(payload["user-hook"], existing["user-hook"])
        managed = payload["avenox-beyin"]
        self.assertEqual(set(managed), {"PreInvocation", "Stop"})
        for event, action in (("PreInvocation", "pre-invocation"), ("Stop", "stop")):
            command = managed[event][0]["command"]
            self.assertIn(str(resolved_vault), command)
            self.assertIn(action, command)

    def test_pre_invocation_uses_zero_based_first_call_and_ephemeral_message(self) -> None:
        output = {"hookSpecificOutput": {"additionalContext": "kalıcı bağlam"}}
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(output), stderr=""))
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(hooks, "STATE_DIR", self.root):
            first, duplicate, later = [hooks.pre_invocation(dict(invocationNum=n, conversationId="conversation-1"),
                                                           runner=runner) for n in (0, 0, 1)]
        self.assertEqual(first, {"injectSteps": [{"ephemeralMessage": "kalıcı bağlam"}]})
        self.assertEqual((duplicate, later), ({}, {}))
        runner.assert_called_once()
        args = runner.call_args.kwargs
        self.assertEqual(json.loads(args["input"])["session_id"], "conversation-1")
        self.assertEqual(args["env"]["BEYIN_MODEL_RUNNER"], "antigravity")

    def test_stop_contract_only_spawns_after_fully_idle(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(hooks, "_spawn_worker") as spawn,
        ):
            self.assertEqual(hooks.stop({"fullyIdle": False}), {"decision": "stop"})
            self.assertEqual(hooks.stop({"fullyIdle": True}), {"decision": "stop"})
        spawn.assert_called_once_with({"fullyIdle": True})

    def test_antigravity_runners_use_supported_headless_flags(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="özet\n", stderr="")
        vault = self.vault("vault")
        with (
            mock.patch.object(flush.shutil, "which", return_value="/usr/bin/agy"),
            mock.patch.object(flush.subprocess, "run", return_value=completed) as run,
        ):
            output, error = flush._run_antigravity("özetle", vault)
        self.assertEqual((output, error), ("özet", None))
        args = run.call_args.args[0]
        self.assertIn("-p", args)
        self.assertIn("--print-timeout", args)
        self.assertIn("--sandbox", args)
        self.assertNotIn("--effort", args)

        stage = self.root / "stage"
        stage.mkdir()
        (stage / ".beyin-compile-prompt.md").write_text("prompt", encoding="utf-8")
        with (
            mock.patch.object(COMPILE.shutil, "which", return_value="/usr/bin/agy"),
            mock.patch.object(COMPILE.subprocess, "run", return_value=completed) as run,
        ):
            self.assertIsNone(COMPILE._run_antigravity("ignored", stage))
        args = run.call_args.args[0]
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertIn("--sandbox", args)

    def test_read_payload_handles_utf8_bom(self) -> None:
        stream = io.StringIO("\ufeff" + json.dumps({"action": "pre-invocation", "conversationId": "c1"}))
        payload = hooks._read_payload(stream)
        self.assertEqual(payload, {"action": "pre-invocation", "conversationId": "c1"})

        bytes_stream = io.BytesIO(b"\xef\xbb\xbf" + json.dumps({"action": "stop"}).encode("utf-8"))
        payload2 = hooks._read_payload(bytes_stream)
        self.assertEqual(payload2, {"action": "stop"})

    def test_main_outputs_utf8_json_under_cp1252_pipe(self) -> None:
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        message = "kalıcı bağlam şimdi İstanbul"
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import antigravity_hooks as h; "
            f"h.pre_invocation = lambda _p: {{'injectSteps': [{{'ephemeralMessage': {message!r}}}]}}; "
            "sys.exit(h.main(['pre-invocation']))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            input=b"{}",
            capture_output=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr.decode("utf-8", errors="replace"))
        decoded = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(decoded, {"injectSteps": [{"ephemeralMessage": message}]})

    def test_worker_deduplicates_plain_and_bom_state(self):
        vault, state = self.vault("vault"), self.root / "state"
        transcript = self.root / "transcript.jsonl"
        turns = [dict(type="USER_INPUT", content="karar"), dict(type="PLANNER_RESPONSE", content="uygulandı")]
        transcript.write_text("".join(json.dumps(row) + "\n" for row in turns), encoding="utf-8")
        for prefix in (b"", b"\xef\xbb\xbf"):
            with self.subTest(prefix=prefix):
                key = "bom" if prefix else "plain"
                payload = dict(conversationId=key, transcriptPath=str(transcript))

                def complete(command, **kwargs):
                    path = Path(command[command.index("--hook-input") + 1])
                    session = json.loads(path.read_bytes())["session_id"]
                    flush._session_state_path(state, session).write_bytes(prefix + b'{"status":"ok"}\n')
                    return subprocess.CompletedProcess(command, 0)

                with mock.patch.multiple(hooks, STATE_DIR=state, VAULT_ROOT=vault, SCRIPT_DIR=vault / ".claude/scripts"), \
                        mock.patch.object(hooks.subprocess, "run", side_effect=complete) as run:
                    hooks._run_worker(payload)
                    saved = hooks._conversation_state_path(key)
                    self.assertRegex(json.loads(saved.read_bytes())["last_turn_digest"], r"^[0-9a-f]{64}$")
                    saved.write_bytes(prefix + saved.read_bytes())
                    hooks._run_worker(payload)
                    run.assert_called_once()

        worker_payload = self.root / "worker-bom.json"
        worker_payload.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
        with mock.patch.object(hooks, "_run_worker") as run_worker:
            self.assertEqual(hooks._worker_from_path(worker_payload), 0)
        run_worker.assert_called_once_with(payload)
        self.assertFalse(worker_payload.exists())

    def test_renderer_cli_prints_turkish_vault_path_under_cp1252_pipe(self) -> None:
        vault = self.vault("kasa-Şule")
        result = subprocess.run([sys.executable, SCRIPTS / "render_antigravity_hooks.py",
                                 "--vault", vault, "--platform", "windows"],
                                capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp1252"))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = (vault.resolve() / ".agents" / "hooks.json").resolve()
        self.assertEqual(Path(result.stdout.decode("utf-8").strip()).resolve(), expected)
        self.assertTrue(expected.is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
