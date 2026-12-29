"""#94. What the user changes in an installed vault stays theirs: parts and skills switched off, local text in
or beside managed files, and the note template Beyin would seed."""
import base64
import hashlib
import importlib.util
import json
import os
import shutil
from pathlib import Path
import sys
import unittest

from v3_in_process import as_text, beyin_here, install_here
from v3_package_helpers import (ROOT,
    ScratchDirectory, build_package, isolated_env, rewrite_zip, run_installer, run_python, snapshot)
from v3_update_test import PreparedFolder

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_exclusions as exclusions
import beyin_v3_preferences as preferences

START, END = '<!-- beyin-v3:start -->', '<!-- beyin-v3:end -->'
BOM = b'\xef\xbb\xbf'

def module(path):
    spec = importlib.util.spec_from_file_location('customization_' + path.stem, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded

class VaultTest(unittest.TestCase):
    started = set()  # commands that ran in a process of their own
    _pkg_dir = None
    _base_pkg = None

    @classmethod
    def _ensure_base_pkg(cls):
        if cls._base_pkg is None:
            import tempfile
            td = tempfile.TemporaryDirectory(prefix='v3-cust-pkg-')
            cls.addClassCleanup(td.cleanup)
            cls._pkg_dir = Path(td.name).resolve()
            cls._base_pkg = build_package(cls._pkg_dir / 'base.zip', '9.9.9', isolated_env(cls._pkg_dir / 'home'))
        return cls._base_pkg

    def setUp(self):
        self.new_vault()

    def new_vault(self):
        tmp = ScratchDirectory(prefix='v3-customization-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Örnek Vault', self.base / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')

    def run_beyin(self, command, *args):
        """The first call of each command is a real process, the later ones run in this one."""
        if command in self.started:
            return as_text(beyin_here(self.vault, self.env, command, *args))
        self.started.add(command)
        return as_text(run_python(self.vault / 'beyin.py', [command, *args], self.vault, self.env))

    def beyin(self, *args):
        done = self.run_beyin(*args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if '--human' not in args else done.stdout

    def package(self, version):
        base_pkg = self._ensure_base_pkg()
        out = self.base / (version + '.zip')
        if version == '9.9.9':
            shutil.copy2(base_pkg, out)
            return out
        return rewrite_zip(base_pkg, out, lambda files: files.update(
            {'manifest.json': json.dumps(json.loads(files['manifest.json']) | {'version': version}).encode()}))

    def manifest(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))

    def files(self):
        return snapshot(self.vault), snapshot(self.state)

class ExclusionTest(VaultTest):
    def setUp(self):
        super().setUp()
        self.config = self.vault / '.beyin-exclusions.json'
        self.agents = self.vault / 'AGENTS.md'

    def run_install(self, *args):
        return install_here(self.vault, self.state, self.env, *args, text=True)

    def install(self, *args, process=False):
        done = (run_installer(self.vault, self.state, self.env, *args, text=True) if process else
                self.run_install(*args))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def exclude(self, *names, **options):
        return self.install(*(word for name in names for word in ('--exclude-component', name)), **options)

    def present(self, name):
        found = {(self.vault / root / 'skills' / name / 'SKILL.md').is_file() for root in ('.agents', '.claude')}
        self.assertEqual(len(found), 1, name)
        return found == {True}

    def test_an_excluded_skill_goes_and_comes_back(self):
        name = 'skills/beyin-guncelle'

        def check(excluded):
            self.assertEqual(self.present('beyin-guncelle'), not excluded)
            self.assertTrue(self.present('beyin') and self.present('beyin-doktor'))
            manifest = self.manifest()
            self.assertEqual(manifest.get('excluded_components', []), [name] if excluded else [])
            self.assertEqual('.claude/skills/beyin-guncelle/SKILL.md' in manifest['files'], not excluded)
        self.exclude('skills\\beyin-guncelle')
        check(excluded=True)
        self.assertEqual(json.loads(self.config.read_text(encoding='utf-8'))['excluded_components'], [name])
        self.assertNotIn('excluded_components', json.dumps(preferences.read(self.vault)))
        self.config.write_text(json.dumps({'excluded_components': []}), encoding='utf-8')
        self.install()
        check(excluded=False)
        self.exclude(name, process=True)
        check(excluded=True)
        self.install('--include-component', name)
        check(excluded=False)

    def test_an_exclusions_file_with_a_byte_order_mark_counts_from_the_first_install(self):
        self.config.write_bytes(BOM + b'{"excluded_components": ["skills/beyin-doktor"]}')
        self.install()
        self.assertEqual((self.present('beyin-doktor'), self.present('beyin')), (False, True))
        self.assertEqual(self.manifest()['excluded_components'], ['skills/beyin-doktor'])
        self.assertFalse(self.beyin('doctor', '--json').get('exclusions_error'))

    def test_doctor_can_read_exclusions_in_an_incomplete_install(self):
        self.install()
        self.config.write_text('["launchers"]', encoding='utf-8')
        (self.vault / '.claude/scripts/beyin_v3_files.py').unlink()
        done = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['pending_exclusions'], ['launchers'])

    def test_doctor_names_the_step_that_applies_a_waiting_exclusion(self):
        def waiting():
            return [line for line in self.beyin('doctor', '--human').splitlines() if '(launchers)' in line]
        self.install()
        saved = self.beyin('preferences', '--exclude-component', 'launchers', '--json')
        self.assertIn('install_v3.py', saved['exclusion_notice'])
        package = self.package(self.manifest()['version'])
        self.assertEqual(self.beyin('update', '--package', package, '--json')['status'], 'noop')
        (line,) = waiting()  # an update to the same release applies nothing
        self.assertIn('aynı sürümde beyin.py update bunu uygulamaz', line)
        self.assertIn('scripts/install_v3.py', line)
        self.install()  # the step it names does
        self.assertEqual(waiting(), [])

    def test_an_edited_excluded_skill_stays_and_taking_it_back_names_the_way_out(self):
        self.install()
        name = '.agents/skills/beyin/SKILL.md'
        skill = self.vault / name
        edited = skill.read_bytes() + b'\n- my own line\n'
        skill.write_bytes(edited)
        self.assertEqual(self.exclude('skills/beyin')['preserved_excluded'], [name])
        self.assertEqual(skill.read_bytes(), edited)
        self.assertNotIn(name, self.manifest()['files'])
        refused = self.run_install('--include-component', 'skills/beyin')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        message = json.loads(refused.stderr)['message']
        self.assertTrue(message.startswith('Unmanaged file conflict ' + name + '. Nothing was changed: '), message)
        self.assertIn('move the file out of the vault', message)
        self.assertIn('skills-local', message)
        skill.rename(self.base / 'SKILL.md')
        self.install('--include-component', 'skills/beyin')
        self.assertNotIn(b'my own line', skill.read_bytes())

    def test_launchers_and_one_adapter(self):
        self.exclude('launchers')
        self.assertEqual(sorted(path.name for path in self.vault.glob('Beyni*')), [])
        plugin = self.vault / '.claude/hermes-plugin/plugin.yaml'
        self.assertTrue(plugin.exists())
        self.exclude('adapters/hermes')
        self.assertFalse(plugin.exists())
        self.assertTrue((self.vault / '.opencode/plugins').is_dir())

    def test_core_paths_and_unknown_names_are_refused(self):
        self.install()
        before = self.files()
        for name in ('beyin.py', '.claude/scripts/beyin_v3_hook.py', 'harnesses/claude', 'harnesses/codex', 'skils'):
            for flag in ('--exclude-component', '--include-component'):
                with self.subTest(name=name, flag=flag):
                    refused = self.run_install(flag, name)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertIn('excludable:', refused.stderr)
        self.assertEqual(self.files(), before)
        self.config.write_text('{"excluded_components": ["skils"]}', encoding='utf-8')
        refused = self.run_install()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('excludable:', refused.stderr)
        doctor = self.beyin('doctor', '--json')
        self.assertIn('skils', doctor['exclusions_error'])
        self.assertEqual(doctor['status'], 'needs_attention')

    def test_installed_updater_removes_excluded_files(self):
        self.install()
        (self.vault / '.claude/scripts/__pycache__').mkdir(exist_ok=True)
        self.config.write_text(json.dumps({'excluded_components': ['skills', 'launchers', 'adapters']}),
                               encoding='utf-8')
        before = set(self.manifest()['files'])
        updated = self.beyin('update', '--package', self.package('9.9.9'))
        self.assertEqual(updated['status'], 'updated')
        self.assertTrue(updated.get('removed'))
        dropped = before - set(self.manifest()['files'])
        self.assertTrue(dropped)
        self.assertEqual([name for name in dropped if (self.vault / name).exists()], [])
        self.assertTrue((self.vault / 'beyin.py').is_file())
        self.beyin('rollback')
        self.assertTrue(self.present('beyin'))

    def test_the_agents_block_leaves_the_exact_bytes_from_before(self):
        self.install()
        self.assertIn(START, self.agents.read_text(encoding='utf-8'))
        self.exclude('agents_block')
        self.assertFalse(self.agents.exists())  # nobody but Beyin wrote in it
        for original in (b'# Rules\n\nPreserve this exact spacing.\n\n', b'# Mine\r\nkeep\r\n'):
            with self.subTest(original=original):
                self.new_vault()
                self.agents = self.vault / 'AGENTS.md'
                self.agents.write_bytes(original)
                self.install()
                self.assertIn(START, self.agents.read_text(encoding='utf-8'))
                self.assertNotIn('AGENTS.md', self.exclude('agents_block')['preserved_excluded'])
                self.assertEqual(self.agents.read_bytes(), original)

    def test_an_agents_block_excluded_from_the_start_changes_no_file_of_the_user(self):
        # A user's own CLAUDE.md import (#84) and an empty AGENTS.md are not V3's to delete.
        for original in (b'', b'# My rules\nNever delete my notes.\n'):
            with self.subTest(original=original):
                self.new_vault()
                (self.vault / 'AGENTS.md').write_bytes(original)
                (self.vault / 'CLAUDE.md').write_bytes(b'@AGENTS.md\n')
                self.exclude('agents_block')
                self.assertEqual((self.vault / 'AGENTS.md').read_bytes(), original)
                self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), b'@AGENTS.md\n')

    def test_the_agents_block_behind_a_claude_md_symlink(self):
        self.agents.write_bytes(b'# Mine\n')
        try:
            os.symlink('AGENTS.md', self.vault / 'CLAUDE.md')
        except (AttributeError, OSError):
            self.skipTest('symlink not permitted')
        self.install()
        self.exclude('agents_block')
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertTrue((self.vault / 'CLAUDE.md').is_symlink())
        self.assertEqual(self.agents.read_bytes(), b'# Mine\n')
        self.install('--uninstall')

    def test_the_paragraphs_around_a_moved_agents_block_stay(self):
        self.agents.write_text('# Mine\n', encoding='utf-8')
        self.install()
        text = self.agents.read_text(encoding='utf-8')
        block = text[text.index(START):text.index(END) + len(END)]
        self.agents.write_text('# Mine\nbefore\n\n' + block + '\n\nafter\n', encoding='utf-8')
        self.exclude('agents_block')
        self.assertEqual(self.agents.read_text(encoding='utf-8'), '# Mine\nbefore\n\nafter\n')

    def test_regions_deleted_by_hand_stop_neither_the_exclusion_nor_the_uninstall(self):
        self.install()
        self.agents.write_text('# My rules\nUser content here.\n', encoding='utf-8')
        self.exclude('agents_block')
        hooks = self.vault / '.agents/hooks.json'
        data = json.loads(hooks.read_text(encoding='utf-8'))
        del data['beyin-v3']
        hooks.write_text(json.dumps(data), encoding='utf-8')
        self.exclude('harnesses/antigravity')
        hooks.unlink()
        self.exclude('harnesses/antigravity')
        self.install('--uninstall')
        self.assertEqual(self.agents.read_text(encoding='utf-8'), '# My rules\nUser content here.\n')

    def test_excluded_antigravity_keeps_a_foreign_hook_file_byte_for_byte(self):
        hooks = self.vault / '.agents/hooks.json'
        hooks.parent.mkdir()
        original = b'{\r\n    "local": {"Stop": [{"type": "command", "command": "mine"}]}\r\n}\r\n'
        hooks.write_bytes(original)
        self.exclude('harnesses/antigravity')
        self.assertEqual(hooks.read_bytes(), original)
        self.assertNotIn('.agents/hooks.json', self.manifest()['files'])
        self.install('--uninstall')
        self.assertEqual(hooks.read_bytes(), original)

    def test_read_errors_keep_their_kind_and_name_the_file(self):
        for payload, kind in ((b'{"excluded_components":', json.JSONDecodeError), (b'\xff', UnicodeDecodeError),
                              (b'\xef', UnicodeDecodeError), (b'\xef\xbb', UnicodeDecodeError)):
            with self.subTest(payload=payload):
                self.config.write_bytes(payload)
                with self.assertRaises(kind) as caught:
                    exclusions.read_exclusions(self.vault)
                self.assertIn(self.config.name, str(caught.exception))
                self.assertEqual(self.config.read_bytes(), payload)
        self.config.unlink()
        self.config.mkdir()
        # Windows may report PermissionError for a directory; keep the OS kind.
        with self.assertRaises(OSError) as expected:
            self.config.read_text(encoding='utf-8')
        with self.assertRaises(type(expected.exception)) as caught:
            exclusions.read_exclusions(self.vault)
        self.assertEqual((caught.exception.errno, caught.exception.filename),
                         (expected.exception.errno, expected.exception.filename))

    def test_unreadable_exclusions_do_not_hide_doctor_or_other_preferences(self):
        self.install()
        self.config.mkdir()
        self.assertIn(self.config.name, self.beyin('doctor', '--json')['exclusions_error'])
        saved = self.beyin('preferences', '--context-chars', '6000', '--json')
        self.assertEqual(saved['preferences']['context_chars'], 6000)
        self.assertIn(self.config.name, saved['exclusion_notice'])
        self.assertNotEqual(self.run_beyin('preferences', '--exclude-component', 'skills', '--json').returncode, 0)
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertTrue(self.config.is_dir())

