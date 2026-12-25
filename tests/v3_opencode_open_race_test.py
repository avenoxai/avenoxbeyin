"""OpenCode vault-local and bridge plugins must deduplicate concurrent open() and prevent resurrection after end()."""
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

import beyin_v3_bridge as bridge
import beyin_v3_opencode as opencode

NODE = shutil.which('node')

VAULT_DRIVER = r'''
import { appendFileSync } from "node:fs"
import { pathToFileURL } from "node:url"

const pluginPath = process.argv[1]
const cwd = process.argv[2]
const mode = process.argv[3]
const logFile = process.argv[4]

const mod = await import(pathToFileURL(pluginPath).href)
let infoCalls = 0
let releaseInfo
const infoStarted = new Promise((r) => { globalThis._markStarted = r })
const infoGate = new Promise((r) => { releaseInfo = r })

const client = {
  session: {
    get: async () => {
      infoCalls += 1
      globalThis._markStarted()
      await infoGate
      return { data: { directory: cwd } }
    },
  },
}

const hooks = await mod.BeyinV3({ client, directory: cwd })

if (mode === "concurrent_messages") {
  const p1 = hooks["chat.message"]({ sessionID: "s1" }, { parts: [{ type: "text", text: "first" }] })
  await infoStarted
  const p2 = hooks["chat.message"]({ sessionID: "s1" }, { parts: [{ type: "text", text: "second" }] })
  releaseInfo()
  await Promise.all([p1, p2])
  console.log(JSON.stringify({ infoCalls }))
} else if (mode === "end_during_open") {
  const p1 = hooks["chat.message"]({ sessionID: "s1" }, { parts: [{ type: "text", text: "first" }] })
  await infoStarted
  const pEnd = hooks.event({ event: { type: "session.deleted", properties: { info: { id: "s1" } } } })
  releaseInfo()
  await Promise.all([p1, pEnd])
  await hooks.event({ event: { type: "session.idle", properties: { sessionID: "s1" } } })
  console.log(JSON.stringify({ infoCalls }))
}
'''

BRIDGE_DRIVER = r'''
import { pathToFileURL } from "node:url"

const pluginPath = process.argv[1]
const cwd = process.argv[2]
const mode = process.argv[3]

const mod = await import(pathToFileURL(pluginPath).href)
let infoCalls = 0
let releaseInfo
const infoStarted = new Promise((r) => { globalThis._markStarted = r })
const infoGate = new Promise((r) => { releaseInfo = r })

const client = {
  session: {
    get: async () => {
      infoCalls += 1
      globalThis._markStarted()
      await infoGate
      return { data: { directory: cwd } }
    },
  },
}

const hooks = await mod.BeyinV3({ client, directory: cwd })

if (mode === "concurrent_messages") {
  const p1 = hooks["chat.message"]({ sessionID: "s1" })
  await infoStarted
  const p2 = hooks["chat.message"]({ sessionID: "s1" })
  releaseInfo()
  await Promise.all([p1, p2])
  console.log(JSON.stringify({ infoCalls }))
} else if (mode === "end_during_open") {
  const p1 = hooks["chat.message"]({ sessionID: "s1" })
  await infoStarted
  const pEnd = hooks.event({ event: { type: "session.deleted", properties: { info: { id: "s1" } } } })
  releaseInfo()
  await Promise.all([p1, pEnd])
  await hooks.event({ event: { type: "session.idle", properties: { sessionID: "s1" } } })
  console.log(JSON.stringify({ infoCalls }))
}
'''

STUB_HOOK = r'''
import json, os, sys
payload = json.loads(sys.stdin.read() or "{}")
log = os.environ["TEST_EVENT_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"event": payload.get("hook_event_name"), "session_id": payload.get("session_id")}) + "\n")
print(json.dumps({"hookSpecificOutput": {"additionalContext": "ok"}}))
'''


@unittest.skipUnless(NODE, 'node is required to execute OpenCode plugins')
class OpenCodeOpenRaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-opencode-open-race-'))
        self.vault = self.tmp / 'Vault'
        self.state = self.tmp / 'state'
        self.project = self.tmp / 'Projects' / 'Demo'
        self.home = self.tmp / 'home'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.project.mkdir(parents=True)
        self.home.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.log = self.tmp / 'events.jsonl'
        (self.vault / '.claude/scripts/beyin_v3_hook.py').write_text(STUB_HOOK, encoding='utf-8')
        self.vault_plugin = self.vault / '.opencode/plugins/beyin-v3.js'
        self.vault_plugin.parent.mkdir(parents=True, exist_ok=True)
        self.vault_plugin.write_bytes(opencode.plan_plugin(self.vault, self.state)['.opencode/plugins/beyin-v3.js'])

        self.bridge_plugin = self.tmp / 'bridge-cfg' / 'plugins' / 'beyin-v3-bridge.js'
        self.bridge_settings = self.tmp / 'bridge-cfg' / 'beyin-v3-bridge.json'
        self.bridge_plugin.parent.mkdir(parents=True, exist_ok=True)
        self.bridge_plugin.write_text(bridge.opencode_plugin_content(), encoding='utf-8')
        bridge_stub = self.tmp / 'bridge_stub.py'
        bridge_stub.write_text(STUB_HOOK, encoding='utf-8')
        self.bridge_settings.write_text(
            json.dumps({'managed_by': 'beyin-v3-bridge', 'schema': 1, 'python': sys.executable, 'command': [str(bridge_stub)]}),
            encoding='utf-8',
        )
        self.env = dict(os.environ, BEYIN_PYTHON=sys.executable, TEST_EVENT_LOG=str(self.log), PYTHONDONTWRITEBYTECODE='1')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _events(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines() if line.strip()]

    def _run(self, driver, plugin, cwd, mode):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(
            [NODE, '--input-type=module', '-e', driver, str(plugin), str(cwd), mode, str(self.log)],
            capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout), self._events()

    def test_vault_plugin_concurrent_messages_open_and_start_once(self):
        meta, events = self._run(VAULT_DRIVER, self.vault_plugin, self.vault, 'concurrent_messages')
        self.assertEqual(meta['infoCalls'], 1)
        starts = [e for e in events if e['event'] == 'SessionStart']
        self.assertEqual(len(starts), 1, events)

    def test_vault_plugin_end_during_open_does_not_resurrect_session(self):
        meta, events = self._run(VAULT_DRIVER, self.vault_plugin, self.vault, 'end_during_open')
        self.assertEqual(meta['infoCalls'], 1)
        self.assertEqual(events, [], f'ended session must not emit SessionStart/Stop after open finishes: {events}')

    def test_bridge_plugin_concurrent_messages_open_and_start_once(self):
        meta, events = self._run(BRIDGE_DRIVER, self.bridge_plugin, self.project, 'concurrent_messages')
        self.assertEqual(meta['infoCalls'], 1)
        starts = [e for e in events if e['event'] == 'SessionStart']
        self.assertEqual(len(starts), 1, events)

    def test_bridge_plugin_end_during_open_does_not_resurrect_session(self):
        meta, events = self._run(BRIDGE_DRIVER, self.bridge_plugin, self.project, 'end_during_open')
        self.assertEqual(meta['infoCalls'], 1)
        self.assertEqual(events, [], f'ended session must not emit SessionStart/Stop after open finishes: {events}')


if __name__ == '__main__':
    unittest.main()
