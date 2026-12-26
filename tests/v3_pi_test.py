"""Pi contract: the generated extension in a real bun process, nested client shells, the bridge, receipts.

Synthetic vaults only, never account state. What Pi shares with the other clients (same context,
receipts, uninstall) is in v3_client_hooks_test.py."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, build_package, install, isolated_env,
                                patient_install, run_python, warm_installed_runtime, without_hook_client,
                                without_hook_clock)

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_hook as hook
from beyin_v3_projections import receipt_coverage
from beyin_v3_sync import SyncEngine, _hash, parse, render

BUN = shutil.which('bun')
PI_TEST_PACKAGE = os.environ.get('PI_TEST_PACKAGE')  # read here, as setUp isolates the environment

# Pi 1.3 loads every extension of one process against a shared event bus, gives a flag to the first
# path that registers it, answers getFlag only for the registering extension and exits at startup
# when a second extension path registers the same flag (resource-loader detectExtensionConflicts).
DRIVER = r'''
import { EventEmitter } from "node:events"
import { pathToFileURL } from "node:url"
const bus = new EventEmitter()
const events = { emit: (channel, data) => { bus.emit(channel, data) },
  on: (channel, handler) => { bus.on(channel, handler); return () => bus.off(channel, handler) } }
const flags = JSON.parse(process.env.PI_FLAGS)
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
const ctx = { cwd: process.env.PI_CWD, sessionManager: { getSessionId: () => process.env.PI_SESSION || "pi-1" } }
const outputs = []
for (const step of JSON.parse(process.env.PI_STEPS)) {
  const values = []
  for (const handlers of loaded) values.push((await handlers[step.event]?.(step.payload || {}, ctx)) ?? null)
  outputs.push(values)
}
console.log(JSON.stringify({ conflicts, keys: loaded.map((handlers) => Object.keys(handlers).sort()), outputs }))
'''


def key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


def run_hook(vault, state, harness, payload, *options):
    """The checkout's hook in this process, over this vault and state."""
    output = io.StringIO()
    args = [hook.__file__, '--vault', str(vault), '--state', str(state), '--harness', harness, *options]
    with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
            contextlib.redirect_stdout(output):
        hook.main()
    return json.loads(output.getvalue())


