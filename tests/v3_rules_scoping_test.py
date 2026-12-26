"""Rules with a project scope: their tags, their code blocks and what reaches the companion context (#288)."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
import beyin_v3 as runtime

COMPANION = '🔮 850-Companion'


class FilterTest(unittest.TestCase):
    def filtered(self, text, project, kept=(), hidden=()):
        result = companion.filter_scoped_rules(text, active_project=project)
        for part in kept:
            self.assertIn(part, result)
        for part in hidden:
            self.assertNotIn(part, result)
        return result


class RuleScopeTest(FilterTest):
    def test_scopes_of_a_rule(self):
        for rule, scopes in (
                ('- Genel kural', set()),
                ('- [scope: global] Genel kural', set()),
                ('- [kapsam: genel] Genel kural', set()),
                ('- [scope: backend] Sadece backend kuralı', {'backend'}),
                ('- [kapsam: frontend, ui] UI kuralı', {'frontend', 'ui'}),
                ('- scope: mobile Mobil kural', {'mobile'}),
                # Code beside a tag makes no new tag.
                ('- Etikette kapsam: `proje` yaz', set()),
                ('- `not` [kapsam: alpha] `scope: beta` kuralı', {'alpha'}),
                ('- Kapanmayan ` işareti [kapsam: alpha]', {'alpha'}),
                ('- Kural \\`[kapsam: alpha]\\`', {'alpha'}),  # escaped: not code
                ('- Yol `C:\\` ve `[kapsam: alpha]`', set()),
                ('- Etiketi `[kapsam: alpha]` diye yaz', set()),
                ('- `kapsam: alpha` yaz', set()),
                ('- `[kapsam: alpha] yaz` örneği', set())):
            with self.subTest(rule):
                self.assertEqual(companion.rule_scopes(rule), scopes)

    def test_a_tag_copied_with_its_backticks_still_scopes_the_rule(self):
        # The rules template shows `[kapsam: <proje>]` in backticks; 3.34.0 read a copy of it.
        for rule in ('- `[kapsam: alpha]` KURAL', '1. `` [scope: alpha] `` KURAL', '* `[kapsam: alpha]`: KURAL',
                     '- **`[kapsam: alpha]`** KURAL', '- [ ] `[kapsam: alpha]` KURAL',
                     '- <!-- beyin:pin --> **`[kapsam: alpha]` KURAL**'):
            with self.subTest(rule):
                self.assertEqual(companion.rule_scopes(rule), {'alpha'})
                self.filtered(rule + '\n', 'beta', hidden=['KURAL'])

    def test_a_project_gets_the_global_rules_and_its_own(self):
        text = ('# Kurallar\n\n'
                '- Genel kural bir.\n\n'
                '- [scope: backend] Backend kuralı.\n\n'
                '- [scope: frontend] Frontend kuralı.\n\n'
                '- [kapsam: backend, infra] Altyapı kuralı.\n')
        self.filtered(text, 'backend', ['Genel kural bir', 'Backend kuralı', 'Altyapı kuralı'], ['Frontend kuralı'])
        self.filtered(text, 'frontend', ['Genel kural', 'Frontend kuralı'], ['Backend kuralı', 'Altyapı kuralı'])
        for project in (None, ''):
            self.assertEqual(self.filtered(text, project), text)

    def test_turkish_scope_matching(self):
        text = '- [kapsam: ARŞİV] Kural\n- [scope: backend] Other'
        self.filtered(text, 'arşiv', ['Kural'], ['Other'])
        self.filtered(text, 'arsiv', ['Kural'])

    def test_a_tag_after_a_fence_on_the_marker_line_counts(self):
        for marker in ('-', '1.', '*'):
            with self.subTest(marker):
                text = f'{marker} ```\n  git push\n  ```\n  [kapsam: alpha] KURAL\n'
                self.filtered(text, 'beta', hidden=['KURAL'])
                self.filtered(text, 'alpha', ['KURAL'])
        self.filtered('- ```sh [kapsam: alpha]\n  git push\n  ```\n  KURAL\n', 'beta', hidden=['KURAL'])


class ScopedRuleFenceTest(FilterTest):
    """The code block of another project's rule goes with its rule, and only that block."""

    def test_scoped_rule_fence_does_not_leak_comments_items_or_after_blank_lines(self):
        text = ('# Rules\n'
                '- [scope:other] Configure API as:\n'
                '```yaml\n'
                '# other-project secret comment\n'
                '- secret_key: other_token\n'
                '\n'
                '- secret_after_blank: true\n'
                '```\n'
                '- [scope:alpha] Keep alpha rule\n')
        self.filtered(text, 'alpha', ['Keep alpha rule'],
                      ['other_token', 'secret comment', 'secret_after_blank', '```'])
        own = self.filtered(text, 'other', ['other_token', 'secret_after_blank'], ['Keep alpha rule'])
        self.assertEqual(own.count('```'), 2)

    def test_global_rule_fence_with_example_scope_stays_whole_and_balanced(self):
        text = ('# Rules\n'
                '- Use explicit scope tags when needed:\n'
                '```markdown\n'
                '- [scope:other] example only\n'
                '\n'
                '# example heading\n'
                '```\n'
                '- [scope:alpha] Alpha rule\n')
        filtered = self.filtered(text, 'alpha', ['- [scope:other] example only', '# example heading'])
        self.assertEqual(filtered.count('```'), 2)
        self.assertEqual(len(companion.rule_starts(filtered)), 2)

    def test_item_line_fence_in_scoped_rule_is_filtered_as_one_unit(self):
        text = ('# Rules\n'
                '- ```yaml\n'
                '  # secret comment\n'
                '  - nested: secret_value\n'
                '\n'
                '  - after_blank: secret_two\n'
                '  ```\n'
                '  [scope:other]\n'
                '- [scope:alpha] Keep alpha\n')
        self.filtered(text, 'alpha', ['Keep alpha'], ['secret_value', 'secret_two', 'secret comment'])
        self.filtered(text, 'other', ['secret_value', 'secret_two'], ['Keep alpha'])

    def test_standalone_fence_outside_rules_is_preserved_verbatim(self):
        text = ('# Documentation\n'
                '\n'
                '```markdown\n'
                '- [scope:other] documented example\n'
                '```\n'
                '\n'
                '- [scope:other] Real other rule\n'
                '- [scope:alpha] Real alpha rule\n')
        self.filtered(text, 'alpha', ['- [scope:other] documented example', 'Real alpha rule'], ['Real other rule'])

    def test_inline_triple_backtick_line_does_not_open_fence(self):
        text = '# Rules\n```inline```\n- [scope:other] Drop other\n- [scope:alpha] Keep alpha\n'
        self.filtered(text, 'alpha', ['```inline```', 'Keep alpha'], ['Drop other'])

    def test_closing_fence_with_trailing_text_does_not_end_block_early(self):
        text = ('# Rules\n'
                '- [scope:other] Block:\n'
                '```text\n'
                '``` not a close\n'
                '- still_inside_other: leaked\n'
                '```\n'
                '- [scope:alpha] Keep alpha\n')
        self.filtered(text, 'alpha', ['Keep alpha'], ['leaked', 'not a close'])

    def test_tilde_fence_and_excerpt_integration(self):
        text = ('# Rules\n'
                '- [scope:other] Tilde example:\n'
                '~~~sh\n'
                '# other comment\n'
                '- other_flag\n'
                '\n'
                'echo secret_value\n'
                '~~~\n'
                '- [scope:alpha] Keep alpha\n')
        filtered = companion.excerpt('Kurallar.md', text, project='alpha')
        self.assertNotIn('secret_value', filtered)
        self.assertNotIn('other_flag', filtered)
        self.assertIn('Keep alpha', filtered)
        self.assertEqual(len(companion.rule_starts(filtered)), 1)

    def test_a_block_that_never_closes_hides_no_rule_below_it(self):
        for indent in ('', '  '):
            with self.subTest(indent=indent):
                text = ('# Rules\n- [scope:other] Deploy:\n' + indent + '```bash\n' + indent + 'ssh other\n'
                        '- Global rule\n- [scope:alpha] Keep alpha\n')
                self.filtered(text, 'alpha', ['- Global rule', 'Keep alpha'], ['ssh other'])

    def test_an_indented_paragraph_goes_with_its_rule(self):
        text = '# Rules\n- [scope:other] First\n\n  second paragraph\n\n- Global rule\n\nPlain text\n'
        self.filtered(text, 'alpha', ['Plain text'], ['second paragraph'])
        self.assertEqual(self.filtered(text, 'other'), text)

    def test_a_later_block_does_not_close_an_open_one(self):
        text = ('- [scope:other] Deploy:\n```bash\nssh other\n- Global rule\n- [scope:other] secret host\n'
                '- [scope:alpha] Keep alpha\n- Last rule:\n```bash\nmake\n```\n- End\n')
        self.filtered(text, 'alpha', ['Global rule', 'Keep alpha', 'make', 'End'], ['ssh other', 'secret host'])

    def test_a_slightly_indented_rule_after_a_blank_line_stays_its_own_rule(self):
        text = '- [scope:other] First\n\n - Global rule\n\n - Second global rule\n'
        self.filtered(text, 'alpha', ['- Global rule', 'Second global rule'], ['First'])


class CompanionContextTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-scoping-')
        self.addCleanup(tmp.cleanup)
        self.vault, state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        (self.vault / COMPANION).mkdir(parents=True)
        state.mkdir()
        self.store = runtime.MemoryStore(state, self.vault)

    def ingest(self, source, text, **fields):
        self.store.ingest(dict({'id': source, 'kind': 'note', 'status': 'active', 'source': source, 'text': text,
                                'updated_at': '2026-10-12T00:00:00Z'}, **fields))

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def seed(self, rules):
        notes = {
            'Core.md': '# Core\nKimlik.\n',
            'Last-Session.md': '## 2026-10-12 00:00 · etiket · abcd1234\nDevir.\n',
            'Threads.md': '## Active Threads\n### Thread: T1\n**Status:** active\n',
            'Journal.md': '# Journal\n## 2026-10-12\nNot.\n',
            'Kurallar.md': rules,
        }
        for name, body in notes.items():
            self.write(f'{COMPANION}/{name}', body)
            self.ingest(f'{COMPANION}/{name}', body, id=name)

    def context(self, project):
        return companion.context(self.store, 8000, 'session-1', 'claude', project=project)

    def test_project_folder_rules_are_loaded_into_companion_context(self):
        self.seed('# Kurallar\n- Global kural\n')
        source, text = 'projects/alpha/Kurallar.md', '# Alpha Kuralları\n- Alpha özel kuralı\n'
        self.write(source, text)
        without_project = self.context(None)
        self.assertNotIn('Alpha özel kuralı', without_project)
        self.assertIn('Global kural', without_project)

        self.ingest(source, text)
        with_project = self.context('alpha')
        self.assertIn('[projects/alpha/Kurallar.md]', with_project)
        self.assertIn('Alpha özel kuralı', with_project)
        # A project name that leads out of the vault costs nothing.
        self.assertIn('Global kural', self.context('../../outside'))

    def test_private_unindexed_and_changed_project_rules_are_not_delivered(self):
        self.seed('# Kurallar\n- Global kural\n')
        source = 'projects/alpha/Kurallar.md'
        self.write(source, '- PRIVATE-MARKER')
        self.assertNotIn('PRIVATE-MARKER', self.context('alpha'))
        self.ingest(source, '- PRIVATE-MARKER', visibility='private')
        self.assertNotIn('PRIVATE-MARKER', self.context('alpha'))

    def test_project_symlink_alias_does_not_deliver_another_project_rules(self):
        self.seed('# Kurallar\n- Global kural\n')
        self.write('projects/beta/Kurallar.md', '- BETA-MARKER')
        self.ingest('projects/beta/Kurallar.md', '- BETA-MARKER')
        try:
            (self.vault / 'projects/alpha').symlink_to(self.vault / 'projects/beta', target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertNotIn('BETA-MARKER', self.context('alpha'))

    def test_a_scope_tag_in_code_is_an_example(self):
        # As a pin marker (#890) and a reason (#924) quoted in code: the rule stays global.
        self.seed('# Kurallar\n\n'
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
        self.seed('- [kapsam: Ankara] Önce çalıştır\n  - ```sh\n    echo Ankara\n    ```\n- Ortak kural\n')
        for project in ('İzmir', 'Ankara'):
            text = self.context(project)
            self.assertIn('Ortak kural', text)
            self.assertEqual('echo Ankara' in text, project == 'Ankara')

    def test_adjacent_code_items_keep_their_own_project_scopes(self):
        self.seed('- ```sh [kapsam: Ankara]\n  echo Ankara\n  ```\n'
                  '- ```sh [kapsam: İzmir]\n  echo İzmir\n  ```\n')
        text = self.context('İzmir')
        self.assertIn('echo İzmir', text)
        self.assertNotIn('echo Ankara', text)


if __name__ == '__main__':
    unittest.main()
