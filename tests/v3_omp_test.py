"""OMP harness contract: same adapter, same context, real hook handler shapes."""
import hashlib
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

from v3_package_helpers import inherited_env, patient_install, without_hook_client, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which('bun')

# Drives the generated hook the way OMP does: import the TS module, register its
# pi.on handlers, then invoke them with OMP's (event, ctx) shapes. Prints one JSON line.
DRIVER = """
import { pathToFileURL } from "node:url"
const handlers = {}
const pi = { on: (name, fn) => { handlers[name] = fn } }
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default(pi)
const result = { keys: Object.keys(handlers).sort() }
if (result.keys.length) {
  const ctx = { cwd: process.env.OMP_CWD,
    sessionManager: { getSessionId: () => "omp-1", getEntries: () => [{ type: "message" }] } }
  await handlers.session_start({}, ctx)
  const first = await handlers.before_agent_start({ prompt: "merhaba" }, ctx)
  result.first = first?.message?.content ?? null
  const second = await handlers.before_agent_start({ prompt: "klima kargo DHL" }, ctx)
  result.second = second?.message?.content ?? null
  await handlers.tool_result({ toolName: "edit" }, ctx)
  await handlers.tool_result({ toolName: "edit", isError: true, details: { diff: "" } }, ctx)
  await handlers.tool_result({ toolName: "write", isError: true }, ctx)
  await handlers.tool_result({ toolName: "edit", isError: true, details: { editedPaths: ["/v/a.md"] } }, ctx)
  await handlers.tool_result({ toolName: "read" }, ctx)
  await handlers.session_before_compact({}, ctx)
  await handlers.session_stop({}, ctx)
  const outside = { cwd: process.env.OMP_OUTSIDE, sessionManager: { getSessionId: () => "omp-2" } }
  const out = await handlers.before_agent_start({ prompt: "x" }, outside)
  result.outside = out?.message?.content ?? null
  // OMP task sub-agents reuse the parent's hooks; the executor records session_init first.
  const sub = { cwd: process.env.OMP_CWD,
    sessionManager: { getSessionId: () => "omp-sub", getEntries: () => [{ type: "session_init", task: "t" }] } }
  await handlers.session_start({}, sub)
  const subPrompt = await handlers.before_agent_start({ prompt: "klima kargo DHL" }, sub)
  result.subagent = subPrompt?.message?.content ?? null
  await handlers.tool_result({ toolName: "edit" }, sub)
  await handlers.session_stop({}, sub)
  await handlers.session_shutdown({}, sub)
  await handlers.session_shutdown({}, ctx)
}
console.log(JSON.stringify(result))
"""


SHUTDOWN_DRIVER = """
import { pathToFileURL } from "node:url"
const handlers = {}
const pi = { on: (name, fn) => { handlers[name] = fn } }
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default(pi)
const calls = { top: 0, sub: 0, workerSuppressed: process.env.BEYIN_V3_NO_SPAWN }
const make = (id, key, entries) => ({ cwd: process.env.OMP_CWD,
  sessionManager: { getSessionId: () => id, getEntries: () => { calls[key] += 1; return entries } } })
const top = make("omp-top", "top", [{ type: "message" }])
const sub = make("omp-sub", "sub", [{ type: "session_init", task: "t" }])
for (const ctx of [top, sub]) {
  await handlers.session_stop({}, ctx)
  await handlers.session_shutdown({}, ctx)
  await handlers.session_stop({}, ctx)
}
console.log(JSON.stringify(calls))
"""

