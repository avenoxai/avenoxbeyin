"""Tests that observation approval note checks reject Windows NTFS junctions."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_observations as observations


def _mkjunction(link: Path, target: Path):
    res = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f'mklink /J failed: {res.stderr or res.stdout}')


def _rmjunction(link: Path):
    if link.exists() or os.path.lexists(link):
        subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True, text=True)


@unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction test')
class ObservationsJunctionTest(unittest.TestCase):
    def _row(self, ident='o-0123456789ab'):
        return {
            'id': ident,
            'type': 'tendency',
            'session': 'a' * 24,
            'quote': 'ornek alinti',
            'text': 'Test okuma',
        }

    def _write_note(self, path: Path, row: dict):
        path.write_text(
            '---\n'
            'kind: inference\n'
            f'observation_of: {row["id"]}\n'
            f'observation_type: {row["type"]}\n'
            f'evidence: [{{"session": "{row["session"]}", "quote": "{row["quote"]}"}}]\n'
            '---\n'
            f'# {row["text"]}\n',
            encoding='utf-8',
        )

    def test_approved_note_rejects_in_vault_junction_folder(self):
        with tempfile.TemporaryDirectory(prefix='avx-obs-junc-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            (vault / 'notes').mkdir(parents=True)
            other = vault / 'other'
            other.mkdir()
            link = vault / 'notes' / 'gozlemler'
            _mkjunction(link, other)
            try:
                row = self._row()
                self._write_note(other / f'{row["id"]}.md', row)
                self.assertFalse(observations._approved_note(vault, row))
            finally:
                _rmjunction(link)

    def test_approved_note_rejects_in_vault_junction_parent(self):
        with tempfile.TemporaryDirectory(prefix='avx-obs-junc-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            vault.mkdir()
            other_notes = vault / 'alt-notes'
            (other_notes / 'gozlemler').mkdir(parents=True)
            link = vault / 'notes'
            _mkjunction(link, other_notes)
            try:
                row = self._row()
                self._write_note(other_notes / 'gozlemler' / f'{row["id"]}.md', row)
                self.assertFalse(observations._approved_note(vault, row))
            finally:
                _rmjunction(link)

    def test_approved_note_accepts_regular_note(self):
        with tempfile.TemporaryDirectory(prefix='avx-obs-junc-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            folder = vault / 'notes' / 'gozlemler'
            folder.mkdir(parents=True)
            row = self._row()
            self._write_note(folder / f'{row["id"]}.md', row)
            self.assertTrue(observations._approved_note(vault, row))


if __name__ == '__main__':
    unittest.main()
