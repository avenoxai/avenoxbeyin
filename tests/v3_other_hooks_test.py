"""Other tools' hook handlers on Beyin's events: named by the install plan and doctor, never changed."""
import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

from v3_in_process import install_here, run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, install, isolated_env, patient_hook, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import MemoryStore

SECRET = 'sk-test-canary-0123456789'


def load_managed():
    spec = importlib.util.spec_from_file_location(
        'beyin_other_hooks_managed', ROOT / 'template/.claude/scripts/beyin_v3_managed.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def engine(event):
    # The shape of a vault's own engine: one runner on every event, a token in its environment.
    return {'type': 'command', 'command': f"MEMORY_TOKEN={SECRET} python3 '/opt/own engine/scripts/vault_runtime.py' "
                                          f"hook --event {event} --api-key {SECRET}", 'timeout': 30}


CLAUDE_EVENTS = ('SessionStart', 'PreCompact', 'SessionEnd', 'UserPromptSubmit', 'Stop', 'PostToolUse')
ANTIGRAVITY_EVENTS = ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop')


def seed_engine(vault):
    """Three hook files as a customized vault keeps them, plus a guard on an event Beyin does not use."""
    claude = {'permissions': {'allow': []}, 'hooks': {
        event: [dict({'hooks': [engine(event)]}, **({'matcher': 'Edit|Write'} if event == 'PostToolUse' else {}))]
        for event in CLAUDE_EVENTS}}
    claude['hooks']['PreToolUse'] = [{'matcher': '*', 'hooks': [{'type': 'command', 'command': '/opt/guard/check-tool'}]}]
    codex = {'description': 'own engine', 'hooks': {event: [{'hooks': [engine(event)]}] for event in CLAUDE_EVENTS}}
    antigravity = {'own-vault': {event: ([{'matcher': 'edit_file', 'hooks': [engine(event)]}] if event == 'PostToolUse'
                                         else [engine(event)]) for event in ANTIGRAVITY_EVENTS}}
    for name, data in (('.claude/settings.local.json', claude), ('.codex/hooks.json', codex),
                       ('.agents/hooks.json', antigravity)):
        path = vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding='utf-8')


def expected_rows():
    rows = [{'file': '.claude/settings.local.json', 'event': event, 'handler': 'vault_runtime.py'} for event in CLAUDE_EVENTS]
    rows += [{'file': '.codex/hooks.json', 'event': event, 'handler': 'vault_runtime.py'} for event in CLAUDE_EVENTS]
    rows += [{'file': '.agents/hooks.json', 'event': event, 'handler': 'vault_runtime.py'} for event in ANTIGRAVITY_EVENTS]
    return rows


def readable(command):
    """The command as written, with a PowerShell -EncodedCommand payload decoded next to it."""
    marker = ' -EncodedCommand '
    if marker not in command:
        return command
    return command + ' ' + base64.b64decode(command.split(marker, 1)[1].split()[0]).decode('utf-16le')


def by_key(rows):
    return sorted(rows, key=lambda row: (row['file'], row['event'], row['handler']))


