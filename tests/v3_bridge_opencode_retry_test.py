"""Global OpenCode bridge retries a failed SessionStart up to START_TRIES without retrying valid empty answers."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from v3_package_helpers import ScratchDirectory

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge

NODE = shutil.which('node')

DRIVER = r"""
import { createRequire, syncBuiltinESMExports } from "node:module"
import { pathToFileURL } from "node:url"
const [plugin, directory, api, failCount, mode] = process.argv.slice(1)
const childProcess = createRequire(import.meta.url)("node:child_process")
const calls = []
let remaining = Number(failCount)
childProcess.execFile = (_file, _args, _options, callback) => {
  const fake = {
    on() {},
    stdin: {
      on() {},
      end(data) {
        const payload = JSON.parse(String(data))
        calls.push(payload.hook_event_name)
        if (mode === "empty") {
          callback(null, "{}")
        } else if (remaining > 0) {
          remaining -= 1
          if (mode === "invalid-json") callback(null, "not json")
          else callback(new Error("timeout"), "")
        } else {
          callback(null, JSON.stringify({ hookSpecificOutput: { additionalContext: "Beyin bridge active." } }))
        }
      },
    },
  }
  return fake
}
syncBuiltinESMExports()
const mod = await import(pathToFileURL(plugin).href)
const turns = []
const sid = "oc-bridge-retry"
const prompts = ["bir", "iki", "uc", "dort", "bes"]
if (api === "v1") {
  const client = { session: { get: async ({ path }) => ({ data: { id: path.id, directory } }) } }
  const hooks = await mod.BeyinV3({ client, directory })
  for (const text of prompts) {
    await hooks["chat.message"]({ sessionID: sid }, { message: {}, parts: [{ type: "text", text }] })
    const out = { system: [] }
    await hooks["experimental.chat.system.transform"]({ sessionID: sid, model: {} }, out)
    turns.push(out.system)
  }
} else {
  const hooks = {}
  const register = (domain) => async (name, cb) => { hooks[`${domain}.${name}`] = cb }
  const ctx = {
    session: { hook: register("session"), get: async ({ sessionID }) => ({ id: sessionID, location: { directory } }) },
    tool: { hook: register("tool") },
    event: { subscribe: () => (async function* () {})() },
    location: { directory },
  }
  await mod.default.setup(ctx)
  for (const text of prompts) {
    await hooks["session.prompt"]({ sessionID: sid, messageID: "m", prompt: { text, files: [] } })
    const event = { sessionID: sid, system: [] }
    await hooks["session.context"](event)
    turns.push(event.system.map((part) => part.text))
  }
}
console.log(JSON.stringify({ calls, turns }))
process.exit(0)
"""


@unittest.skipUnless(NODE, 'node is required to execute the OpenCode bridge plugin')
class OpenCodeBridgeRetryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))).resolve()
        self.home = self.root / 'home'
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.proj = self.root / 'proj'
        for folder in (self.home, self.vault, self.state, self.proj):
            folder.mkdir(parents=True)
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.proj], home=self.home)
        self.plugin = bridge.global_opencode_plugin_path(home=self.home)

    def drive(self, api, fail_count, mode='error'):
        done = subprocess.run(
            [NODE, '--input-type=module', '-e', DRIVER, str(self.plugin), str(self.proj), api, str(fail_count), mode],
            capture_output=True, text=True, encoding='utf-8', cwd=self.root, timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_failed_session_start_retries_on_next_turn_and_delivers_opening(self):
        for api in ('v1', 'v2'):
            for mode in ('error', 'invalid-json'):
                with self.subTest(api=api, mode=mode):
                    result = self.drive(api, 1, mode=mode)
                    self.assertEqual(result['calls'], ['SessionStart', 'SessionStart'])
                    self.assertEqual(result['turns'][0], [])
                    for turn in result['turns'][1:]:
                        self.assertEqual(turn, ['Beyin bridge active.'])

    def test_persistent_failure_stops_after_start_tries(self):
        result = self.drive('v1', 100, mode='error')
        self.assertEqual(result['calls'], ['SessionStart', 'SessionStart', 'SessionStart'])
        self.assertEqual(result['turns'], [[]] * 5)

    def test_negative_control_valid_empty_answer_does_not_retry(self):
        result = self.drive('v1', 0, mode='empty')
        self.assertEqual(result['calls'], ['SessionStart'])
        self.assertEqual(result['turns'], [[]] * 5)


if __name__ == '__main__':
    unittest.main()