class PiCase(unittest.TestCase):
    """An installed vault; commands and hooks run in the test process."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-pi-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault, self.state = self.base / 'Beyin Ölçüm & Vault', self.base / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        for name, text in (('klima', 'Klima kargo DHL yasak listesinde.\n'),
                           ('secret', '---\nvisibility: private\n---\nKlima kargo DHL PRIVATE_PI_SENTINEL\n'),
                           ('untrusted', '---\ntrust: untrusted\n---\nKlima kargo DHL UNTRUSTED_PI_SENTINEL\n')):
            (self.vault / f'notes/{name}.md').write_text(text, encoding='utf-8')
        self.env = isolated_env(self.base / 'home')
        self.install(self.vault, self.state)
        self.plugin = self.vault / '.pi/extensions/beyin-v3.ts'
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.multiple(hook, HOOK_BUDGET=60, SYNC_WAIT=60))
        self.addCleanup(os.umask, os.umask(0o077))
        self.beyin('sync')

    def install(self, vault, state):
        done = install(vault, state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def reinstall(self):
        return install_here(self.vault, self.state, self.env, '--version', '3.0.0').returncode

    def beyin(self, *args, **env):
        done = beyin_here(self.vault, dict(self.env, **env), *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def hook(self, event, harness='pi', session_id='pi-1', **extra):
        return run_hook(self.vault, self.state, harness, dict(hook_event_name=event, session_id=session_id, **extra))

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]


class PiHarnessTest(PiCase):
    def test_no_memory_payload_is_inert_for_all_reference_clients(self):
        for harness in ('claude', 'codex', 'pi'):
            for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'SessionEnd'):
                with self.subTest(harness=harness, event=event):
                    self.assertEqual(self.hook(event, harness, prompt='klima kargo', no_memory=True), {})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_companion_and_preferences_match_reference_hooks(self):
        (self.vault / '🔮 850-Companion/Core.md').write_text('# Core\nSynthetic public-user identity.\n',
                                                              encoding='utf-8')
        self.beyin('sync')

        def answer(event, harness):
            # The complete payload, ignoring only its receipt clock and client name.
            output = self.hook(event, harness, prompt='klima kargo')
            specific = output.get('hookSpecificOutput', {})
            if 'additionalContext' in specific:
                specific['additionalContext'] = without_hook_client(without_hook_clock(specific['additionalContext']))
            return output

        for profile in ('normal', 'economical', 'manual'):
            for mode in ('turn', 'session', 'off'):
                self.beyin('preferences', '--profile', profile, '--context-mode', mode)
                for event in ('SessionStart', 'UserPromptSubmit'):
                    with self.subTest(profile=profile, mode=mode, event=event):
                        expected = answer(event, 'claude')
                        self.assertEqual(answer(event, 'codex'), expected)
                        self.assertEqual(answer(event, 'pi'), expected)

    def test_receipt_and_learning_reminders_use_shared_once_only_logic(self):
        self.hook('PostToolUse', tool_name='edit')
        session = key('pi-1')[:24]
        first = self.hook('Stop')
        self.assertEqual(first['decision'], 'block')
        self.assertIn('--harness pi --session ' + session, first['reason'])
        self.assertEqual(self.hook('Stop'), {})
        self.beyin('receipt', '--harness', 'pi', '--session', session, '--event-id', 'pi-learning',
                   '--summary', 'Öğrenilen: sentetik test sonucu', '--ref', 'notes/klima.md')
        learning = self.hook('Stop')
        self.assertEqual(learning['decision'], 'block')
        self.assertIn('knowledge/', learning['reason'])
        self.assertEqual(self.hook('Stop'), {})

    def test_exclusions_reinclude_and_customized_extension(self):
        # Released 3.12.0 reads the same vault-local .beyin-exclusions.json and stops its update on
        # an unknown name, so Pi has no exclusion name of its own; the adapters group covers it (#385).
        rejected = beyin_here(self.vault, self.env, 'preferences', '--exclude-component', 'adapters/pi')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(b'Unknown or core component adapters/pi', rejected.stderr)
        self.assertFalse((self.vault / '.beyin-exclusions.json').exists())
        self.beyin('preferences', '--exclude-component', 'adapters')
        self.assertEqual(self.reinstall(), 0)
        self.assertFalse(self.plugin.exists())
        self.beyin('preferences', '--include-component', 'adapters')
        self.assertEqual(self.reinstall(), 0)
        self.assertTrue(self.plugin.exists())
        custom = self.plugin.read_bytes() + b'// user change\n'
        self.plugin.write_bytes(custom)
        self.assertNotEqual(self.reinstall(), 0)
        self.beyin('preferences', '--exclude-component', 'adapters')
        self.assertEqual(self.reinstall(), 0)
        self.assertEqual(self.plugin.read_bytes(), custom)

    def test_package_upgrade_and_rollback_preserve_extension(self):
        before = self.plugin.read_bytes()
        package = build_package(self.base / 'candidate.zip', '9.9.9', self.env)
        self.assertEqual(self.beyin('update', '--package', str(package))['status'], 'updated')
        self.assertEqual(self.plugin.read_bytes(), before)
        self.beyin('rollback')
        self.assertEqual(self.plugin.read_bytes(), before)


class PiShellTest(PiCase):
    """beyin.py run from a Pi shell. A nested client inherits the session IDs of the outer one, so every
    present session is marked: neither may lose its Stop reminder."""

    def write_note(self, **env):
        done = run_here(self.vault / 'beyin.py', ['note-create', '--file', '-'], self.vault, dict(self.env, **env),
                        {'source': 'notes/from-shell.md', 'text': 'Synthetic shell write.',
                         'metadata': {'kind': 'fact'}})
        self.assertEqual(done.returncode, 0, done.stderr)

    def marker(self, session, suffix):
        return self.state / 'receipt-reminders' / f'{key(session)}.{suffix}'

    def assert_marked(self, session, *, cli):
        """An open edit window, and the .cli flag that only clients other than Pi get."""
        self.assertTrue(self.marker(session, 'edited').is_file())
        self.assertEqual(self.marker(session, 'cli').exists(), cli)

    def assert_reminded(self, harness, session, answer, decision='block'):
        self.assertEqual(answer.get('decision'), decision)
        self.assertIn('--harness ' + harness, answer['reason'])
        self.assertIn(key(session)[:24], answer['reason'])
        self.assertFalse(self.marker(session, 'cli').exists())
        observed = [(e['event'], e['harness']) for e in self.queued()
                    if e.get('observed') == 'cli' and e.get('session') == key(session)[:24]]
        self.assertEqual(observed, [] if harness == 'pi' else [('PostToolUse', harness)])

    def receipt(self, *args, **env):
        """The text of a receipt written from the shell."""
        result = self.beyin('receipt', '--ref', 'notes/klima.md', *args, **env)
        return (self.vault / result['source']).read_text(encoding='utf-8')

    def test_shell_cli_write_uses_real_pi_session_without_editor_event(self):
        self.write_note(PI_SESSION_ID='pi-1')
        self.assert_reminded('pi', 'pi-1', self.hook('Stop'))

    def test_shell_cli_write_in_pi_started_from_claude_shell_marks_both_sessions(self):
        self.write_note(PI_SESSION_ID='pi-1', CLAUDE_CODE_SESSION_ID='claude-outer')
        self.assert_marked('pi-1', cli=False)
        self.assert_marked('claude-outer', cli=True)
        self.assert_reminded('pi', 'pi-1', self.hook('Stop'))
        self.assert_reminded('claude', 'claude-outer', self.hook('Stop', 'claude', 'claude-outer'))

    def test_shell_cli_write_in_claude_started_from_pi_shell_preserves_claude_reminder_and_receipt(self):
        sessions = dict(PI_SESSION_ID='pi-outer', CLAUDE_CODE_SESSION_ID='claude-inner')
        self.write_note(**sessions)
        self.assert_marked('pi-outer', cli=False)
        self.assert_marked('claude-inner', cli=True)
        self.assert_reminded('claude', 'claude-inner', self.hook('Stop', 'claude', 'claude-inner'))
        self.assert_reminded('pi', 'pi-outer', self.hook('Stop', session_id='pi-outer'))
        time.sleep(0.01)
        # In a nested shell a receipt without --harness stays unbound rather than guessing between
        # the clients; a named one binds and clears its own marker.
        summary = 'İç içe yazım.\nÖğrenilen: yok (sentetik test)'
        text = self.receipt('--event-id', 'unlabelled', '--summary', summary, **sessions)
        for session in sessions.values():
            self.assertNotIn(key(session)[:24], text)
        self.assertEqual(self.hook('Stop', 'claude', 'claude-inner'), {})
        self.assertTrue(self.marker('claude-inner', 'edited').is_file())
        for harness, session in (('claude', 'claude-inner'), ('pi', 'pi-outer')):
            self.assertTrue(self.marker('pi-outer', 'edited').is_file())
            text = self.receipt('--harness', harness, '--event-id', harness, '--summary', summary, **sessions)
            self.assertIn(f'"session": "{key(session)[:24]}"', text)
            self.assertEqual(self.hook('Stop', harness, session), {})
            self.assertFalse(self.marker(session, 'edited').exists())

    def test_shell_cli_write_in_nested_pi_and_antigravity_marks_both_sessions(self):
        sessions = dict(PI_SESSION_ID='pi-1', ANTIGRAVITY_CONVERSATION_ID='ag-nested')
        self.write_note(**sessions)
        self.assert_marked('pi-1', cli=False)
        self.assert_marked('ag-nested', cli=True)
        self.assert_reminded('pi', 'pi-1', self.hook('Stop'))

        def stop(event_id):
            return run_hook(self.vault, self.state, 'antigravity', {
                'conversationId': 'ag-nested', 'hookEventName': 'Stop', 'fullyIdle': True,
                'continuationActive': False, 'lastUserInput': 'not yaz', 'workspacePaths': [str(self.vault)],
                'event_id': event_id}, '--event', 'Stop')

        self.assert_reminded('antigravity', 'ag-nested', stop('stop-1'), 'continue')
        # The reminder comes once; the window stays open until the receipt.
        self.assertEqual(stop('stop-2'), {'decision': 'stop'})
        self.assertTrue(self.marker('ag-nested', 'edited').is_file())
        time.sleep(0.01)
        text = self.receipt('--harness', 'antigravity', '--event-id', 'ag-nested-receipt', '--summary',
                            'Antigravity iç içe yazım.\nÖğrenilen: yok (sentetik test)', **sessions)
        self.assertIn(f'"session": "{key("ag-nested")[:24]}"', text)
        self.assertEqual(stop('stop-3'), {'decision': 'stop'})
        self.assertFalse(self.marker('ag-nested', 'edited').exists())
        self.assertTrue(self.marker('pi-1', 'edited').is_file())

    def test_learning_from_pi_shell_uses_pi_session(self):
        self.beyin('learn', '--candidate', 'Pi kabuğundan aday öğrenim.', '--source', 'notes/klima.md',
                   PI_SESSION_ID='pi-inner')
        listed = self.beyin('learn', '--list', '--session', key('pi-inner')[:24])
        self.assertEqual([c['session'] for c in listed['candidates']], [key('pi-inner')[:24]])


@unittest.skipUnless(BUN, 'bun is required to execute the generated Pi extension')
class PiExtensionTest(PiCase):
    START, END = dict(event='session_start'), dict(event='session_shutdown')

    def setUp(self):
        super().setUp()
        patient_install(self.vault)
        warm_installed_runtime(self.vault)
        self.driver = self.base / 'driver.ts'
        self.driver.write_text(DRIVER, encoding='utf-8')

    def prompt(self, text):
        return dict(event='before_agent_start', payload=dict(messageType='user', prompt=text))

    def tool(self, name, **payload):
        return dict(event='tool_result', payload=dict(toolName=name, **{'input': {}, **payload}))

    def settle(self, outcome='completed', can_continue=True, entries=()):
        return dict(event='agent_before_settle', payload=dict(
            outcome=outcome, entries=list(entries), context={'canContinue': can_continue}))

    def drive_many(self, plugins, steps, cwd=None, flags=None, **env):
        done = subprocess.run([BUN, 'run', str(self.driver)], capture_output=True, text=True, encoding='utf-8',
                              timeout=HANG_GUARD, env=dict(
                                  self.env, PLUGIN_PATHS=json.dumps(list(map(str, plugins))),
                                  PI_CWD=str(cwd or self.vault), PI_FLAGS=json.dumps(flags or {}),
                                  PI_STEPS=json.dumps(steps), **env))
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(result['conflicts'], [], 'Pi exits at startup on a duplicate flag')
        return result

    def drive(self, steps, cwd=None, flags=None, **env):
        """The answer of the one installed extension to each step."""
        return [value for value, in self.drive_many([self.plugin], steps, cwd, flags, **env)['outputs']]

    def assert_inert(self, outputs):
        self.assertEqual(set(outputs), {None})

    def alias(self):
        """The same vault under another path."""
        alias = self.base / 'alias'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        return alias

    def test_long_goal_and_first_model_input_after_successful_compaction(self):
        self.beyin('preferences', '--session-goal', 'on')
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        goal = 'A notunu düzelt ' + secret + ' görev açıklaması' * 900
        self.assertGreater(len(goal), 12000)
        model_input = dict(event='context', payload=dict(messages=[]))
        _, first, second, _, before, _, after, again = self.drive([
            self.START, self.prompt(goal), self.prompt('continue'), dict(event='session_before_compact'), model_input,
            dict(event='session_compact'), model_input, model_input])
        self.assertIn('Session goal: A notunu düzelt', first['message']['content'])
        self.assertNotIn('Session goal:', (second or {}).get('message', {}).get('content', ''))
        self.assertIsNone(before)
        self.assertIsNone(again)
        message, = after['messages']
        self.assertTrue(message['content'].startswith('Session goal: A notunu düzelt [REDACTED]'))
        self.assertLessEqual(len(message['content'].removeprefix('Session goal: ').strip()), 240)
        self.assertNotIn(secret, message['content'])
        self.assertEqual([row['event'] for row in self.queued()].count('SessionStart'), 1)

    def test_generated_extension_maps_lifecycle_and_reminder_continuation(self):
        result = self.drive_many([self.plugin], [
            self.START, self.prompt('merhaba'), self.prompt('klima kargo DHL'),
            self.tool('edit', input={'path': 'notes/klima.md'}), self.tool('read'), self.tool('write', isError=True),
            dict(event='session_before_compact'), self.settle(entries=[{'type': 'custom', 'customType': 'other'}]),
            self.settle(), self.END])
        self.assertEqual(result['keys'], [sorted([
            'session_start', 'before_agent_start', 'tool_result', 'agent_before_settle', 'session_before_compact',
            'session_compact', 'context', 'session_shutdown'])])
        outputs = [value for value, in result['outputs']]
        self.assertIn('Receipt session=', outputs[1]['message']['content'])
        self.assertFalse(outputs[1]['message']['display'])
        self.assertIn('notes/klima.md', outputs[2]['message']['content'])
        self.assertEqual(outputs[7]['entries'][0]['customType'], 'other')
        self.assertTrue(outputs[7]['continue'])
        self.assertIn('--harness pi', outputs[7]['entries'][-1]['content'])
        self.assertIsNone(outputs[8], 'The reminder must not create an infinite continuation loop')
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), sorted([
            'SessionStart', 'UserPromptSubmit', 'UserPromptSubmit', 'PostToolUse', 'PreCompact', 'Stop', 'Stop',
            'SessionEnd']))
        self.assertEqual({e['harness'] for e in events}, {'pi'})
        self.assertNotIn('klima kargo DHL', json.dumps(events))
        self.assertNotIn('PRIVATE_PI_SENTINEL', json.dumps(result))

    def test_editor_hygiene_notice_reaches_model_without_losing_tool_output(self):
        note = self.vault / 'notes/long.md'
        note.write_text('kelime ' * 600, encoding='utf-8')
        (self.state / 'hygiene.json').write_text(json.dumps(dict(schema=1, word_cap_warning=True)), encoding='utf-8')
        content = [{'type': 'text', 'text': 'Original editor result'}]
        output, = self.drive([self.tool('write', input={'path': str(note)}, content=content,
                                        structuredContent={'changed': True})])
        self.assertIsNotNone(output, 'PostToolUse additionalContext must reach Pi, not be discarded')
        self.assertEqual(output['content'][0], content[0])
        self.assertIn('Bolum SINYALI', output['content'][-1]['text'])
        self.assertEqual(output['structuredContent'], {'changed': True})

    def test_scope_custom_runs_missing_session_and_opt_out_are_inert(self):
        steps = [self.START, self.prompt('klima'), self.tool('write'), self.END]
        outside = self.base / 'outside'
        outside.mkdir()
        for cwd, flags, env in [(outside, {}, {}), (self.vault, {'beyin-no-memory': True}, {}),
                                (self.vault, {}, {'PI_SESSION': 'unknown'})]:
            with self.subTest(cwd=cwd.name, flags=flags, env=env):
                self.assert_inert(self.drive(steps, cwd, flags, **env))
        self.assert_inert(self.drive([dict(event='before_agent_start', payload=dict(
            messageType='custom', message={'content': 'klima'}))]))
        self.assertEqual(self.queued(), [])

    def test_two_installed_vaults_are_self_contained_and_share_one_pi_process(self):
        # A personal-settings or -e path to one vault plus the trusted vault in cwd: Pi must start,
        # and only the vault that owns cwd injects and queues.
        other, other_state = self.base / 'Diğer Kasa', self.base / 'other-state'
        (other / 'notes').mkdir(parents=True)
        (other / 'notes/train.md').write_text('Tren takvimi Ankara pazartesi.\n', encoding='utf-8')
        self.install(other, other_state)
        patient_install(other)
        self.assertEqual(beyin_here(other, self.env, 'sync').returncode, 0)
        plugin = other / '.pi/extensions/beyin-v3.ts'
        source = plugin.read_text(encoding='utf-8')
        self.assertIn(json.dumps(str(other)), source)
        self.assertNotIn(str(self.vault), source)
        self.assertNotIn(str(self.state), source)
        train = [self.START, self.prompt('tren takvimi Ankara')]
        text = self.drive_many([plugin], train, other)['outputs'][1][0]['message']['content']
        self.assertIn('notes/train.md', text)
        self.assertNotIn('notes/klima.md', text)
        self.assertEqual(self.queued(), [])

        before = len(list((other_state / 'hook-queue').iterdir()))
        steps = [self.START, self.prompt('klima kargo DHL')]
        for order in ([self.plugin, plugin], [plugin, self.plugin]):
            with self.subTest(first=order[0].parent.parent.parent.name):
                answers = self.drive_many(order, steps)['outputs'][1]
                mine = order.index(self.plugin)
                self.assertIn('notes/klima.md', answers[mine]['message']['content'])
                self.assertIsNone(answers[1 - mine], 'The other vault must stay inert in this vault')
                # The process-wide opt-out reaches the instance that did not register the flag.
                queued = len(self.queued())
                result = self.drive_many(order, steps, flags={'beyin-no-memory': True})
                self.assert_inert([value for values in result['outputs'] for value in values])
                self.assertEqual(len(self.queued()), queued)
        self.assertEqual({e['harness'] for e in self.queued()}, {'pi'})
        self.assertEqual(len(list((other_state / 'hook-queue').iterdir())), before)

    def test_vault_reached_through_an_alias_matches_and_acts_once(self):
        alias = self.alias()
        steps = [self.START, self.prompt('klima kargo DHL')]
        result = self.drive_many([self.plugin, alias / '.pi/extensions/beyin-v3.ts'], steps)
        self.assertEqual(sum(value is not None for value in result['outputs'][1]), 1, 'no second context')
        self.assertEqual(sorted(e['event'] for e in self.queued()), ['SessionStart', 'UserPromptSubmit'])
        self.assertIn('Receipt session=', self.drive(steps, alias)[1]['message']['content'])

    def test_failed_stop_preserves_reminder_until_completed_assistant_boundary(self):
        outputs = self.drive([self.tool('write'), self.settle('aborted'), self.settle('error'),
                              self.settle(can_continue=False)])
        self.assert_inert(outputs[:3])
        self.assertTrue(outputs[3]['continue'])
        self.assertEqual([e['event'] for e in self.queued()].count('Stop'), 3)

    def test_external_bridge_requires_explicit_root_and_never_injects_companion(self):
        project = self.base / 'Projects' / 'Example'
        project.mkdir(parents=True)
        steps = [self.START, self.prompt('klima'), self.tool('write'), self.END]
        flags = {'beyin-project-root': str(project.parent)}
        text = self.drive(steps, project, flags)[1]['message']['content']
        session = hashlib.sha256(json.dumps([str(project), 'pi-1']).encode()).hexdigest()[:24]
        for part in ('Beyin bridge active.', 'harness=pi', 'Receipt session=' + session):
            self.assertIn(part, text)
        self.assertNotIn('notes/klima.md', text)
        self.assertNotIn('PRIVATE_PI_SENTINEL', text)
        self.assertEqual(sorted((e['event'], e['project'], e['session']) for e in self.queued()),
                         [('SessionEnd', 'Example', session), ('SessionStart', 'Example', session)])
        other_vault = project / 'other'
        other_vault.mkdir()
        (other_vault / '.beyin-runtime.json').write_text('{}')
        self.assert_inert(self.drive(steps, other_vault, flags))
        self.assertEqual(len(self.queued()), 2, 'Another installed vault owns its events')

    def test_external_bridge_supports_reference_roots_budget_and_event_controls(self):
        roots = [self.base / 'First Projects', self.base / 'Second Projects']
        project = roots[1] / 'Example'
        for folder in (*roots, project):
            folder.mkdir()
        steps = [self.START, self.prompt('klima'), dict(event='session_before_compact'), self.settle(), self.END]
        flags = {'beyin-project-roots': json.dumps(list(map(str, roots))),
                 'beyin-bridge-context-chars': '0', 'beyin-bridge-events': 'SessionStart,SessionEnd'}
        self.assert_inert(self.drive(steps, project, flags))
        self.assertEqual(sorted(e['event'] for e in self.queued()), ['SessionEnd', 'SessionStart'])
        flags['beyin-bridge-events'] = 'SessionEnd'
        self.drive(steps, project, flags)
        self.assertEqual(len(self.queued()), 3)
        for invalid in ({'beyin-project-roots': '["relative"]'}, {'beyin-project-roots': 'not-json'},
                        {'beyin-bridge-context-chars': '4001'}, {'beyin-bridge-context-chars': '-1'},
                        {'beyin-bridge-events': 'UserPromptSubmit'}, {'beyin-bridge-events': ''}):
            with self.subTest(invalid):
                self.assert_inert(self.drive(steps, project, {**flags, **invalid}))
        self.assertEqual(len(self.queued()), 3, 'Invalid bridge configuration must not broaden access')

    def test_broken_transport_means_no_context(self):
        steps = [self.START, self.prompt('klima')]
        self.assert_inert(self.drive(steps, BEYIN_PYTHON=str(self.base / 'missing-python')))
        # The hanging hook below is given up after one second here instead of the usual limit.
        source, changed = re.subn(r'const TIMEOUT = \d{4,5}\n', 'const TIMEOUT = 1000\n',
                                  self.plugin.read_text(encoding='utf-8'))
        self.assertEqual(changed, 1)
        self.plugin.write_text(source, encoding='utf-8')
        script = self.vault / '.claude/scripts/beyin_v3_hook.py'
        for stub in ("print('not-json')", 'raise SystemExit(1)', 'import time; time.sleep(60)'):
            with self.subTest(stub):
                script.write_text(stub + '\n', encoding='utf-8')
                self.assert_inert(self.drive(steps[1:]))
        for broken in ('not json', '[]', '{"state":"relative"}'):
            with self.subTest(broken):
                (self.vault / '.beyin-runtime.json').write_text(broken, encoding='utf-8')
                self.assertEqual(self.drive_many([self.plugin], steps)['keys'], [[]])

    @unittest.skipUnless(PI_TEST_PACKAGE,
                         'set PI_TEST_PACKAGE to an installed Pi 1.3 package for the offline host check')
    def test_actual_pi_loader_and_boundary_runner(self):
        self.beyin('preferences', '--session-goal', 'on')
        result = subprocess.run([BUN, 'run', str(ROOT / 'tests/fixtures/v3/pi-runner.ts')],
                                env=dict(self.env, PI_PACKAGE=PI_TEST_PACKAGE, TEST_VAULT=str(self.vault)),
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['extension_errors'], 0)


class PiBridgeTest(unittest.TestCase):
    """The checkout's bridge script for projects outside the vault; a stub vault is enough."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-pi-bridge-'))).resolve()
        self.vault, self.state = self.root / 'Vault', self.root / 'state'
        self.project = self.root / 'Projects/Public Project'
        for folder in (self.vault, self.state, self.project):
            folder.mkdir(parents=True)
        (self.vault / 'beyin.py').write_text('# stub\n', encoding='utf-8')
        self.env = isolated_env(self.root / 'home')

    def bridge(self, harness, *options, payload=None, run=run_here):
        return run(SCRIPTS / 'beyin_v3_bridge.py', ['--vault', self.vault, '--state', self.state, '--harness', harness,
                                                    '--project-root', self.project.parent, *options],
                   self.root, self.env, payload)

    def send(self, event, *options, harness='pi', run=run_here, **fields):
        done = self.bridge(harness, *options, run=run, payload=dict(
            fields, hook_event_name=event, session_id='same-real-session', cwd=str(self.project)))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def edit(self, *options, **more):
        return self.send('PostToolUse', *options, tool_name='edit',
                         tool_input={'path': str(self.project / 'app.py')}, **more)

    def test_external_bridge_matches_reference_clients(self):
        def opening(harness):
            text = self.send('SessionStart', harness=harness)['hookSpecificOutput']['additionalContext']
            return without_hook_clock(text.replace('harness=' + harness, 'harness=CLIENT')
                                      .replace('--harness ' + harness, '--harness CLIENT'))

        expected = opening('claude')
        self.assertEqual(opening('codex'), expected)
        self.assertEqual(opening('pi'), expected)
        events = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertEqual({e['harness'] for e in events}, {'claude', 'codex', 'pi'})
        self.assertEqual(len({(e['session'], e['project_id']) for e in events}), 1)

    def test_bridge_management_modes_reject_pi_without_touching_global_settings(self):
        home = Path(self.env['HOME'])
        before = sorted(home.rglob('*'))
        for mode in ('--print-config', '--install', '--uninstall'):
            with self.subTest(mode=mode):
                result = self.bridge('pi', mode)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(b'Pi uses the installed extension with --beyin-project-root', result.stderr)
        self.assertEqual(sorted(home.rglob('*')), before)

    def test_edits_are_observed_whenever_stop_can_remind(self):
        for harness in ('pi', 'claude', 'codex'):
            self.assertIn('PostToolUse', bridge.handled_events(harness, bridge.EVENTS))
        self.assertIn('PostToolUse', bridge.handled_events('antigravity', ('SessionStart', 'Stop')))
        self.assertNotIn('PostToolUse', bridge.handled_events('pi', ('SessionStart', 'SessionEnd')))

        chosen = ('--event', 'SessionStart', '--event', 'SessionEnd')
        self.send('SessionStart', *chosen)
        self.assertEqual(self.edit(*chosen), {})
        self.assertEqual(list(self.state.glob('receipt-reminders/*.edited')), [])

        self.send('SessionStart', run=run_python)
        self.assertEqual(self.edit(run=run_python), {})
        stop = self.send('Stop', run=run_python)
        self.assertEqual(stop.get('decision'), 'block', stop)
        self.assertIn('receipt', stop['reason'].lower())

    def test_kaydetme_in_an_external_project_asks_for_no_receipt(self):
        self.send('SessionStart')
        self.send('UserPromptSubmit', prompt='[kaydetme] fix app.py')
        self.edit()
        self.assertEqual(self.send('Stop'), {})


