import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAPAK = ROOT / 'extras' / 'kapak-uretimi'
if str(KAPAK) not in sys.path:
    sys.path.insert(0, str(KAPAK))

import uret


def _make_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'mklink /J failed: {proc.stdout} {proc.stderr}')


def _remove_junction(link: Path) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


@unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction test')
class KapakAgyJunctionTest(unittest.TestCase):
    def test_agy_gorseli_rejects_ntfs_junction_conversation_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            brain = base / 'brain'
            outside = base / 'outside-img'
            brain.mkdir()
            outside.mkdir()
            (outside / 'cover.png').write_bytes(b'PNG_SENTINEL')
            conv = '12345678-1234-5678'
            junc = brain / conv
            _make_junction(junc, outside)
            try:
                found = uret.agy_gorseli(brain, conv, time.time() - 60)

                self.assertIsNone(found)
            finally:
                _remove_junction(junc)

    def test_agy_gorseli_accepts_plain_conversation_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            brain = base / 'brain'
            conv = '12345678-1234-5678'
            folder = brain / conv
            folder.mkdir(parents=True)
            img = folder / 'cover.png'
            img.write_bytes(b'PNG_OK')

            found = uret.agy_gorseli(brain, conv, time.time() - 60)

            self.assertEqual(found, img)


if __name__ == '__main__':
    unittest.main()
