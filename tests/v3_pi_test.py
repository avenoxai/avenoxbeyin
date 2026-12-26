"""Pi contract tests use synthetic vaults and the generated extension, never account state."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from v3_package_helpers import (ROOT, ScratchDirectory, build_package, install, isolated_env, patient_hook,
                                    patient_install, warm_installed_runtime, without_hook_client,
                                    without_hook_clock)

BUN = shutil.which('bun')
NODE = shutil.which('node')
JS_RUNTIME = BUN or NODE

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
const ctx = { cwd: process.env.PI_CWD, sessionManager: { getSessionId: () => process.env.PI_SESSION || "pi-1" } }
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
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.plugin = self.vault / '.pi/extensions/beyin-v3.ts'
        self.driver = self.base / 'driver.ts'
        self.driver.write_text(DRIVER, encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *map(str, args)],
                              input=stdin, capture_output=True, text=True, encoding='utf-8',
                              cwd=self.vault, env=self.env, timeout=60)

    def hook(self, event, harness='pi', session_id='pi-1', **extra):
        return subprocess.run([sys.executable, str(patient_hook(self.base, self.vault / '.claude/scripts/beyin_v3_hook.py')),
                               '--vault', str(self.vault), '--state', str(self.state), '--harness', harness],
                              input=json.dumps(dict(hook_event_name=event, session_id=session_id, **extra)),
                              capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=30)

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
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), '--uninstall'], env=self.env, capture_output=True)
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
            command = [sys.executable, str(self.vault / '.claude/scripts/beyin_v3_bridge.py'),
                       '--vault', str(self.vault), '--state', str(self.state), '--harness', harness,
                       '--project-root', str(project.parent)]
            result = subprocess.run(command, input=json.dumps(dict(hook_event_name='SessionStart',
                                    session_id='same-real-session', cwd=str(project))), env=self.env,
                                    capture_output=True, text=True, encoding='utf-8', timeout=30)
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
                result = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_bridge.py'),
                                         '--vault', str(self.vault), '--state', str(self.state), '--harness', 'pi',
                                         '--project-root', str(project), mode],
                                        capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=30)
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
            result = subprocess.run(
                [sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'),
                 '--vault', str(self.vault), '--state', str(self.state),
                 '--harness', 'antigravity', '--event', 'Stop'],
                input=json.dumps({'conversationId': 'ag-nested', 'hookEventName': 'Stop',
                                  'fullyIdle': True, 'continuationActive': False,
                                  'lastUserInput': 'not yaz', 'workspacePaths': [str(self.vault)],
                                  'event_id': event_id}),
                capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=30)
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
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.plugin.exists())
        self.assertEqual(self.cli('preferences', '--include-component', 'adapters').returncode, 0)
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        self.assertTrue(self.plugin.exists())
        custom = self.plugin.read_bytes() + b'// user change\n'
        self.plugin.write_bytes(custom)
        self.assertNotEqual(install(self.vault, self.state, self.env).returncode, 0)
        self.assertEqual(self.cli('preferences', '--exclude-component', 'adapters').returncode, 0)
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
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
        installed = install(other, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        patient_install(other)
        (other / 'notes').mkdir()
        (other / 'notes/train.md').write_text('Tren takvimi Ankara pazartesi.\n', encoding='utf-8')
        sync = subprocess.run([sys.executable, str(other / 'beyin.py'), 'sync'], env=env, capture_output=True)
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
        self.assertEqual(install(other, other_state, isolated_env(self.base / 'other-home')).returncode, 0)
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

    @unittest.skipUnless(JS_RUNTIME, 'bun or node is required to execute the generated Pi extension')
    def test_oversized_prompt_is_clipped_preserving_opt_out_and_surrogates(self):
        stub = (
            'import json, sys\n'
            'raw = sys.stdin.read(1_000_000)\n'
            'try:\n'
            '    data = json.loads(raw)\n'
            '    prompt = data.get("prompt", "")\n'
            '    surrogate = any(0xD800 <= ord(c) <= 0xDFFF for c in prompt)\n'
            '    info = {"ok": True, "len": len(prompt), "optout": "[kaydetme]" in prompt or "[nosave]" in prompt, "surrogate": surrogate}\n'
            'except Exception as exc:\n'
            '    info = {"ok": False, "error": type(exc).__name__, "raw_len": len(raw)}\n'
            'print(json.dumps({"hookSpecificOutput": {"additionalContext": json.dumps(info)}}))\n'
        )
        hook_script = self.vault / '.claude/scripts/beyin_v3_hook.py'
        original = hook_script.read_text(encoding='utf-8')
        self.addCleanup(lambda: hook_script.write_text(original, encoding='utf-8'))
        hook_script.write_text(stub, encoding='utf-8')
        driver_src = (
            'import { pathToFileURL } from "node:url"\n'
            'const handlers = {}\n'
            'const pi = {\n'
            '  on: (name, fn) => { handlers[name] = fn },\n'
            '  registerFlag: () => {},\n'
            '  getFlag: () => undefined,\n'
            '}\n'
            'const mod = await import(pathToFileURL(process.env.PLUGIN_PATH).href)\n'
            'mod.default(pi)\n'
            'const ctx = { cwd: process.env.PI_CWD, sessionManager: { getSessionId: () => "pi-clip" } }\n'
            'const cases = [\n'
            '  "a".repeat(1_000_050) + "\\n[kaydetme]",\n'
            '  "a".repeat(1_000_050) + "\\n[nosave]",\n'
            '  "a".repeat(99_999) + "\\u{1F600}" + "b".repeat(50),\n'
            '  "short prompt",\n'
            ']\n'
            'const out = []\n'
            'for (const prompt of cases) {\n'
            '  const res = await handlers.before_agent_start({ messageType: "user", prompt }, ctx)\n'
            '  out.push(res?.message?.content ?? "")\n'
            '}\n'
            'console.log(JSON.stringify(out))\n'
        )
        driver_file = self.base / 'clip-driver.mjs'
        driver_file.write_text(driver_src, encoding='utf-8')
        result = subprocess.run([JS_RUNTIME, str(driver_file)],
                                env=dict(self.env, PLUGIN_PATH=str(self.plugin), PI_CWD=str(self.vault)),
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in json.loads(result.stdout.strip().splitlines()[-1])]
        self.assertTrue(rows[0]['ok'], rows[0])
        self.assertLessEqual(rows[0]['len'], 100_011)
        self.assertTrue(rows[0]['optout'], rows[0])
        self.assertTrue(rows[1]['ok'], rows[1])
        self.assertLessEqual(rows[1]['len'], 100_011)
        self.assertTrue(rows[1]['optout'], rows[1])
        self.assertTrue(rows[2]['ok'], rows[2])
        self.assertEqual(rows[2]['len'], 99_999, 'Must not split UTF-16 surrogate pair at PROMPT_LIMIT')
        self.assertFalse(rows[2]['surrogate'], rows[2])
        self.assertTrue(rows[3]['ok'], rows[3])
        self.assertEqual(rows[3]['len'], len('short prompt'))


if __name__ == '__main__':
    unittest.main()