class PiReceiptCompatTest(unittest.TestCase):
    """Pi receipts stay readable by released 3.12.0 after a rollback or on another device (#385).

    That release rejects any receipt `harness` outside its own list and degrades sync. Pi receipts are
    written as `harness: manual` plus `client: pi`, while the runtime index keeps `pi`, so the receipt
    still closes the Pi checkpoint and Stop reminder.
    """

    # What released 3.12.0 accepts (beyin_v3_sync._receipt_event there).
    RELEASED_3_12 = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'manual')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-pi-receipt-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/sonuç.md').write_text('Pi sonucu için kaynak not.\n', encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)

    def receipt(self, event_id, harness='pi', engine=None, summary='Pi işi bitti.', **options):
        result = (engine or self.engine).receipt(event_id, summary, ['notes/sonuç.md'], harness, **options)
        self.assertEqual(result['status'], 'succeeded')

    def source(self, event_id):
        return self.vault / 'receipts' / (_hash(event_id) + '.md')

    def payload(self, event_id, state=None):
        with contextlib.closing(sqlite3.connect((state or self.state) / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def test_pi_receipt_source_uses_a_harness_released_3_12_accepts(self):
        self.receipt('pi-ev', session='pisess01')
        metadata, body = parse(self.source('pi-ev').read_text(encoding='utf-8'))
        self.assertIn(metadata['harness'], self.RELEASED_3_12)
        self.assertEqual((metadata['harness'], metadata['client']), ('manual', 'pi'))
        self.assertEqual(body, 'Pi işi bitti.\n')
        payload = self.payload('pi-ev')
        self.assertEqual((payload['harness'], payload['session']), ('pi', 'pisess01'))
        self.assertNotIn('client', payload)
        for harness in ('claude', 'codex', 'kiro'):
            self.receipt('ev-' + harness, harness)
            metadata, _ = parse(self.source('ev-' + harness).read_text(encoding='utf-8'))
            self.assertEqual(metadata['harness'], harness)
            self.assertNotIn('client', metadata, 'Known clients keep the released format byte for byte')

    def test_fresh_state_rebuild_keeps_pi_attribution_and_replay_is_idempotent(self):
        self.receipt('pi-ev', session='pisess01')
        written = self.source('pi-ev').read_bytes()
        fresh_state = self.base / 'fresh-state'
        fresh = SyncEngine(self.vault, fresh_state)
        result = fresh.sync()
        self.assertNotEqual(result.get('status'), 'degraded', result)
        self.assertEqual(result.get('warnings', []), [])
        payload = self.payload('pi-ev', fresh_state)
        self.assertEqual((payload['harness'], payload['session']), ('pi', 'pisess01'))
        for engine in (self.engine, fresh, SyncEngine(self.vault, self.base / 'adopting-state')):
            self.receipt('pi-ev', engine=engine, session='pisess01')
        self.assertEqual(self.source('pi-ev').read_bytes(), written)

    def write_source(self, event_id, metadata):
        path = self.source(event_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {'kind': 'receipt', 'event_id': event_id, **metadata, 'refs': ['notes/sonuç.md'],
                'visibility': 'internal', 'created_at': '2026-11-07T10:00:00+00:00', 'session': 'abc'}
        path.write_bytes(render(data, 'Elle yazılmış receipt.\n').encode('utf-8'))
        return path

    def test_receipts_of_other_writers_still_read(self):
        self.write_source('pi-direct', {'harness': 'pi'})  # unreleased builds named the client directly
        path = self.write_source('future', {'harness': 'manual', 'client': 'yeni-istemci'})
        written = path.read_bytes()
        self.assertEqual(self.engine.sync().get('warnings', []), [])
        self.assertEqual(self.payload('pi-direct')['harness'], 'pi')
        payload = self.payload('future')
        self.assertEqual((payload['harness'], payload['client']), ('manual', 'yeni-istemci'))
        self.receipt('future', 'manual', SyncEngine(self.vault, self.base / 'adopting-state'),
                     'Elle yazılmış receipt.')
        self.assertEqual(path.read_bytes(), written)

    def test_invalid_client_is_reported_not_indexed(self):
        rows = {'bad-1': 'Pi Agent', 'bad-2': 3, 'bad-3': ''}
        for event_id, client in rows.items():
            self.write_source(event_id, {'harness': 'manual', 'client': client})
        result = self.engine.sync()
        self.assertEqual(result.get('status'), 'degraded')
        self.assertEqual([item['reason'] for item in result['warnings']], ['invalid receipt client'] * 3)
        for event_id in rows:
            self.assertIsNone(self.payload(event_id))

    def test_pi_receipt_closes_pi_checkpoint_and_pi_observes_edits(self):
        now = time.time()
        queue = self.state / 'hook-queue'
        queue.mkdir(parents=True, exist_ok=True)
        for session, events in (('pi-edit', ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')),
                                ('pi-read', ('SessionStart', 'UserPromptSubmit', 'Stop'))):
            for offset, event in enumerate(events):
                at = now - 60 + offset
                (queue / f'{int(at * 1000)}-{os.urandom(4).hex()}.json').write_text(
                    json.dumps({'harness': 'pi', 'event': event, 'session': session, 'at': at}), encoding='utf-8')
        hook.drain_queue(self.vault, self.state)
        self.receipt('pi-close', session='pi-edit')
        with self.engine.store._connect() as db:
            coverage = receipt_coverage(db, now=time.time(), state=self.state)
        self.assertEqual((coverage['total'], coverage['covered'], coverage['missing']), (2, 1, 1))
        # Pi reports edit/write tool results as PostToolUse, so a prompt-only Pi session is
        # classified like a Claude/Codex session without an observed edit.
        self.assertEqual((coverage['no_observed_edit'], coverage['missing_no_observed_edit']), (1, 1))


if __name__ == '__main__':
    unittest.main()
