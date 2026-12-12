""".beyin-parts.json: switching off seed/companion and jobs/skill-mirror (docs/v3/PARTS.md).

The file is the user's: Beyin never writes it, ignores what it does not know and treats a damaged
file as absent. Switching a part off stops it writing; it never deletes what it wrote earlier.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from v3_package_helpers import INSTALLER, ROOT, build_package, inherited_env, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_parts as parts  # noqa: E402

COMPANION = parts.COMPANION_DIRECTORY
OFF = {'version': 1, 'parts': {'seed/companion': 'off', 'jobs/skill-mirror': 'off'}}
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
        tmp = tempfile.TemporaryDirectory(prefix='v3-parts-file-')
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
        self.assertEqual(parts.read_switches(self.vault), {'off': [], 'ignored': [], 'error': None})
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

    def test_unknown_state_leaves_the_part_on(self):
        result = self.read(json.dumps({'parts': {'seed/companion': 'replaced', 'jobs/skill-mirror': 'on'}}))
        self.assertEqual(result['off'], [])
        self.assertEqual(result['ignored'], [{'name': 'seed/companion', 'reason': 'unknown_state'}])
        self.assertEqual(self.read(json.dumps({'version': 1}))['off'], [])
        self.assertEqual(self.read(json.dumps({'parts': {'seed/companion': False}}))['off'], [])

    def test_exclusion_core_and_other_parts_are_ignored_and_named(self):
        names = {'skills': 'exclusion', 'launchers': 'exclusion', 'adapters/hermes': 'exclusion',
                 'core/runtime': 'core', 'core/note-lock': 'core', 'hooks/claude': 'not_switchable',
                 'seed/person-template': 'not_switchable', 'skills/veri-cek': 'not_switchable'}
        result = self.read(json.dumps({'parts': dict.fromkeys(names, 'off')}))
        self.assertEqual(result['off'], [])
        self.assertEqual(result['ignored'], [{'name': name, 'reason': reason} for name, reason in names.items()])
        self.assertIsNone(result['error'])
        human = parts.format_human(parts.status(self.vault))
        self.assertIn('skills (eski hariç tutma adı', human)
        self.assertIn('core/runtime (çekirdek, kapatılamaz)', human)

    def test_damaged_file_switches_nothing_off(self):
        cases = {'invalid JSON': '{"parts": {"seed/companion": "off"',
                 'list instead of object': json.dumps(['seed/companion', 'jobs/skill-mirror']),
                 'parts is a list': json.dumps({'parts': ['seed/companion']}),
                 'parts is text': json.dumps({'parts': 'off'}),
                 'not UTF-8': b'{"parts": {"seed/companion": "off\xff"}}',
                 'too large': json.dumps(dict(OFF, pad='x' * parts.PARTS_FILE_LIMIT)),
                 'deeply nested': '[' * 60000}
        for label, content in cases.items():
            with self.subTest(label):
                result = self.read(content)
                self.assertEqual(result['off'], [])
                self.assertTrue(result['error'].startswith(parts.PARTS_FILE + ': '), result['error'])
                status = parts.status(self.vault)
                self.assertEqual({p['state'] for p in status['parts'] if p['switch'] == 'parts_file'}, {'on'})
                self.assertIn('parts_file_error', status)
                self.assertIn('okunamadı', parts.format_human(status))

    def test_folder_and_symlink_are_not_read(self):
        # A folder can be made on every platform; a symlink only where the OS lets this user.
        self.path.mkdir()
        self.assertEqual(parts.read_switches(self.vault)['off'], [])
        self.assertIn('not a regular file', parts.read_switches(self.vault)['error'])
        self.path.rmdir()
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
            done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', base / 'missing', 'parts'],
                              vault, env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            result = json.loads(done.stdout)
            self.assertEqual({p['id'] for p in result['parts'] if p['state'] == 'off'}, off)
            self.assertEqual('parts_file_error' in result, not off)
            self.assertEqual(all_files(vault), before)
        self.assertFalse((base / 'missing').exists())


class InstalledVaultTest(unittest.TestCase):
    """A real install, a hook turn and the worker, with the file written before or after."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-parts-file-installed-')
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

    def install(self):
        done = run_python(INSTALLER, ['--vault', self.vault, '--state', self.state], ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def hook_turn(self):
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        for event, extra in (('SessionStart', {'source': 'startup'}), ('UserPromptSubmit', {'prompt': 'kahve'}),
                             ('Stop', {})):
            data = {'session_id': 'parts-file', 'hook_event_name': event, 'cwd': str(self.vault), **extra}
            done = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                              self.vault, self.env, payload=data)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        done = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude', '--drain-queue'],
                          self.vault, self.env, payload={})
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(done.stdout)['failed'], 0)

    def beyin(self, *args):
        done = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def mirror_area(self):
        return tree(self.vault, COMPANION, *(root + '/skills/kendi-skill' for root in ('.agents', '.kiro')),
                    *(root + '/.skill-backups' for root in ('.agents', '.claude', '.kiro')))

    def test_file_present_before_the_first_install(self):
        written = self.switch_off()
        self.assertEqual(self.install()['companion'], {'status': 'off'})
        self.hook_turn()
        self.assertEqual(self.mirror_area(), {})
        self.assertEqual((self.vault / parts.PARTS_FILE).read_bytes(), written)
        # The user's skill stays where it was, alone; the shipped skills still arrive in every root.
        self.assertTrue((self.vault / '.agents/skills/beyin/SKILL.md').is_file())
        self.assertTrue((self.vault / '.kiro/skills/beyin/SKILL.md').is_file())
        result = self.beyin('parts')
        self.assertEqual({p['id']: p['state'] for p in result['parts'] if p['switch'] == 'parts_file'},
                         {'seed/companion': 'off', 'jobs/skill-mirror': 'off'})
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
        # A release caught half way: the worker must still drain, with both parts on as without the file.
        self.install()
        self.switch_off()
        self.write('.claude/scripts/beyin_v3_parts.py', "raise RuntimeError('yarim guncelleme')\n")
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
        done = run_python(self.vault / 'beyin.py', ['--human', 'skill-sync'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertIn(parts.PARTS_FILE + ' ile kapalı', done.stdout.decode('utf-8'))

    def test_file_with_only_unknown_entries_changes_nothing(self):
        # Forward compatibility: a newer release's entries leave this one's install as without the file.
        self.write(parts.PARTS_FILE, json.dumps({'version': 2, 'parts': {'gelecek/parca': 'replaced'}}))
        self.assertEqual(self.install()['companion']['status'], 'initialized')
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


class HookPathTest(unittest.TestCase):
    def test_only_the_worker_reads_the_file(self):
        # One read per worker run and none in the hook itself (docs/v3/PARTS.md, invariant 11).
        text = (ROOT / 'template/.claude/scripts/beyin_v3_hook.py').read_text(encoding='utf-8')
        start = text.index('\ndef drain_queue(')
        end = text.index('\ndef ', start + 1)
        self.assertEqual(text.count('read_switches'), text[start:end].count('read_switches'))
        self.assertEqual(text[start:end].count('read_switches(vault)'), 1)


if __name__ == '__main__':
    unittest.main()