class LocalTextTest(VaultTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tmp = ScratchDirectory(prefix='v3-customization-local-')
        cls.addClassCleanup(tmp.cleanup)
        cls._class_base = Path(tmp.name).resolve()
        cls._class_vault = cls._class_base / 'Örnek Vault'
        cls._class_state = cls._class_base / 'state'
        cls._class_vault.mkdir()
        cls._class_env = dict(isolated_env(cls._class_base / 'home'), BEYIN_UPDATES_OFF='1')
        install_here(cls._class_vault, cls._class_state, cls._class_env, repeated=False).check_returncode()
        cls._prepared = PreparedFolder(cls._class_base)

    def setUp(self):
        self._prepared.restore()
        self.base = self._class_base
        self.vault = self._class_vault
        self.state = self._class_state
        self.env = dict(self._class_env)
        self.claude = self.vault / 'CLAUDE.md'

    def install(self):
        install_here(self.vault, self.state, self.env).check_returncode()

    def doctor(self, mode='--json'):
        before = self.files()
        report = self.beyin('doctor', mode)
        self.assertEqual(self.files(), before)
        return report

    def drift(self, report=None):
        return {row['path']: row for row in (report or self.doctor())['katman']['degisen_yonetilen']}

    def refused_update(self, *args):
        before = self.files()
        done = self.run_beyin('update', *args)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.files(), before)
        return done.stderr

    def append(self, name, data):
        path = self.vault / name
        path.write_bytes(path.read_bytes() + data)

    def test_drift_lists_only_changes_to_managed_content(self):
        skill = '.claude/skills/beyin-doktor/SKILL.md'
        path = self.vault / skill
        crlf = path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        path.write_bytes(crlf)
        router = self.vault / 'AGENTS.md'
        router.write_bytes(b'# My rules\r\n' + router.read_bytes().replace(b'\n', b'\r\n'))
        self.claude.write_bytes(b'@./AGENTS.md\r\nMore user text\r\n')
        self.append('.codex/config.toml', b'# user setting\n')
        self.assertEqual(self.drift(), {})
        path.write_bytes(crlf + b'private-suffix-canary\r\n')
        deleted = '.agents/skills/beyin-guncelle/SKILL.md'
        (self.vault / deleted).unlink()
        router.write_bytes(router.read_bytes().replace(b'## V3 companion', b'## Edited companion'))
        self.claude.write_bytes(b'# removed managed import\n')
        report = self.doctor()
        rows = self.drift(report)
        self.assertEqual(set(rows), {skill, deleted, 'AGENTS.md', 'CLAUDE.md'})
        self.assertTrue(rows[skill]['yalniz_ek'])
        self.assertEqual(rows[skill]['reason'], 'content differs')
        self.assertIn('.agents/skills-local/beyin-doktor.md', rows[skill]['hint'])
        self.assertEqual(rows[deleted]['reason'], 'deleted')
        self.assertFalse(any(rows[name].get('yalniz_ek') for name in (deleted, 'AGENTS.md', 'CLAUDE.md')))
        self.assertEqual(report['status'], 'needs_attention')
        human = self.doctor('--human')
        self.assertIn(skill, human)
        self.assertIn(rows[skill]['hint'], human)
        self.assertNotIn('private-suffix-canary', json.dumps(report) + human)

    def test_hash_only_record_and_pending_exclusion(self):
        self.append('.agents/skills/beyin/SKILL.md', b'local edit\n')
        (self.vault / '.beyin-exclusions.json').write_text('["skills/beyin"]', encoding='utf-8')
        name = '.claude/skills/beyin-doktor/SKILL.md'
        self.append(name, b'local edit\n')
        data = self.manifest()
        del data['files'][name]['installed_content']
        (self.state / 'v3-install.json').write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.drift(), {name: {'path': name, 'reason': 'content differs'}})

    def test_additions_are_listed_by_name_and_survive_update_and_rollback(self):
        folder = self.vault / '.agents/skills-local'
        self.assertFalse(folder.exists())
        before = self.doctor()
        self.assertEqual(before['katman']['skill_ekleri'], [])
        folder.mkdir()
        (folder / 'beyin.md').write_bytes(b'local-only-canary\r\n')
        (folder / 'absent.md').write_bytes(b'orphan')
        (folder / 'ignore.txt').write_bytes(b'other file')
        (folder / 'directory.md').mkdir()
        report = self.doctor()
        self.assertEqual(report['katman']['skill_ekleri'],
                         [{'skill': 'absent', 'yetim': True}, {'skill': 'beyin', 'yetim': False}])
        self.assertEqual(report['status'], before['status'])
        self.assertEqual(self.drift(report), {})
        human = self.doctor('--human')
        self.assertIn('absent (beceri bulunamadı)', human)
        self.assertNotIn('local-only-canary', json.dumps(report) + human)
        updated = self.beyin('update', '--package', self.package('9.9.9'))
        self.assertTrue(any('.agents/skills-local/' in step['text'] for step in updated['after_update_steps']))
        for status in ('updated', 'rolled_back'):
            with self.subTest(status):
                done = updated if status == 'updated' else self.beyin('rollback')
                self.assertEqual(done['status'], status)
                self.assertEqual((folder / 'beyin.md').read_bytes(), b'local-only-canary\r\n')
                self.assertNotIn('.agents/skills-local/', ' '.join(self.manifest()['files']))

    def test_five_managed_skills_point_every_client_to_the_same_addition(self):
        for name in ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-kontrol', 'beyin-neler', 'veri-cek'):
            for root in ('.agents', '.claude', '.kiro'):
                skill = self.vault / root / 'skills' / name / 'SKILL.md'
                body = skill.read_text(encoding='utf-8').split('\n---\n', 1)[1]
                paragraph = body.strip().split('\n\n')[1]
                self.assertIn(f'.agents/skills-local/{name}.md', paragraph)
                self.assertIn('güvenlik ve onay', paragraph)
        self.assertIn('.agents/skills-local/', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))

    def test_doctor_hint_names_the_lines_to_move_and_following_it_clears_the_drift(self):
        appended = '.kiro/skills/beyin/SKILL.md'
        blank = '.claude/skills/veri-cek/SKILL.md'
        clean = {name: (self.vault / name).read_bytes() for name in (appended, blank)}
        (self.vault / appended).write_bytes(clean[appended].replace(b'\n', b'\r\n') +
                                            b'\r\n## Yerel\r\nkasa kurali\r\n')
        (self.vault / blank).write_bytes(clean[blank] + b'\n\n')
        rows = self.drift()
        kept = {name: clean[name].count(b'\n') for name in clean}
        self.assertEqual(rows[appended]['hint'],
                         f'İlk {kept[appended]} satırdan sonrasını .agents/skills-local/beyin.md dosyasına taşıyın; '
                         f'bu dosyada yalnız ilk {kept[appended]} satır kalsın.')
        self.assertEqual(rows[blank]['hint'],
                         f'Sona yalnız boş satır eklenmiş; ilk {kept[blank]} satırdan sonrasını silin.')
        for name in clean:
            lines = (self.vault / name).read_bytes().splitlines(keepends=True)
            (self.vault / name).write_bytes(b''.join(lines[:kept[name]]))
        self.assertEqual(self.drift(), {})

    def test_an_unreadable_shared_file_is_refused_in_turkish(self):
        package = self.package('9.9.9')
        for name, damage, said in (
                ('AGENTS.md', lambda raw: 'Işığı aç\n'.encode('cp1254') + raw, 'AGENTS.md UTF-8 olarak kaydedilmemiş'),
                ('.claude/settings.local.json', lambda raw: raw.rstrip().rstrip(b'}') + b',}',
                 '.claude/settings.local.json geçerli JSON değil')):
            with self.subTest(name=name):
                path = self.vault / name
                kept = path.read_bytes()
                path.write_bytes(damage(kept))
                text = self.refused_update('--package', package, '--human')
                self.assertTrue(text.startswith('Güncelleme durdu: ' + said), text)
                self.assertIn('Beyin bu dosyayı değiştirmedi', text)
                self.assertNotIn('was not changed', text)
                path.write_bytes(kept)

    def test_refused_update_names_every_file_and_the_next_step(self):
        names = ['.agents/skills/beyin-doktor/SKILL.md', '.kiro/skills/beyin-guncelle/SKILL.md']
        for name in names:
            self.append(name, b'\nlocal paragraph\n')
        deleted = '.claude/skills/beyin/SKILL.md'
        (self.vault / deleted).unlink()
        package = self.package('9.9.9')
        message = json.loads(self.refused_update('--package', package, '--json'))['message']
        self.assertTrue(message.startswith('Reinstall conflict: managed file changed '), message)
        self.assertTrue(message.endswith('.agents/skills-local/<skill>.md so each listed file is back to its '
                                         'installed content, then run the update again'), message)
        text = self.refused_update('--package', package, '--human')
        self.assertTrue(text.startswith('Güncelleme durdu, kasada hiçbir dosya değişmedi.'), text)
        for name in names:
            self.assertIn('  - ' + name + ' (değişmiş)', text)
        self.assertIn('  - ' + deleted + ' (silinmiş)', text)
        self.assertIn('beyin.py update --restore-changed\n', text)  # copied as it stands, without a full stop
        self.assertIn('.agents/skills-local/<beceri-adı>.md', text)
        self.assertNotIn('Reinstall conflict', text)

    def test_claude_md_import_behind_a_byte_order_mark_is_no_drift(self):
        self.claude.write_bytes(BOM + b'@AGENTS.md\r\n')
        self.assertEqual(self.drift(), {})
        self.assertEqual(self.beyin('update', '--package', self.package('9.9.9'))['status'], 'updated')
        self.assertNotIn(START, self.claude.read_text(encoding='utf-8'))
        self.claude.write_bytes(BOM + b'@./AGENTS.md\r\nYerel not\r\n')
        self.assertEqual(self.drift(), {})
        for bad in (BOM + BOM + b'@AGENTS.md\n', b'# Yerel\n' + BOM + b'@AGENTS.md\n', BOM + b'# removed import\n'):
            with self.subTest(payload=bad):
                self.claude.write_bytes(bad)
                self.assertEqual(self.drift()['CLAUDE.md']['reason'], 'content differs')

    def test_an_import_removed_after_an_update_is_reported_and_refused(self):
        for before, recorded, removed in (
                (b'@./AGENTS.md\r\n', b'@./AGENTS.md\n', b'\r\n'),
                (b'@AGENTS.md\r\nYerel paragraf\r\n', b'@AGENTS.md\nYerel paragraf\n', b'Yerel paragraf\r\n')):
            with self.subTest(before=before):
                self.setUp()
                self.claude.write_bytes(BOM + before)
                self.assertEqual(self.beyin('update', '--package', self.package('9.9.9'))['status'], 'updated')
                content = self.manifest()['files']['CLAUDE.md']['installed_content']
                self.assertEqual(base64.b64decode(content), BOM + recorded)
                self.claude.write_bytes(BOM + removed)
                self.assertEqual(self.drift()['CLAUDE.md']['reason'], 'content differs')
                self.assertIn('CLAUDE.md', self.refused_update('--package', self.package('9.9.10'), '--json'))

    def test_claude_md_non_bom_import_removal_keeps_previous_behavior(self):
        local = b'# Local rules\n'
        self.claude.write_bytes(local + b'@./AGENTS.md\n')
        self.install()
        self.claude.write_bytes(local)
        self.assertEqual(self.drift(), {})
        self.install()
        self.assertTrue(self.claude.read_bytes().startswith(local))

    def test_claude_md_current_import_and_exclusion_bypass_invalid_baseline(self):
        manifest, baseline = self.manifest(), b'\xff'
        manifest['files']['CLAUDE.md'].update(installed_hash=hashlib.sha256(baseline).hexdigest(),
                                              installed_content=base64.b64encode(baseline).decode('ascii'))
        (self.state / 'v3-install.json').write_text(json.dumps(manifest), encoding='utf-8', newline='\n')
        self.claude.write_bytes(b'@AGENTS.md\nLocal rules\n')
        self.assertEqual(self.drift(), {})
        self.claude.write_bytes(b'Local rules\n')
        (self.vault / '.beyin-exclusions.json').write_text('["agents_block"]', encoding='utf-8')
        self.assertEqual(self.drift(), {})

    def test_claude_md_recorded_bom_import_survives_mixed_line_endings(self):
        self.claude.write_bytes(BOM + b'@./AGENTS.md\nLocal rules\n')
        self.install()
        for prefix in (BOM, b''):
            with self.subTest(bom=bool(prefix)):
                self.claude.write_bytes(prefix + b'@./AGENTS.md\rLocal rules\r\nMore rules\n')
                self.assertEqual(self.drift(), {})
        self.beyin('update', '--package', self.package('9.9.9'))
        self.assertEqual(self.claude.read_bytes(), b'@./AGENTS.md\nLocal rules\nMore rules\n')
