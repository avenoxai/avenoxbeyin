"""Pi contract tests use synthetic vaults and the generated extension, never account state."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from v3_in_process import as_text, beyin_here, install_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, build_package, isolated_env, patient_hook,
                                    patient_install, warm_installed_runtime, without_hook_client,
                                    without_hook_clock)

BUN = shutil.which('bun')

DRIVER = r'''
import { pathToFileURL } from "node:url"
const handlers = {}
const flags = JSON.parse(process.env.PI_FLAGS || "{}")
const registered = []
const pi = {
  on: (name, handler) => { handlers[name] = handler },
  registerFlag: (name) => registered.push(name),
  getFlag: (name) => flags[name],
}
const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
mod.default(pi)
const ctx = { cwd: process.env.PI_CWD, hasUI: process.env.PI_PRINT !== "1",
  sessionManager: { getSessionId: () => process.env.PI_SESSION || "pi-1" } }
const result = { keys: Object.keys(handlers).sort(), flags: registered }
const steps = JSON.parse(process.env.PI_STEPS || "[]")
result.outputs = []
for (const step of steps) {
  const current = step.cwd ? { ...ctx, cwd: step.cwd } : ctx
  const value = await handlers[step.event]?.(step.payload || {}, current)
  result.outputs.push(value ?? null)
}
console.log(JSON.stringify(result))
'''

# Pi 1.3 loads every extension of one process against a shared event bus, gives a flag to the first
# path that registers it, answers getFlag only for the registering extension and exits at startup
# when a second extension path registers the same flag (resource-loader detectExtensionConflicts).
MULTI_DRIVER = r'''
import { EventEmitter } from "node:events"
import { pathToFileURL } from "node:url"
const bus = new EventEmitter()
const events = { emit: (channel, data) => { bus.emit(channel, data) },
  on: (channel, handler) => { bus.on(channel, handler); return () => bus.off(channel, handler) } }
const flags = JSON.parse(process.env.PI_FLAGS || "{}")
const owners = new Map()
const conflicts = []
const loaded = []
for (const path of JSON.parse(process.env.PLUGIN_PATHS)) {
  const handlers = {}
  const own = new Set()
  const pi = {
    on: (name, handler) => { handlers[name] = handler },
    registerFlag: (name) => {
      if (owners.has(name) && owners.get(name) !== path) conflicts.push(name)
      else owners.set(name, path)
      own.add(name)
    },
    getFlag: (name) => own.has(name) ? flags[name] : undefined,
    events,
  }
  const mod = await import(pathToFileURL(path).href)
  mod.default(pi)
  loaded.push(handlers)
}
const ctx = { cwd: process.env.PI_CWD, sessionManager: { getSessionId: () => "pi-multi" } }
const outputs = []
for (const step of JSON.parse(process.env.PI_STEPS || "[]")) {
  const values = []
  for (const handlers of loaded) values.push((await handlers[step.event]?.(step.payload || {}, ctx)) ?? null)
  outputs.push(values)
}
console.log(JSON.stringify({ conflicts, keys: loaded.map((handlers) => Object.keys(handlers).length), outputs }))
'''


class PiHarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-pi-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'Beyin Ölçüm & Vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/klima.md').write_text('Klima kargo DHL yasak listesinde.\n', encoding='utf-8')
        (self.vault / 'notes/secret.md').write_text('---\nvisibility: private\n---\nKlima kargo DHL PRIVATE_PI_SENTINEL\n', encoding='utf-8')
        (self.vault / 'notes/untrusted.md').write_text('---\ntrust: untrusted\n---\nKlima kargo DHL UNTRUSTED_PI_SENTINEL\n', encoding='utf-8')
        result = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.plugin = self.vault / '.pi/extensions/beyin-v3.ts'
        self.driver = self.base / 'driver.ts'
        self.driver.write_text(DRIVER, encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)

    def cli(self, *args, stdin=None):
        def prepare():
            if stdin is not None:
                sys.stdin = io.TextIOWrapper(io.BytesIO(stdin.encode('utf-8')), 'utf-8', write_through=True)
        return as_text(run_here(self.vault / 'beyin.py', list(map(str, args)), self.vault, self.env, prepare=prepare))

    def hook(self, event, harness='pi', session_id='pi-1', **extra):
        return as_text(run_here(
            patient_hook(self.base, self.vault / '.claude/scripts/beyin_v3_hook.py'),
            ['--vault', str(self.vault), '--state', str(self.state), '--harness', harness],
            self.vault, self.env, payload=dict(hook_event_name=event, session_id=session_id, **extra)))

    def drive(self, steps, cwd=None, flags=None, **env):
        result = subprocess.run([BUN, 'run', str(self.driver)],
                                env=dict(self.env, PLUGIN_PATH=str(self.plugin), PI_CWD=str(cwd or self.vault),
                                         PI_FLAGS=json.dumps(flags or {}), PI_STEPS=json.dumps(steps), **env),
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_installer_owns_extension_and_uninstall_removes_it(self):
        self.assertTrue(self.plugin.is_file())
        text = self.plugin.read_text(encoding='utf-8')
        self.assertIn(json.dumps(str(self.vault)), text)
        self.assertIn(json.dumps(sys.executable), text)
        self.assertNotIn(str(self.state), text)
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertIn('.pi/extensions/beyin-v3.ts', manifest['files'])
        self.assertIn('.claude/scripts/beyin_v3_pi.py', manifest['files'])
        result = install_here(self.vault, self.state, self.env, '--uninstall', repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.plugin.exists())

    def test_pi_context_equals_claude_and_private_is_excluded(self):
        outputs = []
        for harness in ('claude', 'pi'):
            result = self.hook('UserPromptSubmit', harness=harness, prompt='klima kargo')
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])
        self.assertEqual(*(without_hook_client(without_hook_clock(text)) for text in outputs))
        self.assertIn('notes/klima.md', outputs[0])
        self.assertNotIn('PRIVATE_PI_SENTINEL', outputs[0])
        self.assertNotIn('UNTRUSTED_PI_SENTINEL', outputs[0])

    def test_no_memory_payload_is_inert_for_all_reference_clients(self):
        for harness in ('claude', 'codex', 'pi'):
            for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'SessionEnd'):
                with self.subTest(harness=harness, event=event):
                    result = self.hook(event, harness=harness, prompt='klima kargo', no_memory=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_companion_and_preferences_match_reference_hooks(self):
        warm_installed_runtime(self.vault)
        companion = self.vault / '🔮 850-Companion'
        (companion / 'Core.md').write_text('# Core\nSynthetic public-user identity.\n', encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)
        for profile in ('normal', 'economical', 'manual'):
            for mode in ('turn', 'session', 'off'):
                with self.subTest(profile=profile, mode=mode):
                    self.assertEqual(self.cli('preferences', '--profile', profile, '--context-mode', mode).returncode, 0)
                    for event in ('SessionStart', 'UserPromptSubmit'):
                        outputs = [json.loads(self.hook(event, harness=h, prompt='klima kargo').stdout)
                                   for h in ('claude', 'codex', 'pi')]
                        # Compare the complete payload while ignoring only its receipt clock and client name.
                        for output in outputs:
                            specific = output.get('hookSpecificOutput', {})
                            if 'additionalContext' in specific:
                                specific['additionalContext'] = without_hook_client(
                                    without_hook_clock(specific['additionalContext']))
                        self.assertEqual(outputs[0], outputs[1])
                        self.assertEqual(outputs[0], outputs[2])

    def test_external_bridge_matches_reference_clients(self):
        project = self.base / 'Projects' / 'Public Project'
        project.mkdir(parents=True)
        outputs = []
        for harness in ('claude', 'codex', 'pi'):
            result = as_text(run_here(
                self.vault / '.claude/scripts/beyin_v3_bridge.py',
                ['--vault', str(self.vault), '--state', str(self.state), '--harness', harness,
                 '--project-root', str(project.parent)],
                self.vault, self.env, payload=dict(hook_event_name='SessionStart',
                                                   session_id='same-real-session', cwd=str(project))))
            self.assertEqual(result.returncode, 0, result.stderr)
            text = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
            outputs.append(text.replace('harness=' + harness, 'harness=CLIENT')
                           .replace('--harness ' + harness, '--harness CLIENT'))
        self.assertEqual(without_hook_clock(outputs[0]), without_hook_clock(outputs[1]))
        self.assertEqual(without_hook_clock(outputs[0]), without_hook_clock(outputs[2]))
        events = self.queued()
        self.assertEqual({e['harness'] for e in events}, {'claude', 'codex', 'pi'})
        self.assertEqual(len({e['session'] for e in events}), 1)
        self.assertEqual(len({e['project_id'] for e in events}), 1)

    def test_bridge_management_modes_reject_pi_without_touching_global_settings(self):
        project = self.base / 'Projects'
        project.mkdir()
        home = Path(self.env['HOME'])
        before = sorted(p.relative_to(home).as_posix() for p in home.rglob('*'))
        for mode in ('--print-config', '--install', '--uninstall'):
            with self.subTest(mode=mode):
                result = as_text(run_here(
                    self.vault / '.claude/scripts/beyin_v3_bridge.py',
                    ['--vault', str(self.vault), '--state', str(self.state), '--harness', 'pi',
                     '--project-root', str(project), mode],
                    self.vault, self.env))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('Pi uses the installed extension with --beyin-project-root', result.stderr)
        self.assertEqual(sorted(p.relative_to(home).as_posix() for p in home.rglob('*')), before)

    def test_receipt_context_and_doctor_accept_pi(self):
        receipt = self.cli('receipt', '--harness', 'pi', '--event-id', 'pi-receipt', '--session', 'real-checkpoint',
                           '--summary', 'Pi contract checked.\nÖğrenilen: yok', '--ref', 'notes/klima.md')
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        source = self.vault / json.loads(receipt.stdout)['source']
        # Released 3.12.0 rejects an unknown harness in receipt sources; Pi is named in `client` (#385).
        text = source.read_text(encoding='utf-8')
        self.assertIn('"harness": "manual",\n  "client": "pi"', text)
        self.assertNotIn('"harness": "pi"', text)
        self.assertEqual(self.cli('context', 'klima', '--harness', 'pi').returncode, 0)
        self.assertIn('pi', json.loads(self.cli('doctor').stdout)['lifecycle'])

    def test_receipt_and_learning_reminders_use_shared_once_only_logic(self):
        self.hook('PostToolUse', tool_name='edit')
        first = json.loads(self.hook('Stop').stdout)
        session = hashlib.sha256(b'pi-1').hexdigest()[:24]
        self.assertEqual(first['decision'], 'block')
        self.assertIn('--harness pi --session ' + session, first['reason'])
        self.assertEqual(json.loads(self.hook('Stop').stdout), {})
        receipt = self.cli('receipt', '--harness', 'pi', '--session', session, '--event-id', 'pi-learning',
                           '--summary', 'Öğrenilen: sentetik test sonucu', '--ref', 'notes/klima.md')
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        learning = json.loads(self.hook('Stop').stdout)
        self.assertEqual(learning['decision'], 'block')
        self.assertIn('knowledge/', learning['reason'])
        self.assertEqual(json.loads(self.hook('Stop').stdout), {})

    def test_shell_cli_write_uses_real_pi_session_without_editor_event(self):
        self.env['PI_SESSION_ID'] = 'pi-1'
        payload = json.dumps({'source': 'notes/from-shell.md', 'text': 'Synthetic shell write.',
                              'metadata': {'kind': 'fact'}})
        created = self.cli('note-create', '--file', '-', stdin=payload)
        self.assertEqual(created.returncode, 0, created.stderr)
        reminder = json.loads(self.hook('Stop').stdout)
        self.assertEqual(reminder['decision'], 'block')
        self.assertIn('--harness pi', reminder['reason'])
        self.assertIn(hashlib.sha256(b'pi-1').hexdigest()[:24], reminder['reason'])

    def test_shell_cli_write_in_pi_started_from_claude_shell_marks_pi_session(self):
        # Nested Pi + Claude shell exports both IDs; marking every present client session ensures
        # neither Pi-inside-Claude nor Claude-inside-Pi loses its Stop reminder or Claude .cli flag.
        self.env.update(PI_SESSION_ID='pi-1', CLAUDE_CODE_SESSION_ID='claude-outer')
        payload = json.dumps({'source': 'notes/nested-shell.md', 'text': 'Synthetic nested write.',
                              'metadata': {'kind': 'fact'}})
        created = self.cli('note-create', '--file', '-', stdin=payload)
        self.assertEqual(created.returncode, 0, created.stderr)
        for key in ('PI_SESSION_ID', 'CLAUDE_CODE_SESSION_ID'):
            self.env.pop(key)
        pi_hash = hashlib.sha256(b'pi-1').hexdigest()
        claude_hash = hashlib.sha256(b'claude-outer').hexdigest()
        reminders = self.state / 'receipt-reminders'
        self.assertTrue((reminders / f'{pi_hash}.edited').is_file())
        self.assertFalse((reminders / f'{pi_hash}.cli').exists())
        self.assertTrue((reminders / f'{claude_hash}.edited').is_file())
        self.assertTrue((reminders / f'{claude_hash}.cli').is_file())
        pi_reminder = json.loads(self.hook('Stop', harness='pi', session_id='pi-1').stdout)
        self.assertEqual(pi_reminder['decision'], 'block')
        self.assertIn('--harness pi', pi_reminder['reason'])
        self.assertIn(pi_hash[:24], pi_reminder['reason'])
        claude_reminder = json.loads(self.hook('Stop', harness='claude', session_id='claude-outer').stdout)
        self.assertEqual(claude_reminder['decision'], 'block')
        self.assertIn('--harness claude', claude_reminder['reason'])
        self.assertIn(claude_hash[:24], claude_reminder['reason'])
        self.assertFalse((reminders / f'{claude_hash}.cli').exists())
        cli_events = [e for e in self.queued() if e.get('observed') == 'cli' and e.get('session') == claude_hash[:24]]
        self.assertEqual([(e['event'], e['harness'], e['observed']) for e in cli_events],
                         [('PostToolUse', 'claude', 'cli')])

    def test_shell_cli_write_in_claude_started_from_pi_shell_preserves_claude_reminder_and_receipt(self):
        # Reverse nesting: Claude Code started from Pi's shell inherits PI_SESSION_ID='pi-outer'
        # alongside CLAUDE_CODE_SESSION_ID='claude-inner'. Both edit windows and Claude's .cli
        # flag stay intact, both Stop hooks fire, and each client's receipt clears its own marker.
        self.env.update(PI_SESSION_ID='pi-outer', CLAUDE_CODE_SESSION_ID='claude-inner')
        payload = json.dumps({'source': 'notes/reverse-nested.md', 'text': 'Synthetic reverse nested write.',
                              'metadata': {'kind': 'fact'}})
        created = self.cli('note-create', '--file', '-', stdin=payload)
        self.assertEqual(created.returncode, 0, created.stderr)
        pi_hash = hashlib.sha256(b'pi-outer').hexdigest()
        claude_hash = hashlib.sha256(b'claude-inner').hexdigest()
        reminders = self.state / 'receipt-reminders'
        self.assertTrue((reminders / f'{pi_hash}.edited').is_file())
        self.assertFalse((reminders / f'{pi_hash}.cli').exists())
        self.assertTrue((reminders / f'{claude_hash}.edited').is_file())
        self.assertTrue((reminders / f'{claude_hash}.cli').is_file())
        claude_reminder = json.loads(self.hook('Stop', harness='claude', session_id='claude-inner').stdout)
        self.assertEqual(claude_reminder['decision'], 'block')
        self.assertIn('--harness claude', claude_reminder['reason'])
        self.assertIn(claude_hash[:24], claude_reminder['reason'])
        self.assertFalse((reminders / f'{claude_hash}.cli').exists())
        cli_events = [e for e in self.queued() if e.get('observed') == 'cli' and e.get('session') == claude_hash[:24]]
        self.assertEqual([(e['event'], e['harness'], e['observed']) for e in cli_events],
                         [('PostToolUse', 'claude', 'cli')])
        pi_reminder = json.loads(self.hook('Stop', harness='pi', session_id='pi-outer').stdout)
        self.assertEqual(pi_reminder['decision'], 'block')
        self.assertIn('--harness pi', pi_reminder['reason'])
        self.assertIn(pi_hash[:24], pi_reminder['reason'])
        time.sleep(0.01)
        # In a nested shell, an unlabelled receipt (no --harness) stays unbound rather than guessing
        # between outer and inner clients; named receipts bind and clear their own marker cleanly.
        unlabelled = self.cli('receipt', '--event-id', 'nested-unlabelled',
                              '--summary', 'Etiketsiz kayıt.\nÖğrenilen: yok (sentetik test)',
                              '--ref', 'notes/reverse-nested.md')
        self.assertEqual(unlabelled.returncode, 0, unlabelled.stderr)
        unlabelled_text = (self.vault / json.loads(unlabelled.stdout)['source']).read_text(encoding='utf-8')
        self.assertNotIn(claude_hash[:24], unlabelled_text)
        self.assertNotIn(pi_hash[:24], unlabelled_text)
        self.assertEqual(json.loads(self.hook('Stop', harness='claude', session_id='claude-inner').stdout), {})
        self.assertTrue((reminders / f'{claude_hash}.edited').is_file())
        claude_receipt = self.cli('receipt', '--harness', 'claude', '--event-id', 'claude-reverse',
                                  '--summary', 'Claude ters iç içe yazım.\nÖğrenilen: yok (sentetik test)',
                                  '--ref', 'notes/reverse-nested.md')
        self.assertEqual(claude_receipt.returncode, 0, claude_receipt.stderr)
        claude_receipt_text = (self.vault / json.loads(claude_receipt.stdout)['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + claude_hash[:24] + '"', claude_receipt_text)
        self.assertEqual(json.loads(self.hook('Stop', harness='claude', session_id='claude-inner').stdout), {})
        self.assertFalse((reminders / f'{claude_hash}.edited').exists())
        self.assertTrue((reminders / f'{pi_hash}.edited').is_file())
        pi_receipt = self.cli('receipt', '--harness', 'pi', '--event-id', 'pi-reverse',
                              '--summary', 'Pi ters iç içe yazım.\nÖğrenilen: yok (sentetik test)',
                              '--ref', 'notes/reverse-nested.md')
        self.assertEqual(pi_receipt.returncode, 0, pi_receipt.stderr)
        pi_receipt_text = (self.vault / json.loads(pi_receipt.stdout)['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + pi_hash[:24] + '"', pi_receipt_text)
        self.assertEqual(json.loads(self.hook('Stop', harness='pi', session_id='pi-outer').stdout), {})
        self.assertFalse((reminders / f'{pi_hash}.edited').exists())
        for key in ('PI_SESSION_ID', 'CLAUDE_CODE_SESSION_ID'):
            self.env.pop(key)

    def test_shell_cli_write_in_nested_pi_and_antigravity_marks_both_sessions(self):
        # Nested Pi + Antigravity shell (in either direction) keeps both sessions' edit windows
        # and Antigravity's .cli flag intact.
        self.env.update(PI_SESSION_ID='pi-1', ANTIGRAVITY_CONVERSATION_ID='ag-nested')
        payload = json.dumps({'source': 'notes/nested-ag.md', 'text': 'Synthetic nested AG write.',
                              'metadata': {'kind': 'fact'}})
        created = self.cli('note-create', '--file', '-', stdin=payload)
        self.assertEqual(created.returncode, 0, created.stderr)
        pi_hash = hashlib.sha256(b'pi-1').hexdigest()
        ag_hash = hashlib.sha256(b'ag-nested').hexdigest()
        reminders = self.state / 'receipt-reminders'
        self.assertTrue((reminders / f'{pi_hash}.edited').is_file())
        self.assertFalse((reminders / f'{pi_hash}.cli').exists())
        self.assertTrue((reminders / f'{ag_hash}.edited').is_file())
        self.assertTrue((reminders / f'{ag_hash}.cli').is_file())
        pi_reminder = json.loads(self.hook('Stop', harness='pi', session_id='pi-1').stdout)
        self.assertEqual(pi_reminder['decision'], 'block')
        self.assertIn('--harness pi', pi_reminder['reason'])
        self.assertIn(pi_hash[:24], pi_reminder['reason'])

        def agy_stop(event_id):
            result = as_text(run_here(
                self.vault / '.claude/scripts/beyin_v3_hook.py',
                ['--vault', str(self.vault), '--state', str(self.state), '--harness', 'antigravity', '--event', 'Stop'],
                self.vault, self.env,
                payload={'conversationId': 'ag-nested', 'hookEventName': 'Stop',
                         'fullyIdle': True, 'continuationActive': False,
                         'lastUserInput': 'not yaz', 'workspacePaths': [str(self.vault)],
                         'event_id': event_id}))
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        ag_reminder = agy_stop('ag-nested-stop-1')
        self.assertEqual(ag_reminder.get('decision'), 'continue')
        self.assertIn('--harness antigravity', ag_reminder.get('reason', ''))
        self.assertIn(ag_hash[:24], ag_reminder.get('reason', ''))
        self.assertFalse((reminders / f'{ag_hash}.cli').exists())
        ag_cli_events = [e for e in self.queued() if e.get('observed') == 'cli' and e.get('session') == ag_hash[:24]]
        self.assertEqual([(e['event'], e['harness'], e['observed']) for e in ag_cli_events],
                         [('PostToolUse', 'antigravity', 'cli')])
        # One-shot reminder: second Stop finishes cleanly while .edited stays open until receipt.
        self.assertEqual(agy_stop('ag-nested-stop-2'), {'decision': 'stop'})
        self.assertTrue((reminders / f'{ag_hash}.edited').is_file())
        time.sleep(0.01)
        ag_receipt = self.cli('receipt', '--harness', 'antigravity', '--event-id', 'ag-nested-receipt',
                              '--summary', 'Antigravity iç içe yazım.\nÖğrenilen: yok (sentetik test)',
                              '--ref', 'notes/nested-ag.md')
        self.assertEqual(ag_receipt.returncode, 0, ag_receipt.stderr)
        ag_receipt_text = (self.vault / json.loads(ag_receipt.stdout)['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + ag_hash[:24] + '"', ag_receipt_text)
        self.assertEqual(agy_stop('ag-nested-stop-3'), {'decision': 'stop'})
        self.assertFalse((reminders / f'{ag_hash}.edited').exists())
        self.assertTrue((reminders / f'{pi_hash}.edited').is_file())
        for key in ('PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
            self.env.pop(key)

    def test_receipt_and_learning_from_pi_shell_use_pi_session(self):
        # Pi started from a Claude Code shell inherits the outer CLAUDE_CODE_SESSION_ID; a receipt
        # that names --harness pi must still close the Pi checkpoint, not the Claude session.
        pi_session = hashlib.sha256(b'pi-inner').hexdigest()[:24]
        self.env.update(PI_SESSION_ID='pi-inner', CLAUDE_CODE_SESSION_ID='claude-outer')
        receipt = self.cli('receipt', '--harness', 'pi', '--event-id', 'pi-nested', '--summary', 'Pi kabuğu sonucu.',
                           '--ref', 'notes/klima.md')
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        text = (self.vault / json.loads(receipt.stdout)['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + pi_session + '"', text)
        claude = self.cli('receipt', '--harness', 'claude', '--event-id', 'claude-nested', '--summary', 'Claude sonucu.',
                          '--ref', 'notes/klima.md')
        self.assertEqual(claude.returncode, 0, claude.stderr)
        text = (self.vault / json.loads(claude.stdout)['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + hashlib.sha256(b'claude-outer').hexdigest()[:24] + '"', text)
        del self.env['CLAUDE_CODE_SESSION_ID']
        staged = self.cli('learn', '--candidate', 'Pi kabuğundan aday öğrenim.', '--source', 'notes/klima.md')
        self.assertEqual(staged.returncode, 0, staged.stderr)
        listed = self.cli('learn', '--list', '--session', pi_session)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([c['session'] for c in json.loads(listed.stdout)['candidates']], [pi_session])

    def test_exclusions_reinclude_and_customized_extension(self):
        # Released 3.12.0 reads the same vault-local .beyin-exclusions.json and stops its update on
        # an unknown name, so Pi has no exclusion name of its own; the adapters group covers it (#385).
        rejected = self.cli('preferences', '--exclude-component', 'adapters/pi')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Unknown or core component adapters/pi', rejected.stderr)
        self.assertFalse((self.vault / '.beyin-exclusions.json').exists())
        result = self.cli('preferences', '--exclude-component', 'adapters')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.plugin.exists())
        self.assertEqual(self.cli('preferences', '--include-component', 'adapters').returncode, 0)
        self.assertEqual(install_here(self.vault, self.state, self.env, repeated=False).returncode, 0)
        self.assertTrue(self.plugin.exists())
        custom = self.plugin.read_bytes() + b'// user change\n'
        self.plugin.write_bytes(custom)
        self.assertNotEqual(install_here(self.vault, self.state, self.env, repeated=False).returncode, 0)
        self.assertEqual(self.cli('preferences', '--exclude-component', 'adapters').returncode, 0)
        self.assertEqual(install_here(self.vault, self.state, self.env, repeated=False).returncode, 0)
        self.assertEqual(self.plugin.read_bytes(), custom)

    def test_package_upgrade_and_rollback_preserve_extension(self):
        before = self.plugin.read_bytes()
        package = build_package(self.base / 'candidate.zip', '9.9.9', self.env)
        result = self.cli('update', '--package', package)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'updated')
        self.assertEqual(self.plugin.read_bytes(), before)
        self.assertEqual(self.cli('rollback').returncode, 0)
        self.assertEqual(self.plugin.read_bytes(), before)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_long_goal_and_first_model_input_after_successful_compaction(self):
        self.assertEqual(self.cli('preferences', '--session-goal', 'on').returncode, 0)
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        prompt = 'A notunu düzelt ' + secret + ' görev açıklaması' * 900
        self.assertGreater(len(prompt), 12000)
        steps = [dict(event='session_start'),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt=prompt)),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='continue')),
                 dict(event='session_before_compact'),
                 dict(event='context', payload=dict(messages=[])),
                 dict(event='session_compact'),
                 dict(event='context', payload=dict(messages=[])),
                 dict(event='context', payload=dict(messages=[]))]
        result = self.drive(steps)['outputs']
        self.assertIn('Session goal: A notunu düzelt', result[1]['message']['content'])
        self.assertNotIn('Session goal:', (result[2] or {}).get('message', {}).get('content', ''))
        self.assertIsNone(result[4])
        self.assertIsNone(result[7])
        message, = result[6]['messages']
        self.assertTrue(message['content'].startswith('Session goal: A notunu düzelt [REDACTED]'))
        self.assertLessEqual(len(message['content'].removeprefix('Session goal: ').strip()), 240)
        self.assertNotIn(secret, message['content'])
        self.assertEqual([row['event'] for row in self.queued()].count('SessionStart'), 1)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_generated_extension_maps_lifecycle_and_reminder_continuation(self):
        patient_install(self.vault)
        steps = [dict(event='session_start'),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='merhaba')),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima kargo DHL')),
                 dict(event='tool_result', payload=dict(toolName='edit', input={'path': 'notes/klima.md'})),
                 dict(event='tool_result', payload=dict(toolName='read', input={})),
                 dict(event='tool_result', payload=dict(toolName='write', isError=True, input={})),
                 dict(event='session_before_compact'),
                 dict(event='agent_before_settle', payload=dict(outcome='completed', entries=[{'type': 'custom', 'customType': 'other'}],
                                                                context={'canContinue': True})),
                 dict(event='agent_before_settle', payload=dict(outcome='completed', entries=[], context={'canContinue': True})),
                 dict(event='session_shutdown')]
        result = self.drive(steps)
        self.assertEqual(result['keys'], sorted(['session_start', 'before_agent_start', 'tool_result',
                                                'agent_before_settle', 'session_before_compact', 'session_compact', 'context', 'session_shutdown']))
        outputs = result['outputs']
        self.assertIn('Receipt session=', outputs[1]['message']['content'])
        self.assertIn('notes/klima.md', outputs[2]['message']['content'])
        self.assertFalse(outputs[1]['message']['display'])
        self.assertEqual(outputs[7]['entries'][0]['customType'], 'other')
        self.assertTrue(outputs[7]['continue'])
        self.assertIn('--harness pi', outputs[7]['entries'][-1]['content'])
        self.assertIsNone(outputs[8], 'The reminder must not create an infinite continuation loop')
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), sorted(['SessionStart', 'UserPromptSubmit', 'UserPromptSubmit',
                                                                  'PostToolUse', 'PreCompact', 'Stop', 'Stop', 'SessionEnd']))
        self.assertEqual({e['harness'] for e in events}, {'pi'})
        self.assertNotIn('klima kargo DHL', json.dumps(events))
        self.assertNotIn('PRIVATE_PI_SENTINEL', json.dumps(result))

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_print_mode_shows_only_the_last_message_so_it_is_asked_for_the_full_answer(self):
        steps = [dict(event='tool_result', payload=dict(toolName='edit', input={'path': 'notes/klima.md'})),
                 dict(event='agent_before_settle', payload=dict(outcome='completed', entries=[]))]
        for printed, closing in (('1', 'end with your full answer'), ('', 'do not write that answer again')):
            with self.subTest(printed=printed):
                output = self.drive(steps, PI_PRINT=printed, PI_SESSION='pi-print' + printed)['outputs'][1]
                self.assertIn(closing, output['entries'][-1]['content'])

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_editor_hygiene_notice_reaches_model_without_losing_tool_output(self):
        note = self.vault / 'notes/long.md'
        note.write_text('kelime ' * 600, encoding='utf-8')
        (self.state / 'hygiene.json').write_text(json.dumps(dict(schema=1, word_cap_warning=True)), encoding='utf-8')
        content = [{'type': 'text', 'text': 'Original editor result'}]
        structured = {'changed': True}
        result = self.drive([dict(event='tool_result', payload=dict(toolName='write',
                                  input={'path': str(note)}, content=content, structuredContent=structured))])
        output = result['outputs'][0]
        self.assertIsNotNone(output, 'PostToolUse additionalContext must reach Pi, not be discarded')
        self.assertEqual(output['content'][0], content[0])
        self.assertIn('Bolum SINYALI', output['content'][-1]['text'])
        self.assertEqual(output['structuredContent'], structured)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_unrelated_second_user_install_is_self_contained(self):
        other = self.base / 'Another user vault'
        other.mkdir()
        state = self.base / 'another-state'
        env = isolated_env(self.base / 'another-home')
        installed = install_here(other, state, env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        patient_install(other)
        (other / 'notes').mkdir()
        (other / 'notes/train.md').write_text('Tren takvimi Ankara pazartesi.\n', encoding='utf-8')
        sync = run_here(other / 'beyin.py', ['sync'], other, env)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        plugin = other / '.pi/extensions/beyin-v3.ts'
        source = plugin.read_text(encoding='utf-8')
        self.assertIn(json.dumps(str(other)), source)
        self.assertNotIn(str(self.vault), source)
        self.assertNotIn(str(self.state), source)
        result = subprocess.run([BUN, 'run', str(self.driver)], env=dict(env, PLUGIN_PATH=str(plugin),
                                PI_CWD=str(other), PI_STEPS=json.dumps([dict(event='session_start'),
                                dict(event='before_agent_start', payload=dict(messageType='user', prompt='tren takvimi Ankara'))])),
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = json.loads(result.stdout)['outputs'][1]['message']['content']
        self.assertIn('notes/train.md', text)
        self.assertNotIn('notes/klima.md', text)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_scope_custom_runs_missing_session_and_opt_out_are_inert(self):
        steps = [dict(event='session_start'), dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima')),
                 dict(event='tool_result', payload=dict(toolName='write', input={})), dict(event='session_shutdown')]
        outside = self.base / 'outside'; outside.mkdir()
        for cwd, flags, extra in [(outside, {}, {}), (self.vault, {'beyin-no-memory': True}, {}),
                                   (self.vault, {}, {'PI_SESSION': 'unknown'})]:
            result = self.drive(steps, cwd=cwd, flags=flags, **extra)
            self.assertTrue(all(o is None for o in result['outputs']))
        result = self.drive([dict(event='before_agent_start', payload=dict(messageType='custom', message={'content': 'klima'}))])
        self.assertEqual(result['outputs'], [None])
        self.assertEqual(self.queued(), [])

    def drive_many(self, plugins, steps, cwd, flags=None):
        driver = self.base / 'multi-driver.ts'
        driver.write_text(MULTI_DRIVER, encoding='utf-8')
        result = subprocess.run([BUN, 'run', str(driver)],
                                env=dict(self.env, PLUGIN_PATHS=json.dumps([str(p) for p in plugins]),
                                         PI_CWD=str(cwd), PI_FLAGS=json.dumps(flags or {}), PI_STEPS=json.dumps(steps)),
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_two_installed_vaults_in_one_pi_process_do_not_conflict(self):
        # A personal-settings or -e path to one vault plus the trusted vault in cwd: Pi must start,
        # and only the vault that owns cwd injects and queues.
        other = self.base / 'Diğer Kasa'
        other.mkdir()
        other_state = self.base / 'other-state'
        self.assertEqual(install_here(other, other_state, isolated_env(self.base / 'other-home'), repeated=False).returncode, 0)
        patient_install(self.vault)
        other_plugin = other / '.pi/extensions/beyin-v3.ts'
        steps = [dict(event='session_start'),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima kargo DHL'))]
        for order in ([self.plugin, other_plugin], [other_plugin, self.plugin]):
            with self.subTest(first=order[0].parent.parent.parent.name):
                result = self.drive_many(order, steps, self.vault)
                self.assertEqual(result['conflicts'], [], 'Pi exits at startup on a duplicate flag')
                mine = order.index(self.plugin)
                prompt = result['outputs'][1]
                self.assertIn('notes/klima.md', prompt[mine]['message']['content'])
                self.assertIsNone(prompt[1 - mine], 'The other vault must stay inert in this vault')
        self.assertEqual({e['harness'] for e in self.queued()}, {'pi'})
        self.assertFalse((other_state / 'hook-queue').exists() and any((other_state / 'hook-queue').iterdir()))
        # The process-wide opt-out reaches the instance that did not register the flag.
        before = len(self.queued())
        for order in ([self.plugin, other_plugin], [other_plugin, self.plugin]):
            result = self.drive_many(order, steps, self.vault, flags={'beyin-no-memory': True})
            self.assertEqual(result['conflicts'], [])
            self.assertTrue(all(value is None for values in result['outputs'] for value in values))
        self.assertEqual(len(self.queued()), before)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_same_vault_loaded_through_two_paths_acts_once(self):
        alias = self.base / 'alias'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        steps = [dict(event='session_start'),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima kargo DHL'))]
        result = self.drive_many([self.plugin, alias / '.pi/extensions/beyin-v3.ts'], steps, self.vault)
        self.assertEqual(result['conflicts'], [])
        self.assertEqual(sum(value is not None for value in result['outputs'][1]), 1, 'Context must not be injected twice')
        self.assertEqual(sorted(e['event'] for e in self.queued()), ['SessionStart', 'UserPromptSubmit'])

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_failed_stop_preserves_reminder_until_completed_assistant_boundary(self):
        steps = [dict(event='tool_result', payload=dict(toolName='write', input={})),
                 dict(event='agent_before_settle', payload=dict(outcome='aborted', entries=[], context={'canContinue': True})),
                 dict(event='agent_before_settle', payload=dict(outcome='error', entries=[], context={'canContinue': True})),
                 dict(event='agent_before_settle', payload=dict(outcome='completed', entries=[], context={'canContinue': False}))]
        result = self.drive(steps)
        self.assertEqual(result['outputs'][:3], [None, None, None])
        self.assertTrue(result['outputs'][3]['continue'])
        self.assertEqual([e['event'] for e in self.queued()].count('Stop'), 3)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_external_bridge_requires_explicit_root_and_never_injects_companion(self):
        project = self.base / 'Projects' / 'Example'; project.mkdir(parents=True)
        steps = [dict(event='session_start'), dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima')),
                 dict(event='tool_result', payload=dict(toolName='write', input={})), dict(event='session_shutdown')]
        flags = {'beyin-project-root': str(project.parent)}
        result = self.drive(steps, cwd=project, flags=flags)
        text = result['outputs'][1]['message']['content']
        self.assertIn('Beyin bridge active.', text)  # bootstrap text of #500 (PR #505)
        self.assertIn('harness=pi', text)
        self.assertNotIn('notes/klima.md', text)
        self.assertNotIn('PRIVATE_PI_SENTINEL', text)
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), ['SessionEnd', 'SessionStart'])
        self.assertEqual({e['project'] for e in events}, {'Example'})
        expected = hashlib.sha256(json.dumps([str(project), 'pi-1']).encode()).hexdigest()[:24]
        self.assertEqual({e['session'] for e in events}, {expected})
        self.assertIn('Receipt session=' + expected, text)
        other_vault = project / 'other'; other_vault.mkdir()
        (other_vault / '.beyin-runtime.json').write_text('{}')
        result = self.drive(steps, cwd=other_vault, flags=flags)
        self.assertTrue(all(o is None for o in result['outputs']))
        self.assertEqual(len(self.queued()), 2, 'Another installed vault owns its events')

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_external_bridge_supports_reference_roots_budget_and_event_controls(self):
        roots = [self.base / 'First Projects', self.base / 'Second Projects']
        for root in roots:
            root.mkdir()
        project = roots[1] / 'Example'
        project.mkdir()
        steps = [dict(event='session_start'),
                 dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima')),
                 dict(event='session_before_compact'),
                 dict(event='agent_before_settle', payload=dict(outcome='completed', entries=[], context={'canContinue': True})),
                 dict(event='session_shutdown')]
        flags = {'beyin-project-roots': json.dumps(list(map(str, roots))),
                 'beyin-bridge-context-chars': '0', 'beyin-bridge-events': 'SessionStart,SessionEnd'}
        result = self.drive(steps, cwd=project, flags=flags)
        self.assertTrue(all(o is None for o in result['outputs']))
        self.assertEqual(sorted(e['event'] for e in self.queued()), ['SessionEnd', 'SessionStart'])
        flags['beyin-bridge-events'] = 'SessionEnd'
        self.drive(steps, cwd=project, flags=flags)
        self.assertEqual(len(self.queued()), 3)
        for invalid in ({'beyin-project-roots': '["relative"]'}, {'beyin-project-roots': 'not-json'},
                        {'beyin-bridge-context-chars': '4001'}, {'beyin-bridge-context-chars': '-1'},
                        {'beyin-bridge-events': 'UserPromptSubmit'}, {'beyin-bridge-events': ''}):
            result = self.drive(steps, cwd=project, flags={**flags, **invalid})
            self.assertTrue(all(o is None for o in result['outputs']))
        self.assertEqual(len(self.queued()), 3, 'Invalid bridge configuration must not broaden access')

    @unittest.skipUnless(BUN and os.environ.get('PI_TEST_PACKAGE'), 'set PI_TEST_PACKAGE to an installed Pi 1.3 package for the offline host check')
    def test_actual_pi_loader_and_boundary_runner(self):
        self.assertEqual(self.cli('preferences', '--session-goal', 'on').returncode, 0)
        result = subprocess.run([BUN, 'run', str(ROOT / 'tests/fixtures/v3/pi-runner.ts')],
                                env=dict(self.env, PI_PACKAGE=os.environ['PI_TEST_PACKAGE'], TEST_VAULT=str(self.vault)),
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['extension_errors'], 0)

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_transport_rejects_malformed_output_nonzero_exit_and_timeout(self):
        steps = [dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima'))]
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        for stub in ("print('not-json')", 'raise SystemExit(1)', 'import time; time.sleep(60)'):
            hook.write_text(stub + '\n', encoding='utf-8')
            self.assertEqual(self.drive(steps)['outputs'], [None])

    @unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
    def test_alias_and_broken_transport(self):
        steps = [dict(event='session_start'), dict(event='before_agent_start', payload=dict(messageType='user', prompt='klima'))]
        alias = self.base / 'alias'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError:
            pass  # Windows without symlink permission still exercises transport failures.
        else:
            result = self.drive(steps, cwd=alias)
            self.assertIn('Receipt session=', result['outputs'][1]['message']['content'])
        result = self.drive(steps, BEYIN_PYTHON=str(self.base / 'missing-python'))
        self.assertEqual(result['outputs'], [None, None])
        locator = self.vault / '.beyin-runtime.json'
        for broken in ('not json', '[]', '{"state":"relative"}'):
            locator.write_text(broken, encoding='utf-8')
            self.assertEqual(self.drive(steps)['keys'], [])


class PiBridgeEditWindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(ScratchDirectory(prefix='beyin-pi-bridge-edit-')))
        self.vault = self.tmp / 'Vault'
        self.state = self.tmp / 'state'
        self.project = self.tmp / 'Projects' / 'ExternalApp'
        self.vault.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.project.mkdir(parents=True)
        (self.vault / 'beyin.py').write_text('# stub\n', encoding='utf-8')
        self.bridge_script = ROOT / 'template/.claude/scripts/beyin_v3_bridge.py'
        self.env = isolated_env(self.tmp / 'home')

    def _run_bridge(self, harness, payload, events=None):
        args = ['--vault', str(self.vault), '--state', str(self.state),
                '--harness', harness, '--project-root', str(self.project.parent)]
        for event in (events or ()):
            args.extend(['--event', event])
        return as_text(run_here(self.bridge_script, args, self.vault, self.env, payload=payload))

    def test_handled_events_includes_post_tool_use_for_pi_with_stop(self):
        scripts = str(ROOT / 'template/.claude/scripts')
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import beyin_v3_bridge as bridge
        self.assertIn('PostToolUse', bridge.handled_events('pi', bridge.EVENTS))
        self.assertNotIn('PostToolUse', bridge.handled_events('pi', ('SessionStart', 'SessionEnd')))
        self.assertIn('PostToolUse', bridge.handled_events('claude', bridge.EVENTS))
        self.assertIn('PostToolUse', bridge.handled_events('codex', bridge.EVENTS))
        self.assertIn('PostToolUse', bridge.handled_events('antigravity', ('SessionStart', 'Stop')))

    def test_pi_external_bridge_post_tool_use_triggers_stop_receipt_reminder(self):
        edited_file = str(self.project / 'app.py')
        base = {'session_id': 'pi-ext-edit-1', 'cwd': str(self.project)}
        self.assertEqual(self._run_bridge('pi', dict(base, hook_event_name='SessionStart')).returncode, 0)
        edit = self._run_bridge('pi', dict(base, hook_event_name='PostToolUse', tool_name='edit',
                                         tool_input={'path': edited_file}))
        self.assertEqual(edit.returncode, 0, edit.stderr)
        self.assertEqual(json.loads(edit.stdout), {})
        stop = self._run_bridge('pi', dict(base, hook_event_name='Stop'))
        self.assertEqual(stop.returncode, 0, stop.stderr)
        body = json.loads(stop.stdout)
        self.assertEqual(body.get('decision'), 'block', f'expected Stop receipt reminder, got: {body!r}')
        self.assertIn('receipt', body.get('reason', '').lower())

    def test_kaydetme_in_an_external_project_asks_for_no_receipt(self):
        base = {'session_id': 'pi-ext-optout-1', 'cwd': str(self.project)}
        for payload in ({'hook_event_name': 'SessionStart'},
                        {'hook_event_name': 'UserPromptSubmit', 'prompt': '[kaydetme] fix app.py'},
                        {'hook_event_name': 'PostToolUse', 'tool_name': 'edit',
                         'tool_input': {'path': str(self.project / 'app.py')}},
                        {'hook_event_name': 'Stop'}):
            result = self._run_bridge('pi', dict(base, **payload))
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})

    def test_pi_external_bridge_ignores_post_tool_use_without_stop_event(self):
        edited_file = str(self.project / 'app.py')
        base = {'session_id': 'pi-ext-no-stop-1', 'cwd': str(self.project)}
        events = ('SessionStart', 'SessionEnd')
        self.assertEqual(self._run_bridge('pi', dict(base, hook_event_name='SessionStart'), events=events).returncode, 0)
        edit = self._run_bridge('pi', dict(base, hook_event_name='PostToolUse', tool_name='write',
                                         tool_input={'path': edited_file}), events=events)
        self.assertEqual(edit.returncode, 0, edit.stderr)
        self.assertEqual(json.loads(edit.stdout), {})
        reminders_dir = self.state / 'receipt-reminders'
        self.assertEqual(list(reminders_dir.glob('*.edited')) if reminders_dir.is_dir() else [], [])


RELEASED_3_12_RECEIPT_HARNESSES = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'manual')


def released_3_12_accepts(metadata):
    return metadata.get('harness', 'manual') in RELEASED_3_12_RECEIPT_HARNESSES


class PiReceiptCompatTest(unittest.TestCase):
    def setUp(self):
        scripts = str(ROOT / 'template/.claude/scripts')
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        from beyin_v3_hook import drain_queue
        from beyin_v3_projections import receipt_coverage
        from beyin_v3_sync import SyncEngine, _hash, parse, render
        self._drain_queue = drain_queue
        self._receipt_coverage = receipt_coverage
        self._SyncEngine, self._hash, self._parse, self._render = SyncEngine, _hash, parse, render
        self.base = Path(self.enterContext(ScratchDirectory(prefix='v3-pi-receipt-')))
        self.vault = self.base / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/sonuç.md').write_text('Pi sonucu için kaynak not.\n', encoding='utf-8')
        self.state = self.base / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def source(self, event_id):
        return self.vault / 'receipts' / (self._hash(event_id) + '.md')

    def payloads(self, state):
        db = sqlite3.connect(state / 'memory.sqlite3')
        try:
            return {row[0]: json.loads(row[1]) for row in db.execute('SELECT id, payload FROM receipts')}
        finally:
            db.close()

    def test_pi_receipt_source_uses_a_harness_released_3_12_accepts(self):
        result = self.engine.receipt('pi-ev', 'Pi işi bitti.', ['notes/sonuç.md'], 'pi', session='pisess01')
        self.assertEqual(result['status'], 'succeeded')
        metadata, body = self._parse(self.source('pi-ev').read_text(encoding='utf-8'))
        self.assertTrue(released_3_12_accepts(metadata), metadata)
        self.assertEqual((metadata['harness'], metadata['client']), ('manual', 'pi'))
        self.assertEqual(body, 'Pi işi bitti.\n')
        payload = self.payloads(self.state)['pi-ev']
        self.assertEqual((payload['harness'], payload['session']), ('pi', 'pisess01'))
        self.assertNotIn('client', payload)
        for harness in ('claude', 'codex', 'kiro'):
            self.engine.receipt('ev-' + harness, 'Sonuç.', ['notes/sonuç.md'], harness)
            metadata, _ = self._parse(self.source('ev-' + harness).read_text(encoding='utf-8'))
            self.assertEqual(metadata['harness'], harness)
            self.assertNotIn('client', metadata, 'Known clients keep the released format byte for byte')

    def test_fresh_state_rebuild_keeps_pi_attribution_and_replay_is_idempotent(self):
        self.engine.receipt('pi-ev', 'Pi işi bitti.', ['notes/sonuç.md'], 'pi', session='pisess01')
        written = self.source('pi-ev').read_bytes()
        fresh_state = self.base / 'fresh-state'
        fresh = self._SyncEngine(self.vault, fresh_state)
        result = fresh.sync()
        self.assertNotEqual(result.get('status'), 'degraded', result)
        self.assertEqual(result.get('warnings', []), [])
        payload = self.payloads(fresh_state)['pi-ev']
        self.assertEqual((payload['harness'], payload['session']), ('pi', 'pisess01'))
        for engine in (self.engine, fresh, self._SyncEngine(self.vault, self.base / 'adopting-state')):
            again = engine.receipt('pi-ev', 'Pi işi bitti.', ['notes/sonuç.md'], 'pi', session='pisess01')
            self.assertEqual(again['status'], 'succeeded')
        self.assertEqual(self.source('pi-ev').read_bytes(), written)

    def write_source(self, event_id, metadata):
        path = self.source(event_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {'kind': 'receipt', 'event_id': event_id, **metadata, 'refs': ['notes/sonuç.md'],
                'visibility': 'internal', 'created_at': '2026-11-07T10:00:00+00:00', 'session': 'abc'}
        path.write_bytes(self._render(data, 'Elle yazılmış receipt.\n').encode('utf-8'))
        return path

    def test_receipt_written_with_harness_pi_still_reads(self):
        self.write_source('pi-direct', {'harness': 'pi'})
        result = self.engine.sync()
        self.assertEqual(result.get('warnings', []), [])
        self.assertEqual(self.payloads(self.state)['pi-direct']['harness'], 'pi')

    def test_unknown_client_from_a_newer_writer_stays_manual_and_replays(self):
        path = self.write_source('future', {'harness': 'manual', 'client': 'yeni-istemci'})
        written = path.read_bytes()
        result = self.engine.sync()
        self.assertEqual(result.get('warnings', []), [])
        payload = self.payloads(self.state)['future']
        self.assertEqual((payload['harness'], payload['client']), ('manual', 'yeni-istemci'))
        fresh = self._SyncEngine(self.vault, self.base / 'adopting-state')
        again = fresh.receipt('future', 'Elle yazılmış receipt.', ['notes/sonuç.md'], 'manual')
        self.assertEqual(again['status'], 'succeeded')
        self.assertEqual(path.read_bytes(), written)

    def test_invalid_client_is_reported_not_indexed(self):
        for event_id, client in (('bad-1', 'Pi Agent'), ('bad-2', 3), ('bad-3', '')):
            self.write_source(event_id, {'harness': 'manual', 'client': client})
        result = self.engine.sync()
        self.assertEqual(result.get('status'), 'degraded')
        reasons = {item['source']: item['reason'] for item in result['warnings']}
        self.assertEqual(set(reasons.values()), {'invalid receipt client'})
        self.assertEqual(self.payloads(self.state), {})

    def enqueue(self, harness, session, event, at):
        queue = self.state / 'hook-queue'
        queue.mkdir(parents=True, exist_ok=True)
        (queue / f'{int(at * 1000)}-{os.urandom(4).hex()}.json').write_text(
            json.dumps({'harness': harness, 'event': event, 'session': session, 'at': at}), encoding='utf-8')

    def test_pi_receipt_closes_pi_checkpoint_and_pi_observes_edits(self):
        now = time.time()
        for session, events in (('pi-edit', ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')),
                                ('pi-read', ('SessionStart', 'UserPromptSubmit', 'Stop'))):
            for offset, event in enumerate(events):
                self.enqueue('pi', session, event, now - 60 + offset)
        self._drain_queue(self.vault, self.state)
        self.engine.receipt('pi-close', 'Pi düzenlemesi kaydedildi.', ['notes/sonuç.md'], 'pi', session='pi-edit')
        with self.engine.store._connect() as db:
            coverage = self._receipt_coverage(db, now=time.time(), state=self.state)
        self.assertEqual((coverage['total'], coverage['covered'], coverage['missing']), (2, 1, 1))
        self.assertEqual(coverage['no_observed_edit'], 1)
        self.assertEqual(coverage['missing_no_observed_edit'], 1)


if __name__ == '__main__':
    unittest.main()
