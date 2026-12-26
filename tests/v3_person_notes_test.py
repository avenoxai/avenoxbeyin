"""Person notes (`kind: person`): the beyin skill's convention must survive sync, retrieval and updates."""
import json
import zipfile
from pathlib import Path
import re
import sys
import tempfile
import unittest

from v3_in_process import beyin_here, fresh_runtime, run_here
from v3_package_helpers import ROOT, build_package, inherited_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse

NAME = '📋 Templates/Kisi.md'
TEMPLATE = ROOT / 'template' / NAME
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
        self.create('notes/kisiler/ayse-yilmaz.md',
                    '# Ayşe Yılmaz\n\n## Beyan\n- 2026-10-12 (kullanıcı): danışman hocam.',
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
        self.create('notes/kisiler/gizli.md', '# Zeynep Demir',
                    {'kind': 'person', 'title': 'Zeynep Demir', 'visibility': 'private'})
        self.assertEqual(self.records('Zeynep Demir'), [])

    def test_template_parses_and_is_not_a_person_record(self):
        text = TEMPLATE.read_text(encoding='utf-8')
        metadata, body = parse(text)
        self.assertNotIn('kind', metadata)  # an empty template must not show up as a person
        self.assertIn('# kind: person', text)
        self.assertEqual(set(metadata['facts']), {'kurum', 'rol', 'iliski', 'son_temas'})
        for heading in ('## Beyan', '## Çıkarım (onay bekliyor)', '## Temaslar', '## Kaynaklar'):
            self.assertIn(heading, body)

    def test_skill_example_is_valid_note_create_json(self):
        section = GUIDE.read_text(encoding='utf-8').split("\n    'kisi': (", 1)[1].split('\n    \'', 1)[0]
        example = json.loads(re.search(r'```json\n(.*?)\n```', section, re.S)[1])
        self.assertEqual(example['metadata']['kind'], 'person')
        self.assertTrue(example['source'].startswith('notes/kisiler/'))
        self.create(example['source'], example['text'], example['metadata'])
        self.assertEqual(self.records('Ayşe hoca')[0]['source'], example['source'])


class PersonTemplateTest(unittest.TestCase):
    """The template belongs to the user once it is in the vault."""

    @classmethod
    def setUpClass(cls):
        packages = tempfile.TemporaryDirectory(prefix='v3-person-packages-')
        cls.addClassCleanup(packages.cleanup)
        folder = Path(packages.name)
        cls.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        cls.release = folder / 'release'
        with zipfile.ZipFile(build_package(folder / 'old.zip', '3.0.1', cls.env)) as archive:
            cls.shipped = archive.namelist()
            archive.extractall(cls.release)
        cls.update = build_package(folder / 'new.zip', '3.0.2', cls.env)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.template = self.vault / NAME

    def install(self, start=run_here):
        self.succeeded(start(self.release / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                             self.vault, self.env))

    def beyin(self, *args):
        self.succeeded(beyin_here(self.vault, self.env, *args))

    def succeeded(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_template_is_seeded_when_missing_and_edits_survive_rollback_and_update(self):
        self.assertNotIn('template/' + NAME, self.shipped)
        self.install(start=run_python)
        self.assertEqual(self.template.read_bytes(), TEMPLATE.read_bytes())
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertNotIn(NAME, manifest['files'])
        self.template.write_text('USER_TEMPLATE_EDIT', encoding='utf-8')
        self.beyin('rollback')
        self.assertEqual(self.template.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')
        self.install()
        self.assertEqual(self.template.read_text(encoding='utf-8'), 'USER_TEMPLATE_EDIT')
        self.template.unlink()  # Older installations do not have this optional note template.
        self.beyin('update', '--package', self.update)
        self.assertEqual(self.template.read_bytes(), TEMPLATE.read_bytes())
        self.template.write_text('USER_TEMPLATE_AFTER_UPDATE', encoding='utf-8')
        self.beyin('rollback')
        self.assertEqual(self.template.read_text(encoding='utf-8'), 'USER_TEMPLATE_AFTER_UPDATE')
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')

    def test_update_leaves_a_template_kept_in_a_renamed_folder_alone(self):
        # #1269: every update brought the emoji folder back beside the user's plain name.
        self.install()
        self.template.parent.rename(self.vault / 'Templates')
        kept = self.vault / 'Templates/Kisi.md'
        kept.write_text('USER_TEMPLATE', encoding='utf-8')
        self.beyin('update', '--package', self.update)
        self.assertFalse(self.template.parent.exists())
        self.assertEqual(kept.read_text(encoding='utf-8'), 'USER_TEMPLATE')

        # Only a folder with the template in it stands in for the stock one.
        def present():
            with fresh_runtime(self.vault, self.env, ROOT / 'scripts'):
                import install_v3
                return install_v3.person_template_present(self.vault)

        kept.unlink()
        for name in ('05-Templates', 'Email Templates'):
            (self.vault / name).mkdir()
        (self.vault / 'Email Templates/Kisi.md').write_text('another folder', encoding='utf-8')
        self.assertIs(present(), False)
        (self.vault / '05-Templates/Kisi.md').write_text('USER_TEMPLATE', encoding='utf-8')
        self.assertIs(present(), True)


if __name__ == '__main__':
    unittest.main()
