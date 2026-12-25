"""Regression tests for safe vault runtime imports in scripts/restore_v3_compact_backup.py."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'restore_v3_compact_backup.py'
TEMPLATE_SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'


def _make_env(base: Path) -> dict:
    home = base / 'home'
    appdata = base / 'appdata'
    home.mkdir(parents=True, exist_ok=True)
    appdata.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env['HOME'] = str(home)
    env['USERPROFILE'] = str(home)
    env['APPDATA'] = str(appdata)
    env['LOCALAPPDATA'] = str(appdata)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def _make_junction(link: Path, target: Path) -> bool:
    if os.name == 'nt':
        res = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        return res.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


class RestoreBackupImportGuardTest(unittest.TestCase):
    def _run_cli(self, vault: Path, base: Path):
        return subprocess.run(
            [sys.executable, str(SCRIPT), '--vault', str(vault), '--name', 'Threads.md'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=_make_env(base),
            timeout=30,
        )

    def test_junction_scripts_dir_does_not_execute_outside_code(self):
        with tempfile.TemporaryDirectory(prefix='avx-restore-junction-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            (vault / '.claude').mkdir(parents=True)
            outside = base / 'outside_scripts'
            outside.mkdir()
            marker = base / 'pwned_junction.txt'
            (outside / 'beyin_v3_compact.py').write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("executed", encoding="utf-8")\n'
                'def _archive_history(*a, **kw):\n    return None, {}\n',
                encoding='utf-8',
            )
            (outside / 'beyin_v3_companion.py').write_text(
                'def directory(vault):\n    return vault\n',
                encoding='utf-8',
            )
            if not _make_junction(vault / '.claude' / 'scripts', outside):
                self.skipTest('cannot create junction or symlink in this environment')
            res = self._run_cli(vault, base)
            self.assertFalse(marker.exists(), 'external module behind junction was executed')
            self.assertNotEqual(res.returncode, 0)

    def test_stray_stdlib_shadow_module_is_not_executed(self):
        with tempfile.TemporaryDirectory(prefix='avx-restore-shadow-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            scripts = vault / '.claude' / 'scripts'
            scripts.mkdir(parents=True)
            guard_src = TEMPLATE_SCRIPTS / 'beyin_v3_import_guard.py'
            (scripts / 'beyin_v3_import_guard.py').write_bytes(guard_src.read_bytes())
            marker = base / 'pwned_shadow.txt'
            (scripts / 'hmac.py').write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("shadowed", encoding="utf-8")\n',
                encoding='utf-8',
            )
            (scripts / 'beyin_v3_compact.py').write_text(
                'import hmac\ndef _archive_history(*a, **kw):\n    return None, {}\n',
                encoding='utf-8',
            )
            (scripts / 'beyin_v3_companion.py').write_text(
                'def directory(vault):\n    return vault\n',
                encoding='utf-8',
            )
            res = self._run_cli(vault, base)
            self.assertFalse(marker.exists(), 'stray hmac.py inside vault/.claude/scripts was executed')
            self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_hardlinked_runtime_module_is_refused(self):
        with tempfile.TemporaryDirectory(prefix='avx-restore-hardlink-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            scripts = vault / '.claude' / 'scripts'
            scripts.mkdir(parents=True)
            guard_src = TEMPLATE_SCRIPTS / 'beyin_v3_import_guard.py'
            (scripts / 'beyin_v3_import_guard.py').write_bytes(guard_src.read_bytes())
            outside = base / 'outside_compact.py'
            marker = base / 'pwned_hardlink.txt'
            outside.write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("hardlinked", encoding="utf-8")\n'
                'def _archive_history(*a, **kw):\n    return None, {}\n',
                encoding='utf-8',
            )
            try:
                os.link(outside, scripts / 'beyin_v3_compact.py')
            except OSError:
                self.skipTest('hardlinks not supported in this environment')
            (scripts / 'beyin_v3_companion.py').write_text(
                'def directory(vault):\n    return vault\n',
                encoding='utf-8',
            )
            res = self._run_cli(vault, base)
            self.assertFalse(marker.exists(), 'hardlinked beyin_v3_compact.py was executed')
            self.assertNotEqual(res.returncode, 0)

    def test_missing_import_guard_refuses_to_import_vault_scripts(self):
        with tempfile.TemporaryDirectory(prefix='avx-restore-noguard-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            scripts = vault / '.claude' / 'scripts'
            scripts.mkdir(parents=True)
            marker = base / 'pwned_noguard.txt'
            (scripts / 'hmac.py').write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("shadowed", encoding="utf-8")\n',
                encoding='utf-8',
            )
            (scripts / 'beyin_v3_compact.py').write_text(
                'import hmac\ndef _archive_history(*a, **kw):\n    return None, {}\n',
                encoding='utf-8',
            )
            (scripts / 'beyin_v3_companion.py').write_text(
                'def directory(vault):\n    return vault\n',
                encoding='utf-8',
            )
            res = self._run_cli(vault, base)
            self.assertFalse(marker.exists(), 'vault scripts ran without import guard')
            self.assertNotEqual(res.returncode, 0)


if __name__ == '__main__':
    unittest.main()
