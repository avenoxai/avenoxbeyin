"""Regression tests: upgrade.sh local_hooks_report handles malformed hooks structures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
UPGRADE = ROOT / 'scripts' / 'upgrade.sh'


def _find_bash() -> str | None:
    candidates = [
        r'C:\Program Files\Git\bin\bash.exe',
        r'C:\Program Files (x86)\Git\bin\bash.exe',
        shutil.which('bash'),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            # Skip WSL stub if Git Bash is not present
            if 'WindowsApps' in path:
                continue
            return path
    return None


def _posix_path(path: Path) -> str:
    text = str(path.resolve()).replace('\\', '/')
    if len(text) >= 2 and text[1] == ':':
        return '/' + text[0].lower() + text[2:]
    return text


class UpgradeMalformedHooksTest(unittest.TestCase):
    def setUp(self):
        self.bash = _find_bash()
        if not self.bash:
            self.skipTest('Git Bash / POSIX bash not available')

    def _run_check(self, settings_payload) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            (vault / '🔮 850-Companion').mkdir(parents=True)
            (vault / 'CLAUDE.md').write_text('# Test\n', encoding='utf-8')
            claude_dir = vault / '.claude'
            claude_dir.mkdir(parents=True)
            (claude_dir / 'settings.local.json').write_text(
                json.dumps(settings_payload), encoding='utf-8'
            )
            home = Path(tmp) / 'home'
            home.mkdir()
            shim_dir = Path(tmp) / 'bin'
            shim_dir.mkdir()
            shim = shim_dir / 'python3'
            shim.write_text(f'#!/usr/bin/env bash\nexec "{_posix_path(Path(sys.executable))}" "$@"\n', encoding='utf-8')
            shim.chmod(0o755)
            env = dict(os.environ)
            env['PATH'] = _posix_path(shim_dir) + ':' + env.get('PATH', '')
            env['HOME'] = _posix_path(home)
            env['USERPROFILE'] = str(home)
            env['APPDATA'] = str(home / 'AppData' / 'Roaming')
            return subprocess.run(
                [self.bash, _posix_path(UPGRADE), '--vault', _posix_path(vault), '--stage', 'check'],
                env=env,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=30,
            )

    def test_hooks_list_reports_corrupt_settings_local(self):
        proc = self._run_check({'hooks': []})
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, combined)
        self.assertIn('.claude/settings.local.json okunamıyor', combined)
        self.assertNotIn('beklenen sayıyı vermedi', combined)

    def test_hooks_matcher_string_reports_corrupt_settings_local(self):
        proc = self._run_check({'hooks': {'SessionStart': 'not-a-list'}})
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, combined)
        self.assertIn('.claude/settings.local.json okunamıyor', combined)
        self.assertNotIn('beklenen sayıyı vermedi', combined)

    def test_hooks_command_non_string_reports_corrupt_settings_local(self):
        proc = self._run_check({'hooks': {'SessionStart': [{'hooks': [{'command': 123}]}]}})
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, combined)
        self.assertIn('.claude/settings.local.json okunamıyor', combined)
        self.assertNotIn('beklenen sayıyı vermedi', combined)

    def test_hooks_valid_v1_entry_still_passes_check(self):
        proc = self._run_check({
            'hooks': {
                'SessionStart': [{'hooks': [{'command': 'bash session-start.sh'}]}]
            }
        })
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, combined)
        self.assertIn('1 adet v1 beyin kancası', combined)


if __name__ == '__main__':
    unittest.main()
