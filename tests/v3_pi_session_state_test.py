"""Pi extension must isolate pinned, firstPromptSeen, and compacted state per session."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_pi as pi_adapter

NODE = shutil.which('node')

DRIVER = r'''
import { pathToFileURL } from "node:url"

const pluginPath = process.argv[1]
const vault = process.argv[2]
const mode = process.argv[3]

const mod = await import(pathToFileURL(pluginPath).href)
const handlers = new Map()
const flags = new Map()
const pi = {
  events: { emit() {}, on() {} },
  registerFlag(name, def) { if (!flags.has(name) && "default" in def) flags.set(name, def.default) },
  getFlag(name) { return flags.get(name) },
  on(name, fn) { handlers.set(name, fn) },
}
mod.default(pi)

const ctxFor = (id) => ({
  cwd: vault,
  sessionManager: { getSessionId: () => id },
})
const fire = (name, event, id) => handlers.get(name)?.(event, ctxFor(id))

if (mode === "interleaved_openings") {
  await fire("session_start", {}, "sess-a")
  await fire("session_start", {}, "sess-b")
  const outA = await fire("before_agent_start", { messageType: "user", prompt: "hello a" }, "sess-a")
  const outB = await fire("before_agent_start", { messageType: "user", prompt: "hello b" }, "sess-b")
  console.log(JSON.stringify({ outA, outB }))
} else if (mode === "shutdown_isolation") {
  await fire("session_start", {}, "sess-a")
  await fire("session_start", {}, "sess-b")
  await fire("session_shutdown", {}, "sess-a")
  const outB = await fire("before_agent_start", { messageType: "user", prompt: "hello b" }, "sess-b")
  const outA2 = await fire("before_agent_start", { messageType: "user", prompt: "restart a" }, "sess-a")
  console.log(JSON.stringify({ outB, outA2 }))
} else if (mode === "interleaved_compaction") {
  await fire("session_compact", {}, "sess-a")
  await fire("session_compact", {}, "sess-b")
  const ctxA = await fire("context", { messages: [] }, "sess-a")
  const ctxB = await fire("context", { messages: [] }, "sess-b")
  console.log(JSON.stringify({ ctxA, ctxB }))
} else if (mode === "shutdown_clears_session_flags") {
  await fire("session_start", {}, "sess-a")
  await fire("before_agent_start", { messageType: "user", prompt: "first" }, "sess-a")
  await fire("session_compact", {}, "sess-a")
  await fire("session_shutdown", {}, "sess-a")
  const staleCtx = await fire("context", { messages: [] }, "sess-a")
  await fire("session_start", {}, "sess-a")
  const restarted = await fire("before_agent_start", { messageType: "user", prompt: "second" }, "sess-a")
  console.log(JSON.stringify({ staleCtx, restarted }))
}
'''

STUB_HOOK = r'''
import json, sys
payload = json.loads(sys.stdin.read() or "{}")
event = payload.get("hook_event_name")
sid = payload.get("session_id")
if event == "SessionStart":
    kind = "GOAL" if payload.get("goal_replay_only") else "OPEN"
    text = f"{kind}:{sid}"
    print(json.dumps({"hookSpecificOutput": {"additionalContext": text}}))
elif event == "UserPromptSubmit":
    print(json.dumps({"hookSpecificOutput": {"additionalContext": f"TURN:{sid}:{payload.get('prompt','')}"}}))
else:
    print("{}")
'''


@unittest.skipUnless(NODE, 'node is required to execute the generated Pi extension')
class PiSessionStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-pi-session-state-'))
        self.vault = self.tmp / 'Vault'
        self.state = self.tmp / 'state'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.state.mkdir(parents=True)
        (self.state / 'session-goal.enabled').write_text('on\n', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8'
        )
        (self.vault / '.claude/scripts/beyin_v3_hook.py').write_text(STUB_HOOK, encoding='utf-8')
        files = pi_adapter.plan_plugin(self.vault, self.state)
        self.plugin = self.vault / '.pi/extensions/beyin-v3.mjs'
        self.plugin.parent.mkdir(parents=True, exist_ok=True)
        self.plugin.write_bytes(files['.pi/extensions/beyin-v3.ts'])
        self.env = dict(os.environ, BEYIN_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE='1')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, mode):
        result = subprocess.run(
            [NODE, '--input-type=module', '-e', DRIVER, str(self.plugin), str(self.vault), mode],
            capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_interleaved_session_starts_keep_each_session_opening(self):
        data = self._run('interleaved_openings')
        self.assertIn('OPEN:sess-a', data['outA']['message']['content'])
        self.assertNotIn('OPEN:sess-b', data['outA']['message']['content'])
        self.assertIn('OPEN:sess-b', data['outB']['message']['content'])
        self.assertNotIn('OPEN:sess-a', data['outB']['message']['content'])

    def test_shutdown_of_one_session_preserves_other_session_opening(self):
        data = self._run('shutdown_isolation')
        self.assertIn('OPEN:sess-b', data['outB']['message']['content'])
        self.assertNotIn('OPEN:sess-a', data['outA2']['message']['content'])

    def test_interleaved_compactions_replay_goal_for_each_session(self):
        data = self._run('interleaved_compaction')
        self.assertEqual(data['ctxA']['messages'][0]['content'], 'GOAL:sess-a')
        self.assertEqual(data['ctxB']['messages'][0]['content'], 'GOAL:sess-b')

    def test_shutdown_clears_compacted_goal_and_first_prompt_flag(self):
        data = self._run('shutdown_clears_session_flags')
        self.assertIsNone(data.get('staleCtx'))
        self.assertIn('OPEN:sess-a', data['restarted']['message']['content'])


if __name__ == '__main__':
    unittest.main()
