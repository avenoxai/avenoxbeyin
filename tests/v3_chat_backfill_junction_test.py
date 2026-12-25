import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_chat_backfill as backfill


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
class ChatBackfillJunctionTest(unittest.TestCase):
    def test_projects_dir_rejects_ntfs_junction(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            outside = base / 'outside-proj'
            claude_root = base / 'claude-projects'
            vault.mkdir()
            outside.mkdir()
            claude_root.mkdir()
            (outside / 'aaaaaaaa-1111-2222-3333-444444444444.jsonl').write_text(
                '{"type":"user","timestamp":"2026-12-01T10:00:00Z","message":{"content":"outside"}}\n',
                encoding='utf-8',
            )
            junc = claude_root / 'linked-proj'
            _make_junction(junc, outside)
            try:
                with self.assertRaisesRegex(ValueError, 'not a link'):
                    backfill._folders(vault, junc)
            finally:
                _remove_junction(junc)

    def test_projects_dir_accepts_plain_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            plain = base / 'plain-proj'
            vault.mkdir()
            plain.mkdir()

            folders, explicit = backfill._folders(vault, plain)

            self.assertEqual(folders, [plain])
            self.assertTrue(explicit)


if __name__ == '__main__':
    unittest.main()
