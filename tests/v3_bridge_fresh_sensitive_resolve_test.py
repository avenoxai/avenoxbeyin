"""Regression tests for resolved sensitive-folder checks in bridge _fresh()."""
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge


def _link_dir(link: Path, target: Path) -> None:
    if os.name == 'nt':
        import _winapi
        try:
            _winapi.CreateJunction(str(target), str(link))
            return
        except OSError:
            pass
    os.symlink(target, link, target_is_directory=True)


def _unlink_dir(link: Path) -> None:
    if link.exists() or link.is_symlink():
        if os.name == 'nt':
            os.rmdir(link)
        else:
            os.unlink(link)


class BridgeFreshSensitiveResolveTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-bridge-fresh-')
        self.base = Path(self._tmp.name).resolve()
        self.vault = self.base / 'kasa-ornek'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.secret_dir = self.vault / '410-Sifreler'
        self.secret_dir.mkdir()
        self.secret_file = self.secret_dir / 'secret.md'
        self.secret_file.write_text('gizli not icerigi', encoding='utf-8')
        self.sha = hashlib.sha256(self.secret_file.read_bytes()).hexdigest()

    def tearDown(self):
        _unlink_dir(self.vault / 'notes' / 'alias')
        self._tmp.cleanup()

    def test_fresh_rejects_relative_parent_traversal_into_sensitive_folder(self):
        record = {
            'source': 'notes/../410-Sifreler/secret.md',
            'source_sha256': self.sha,
        }
        self.assertFalse(bridge._fresh(self.vault, record))

    def test_fresh_rejects_directory_link_pointing_into_sensitive_folder(self):
        notes = self.vault / 'notes'
        notes.mkdir()
        link = notes / 'alias'
        _link_dir(link, self.secret_dir)
        record = {
            'source': 'notes/alias/secret.md',
            'source_sha256': self.sha,
        }
        self.assertFalse(bridge._fresh(self.vault, record))

    def test_fresh_accepts_regular_note_outside_sensitive_folder(self):
        normal = self.vault / 'notes' / 'normal.md'
        normal.parent.mkdir(parents=True, exist_ok=True)
        normal.write_text('normal icerik', encoding='utf-8')
        record = {
            'source': 'notes/normal.md',
            'source_sha256': hashlib.sha256(normal.read_bytes()).hexdigest(),
        }
        self.assertTrue(bridge._fresh(self.vault, record))

    def test_project_context_hides_due_task_reached_via_sensitive_directory_link(self):
        from contextlib import closing
        import json
        notes = self.vault / 'notes'
        notes.mkdir()
        link = notes / 'alias'
        _link_dir(link, self.secret_dir)
        db_path = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            db.execute('INSERT INTO metadata VALUES (?, ?)', ('vault_root', str(self.vault)))
            db.execute('CREATE TABLE records (id TEXT PRIMARY KEY, payload TEXT)')
            record = {
                'id': 'task-1',
                'kind': 'task',
                'status': 'active',
                'visibility': 'internal',
                'title': 'CANARY_SENSITIVE_TASK',
                'next_action': 'do not expose',
                'due_at': '2026-01-01',
                'project': 'ornek',
                'project_id': 'proj123',
                'source': 'notes/alias/secret.md',
                'source_sha256': self.sha,
            }
            db.execute('INSERT INTO records VALUES (?, ?)', ('task-1', json.dumps(record)))
        out = bridge.project_context(self.vault, self.state, 'proj123', 'ornek', today_iso='2026-12-25')
        self.assertNotIn('CANARY_SENSITIVE_TASK', out)


if __name__ == '__main__':
    unittest.main()
