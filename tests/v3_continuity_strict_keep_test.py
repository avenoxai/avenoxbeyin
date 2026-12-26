"""Continuity _current() must honor strict_keep from retrieval.json."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_continuity as continuity  # noqa: E402


class ContinuityStrictKeepTest(unittest.TestCase):
    def test_current_keeps_strict_keep_anchor_under_daily(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            (vault / 'daily').mkdir(parents=True)
            state.mkdir(parents=True)
            (state / 'retrieval.json').write_text(
                json.dumps({'strict_keep': ['daily/']}),
                encoding='utf-8',
            )
            body = '# Daily\n\nQuartz rollback switch uses amber profile.\n'
            (vault / 'daily' / '2026-06-01.md').write_text(body, encoding='utf-8')
            store = runtime.MemoryStore(state, vault)
            store.ingest(dict(id='daily-1', title='Daily', source='daily/2026-06-01.md', text=body))
            record = store._records()[0]
            saved = {
                'version': 2,
                'at': 100,
                'project': record.get('project'),
                'refs': [{
                    'id': record['id'],
                    'revision': record.get('revision'),
                    'source_sha256': record.get('source_sha256'),
                }],
            }
            current = continuity._current(store, saved)
            self.assertEqual([item['id'] for item in current], ['daily-1'])


if __name__ == '__main__':
    unittest.main()
