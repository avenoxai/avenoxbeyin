"""Configured index exclusions must fail closed in memory audits."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_audit as audit
import beyin_v3_index as index


class AuditExclusionsFailClosedTest(unittest.TestCase):
    BODY = 'database deployment protocol testing configuration pipeline reliability\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='audit-excl-fc-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.state.mkdir()
        self.write('knowledge/a.md', self.BODY)
        self.write('excluded_box/secret.md', self.BODY)

    def write(self, relative, body):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
        return path

    def test_exclusions_exception_fails_closed_in_audit_memory(self):
        with patch.object(index, 'exclusions', side_effect=OSError('PRIVATE-STATE-CANARY')):
            with self.assertRaises(OSError) as caught:
                audit.audit_memory(self.vault, state=self.state)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), 'audit source scan failed')

    def test_corrupt_index_json_fails_closed_in_audit_memory(self):
        (self.state / 'index.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(OSError) as caught:
            audit.audit_memory(self.vault, state=self.state)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), 'audit source scan failed')

    def test_corrupt_index_root_json_fails_closed_in_audit_memory(self):
        (self.state / 'index-root.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(OSError) as caught:
            audit.audit_memory(self.vault, state=self.state)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), 'audit source scan failed')

    def test_explicit_target_in_index_excluded_dir_is_rejected(self):
        (self.state / 'index.json').write_text(
            json.dumps({'excluded_dirs': ['excluded_box']}), encoding='utf-8'
        )
        with self.assertRaises(ValueError):
            audit.audit_memory(self.vault, state=self.state, target_file='excluded_box/secret.md')

    def test_explicit_target_in_root_excluded_dir_is_rejected_only_at_root(self):
        (self.state / 'index-root.json').write_text(
            json.dumps({'root_excluded_dirs': ['excluded_box']}), encoding='utf-8'
        )
        self.write('nested/excluded_box/ok.md', self.BODY)
        with self.assertRaises(ValueError):
            audit.audit_memory(self.vault, state=self.state, target_file='excluded_box/secret.md')
        report = audit.audit_memory(self.vault, state=self.state, target_file='nested/excluded_box/ok.md')
        self.assertEqual(report['target'], 'nested/excluded_box/ok.md')
        self.assertEqual(len(report['findings']), 1)

    def test_valid_exclusions_keep_ordinary_audit_working(self):
        self.write('knowledge/b.md', self.BODY)
        (self.state / 'index.json').write_text(
            json.dumps({'excluded_dirs': ['excluded_box']}), encoding='utf-8'
        )
        report = audit.audit_memory(self.vault, state=self.state)
        self.assertEqual(report['notes_scanned'], 2)
        self.assertEqual(len(report['findings']), 1)
        self.assertNotIn('excluded_box', json.dumps(report))


if __name__ == '__main__':
    unittest.main()
