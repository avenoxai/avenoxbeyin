"""OpenCode harness contract: the generated plugin in a real node process, through the 1.x and the 2.x plugin API.

What OpenCode shares with the other clients (same context, receipts, uninstall) is in v3_client_hooks_test.py."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (ScratchDirectory, isolated_env, patient_install, run_installer,
                                warm_installed_runtime)

NODE = shutil.which('node')
HOOK_READ_LIMIT = 1_000_000  # beyin_v3_hook.py reads at most this many characters of stdin
OPENING = 'OpenCode köprüsü kuruldu'  # Last-Session text, delivered only by SessionStart

# Drives the generated plugin the way OpenCode does: import, call the factory with a
# client, then invoke hooks with OpenCode's (input, output) shapes. Prints one JSON line.
DRIVER = r"""
import { pathToFileURL } from "node:url"
const [plugin, parents, directory] = process.argv.slice(1)
const parentOf = JSON.parse(parents)
const client = { session: { get: async ({ path }) => ({ data: { id: path.id, parentID: parentOf[path.id], directory } }) } }
const mod = await import(pathToFileURL(plugin).href)
const hooks = await mod.BeyinV3({ client, directory })
const system = async (sessionID) => {
  const output = { system: ["base"] }
  await hooks["experimental.chat.system.transform"]?.({ sessionID, model: {} }, output)
  return output.system.slice(1)
}
const say = (sessionID, text) => hooks["chat.message"]?.({ sessionID }, {
  message: {}, parts: [{ type: "text", text }, { type: "text", text: "IGNORED", synthetic: true }],
})
const result = { keys: Object.keys(hooks).sort() }
if (result.keys.length) {
  await say("oc-1", "merhaba")
  result.first = await system("oc-1")
  await say("oc-1", "klima kargo DHL")
  result.second = await system("oc-1")
  await hooks["tool.execute.after"]({ tool: "edit", sessionID: "oc-1", callID: "c1", args: {} }, { title: "", output: "", metadata: {} })
  await hooks["tool.execute.after"]({ tool: "read", sessionID: "oc-1", callID: "c2", args: {} }, { title: "", output: "", metadata: {} })
  await hooks["experimental.session.compacting"]({ sessionID: "oc-1" }, { context: [] })
  await hooks.event({ event: { type: "session.idle", properties: { sessionID: "oc-1" } } })
  await say("sub-1", "alt ajan")
  result.child = await system("sub-1")
  await hooks.event({ event: { type: "session.idle", properties: { sessionID: "sub-1" } } })
  await hooks.event({ event: { type: "session.deleted", properties: { info: { id: "oc-1" } } } })
  result.afterDelete = await system("oc-1")
}
console.log(JSON.stringify(result))
"""

# Drives the same module the way OpenCode 2.x does: read the default definition, call
# setup(ctx) with hook registries and a controllable event stream, then use the cleanup.
DRIVER_V2 = r"""
import { pathToFileURL } from "node:url"
const [plugin, parents, directory] = process.argv.slice(1)
const parentOf = JSON.parse(parents)
const hooks = {}
const register = (domain) => async (name, callback) => {
  hooks[`${domain}.${name}`] = callback
  return { dispose: async () => {} }
}
const pending = []
let notify = null
let idle = null
let aborted = false
function subscribe({ signal } = {}) {
  signal?.addEventListener("abort", () => { aborted = true; notify?.() })
  return (async function* () {
    while (!aborted) {
      if (pending.length) { yield pending.shift(); continue }
      idle?.()
      await new Promise((resolve) => { notify = resolve })
      notify = null
    }
    idle?.()
  })()
}
// Resolves once the plugin has fully handled the event and asked for the next one.
const emit = (type, sessionID) => new Promise((resolve) => {
  idle = resolve
  pending.push({ id: `evt-${pending.length}`, type, data: { sessionID } })
  notify?.()
})
// OpenCode 2.0.18 and 2.2.6 keep the folder under location, on the session and on ctx;
// neither has a top-level directory, and the service runs in its own directory.
const ctx = {
  session: { hook: register("session"),
    get: async ({ sessionID }) => ({ id: sessionID, projectID: "global", parentID: parentOf[sessionID], location: { directory } }) },
  tool: { hook: register("tool") },
  event: { subscribe },
  location: { directory, workspaceID: undefined, project: { id: "global", directory } },
}
const mod = await import(pathToFileURL(plugin).href)
const definition = mod.default
const result = {
  id: definition?.id,
  setup: typeof definition?.setup,
  serverIsNamedExport: definition?.server === mod.BeyinV3 && typeof mod.BeyinV3 === "function",
  tui: definition && "tui" in definition,
}
const cleanup = await definition.setup(ctx)
result.cleanup = typeof cleanup
result.keys = Object.keys(hooks).sort()
if (result.keys.length) {
  const prompt = (sessionID, text) => hooks["session.prompt"]({ sessionID, messageID: "msg", prompt: { text, files: [] }, delivery: "steer" })
  const system = async (sessionID) => {
    const event = { sessionID, agent: "build", model: {}, system: [{ type: "text", text: "base" }], messages: [], options: {}, tools: {} }
    await hooks["session.context"](event)
    return event.system.slice(1)
  }
  const tool = (tool, status) => hooks["tool.execute.after"]({ tool, sessionID: "oc-1", agent: "build", messageID: "msg", id: tool, input: {}, status })
  await prompt("oc-1", "merhaba")
  result.first = await system("oc-1")
  await prompt("oc-1", "klima kargo DHL")
  result.second = await system("oc-1")
  await tool("edit", "completed")
  await tool("write", "error")
  await tool("read", "completed")
  await hooks["session.compaction"]({ sessionID: "oc-1", agent: "build", model: {}, system: [], messages: [], options: {}, tools: {} })
  await emit("session.execution.started", "oc-1")
  await emit("session.execution.succeeded", "oc-1")
  await emit("session.idle", "oc-1")
  await emit("session.execution.succeeded", "oc-1")
  await prompt("sub-1", "alt ajan")
  result.child = await system("sub-1")
  await emit("session.execution.succeeded", "sub-1")
  await emit("session.deleted", "sub-1")
  await emit("session.deleted", "oc-1")
  result.afterDelete = await system("oc-1")
  await emit("session.deleted", "oc-1")
  await prompt("oc-2", "ikinci oturum")
  await prompt("oc-3", "ucuncu oturum")
  // Service stop while a delete is still being reported: one SessionEnd each, never two.
  const deleting = emit("session.deleted", "oc-2")
  await new Promise((resolve) => setImmediate(resolve))
  await cleanup()
  await cleanup()
  await deleting
  result.afterCleanup = [...await system("oc-2"), ...await system("oc-3")]
}
console.log(JSON.stringify(result))
process.exit(0)
"""

# One session through either API. execFile is wrapped before the plugin is imported: every payload
# the plugin hands the hook is recorded, and the first `fail` calls get a 1 ms timeout, which is
# how a slow first hook looks to the plugin.
OPENING_DRIVER = r"""
import { createRequire, syncBuiltinESMExports } from "node:module"
import { readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
const [plugin, promptFile, directory, api, fail] = process.argv.slice(1)
const prompts = JSON.parse(readFileSync(promptFile, "utf8"))
const childProcess = createRequire(import.meta.url)("node:child_process")
const realExecFile = childProcess.execFile
const calls = []
let failures = Number(fail)
childProcess.execFile = (file, args, options, callback) => {
  const failed = failures > 0
  if (failed) failures -= 1
  const child = realExecFile(file, args, failed ? { ...options, timeout: 1 } : options, callback)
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
    await hooks["chat.message"]({ sessionID: sid }, { message: {}, parts: [{ type: "text", text }] })
    const output = { system: [] }
    await hooks["experimental.chat.system.transform"]({ sessionID: sid, model: {} }, output)
    turns.push(output.system)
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
    await hooks["session.prompt"]({ sessionID: sid, messageID: "msg", prompt: { text, files: [] } })
    const event = { sessionID: sid, system: [] }
    await hooks["session.context"](event)
    turns.push(event.system.map((part) => part.text))
  }
}
console.log(JSON.stringify({ turns, calls }))
process.exit(0)
"""


@unittest.skipUnless(NODE, 'node is required to execute the OpenCode plugin')
class OpenCodeCase(unittest.TestCase):
    def setUp(self):
        temporary = ScratchDirectory(prefix='beyin-opencode-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault, self.state = self.root / 'Beyin Ölçüm & Vault', self.root / 'state'
        for name, text in (('🔮 850-Companion/Last-Session.md', f'# Son oturum\n\n{OPENING}; makbuz bekleniyor.\n'),
                           ('notes/klima.md', 'Klima kargo DHL yasak listesinde.\n')):
            (self.vault / name).parent.mkdir(parents=True)
            (self.vault / name).write_text(text, encoding='utf-8')
        self.elsewhere = self.root / 'elsewhere'
        self.elsewhere.mkdir()
        self.env = isolated_env(self.root / 'home')
        installed = run_installer(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        patient_install(self.vault)
        warm_installed_runtime(self.vault)
        # Like a real vault: sources indexed before the first client turn.
        synced = beyin_here(self.vault, self.env, 'sync')
        self.assertEqual(synced.returncode, 0, synced.stderr)

    def drive(self, driver, argument, *more, **env):
        # The service runs somewhere else; only the session carries the project directory.
        done = subprocess.run([NODE, '--input-type=module', '-e', driver,
                               str(self.vault / '.opencode/plugins/beyin-v3.js'), str(argument), str(self.vault),
                               *map(str, more)],
                              capture_output=True, text=True, encoding='utf-8', cwd=self.elsewhere,
                              env=dict(self.env, **env))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])


class OpenCodeHarnessTest(OpenCodeCase):
    PARENTS = json.dumps({'sub-1': 'oc-1'})

    def assert_lifecycle(self, result, *more_events):
        """The answers of one session and the metadata that its hooks left behind."""
        self.assertEqual(len(result['first']), 1, 'First turn injects only the SessionStart context')
        self.assertEqual(result['second'][0], result['first'][0], 'SessionStart context stays for the whole session')
        # OpenCode 1.x takes strings, 2.x takes text parts.
        first, later = (part if isinstance(part, str) else part['text'] for part in result['second'])
        self.assertIn('Receipt session=', first)
        self.assertIn(OPENING, first)
        self.assertIn('notes/klima.md', later)
        self.assertEqual(result['child'], [], 'Sub-agent sessions get no memory context')
        self.assertEqual(result['afterDelete'], [], 'Deleted sessions are forgotten')
        drained = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py', [
            '--vault', self.vault, '--state', self.state, '--harness', 'opencode', '--drain-queue'],
            self.vault, self.env)
        self.assertEqual(drained.returncode, 0, drained.stderr)
        done = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]
        # One event per mapped hook; read tools, failed tools and the sub-agent session queue nothing.
        self.assertEqual(sorted(e['event'] for e in done), sorted(
            ['SessionStart', 'UserPromptSubmit', 'PostToolUse', 'PreCompact', 'Stop', 'SessionEnd', *more_events]))
        self.assertEqual({e['harness'] for e in done}, {'opencode'})
        project = ''.join(c for c in self.vault.name if c.isalnum() or c in ' ._-')
        self.assertEqual({e['project'] for e in done}, {project},
                         'The session directory names the project, not the service directory')
        for event in done:
            self.assertNotIn('prompt', event, 'Hook metadata must never persist transcript text')

    def test_plugin_maps_opencode_lifecycle_to_adapter_events(self):
        result = self.drive(DRIVER, self.PARENTS)
        self.assertEqual(result['keys'], ['chat.message', 'event', 'experimental.chat.system.transform',
                                          'experimental.session.compacting', 'tool.execute.after'])
        self.assert_lifecycle(result)

    def test_plugin_maps_opencode_2_lifecycle_to_adapter_events(self):
        result = self.drive(DRIVER_V2, self.PARENTS)
        self.assertEqual(result['id'], 'beyin-v3')
        self.assertEqual(result['setup'], 'function')
        self.assertTrue(result['serverIsNamedExport'], 'OpenCode 1.x loads default.server, which must be the same factory')
        self.assertFalse(result['tui'], 'OpenCode 1.x rejects a definition with both server and tui')
        self.assertEqual(result['cleanup'], 'function')
        self.assertEqual(result['keys'], ['session.compaction', 'session.context', 'session.prompt', 'tool.execute.after'])
        self.assertEqual(set(result['first'][0]), {'type', 'text'}, 'OpenCode 2.x system entries are text parts')
        self.assertEqual(result['first'][0]['type'], 'text')
        self.assertEqual(result['afterCleanup'], [], 'Cleanup forgets every session')
        # One Stop per prompted turn, one SessionEnd per session.
        self.assert_lifecycle(result, 'SessionStart', 'SessionEnd', 'SessionStart', 'SessionEnd')

    def test_plugin_fails_open(self):
        for driver in (DRIVER, DRIVER_V2):
            result = self.drive(driver, '{}', BEYIN_PYTHON=str(self.root / 'missing-python'))
            self.assertEqual((result['first'], result['second']), ([], []),
                             'A missing interpreter degrades to no context, never an error')
        runtime = self.vault / '.beyin-runtime.json'
        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}'):
            runtime.write_text(broken, encoding='utf-8')
            for driver in (DRIVER, DRIVER_V2):
                self.assertEqual(self.drive(driver, '{}')['keys'], [], broken)
        runtime.unlink()
        self.assertEqual(self.drive(DRIVER, '{}')['keys'], [], 'An uninstalled vault registers no hooks')
        self.assertEqual(self.drive(DRIVER_V2, '{}')['cleanup'], 'undefined')


class OpenCodeSessionOpeningTest(OpenCodeCase):
    """One oversized or failed first turn must not cost the whole session its opening."""

    def talk(self, api, prompts, fail=0):
        prompt_file = self.root / 'prompts.json'
        prompt_file.write_text(json.dumps(prompts), encoding='utf-8')
        return self.drive(OPENING_DRIVER, prompt_file, api, fail)

    def assert_opening(self, turns):
        for index, turn in enumerate(turns):
            self.assertTrue(any(OPENING in text for text in turn), f'turn {index + 1} lost the opening')
        self.assertTrue(any('notes/klima.md' in text for text in turns[-2]),
                        'later turns still retrieve for their own prompt')

    def test_oversized_first_prompt_keeps_the_opening(self):
        # A pasted log of ordinary text, and one dense in control characters that JSON escapes six-fold.
        for api in ('v1', 'v2'):
            for first in ('merhaba ' + 'x' * 1_000_000, 'log ' + '\x01' * 300_000):
                with self.subTest(api=api, size=len(first)):
                    result = self.talk(api, [first, 'klima kargo DHL', 'baska bir soru'])
                    self.assert_opening(result['turns'])
                    for call in result['calls']:
                        self.assertLess(call['size'], HOOK_READ_LIMIT, 'every payload must fit the hook read limit')
                    self.assertFalse((self.state / 'hook-error.json').exists(), 'no payload was cut at the read limit')

    def test_opt_out_past_the_clip_still_reaches_the_hook(self):
        first = 'merhaba ' + 'x' * 1_000_000 + ' [KAYDETME]'
        start, = [call for call in self.talk('v1', [first])['calls'] if call['event'] == 'SessionStart']
        self.assertLess(start['length'], len(first), 'the prompt is clipped')
        self.assertLess(start['size'], HOOK_READ_LIMIT)
        self.assertIn('[kaydetme]', start['tail'].casefold(), 'an opt-out tag after the cut still holds')
        self.assertTrue(start['head'].startswith('merhaba '), 'the clipped prompt keeps its head')

    def test_failed_first_session_start_is_retried_without_the_prompt(self):
        for api in ('v1', 'v2'):
            with self.subTest(api=api):
                result = self.talk(api, ['merhaba', 'klima kargo DHL', 'baska bir soru'], fail=1)
                self.assertEqual([(call['event'], call['prompt']) for call in result['calls']],
                                 [('SessionStart', 'merhaba'), ('SessionStart', None),
                                  ('UserPromptSubmit', 'klima kargo DHL'), ('UserPromptSubmit', 'baska bir soru')],
                                 'a failed opening is asked again once, without the prompt, before the turn')
                self.assertEqual(result['turns'][0], [], 'the failed turn degrades to no context')
                self.assert_opening(result['turns'][1:])

    def test_a_hook_that_keeps_failing_is_not_asked_forever(self):
        result = self.talk('v1', ['bir', 'iki', 'uc', 'dort', 'bes'], fail=100)
        events = [call['event'] for call in result['calls']]
        self.assertLessEqual(events.count('SessionStart'), 3, 'SessionStart retries are bounded')
        self.assertEqual(events[-2:], ['UserPromptSubmit'] * 2, 'after the last try only the turn is asked')
        self.assertEqual(result['turns'], [[]] * 5, 'a failing hook never breaks the turn')


if __name__ == '__main__':
    unittest.main()
