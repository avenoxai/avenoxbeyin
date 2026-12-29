"""Regression test for lint_vault omitting Yakala/Ajan system journals from orphans/unlinked."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_lint  # noqa: E402


class LintYakalaAjanTest(unittest.TestCase):
    def test_yakala_ajan_journal_not_reported_as_orphan_or_unlinked(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            ajan_dir = vault / 'Gelen Kutusu' / 'Yakala' / 'Ajan'
            ajan_dir.mkdir(parents=True)
            (vault / 'knowledge').mkdir()

            journal = ajan_dir / 'Gunluk-2026-12.md'
            journal.write_text(
                '---\ntur: yakala-ajan-gunlugu\nvisibility: internal\n---\n# Yakala ajan gunlugu\n',
                encoding='utf-8')
            target = vault / 'knowledge' / 'hedef.md'
            target.write_text('# Hedef\n', encoding='utf-8')
            orphan = vault / 'knowledge' / 'yetim.md'
            orphan.write_text('# Yetim\n', encoding='utf-8')

            report = beyin_v3_lint.lint_vault(vault)
            self.assertEqual(report['orphans'], ['knowledge/hedef.md', 'knowledge/yetim.md'])
            self.assertEqual(report['unlinked'], [])

            # Even when the journal has outgoing links, it stays out of unlinked.
            journal.write_text(
                '---\ntur: yakala-ajan-gunlugu\nvisibility: internal\n---\n'
                '# Yakala ajan gunlugu\n- [[knowledge/hedef]]\n',
                encoding='utf-8')
            report_linked = beyin_v3_lint.lint_vault(vault)
            self.assertEqual(report_linked['orphans'], ['knowledge/yetim.md'])
            self.assertEqual(report_linked['unlinked'], [])


if __name__ == '__main__':
    unittest.main()
