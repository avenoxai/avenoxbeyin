"""A scoped rule owns the entire example that goes with it."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_companion import excerpt, filter_scoped_rules, rule_starts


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
