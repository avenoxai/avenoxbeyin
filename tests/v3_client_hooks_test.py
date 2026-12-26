"""Clients through their hooks: the shared contract, Kiro, Copilot, Cursor, damaged input, background agents, imports.

Synthetic vaults and recorded client payloads only; no live client."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from v3_hook_reconcile_test import decoded_command
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, build_package, inherited_env, isolated_env,
                                patient_hook, patient_install, run_installer, run_python, without_hook_client,
                                without_hook_clock)

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
import beyin_v3_kiro as kiro
from beyin_v3_sync import SyncEngine

DIRECTORY = '🔮 850-Companion'


def run_main(module, args, raw):
    """A hook script's main() here, with `raw` as its standard input; returns what it printed."""
    output = io.StringIO()
    with patch.object(sys, 'argv', [module.__file__, *map(str, args)]), patch.object(sys, 'stdin', io.StringIO(raw)), \
            contextlib.redirect_stdout(output):
        module.main()
    return output.getvalue()


class InstalledClientCase(unittest.TestCase):
    """A fresh installation per test."""

    def setUp(self):
        temporary = ScratchDirectory(prefix='v3-client-')
        self.addCleanup(temporary.cleanup)
        # Windows TEMP may use an 8.3 alias; the installer persists resolved paths.
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'Deneme & Ölçüm kasası', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        installed = run_installer(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def json(self, name):
        return json.loads((self.vault / name).read_text(encoding='utf-8'))

    def beyin(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def reinstall(self, *options):
        done = install_here(self.vault, self.state, self.env, *options)
        self.assertEqual(done.returncode, 0, done.stderr)

    def hook(self, harness, payload, *options):
        done = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                        ['--vault', self.vault, '--state', self.state, '--harness', harness, *options],
                        self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def registered(self, event):
        """The command that Claude's settings start for an event, and its tool matcher."""
        group, = self.json('.claude/settings.local.json')['hooks'][event]
        handler, = group['hooks']
        return handler['command'], group.get('matcher')

    def start(self, command, payload):
        """Start a registered command as a client does; returns its raw answer."""
        done = subprocess.run(command, shell=True, cwd=self.vault, env=self.env, capture_output=True,
                              input=json.dumps(payload, ensure_ascii=False).encode(), timeout=HANG_GUARD)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def queue(self):
        return [json.loads(path.read_bytes()) for path in (self.state / 'hook-queue').glob('*.json')]


class SharedClientContractTest(InstalledClientCase):
    """What every client adapter has in common with the Claude hooks."""

    def test_every_client_gets_the_context_claude_gets(self):
        patient_install(self.vault)
        self.write('notes/klima.md', 'Klima kargo DHL yasak listesinde.\n')
        self.write('notes/secret.md', '---\nvisibility: private\n---\nKlima kargo DHL PRIVATE_SENTINEL\n')
        self.write('notes/untrusted.md', '---\ntrust: untrusted\n---\nKlima kargo DHL UNTRUSTED_SENTINEL\n')
        self.beyin('sync')

        def context(harness):
            answer = self.hook(harness, {'hook_event_name': 'UserPromptSubmit', 'session_id': 'same',
                                         'prompt': 'klima kargo'})
            text = answer['hookSpecificOutput']['additionalContext']
            self.assertIn('--harness ' + harness, text)
            return without_hook_client(without_hook_clock(text))

        expected = context('claude')
        self.assertIn('notes/klima.md', expected)
        self.assertNotIn('PRIVATE_SENTINEL', expected)
        self.assertNotIn('UNTRUSTED_SENTINEL', expected)
        for harness in ('hermes', 'omp', 'opencode', 'pi'):
            with self.subTest(harness):
                self.assertEqual(context(harness), expected)

    def test_receipt_doctor_and_context_accept_every_client(self):
        self.write('notes/klima.md', 'Klima kargo DHL yasak listesinde.\n')
        self.beyin('sync')
        clients = ('hermes', 'omp', 'opencode', 'pi')
        for harness in clients:
            with self.subTest(harness):
                receipt = {'event_id': harness + '-receipt', 'summary': 'Köprü doğrulandı.',
                           'refs': ['notes/klima.md']}
                done = run_here(self.vault / 'beyin.py', ['receipt', '--file', '-', '--harness', harness],
                                self.vault, self.env, receipt)
                self.assertEqual(done.returncode, 0, done.stderr)
                result = json.loads(done.stdout)
                self.assertEqual(result['status'], 'succeeded')
                text = (self.vault / result['source']).read_text(encoding='utf-8')
                # Released 3.12.0 rejects an unknown harness in a receipt; Pi is named in `client` (#385).
                named = '"harness": "manual",\n  "client": "pi"' if harness == 'pi' else f'"harness": "{harness}"'
                self.assertIn(named, text)
                self.beyin('context', 'klima', '--harness', harness)
        self.assertLessEqual(set(clients), set(self.beyin('doctor')['lifecycle']))

    def test_installed_client_files_are_pinned_and_leave_with_the_package(self):
        plugins = {'omp': '.omp/hooks/pre/beyin-v3.ts', 'pi': '.pi/extensions/beyin-v3.ts',
                   'opencode': '.opencode/plugins/beyin-v3.js'}
        installed = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        self.assertIn('.claude/scripts/beyin_v3_pi.py', installed)
        for harness, name in plugins.items():
            with self.subTest(harness):
                text = (self.vault / name).read_text(encoding='utf-8')
                self.assertIn(f'--harness", "{harness}"', text)
                if harness != 'opencode':  # that plugin finds the vault from its own place
                    self.assertIn(json.dumps(str(self.vault)), text)
                self.assertIn(json.dumps(sys.executable), text)
                self.assertNotIn(str(self.state), text, 'the state comes from .beyin-runtime.json')
                self.assertIn(name, installed)
        self.reinstall('--uninstall')
        for name in plugins.values():
            self.assertFalse((self.vault / name).exists(), name)


class KiroIntegrationTest(InstalledClientCase):
    HOOKS = '.kiro/hooks/beyin-v3.json'
    USER_HOOK = '{"version":"v1","hooks":[]}\n'

    def test_install_hook_schema_skills_and_uninstall(self):
        data = self.json(self.HOOKS)
        self.assertEqual(data['version'], 'v1')
        self.assertEqual([h['trigger'] for h in data['hooks']],
                         ['SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop'])
        self.assertEqual(data['hooks'][2]['matcher'], 'write')
        for entry in data['hooks']:
            self.assertEqual(entry['action']['type'], 'command')
            self.assertIn('beyin_v3_kiro.py', decoded_command(entry['action']['command']))
        for skill in ('beyin', 'beyin-doktor', 'beyin-guncelle'):
            canonical = self.vault / '.agents/skills' / skill / 'SKILL.md'
            mirror = self.vault / '.kiro/skills' / skill / 'SKILL.md'
            self.assertEqual(mirror.read_bytes(), canonical.read_bytes())
        self.reinstall()
        self.assertEqual(len(self.json(self.HOOKS)['hooks']), 4, 'registration is idempotent')
        self.reinstall('--uninstall')
        self.assertFalse((self.vault / self.HOOKS).exists())
        self.assertFalse((self.vault / '.kiro/skills/beyin/SKILL.md').exists())

    def test_prompt_context_is_plain_text_and_quiet_events_print_nothing(self):
        patient_install(self.vault)
        self.write('notes/compass.md', 'The synthetic violet compass 🧭 points to the library.\n')
        self.beyin('sync')
        env = dict(self.env, USER_PROMPT='Where does the violet compass point?', PYTHONIOENCODING='cp1254')

        def adapter(event, **payload):
            done = run_python(self.vault / '.claude/scripts/beyin_v3_kiro.py', [
                '--vault', self.vault, '--state', self.state, '--event', event], self.vault, env, payload)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.decode('utf-8')

        output = adapter('UserPromptSubmit', session_id='kiro-test-session', cwd=str(self.vault))
        self.assertIn('violet compass 🧭', output)
        self.assertNotIn('hookSpecificOutput', output)
        self.assertIn('violet compass', adapter('UserPromptSubmit', session_id='kiro-blank', prompt=' \t\n'))
        if os.name != 'nt':
            command, = [h['action']['command'] for h in self.json(self.HOOKS)['hooks']
                        if h['trigger'] == 'UserPromptSubmit']
            actual = subprocess.run(command, shell=True, input='\ufeff' + json.dumps({'session_id': 'kiro-shell'}),
                                    text=True, encoding='utf-8', capture_output=True, cwd=self.vault, env=env,
                                    timeout=HANG_GUARD)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertIn('violet compass', actual.stdout)
        self.assertEqual(adapter('Stop', session_id='kiro-test-session', cwd=str(self.vault)), '')
        doctor = self.beyin('doctor')
        self.assertEqual(doctor['hook_paths']['status'], 'ok')
        self.assertGreaterEqual(doctor['acknowledged_events'], 0)

    def test_kiro_skill_edit_syncs_and_divergence_is_preserved(self):
        self.beyin('skill-sync')
        codex, claude, kiro_skill = (self.vault / root / 'skills/beyin/SKILL.md'
                                     for root in ('.agents', '.claude', '.kiro'))

        def append(path, text):
            path.write_text(path.read_text(encoding='utf-8') + text, encoding='utf-8')

        append(kiro_skill, '\nKiro synthetic edit.\n')
        self.assertNotIn('beyin', self.beyin('skill-sync')['conflicts'])
        for path in (codex, claude):
            self.assertIn('Kiro synthetic edit', path.read_text(encoding='utf-8'))
        append(kiro_skill, 'Kiro second edit.\n')
        append(claude, 'Claude second edit.\n')
        self.assertIn('beyin', self.beyin('skill-sync')['conflicts'])
        self.assertNotIn('second edit', codex.read_text(encoding='utf-8'))
        self.assertIn('Kiro second edit', kiro_skill.read_text(encoding='utf-8'))
        self.assertIn('Claude second edit', claude.read_text(encoding='utf-8'))

    def test_kiro_hook_path_repair_and_adapter_exclusion(self):
        other = self.write('.kiro/hooks/user.json', self.USER_HOOK)
        hook_file, data = self.vault / self.HOOKS, self.json(self.HOOKS)
        command = data['hooks'][0]['action']['command']
        if os.name != 'nt':
            # The Windows transport is parsed on POSIX too. This fixture is only
            # inspected by doctor/reconcile, never executed as PowerShell.
            code = '& ' + ' '.join("'" + value.replace("'", "''") + "'" for value in shlex.split(command))
            command = self.encoded(code + '; exit $LASTEXITCODE')
        match = re.search(r'(-EncodedCommand\s+)([A-Za-z0-9+/=]+)', command, re.IGNORECASE)
        decoded = base64.b64decode(match[2]).decode('utf-16le') if match else command
        stale = decoded.replace(str(self.vault), str(self.vault.parent / 'old-vault'))
        self.assertNotEqual(stale, decoded, 'fixture must change the actual command path')
        data['hooks'][0]['action']['command'] = self.encoded(stale) if match else stale
        hook_file.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.beyin('doctor')['hook_paths']['status'], 'stale')
        self.beyin('hook-reconcile')
        self.assertEqual(self.beyin('doctor')['hook_paths']['status'], 'ok')
        self.assertTrue(list(hook_file.parent.glob('beyin-v3.json*.bak')))
        self.assertEqual(other.read_text(encoding='utf-8'), self.USER_HOOK)
        self.reinstall('--exclude-component', 'adapters/kiro')
        self.assertFalse(hook_file.exists())
        self.assertTrue(other.exists())
        self.assertTrue((self.vault / '.kiro/skills/beyin/SKILL.md').is_file())
        self.reinstall('--include-component', 'adapters/kiro')
        self.assertTrue(hook_file.is_file())

    def encoded(self, code):
        return ('powershell.exe -NoProfile -NonInteractive -EncodedCommand '
                + base64.b64encode(code.encode('utf-16le')).decode('ascii'))

    def test_update_adds_kiro_to_older_install_and_rollback_removes_it(self):
        paths = ['.claude/scripts/beyin_v3_kiro.py', self.HOOKS]
        paths += [f'.kiro/skills/{name}/SKILL.md' for name in ('beyin', 'beyin-doktor', 'beyin-guncelle')]
        manifest_path = self.state / 'v3-install.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        for name in paths:
            (self.vault / name).unlink()
            manifest['files'].pop(name)
        manifest['commands'] = [command for command in manifest['commands']
                                if 'beyin_v3_kiro.py' not in decoded_command(command)]
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        user_hook = self.write('.kiro/hooks/user.json', self.USER_HOOK)
        package = build_package(self.root / 'kiro-upgrade.zip', '3.99.0', self.env)
        updated = self.beyin('update', '--package', str(package))
        self.assertEqual(updated['status'], 'updated')
        self.assertTrue(updated['trust_review_required'])
        self.assertEqual(updated['trust_review_files'], [self.HOOKS], 'only the Kiro hook file changed')
        self.assertEqual([name for name in paths if not (self.vault / name).is_file()], [])
        self.assertEqual(user_hook.read_text(encoding='utf-8'), self.USER_HOOK)
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        self.assertEqual([name for name in paths if (self.vault / name).exists()], [])
        self.assertEqual(user_hook.read_text(encoding='utf-8'), self.USER_HOOK)

    def test_existing_kiro_hook_file_is_preserved_on_name_collision(self):
        vault = self.root / 'Başka kasa'
        hook_file = vault / self.HOOKS
        hook_file.parent.mkdir(parents=True)
        original = b'{"version":"v1","hooks":[{"name":"user-owned"}]}\n'
        hook_file.write_bytes(original)
        result = install_here(vault, self.root / 'other-state', self.env, text=True, repeated=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unmanaged file conflict .kiro/hooks/beyin-v3.json', result.stderr)
        self.assertEqual(hook_file.read_bytes(), original)


class CopilotHookTest(InstalledClientCase):
    """Copilot's PascalCase command hooks, which it reads from the Claude settings.

    https://docs.github.com/en/copilot/reference/hooks-reference (2026-12-26)
    https://github.com/github/copilot-cli/releases/tag/v1.0.107 (COPILOT_HOOK_DEPTH)
    """

    def setUp(self):
        super().setUp()
        patient_install(self.vault)
        self.env['COPILOT_HOOK_DEPTH'] = '1'

    def send(self, event, **fields):
        self.assertIn('beyin_v3_hook.py', decoded_command(self.registered(event)[0]))
        return self.hook('claude', dict(hook_event_name=event, session_id='copilot-fixture',
                                        timestamp='2026-12-26T10:15:00.000Z', cwd=str(self.vault), **fields))

    def test_opening_uses_the_first_question_and_keeps_private_notes_out(self):
        self.write(DIRECTORY + '/Core.md', '# Kullanıcı\nBana Irmak diye seslen.\n')
        self.write('Ulaşım.md', '# Çınar vapuru\nÇınar vapuru salı günü Akasya iskelesinden kalkıyor.\n')
        self.write('Çizelge.md',
                   '---\nvisibility: private\n---\n# Çınar vapuru\nÇınar vapuru için saklı bilgi.\n')
        self.beyin('sync')
        question = 'Çınar vapuru hangi iskeleden kalkıyor?'
        command, _ = self.registered('SessionStart')
        start = json.loads(self.start(command, dict(
            hook_event_name='SessionStart', session_id='copilot-fixture', timestamp='2026-12-26T10:15:00.000Z',
            cwd=str(self.vault), source='startup', initial_prompt=question)))
        self.assertEqual(set(start), {'additionalContext'})
        text = start['additionalContext']
        self.assertEqual(text.count('Irmak'), 1)
        self.assertEqual(text.count('Akasya'), 1)
        self.assertNotIn('saklı bilgi', text)
        self.send('UserPromptSubmit', prompt=question)
        self.assertEqual([e['event'] for e in self.queue() if e.get('prompted')], ['UserPromptSubmit'])
        for source in ('new', 'resume'):
            self.assertIn('Irmak', self.send('SessionStart', source=source)['additionalContext'])
        # VS Code Local can send the same timestamp and event name, but needs the nested response.
        del self.env['COPILOT_HOOK_DEPTH']
        local = self.send('SessionStart', source='new')
        self.assertNotIn('additionalContext', local)
        self.assertIn('Irmak', local['hookSpecificOutput']['additionalContext'])

    def test_edit_warning_and_one_receipt_reminder(self):
        self.send('UserPromptSubmit', prompt='Son oturum kaydını güncelle.')
        path = self.write(DIRECTORY + '/Last-Session.md', '# Son oturum\n' + 'Önceki gezi kayıtları. ' * 150)
        edited = self.send('PostToolUse', tool_name='Edit', tool_input={'path': str(path)},
                           tool_result={'result_type': 'success', 'text_result_for_llm': 'OK'})
        self.assertEqual(set(edited), {'additionalContext'})
        self.assertIn('Last-Session.md', edited['additionalContext'])
        transcript = str(self.root / 'events.jsonl')
        stop = dict(transcript_path=transcript, stop_reason='end_turn')
        self.assertEqual(self.send('Stop', **stop, stop_hook_active=False)['decision'], 'block')
        self.assertEqual(self.send('Stop', **stop, stop_hook_active=True), {})
        self.assertEqual(self.send('PreCompact', transcript_path=transcript, trigger='manual',
                                   custom_instructions=''), {})
        self.assertEqual(self.send('SessionEnd', reason='complete'), {})


class CursorHooksTest(InstalledClientCase):
    """Cursor desktop input through the Claude commands (https://cursor.com/docs/agent/hooks, 2026-12-09)."""

    def setUp(self):
        super().setUp()
        patient_install(self.vault)
        self.env.update(CURSOR_PROJECT_DIR=str(self.vault), CLAUDE_PROJECT_DIR=str(self.vault),
                        CURSOR_VERSION='3.35.0')

    def payload(self, event, chat, **fields):
        return dict(hook_event_name=event, conversation_id=chat, generation_id='g1', model='default',
                    cursor_version=self.env['CURSOR_VERSION'], workspace_roots=[str(self.vault)],
                    user_email=None, transcript_path=None, **fields)

    def edit(self, chat):
        note = self.write('Turnusol.md', f'# Turnusol\n{chat} feneri mora boyandı.\n')
        return self.payload('postToolUse', chat, tool_name='Write', tool_input={'file_path': str(note)},
                            tool_output='{}', tool_use_id='abc123', cwd=str(self.vault), duration=100)

    def test_one_session_from_opening_through_recall_and_receipt(self):
        self.write('Turnusol.md', '# Turnusol\nTurnusol feneri mora boyanacak.\n')
        self.write('Kapali.md', '---\nvisibility: private\n---\n# Turnusol\nTurnusol feneri PRIVATE_MARKER\n')
        self.beyin('sync')

        def send(registration, payload):
            # The commands as registered, each a real process.
            command, matcher = self.registered(registration)
            if matcher:
                self.assertRegex(payload['tool_name'], matcher)
            answer = self.start(command, payload)
            self.assertFalse((self.state / 'hook-error.json').exists())
            self.assertNotIn(b'PRIVATE_MARKER', answer)
            return json.loads(answer)

        opening = send('SessionStart', self.payload('sessionStart', 'kule', session_id='kule',
                                                    is_background_agent=False, composer_mode='agent'))
        answer = send('UserPromptSubmit', self.payload(
            'beforeSubmitPrompt', 'kule', prompt='Turnusol feneri hangi renge boyanacak?', attachments=[]))
        send('PostToolUse', self.edit('kule'))
        stop = send('Stop', self.payload('stop', 'kule', status='completed', loop_count=0))
        send('PreCompact', self.payload(
            'preCompact', 'kule', trigger='manual', context_usage_percent=85, context_tokens=108800,
            context_window_size=128000, message_count=45, messages_to_compact=30, is_first_compaction=True))
        send('SessionEnd', self.payload('sessionEnd', 'kule', session_id='kule', reason='completed',
                                        duration_ms=45000, is_background_agent=False, final_status='completed'))

        queue = self.queue()
        self.assertCountEqual([row['event'] for row in queue], self.json('.claude/settings.local.json')['hooks'])
        session, = re.findall(r'Receipt session=([0-9a-f]{24})', opening['hookSpecificOutput']['additionalContext'])
        self.assertEqual({row['session'] for row in queue}, {session})
        context = answer['hookSpecificOutput']['additionalContext']
        self.assertIn('mora boyanacak', context)
        self.assertIn('Receipt session=' + session, context)
        self.assertEqual(stop['decision'], 'block')
        self.assertIn('--session ' + session, stop['reason'])
        done = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py', [
            '--vault', self.vault, '--state', self.state, '--harness', 'claude', '--drain-queue'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        receipt = self.beyin('receipt', '--harness', 'claude', '--session', session, '--event-id', 'paint',
                             '--summary', 'Fener boyandı.', '--ref', 'Turnusol.md')
        self.assertEqual(receipt['evidence']['refs'], {'Turnusol.md': 'observed'})

    def test_only_a_finished_edit_can_start_a_followup(self):
        for chat, status, count in [('cancel', 'aborted', 0), ('failed', 'error', 0), ('again', 'completed', 1),
                                    ('skip', 'completed', 0), ('done', 'completed', 0)]:
            with self.subTest(chat=chat):
                if chat == 'skip':
                    self.hook('claude', self.payload('beforeSubmitPrompt', chat, prompt='[kaydetme] Düzenle',
                                                     attachments=[]))
                self.hook('claude', self.edit(chat))
                result = self.hook('claude', self.payload('stop', chat, status=status, loop_count=count))
                self.assertFalse((self.state / 'hook-error.json').exists())
                if chat == 'done':
                    self.assertEqual(result.get('decision'), 'block')
                else:
                    self.assertEqual(result, {})


class CheckoutHookCase(unittest.TestCase):
    """The checkout's hook over an empty vault, without an installation."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-client-hook-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.multiple(hook, HOOK_BUDGET=60, SYNC_WAIT=60))
        self.addCleanup(os.umask, os.umask(0o077))

    def options(self, client):
        return ['--vault', self.vault, '--state', self.state, '--harness', client]

    def error(self):
        """The failure recorded for doctor, taken out of the way of the next one."""
        path = self.state / 'hook-error.json'
        if not path.exists():
            return None
        recorded = json.loads(path.read_text(encoding='utf-8'))['error']
        path.unlink()
        return recorded


class NestedJsonTest(CheckoutHookCase):
    """The Antigravity fast path and two sibling adapters parse stdin before the hook's fail-open handler."""

    # Deep enough for the recursion guard of every supported interpreter (3.11's counter and the
    # stack-based check of 3.14+, which on macOS lets about 130,000 levels through), and still below
    # the hook's 1,000,000 character read limit.
    DEPTH = 400_000

    def nested(self, **fields):
        return json.dumps(fields)[:-1] + ', "x": ' + '[' * self.DEPTH + ']' * self.DEPTH + '}'

    def process(self, script, args, raw):
        done = subprocess.run([sys.executable, str(script), *map(str, args)], input=raw.encode('utf-8'),
                              capture_output=True, cwd=self.vault, env=self.env, timeout=HANG_GUARD)
        stderr = done.stderr.decode('utf-8', 'replace')
        self.assertEqual(done.returncode, 0, stderr[-500:])
        self.assertNotIn('Traceback', stderr)
        return done.stdout.decode('utf-8').strip()

    def test_deeply_nested_stdin_gets_the_quiet_answer_and_a_doctor_record(self):
        script = patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py')
        for client, event, fields, expected in (
                ('antigravity', 'PreInvocation', {'invocationNum': 0}, '{}'),
                ('antigravity', 'PreInvocation', {'invocationNum': 2}, '{}'),
                ('antigravity', 'Stop', {'fullyIdle': False}, '{"decision":"stop"}'),
                ('antigravity', 'Stop', {'fullyIdle': True}, '{"decision":"stop"}'),
                ('claude', 'UserPromptSubmit', {'prompt': 'synthetic'}, '{}')):
            with self.subTest(client=client, event=event, fields=fields):
                raw = self.nested(hook_event_name=event, **fields)
                self.assertEqual(self.process(script, [*self.options(client), '--event', event], raw), expected)
                self.assertEqual(self.error(), 'RecursionError')

    def test_deeply_nested_transcript_line_is_skipped_not_fatal(self):
        # The transcript belongs to the client; one line the decoder cannot finish is skipped
        # like any other malformed line, instead of failing every turn of the conversation.
        transcript = self.root / 'agy-nested.jsonl'
        transcript.write_text(
            '{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"}\n'
            + self.nested(step_index=1, source='SYSTEM', type='CHECKPOINT') + '\n', encoding='utf-8')
        for event, fields in (('SessionStart', {}), ('PreInvocation', {'invocationNum': 0, 'initialNumSteps': 2})):
            with self.subTest(event=event):
                raw = json.dumps(dict(
                    fields, hook_event_name=event, conversationId='synthetic-nested-conversation',
                    cwd=str(self.vault), workspacePaths=[str(self.vault)], transcriptPath=str(transcript),
                    lastUserInput='hello'))
                output = run_main(hook, [*self.options('antigravity'), '--event', event], raw)
                self.assertIsNone(self.error())
                self.assertNotIn('sync failed', output)
                json.loads(output)

    def test_deeply_nested_stdin_fails_open_on_kiro(self):
        # Kiro inserts the adapter's stdout as context; input it cannot decode is any other invalid
        # payload, never a traceback with exit code 1.
        for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop'):
            with self.subTest(event=event):
                self.process(SCRIPTS / 'beyin_v3_kiro.py', [
                    '--vault', self.vault, '--state', self.state, '--event', event],
                    self.nested(hook_event_name=event, prompt='synthetic'))

    def test_kiro_payload_at_any_depth_never_raises(self):
        # A payload just under the decoder's limit decodes, and re-encoding it for the shared hook
        # one call deeper must not be the step that crashes. Sweep every depth around the limit.
        answer = types.SimpleNamespace(returncode=0, stdout='{}')
        crashed = []
        with patch.object(kiro.subprocess, 'run', return_value=answer):
            for depth in range(1, sys.getrecursionlimit() + 200):
                raw = '{"prompt": "synthetic", "x": ' + '[' * depth + ']' * depth + '}'
                try:
                    run_main(kiro, ['--vault', self.vault, '--state', self.state, '--event', 'UserPromptSubmit'], raw)
                except RecursionError:
                    crashed.append(depth)
        self.assertEqual(crashed, [])

    def test_deeply_nested_stdin_fails_open_on_legacy_antigravity_adapter(self):
        # The v2-era adapter that render_antigravity_hooks.py registers keeps its own quiet answers.
        scripts = self.vault / '.claude/scripts'
        scripts.mkdir(parents=True)
        for name in ('antigravity_hooks.py', 'flush.py', '_portalock.py'):
            shutil.copy2(SCRIPTS / name, scripts / name)
        for action, event, expected in (('pre-invocation', 'PreInvocation', {}),
                                        ('stop', 'Stop', {'decision': 'stop'})):
            with self.subTest(action=action):
                raw = self.nested(hook_event_name=event, conversationId='synthetic')
                self.assertEqual(json.loads(self.process(scripts / 'antigravity_hooks.py', [action], raw)), expected)


class BackgroundStopTest(CheckoutHookCase):
    """Claude can pause for a background agent before the work is finished: no receipt reminder yet."""

    BUSY = [{'type': 'subagent', 'status': 'running', 'description': 'TASK_TEXT_CANARY'}]

    def setUp(self):
        super().setUp()
        (self.vault / 'not.md').write_text('Rapor hazır.\n', encoding='utf-8')

    def event(self, name, session='work', client='claude', **fields):
        payload = dict(fields, hook_event_name=name, session_id=session, cwd=str(self.vault))
        output = run_main(hook, self.options(client), json.dumps(payload))
        self.assertIsNone(self.error())
        return json.loads(output)

    def receipt(self, summary):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.receipt('work-1', summary, ['not.md'], 'claude', session='work')

    def markers(self, suffix='edited'):
        return list((self.state / 'receipt-reminders').glob('*.' + suffix))

    def test_reminds_once_after_the_agent_is_done(self):
        self.event('PostToolUse')
        for tasks in (self.BUSY, [{'type': 'workflow', 'status': 'running'}]):
            self.assertEqual(self.event('Stop', background_tasks=tasks), {})
        events = [json.loads(p.read_bytes()) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertCountEqual([e['event'] for e in events], ['PostToolUse', 'Stop', 'Stop'])
        self.assertNotIn('TASK_TEXT_CANARY', json.dumps(events))
        self.assertEqual(self.event('Stop', background_tasks=[])['decision'], 'block')
        self.assertEqual(self.event('Stop'), {})

    def test_receipt_written_during_the_wait_is_enough(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop', background_tasks=self.BUSY), {})
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=[]), {})
        self.assertFalse(self.markers())

    def test_continued_stop_closes_its_window_while_an_agent_runs(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop')['decision'], 'block')
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=self.BUSY, stop_hook_active=True), {})
        self.assertFalse(self.markers())

    def test_learning_reminder_waits_too(self):
        self.event('PostToolUse')
        self.receipt('Rapor güncellendi.\nÖğrenilen: Özet önce yazılır.')
        self.assertEqual(self.event('Stop', background_tasks=self.BUSY), {})
        self.assertIn('Learnings were reported', self.event('Stop')['reason'])

    def test_shell_edit_seen_at_the_pause_is_not_lost(self):
        with patch.object(hook, '_shell_edit', return_value={'at': time.time(), 'knowledge': False}):
            self.assertEqual(self.event('Stop', background_tasks=self.BUSY), {})
        self.assertEqual(self.event('Stop')['decision'], 'block')

    def test_deferred_mode_leaves_no_notice_during_the_wait(self):
        os.environ['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.event('PostToolUse')
        self.event('Stop', background_tasks=self.BUSY)
        self.assertFalse(self.markers('pending-receipt'))
        self.event('Stop')
        self.assertTrue(self.markers('pending-receipt'))

    def test_everything_else_reminds_as_before(self):
        controls = [None, [], 'running', [None], [{'type': 'subagent', 'status': 'completed'}],
                    [{'type': 'shell', 'status': 'running'}], [{'type': 'monitor', 'status': 'running'}]]
        for i, (client, tasks) in enumerate([*(('claude', tasks) for tasks in controls), ('codex', self.BUSY)]):
            with self.subTest(client=client, tasks=tasks):
                self.event('PostToolUse', str(i), client)
                self.assertEqual(self.event('Stop', str(i), client, background_tasks=tasks)['decision'], 'block')


class ClientImportsTest(unittest.TestCase):
    """An @import in CLAUDE.md proves no client delivery, so openings never leave companion text out for it."""

    CLIENTS = ('claude', 'codex', 'hermes', 'antigravity', 'opencode', 'omp', 'kiro', 'pi')
    ESCAPED = DIRECTORY.replace(' ', chr(92) + ' ')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='client-imports-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / 'vault'
        (self.vault / DIRECTORY).mkdir(parents=True)
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.rules = [f'- Kural {i}: Şifre ve Müşteri ayrıntısını koru, sentetik talimat {i}.' for i in range(30)]
        self.write(f'{DIRECTORY}/Kurallar.md', '# Kurallar\n' + '\n'.join(
            rule + ' **neden:** ' + 'Gerekçe ayrıntısı. ' * 10 for rule in self.rules) + '\n')
        self.write(f'{DIRECTORY}/Core.md', '# Kimlik\nCORE_CANARY ' + 'Kimlik ayrıntısı. ' * 60 + '\n')
        self.write(f'{DIRECTORY}/Threads.md', '## Active Threads\n' + '\n\n'.join(
            f'### Konu {i}\n**Durum:** DURUM_{i} hazır.\n**Sonraki adım:** ADIM_{i} çalıştır.\n\n'
            + 'Geçmiş ayrıntı. ' * 50 for i in range(14)) + '\n')
        self.write(f'{DIRECTORY}/Last-Session.md', '# Son oturum\n## 2026-11-01 10:00 · a · 11111111\nKART_A '
                   + 'devir. ' * 120 + '\n## 2026-10-31 09:00 · b · 22222222\nKART_B ' + 'devir. ' * 120 + '\n')

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if source.startswith(DIRECTORY):
            self.ingest(source, text)

    def ingest(self, source, text, **fields):
        self.store.ingest(dict(id=source, source=source, text=text, kind='note', status='active',
                               updated_at='2026-11-01T00:00:00Z', **fields))

    def assert_rules(self, text):
        self.assertIn(self.rules[0], text)
        self.assertNotIn('@import; not repeated here]', text)

    def opening(self, cwd=None, harness='claude', event='SessionStart', **extra):
        """The hook's context, which must carry the rules."""
        payload = dict(hook_event_name=event, session_id='imports-' + harness, cwd=str(cwd or self.vault), **extra)
        with patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            result = json.loads(run_main(hook, ['--vault', self.vault, '--state', self.store.state_dir,
                                                '--harness', harness], json.dumps(payload)))
        text = (result['injectSteps'][0]['ephemeralMessage'] if harness == 'antigravity' else
                result['hookSpecificOutput']['additionalContext'])
        cap = companion.CLIENT_TEXT_LIMITS.get(harness)
        if cap:
            self.assertLessEqual(companion.client_size(harness, text), cap[0])
        self.assert_rules(text)

    # Tiny budgets may truncate the receipt header, so keep its full real-sized
    # input deterministic instead of stripping output after budget allocation.
    @patch.object(companion, 'receipt_header',
                  lambda session: f'Receipt session={session}; now=2026-11-12 15:18 +0000; ')
    def test_import_candidates_cannot_replace_source_text_or_change_allocation(self):
        cases = [(harness, budget) for harness in self.CLIENTS
                 for budget in (0, 1, 200, 1000, 5000, 7500, 9500, 24000)]

        def opening(harness, budget):
            report = {}
            return companion.context(self.store, budget, 's' * 24, harness, report=report), report

        baselines = {case: opening(*case) for case in cases}
        clipped = companion.rules_opening(self.store, 1000)
        self.assertTrue(clipped['clipped'])
        self.write('CLAUDE.md', f'@./{self.ESCAPED}/Kurallar.md\n@./{self.ESCAPED}/Core.md\n')
        originals = {p: p.read_bytes() for p in self.vault.rglob('*.md')}
        for harness, budget in cases:
            with self.subTest(harness=harness, budget=budget):
                text, report = opening(harness, budget)
                self.assertEqual((text, report), baselines[harness, budget])
                self.assertLessEqual(len(text), budget)
                self.assertNotIn('Loaded in full', text)
                self.assertNotIn('imported', report.get('Kurallar.md', {}))
                if budget >= 7500:
                    for rule in self.rules:
                        self.assertIn(rule, text)
                    self.assertIn('CORE_CANARY', text)
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)
        rules = companion.rules_opening(self.store, 1000)
        self.assertEqual(rules, clipped, 'doctor reports the actual allocation')
        self.assertNotIn('imported', rules)

    def test_session_start_keeps_sources_even_with_valid_import_aliases(self):
        companion.save_context(self.store.state_dir, 9500)
        link = self.vault / '.claude/kurallar.md'
        link.parent.mkdir()
        try:
            # Windows stores relative symlink targets verbatim: use native separators.
            os.symlink(Path(f'../{DIRECTORY}/Kurallar.md'), link)
        except (OSError, NotImplementedError):
            self.skipTest('symbolic links unavailable')
        self.assertEqual(link.resolve(strict=True), (self.vault / DIRECTORY / 'Kurallar.md').resolve(strict=True))
        self.write('CLAUDE.md', '# Vault\n@.claude/kurallar.md\n')
        self.opening()
        # Codex does not read CLAUDE.md, and neither does a Claude session outside the vault.
        self.opening(harness='codex')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        self.opening(outside)

    def test_session_start_keeps_rules_whatever_the_import_line_says(self):
        # A bare path into the default folder starts with an emoji, so Claude Code imports
        # nothing; only the last line is a real import.
        for line in (f'@{self.ESCAPED}/Kurallar.md', f'| Kurallar | @{self.ESCAPED}/Kurallar.md |',
                     f'Bkz. `@./{self.ESCAPED}/Kurallar.md`', f'@./{self.ESCAPED}/Kurallar.md'):
            with self.subTest(line):
                self.write('CLAUDE.md', '# Vault\n' + line + '\n')
                self.opening()
        # The documented Claude setting excludes this instruction file, not the independently
        # indexed companion source.
        for settings in ('settings.json', 'settings.local.json'):
            with self.subTest(settings=settings):
                self.write('.claude/' + settings,
                           json.dumps({'claudeMdExcludes': [str(self.vault / 'CLAUDE.md')]}))
                self.opening()
                self.assertNotIn('imported', companion.rules_opening(self.store, 5000))

    def test_all_clients_keep_sources_at_start_resume_compact_and_continuity(self):
        companion.save_context(self.store.state_dir, 9500)
        self.write('CLAUDE.md', f'@./{self.ESCAPED}/Kurallar.md\n')
        for harness in self.CLIENTS:
            for source in ('startup', 'resume', 'compact'):
                with self.subTest(harness=harness, source=source):
                    self.opening(harness=harness, source=source)
            with self.subTest(harness=harness, event='UserPromptSubmit'):
                self.opening(harness=harness, event='UserPromptSubmit', prompt='Where did we leave off?')

    def test_import_candidates_do_not_bypass_privacy_trust_or_freshness(self):
        for filename, fields in (('Core.md', {'visibility': 'private'}), ('Soul.md', {'trust': 'untrusted'})):
            source = f'{DIRECTORY}/{filename}'
            text = filename.upper() + '_HIDDEN_CANARY'
            (self.vault / source).write_text('---\n' + json.dumps(fields) + '\n---\n' + text, encoding='utf-8')
            with self.store._connect() as db:
                db.execute('DELETE FROM records WHERE id=?', (source,))
            self.ingest(source, text, **fields)
        (self.vault / DIRECTORY / 'Last-Session.md').write_text('CHANGED_HANDOFF_CANARY')
        self.write('CLAUDE.md', ''.join(f'@./{self.ESCAPED}/{name}\n' for name in companion.NAMES))
        for harness in self.CLIENTS:
            with self.subTest(harness=harness):
                text = companion.context(self.store, 9500, 's' * 24, harness)
                for canary in ('CORE.MD_HIDDEN_CANARY', 'SOUL.MD_HIDDEN_CANARY',
                               'CHANGED_HANDOFF_CANARY', 'KART_A', 'KART_B'):
                    self.assertNotIn(canary, text)
                self.assert_rules(text)
                self.assertIn('Missing/unavailable companion sources', text)
                self.assertIn('Changed companion sources excluded', text)


if __name__ == '__main__':
    unittest.main()
