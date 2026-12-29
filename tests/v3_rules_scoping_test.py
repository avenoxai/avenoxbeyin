"""Unit tests for rule scoping and dynamic rule layering (Issue #288 Item 1)."""
from pathlib import Path
import re
import sys
import unittest

from v3_product_test import StoreCase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion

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

if __name__ == '__main__':
    unittest.main()
