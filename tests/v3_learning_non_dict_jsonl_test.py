"""_iter_candidates must skip valid non-dict JSONL rows."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_learning as learning  # noqa: E402


class LearningNonDictJsonlTest(unittest.TestCase):
    def test_non_dict_jsonl_rows_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            vault = Path(tmp) / 'vault'
            state.mkdir()
            vault.mkdir()
            (state / learning.LEARNING_STATE_FILE).write_text('null\n123\n[]\n"text"\n', encoding='utf-8')
            self.assertFalse(learning.has_candidates(state, status=None))
            self.assertEqual(learning.list_candidates(state, status=None), [])
            self.assertEqual(learning.list_candidates(state, status=None, vault=vault), [])


if __name__ == '__main__':
    unittest.main()
