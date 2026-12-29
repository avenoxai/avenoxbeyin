"""Sensitive paths, possessive folders, rule scoping, scoped rule fences, and null visibility contracts."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import beyin_here, fresh_runtime
from v3_package_helpers import ROOT, build_package, inherited_env, run_python, snapshot
from v3_product_test import StoreCase

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_audit as audit
import beyin_v3_companion as companion
from beyin_v3_companion import excerpt, filter_scoped_rules, rule_starts
import beyin_v3_lint as lint
import beyin_v3_recap as recap
import beyin_v3_sync as sync
from beyin_v3_sync import SyncEngine
import beyin_v3_triage as triage




class InstalledSensitiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='sensitive-installed-'))).resolve()
        self.vault = self.root / 'Örnek Beyin'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        package = build_package(self.root / 'release.zip', '3.0.1', self.env)
        extracted = self.root / 'package'
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extracted)
        result = run_python(extracted / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.sources = ['notes/safe.md', '🔐 Kasa/hidden.md', '410-ŞİFRELER/hidden.md',
                        'MÜŞTERİLER/hidden.md', 'notes/Özel/hidden.md',
                        unicodedata.normalize('NFD', 'Şifreler') + '/hidden.md']
        for i, source in enumerate(self.sources):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Quartz rollout CANARY_' + str(i), encoding='utf-8')
        self.scripts = self.vault / '.claude/scripts'
        with fresh_runtime(self.vault, self.env, self.scripts):
            from beyin_v3_sync import SyncEngine
            engine = SyncEngine(self.vault, self.state)
            with closing(engine.store), patch('beyin_v3_sync.sensitive_excluded', return_value=False):
                self.assertEqual(engine.sync()['status'], 'succeeded')

    def indexed(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            return {json.loads(row[0])['source'] for row in db.execute('SELECT payload FROM records')}

    def cli(self, *args):
        result = beyin_here(self.vault, self.env, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_legacy_sensitive_rows_are_hidden_then_unindexed_without_touching_notes(self):
        self.assertLessEqual(set(self.sources), self.indexed())
        before = snapshot(self.vault), snapshot(self.state)
        result = self.cli('context', 'Quartz rollout', '--no-sync')
        self.assertEqual([r['source'] for r in result['records']], ['notes/safe.md'])
        with fresh_runtime(self.vault, self.env, self.scripts):
            from beyin_v3 import MemoryStore
            with closing(MemoryStore(self.state, self.vault, read_only=True)) as store:
                self.assertEqual(store.source_snapshot(['hidden.md'])['records'], [])
        self.cli('doctor')
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)
        self.assertLessEqual(set(self.sources), self.indexed())
        payload = dict(source='notes/Özel/new.md', text='Quartz rollout new private note')
        result = run_python(self.vault / 'beyin.py', ['note-create', '--file', '-'], self.vault, self.env, payload)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.vault / payload['source']).exists())
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

        notes = {source: (self.vault / source).read_bytes() for source in self.sources}
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertTrue(self.indexed().isdisjoint(self.sources[1:]))
        for source, data in notes.items():
            self.assertEqual((self.vault / source).read_bytes(), data, source)



def _load(name):
    spec = importlib.util.spec_from_file_location(name + '_possessive_test', SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PossessiveSensitiveFolderTest(unittest.TestCase):
    POSSESSIVES = ('Şifrem', 'Parolam', 'Kasam', 'Wi-Fi Şifresi', 'Faturam', 'Müşterim',
                   'Vergim', 'Şifren', 'Kasası', 'Elektrik Faturası', 'Şifremiz', 'ŞİFRENİZ',
                   'Müşterilerimiz', 'Kimliğiniz', 'Parolalarınız')

    def test_singular_possessive_folders_stay_out_of_the_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            for index, folder in enumerate(self.POSSESSIVES + ('Notlar',)):
                note = vault / folder / 'not.md'
                note.parent.mkdir()
                note.write_text(f'Zirkon KANARYA{index} hesap bilgisi.\n', encoding='utf-8')
            engine = SyncEngine(vault, state)
            engine.sync()
            records = engine.store.retrieve('Zirkon', audience='internal', limit=50)['records']
            indexed = {record['source'].split('/')[0] for record in records}
            self.assertEqual(indexed, {'Notlar'})

    def test_every_copy_of_the_rule_agrees(self):
        notice = _load('beyin_v3_yakala_notice')
        for name in self.POSSESSIVES:
            with self.subTest(name=name):
                self.assertTrue(beyin_v3.sensitive_excluded(name))
                self.assertFalse(notice._inbox_name(name + ' Inbox'))
        # Ordinary words that share a prefix, and the cash register exemption.
        for name in ('Kasım', 'Kasaba', 'Özellikler', 'Yazar Kasası', 'Yazar Kasam', 'Finansman', 'Notlar'):
            with self.subTest(name=name):
                self.assertFalse(beyin_v3.sensitive_excluded(name))
        self.assertTrue(notice._inbox_name('Yazar Kasası Inbox'))




COMPANION = '🔮 850-Companion'

class RulesScopingTest(StoreCase):
    def write(self, source, body, *, indexed=True, visibility='internal'):
        target = self.seed(source, body)
        if indexed:
            self.store.ingest(dict(id=source, source=source, kind='note', status='active', text=body,
                                   visibility=visibility, updated_at='2026-10-12T00:00:00Z'))
        return target

    def rules(self, text='- Global kural'):
        self.write(COMPANION + '/Kurallar.md', text)

    def context(self, project):
        return companion.context(self.store, 8000, 'session-1', 'claude', project=project)

    def test_layer_only_current_public_project_rules(self):
        self.rules()
        source = 'projects/alpha/Kurallar.md'
        self.write(source, '- UNINDEXED', indexed=False)
        for project in (None, 'alpha'):
            self.assertNotIn('UNINDEXED', self.context(project))
        self.write(source, '- PRIVATE', visibility='private')
        self.assertNotIn('PRIVATE', self.context('alpha'))
        self.write('projects/beta/Kurallar.md', '- Beta kuralı')
        for project in (None, 'alpha', '../../outside', 'beta'):
            text = self.context(project)
            self.assertIn('Global kural', text)
            self.assertEqual('[projects/beta/Kurallar.md]' in text, project == 'beta')
        self.assertIn('Beta kuralı', self.context('beta'))
        self.write('projects/beta/Kurallar.md', '- CHANGED', indexed=False)
        self.assertNotRegex(self.context('beta'), 'CHANGED|Beta kuralı')

    def test_symlink_does_not_switch_projects(self):
        self.rules()
        target = self.write('projects/beta/Kurallar.md', '- BETA-MARKER')
        try:
            (self.vault / 'projects/alpha').symlink_to(target.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertNotIn('BETA-MARKER', self.context('alpha'))

    def test_global_and_project_rules(self):
        text = ('# Kurallar\n\n- Genel\n- [scope: global] Ortak\n- [kapsam: genel] Hepsi\n'
                '- [scope: backend] Sunucu\n- [kapsam: backend, ARŞİV] Veri\n- scope: mobile Telefon\n')
        for empty in (None, ''):
            self.assertEqual(companion.filter_scoped_rules(text, empty), text)
        for project, extra in [('backend', ['Sunucu', 'Veri']), ('arsiv', ['Veri']), ('arşiv', ['Veri']),
                               ('mobile', ['Telefon']), ('frontend', [])]:
            actual = companion.filter_scoped_rules(text, project)
            self.assertEqual([line.split()[-1] for line in actual.splitlines() if line.startswith('-')],
                             ['Genel', 'Ortak', 'Hepsi', *extra], project)

    def test_a_project_folder_name_is_matched_as_people_write_it(self):
        text = ''.join(f'- [kapsam: {name}] KURAL{i}\n' for i, name in enumerate(
            ('Lale Bahçe', 'lale-bahce', 'Lale_Bahçe', 'Atlas, Lale Bahçe', 'Lale', 'Lale Bahçe 2', 'Lalebahçe')))
        for project in ('lale-bahce', 'Lale Bahçe', 'lale_bahce'):
            self.assertEqual(re.findall(r'KURAL\d', companion.filter_scoped_rules(text, project)),
                             ['KURAL0', 'KURAL1', 'KURAL2', 'KURAL3'], project)

    def test_a_scope_tag_in_code_is_an_example(self):
        # As a pin marker (#890) and a reason (#924) quoted in code: the rule stays global.
        self.rules('# Kurallar\n\n'
                  '- INLINE-MARKER: proje kuralına `[kapsam: proje]` etiketi koy.\n'
                  '- BARE-MARKER: commit başlığında `scope: api` yaz.\n'
                  '- FENCE-MARKER: istek şöyle olsun:\n  ```yaml\n  scope: openid\n  ```\n'
                  '- QUOTED-MARKER: [kapsam: `proje`] biçiminde yaz.\n'
                  '- BETA-MARKER: [kapsam: beta] commit başlığında `scope: alpha` yaz.\n')
        for project, own in (('alpha', False), ('beta', True)):
            with self.subTest(project=project):
                text = self.context(project)
                for marker in ('INLINE-MARKER', 'BARE-MARKER', 'FENCE-MARKER', 'QUOTED-MARKER'):
                    self.assertIn(marker, text)
                self.assertIn('scope: openid', text)
                self.assertEqual('BETA-MARKER' in text, own)

    def test_nested_code_keeps_the_parent_rule_scope_at_opening(self):
        self.rules('- [kapsam: Ankara] Önce çalıştır\n  - ```sh\n    echo Ankara\n    ```\n- Ortak kural\n')
        for project in ('İzmir', 'Ankara'):
            text = self.context(project)
            self.assertIn('Ortak kural', text)
            self.assertEqual('echo Ankara' in text, project == 'Ankara')

    def test_adjacent_code_items_keep_their_own_project_scopes(self):
        self.rules('- ```sh [kapsam: Ankara]\n  echo Ankara\n  ```\n'
                  '- ```sh [kapsam: İzmir]\n  echo İzmir\n  ```\n')
        text = self.context('İzmir')
        self.assertIn('echo İzmir', text)
        self.assertNotIn('echo Ankara', text)

    def test_tags_in_examples_and_in_rule_prefixes(self):
        scoped = ['- `[kapsam: alpha]`', '1. `` [scope: alpha] ``', '* `[kapsam: alpha]`:',
                  '- **`[kapsam: alpha]`**', '- [ ] `[kapsam: alpha]`', '- <!-- beyin:pin --> **`[kapsam: alpha]`**',
                  '- `not` [kapsam: alpha] `scope: beta`', '- Kapanmayan ` işareti [kapsam: alpha]',
                  r'- Kural \`[kapsam: alpha]\`', '- ```sh [kapsam: alpha]\n  git push\n  ```\n ']
        scoped.extend(f'{marker} ```\n  git push\n  ```\n  [kapsam: alpha]' for marker in ('-', '1.', '*'))
        examples = ['- Etiketi `[kapsam: alpha]` diye yaz', '- `kapsam: alpha` yaz', '- `[kapsam: alpha] yaz` örneği',
                    '- Etikette kapsam: `proje` yaz', '- Yol `C:\\` ve `[kapsam: alpha]`']
        for rule in scoped + examples:
            text = rule + ' KURAL\n'
            self.assertIn('KURAL', companion.filter_scoped_rules(text, 'alpha'), rule)
            self.assertEqual('KURAL' in companion.filter_scoped_rules(text, 'beta'), rule in examples, rule)




class ScopedRuleFenceTests(unittest.TestCase):
    def test_only_the_owning_project_sees_the_example(self):
        for block in (
            '- [scope:other] Configure:\n```yaml\n# comment\n- key: value\n\n- after: true\n```',
            '- ```yaml\n  # comment\n  - key: value\n\n  - after: true\n  ```\n  [scope:other]',
            '- [scope:other] Block:\n```text\n``` not a close\n- still inside\n```',
            '- [scope:other] Shell:\n~~~sh\n# comment\n- flag\n\necho value\n~~~',
            '- [scope:other] First\n\n  second paragraph',
        ):
            with self.subTest(block=block):
                text = f'# Rules\n{block}\n- [scope:alpha] Keep alpha\n'
                self.assertEqual(filter_scoped_rules(text, 'other').strip(), '# Rules\n' + block)
                self.assertEqual(filter_scoped_rules(text, 'alpha').strip(), '# Rules\n- [scope:alpha] Keep alpha')
                if '~~~' in block:
                    shown = excerpt('Kurallar.md', text, project='alpha')
                    self.assertNotIn('flag', shown)
                    self.assertNotIn('value', shown)
                    self.assertIn('Keep alpha', shown)
                    self.assertEqual(len(rule_starts(shown)), 1)

    def test_indented_sub_bullets_after_a_blank_line_stay_with_the_scoped_rule(self):
        for block in (
            '- [scope:other] Steps:\n\n  - run other deploy\n  - verify other health',
            '1. [kapsam: other] Adımlar:\n\n   - ilk alt adım\n   - ikinci alt adım',
            '- [scope:other] Steps:\n\n\t- tab indented sub-bullet',
            '1. [scope:other] Steps:\n\n  - two spaces under a number\n\n  second paragraph',
            '12) [scope:other] Steps:\n\n  ```bash\n  ssh other\n  ```',
        ):
            with self.subTest(block=block):
                text = f'# Rules\n{block}\n- [scope:alpha] Keep alpha\n'
                self.assertEqual(filter_scoped_rules(text, 'other').strip(), '# Rules\n' + block)
                self.assertEqual(filter_scoped_rules(text, 'alpha').strip(), '# Rules\n- [scope:alpha] Keep alpha')

    def test_documented_scope_is_text(self):
        for example in ('- Global rule:\n```markdown\n- [scope:other] example\n\n# heading\n```',
                        '```markdown\n- [scope:other] documented example\n```', '```inline```'):
            with self.subTest(example=example):
                text = f'# Rules\n\n{example}\n\n- [scope:other] Drop\n- [scope:alpha] Keep\n'
                shown = filter_scoped_rules(text, 'alpha')
                self.assertIn(example, shown)
                self.assertNotIn('Drop', shown)
                self.assertIn('Keep', shown)
                if example.startswith('-'):
                    self.assertEqual(len(rule_starts(shown)), 2)

    def test_the_next_rule_stays_separate(self):
        for hidden, following in (
            ('Deploy:\n```bash\nssh other', '- Global rule\n- [scope:alpha] Keep alpha'),
            ('Deploy:\n  ```bash\n  ssh other', '- Global rule\n- [scope:alpha] Keep alpha'),
            ('First\n\n  second paragraph\n', '- Global rule\n\nPlain text'),
            ('First\n', ' - Global rule\n\n - Second global rule'),
            ('Deploy:\n```bash\nssh other', '- Global rule\n- [scope:alpha] Keep alpha\n- Last rule:\n```bash\nmake\n```\n- End'),
        ):
            with self.subTest(hidden=hidden, following=following):
                text = f'- [scope:other] {hidden}\n{following}\n'
                self.assertEqual(filter_scoped_rules(text, 'alpha').strip(), following.strip())



class VisibilityNullContractTests(unittest.TestCase):
    def test_missing_visibility_defaults_to_internal_but_explicit_null_is_withheld(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        note = vault / "tasks/task.md"
        note.parent.mkdir()
        for field, allowed in (("", True), ("visibility: null\n", False)):
            with self.subTest(field=field):
                note.write_text(f"---\nkind: task\n{field}status: active\nupdated_at: 2026-01-01\n---\n# Task\nBody.\n",
                                encoding="utf-8")
                meta, _ = sync.parse(note.read_text(encoding="utf-8"))
                self.assertEqual(beyin_v3.effective_visibility(meta), "internal" if allowed else None)
                self.assertEqual(triage._scan_allowed(note, vault, frozenset()), allowed)
                self.assertEqual(triage.scan_stale_tasks(vault, 1793000000.0)["open_count"], int(allowed))
                if not allowed:
                    self.assertIsNone(audit._auditable(note, "tasks/task.md"))
                    self.assertTrue(lint._withheld_metadata(meta))
                    self.assertTrue(companion._front_matter_withheld(note))
                    self.assertFalse(recap.source_filter(vault, None)("tasks/task.md"))

    def test_threads_with_null_or_empty_visibility_stay_out_of_triage_and_recap(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        note = vault / "companion/Threads.md"
        note.parent.mkdir()
        for value in ("null", '""', "restricted"):
            with self.subTest(value=value):
                note.write_text(f"---\nvisibility: {value}\n---\n## Active Threads\n### Hidden Topic\nNext: Hidden step\n",
                                encoding="utf-8")
                self.assertEqual(recap._collect_thread_nexts(vault, None), ([], False))
                self.assertEqual(triage.scan_stale_threads(vault, 1793000000.0)["open_count"], 0)



if __name__ == '__main__':
    unittest.main()