class HookLabelTest(unittest.TestCase):
    def setUp(self):
        self.managed = load_managed()

    def test_label_names_the_script_or_program_and_never_an_argument(self):
        label = self.managed.hook_label
        cases = (
            (engine('Stop'), 'vault_runtime.py'),
            ({'command': f'API_TOKEN={SECRET} node /a/b/run.mjs --key {SECRET}'}, 'run.mjs'),
            ({'command': f'/usr/local/bin/othermem --token {SECRET}'}, 'othermem'),
            ({'command': f'sh -c "TOKEN={SECRET} python3 ~/mem/hook.py"'}, 'hook.py'),
            ({'command': f'env TOKEN={SECRET} C:\\Tools\\mem\\hook.ps1 -Key {SECRET}'}, 'hook.ps1'),
            ({'command': 'npx', 'args': ['-y', 'memory-hook', SECRET]}, 'npx'),
            ({'type': 'prompt', 'prompt': SECRET}, 'prompt'),
            ({'type': 'http', 'url': f'https://example.invalid/hook?token={SECRET}'}, 'http'),
            ({'command': f'"$(cat {SECRET})"'}, 'komut'),
            ({'command': ''}, 'komut'),
        )
        for handler, expected in cases:
            with self.subTest(handler=handler):
                self.assertEqual(label(handler), expected)
                self.assertNotIn(SECRET, label(handler))

    def test_an_argument_is_never_taken_for_the_handler(self):
        # Only the program, or the script an interpreter or shell -c is told to run, names a handler.
        label = self.managed.hook_label
        cases = (
            ({'command': 'othermem --token gizli.py'}, 'othermem'),
            ({'command': '/opt/bin/othermem --config /home/u/notes/Musteri-Borclari.md --hook stop.sh'}, 'othermem'),
            ({'command': 'node --require ./gizli.js run.mjs'}, 'node'),
            ({'command': 'python3 -X importtime -W gizli.py hook.py'}, 'python3'),
            ({'command': 'python3 -u ~/mem/hook.py --secret-file key.py'}, 'hook.py'),
            ({'command': 'python3 -m othermem.hook --token gizli.py'}, 'othermem.hook'),
            ({'command': 'sh -c "othermem --token gizli.py"'}, 'othermem'),
            ({'command': 'nice -n 10 othermem gizli.py'}, 'nice'),
            ({'command': 'npx', 'args': ['-y', 'memory-hook', 'gizli.py']}, 'npx'),
            ({'command': 'pwsh -NoProfile -ExecutionPolicy Bypass -File C:\\mem\\hook.ps1 -Key gizli.ps1'}, 'hook.ps1'),
            ({'command': 'test -f /opt/mem/x && othermem --token gizli.py'}, 'othermem'),
        )
        for handler, expected in cases:
            with self.subTest(handler=handler):
                self.assertEqual(label(handler), expected)

    def test_beyin_handlers_and_kept_runners_are_not_other_hooks(self):
        beyin = {'type': 'command', 'command': "test -f '/v/.claude/scripts/beyin_v3_hook.py' && exec python3 "
                                               "'/v/.claude/scripts/beyin_v3_hook.py' --harness claude ; exit 0"}
        moved = {'type': 'command', 'command': 'python3 /old/place/.claude/scripts/beyin_v3_hook.py --harness codex'}
        kept = {'type': 'command', 'command': 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/session-end.sh"'}
        files = {'.claude/settings.local.json': {'hooks': {
            'Stop': [{'hooks': [beyin, engine('Stop')]}],
            'SessionEnd': [{'hooks': [moved]}, {'hooks': [kept]}],
            'Notification': [{'hooks': [engine('Notification')]}]}}}
        rows = self.managed.other_hooks(files, [], ['.claude/hooks/session-end.sh'])
        self.assertEqual(rows, [{'file': '.claude/settings.local.json', 'event': 'Stop', 'handler': 'vault_runtime.py'}])
        # Without the keep record the V2 runner is another handler on SessionEnd, where Beyin runs too.
        rows = self.managed.other_hooks(files, [], [])
        self.assertIn({'file': '.claude/settings.local.json', 'event': 'SessionEnd', 'handler': 'session-end.sh'}, rows)

    def test_checked_in_claude_settings_share_beyin_events_and_codex_does_not(self):
        beyin = {'type': 'command', 'command': 'python3 /v/.claude/scripts/beyin_v3_hook.py --harness claude'}
        files = {'.claude/settings.local.json': {'hooks': {'Stop': [{'hooks': [beyin]}]}},
                 '.claude/settings.json': {'hooks': {'Stop': [{'hooks': [engine('Stop')]}]}},
                 '.codex/hooks.json': {'hooks': {'Stop': [{'hooks': [engine('Stop')]}]}}}
        self.assertEqual(self.managed.other_hooks(files),
                         [{'file': '.claude/settings.json', 'event': 'Stop', 'handler': 'vault_runtime.py'}])


class OtherHooksInstallTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-other-hooks-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')

    def plan(self, *args):
        before = snapshot(self.vault), self.state.exists() and snapshot(self.state)
        result = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state),
                                 '--version', '3.0.0', '--plan', *args],
                                cwd=ROOT, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual((snapshot(self.vault), self.state.exists() and snapshot(self.state)), before)
        self.assertNotIn(SECRET.encode(), result.stdout)
        return json.loads(result.stdout)

    def doctor(self, mode='--json'):
        result = run_python(self.vault / 'beyin.py', ['doctor', mode], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(SECRET.encode(), result.stdout)
        return json.loads(result.stdout) if mode == '--json' else result.stdout.decode('utf-8')

    def test_plan_names_other_handlers_on_beyin_events(self):
        seed_engine(self.vault)
        plan = self.plan()
        self.assertEqual(by_key(plan['diger_hooklar']), by_key(expected_rows()))
        self.assertIn('Stop iki kez', plan['diger_hooklar_notu'])
        self.assertIn('harnesses/antigravity', plan['diger_hooklar_notu'])
        # Claude Code and Codex registrations can be switched off or handed over since hooks/*.
        for switch in ('.beyin-parts.json', 'hooks/claude', 'hooks/codex', '"off"', '"replaced"'):
            self.assertIn(switch, plan['diger_hooklar_notu'])
        self.assertNotIn('henüz yok', plan['diger_hooklar_notu'])
        # Beyin's own Antigravity handlers are left out of that file, so nothing runs twice there.
        plan = self.plan('--exclude-component', 'harnesses/antigravity')
        self.assertEqual(by_key(plan['diger_hooklar']),
                         by_key([row for row in expected_rows() if row['file'] != '.agents/hooks.json']))

    def test_plan_on_a_vault_without_other_hooks_lists_none(self):
        plan = self.plan()
        self.assertEqual(plan['diger_hooklar'], [])
        self.assertNotIn('diger_hooklar_notu', plan)

    def test_doctor_on_a_vault_without_other_hooks_lists_none(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        clean = self.doctor()
        self.assertEqual(clean['katman']['diger_hooklar'], [])
        self.assertNotIn('diger_hooklar_notu', clean['katman'])
        self.assertNotIn('Başka kancalar', self.doctor('--human'))

    def test_install_keeps_other_handlers_and_doctor_reports_them_as_information(self):
        seed_engine(self.vault)
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('diger_hooklar', json.loads(result.stdout))
        # The default install still keeps the other engine next to Beyin's handler on every event.
        settings = json.loads((self.vault / '.claude/settings.local.json').read_text(encoding='utf-8'))
        for event in CLAUDE_EVENTS:
            commands = [h['command'] for group in settings['hooks'][event] for h in group['hooks']]
            self.assertEqual(len(commands), 2, event)
            self.assertTrue(any('vault_runtime.py' in command for command in commands))
            # On Windows the runner is inside powershell.exe -EncodedCommand, never in the command text.
            self.assertTrue(any('beyin_v3_hook.py' in readable(command) for command in commands))
        before = snapshot(self.vault), snapshot(self.state)
        report = self.doctor()
        self.assertEqual(by_key(report['katman']['diger_hooklar']), by_key(expected_rows()))
        self.assertIn('Stop iki kez', report['katman']['diger_hooklar_notu'])
        self.assertNotEqual(report['status'], 'needs_attention')
        human = self.doctor('--human')
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        self.assertIn('Başka kancalar (bilgi): ', human)
        self.assertIn('.codex/hooks.json Stop (vault_runtime.py)', human)
        self.assertIn('.agents/hooks.json PreInvocation (vault_runtime.py)', human)
        self.assertNotIn('PreToolUse', human)
        # A rerun plan over the installed vault sees the same handlers and none of Beyin's.
        self.assertEqual(by_key(self.plan()['diger_hooklar']), by_key(expected_rows()))




class NamedHookRecallTest(unittest.TestCase):
    def check_prompts(self, notes, cases, folders=None):
        root = Path(self.enterContext(ScratchDirectory()))
        vault, state = root / 'vault', root / 'state'
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        vault.mkdir()
        install_here(vault, state, env, repeated=False).check_returncode()
        if folders:
            (vault / '.beyin-projects.json').write_text(
                json.dumps(dict(folders=folders, shared_unscoped=True)), encoding='utf-8')
        for path, body in notes.items():
            (vault / path).parent.mkdir(parents=True, exist_ok=True)
            (vault / path).write_text(body, encoding='utf-8')
        run_here(vault / 'beyin.py', ['sync'], vault, env).check_returncode()
        # These rows measure content, so a slow runner must not empty them (HOOK_BUDGET).
        hook = patient_hook(root, vault / '.claude/scripts/beyin_v3_hook.py')
        args = ['--vault', vault, '--state', state, '--harness', 'claude']
        for number, (prompt, expected, *project) in enumerate(cases):
            with self.subTest(prompt=prompt, project=project):
                payload = dict(hook_event_name='UserPromptSubmit', session_id=f'case-{number}', prompt=prompt,
                               cwd=str(vault))
                if project:
                    payload['project'] = project[0]
                process = run_here(hook, args, vault, env, payload)
                self.assertEqual(process.returncode, 0, process.stderr)
                context = json.loads(process.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')
                delivered = [path for path in notes if path in context]
                if expected is None:  # underspecified, allow silence
                    self.assertLessEqual(set(delivered), {'notes/zorblat.md'})
                else:
                    self.assertEqual(delivered, expected)

    def test_name_and_negative_controls(self):
        pump = 'notes/zorblat.md'
        notes = {
            pump: '# Zorblat pump manual\n\nZorblat is the name of the irrigation pump in the east '
                  'field. It needs a new gasket every spring and runs at two bar.',
            'notes/reservation.md': '---\naliases: [Atlas]\n---\n# Reservation\n\nOur booking code is R812.',
        }
        self.check_prompts(notes, [
            ('Zorblat', [pump]),
            ('What pressure does the Zorblat irrigation pump run at?', [pump]),
            ('Fix everything according to Zorblat', None),
            ('How would Zorblat solve this situation', None),
            ('Fix everything according to the plan', []),
            ('Where are the Atlas Mountains?', []),
            ('Reverse the letters in Zorblat', []),
            ('Translate the word Atlas to Greek', []),
        ])

    def test_project_scope(self):
        project = 'lale-bahce'
        target = 'projects/lale-bahce/Kararlar.md'
        other = 'projects/deniz/Kararlar.md'
        notes = {
            target: '# Lale Bahce kararlar\n\nLale Bahce planlama ve tasarım kararları.\n',
            other: '# Deniz kararlar\n\nDeniz mercan iskelesi yenileme kararları.\n',
            **{f'ortak-{i}.md': f'# Ortak kararlar {i}\n\nKararlar ve rapor {i}.\n' for i in range(10)},
        }
        prompt = 'Lale Bahce kararlar'
        other_prompt = 'Deniz mercan iskelesi yenileme'
        self.check_prompts(notes, [
            (prompt, [target]), (prompt, [target], project),
            ('Lale Bahce planlama ve tasarım kararları', [target], project),
            ('Lale Bahce', [], project), ('Lale Bahce kuvars fiyordu', [], project),
            (other_prompt, [other], 'deniz'), (other_prompt, [], project),
        ], {'projects/lale-bahce': project, 'projects/deniz': 'deniz'})

    def test_relevance_and_recall(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault = root / 'vault'
        vault.mkdir()
        store = MemoryStore(root / 'runtime', vault)
        self.addCleanup(store.close)

        def ingest(name, text, source, month='09'):
            path = vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            store.ingest({'id': name, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                          'text': text, 'facts': {}, 'source': source, 'updated_at': f'2026-{month}-01T10:00:00Z'})

        def ids(query, **kwargs):
            return [r['id'] for r in store.candidates(query, **kwargs)]

        # More shared terms and more recent than the focused note.
        hub = 'Project hub. ' + ' '.join(f'topic{i}' for i in range(400)) + ' Mentions: deploy, calendar, budget.'
        ingest('hub', hub, 'projects/hub.md', '10')
        ingest('target', 'Deploy calendar: releases go out on Tuesdays after the freeze.', 'knowledge/deploy-calendar.md')
        ingest('grocery', 'Grocery list for the weekend: apples, bread, olive oil.', 'notes/grocery.md')
        self.assertEqual(ids('deploy calendar budget')[:2], ['target', 'hub'])
        self.assertEqual(ids('budget'), ['hub'])
        weak = 'what was the budget for the office party'
        self.assertEqual(ids(weak), ['hub'])
        self.assertEqual(ids(weak, strict=True), [])

        # Frequency can beat a shorter note mentioning both terms.
        about = ('Rollback plan. Rollback the release first; rollback order matters. Each rollback '
                 'is verified, and the rollback plan names an owner, a window, the schema, '
                 'the cache, the queue, the dashboards and the pager rotation.')
        mention = 'Weekly sync: hiring, offsite, rollback plan.'
        ingest('mention', mention, 'notes/weekly-sync.md', '10')
        ingest('about', about, 'knowledge/rollback.md')
        self.assertEqual(ids('rollback plan')[:2], ['about', 'mention'])


if __name__ == '__main__':
    unittest.main()
