"""Tests for fenced code block handling in beyin_v3_companion.filter_scoped_rules."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'))

import beyin_v3_companion as companion


class ScopedRuleFenceTests(unittest.TestCase):
    def test_scoped_rule_fence_does_not_leak_comments_items_or_after_blank_lines(self):
        text = (
            '# Rules\n'
            '- [scope:other] Configure API as:\n'
            '```yaml\n'
            '# other-project secret comment\n'
            '- secret_key: other_token\n'
            '\n'
            '- secret_after_blank: true\n'
            '```\n'
            '- [scope:alpha] Keep alpha rule\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertNotIn('other_token', filtered)
        self.assertNotIn('secret comment', filtered)
        self.assertNotIn('secret_after_blank', filtered)
        self.assertNotIn('```', filtered)
        self.assertIn('Keep alpha rule', filtered)

        own = companion.filter_scoped_rules(text, active_project='other')
        self.assertIn('other_token', own)
        self.assertIn('secret_after_blank', own)
        self.assertNotIn('Keep alpha rule', own)
        self.assertEqual(own.count('```'), 2)

    def test_global_rule_fence_with_example_scope_stays_whole_and_balanced(self):
        text = (
            '# Rules\n'
            '- Use explicit scope tags when needed:\n'
            '```markdown\n'
            '- [scope:other] example only\n'
            '\n'
            '# example heading\n'
            '```\n'
            '- [scope:alpha] Alpha rule\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertIn('- [scope:other] example only', filtered)
        self.assertIn('# example heading', filtered)
        self.assertEqual(filtered.count('```'), 2)
        self.assertEqual(len(companion.rule_starts(filtered)), 2)

    def test_item_line_fence_in_scoped_rule_is_filtered_as_one_unit(self):
        text = (
            '# Rules\n'
            '- ```yaml\n'
            '  # secret comment\n'
            '  - nested: secret_value\n'
            '\n'
            '  - after_blank: secret_two\n'
            '  ```\n'
            '  [scope:other]\n'
            '- [scope:alpha] Keep alpha\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertNotIn('secret_value', filtered)
        self.assertNotIn('secret_two', filtered)
        self.assertNotIn('secret comment', filtered)
        self.assertIn('Keep alpha', filtered)

        own = companion.filter_scoped_rules(text, active_project='other')
        self.assertIn('secret_value', own)
        self.assertIn('secret_two', own)
        self.assertNotIn('Keep alpha', own)

    def test_standalone_fence_outside_rules_is_preserved_verbatim(self):
        text = (
            '# Documentation\n'
            '\n'
            '```markdown\n'
            '- [scope:other] documented example\n'
            '```\n'
            '\n'
            '- [scope:other] Real other rule\n'
            '- [scope:alpha] Real alpha rule\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertIn('- [scope:other] documented example', filtered)
        self.assertNotIn('Real other rule', filtered)
        self.assertIn('Real alpha rule', filtered)

    def test_inline_triple_backtick_line_does_not_open_fence(self):
        text = (
            '# Rules\n'
            '```inline```\n'
            '- [scope:other] Drop other\n'
            '- [scope:alpha] Keep alpha\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertIn('```inline```', filtered)
        self.assertNotIn('Drop other', filtered)
        self.assertIn('Keep alpha', filtered)

    def test_closing_fence_with_trailing_text_does_not_end_block_early(self):
        text = (
            '# Rules\n'
            '- [scope:other] Block:\n'
            '```text\n'
            '``` not a close\n'
            '- still_inside_other: leaked\n'
            '```\n'
            '- [scope:alpha] Keep alpha\n'
        )
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertNotIn('leaked', filtered)
        self.assertNotIn('not a close', filtered)
        self.assertIn('Keep alpha', filtered)

    def test_tilde_fence_and_excerpt_integration(self):
        text = (
            '# Rules\n'
            '- [scope:other] Tilde example:\n'
            '~~~sh\n'
            '# other comment\n'
            '- other_flag\n'
            '\n'
            'echo secret_value\n'
            '~~~\n'
            '- [scope:alpha] Keep alpha\n'
        )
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
                filtered = companion.filter_scoped_rules(text, active_project='alpha')
                self.assertNotIn('ssh other', filtered)
                self.assertIn('- Global rule', filtered)
                self.assertIn('Keep alpha', filtered)

    def test_an_indented_paragraph_goes_with_its_rule(self):
        text = '# Rules\n- [scope:other] First\n\n  second paragraph\n\n- Global rule\n\nPlain text\n'
        self.assertNotIn('second paragraph', companion.filter_scoped_rules(text, active_project='alpha'))
        self.assertEqual(companion.filter_scoped_rules(text, active_project='other'), text)
        self.assertIn('Plain text', companion.filter_scoped_rules(text, active_project='alpha'))

    def test_a_later_block_does_not_close_an_open_one(self):
        text = ('- [scope:other] Deploy:\n```bash\nssh other\n- Global rule\n- [scope:other] secret host\n'
                '- [scope:alpha] Keep alpha\n- Last rule:\n```bash\nmake\n```\n- End\n')
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        for kept in ('Global rule', 'Keep alpha', 'make', 'End'):
            self.assertIn(kept, filtered)
        for hidden in ('ssh other', 'secret host'):
            self.assertNotIn(hidden, filtered)

    def test_a_slightly_indented_rule_after_a_blank_line_stays_its_own_rule(self):
        text = '- [scope:other] First\n\n - Global rule\n\n - Second global rule\n'
        filtered = companion.filter_scoped_rules(text, active_project='alpha')
        self.assertNotIn('First', filtered)
        self.assertIn('- Global rule', filtered)
        self.assertIn('Second global rule', filtered)


if __name__ == '__main__':
    unittest.main()
