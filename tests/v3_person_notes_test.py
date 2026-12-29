"""Person notes (`kind: person`) and template opt-out: conventions, packaging, and rollback."""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

from v3_in_process import beyin_here, run_here
from v3_package_helpers import build_package, inherited_env
import beyin_v3_exclusions as exclusions
import beyin_v3_preferences as preferences
from beyin_v3_sync import SyncEngine, parse

TEMPLATE = ROOT / 'template/📋 Templates/Kisi.md'
GUIDE = ROOT / 'template/.claude/scripts/beyin_v3_rehber.py'
SETTING = '.beyin-person-template.json'


def _load_installer():
    spec = importlib.util.spec_from_file_location('person_template_installer', ROOT / 'scripts/install_v3.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PersonNotesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pkg_tmp = tempfile.TemporaryDirectory(prefix='v3-person-pkg-')
        cls.addClassCleanup(cls._pkg_tmp.cleanup)
        pkg_root = Path(cls._pkg_tmp.name)
        cls._pkg_env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        cls.pkg_301 = build_package(pkg_root / '3.0.1.zip', '3.0.1', cls._pkg_env)
        cls.pkg_302 = build_package(pkg_root / '3.0.2.zip', '3.0.2', cls._pkg_env)
        cls.extracted_301 = pkg_root / 'extracted-301'
        with zipfile.ZipFile(cls.pkg_301) as archive:
            cls.pkg_301_names = archive.namelist()
            archive.extractall(cls.extracted_301)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        (root / 'state').mkdir()
        self.state = root / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def create(self, source, text, metadata):
        result = self.engine.note_create(source, text, metadata=metadata)
        self.assertEqual(result['status'], 'succeeded')
        return result

    def records(self, query):
        return self.engine.store.retrieve(query)['records']

    def test_person_note_keeps_kind_facts_and_aliases(self):
        self.create('notes/kisiler/ayse-yilmaz.md', '# Ayşe Yılmaz\n\n## Beyan\n- 2026-10-12 (kullanıcı): danışman hocam.',
                    {'kind': 'person', 'title': 'Ayşe Yılmaz', 'aliases': ['Ayşe hoca'],
                     'facts': {'kurum': 'Örnek Üniversitesi', 'rol': 'Doçent'}, 'visibility': 'internal'})
        metadata, _ = parse((self.vault / 'notes/kisiler/ayse-yilmaz.md').read_text(encoding='utf-8'))
        self.assertEqual(metadata['kind'], 'person')
        self.assertEqual(metadata['aliases'], ['Ayşe hoca'])
        self.assertEqual(metadata['facts']['rol'], 'Doçent')
        found = self.records('Ayşe Yılmaz ne iş yapıyor')
        self.assertEqual(found[0]['source'], 'notes/kisiler/ayse-yilmaz.md')
        self.assertEqual(found[0]['kind'], 'person')

    def test_alias_and_facts_reach_the_person_card(self):
        # The body never names the alias or the institution: only metadata can match.
        self.create('notes/kisiler/mehmet-kaya.md', '# Mehmet Kaya\n\n## Temaslar\n- 2026-10-01: kahve.',
                    {'kind': 'person', 'title': 'Mehmet Kaya', 'aliases': ['Memo'],
                     'facts': {'kurum': 'Kuzeyrüzgarı'}})
        self.create('notes/baska.md', 'Proje toplantısı notları.', {'kind': 'note'})
        self.assertEqual(self.records('Memo ile ne konuştuk')[0]['source'], 'notes/kisiler/mehmet-kaya.md')
        self.assertEqual(self.records('Kuzeyrüzgarı')[0]['source'], 'notes/kisiler/mehmet-kaya.md')

    def test_private_person_note_stays_out_of_context(self):
        self.create('notes/kisiler/gizli.md', '# Zeynep Demir', {'kind': 'person', 'title': 'Zeynep Demir', 'visibility': 'private'})
        self.assertEqual(self.records('Zeynep Demir'), [])

    def test_template_parses_and_is_not_a_person_record(self):
        text = TEMPLATE.read_text(encoding='utf-8')
        metadata, body = parse(text)
        self.assertNotIn('kind', metadata)  # an empty template must not show up as a person
        self.assertIn('# kind: person', text)
        self.assertEqual(set(metadata['facts']), {'kurum', 'rol', 'iliski', 'son_temas'})
        for heading in ('## Beyan', '## Çıkarım (onay bekliyor)', '## Temaslar', '## Kaynaklar'):
            self.assertIn(heading, body)

    def test_release_installs_user_owned_template_and_rollback_preserves_edits(self):
        env = self._pkg_env
        self.assertNotIn('template/📋 Templates/Kisi.md', self.pkg_301_names)
        installer_301 = self.extracted_301 / 'scripts/install_v3.py'
        result = run_here(installer_301, ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        installed = self.vault / '📋 Templates/Kisi.md'
        self.assertEqual(installed.read_bytes(), TEMPLATE.read_bytes())
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertNotIn('📋 Templates/Kisi.md', manifest['files'])
        installed.write_text('USER_TEMPLATE_EDIT', encoding='utf-8')
        result = beyin_here(self.vault, env, 'rollback')
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')
        result = run_here(installer_301, ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')

    def test_package_update_seeds_missing_template_and_preserves_user_edits_on_rollback(self):
        env = self._pkg_env
        result = run_here(self.extracted_301 / 'scripts/install_v3.py',
                          ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        installed = self.vault / '📋 Templates/Kisi.md'
        installed.unlink()  # Older installations do not have this optional note template.
        result = beyin_here(self.vault, env, 'update', '--package', self.pkg_302)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(installed.read_bytes(), TEMPLATE.read_bytes())
        installed.write_text('USER_TEMPLATE_AFTER_UPDATE', encoding='utf-8')
        result = beyin_here(self.vault, env, 'rollback')
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_AFTER_UPDATE')
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')

    def test_update_leaves_a_template_kept_in_a_renamed_folder_alone(self):
        # #1269: the user moved `📋 Templates` to a plain name; every update brought the emoji folder back.
        env = self._pkg_env
        result = run_here(self.extracted_301 / 'scripts/install_v3.py',
                          ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        seeded = self.vault / '📋 Templates'
        seeded.rename(self.vault / 'Templates')
        kept = self.vault / 'Templates/Kisi.md'
        kept.write_text('USER_TEMPLATE', encoding='utf-8')
        result = beyin_here(self.vault, env, 'update', '--package', self.pkg_302)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertFalse(seeded.exists())
        self.assertEqual(kept.read_text(encoding='utf-8'), 'USER_TEMPLATE')

        # Only a folder with the template in it stands in for the stock one.
        kept.unlink()
        for name in ('05-Templates', 'Email Templates'):
            (self.vault / name).mkdir()
        (self.vault / 'Email Templates/Kisi.md').write_text('another folder', encoding='utf-8')
        installer_mod = _load_installer()
        self.assertFalse(installer_mod.person_template_present(self.vault))
        (self.vault / '05-Templates/Kisi.md').write_text('USER_TEMPLATE', encoding='utf-8')
        self.assertTrue(installer_mod.person_template_present(self.vault))

    def test_skill_example_is_valid_note_create_json(self):
        section = GUIDE.read_text(encoding='utf-8').split("\n    'kisi': (", 1)[1].split('\n    \'', 1)[0]
        example = json.loads(re.search(r'```json\n(.*?)\n```', section, re.S)[1])
        self.assertEqual(example['metadata']['kind'], 'person')
        self.assertTrue(example['source'].startswith('notes/kisiler/'))
        self.create(example['source'], example['text'], example['metadata'])
        self.assertEqual(self.records('Ayşe hoca')[0]['source'], example['source'])


class PersonTemplateOptOutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-person-template-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.installer = _load_installer()

    def cli(self, *args, expected=0):
        result = run_here(ROOT / 'scripts/beyin_v3.py',
                          ['--vault', str(self.vault), '--state', str(self.state), *args],
                          self.vault, inherited_env())
        self.assertEqual(result.returncode, expected, result.stderr.decode('utf-8', errors='replace'))
        return json.loads(result.stdout if expected == 0 else result.stderr)

    def test_default_seeds_and_off_does_not(self):
        self.assertEqual(preferences.read_person_template(self.vault), 'seed')
        seed = self.installer.PERSON_TEMPLATE_PATH
        self.assertIn(seed, self.installer.install(self.vault, self.state, plan_only=True)['planned'])
        preferences.save_person_template(self.vault, 'off')
        self.assertNotIn(seed, self.installer.install(self.vault, self.state, plan_only=True)['planned'])
        self.installer.install(self.vault, self.state)
        self.assertFalse((self.vault / seed).exists())

    def test_update_does_not_recreate_deleted_template(self):
        self.installer.install(self.vault, self.state)
        seed = self.vault / self.installer.PERSON_TEMPLATE_PATH
        self.assertTrue(seed.is_file())
        seed.unlink()
        preferences.save_person_template(self.vault, 'off')
        self.installer.install(self.vault, self.state)
        self.assertFalse(seed.exists())

    def test_off_keeps_existing_user_template(self):
        seed = self.vault / self.installer.PERSON_TEMPLATE_PATH
        seed.parent.mkdir(parents=True)
        seed.write_text('user text\n', encoding='utf-8')
        preferences.save_person_template(self.vault, 'off')
        self.installer.install(self.vault, self.state)
        self.assertEqual(seed.read_text(encoding='utf-8'), 'user text\n')

    def test_cli_argparse_entry_path(self):
        self.assertEqual(self.cli('preferences')['person_template'], 'seed')
        result = self.cli('preferences', '--person-template', 'off')
        self.assertEqual((result['person_template'], result['status']), ('off', 'saved'))
        self.assertEqual(json.loads((self.vault / SETTING).read_text(encoding='utf-8')),
                         {'schema': 1, 'person_template': 'off'})
        self.assertEqual(self.cli('preferences')['person_template'], 'off')
        self.assertEqual(self.cli('preferences', '--person-template', 'seed')['person_template'], 'seed')

    def test_invalid_setting_is_not_overwritten(self):
        (self.vault / SETTING).write_text('{"schema": 1, "person_template": "x"}', encoding='utf-8')
        with self.assertRaises(ValueError):
            preferences.save_person_template(self.vault, 'off')
        with self.assertRaises(ValueError):
            self.installer.install(self.vault, self.state, plan_only=True)

    def assert_rejected_untouched(self):
        path = self.vault / SETTING
        before = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        with self.assertRaises(ValueError):
            preferences.read_person_template(self.vault)
        with self.assertRaises(ValueError):
            preferences.save_person_template(self.vault, 'off')
        with self.assertRaises(ValueError):
            self.installer.install(self.vault, self.state, plan_only=True)
        if before is not None:
            self.assertEqual(path.read_bytes(), before)

    def test_reparse_tag_is_rejected_not_seeded(self):
        (self.vault / SETTING).write_text('{"schema": 1, "person_template": "off"}', encoding='utf-8')
        real = Path.lstat

        def fake(path, *a, **k):
            info = real(path, *a, **k)
            if path.name == SETTING:
                class Info:
                    st_mode = info.st_mode
                    st_size = info.st_size
                    st_reparse_tag = 0xA000000C
                return Info()
            return info
        with unittest.mock.patch.object(Path, 'lstat', fake):
            self.assert_rejected_untouched()

    def test_oversized_setting_is_rejected(self):
        (self.vault / SETTING).write_text('{"schema": 1, "person_template": "off"}' + ' ' * 4096, encoding='utf-8')
        self.assert_rejected_untouched()

    def test_non_regular_setting_is_rejected(self):
        (self.vault / SETTING).mkdir()
        self.assert_rejected_untouched()

    def test_symlink_setting_is_rejected(self):
        target = self.base / 'elsewhere.json'
        target.write_text('{"schema": 1, "person_template": "off"}', encoding='utf-8')
        try:
            (self.vault / SETTING).symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assert_rejected_untouched()

    def test_non_utf8_setting_is_rejected_untouched(self):
        (self.vault / SETTING).write_bytes(b'\xff\xfe{')
        self.assert_rejected_untouched()

    def test_rollback_readers_ignore_setting_and_exclusions_unchanged(self):
        self.cli('preferences', '--person-template', 'off')
        self.assertEqual(sorted(p.name for p in self.vault.iterdir()), [SETTING])
        self.assertEqual(exclusions.read_exclusions(self.vault), [])
        self.assertEqual(preferences.read(self.vault), preferences.validate({}))
        self.assertEqual(preferences.read_daily_layout(self.vault), 'v3')
        self.assertNotIn('person_template', exclusions.EXCLUDABLE_COMPONENTS)

    def test_released_3_20_0_readers_accept_vault_with_setting(self):
        ref = subprocess.run(['git', 'rev-parse', '--verify', '-q', 'v3.20.0^{commit}'], cwd=ROOT,
                             capture_output=True, text=True)
        if ref.returncode != 0:
            self.skipTest('v3.20.0 tag is not available in this checkout')
        old = self.base / 'old'
        old.mkdir()
        for name in ('beyin_v3_exclusions.py', 'beyin_v3_preferences.py'):
            data = subprocess.run(['git', 'show', 'v3.20.0:template/.claude/scripts/' + name], cwd=ROOT,
                                  capture_output=True, check=True).stdout
            (old / name).write_bytes(data)
        preferences.save_person_template(self.vault, 'off')
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_exclusions as e, '
                'beyin_v3_preferences as p; v = sys.argv[2]; print(e.read_exclusions(v), p.read(v)["auto_sync"], '
                'p.read_daily_layout(v))')
        result = subprocess.run([sys.executable, '-c', code, str(old), str(self.vault)], capture_output=True,
                                text=True, env=inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
