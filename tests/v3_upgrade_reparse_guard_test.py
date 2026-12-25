import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
UPGRADE_SH = ROOT / 'scripts' / 'upgrade.sh'


def _extract_unsafe_paths_python():
    text = UPGRADE_SH.read_text(encoding='utf-8')
    match = re.search(
        r"unsafe_paths_report\(\)\s*\{.*?python3 - \"\$V\" \"\$@\" <<'PY'\n(.*?)\nPY\n\}",
        text,
        re.DOTALL,
    )
    if not match:
        raise AssertionError('Could not extract unsafe_paths_report python block')
    return match.group(1)


class UpgradeReparseGuardTests(unittest.TestCase):
    def _run_report(self, vault, *relpaths):
        code = _extract_unsafe_paths_python()
        proc = subprocess.run(
            [sys.executable, '-c', code, str(vault), *relpaths],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def _make_junction(self, link_path, target_path):
        proc = subprocess.run(
            ['cmd.exe', '/c', 'mklink', '/J', str(link_path), str(target_path)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def _remove_junction(self, link_path):
        if link_path.exists() or link_path.is_symlink():
            subprocess.run(
                ['cmd.exe', '/c', 'rmdir', str(link_path)],
                capture_output=True, text=True, check=False,
            )

    @unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction test')
    def test_unsafe_paths_report_rejects_ntfs_junction_parent(self):
        with tempfile.TemporaryDirectory(prefix='beyin-upg-junc-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            outside = base / 'outside'
            (vault / '.claude').mkdir(parents=True)
            outside.mkdir()
            (outside / 'settings.json').write_text('{}', encoding='utf-8')
            link = vault / '.claude' / 'scripts'
            self._make_junction(link, outside)
            try:
                out = self._run_report(vault, '.claude/scripts/flush.py', '.claude/scripts/.state/upgrade-stage')
            finally:
                self._remove_junction(link)
            self.assertIn('.claude/scripts: bağlantı', out)

    def test_unsafe_paths_report_allows_regular_directories_and_files(self):
        with tempfile.TemporaryDirectory(prefix='beyin-upg-ok-') as tmp:
            vault = Path(tmp) / 'vault'
            scripts = vault / '.claude' / 'scripts'
            scripts.mkdir(parents=True)
            (scripts / 'flush.py').write_text('# ok\n', encoding='utf-8')
            out = self._run_report(vault, '.claude/scripts/flush.py')
            self.assertEqual(out.strip(), '')


if __name__ == '__main__':
    unittest.main()
