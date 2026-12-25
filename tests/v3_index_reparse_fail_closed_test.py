"""Regression tests for Windows NTFS junction/reparse handling in beyin_v3_index."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_index  # noqa: E402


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


class IndexReparseFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='avx-index-reparse-'))
        self.vault = self.base / 'vault'
        self.ext_state = self.base / 'ext_state'
        self.ext_dir = self.base / 'ext_dir'
        self.vault.mkdir()
        self.ext_state.mkdir()
        self.ext_dir.mkdir()
        (self.ext_state / 'index.json').write_text(
            json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}),
            encoding='utf-8',
        )
        db = sqlite3.connect(self.ext_state / 'memory.sqlite3')
        try:
            db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute(
                "INSERT INTO metadata VALUES ('index_excluded_dirs', ?)",
                (json.dumps(['vendor']),),
            )
            db.commit()
        finally:
            db.close()

        self.state_junc = self.base / 'state_junc'
        self.vault_junc = self.vault / 'WalletLink'
        _make_dir_link(self.state_junc, self.ext_state)
        _make_dir_link(self.vault_junc, self.ext_dir)

    def tearDown(self):
        _remove_dir_link(self.state_junc)
        _remove_dir_link(self.vault_junc)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_read_rejects_junction_state_dir(self):
        names, error, present = beyin_v3_index.read(self.state_junc, self.vault)
        self.assertEqual(names, [])
        self.assertTrue(present)
        self.assertIsNotNone(error)

    def test_last_applied_rejects_junction_state_dir(self):
        self.assertEqual(beyin_v3_index.last_applied(self.state_junc), frozenset())

    def test_save_rejects_junction_state_dir(self):
        with self.assertRaises(ValueError):
            beyin_v3_index.save(self.state_junc, self.vault, add=['tmp'])

    def test_read_rejects_file_with_reparse_tag(self):
        real_state = self.base / 'real_state'
        real_state.mkdir()
        cfg = real_state / 'index.json'
        cfg.write_text(json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}), encoding='utf-8')
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if Path(path) == cfg:
                return mock.Mock(st_mode=st.st_mode, st_size=st.st_size, st_reparse_tag=0xA000000C)
            return st

        with mock.patch.object(beyin_v3_index.os, 'lstat', side_effect=fake_lstat):
            names, error, present = beyin_v3_index.read(real_state, self.vault)
        self.assertEqual(names, [])
        self.assertTrue(present)
        self.assertIsNotNone(error)

    def test_sensitive_folders_skips_ntfs_junction(self):
        report = beyin_v3_index.sensitive_folders(self.vault)
        self.assertNotIn('WalletLink', report['review'])
        self.assertNotIn('WalletLink', report['skipped'])


if __name__ == '__main__':
    unittest.main()
