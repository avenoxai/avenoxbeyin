"""Regression tests for post-unlink secret redaction in Rüya corpus.safe_line()."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
RESEARCH = ROOT / 'extras' / 'ruya' / 'research'
for p in (str(RESEARCH), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from corpus import Corpus


class CorpusSafeLinePostUnlinkRedactTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-corpus-unlink-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.vault = self.base / 'kasa-ornek'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ('records', 'receipts'):
                db.execute(f'CREATE TABLE {table}(id TEXT PRIMARY KEY, payload TEXT)')
        self.corpus = Corpus(self.vault, self.state, self.base / 'index.sqlite3', engine_root=SCRIPTS)
        self.addCleanup(self.corpus.close)

    def _note(self, rel, content):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        payload = {
            'source': rel,
            'kind': 'note',
            'visibility': 'internal',
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute('INSERT OR REPLACE INTO records VALUES (?, ?)', (rel, json.dumps(payload)))

    def test_safe_line_blocks_github_token_split_across_markdown_link(self):
        secret_tail = '1234567890abcdef1234567890abcdef1234'
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = f'Bak [ghp_](SafeTarget){secret_tail}'
        self._note('knowledge/Host.md', f'# Host\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/Host.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))
        page = self.corpus.read(doc['id'], remote=True, session=session)
        joined = '\n'.join(row.get('text', '') for row in page['lines'])
        self.assertNotIn('ghp_' + secret_tail, joined)

    def test_safe_line_blocks_github_token_split_across_wikilink_label(self):
        secret_tail = 'abcdef1234567890abcdef1234567890abcd'
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = f'Bak [[SafeTarget|ghp_]]{secret_tail}'
        self._note('knowledge/HostWiki.md', f'# HostWiki\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/HostWiki.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))

    def test_safe_line_blocks_custom_secret_pattern_split_across_link(self):
        (self.state / 'secret-patterns.txt').write_text('SYNTHSECRET_12345678\n', encoding='utf-8')
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = 'Deger [SYNTHSECRET_](SafeTarget)12345678'
        self._note('knowledge/HostCustom.md', f'# HostCustom\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/HostCustom.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))

    def test_safe_line_still_allows_plain_link_without_secret(self):
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = 'Bak [detay](SafeTarget) burada.'
        self._note('knowledge/Clean.md', f'# Clean\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/Clean.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertEqual(self.corpus.safe_line(doc['id'], line, session), 'Bak detay burada.')


if __name__ == '__main__':
    unittest.main()
