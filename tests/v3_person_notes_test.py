"""Person notes (`kind: person`): the beyin skill's convention must survive sync and retrieval."""
import json
import zipfile
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

from v3_package_helpers import build_package, inherited_env, run_python
from beyin_v3_sync import SyncEngine, parse

TEMPLATE = ROOT / 'template/📋 Templates/Kisi.md'
GUIDE = ROOT / 'template/.claude/scripts/beyin_v3_rehber.py'


class PersonNotesTest(unittest.TestCase):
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

    def test_opening_snapshot_leaves_the_blank_form_out(self):
        form = self.vault / '📋 Templates/Kisi.md'
        form.parent.mkdir()
        form.write_text(TEMPLATE.read_text(encoding='utf-8'), encoding='utf-8')
        self.create('notes/proje.md', '# Site\n\nTeslim 15 Ocak.', {'kind': 'note'})
        self.engine.sync()
        shown = lambda: {r['source'] for r in self.engine.store.snapshot_context()['records']}
        self.assertEqual(shown(), {'notes/proje.md'})
        # Once something is written in it, it is a note like any other.
        form.write_text(form.read_text(encoding='utf-8') + '\nAyşe, danışman hocam.\n', encoding='utf-8')
        self.engine.sync()
        self.assertIn('📋 Templates/Kisi.md', shown())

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
        root = Path(self.tmp.name)
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        package = build_package(root / 'release.zip', '3.0.1', env)
        extracted = root / 'package'
        with zipfile.ZipFile(package) as archive:
            self.assertNotIn('template/📋 Templates/Kisi.md', archive.namelist())
            archive.extractall(extracted)
        result = run_python(extracted / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.vault / '📋 Templates/Kisi.md'
        self.assertEqual(installed.read_bytes(), TEMPLATE.read_bytes())
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertNotIn('📋 Templates/Kisi.md', manifest['files'])
        installed.write_text('USER_TEMPLATE_EDIT', encoding='utf-8')
        result = run_python(self.vault / 'beyin.py', ['rollback'], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')
        result = run_python(extracted / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')

    def test_package_update_seeds_missing_template_and_preserves_user_edits_on_rollback(self):
        root = Path(self.tmp.name)
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        first = build_package(root / 'old.zip', '3.0.1', env)
        extracted = root / 'old'
        with zipfile.ZipFile(first) as archive:
            archive.extractall(extracted)
        result = run_python(extracted / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.vault / '📋 Templates/Kisi.md'
        installed.unlink()  # Older installations do not have this optional note template.
        package = build_package(root / 'new.zip', '3.0.2', env)
        result = run_python(self.vault / 'beyin.py', ['update', '--package', package], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_bytes(), TEMPLATE.read_bytes())
        installed.write_text('USER_TEMPLATE_AFTER_UPDATE', encoding='utf-8')
        result = run_python(self.vault / 'beyin.py', ['rollback'], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(encoding='utf-8'), 'USER_TEMPLATE_AFTER_UPDATE')
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')

    def test_update_leaves_a_template_kept_in_a_renamed_folder_alone(self):
        # #1269: the user moved `📋 Templates` to a plain name; every update brought the emoji folder back.
        root = Path(self.tmp.name)
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        first = build_package(root / 'old.zip', '3.0.1', env)
        extracted = root / 'old'
        with zipfile.ZipFile(first) as archive:
            archive.extractall(extracted)
        result = run_python(extracted / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        seeded = self.vault / '📋 Templates'
        seeded.rename(self.vault / 'Templates')
        kept = self.vault / 'Templates/Kisi.md'
        kept.write_text('USER_TEMPLATE', encoding='utf-8')
        package = build_package(root / 'new.zip', '3.0.2', env)
        result = run_python(self.vault / 'beyin.py', ['update', '--package', package], self.vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(seeded.exists())
        self.assertEqual(kept.read_text(encoding='utf-8'), 'USER_TEMPLATE')

        # Only a folder with the template in it stands in for the stock one.
        kept.unlink()
        for name in ('05-Templates', 'Email Templates'):
            (self.vault / name).mkdir()
        (self.vault / 'Email Templates/Kisi.md').write_text('another folder', encoding='utf-8')
        plan = [sys.executable, '-c', 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); '
                'import install_v3; print(install_v3.person_template_present(Path(sys.argv[2])))',
                str(ROOT / 'scripts'), str(self.vault)]
        self.assertEqual(subprocess.run(plan, capture_output=True, text=True, env=env, timeout=60).stdout.strip(), 'False')
        (self.vault / '05-Templates/Kisi.md').write_text('USER_TEMPLATE', encoding='utf-8')
        self.assertEqual(subprocess.run(plan, capture_output=True, text=True, env=env, timeout=60).stdout.strip(), 'True')

    def test_skill_example_is_valid_note_create_json(self):
        section = GUIDE.read_text(encoding='utf-8').split("\n    'kisi': (", 1)[1].split('\n    \'', 1)[0]
        example = json.loads(re.search(r'```json\n(.*?)\n```', section, re.S)[1])
        self.assertEqual(example['metadata']['kind'], 'person')
        self.assertTrue(example['source'].startswith('notes/kisiler/'))
        self.create(example['source'], example['text'], example['metadata'])
        self.assertEqual(self.records('Ayşe hoca')[0]['source'], example['source'])


if __name__ == '__main__':
    unittest.main()
