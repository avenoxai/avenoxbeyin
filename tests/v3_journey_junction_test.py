"""Tests that journey companion directory discovery rejects Windows NTFS junctions."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_journey as journey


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
class JourneyJunctionTest(unittest.TestCase):
    def test_companion_dirs_rejects_outside_junction(self):
        with tempfile.TemporaryDirectory(prefix='avx-jrn-junc-') as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            vault.mkdir()
            outside = base / 'outside'
            outside.mkdir()
            link = vault / 'companion'
            _mkjunction(link, outside)
            try:
                dirs = journey._companion_dirs(vault, None, None)
                self.assertNotIn('companion', dirs)
            finally:
                _rmjunction(link)

    def test_companion_dirs_rejects_in_vault_junction(self):
        with tempfile.TemporaryDirectory(prefix='avx-jrn-junc-') as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            vault.mkdir()
            other = vault / 'other'
            other.mkdir()
            link = vault / 'companion'
            _mkjunction(link, other)
            try:
                dirs = journey._companion_dirs(vault, None, None)
                self.assertNotIn('companion', dirs)
            finally:
                _rmjunction(link)

    def test_companion_dirs_accepts_regular_dir(self):
        with tempfile.TemporaryDirectory(prefix='avx-jrn-junc-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            (vault / 'companion').mkdir(parents=True)
            dirs = journey._companion_dirs(vault, None, None)
            self.assertIn('companion', dirs)


if __name__ == '__main__':
    unittest.main()