MULTI_SESSION_DRIVER = """
import { pathToFileURL } from "node:url"
const handlers = {}
const pi = { on: (name, fn) => { handlers[name] = fn } }
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default(pi)
const mk = (id, entries = [{ type: "message" }]) => ({
  cwd: process.env.OMP_CWD,
  sessionManager: { getSessionId: () => id, getEntries: () => entries },
})
const s1 = mk("omp-s1")
await handlers.session_start({}, s1)
const s1First = (await handlers.before_agent_start({ prompt: "merhaba" }, s1))?.message?.content ?? null
const s1Second = (await handlers.before_agent_start({ prompt: "klima kargo DHL" }, s1))?.message?.content ?? null
await handlers.session_shutdown({}, s1)

const s2 = mk("omp-s2")
await handlers.session_start({}, s2)
const sub = mk("omp-sub", [{ type: "session_init", task: "t" }])
await handlers.session_start({}, sub)
const s2First = (await handlers.before_agent_start({ prompt: "merhaba" }, s2))?.message?.content ?? null
const s2Second = (await handlers.before_agent_start({ prompt: "klima kargo DHL" }, s2))?.message?.content ?? null
await handlers.session_shutdown({}, s2)

const s3 = mk("omp-s3")
await handlers.session_start({}, s3)
await handlers.session_shutdown({}, s3)
const s3AfterShutdown = (await handlers.before_agent_start({ prompt: "merhaba" }, s3))?.message?.content ?? null

console.log(JSON.stringify({ s1First, s1Second, s2First, s2Second, s3AfterShutdown }))
"""

SESSION_SWITCH_DRIVER = """
import { pathToFileURL } from "node:url"
const handlers = {}
const pi = { on: (name, fn) => { handlers[name] = fn } }
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default(pi)
const mk = (id, cwd = process.env.OMP_CWD, entries = [{ type: "message" }]) => ({
  cwd,
  sessionManager: { getSessionId: () => id, getEntries: () => entries },
})

const s1 = mk("omp-switch-s1")
await handlers.session_start({}, s1)
const s1First = (await handlers.before_agent_start({ prompt: "merhaba" }, s1))?.message?.content ?? null

// Cancelled switch: no session_switch is emitted for the candidate session.
const sCancel = mk("omp-switch-cancel")
const sCancelFirst = (await handlers.before_agent_start({ prompt: "merhaba" }, sCancel))?.message?.content ?? null

// Completed AgentSession.newSession(): emits session_switch with reason: "new".
const s2 = mk("omp-switch-s2")
await handlers.session_switch?.({ reason: "new", previousSessionFile: "s1.jsonl" }, s2)
const s2First = (await handlers.before_agent_start({ prompt: "merhaba" }, s2))?.message?.content ?? null
const s2Second = (await handlers.before_agent_start({ prompt: "klima kargo DHL" }, s2))?.message?.content ?? null

// Resume / fork switches do not trigger fresh SessionStart opening.
const sResume = mk("omp-switch-resume")
await handlers.session_switch?.({ reason: "resume" }, sResume)
const sResumeFirst = (await handlers.before_agent_start({ prompt: "merhaba" }, sResume))?.message?.content ?? null

const sFork = mk("omp-switch-fork")
await handlers.session_switch?.({ reason: "fork" }, sFork)
const sForkFirst = (await handlers.before_agent_start({ prompt: "merhaba" }, sFork))?.message?.content ?? null

// Outside vault and task sub-agent sessions remain inert on session_switch("new").
const outside = mk("omp-switch-out", process.env.OMP_OUTSIDE)
await handlers.session_switch?.({ reason: "new" }, outside)
const outsideFirst = (await handlers.before_agent_start({ prompt: "merhaba" }, outside))?.message?.content ?? null

const subagent = mk("omp-switch-sub", process.env.OMP_CWD, [{ type: "session_init", task: "t" }])
await handlers.session_switch?.({ reason: "new" }, subagent)
const subagentFirst = (await handlers.before_agent_start({ prompt: "merhaba" }, subagent))?.message?.content ?? null

console.log(JSON.stringify({
  s1First, sCancelFirst, s2First, s2Second, sResumeFirst, sForkFirst, outsideFirst, subagentFirst,
}))
"""

