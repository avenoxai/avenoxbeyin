"""OMP harness contract: the generated hook in a real bun process, with OMP's (event, ctx) shapes.

What OMP shares with the other clients (same context, receipts, uninstall) is in v3_client_hooks_test.py."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, isolated_env, patient_install, run_installer,
                                warm_installed_runtime)

BUN = shutil.which('bun')
HOOK = '.omp/hooks/pre/beyin-v3.ts'
OPENING = 'OMP köprüsü kuruldu'  # Last-Session text, delivered only by SessionStart

# Drives the generated hook the way OMP does: import the TS module, register its pi.on handlers,
# then invoke them step by step. Prints one JSON line. OMP task sub-agents reuse the parent's
# hooks; the executor records session_init first in their entries.
DRIVER = """
import { pathToFileURL } from "node:url"
const handlers = {}
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default({ on: (name, fn) => { handlers[name] = fn } })
const keys = Object.keys(handlers).sort()
const outputs = []
const asked = {}
for (const step of keys.length ? JSON.parse(process.env.OMP_STEPS) : []) {
  const entries = step.subagent ? [{ type: "session_init", task: "t" }] : [{ type: "message" }]
  const ctx = { cwd: step.cwd, sessionManager: { getSessionId: () => step.session,
    getEntries: () => { asked[step.session] = (asked[step.session] ?? 0) + 1; return entries } } }
  const answer = await handlers[step.event](step.payload, ctx)
  outputs.push(answer?.message?.content ?? null)
}
console.log(JSON.stringify({ keys, outputs, asked, workerSuppressed: process.env.BEYIN_V3_NO_SPAWN }))
"""


def key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


class OMPHarnessTest(unittest.TestCase):
    def setUp(self):
        temporary = ScratchDirectory(prefix='beyin-omp-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault, self.state = self.root / 'Beyin Ölçüm & Vault', self.root / 'state'
        for name, text in (('🔮 850-Companion/Last-Session.md', f'# Son oturum\n\n{OPENING}; makbuz bekleniyor.\n'),
                           ('notes/klima.md', 'Klima kargo DHL yasak listesinde.\n')):
            (self.vault / name).parent.mkdir(parents=True)
            (self.vault / name).write_text(text, encoding='utf-8')
        self.env = isolated_env(self.root / 'home')
        installed = run_installer(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.plugin = self.vault / HOOK

    def beyin(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def step(self, event, session='omp-1', *, cwd=None, subagent=False, **payload):
        return dict(event=event, session=session, cwd=str(cwd or self.vault), subagent=subagent, payload=payload)

    def prompt(self, text, session='omp-1', **options):
        return self.step('before_agent_start', session, prompt=text, **options)

    def drive(self, *steps, **env):
        driver = self.root / 'driver.ts'
        driver.write_text(DRIVER, encoding='utf-8')
        done = subprocess.run([BUN, 'run', str(driver)], capture_output=True, text=True, encoding='utf-8',
                              cwd=self.vault, env=dict(self.env, PLUGIN_PATH=str(self.plugin),
                                                       OMP_STEPS=json.dumps(steps), **env))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def prepare(self):
        """Like a real vault: sources indexed before the first client turn; the hooks do not hurry."""
        patient_install(self.vault)
        warm_installed_runtime(self.vault)
        self.beyin('sync')

    def done_events(self):
        drained = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py', [
            '--vault', self.vault, '--state', self.state, '--harness', 'omp', '--drain-queue'], self.vault, self.env)
        self.assertEqual(drained.returncode, 0, drained.stderr)
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_maps_lifecycle_to_adapter_events(self):
        self.prepare()
        steps = [self.step('session_start'), self.prompt('merhaba'), self.prompt('klima kargo DHL'),
                 self.step('tool_result', toolName='edit'),
                 self.step('tool_result', toolName='edit', isError=True, details={'diff': ''}),
                 self.step('tool_result', toolName='write', isError=True),
                 self.step('tool_result', toolName='edit', isError=True, details={'editedPaths': ['/v/a.md']}),
                 self.step('tool_result', toolName='read'),
                 self.step('session_before_compact'), self.step('session_stop'),
                 self.prompt('x', 'omp-2', cwd=self.root / 'elsewhere')]
        subagent = dict(session='omp-sub', subagent=True)
        steps += [self.step('session_start', **subagent), self.prompt('klima kargo DHL', **subagent),
                  self.step('tool_result', toolName='edit', **subagent), self.step('session_stop', **subagent),
                  self.step('session_shutdown', **subagent), self.step('session_shutdown')]
        result = self.drive(*steps)
        self.assertEqual(result['keys'], ['before_agent_start', 'session_before_compact', 'session_shutdown',
                                          'session_start', 'session_stop', 'session_switch', 'tool_result'])
        first, second, *others = result['outputs'][1:]
        self.assertIn('Receipt session=', first)
        self.assertIn(OPENING, first)
        self.assertIn('notes/klima.md', second)
        self.assertEqual(set(others), {None}, 'no context outside the vault or for a task sub-agent')
        done = self.done_events()
        self.assertEqual({e['harness'] for e in done}, {'omp'})
        # The first prompt is both SessionStart and a real turn, and a partly applied edit counts;
        # read tools, failed edits, the outside session and sub-agents queue nothing.
        self.assertEqual(sorted(e['event'] for e in done),
                         sorted(['SessionStart', 'UserPromptSubmit', 'UserPromptSubmit', 'PostToolUse', 'PostToolUse',
                                 'PreCompact', 'Stop', 'SessionEnd']))
        for event in done:
            self.assertNotIn('prompt', event, 'Hook metadata must never persist transcript text')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_matches_vault_through_path_alias(self):
        # OMP reports cwd without resolving symlinks or /private.
        alias = self.root / 'vault-link'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks are unavailable')
        self.prepare()
        result = self.drive(self.step('session_start', cwd=alias), self.prompt('merhaba', cwd=alias))
        self.assertIn(OPENING, result['outputs'][1] or '')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_omp_hook_fails_open(self):
        steps = [self.step('session_start'), self.prompt('merhaba'), self.prompt('klima kargo DHL')]
        result = self.drive(*steps, BEYIN_PYTHON=str(self.root / 'missing-python'))
        self.assertEqual(result['outputs'], [None] * 3, 'a missing interpreter means no context, never an error')
        runtime = self.vault / '.beyin-runtime.json'
        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}'):
            runtime.write_text(broken, encoding='utf-8')
            self.assertEqual(self.drive()['keys'], [], broken)
        runtime.unlink()
        self.assertEqual(self.drive()['keys'], [], 'An uninstalled vault registers no hooks')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_session_shutdown_forgets_the_subagent_decision(self):
        # The per-session sub-agent decision is cached (getEntries copies the session); a shut
        # down session, top-level or sub-agent, leaves no entry behind in a long-lived process.
        steps = [self.step(event, session, subagent=session == 'sub') for session in ('top', 'sub')
                 for event in ('session_stop', 'session_shutdown', 'session_stop')]
        result = self.drive(*steps)
        self.assertEqual(result['workerSuppressed'], '1', 'the real child must retain fixture worker isolation')
        self.assertEqual(result['asked'], {'top': 2, 'sub': 2}, 'decided again after the shutdown')

    @unittest.skipUnless(BUN, 'bun is required to execute the OMP hook')
    def test_every_new_session_of_a_process_gets_its_own_opening(self):
        self.prepare()
        outside, subagent = dict(cwd=self.root / 'elsewhere'), dict(subagent=True)
        rows = (  # session, step before the prompts, options, whether it gets the opening
            ('s1', self.step('session_start', 's1'), {}, True),
            ('s2', self.step('session_start', 's2'), {}, True),
            # No session_switch is emitted for the candidate of a cancelled switch.
            ('cancelled', None, {}, False),
            ('new', self.step('session_switch', 'new', reason='new', previousSessionFile='s1.jsonl'), {}, True),
            ('resume', self.step('session_switch', 'resume', reason='resume'), {}, False),
            ('fork', self.step('session_switch', 'fork', reason='fork'), {}, False),
            ('outside', self.step('session_switch', 'outside', reason='new', **outside), outside, None),
            ('sub', self.step('session_switch', 'sub', reason='new', **subagent), subagent, None))
        steps, asked = [], []
        for session, before, options, _ in rows:
            steps += [before] if before else []
            if session == 's2':  # a sub-agent starting in between changes nothing
                steps.append(self.step('session_start', 'between', subagent=True))
            for text in ('merhaba', 'klima kargo DHL'):
                asked.append(len(steps))
                steps.append(self.prompt(text, session, **options))
            if session in ('s1', 's2'):
                steps.append(self.step('session_shutdown', session))
        steps += [self.step('session_start', 'ended'), self.step('session_shutdown', 'ended'),
                  self.prompt('merhaba', 'ended')]
        outputs = self.drive(*steps)['outputs']
        answers = [outputs[number] for number in asked]
        for (session, _, _, opens), first, second in zip(rows, answers[::2], answers[1::2], strict=True):
            with self.subTest(session):
                if opens is None:
                    self.assertEqual((first, second), (None, None))
                    continue
                self.assertEqual(OPENING in (first or ''), opens)
                if opens:
                    self.assertIn('Receipt session=' + key(session), first)
                self.assertNotIn(OPENING, second)
                self.assertIn('notes/klima.md', second)
        self.assertNotIn(OPENING, outputs[-1] or '', 'a shut down session is not opened again')
        done = self.done_events()
        inside = [row[0] for row in rows if row[3] is not None]
        self.assertEqual(sorted(e['session'] for e in done if e['event'] == 'SessionStart'),
                         sorted(key(session) for session in ['ended', *(row[0] for row in rows if row[3])]))
        self.assertEqual(sorted(e['session'] for e in done if e['event'] == 'UserPromptSubmit'),
                         sorted(key(session) for session in [*inside, *inside, 'ended']))

    def test_doctor_reports_a_stale_global_copy_but_not_a_link(self):
        # The installer never updates a global copy, so one can fall behind after an engine update.
        copy = Path(self.env['HOME']) / '.omp/agent/hooks/pre/beyin-v3.ts'
        copy.parent.mkdir(parents=True)
        copy.write_text('// stale copy of an older adapter\n', encoding='utf-8')
        reported = self.beyin('doctor')['omp_global_hook']
        self.assertTrue(reported['stale'])
        self.assertIn('not updated by install/rollback', reported['note'])
        copy.unlink()
        try:
            copy.symlink_to(self.plugin)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        self.assertNotIn('omp_global_hook', self.beyin('doctor'), 'its target follows engine updates')


class OMPPluginPlanTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-omp-plan-')))
        spec = importlib.util.spec_from_file_location(
            'test_omp_planner', ROOT / 'template/.claude/scripts/beyin_v3_omp.py')
        self.omp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.omp)

    def test_plan_plugin_rejects_null_byte_and_control_chars(self):
        for bad in ('/bad\x00/path', '/bad\n/path', '/bad\r/path'):
            for vault, state in ((bad, self.root / 'state'), (self.root / 'vault', bad)):
                with self.subTest(vault=vault, state=state), self.assertRaises(ValueError):
                    self.omp.plan_plugin(vault, state)

    def test_plan_plugin_escapes_a_valid_complex_path(self):
        vault = self.root / "quotes ' and spaces & unicode ölçüm"
        vault.mkdir()
        plan = self.omp.plan_plugin(vault, self.root / 'state')
        self.assertIn(json.dumps(str(vault.resolve())), plan[HOOK].decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
