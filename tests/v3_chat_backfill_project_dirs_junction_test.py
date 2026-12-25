"""Regression tests for NTFS junction escapes in chat-backfill project_dirs()."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'))
import beyin_v3_chat_backfill as backfill


def _create_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'mklink /J failed: {proc.stdout} {proc.stderr}')


def _remove_junction(link: Path) -> None:
    if link.exists() or link.is_symlink():
        subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True, check=False)


class ChatBackfillProjectDirsJunctionTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'NTFS junctions require Windows')
    def test_project_dirs_rejects_ntfs_junction_pointing_outside_projects_root(self):
        with tempfile.TemporaryDirectory(prefix='beyin-bf-junc-') as raw:
            base = Path(raw)
            vault = base / 'vault'
            proj_root = base / 'projects'
            outside = base / 'outside'
            for folder in (vault, proj_root, outside):
                folder.mkdir(parents=True, exist_ok=True)

            transcript = outside / '11111111-2222-3333-4444-555555555555.jsonl'
            transcript.write_text(
                json.dumps({
                    'type': 'user',
                    'cwd': str(vault),
                    'timestamp': '2026-12-20T10:00:00Z',
                    'message': {'content': 'outside transcript'},
                }) + '\n',
                encoding='utf-8',
            )

            junction = proj_root / backfill.sanitized(os.path.realpath(vault))
            _create_junction(junction, outside)
            try:
                found = backfill.project_dirs(vault, proj_root)
                self.assertEqual(found, [])
            finally:
                _remove_junction(junction)


if __name__ == '__main__':
    unittest.main()