def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OMPHarnessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='beyin-omp-')
        self.addCleanup(self.temp.cleanup)
        home = Path(self.temp.name) / 'home'
        home.mkdir()
        environment = patch.dict(os.environ, inherited_env(HOME=str(home), USERPROFILE=str(home),
                                              BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.vault = Path(self.temp.name) / 'Beyin Ölçüm & Vault'
        self.state = Path(self.temp.name) / 'state'
        self.vault.mkdir()
        (self.vault / '🔮 850-Companion').mkdir()
        (self.vault / '🔮 850-Companion/Last-Session.md').write_text('# Son oturum\n\nOMP köprüsü kuruldu; makbuz bekleniyor.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Threads.md').write_text('# Threads\n\n## Active Threads\n- OMP köprüsü\n\n## Closed Threads\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Kurallar.md').write_text('# Kurallar\n- Kısa yaz.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Journal.md').write_text('# Journal\n\n## 2026-09-18\nİlk giriş.\n', encoding='utf-8')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/klima.md').write_text('Klima kargo DHL yasak listesinde.\n', encoding='utf-8')
        install = load(ROOT / 'scripts/install_v3.py', 'test_omp_install')
        install.install(self.vault, self.state)
        self.hook_file = self.vault / '.omp/hooks/pre/beyin-v3.ts'
        self.driver = Path(self.temp.name) / 'driver.ts'
        self.driver.write_text(DRIVER, encoding='utf-8')
        self.cli('sync')  # like a real vault: sources indexed before the first client turn

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], input=stdin,
                              capture_output=True, text=True, encoding='utf-8', cwd=self.vault)

    def hook(self, harness, payload, *extra):
        return subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', harness, *extra],
                              input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8')

    def drive(self, cwd=None):
        patient_install(self.vault)
        # Pass fixture isolation explicitly: inherited_env drops a flag whose value
        # matches the suite's original environment, even after setUp set it again.
        env = inherited_env(PLUGIN_PATH=str(self.hook_file), OMP_CWD=str(cwd or self.vault),
                   OMP_OUTSIDE=str(Path(self.temp.name) / 'elsewhere'), BEYIN_V3_NO_SPAWN='1')
        result = subprocess.run([BUN, 'run', str(self.driver)], env=env,
                                capture_output=True, text=True, encoding='utf-8', cwd=self.vault)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def done_events(self):
        drain = self.hook('omp', {}, '--drain-queue')
        self.assertEqual(drain.returncode, 0, drain.stderr)
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]

    def test_installer_plans_vault_local_hook(self):
        self.assertTrue(self.hook_file.is_file())
        text = self.hook_file.read_text(encoding='utf-8')
        self.assertIn('--harness", "omp"', text)
        self.assertIn(json.dumps(str(self.vault.resolve())), text, 'Vault is pinned at install time')
        self.assertIn(json.dumps(sys.executable), text, 'Interpreter is pinned like the hook commands')
        self.assertNotIn(str(self.state), text, 'State comes from .beyin-runtime.json, not the hook')
        installed = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertIn('.omp/hooks/pre/beyin-v3.ts', installed['files'], 'hook must roll back with the package')

    def test_uninstall_removes_hook(self):
        install = load(ROOT / 'scripts/install_v3.py', 'test_omp_uninstall')
        install.install(self.vault, self.state, uninstall=True)
        self.assertFalse(self.hook_file.exists())

    def test_omp_context_equals_claude_context_for_same_query(self):
        outputs = {}
        for harness in ('claude', 'omp'):
            result = self.hook(harness, {'hook_event_name': 'UserPromptSubmit', 'session_id': 'same', 'prompt': 'klima kargo'})
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs[harness] = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertEqual(without_hook_client(without_hook_clock(outputs['claude'])),
                         without_hook_client(without_hook_clock(outputs['omp'])), 'Harness selection must not change retrieval semantics')

    def test_receipt_and_doctor_accept_omp_harness(self):
        receipt = json.dumps({'event_id': 'omp-receipt-1', 'summary': 'OMP köprüsü doğrulandı.', 'refs': ['notes/klima.md']})
        result = self.cli('receipt', '--file', '-', '--harness', 'omp', stdin=receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'succeeded')
        source = self.vault / json.loads(result.stdout)['source']
        self.assertIn('"harness": "omp"', source.read_text(encoding='utf-8'))
        doctor = json.loads(self.cli('doctor').stdout)
        self.assertIn('omp', doctor['lifecycle'])
        context = self.cli('context', 'klima', '--harness', 'omp')
        self.assertEqual(context.returncode, 0, context.stderr)

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_maps_lifecycle_to_adapter_events(self):
        result = self.drive()
        self.assertEqual(result['keys'], ['before_agent_start', 'session_before_compact', 'session_clear', 'session_shutdown',
                                          'session_start', 'session_stop', 'session_switch', 'tool_result'])
        self.assertIn('Receipt session=', result['first'], 'First prompt injects the pinned SessionStart context')
        self.assertIn('OMP köprüsü kuruldu', result['first'])
        self.assertIn('notes/klima.md', result['second'], 'Later prompts inject turn context')
        self.assertEqual(result['outside'], None, 'Sessions outside the vault get no memory context')
        self.assertEqual(result['subagent'], None, 'Task sub-agents get no memory context')
        done = self.done_events()
        self.assertEqual({e['harness'] for e in done}, {'omp'})
        self.assertEqual(sorted(e['event'] for e in done),
                         sorted(['SessionStart', 'UserPromptSubmit', 'UserPromptSubmit', 'PostToolUse', 'PostToolUse',
                                 'PreCompact', 'Stop', 'SessionEnd']),
                         'One event per mapped hook; the first prompt is both SessionStart and a real turn, '
                         'a partly applied edit counts; read tools, failed edits, the outside session and sub-agents queue nothing')
        for event in done:
            self.assertNotIn('prompt', event, 'Hook metadata must never persist transcript text')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_clear_restores_the_opening_and_the_recall_once_in_the_same_session(self):
        (self.state / 'context-dedupe.json').write_text('{"schema":1,"enabled":true}', encoding='utf-8')
        self.driver.write_text("""
import { pathToFileURL } from "node:url"
const handlers = {}
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default({ on: (name, fn) => { handlers[name] = fn } })
const ctx = { cwd: process.env.OMP_CWD, agent: { kind: "main", id: "Main", name: "main", depth: 0 },
  sessionManager: { getSessionId: () => "omp-clear", getEntries: () => [] } }
const ask = async () => (await handlers.before_agent_start({
  type: "before_agent_start", reason: "prompt", prompt: "klima kargo DHL", systemPrompt: []
}, ctx))?.message?.content ?? ""
await handlers.session_start({ type: "session_start" }, ctx)
const first = await ask()
await handlers.session_clear?.({ type: "session_clear" }, ctx)
console.log(JSON.stringify([first, await ask(), await ask()]))
""", encoding='utf-8')
        first, cleared, repeat = self.drive()
        for marker in ('OMP köprüsü kuruldu', 'notes/klima.md'):
            self.assertIn(marker, first)
            self.assertEqual(cleared.count(marker), 1, marker)
            self.assertNotIn(marker, repeat)

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_matches_vault_through_path_alias(self):
        alias = Path(self.temp.name) / 'vault-link'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks are unavailable')
        result = self.drive(alias)
        self.assertIn('OMP köprüsü kuruldu', result['first'] or '',
                      'OMP reports cwd without resolving symlinks or /private; the hook must still match the vault')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_fails_open(self):
        runtime = self.vault / '.beyin-runtime.json'
        original = runtime.read_text(encoding='utf-8')
        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}'):
            runtime.write_text(broken, encoding='utf-8')
            self.assertEqual(self.drive()['keys'], [], broken)
        runtime.unlink()
        self.assertEqual(self.drive()['keys'], [], 'An uninstalled vault registers no hooks')
        runtime.write_text(original, encoding='utf-8')
        with patch.dict(os.environ, {'BEYIN_PYTHON': str(Path(self.temp.name) / 'missing-python')}):
            result = self.drive()
        self.assertEqual(result['first'], None, 'A missing interpreter degrades to no context, never an error')
        self.assertEqual(result['second'], None)

    def test_doctor_reports_stale_global_hook_copy(self):
        # The installer never updates or removes a global copy; a user-managed copy can fall
        # behind after an engine update. Doctor must report the digest mismatch informationally.
        global_dir = Path.home() / '.omp/agent/hooks/pre'
        global_dir.mkdir(parents=True, exist_ok=True)
        global_copy = global_dir / 'beyin-v3.ts'
        global_copy.write_text('// stale copy of an older adapter\n', encoding='utf-8')
        self.addCleanup(lambda: (global_copy.unlink(missing_ok=True), global_dir.rmdir()))
        doctor = json.loads(self.cli('doctor').stdout)
        self.assertTrue(doctor['omp_global_hook']['stale'])
        self.assertIn('not updated by install/rollback', doctor['omp_global_hook']['note'])

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_doctor_treats_global_symlink_as_absent(self):
        # A user-managed symlink to the vault hook is always fresh by construction: doctor
        # must not report it as a stale file, because its target follows engine updates.
        global_dir = Path.home() / '.omp/agent/hooks/pre'
        global_dir.mkdir(parents=True, exist_ok=True)
        global_link = global_dir / 'beyin-v3.ts'
        try:
            global_link.symlink_to(self.hook_file)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        self.addCleanup(lambda: (global_link.unlink(missing_ok=True), global_dir.rmdir()))
        doctor = json.loads(self.cli('doctor').stdout)
        self.assertNotIn('omp_global_hook', doctor)

    def test_plan_plugin_rejects_null_byte_and_control_chars(self):
        """OMP plan_plugin validates paths against null byte injection and control chars."""
        omp = load(ROOT / 'template/.claude/scripts/beyin_v3_omp.py', 'test_omp_planner')
        for bad_vault in ('/bad\x00/vault', '/bad\n/vault', '/bad\r/vault'):
            with self.assertRaises(ValueError):
                omp.plan_plugin(bad_vault, self.state)
        for bad_state in ('/bad\x00/state', '/bad\n/state', '/bad\r/state'):
            with self.assertRaises(ValueError):
                omp.plan_plugin(self.vault, bad_state)

    def test_plan_plugin_immune_to_injection_and_properly_escaped(self):
        """OMP plan_plugin safely escapes valid complex path characters into JSON."""
        omp = load(ROOT / 'template/.claude/scripts/beyin_v3_omp.py', 'test_omp_planner_escape')
        tricky_vault = self.vault / "quotes ' and spaces & unicode test"
        tricky_vault.mkdir(exist_ok=True)
        plan = omp.plan_plugin(tricky_vault, self.state)
        content = plan['.omp/hooks/pre/beyin-v3.ts'].decode('utf-8')
        self.assertIn(json.dumps(str(tricky_vault.resolve())), content)

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_session_shutdown_forgets_the_subagent_decision(self):
        # The per-session sub-agent decision is cached (getEntries copies the session); a shut
        # down session, top-level or sub-agent, leaves no entry behind in a long-lived process.
        self.driver.write_text(SHUTDOWN_DRIVER, encoding='utf-8')
        result = self.drive()
        self.assertEqual(result.get('workerSuppressed'), '1', 'the real child must retain fixture worker isolation')
        self.assertEqual(result['top'], 2, 'top-level session decided again after its shutdown')
        self.assertEqual(result['sub'], 2, 'sub-agent session decided again after its shutdown')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_second_session_in_same_process_receives_opening_context(self):
        self.driver.write_text(MULTI_SESSION_DRIVER, encoding='utf-8')
        result = self.drive()
        s1_key = hashlib.sha256(b'omp-s1').hexdigest()[:24]
        s2_key = hashlib.sha256(b'omp-s2').hexdigest()[:24]
        self.assertNotEqual(s1_key, s2_key)
        self.assertIn('OMP köprüsü kuruldu', result['s1First'] or '')
        self.assertIn('Receipt session=' + s1_key, result['s1First'] or '')
        self.assertIn('OMP köprüsü kuruldu', result['s2First'] or '')
        self.assertIn('Receipt session=' + s2_key, result['s2First'] or '')
        self.assertNotIn('OMP köprüsü kuruldu', result['s1Second'] or '')
        self.assertIn('notes/klima.md', result['s1Second'] or '')
        self.assertNotIn('OMP köprüsü kuruldu', result['s2Second'] or '')
        self.assertIn('notes/klima.md', result['s2Second'] or '')
        self.assertNotIn('OMP köprüsü kuruldu', result['s3AfterShutdown'] or '')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_session_switch_new_receives_opening_context_and_isolates_other_reasons(self):
        self.driver.write_text(SESSION_SWITCH_DRIVER, encoding='utf-8')
        result = self.drive()
        key = lambda raw: hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]
        s1_key, s2_key = key('omp-switch-s1'), key('omp-switch-s2')
        cancel_key, resume_key, fork_key = key('omp-switch-cancel'), key('omp-switch-resume'), key('omp-switch-fork')
        self.assertIn('OMP köprüsü kuruldu', result['s1First'] or '')
        self.assertIn('Receipt session=' + s1_key, result['s1First'] or '')
        self.assertIn('OMP köprüsü kuruldu', result['s2First'] or '')
        self.assertIn('Receipt session=' + s2_key, result['s2First'] or '')
        self.assertNotIn('OMP köprüsü kuruldu', result['s2Second'] or '')
        self.assertIn('notes/klima.md', result['s2Second'] or '')
        for name in ('sCancelFirst', 'sResumeFirst', 'sForkFirst'):
            self.assertNotIn('OMP köprüsü kuruldu', result[name] or '', name)
        self.assertIsNone(result['outsideFirst'])
        self.assertIsNone(result['subagentFirst'])
        done = self.done_events()
        self.assertEqual(
            sorted(e['session'] for e in done if e['event'] == 'SessionStart'),
            sorted([s1_key, s2_key]),
        )
        self.assertEqual(
            sorted(e['session'] for e in done if e['event'] == 'UserPromptSubmit'),
            sorted([s1_key, s2_key, s2_key, cancel_key, resume_key, fork_key]),
        )

    @unittest.skipUnless(shutil.which('node') or BUN, 'node or bun is required to execute canonical()')
    def test_canonical_preserves_case_on_posix_and_folds_on_win32(self):
        runtime = shutil.which('node') or BUN
        omp = load(ROOT / 'template/.claude/scripts/beyin_v3_omp.py', 'test_omp_canonical')
        source = omp.plan_plugin(self.vault, self.state)['.omp/hooks/pre/beyin-v3.ts'].decode('utf-8')
        start = source.index('function canonical(path) {')
        end = source.index('\n\nconst VAULT_KEY =', start)
        canonical_src = source[start:end]
        script = f"""
const realpathSync = Object.assign((p) => p, {{ native: (p) => p }});
const resolve = (p) => p;
{canonical_src}
const run = (platform, a, b) => {{
  Object.defineProperty(process, "platform", {{ value: platform, configurable: true }});
  return [canonical(a), canonical(b), canonical("/")];
}};
console.log(JSON.stringify({{
  linux: run("linux", "/home/user/Vault", "/home/user/vault"),
  darwin: run("darwin", "/Users/dev/Vault", "/Users/dev/vault"),
  win32: run("win32", "C:\\\\Users\\\\Dev\\\\Vault", "c:/users/dev/vault"),
}}));
"""
        proc = subprocess.run([runtime, '-e', script], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data['linux'], ['/home/user/Vault', '/home/user/vault', '/'])
        self.assertNotEqual(data['linux'][0], data['linux'][1])
        self.assertEqual(data['darwin'], ['/Users/dev/Vault', '/Users/dev/vault', '/'])
        self.assertNotEqual(data['darwin'][0], data['darwin'][1])
        self.assertEqual(data['win32'][0], 'c:/users/dev/vault')
        self.assertEqual(data['win32'][1], 'c:/users/dev/vault')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_forwards_ctx_cwd_when_host_process_runs_in_another_vault(self):
        other_vault = Path(self.temp.name) / 'other-vault'
        other_vault.mkdir()
        (other_vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state / 'other-state')}), encoding='utf-8'
        )
        env = inherited_env(
            PLUGIN_PATH=str(self.hook_file),
            OMP_CWD=str(self.vault),
            OMP_OUTSIDE=str(Path(self.temp.name) / 'elsewhere'),
            BEYIN_V3_NO_SPAWN='1',
        )
        patient_install(self.vault)
        proc = subprocess.run([BUN, 'run', str(self.driver)], env=env,
                              capture_output=True, text=True, encoding='utf-8', cwd=other_vault)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIn('OMP köprüsü kuruldu', result['first'] or '')
        self.assertNotIn('another vault or a copy of one', result['first'] or '')


if __name__ == '__main__':
    unittest.main()
