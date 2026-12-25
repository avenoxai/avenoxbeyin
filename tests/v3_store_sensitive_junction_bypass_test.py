"""Regression tests for intra-vault junction/symlink bypass of sensitive_source in MemoryStore."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3  # noqa: E402


def _make_dir_link(link: Path, target: Path):
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


def _remove_dir_link(link: Path):
    if os.path.lexists(link):
        if os.name == 'nt':
            os.rmdir(link)
        else:
            os.unlink(link)


class StoreSensitiveJunctionBypassTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='avx-store-sens-junc-'))
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        (self.vault / 'notes').mkdir()
        (self.vault / 'gizli').mkdir()
        self.secret = self.vault / 'gizli' / 'secret.md'
        self.secret.write_text('TOP_SECRET_CANARY_TOKEN_987654\n', encoding='utf-8')
        self.normal = self.vault / 'notes' / 'public.md'
        self.normal.write_text('Normal public note content about architecture.\n', encoding='utf-8')
        self.junction = self.vault / 'notes' / 'alias'
        _make_dir_link(self.junction, self.vault / 'gizli')
        self.store = beyin_v3.MemoryStore(self.state, self.vault)

    def tearDown(self):
        _remove_dir_link(self.junction)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_sensitive_source_normalizes_backslashes(self):
        self.assertTrue(beyin_v3.sensitive_source('gizli\\secret.md'))
        self.assertTrue(beyin_v3.sensitive_source('notes\\Private\\file.md'))
        self.assertFalse(beyin_v3.sensitive_source('notes\\public.md'))

    def test_source_rejects_intra_vault_junction_to_sensitive_dir(self):
        with self.assertRaises(ValueError):
            self.store._source('notes/alias/secret.md')

    def test_ingest_and_submit_receipt_reject_sensitive_junction(self):
        with self.assertRaises(ValueError):
            self.store.ingest({
                'id': 'sens-1',
                'source': 'notes/alias/secret.md',
                'text': 'TOP_SECRET_CANARY_TOKEN_987654',
            })
        with self.assertRaises(ValueError):
            self.store.submit_receipt(
                'ev-sens-1',
                'touched secret',
                ['notes/alias/secret.md'],
                'claude',
            )

    def test_stale_row_behind_junction_never_leaks_in_retrieve_or_snapshot(self):
        raw = self.secret.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        record = {
            'id': 'stale-sens',
            'source': 'notes/alias/secret.md',
            'source_sha256': sha,
            'text': 'TOP_SECRET_CANARY_TOKEN_987654',
            'visibility': 'internal',
            'trust': 'trusted',
            'revision': 1,
            'facts': {},
            'supersedes': [],
        }
        with self.store._connect() as db:
            db.execute('INSERT INTO records VALUES (?,?)', ('stale-sens', json.dumps(record)))

        eligible, _stale = self.store._eligible('internal')
        self.assertEqual([r['id'] for r in eligible], [])

        res = self.store.retrieve('TOP_SECRET_CANARY_TOKEN_987654', audience='internal')
        self.assertNotIn('TOP_SECRET_CANARY_TOKEN_987654', json.dumps(res))

        snap = self.store.source_snapshot(['secret.md'], audience='internal')
        self.assertEqual(snap['records'], [])
        self.assertNotIn('TOP_SECRET_CANARY_TOKEN_987654', json.dumps(snap))

    def test_normal_source_still_works(self):
        self.assertEqual(self.store._source('notes/public.md'), 'notes/public.md')
        rec = self.store.ingest({
            'id': 'ok-1',
            'source': 'notes/public.md',
            'text': 'Normal public note content about architecture.',
        })
        self.assertEqual(rec['source'], 'notes/public.md')


if __name__ == '__main__':
    unittest.main()
