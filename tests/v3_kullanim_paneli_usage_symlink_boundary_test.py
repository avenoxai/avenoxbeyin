"""extras/kullanim-paneli/usage.py must not follow symlinks or Windows junctions/reparse points."""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import usage  # noqa: E402


def _write_session_jsonl(path, session_id, req_id, inp=100, out=25):
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        'type': 'assistant',
        'timestamp': '2026-12-20T10:00:00Z',
        'requestId': req_id,
        'message': {
            'id': 'msg-' + req_id,
            'model': 'claude-sonnet-4-5',
            'usage': {
                'input_tokens': inp,
                'output_tokens': out,
                'cache_creation_input_tokens': 0,
                'cache_read_input_tokens': 0,
            },
        },
    }
    path.write_text(json.dumps(row) + '\n', encoding='utf-8')


def _link_dir(target, link):
    """Create a real directory symlink, or a real NTFS junction on Windows without symlink privilege."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        if os.name == 'nt':
            res = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                 capture_output=True, text=True)
            return res.returncode == 0
        return False


def _unlink_dir(link):
    if not link.exists() and not link.is_symlink():
        return
    if os.name == 'nt' and not link.is_symlink():
        subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True)
    else:
        link.unlink()


def _link_file(target, link):
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        return False


class UsageSymlinkBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='avx-usage-boundary-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / 'state'
        self.projects = self.base / 'projects'
        self.outside = self.base / 'outside-secret-project'
        self.projects.mkdir()
        self.outside.mkdir()
        _write_session_jsonl(self.projects / 'kasa-ornek' / 'normal-sess.jsonl', 'normal-sess', 'req-normal', 10, 5)
        _write_session_jsonl(self.outside / 'external-sess.jsonl', 'external-sess', 'req-ext', 900, 100)

    def test_linked_project_directory_is_skipped(self):
        link = self.projects / 'linked-outside'
        if not _link_dir(self.outside, link):
            self.skipTest('OS cannot create directory symlink or junction')
        self.addCleanup(_unlink_dir, link)

        usage.ingest(self.state, projects_dir=self.projects)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con:
            sessions = {r[0] for r in con.execute('SELECT session FROM sessions')}
        self.assertIn('normal-sess', sessions)
        self.assertNotIn('external-sess', sessions)

    def test_linked_session_and_subagents_directories_are_skipped(self):
        outside_sub = self.outside / 'subagents'
        _write_session_jsonl(outside_sub / 'agent-leak1.jsonl', 'sess-a', 'req-sub-leak', 700, 50)
        (outside_sub / 'agent-leak1.meta.json').write_text(
            json.dumps({'agentType': 'LEAKED_TYPE_CANARY'}), encoding='utf-8')

        sess_link = self.projects / 'kasa-ornek' / 'linked-sess'
        if not _link_dir(self.outside, sess_link):
            self.skipTest('OS cannot create directory symlink or junction')
        self.addCleanup(_unlink_dir, sess_link)

        sub_link = self.projects / 'kasa-ornek' / 'real-sess' / 'subagents'
        sub_link.parent.mkdir(parents=True, exist_ok=True)
        if _link_dir(outside_sub, sub_link):
            self.addCleanup(_unlink_dir, sub_link)

        usage.ingest(self.state, projects_dir=self.projects)
        db_bytes = usage.db_path(self.state).read_bytes()
        self.assertNotIn(b'LEAKED_TYPE_CANARY', db_bytes)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con:
            keys = {r[0] for r in con.execute('SELECT key FROM requests')}
        self.assertEqual(keys, {'msg-req-normal:req-normal'})

    def test_oversized_meta_json_is_ignored(self):
        sub_dir = self.projects / 'kasa-ornek' / 'real-sess' / 'subagents'
        _write_session_jsonl(sub_dir / 'agent-big1.jsonl', 'real-sess', 'req-big1', 20, 5)
        huge_type = 'OVERSIZED_META_' + ('X' * (70 * 1024))
        (sub_dir / 'agent-big1.meta.json').write_text(
            json.dumps({'agentType': huge_type}), encoding='utf-8')

        usage.ingest(self.state, projects_dir=self.projects)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con:
            row = con.execute("SELECT agent_type FROM files WHERE agent_id='big1'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], 'bilinmeyen')

    def test_symlinked_jsonl_and_meta_json_are_skipped(self):
        sym_jsonl = self.projects / 'kasa-ornek' / 'sym-ext.jsonl'
        if not _link_file(self.outside / 'external-sess.jsonl', sym_jsonl):
            self.skipTest('OS cannot create file symlinks')
        sub_dir = self.projects / 'kasa-ornek' / 'real-sess' / 'subagents'
        _write_session_jsonl(sub_dir / 'agent-sym1.jsonl', 'real-sess', 'req-sym1', 15, 5)
        ext_meta = self.outside / 'ext.meta.json'
        ext_meta.write_text(json.dumps({'agentType': 'SYMLINK_META_CANARY'}), encoding='utf-8')
        os.symlink(ext_meta, sub_dir / 'agent-sym1.meta.json')

        usage.ingest(self.state, projects_dir=self.projects)
        db_bytes = usage.db_path(self.state).read_bytes()
        self.assertNotIn(b'SYMLINK_META_CANARY', db_bytes)
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con:
            sessions = {r[0] for r in con.execute('SELECT session FROM sessions')}
        self.assertNotIn('sym-ext', sessions)


if __name__ == '__main__':
    unittest.main()
