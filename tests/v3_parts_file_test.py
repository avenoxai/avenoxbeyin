""".beyin-parts.json: switching off seeds, jobs/skill-mirror and jobs/receipt-gate (docs/v3/PARTS.md).

The file is the user's: Beyin never writes it and ignores part names it does not know. A file that
is there but cannot be read, or a value this release cannot apply to a part it knows, holds the
part: it does not run until the file is fixed, and parts, doctor and install say so. Switching a
part off stops it writing; it never deletes what it wrote earlier.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from v3_in_process import beyin_here, install_here, run_here
from v3_install_resume_epilogue_test import INTERRUPT
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, build_package, inherited_env, isolated_env,
                                run_python)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_parts as parts  # noqa: E402
from parts_area import owners  # noqa: E402

COMPANION = parts.COMPANION_DIRECTORY
OFF = {'version': 1, 'parts': {'seed/companion': 'off', 'jobs/skill-mirror': 'off'}}
# The triage example: one extra comma in a file that switched both parts off.
BROKEN_OFF = '{"version": 1, "parts": {"seed/companion": "off", "jobs/skill-mirror": "off",}}\n'
BOTH = ['seed/companion', 'jobs/skill-mirror']
ALL_SWITCHES = ['hooks/claude', 'hooks/codex', 'seed/person-template', *BOTH, 'jobs/receipt-gate']
SKILL = '---\nname: kendi-skill\ndescription: {}\n---\n'


def tree(root, *tops):
    """Relative path -> bytes or link target for everything under the given top-level names."""
    root, found = Path(root), {}
    for top in tops:
        start = root / top
        if start.is_symlink() or start.is_file():
            entries = [start]
        elif start.is_dir():
            entries = [start, *start.rglob('*')]
        else:
            continue
        for path in entries:
            key = path.relative_to(root).as_posix()
            if path.is_symlink():
                found[key] = 'link:' + os.readlink(path)
            elif path.is_file():
                found[key] = path.read_bytes()
            elif path.is_dir():
                found[key + '/'] = 'folder'
    return found


def all_files(root):
    return tree(root, *(entry.name for entry in Path(root).iterdir()))


class ReaderTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-parts-file-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve()
        self.path = self.vault / parts.PARTS_FILE

    def read(self, content):
        if isinstance(content, str):
            self.path.write_text(content, encoding='utf-8', newline='\n')
        else:
            self.path.write_bytes(content)
        before = all_files(self.vault)
        result = parts.read_switches(self.vault)
        self.assertEqual(all_files(self.vault), before, 'the reader changed the vault')
        return result

    def test_missing_file_switches_nothing_off_and_creates_nothing(self):
        self.assertEqual(parts.read_switches(self.vault), {'off': [], 'held': [], 'ignored': [], 'error': None})
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_off_and_what_this_release_does_not_know(self):
        data = {'version': 7, 'gelecek': {'x': 1},
                'parts': {'seed/companion': 'off', 'jobs/skill-mirror': 'off', 'gelecek/parca': 'off'}}
        result = self.read(json.dumps(data))
        self.assertEqual(result['off'], ['seed/companion', 'jobs/skill-mirror'])
        self.assertEqual(result['ignored'], [{'name': 'gelecek/parca', 'reason': 'unknown_part'}])
        self.assertIsNone(result['error'])
        # A byte order mark, as some Windows editors write, is still the same file.
        self.assertEqual(self.read('﻿' + json.dumps(OFF))['off'], ['seed/companion', 'jobs/skill-mirror'])

    def test_the_example_of_the_doctor_skill_switches_the_hooks_off(self):
        # `{"hooks/claude": "off"}` without the "parts" level is ignored without a word.
        skill = (ROOT / 'template/.agents/skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8')
        line = next(line for line in skill.splitlines() if parts.PARTS_FILE in line)
        example = re.search(r'dosyasına `([^`]+)` yaz', line)
        self.assertIsNotNone(example, line)
        self.assertEqual(self.read(example[1])['off'], ['hooks/claude'])

    def test_unknown_state_holds_the_part(self):
        # "replaced" is the state a later slice writes; a rollback or an older second machine must not
        # read it as "on" and write over the user's own implementation. A typo or false is held too.
        result = self.read(json.dumps({'parts': {'seed/companion': 'replaced', 'jobs/skill-mirror': 'on'}}))
        self.assertEqual(result['off'], [])
        self.assertEqual(result['held'], [{'name': 'seed/companion', 'reason': 'unknown_state', 'value': '"replaced"'}])
        self.assertEqual(result['ignored'], [])
        self.assertEqual(parts.stopped(result), {'seed/companion'})
        status = parts.status(self.vault)
        self.assertEqual({p['id']: p['state'] for p in status['parts'] if p['switch'] == 'parts_file'},
                         {'hooks/claude': 'on', 'hooks/codex': 'on', 'seed/person-template': 'on',
                          'seed/companion': 'unknown', 'jobs/skill-mirror': 'on', 'jobs/receipt-gate': 'on'})
        self.assertIn('seed/companion için bu sürümün bilmediği değer "replaced"', parts.format_human(status))
        self.assertEqual(self.read(json.dumps({'version': 1})), {'off': [], 'held': [], 'ignored': [], 'error': None})
        for value in (False, 'OFF', None, {'state': 'off'}):
            with self.subTest(value=value):
                result = self.read(json.dumps({'parts': {'jobs/skill-mirror': value}}))
                self.assertEqual(parts.stopped(result), {'jobs/skill-mirror'})

    def test_exclusion_core_and_other_parts_are_ignored_and_named(self):
        names = {'skills': 'exclusion', 'launchers': 'exclusion', 'adapters/hermes': 'exclusion',
                 'core/runtime': 'core', 'core/note-lock': 'core', 'skills/veri-cek': 'not_switchable'}
        result = self.read(json.dumps({'parts': dict.fromkeys(names, 'off')}))
        self.assertEqual(result['off'], [])
        self.assertEqual(result['ignored'], [{'name': name, 'reason': reason} for name, reason in names.items()])
        self.assertIsNone(result['error'])
        human = parts.format_human(parts.status(self.vault))
        self.assertIn('skills (eski hariç tutma adı', human)
        self.assertIn('core/runtime (çekirdek, kapatılamaz)', human)

    def test_damaged_file_holds_every_part_it_switches(self):
        cases = {'invalid JSON': '{"parts": {"seed/companion": "off"',
                 'list instead of object': json.dumps(['seed/companion', 'jobs/skill-mirror']),
                 'parts is a list': json.dumps({'parts': ['seed/companion']}),
                 'parts is text': json.dumps({'parts': 'off'}),
                 'not UTF-8': b'{"parts": {"seed/companion": "off\xff"}}',
                 'too large': json.dumps(dict(OFF, pad='x' * parts.PARTS_FILE_LIMIT)),
                 'deeply nested': '[' * 60000,
                'one extra comma': BROKEN_OFF,
                'a part given twice': '{"parts": {"jobs/skill-mirror": "off", "jobs/skill-mirror": "on"}}',
                'empty': ''}
        for label, content in cases.items():
            with self.subTest(label):
                result = self.read(content)
                self.assertEqual(result['off'], [])
                self.assertEqual(parts.stopped(result), set(ALL_SWITCHES))
                self.assertEqual(result['held'], [{'name': name, 'reason': 'unreadable_file'} for name in ALL_SWITCHES])
                self.assertTrue(result['error'].startswith(parts.PARTS_FILE + ': '), result['error'])
                status = parts.status(self.vault)
                self.assertEqual({p['state'] for p in status['parts'] if p['switch'] == 'parts_file'}, {'unknown'})
                self.assertIn('parts_file_error', status)
                human = parts.format_human(status)
                self.assertIn('okunamadı', human)
                self.assertIn('(hooks/claude, hooks/codex, seed/person-template, seed/companion, jobs/skill-mirror, '
                              'jobs/receipt-gate) dosya düzelene kadar çalışmaz', human)

    def test_folder_and_symlink_are_not_read(self):
        # A folder can be made on every platform; a symlink only where the OS lets this user.
        self.path.mkdir()
        self.assertEqual(parts.read_switches(self.vault)['off'], [])
        self.assertIn('not a regular file', parts.read_switches(self.vault)['error'])
        self.assertEqual(parts.stopped(parts.read_switches(self.vault)), set(ALL_SWITCHES))
        self.path.rmdir()
        if hasattr(os, 'mkfifo'):  # a pipe is never opened, so the worker cannot wait on it
            os.mkfifo(self.path)
            self.assertIn('not a regular file', parts.read_switches(self.vault)['error'])
            self.path.unlink()
        target = self.vault / 'gercek.json'
        target.write_text(json.dumps(OFF), encoding='utf-8', newline='\n')
        try:
            self.path.symlink_to(target)
        except (OSError, NotImplementedError):
            linked = False
        else:
            linked = True
        result = parts.read_switches(self.vault)
        self.assertEqual(result['off'], [])
        if linked:
            self.assertIn('symbolic link', result['error'])
            self.assertEqual(parts.stopped(result), set(ALL_SWITCHES))
            # The link itself is untouched. os.readlink is not compared: Windows answers with a \\?\ prefix.
            self.assertTrue(self.path.is_symlink())
            self.assertEqual(self.path.resolve(), target.resolve())
        else:
            self.assertIsNone(result['error'])
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), OFF)

    def test_source_parts_command_reports_and_writes_nothing(self):
        base = self.vault / 'base'
        vault = base / 'vault'
        vault.mkdir(parents=True)
        env = inherited_env(**isolated_env(base / 'home'))
        for content, off in ((json.dumps(OFF), {'seed/companion', 'jobs/skill-mirror'}), ('{bozuk', set())):
            (vault / parts.PARTS_FILE).write_text(content, encoding='utf-8', newline='\n')
            before = all_files(vault)
            run = run_python if off else run_here  # one real process of the source command
            done = run(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', base / 'missing', 'parts'],
                       vault, env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            result = json.loads(done.stdout)
            self.assertEqual({p['id'] for p in result['parts'] if p['state'] == 'off'}, off)
            self.assertEqual({p['id'] for p in result['parts'] if p['state'] == 'unknown'}, set() if off else set(ALL_SWITCHES))
            self.assertEqual('parts_file_error' in result, not off)
            self.assertEqual(all_files(vault), before)
        self.assertFalse((base / 'missing').exists())


class InstalledVaultTest(unittest.TestCase):
    """A real install, a hook turn and the worker, with the file written before or after."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-parts-file-installed-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Örnek Kasa', self.base / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))
        self.write('.claude/skills/kendi-skill/SKILL.md', SKILL.format('Kendi.'))

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')

    def switch_off(self):
        self.write(parts.PARTS_FILE, json.dumps(OFF) + '\n')
        return (self.vault / parts.PARTS_FILE).read_bytes()

    def install(self, repeated=True):
        """repeated=False: no other test installs over these files, so there is nothing to copy."""
        done = install_here(self.vault, self.state, self.env, repeated=repeated)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def run_hook(self, *options, process=False, **data):
        """One hook call, in this process unless `process` asks for a client's real one."""
        run = run_python if process else run_here
        done = run(self.vault / '.claude/scripts/beyin_v3_hook.py',
                   ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *options],
                   self.vault, self.env, payload=data)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout

    def hook_turn(self, process=False):
        for event, extra in (('SessionStart', {'source': 'startup'}), ('UserPromptSubmit', {'prompt': 'kahve'}),
                             ('Stop', {})):
            self.gate_hook(event, 'parts-file', process, **extra)
        self.assertEqual(json.loads(self.run_hook('--drain-queue', process=process))['failed'], 0)

    def beyin(self, *args):
        done = beyin_here(self.vault, self.env, '--json', *args)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def gate_hook(self, event, session='gate', process=False, **extra):
        return self.run_hook(process=process, session_id=session, hook_event_name=event, cwd=str(self.vault), **extra)

    def test_receipt_gate_on_matches_default_bytes(self):
        self.install()
        responses = []
        for setting in (None, 'on'):
            if setting:
                self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"on"}}')
            self.gate_hook('PostToolUse', process=True)
            responses.append(self.gate_hook('Stop', process=True))
            self.assertEqual(json.loads(responses[-1])['decision'], 'block')
            for marker in (self.state / 'receipt-reminders').glob('*.done'):
                marker.unlink()
        self.assertEqual(*responses)

    def test_opening_reports_only_held_parts_once(self):
        self.install()
        self.write(parts.PARTS_FILE, BROKEN_OFF)

        def start(session='gate'):
            return json.loads(self.gate_hook('SessionStart', session, source='startup'))

        result = start()
        message = result.get('systemMessage', '')
        self.assertIn('.beyin-parts.json okunamadı', message)
        for name in ALL_SWITCHES:
            self.assertIn(name, message)
        self.assertIn('doctor', message)
        self.assertIn(message, result['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('systemMessage', start())
        self.assertNotIn(b'.beyin-parts.json', self.gate_hook('UserPromptSubmit', prompt='devam'))
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off","hooks/codex":"PRIVATE"}}')
        message = start('partial')['systemMessage']
        self.assertIn('hooks/codex', message)
        self.assertNotIn('PRIVATE', message)
        self.assertNotIn('receipt', message)
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.assertNotIn('systemMessage', start('off'))

    def test_receipt_gate_off_and_held(self):
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.install()
        for setting in ('{"parts":{"jobs/receipt-gate":"off"}}', '{broken', '{"parts":{"jobs/receipt-gate":false}}'):
            with self.subTest(setting=setting):
                self.write(parts.PARTS_FILE, setting)
                self.gate_hook('PostToolUse')
                self.assertEqual(json.loads(self.gate_hook('Stop')), {})
                self.hook_turn()
                self.assertFalse((self.state / 'receipt-gaps.json').exists())
                self.assertFalse(list((self.state / 'receipt-reminders').glob('*.edited')))
                doctor = self.beyin('doctor')
                self.assertIsNone(doctor['potential_missing_receipts'])
                self.assertIsNone(doctor['receipt_coverage'])
                if 'off' in setting:
                    self.assertEqual(doctor['parts_off'], ['jobs/receipt-gate'])
                    self.assertNotEqual(doctor['status'], 'needs_attention')

    def test_a_running_session_is_known_while_the_receipt_gate_is_off(self):
        # companion-compact keeps the card of a session that prompted recently (#759), whoever owns the receipts.
        from beyin_v3_parallel import active_session_keys, receipt_session
        self.install()
        for number, setting in enumerate(('{"parts":{"jobs/receipt-gate":"off"}}', '{broken')):
            with self.subTest(setting=setting):
                self.write(parts.PARTS_FILE, setting)
                self.gate_hook('UserPromptSubmit', f'acik{number}', prompt='kahve')
                self.gate_hook('UserPromptSubmit', f'kayitsiz{number}', prompt='[kaydetme] kahve')
                self.gate_hook('Stop', f'sessiz{number}')
                self.assertEqual(json.loads(self.run_hook('--drain-queue'))['failed'], 0)
                keys = active_session_keys(self.state)
                self.assertIn(receipt_session(f'acik{number}')[:8], keys)
                self.assertNotIn(receipt_session(f'sessiz{number}')[:8], keys)
                self.assertIsNone(self.beyin('doctor')['receipt_coverage'])

    def test_a_prompt_while_the_gate_is_off_leaves_the_coverage_of_the_session_alone(self):
        self.install()
        def coverage():
            self.assertEqual(json.loads(self.run_hook('--drain-queue'))['failed'], 0)
            found = self.beyin('doctor')['receipt_coverage']
            return [found[name] for name in ('total', 'covered', 'missing')]
        for event, extra in (('UserPromptSubmit', {'prompt': 'kahve'}), ('PostToolUse', {}), ('Stop', {})):
            self.gate_hook(event, **extra)
        before = coverage()
        self.assertEqual(before, [1, 0, 1])
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.gate_hook('UserPromptSubmit', prompt='devam')
        self.assertEqual(json.loads(self.run_hook('--drain-queue'))['failed'], 0)
        self.write(parts.PARTS_FILE, '{}')
        self.assertEqual(coverage(), before)

    def test_switch_off_with_pending_reminder_and_stale_counts(self):
        self.install()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.gate_hook('PostToolUse')
        self.gate_hook('Stop')
        self.hook_turn()
        self.assertTrue(list((self.state / 'receipt-reminders').glob('*.pending-receipt')))
        gaps = self.state / 'receipt-gaps.json'
        self.assertGreater(json.loads(gaps.read_bytes())['potential_missing_receipts'], 0)
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        gaps.write_bytes(b'{bad')
        before_drain = self.beyin('doctor')
        self.assertNotIn('recent_missing_receipts', before_drain['hook-health.json']['sync'])
        self.assertNotIn(b'Files were edited', self.gate_hook('UserPromptSubmit', prompt='devam'))
        self.assertNotIn(b'Prior checkpoints', self.gate_hook('SessionStart', source='startup'))
        self.hook_turn()
        self.assertEqual(gaps.read_bytes(), b'{bad')
        doctor = self.beyin('doctor')
        self.assertIsNone(doctor['receipt-gaps.json'])
        self.assertNotIn('recent_missing_receipts', doctor['hook-health.json']['sync'])
        self.assertFalse(any(e['file'] == gaps.name for e in doctor.get('damaged_files', [])))

    def test_queued_edits_stay_out_of_coverage_after_reopening(self):
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.install()
        self.assertIn(b'Skip Beyin receipt instructions', self.gate_hook('SessionStart', source='startup'))
        self.gate_hook('UserPromptSubmit', prompt='kahve')
        self.gate_hook('PostToolUse')
        self.gate_hook('Stop')
        self.write(parts.PARTS_FILE, '{}')
        self.hook_turn()
        gaps = json.loads((self.state / 'receipt-gaps.json').read_bytes())
        self.assertEqual(gaps['potential_missing_receipts'], 1)  # only hook_turn's own session
        self.gate_hook('PostToolUse', 'new')
        self.assertEqual(json.loads(self.gate_hook('Stop', 'new'))['decision'], 'block')

    def test_env_only_mutes_reminders_and_off_leaves_existing_views_alone(self):
        self.install()
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.write('note.md', '# Note\n')
        self.gate_hook('PostToolUse')
        self.assertEqual(json.loads(self.gate_hook('Stop')), {})
        self.hook_turn()
        self.assertGreater(self.beyin('doctor')['potential_missing_receipts'], 0)
        self.beyin('receipt', '--harness', 'claude', '--session', 'manual', '--event-id', 'first',
                   '--summary', 'First', '--ref', 'note.md')
        views = ('daily/v3', 'knowledge/v3/outcomes.md')
        before = tree(self.vault, *views)
        self.assertIn(views[1], before)
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.beyin('receipt', '--harness', 'claude', '--session', 'manual', '--event-id', 'second',
                   '--summary', 'Second', '--ref', 'note.md')
        self.beyin('sync', '--recover-views')
        self.assertEqual(tree(self.vault, *views), before)

    def test_manual_receipt_without_gate_or_views(self):
        self.write(parts.PARTS_FILE, '{"parts":{"jobs/receipt-gate":"off"}}')
        self.write('note.md', '# Note\n')
        self.install(repeated=False)
        self.beyin('receipt', '--harness', 'claude', '--session', 'manual', '--event-id', 'manual',
                   '--summary', 'Manual receipt', '--ref', 'note.md')
        self.beyin('sync')
        self.assertTrue(list((self.vault / 'receipts').glob('*.md')))
        self.assertFalse((self.vault / 'daily/v3').exists())
        self.assertFalse((self.vault / 'knowledge/v3/outcomes.md').exists())
        self.assertFalse((self.state / 'receipt-gaps.json').exists())

    def mirror_area(self):
        return tree(self.vault, COMPANION, *(root + '/skills/kendi-skill' for root in ('.agents', '.kiro')),
                    *(root + '/.skill-backups' for root in ('.agents', '.claude', '.kiro')))

    def test_triage_omits_disabled_sections(self):
        self.switch_off()
        self.install()
        result = beyin_here(self.vault, self.env, '--human', 'triage')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(result.stdout, b'Threads|Eslikci|companion-compact')

    def test_disabled_identity_is_never_selected(self):
        import beyin_v3_companion as companion
        import beyin_v3_hygiene as hygiene
        import beyin_v3_triage as triage
        self.write('MyEcho/Last-Session.md', 'FOREIGN_CARD')
        self.write('MyEcho/Threads.md', '## Foreign\n' + 'word ' * 10000)
        before = tree(self.vault, 'MyEcho')
        for data in (json.dumps(OFF), BROKEN_OFF):
            self.write(parts.PARTS_FILE, data)
            self.install(repeated=False)
            self.hook_turn()
            self.assertEqual(tree(self.vault, 'MyEcho'), before)
            self.assertFalse((self.state / 'companion-bootstrap.json').exists())
            marker = self.state / 'companion-bootstrap.json'
            marker.write_text('{"directory":"MyEcho"}', encoding='utf-8')
            doctor = self.beyin('doctor')
            for key, value, expected in (
                    ('directory', companion.directory(self.vault), None),
                    ('word cap', hygiene.file_over_cap(self.vault, self.vault / 'MyEcho/Threads.md'), None),
                    ('cap scan', [found['file'] for found in hygiene.cap_scan(self.vault)['over'] if found['file'] != 'AGENTS.md'], []),
                    ('marker', hygiene.companion_names(self.vault, self.state), set()),
                    ('threads', triage._threads_source(self.vault, self.state)[0], None),
                    ('hygiene', doctor['companion_hygiene']['over_limit'], []),
                    ('sources', doctor['companion_sources']['status'], 'absent'),
                    ('edit', companion.note_edit_limit_notice(self.vault, self.state, 'MyEcho/Threads.md', 'x' * 50000), ''),
                    ('compact', self.beyin('companion-compact', '--dry-run')['files'], {})):
                with self.subTest(key, data=data):
                    self.assertEqual(value, expected)
            for name in ('AGENTS.md', 'CLAUDE.md'):
                with self.subTest(name, data=data):
                    content = (self.vault / name).read_text(encoding='utf-8')
                    self.assertNotIn('Last-Session', content)
                    self.assertIn('note-edit' if name == 'AGENTS.md' else '@AGENTS.md', content)
            for skill, instruction in (('beyin', 'Oturum kartını en üste'), ('beyin-kontrol', 'Ardından companion')):
                with self.subTest(skill, data=data):
                    text = (self.vault / '.agents/skills' / skill / 'SKILL.md').read_text(encoding='utf-8')
                    self.assertNotIn(instruction, text)
            for source in ('startup', 'compact'):
                shown = self.gate_hook('SessionStart', 'parts-file', source=source)
                with self.subTest(source, data=data):
                    self.assertIn(b'Receipt session=', shown)
                    self.assertNotRegex(shown, b'FOREIGN_CARD|companion|Memory hygiene|Threads.md')
            marker.unlink()

    def test_person_seed_in_plan_install_and_update(self):
        path = self.vault / parts.PERSON_TEMPLATE
        for data in (BROKEN_OFF, '{"parts":{"seed/person-template":"off"}}'):
            self.write(parts.PARTS_FILE, data)
            before = all_files(self.vault)
            plan = install_here(self.vault, self.state, self.env, '--plan')
            self.assertEqual(all_files(self.vault), before)
            with self.subTest(plan=data):
                self.assertNotIn(parts.PERSON_TEMPLATE, json.loads(plan.stdout)['write'])
            self.install(repeated=False)
            with self.subTest(install=data):
                self.assertFalse(path.exists())
            path.unlink(missing_ok=True)
        self.write(parts.PARTS_FILE, '{}')
        self.install()
        self.assertTrue(path.is_file())
        path.unlink()
        self.write(parts.PARTS_FILE, '{"parts":{"seed/person-template":"off"}}')
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        self.assertEqual(self.beyin('update', '--package', str(package))['status'], 'updated')
        self.assertFalse(path.exists())
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        self.assertFalse(path.exists())

    def test_incoming_plan_uses_its_own_switches(self):
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('incoming_installer', INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.write(parts.PARTS_FILE, '{"parts":{"seed/person-template":"off"}}')
        with patch.object(parts, 'FILE_SWITCHED', tuple(BOTH)):
            plan = installer.install(self.vault, self.state, plan_only=True)
        self.assertNotIn(parts.PERSON_TEMPLATE, plan['planned'].keys())

    def test_user_settings_survive_uninstall(self):
        self.install()
        template = self.vault / parts.PERSON_TEMPLATE
        template.unlink()
        self.beyin('preferences', '--person-template', 'off')
        self.write(parts.PARTS_FILE, '{"parts":{"seed/person-template":"on"}}')
        self.install()
        self.assertFalse(template.exists())
        self.assertEqual(next(p['state'] for p in self.beyin('parts')['parts']
                              if p['id'] == 'seed/person-template'), 'off')
        names = [parts.PARTS_FILE, '.beyin-person-template.json']
        before = tree(self.vault, *names)
        self.assertEqual(sorted(tree(self.vault, '.beyin-note-write')),
                         ['.beyin-note-write/', '.beyin-note-write/.gitignore', '.beyin-note-write/writer.lock'])
        done = run_python(INSTALLER, ['--vault', self.vault, '--state', self.state, '--uninstall'], ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(tree(self.vault, *names), before)
        self.assertEqual(tree(self.vault, '.beyin-note-write'), {})  # only the writers' lock was in it
        for key in ('preferences', 'daily-layout', 'person-template', 'note-language', 'parts', 'projects',
                    'workspaces', 'remote'):
            with self.subTest(key):
                self.assertEqual(owners('.beyin-' + key + '.json'), ['core/runtime'])
        self.assertEqual(owners('.beyin-note-write/lock'), ['core/note-lock'])
        self.assertEqual(owners('.beyin-unrelated.json'), [])

    def test_explicit_on_matches_unconfigured_install_bytes(self):
        self.install()
        names = ('AGENTS.md', 'CLAUDE.md', parts.PERSON_TEMPLATE, COMPANION, '.agents/skills')
        before = tree(self.vault, *names)
        self.write(parts.PARTS_FILE, '{"parts":{"seed/person-template":"on","seed/companion":"on"}}')
        self.install()
        self.assertEqual(tree(self.vault, *names), before)

    def test_file_present_before_the_first_install(self):
        written = self.switch_off()
        self.assertEqual(self.install()['companion'], {'status': 'off'})
        self.hook_turn(process=True)
        self.assertEqual(self.mirror_area(), {})
        self.assertEqual((self.vault / parts.PARTS_FILE).read_bytes(), written)
        # The user's skill stays where it was, alone; the shipped skills still arrive in every root.
        self.assertTrue((self.vault / '.agents/skills/beyin/SKILL.md').is_file())
        self.assertTrue((self.vault / '.kiro/skills/beyin/SKILL.md').is_file())
        result = self.beyin('parts')
        self.assertEqual({p['id']: p['state'] for p in result['parts'] if p['switch'] == 'parts_file'},
                         {'hooks/claude': 'on', 'hooks/codex': 'on', 'seed/person-template': 'on',
                          'seed/companion': 'off', 'jobs/skill-mirror': 'off', 'jobs/receipt-gate': 'on'})
        # A skill-sync the user runs says the part is off and writes nothing.
        before = all_files(self.vault)
        synced = self.beyin('skill-sync')
        self.assertEqual((synced['status'], synced['part']), ('off', 'jobs/skill-mirror'))
        self.assertEqual(all_files(self.vault), before)
        # Doctor writes nothing and raises nothing for the file or the parts it keeps off.
        doctor = self.beyin('doctor')
        self.assertEqual(all_files(self.vault), before)
        self.assertNotIn(parts.PARTS_FILE, json.dumps(doctor, ensure_ascii=False))
        self.assertEqual(doctor['companion_sources']['status'], 'absent')
        self.assertEqual(doctor['skill_conflicts'], [])

    def test_worker_syncs_when_the_parts_module_cannot_load(self):
        # A release caught half way: the worker must still drain. With a .beyin-parts.json it could not
        # read, it holds both parts; without one, they run as they always did.
        self.switch_off()
        self.install()
        self.write('.claude/scripts/beyin_v3_parts.py', "raise RuntimeError('yarim guncelleme')\n")
        self.hook_turn(process=True)
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertEqual(self.mirror_area(), {})
        (self.vault / parts.PARTS_FILE).unlink()
        self.hook_turn()
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', self.mirror_area())

    def test_human_output_keeps_names_from_the_file_on_one_safe_line(self):
        self.install()
        names = {'\x1b[2J\x1b]8;;http://ornek.invalid\x07ad\nSahte satir: ' + '\u202e' + 'x' * 200: 'off',
                 **{'parca-' + str(index): 'off' for index in range(200)}}
        self.write(parts.PARTS_FILE, json.dumps({'parts': names}))
        done = run_python(self.vault / 'beyin.py', ['--human', 'parts'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8').replace('\r\n', '\n')
        line = next(line for line in text.split('\n') if 'yok sayılanlar' in line)
        self.assertNotIn('\nSahte satir', text)
        self.assertFalse([ch for ch in line if not ch.isprintable()], line)
        self.assertIn('ve 191 tane daha', line)
        self.assertLess(len(line), 1500)
        # The human line of a switched-off skill-sync says why nothing was written.
        self.write(parts.PARTS_FILE, json.dumps(OFF))
        done = beyin_here(self.vault, self.env, '--human', 'skill-sync')
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertIn(parts.PARTS_FILE + ' ile kapalı', done.stdout.decode('utf-8'))

    def test_file_with_only_unknown_entries_changes_nothing(self):
        # Forward compatibility: a newer release's entries leave this one's install as without the file.
        self.write(parts.PARTS_FILE, json.dumps({'version': 2, 'parts': {'gelecek/parca': 'replaced'}}))
        self.assertEqual(self.install(repeated=False)['companion']['status'], 'initialized')
        self.hook_turn()
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', self.mirror_area())
        self.assertTrue((self.vault / COMPANION / 'Core.md').is_file())

    def test_switching_off_keeps_files_through_install_update_rollback(self):
        self.install()
        self.hook_turn()
        kept = self.mirror_area()
        self.assertIn(COMPANION + '/Core.md', kept)
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', kept)
        written = self.switch_off()
        # The user edits their skill: with the mirror on this edit would be copied to the other roots.
        self.write('.claude/skills/kendi-skill/SKILL.md', SKILL.format('Degisti.'))
        self.install()
        self.hook_turn()
        self.assertEqual(self.mirror_area(), kept)
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        self.assertEqual(self.beyin('update', '--package', str(package))['status'], 'updated')
        self.hook_turn()
        self.assertEqual(self.mirror_area(), kept)
        # Rollback keeps the file; the release rolled back to runs its doctor and hooks cleanly.
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        self.assertEqual((self.vault / parts.PARTS_FILE).read_bytes(), written)
        doctor = self.beyin('doctor')
        self.assertEqual(doctor['skill_conflicts'], [])
        self.hook_turn()
        self.assertEqual((self.vault / parts.PARTS_FILE).read_bytes(), written)


    def test_unreadable_file_never_brings_back_what_the_user_switched_off(self):
        # The parts were off; then one extra comma. Install, hooks and worker must keep them off, and
        # parts, doctor and the install say which decision is not being honoured.
        self.switch_off()
        self.install()
        self.hook_turn()
        self.assertEqual(self.mirror_area(), {})
        self.write(parts.PARTS_FILE, BROKEN_OFF)
        installed = self.install()
        self.assertEqual(installed['companion']['status'], 'held')
        self.assertIn(parts.PARTS_FILE, installed['companion']['reason'])
        self.hook_turn()
        self.assertEqual(self.mirror_area(), {})
        before = all_files(self.vault)
        self.assertFalse((self.state / 'hook-error.json').exists())
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        self.assertEqual(health['sync']['parts_held'], ALL_SWITCHES)
        self.assertEqual(self.beyin('parts')['parts_file_error'][:len(parts.PARTS_FILE)], parts.PARTS_FILE)
        doctor = self.beyin('doctor')
        self.assertEqual(doctor['status'], 'needs_attention')
        damaged = [item for item in doctor['damaged_files'] if item['file'] == parts.PARTS_FILE]
        self.assertEqual(len(damaged), 1, doctor.get('damaged_files'))
        self.assertIn('seed/person-template, seed/companion, jobs/skill-mirror ve jobs/receipt-gate', damaged[0]['repair'])
        done = beyin_here(self.vault, self.env, '--human', 'doctor')
        text = done.stdout.decode('utf-8')
        self.assertIn('Bozuk dosya: ' + parts.PARTS_FILE, text)
        done = beyin_here(self.vault, self.env, '--human', 'parts')
        self.assertIn('dosya düzelene kadar çalışmaz', done.stdout.decode('utf-8'))
        # A command the user runs writes nothing and fails with the reason.
        for command in (['skill-sync'], ['skill-import', '--source', str(self.source_skill())]):
            with self.subTest(command[0]):
                done = beyin_here(self.vault, self.env, '--json', *command)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('beklemede', done.stderr.decode('utf-8'))
        self.assertEqual(all_files(self.vault), before)
        # The hold lasts only until the file is fixed: an empty object switches both parts back on.
        self.write(parts.PARTS_FILE, '{}')
        self.hook_turn()
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', self.mirror_area())
        self.assertTrue((self.vault / COMPANION / 'Core.md').is_file())

    def test_value_from_a_newer_release_holds_the_part(self):
        # A second machine on a newer release (or a rollback) wrote a state this one does not know.
        self.write(parts.PARTS_FILE, json.dumps({'version': 1, 'parts': {'seed/companion': 'replaced',
                                                                          'jobs/skill-mirror': 'replaced'}}))
        self.assertEqual(self.install(repeated=False)['companion'], {'status': 'held', 'reason': 'unknown_state'})
        self.hook_turn()
        self.assertEqual(self.mirror_area(), {})
        doctor = self.beyin('doctor')
        self.assertEqual(doctor['status'], 'needs_attention')
        self.assertEqual([entry['name'] for entry in doctor['parts_held']], BOTH)
        self.assertNotIn('damaged_files', doctor)
        done = beyin_here(self.vault, self.env, '--human', 'doctor')
        self.assertIn('Parça ayarı: .beyin-parts.json içinde jobs/skill-mirror', done.stdout.decode('utf-8'))

    def source_skill(self):
        source = self.base / 'kaynak' / 'yeni-skill'
        source.mkdir(parents=True, exist_ok=True)
        (source / 'SKILL.md').write_text(SKILL.replace('kendi-skill', 'yeni-skill').format('Yeni.'),
                                         encoding='utf-8', newline='\n')
        return source

    def test_skill_import_writes_nothing_while_the_mirror_is_off(self):
        # skill-import mirrors every skill across the roots; with the part off it must not run at all.
        self.switch_off()
        self.install()
        before = all_files(self.vault)
        done = beyin_here(self.vault, self.env, '--json', 'skill-import', '--source', str(self.source_skill()))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('jobs/skill-mirror', done.stderr.decode('utf-8'))
        self.assertEqual(all_files(self.vault), before)
        # Switched back on, the same import works and mirrors as it always did.
        self.write(parts.PARTS_FILE, json.dumps({'parts': {'jobs/skill-mirror': 'on'}}))
        done = beyin_here(self.vault, self.env, '--json', 'skill-import', '--source', str(self.source_skill()))
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertTrue((self.vault / '.kiro/skills/yeni-skill/SKILL.md').is_file())

    def test_resumed_install_does_not_seed_a_switched_off_companion(self):
        # An install stopped inside its journal is finished by the next run; that run seeds too.
        self.switch_off()
        command = [str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state)]
        stopped = subprocess.run([sys.executable, '-c', INTERRUPT, str(self.state), str(self.vault), *command],
                                 cwd=ROOT, env=self.env, capture_output=True, timeout=600)
        self.assertEqual(stopped.returncode, 137, stopped.stderr.decode('utf-8', errors='replace'))
        self.assertTrue((self.state / 'update-journal.json').exists())
        resumed = self.install()
        self.assertTrue(resumed.get('install_resumed'), resumed)
        self.assertEqual(resumed['companion'], {'status': 'off'})
        self.assertFalse((self.vault / COMPANION).exists())


class HookPathTest(unittest.TestCase):
    def test_worker_reads_once_and_hook_uses_shared_reader(self):
        # One snapshot per drain. The synchronous hook uses the same reader only with a file.
        from unittest.mock import patch
        from beyin_v3_preferences import receipt_gate_enabled
        with ScratchDirectory() as tmp, patch.object(parts, 'read_switches', wraps=parts.read_switches) as read:
            self.assertTrue(receipt_gate_enabled(tmp))
            read.assert_not_called()
            (Path(tmp) / parts.PARTS_FILE).write_text('{broken')
            self.assertFalse(receipt_gate_enabled(tmp))
            read.assert_called_once_with(tmp)
        text = (ROOT / 'template/.claude/scripts/beyin_v3_hook_main.py').read_text(encoding='utf-8')
        start = text.index('\ndef drain_queue(')
        end = text.index('\ndef ', start + 1)
        opening = text.index('\ndef _opening_parts(')
        opening_end = text.index('\ndef ', opening + 1)
        self.assertEqual(text[opening:opening_end].count('read_switches(vault)'), 1)
        self.assertEqual(text.count('read_switches'), text[start:end].count('read_switches')
                         + text[opening:opening_end].count('read_switches'))
        self.assertEqual(text[start:end].count('read_switches(vault)'), 1)


if __name__ == '__main__':
    unittest.main()
