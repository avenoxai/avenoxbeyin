"""Private, untrusted, malformed or excluded companion sources must not leak in scan_companion."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_triage as triage
from beyin_v3_hygiene import DEFAULT_COMPANION


class TriageCompanionPrivacyGateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='triage-companion-privacy-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.companion = self.vault / DEFAULT_COMPANION
        self.companion.mkdir(parents=True)
        self.state.mkdir(parents=True)

    def _seed(self, header=''):
        prefix = f'---\n{header}\n---\n' if header else ''
        (self.companion / 'Kurallar.md').write_text(
            prefix + '# Kurallar\n- Rule one\n- Rule two\n', encoding='utf-8', newline='\n')
        (self.companion / 'Threads.md').write_text(
            prefix + '## Açık\n### Topic alpha\n### Topic beta\n', encoding='utf-8', newline='\n')
        (self.companion / 'Last-Session.md').write_text(
            prefix + '## 2026-12-20 14:30 · synthetic\n', encoding='utf-8', newline='\n')

    def test_private_and_untrusted_companion_files_are_withheld(self):
        cases = (
            'visibility: private',
            'private: true',
            'tags:\n  - private',
            'visibility: secret',
            'visibility: [private]',
            'trust: untrusted',
            'status: untrusted',
            'kind: untrusted',
        )
        for header in cases:
            with self.subTest(header=header):
                self._seed(header)
                report = triage.scan_companion(self.vault, self.state)
                self.assertEqual(report['rules_count'], 0)
                self.assertEqual(report['active_threads'], 0)
                self.assertIsNone(report['last_session'])

    def test_bom_and_long_private_frontmatter_are_withheld(self):
        pad = 'x' * 5000
        header = json.dumps({'pad': pad, 'visibility': 'private'})
        for name, body in (
            ('Kurallar.md', '# Kurallar\n- Secret rule\n'),
            ('Threads.md', '## Açık\n### Secret topic\n'),
            ('Last-Session.md', '## 2026-12-20 14:30 · secret\n'),
        ):
            (self.companion / name).write_text(
                f'\ufeff---\n{header}\n---\n{body}', encoding='utf-8', newline='\n')
        report = triage.scan_companion(self.vault, self.state)
        self.assertEqual(report['rules_count'], 0)
        self.assertEqual(report['active_threads'], 0)
        self.assertIsNone(report['last_session'])

    def test_malformed_frontmatter_fails_closed(self):
        for name, body in (
            ('Kurallar.md', '---\nvisibility: [unterminated\n---\n- Secret rule\n'),
            ('Threads.md', '---\n{"visibility": "private", broken\n---\n## Açık\n### Secret\n'),
            ('Last-Session.md', '---\nvisibility: private\n## 2026-12-20 14:30 · secret\n'),
        ):
            (self.companion / name).write_text(body, encoding='utf-8', newline='\n')
        report = triage.scan_companion(self.vault, self.state)
        self.assertEqual(report['rules_count'], 0)
        self.assertEqual(report['active_threads'], 0)
        self.assertIsNone(report['last_session'])

    def test_public_and_internal_companion_files_remain_counted(self):
        for header in ('', 'visibility: public', 'visibility: internal'):
            with self.subTest(header=header):
                self._seed(header)
                report = triage.scan_companion(self.vault, self.state)
                self.assertEqual(report['rules_count'], 2)
                self.assertEqual(report['active_threads'], 2)
                self.assertEqual(report['last_session'], '2026-12-20 14:30')


if __name__ == '__main__':
    unittest.main()
