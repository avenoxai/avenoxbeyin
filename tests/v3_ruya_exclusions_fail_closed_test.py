"""Regression tests: ruya Corpus must fail closed when index exclusion settings are invalid."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
RUYA = ROOT / 'extras' / 'ruya'
RESEARCH = RUYA / 'research'
for entry in (str(SCRIPTS), str(RUYA), str(RESEARCH)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import beyin_v3 as policy
import beyin_v3_index as index
from beyin_v3_jev import remote_gate
from corpus import Corpus


def _make_source(vault: Path, state: Path) -> Corpus:
    source = Corpus.__new__(Corpus)
    source.vault = vault
    source.vault_root = vault
    source.state = state
    source.policy = policy
    source.index = index
    source.remote_gate = remote_gate
    return source


class RuyaExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / 'excluded_proj').mkdir()
        (self.vault / 'excluded_proj' / 'secret_note.md').write_text('# Secret\nprivate text\n', encoding='utf-8')
        self.source = _make_source(self.vault, self.state)

    def test_excluded_folders_raises_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.source.excluded_folders()

    def test_excluded_folders_raises_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.source.excluded_folders()

    def test_policy_context_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        allowed, scopes, error = self.source.policy_context()
        self.assertIsNone(allowed)
        self.assertIsNone(scopes)
        self.assertEqual(error, 'invalid_remote_or_scope_policy')

    def test_policy_context_fails_closed_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        allowed, scopes, error = self.source.policy_context()
        self.assertIsNone(allowed)
        self.assertIsNone(scopes)
        self.assertEqual(error, 'invalid_remote_or_scope_policy')

    def test_remote_reason_rejects_note_when_index_json_corrupt(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        ctx = self.source.policy_context()
        reason = self.source.remote_reason(
            'excluded_proj/secret_note.md', 'notes', {}, '# Secret', 'abc', {}, ctx
        )
        self.assertEqual(reason, 'invalid_remote_or_scope_policy')

    def test_policy_context_fails_closed_when_exclusions_raises(self):
        with patch.object(index, 'exclusions', side_effect=OSError('unreadable')):
            allowed, scopes, error = self.source.policy_context()
        self.assertIsNone(allowed)
        self.assertIsNone(scopes)
        self.assertEqual(error, 'invalid_remote_or_scope_policy')


if __name__ == '__main__':
    unittest.main()
