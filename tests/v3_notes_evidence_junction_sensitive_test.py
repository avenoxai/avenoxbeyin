"""Regression tests for NTFS junction/symlink sensitive_source bypass in beyin_v3_notes.evidence_refs."""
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
import beyin_v3_notes  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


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


class NotesEvidenceJunctionSensitiveTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='avx-notes-ev-junc-'))
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.outside = self.base / 'outside'
        self.vault.mkdir()
        self.outside.mkdir()
        (self.vault / 'notes').mkdir()
        (self.vault / 'gizli').mkdir()
        (self.vault / 'notes' / 'ok.md').write_text('ok note\n', encoding='utf-8')
        (self.vault / 'gizli' / 'secret.md').write_text('SECRET_CANARY\n', encoding='utf-8')
        (self.outside / 'ext.md').write_text('OUTSIDE_CANARY\n', encoding='utf-8')
        self.junc_sens = self.vault / 'notes' / 'alias'
        self.junc_ext = self.vault / 'notes' / 'extlink'
        _make_dir_link(self.junc_sens, self.vault / 'gizli')
        _make_dir_link(self.junc_ext, self.outside)
        self.store = beyin_v3.MemoryStore(self.state, self.vault)
        self.engine = SyncEngine(self.vault, self.state)

    def tearDown(self):
        _remove_dir_link(self.junc_sens)
        _remove_dir_link(self.junc_ext)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_evidence_refs_rejects_junction_to_sensitive_dir(self):
        with self.assertRaises(ValueError):
            beyin_v3_notes.evidence_refs(self.engine, ['notes/alias/secret.md'])

    def test_evidence_refs_rejects_junction_outside_vault(self):
        with self.assertRaises(ValueError):
            beyin_v3_notes.evidence_refs(self.engine, ['notes/extlink/ext.md'])

    def test_evidence_refs_accepts_regular_note(self):
        self.assertEqual(
            beyin_v3_notes.evidence_refs(self.engine, ['notes/ok.md']),
            ['notes/ok.md'],
        )


if __name__ == '__main__':
    unittest.main()
