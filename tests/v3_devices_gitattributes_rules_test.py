"""_gitattributes_summary recognizes combined attributes and quoted patterns."""
from pathlib import Path
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_devices as devices  # noqa: E402

UNION = ['**/Last-Session.md merge=union', '**/Journal.md merge=union', '**/Kararlar.md merge=union']


class GitattributesRulesTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='beyin-gitattr-rules-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve()

    def summary(self, *lines):
        (self.vault / '.gitattributes').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return devices._gitattributes_summary(self.vault)

    def test_combined_attributes_and_quoted_patterns_are_recognized(self):
        archive = '"**/Arşiv/*.md" -text'
        for name, lines in (
                ('combined', ['receipts/** -text', archive, '**/Last-Session.md text merge=union',
                              '**/Journal.md merge=union -text', '**/Kararlar.md text eol=lf merge=union']),
                ('quoted', ['"receipts/**" -text', archive, '"**/Last-Session.md" merge=union',
                            '"**/Journal.md" merge=union', '"**/Kararlar.md" merge=union'])):
            with self.subTest(name):
                summary = self.summary(*lines)
                self.assertEqual(summary['missing_union_rules'], [])
                self.assertTrue(summary['receipts_no_text'])
                self.assertTrue(summary['archive_no_text'])
                self.assertFalse(summary['archive_union_conflict'])

    def test_comments_and_other_merge_drivers_do_not_satisfy_rules(self):
        summary = self.summary('# receipts/** -text', '# **/Last-Session.md merge=union', '**/Journal.md merge=binary',
                               '**/Kararlar.md -merge')
        self.assertFalse(summary['receipts_no_text'])
        self.assertEqual(summary['missing_union_rules'], UNION)

    def test_a_merge_attribute_switched_off_again_is_missing(self):
        for later in (' -merge', ' binary', '\n**/Journal.md merge=ours'):
            with self.subTest(later=later):
                self.assertIn(UNION[1], self.summary(UNION[1] + later)['missing_union_rules'])


if __name__ == '__main__':
    unittest.main()
