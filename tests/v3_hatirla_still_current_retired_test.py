"""hatirla.still_current must return False for retired/archived notes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hatirla as hatirla  # noqa: E402


class HatirlaStillCurrentRetiredTest(unittest.TestCase):
    def test_still_current_rejects_archived_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            vault.mkdir()
            active_body = '# Active\n\nQuartz rollback switch details.\n'
            archived_body = '# Archived\n\nQuartz rollback switch archive.\n'
            (vault / 'active.md').write_text(active_body, encoding='utf-8')
            (vault / 'archived.md').write_text(
                '---\n' + json.dumps({'id': 'archived-1', 'status': 'archived'}) + '\n---\n' + archived_body,
                encoding='utf-8',
            )
            store = runtime.MemoryStore(state, vault)
            store.ingest(dict(id='active-1', title='Active', source='active.md', text=active_body))
            store.ingest(dict(id='archived-1', title='Archived', source='archived.md', status='archived', text=archived_body))
            records = {r['id']: r for r in store._records()}

            def result_for(record):
                return {
                    'id': record['id'],
                    'kaynak': record['source'],
                    'surum': record.get('source_sha256'),
                    'revizyon': record.get('revision'),
                }

            found = hatirla.search(vault, state, 'quartz rollback switch', engine=runtime)
            self.assertEqual([r['id'] for r in found['sonuclar']], ['active-1'])
            self.assertTrue(hatirla.still_current(vault, state, result_for(records['active-1']), engine=runtime))
            self.assertFalse(hatirla.still_current(vault, state, result_for(records['archived-1']), engine=runtime))


if __name__ == '__main__':
    unittest.main()
