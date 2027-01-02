"""OpenCode session opening: one oversized or failed first turn must not cost the whole session its opening."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, patient_install

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')
HOOK_READ_LIMIT = 1_000_000  # beyin_v3_hook.py reads at most this many characters of stdin
OPENING = 'OpenCode köprüsü kuruldu'  # Last-Session text, delivered only by SessionStart

# Drives the generated plugin through the 1.x or 2.x API. execFile is wrapped before the plugin
# is imported: every payload the plugin hands the hook is recorded, and the first `fail` calls
# get a 1 ms timeout, which is how a slow first hook looks to the plugin.
DRIVER = r"""
import { createRequire, syncBuiltinESMExports } from "node:module"
import { readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
const [plugin, directory, api, fail, promptFile] = process.argv.slice(1)
const prompts = JSON.parse(readFileSync(promptFile, "utf8"))
const childProcess = createRequire(import.meta.url)("node:child_process")
const realExecFile = childProcess.execFile
const calls = []
let failures = Number(fail)
childProcess.execFile = (file, args, options, callback) => {
  const failed = failures > 0
  if (failed) failures -= 1
  // The plugin's own few seconds would measure a busy runner here, not the opening.
  const child = realExecFile(file, args, { ...options, timeout: failed ? 1 : 120000 }, callback)
  const end = child.stdin.end.bind(child.stdin)
  child.stdin.end = (data) => {
    const payload = JSON.parse(String(data))
    const prompt = typeof payload.prompt === "string" ? payload.prompt : null
    // Only the ends of a prompt: a full one would not fit the stdout pipe before exit.
    calls.push({ event: payload.hook_event_name, size: String(data).length, failed, length: prompt?.length ?? null,
      prompt: prompt !== null && prompt.length <= 200 ? prompt : null, head: prompt?.slice(0, 20), tail: prompt?.slice(-40) })
    return end(data)
  }
  return child
}
syncBuiltinESMExports()
const mod = await import(pathToFileURL(plugin).href)
const turns = []
const sid = "oc-opening"
if (api === "v1") {
  const client = { session: { get: async ({ path }) => ({ data: { id: path.id, directory } }) } }
  const hooks = await mod.BeyinV3({ client, directory })
  for (const text of prompts) {
    const message = { info: { id: `m-${turns.length}`, sessionID: sid, role: "user" }, parts: [] }
    await hooks["chat.message"]({ sessionID: sid }, { message: message.info, parts: [{ type: "text", text }] })
    const output = { system: [] }
    await hooks["experimental.chat.system.transform"]({ sessionID: sid, model: {} }, output)
    await hooks["experimental.chat.messages.transform"]({}, { messages: [message] })
    turns.push([...output.system, ...message.parts.map((part) => part.text)])
  }
} else {
  const hooks = {}
  const register = (domain) => async (name, callback) => { hooks[`${domain}.${name}`] = callback }
  const ctx = {
    session: { hook: register("session"), get: async ({ sessionID }) => ({ id: sessionID, location: { directory } }) },
    tool: { hook: register("tool") },
    event: { subscribe: () => (async function* () {})() },
    location: { directory },
  }
  await mod.default.setup(ctx)
  for (const text of prompts) {
    const id = `m-${turns.length}`
    await hooks["session.prompt"]({ sessionID: sid, messageID: id, prompt: { text, files: [] } })
    const event = { sessionID: sid, system: [], messages: [{ id, role: "user", content: [] }] }
    await hooks["session.context"](event)
    turns.push([...event.system, ...event.messages[0].content].map((part) => part.text))
  }
}
console.log(JSON.stringify({ turns, calls }))
process.exit(0)
"""


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(NODE, 'node is required to execute the OpenCode plugin')
class OpenCodeSessionOpeningTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='beyin-opencode-opening-')
        self.addCleanup(self.temp.cleanup)
        home = Path(self.temp.name) / 'home'
        home.mkdir()
        environment = patch.dict(os.environ, inherited_env(HOME=str(home), USERPROFILE=str(home),
                                              BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.vault = Path(self.temp.name) / 'vault'
        self.state = Path(self.temp.name) / 'state'
        (self.vault / '🔮 850-Companion').mkdir(parents=True)
        (self.vault / '🔮 850-Companion/Last-Session.md').write_text(
            f'# Son oturum\n\n{OPENING}; makbuz bekleniyor.\n', encoding='utf-8')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/klima.md').write_text('Klima kargo DHL yasak listesinde.\n', encoding='utf-8')
        load(ROOT / 'scripts/install_v3.py', 'test_opencode_opening_install').install(self.vault, self.state)
        patient_install(self.vault)
        self.plugin = self.vault / '.opencode/plugins/beyin-v3.js'
        sync = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'sync'], capture_output=True, text=True,
                              encoding='utf-8', cwd=self.vault)
        self.assertEqual(sync.returncode, 0, sync.stderr)

    def drive(self, api, prompts, fail=0):
        prompt_file = Path(self.temp.name) / 'prompts.json'
        prompt_file.write_text(json.dumps(prompts), encoding='utf-8')
        result = subprocess.run([NODE, '--input-type=module', '-e', DRIVER, str(self.plugin), str(self.vault), api,
                                 str(fail), str(prompt_file)],
                                capture_output=True, text=True, encoding='utf-8', cwd=self.temp.name, timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def assert_opening(self, turns, message):
        for index, turn in enumerate(turns):
            self.assertTrue(any(OPENING in text for text in turn), f'{message}: turn {index + 1} lost the opening')

    def test_oversized_first_prompt_keeps_the_opening(self):
        # A pasted log of ordinary text, and one dense in control characters that JSON escapes six-fold.
        for api in ('v1', 'v2'):
            for first in ('merhaba ' + 'x' * 1_000_000, 'log ' + '\x01' * 300_000):
                with self.subTest(api=api, size=len(first)):
                    result = self.drive(api, [first, 'klima kargo DHL', 'baska bir soru'])
                    self.assert_opening(result['turns'], 'oversized first prompt')
                    for call in result['calls']:
                        self.assertLess(call['size'], HOOK_READ_LIMIT, 'every payload must fit the hook read limit')
                    self.assertTrue(any('notes/klima.md' in text for text in result['turns'][1]),
                                    'later turns still retrieve for their own prompt')
                    self.assertFalse((self.state / 'hook-error.json').exists(), 'no payload was cut at the read limit')

    def test_opt_out_past_the_clip_still_reaches_the_hook(self):
        first = 'merhaba ' + 'x' * 1_000_000 + ' [KAYDETME]'
        result = self.drive('v1', [first])
        start = [call for call in result['calls'] if call['event'] == 'SessionStart']
        self.assertEqual(len(start), 1)
        self.assertLess(start[0]['length'], len(first), 'the prompt is clipped')
        self.assertLess(start[0]['size'], HOOK_READ_LIMIT)
        self.assertIn('[kaydetme]', start[0]['tail'].casefold(), 'an opt-out tag after the cut still holds')
        self.assertTrue(start[0]['head'].startswith('merhaba '), 'the clipped prompt keeps its head')

    def test_failed_first_session_start_is_retried_without_the_prompt(self):
        for api in ('v1', 'v2'):
            with self.subTest(api=api):
                result = self.drive(api, ['merhaba', 'klima kargo DHL', 'baska bir soru'], fail=1)
                events = [(call['event'], call['prompt']) for call in result['calls']]
                self.assertEqual(events, [('SessionStart', 'merhaba'), ('SessionStart', None),
                                          ('UserPromptSubmit', 'klima kargo DHL'), ('UserPromptSubmit', 'baska bir soru')],
                                 'a failed opening is asked again once, without the prompt, before the turn')
                self.assertEqual(result['turns'][0], [], 'the failed turn degrades to no context')
                self.assert_opening(result['turns'][1:], 'after one failed SessionStart')
                self.assertTrue(any('notes/klima.md' in text for text in result['turns'][1]))

    def test_a_hook_that_keeps_failing_is_not_asked_forever(self):
        result = self.drive('v1', ['bir', 'iki', 'uc', 'dort', 'bes'], fail=100)
        events = [call['event'] for call in result['calls']]
        self.assertLessEqual(events.count('SessionStart'), 3, 'SessionStart retries are bounded')
        self.assertEqual(events[-1], 'UserPromptSubmit')
        self.assertEqual(events[-2], 'UserPromptSubmit', 'after the last try only the turn is asked')
        self.assertEqual(result['turns'], [[]] * 5, 'a failing hook never breaks the turn')


if __name__ == '__main__':
    unittest.main()
