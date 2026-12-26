"""passage_store.read must deduplicate repeated query words before summing postings."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_passage_store as index_store  # noqa: E402


class PassageStoreDuplicateWordsTest(unittest.TestCase):
    def test_duplicate_words_do_not_double_postings(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            entry = [(0, 0, 6, 'kelime', '')]
            added = [(b'\x01' * 32, b'', entry)]
            self.assertTrue(index_store.save(state, 'f', 'missing', added))
            single, status_single = index_store.read(state, 'f', ['kelime'])
            repeated, status_repeated = index_store.read(state, 'f', ['kelime', 'kelime'])
            self.assertEqual(status_single, 'ok')
            self.assertEqual(status_repeated, 'ok')
            self.assertEqual(repeated.postings['kelime'], single.postings['kelime'])


if __name__ == '__main__':
    unittest.main()
