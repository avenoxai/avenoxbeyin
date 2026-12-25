"""Regression test: install_v3.py --reconcile-hooks stdout under cp1252 pipe."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallReconcileUtf8Test(unittest.TestCase):
    def test_reconcile_hooks_survives_cp1252_pipe_with_turkish_vault_path(self):
        with tempfile.TemporaryDirectory(prefix='beyin-reconcile-utf8-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            vault = root / 'kasa-\u015eule'
            state = root / 'state-\u015eule'
            pinned = root / 'ozel-state-\u015eule'
            home.mkdir()
            vault.mkdir()
            pinned.mkdir()
            env = dict(os.environ)
            env.update({
                'HOME': str(home),
                'USERPROFILE': str(home),
                'APPDATA': str(home / 'AppData' / 'Roaming'),
                'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
                'PYTHONUTF8': '0',
                'PYTHONIOENCODING': 'cp1252',
            })
            install = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'scripts/install_v3.py'),
                 '--vault', str(vault), '--state', str(state)],
                cwd=str(root), env=env, capture_output=True, timeout=300,
            )
            self.assertEqual(install.returncode, 0, install.stderr.decode('utf-8', errors='replace'))
            runtime = vault / '.beyin-runtime.json'
            data = json.loads(runtime.read_text(encoding='utf-8-sig'))
            data['state'] = str(pinned)
            runtime.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            reconcile = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'scripts/install_v3.py'),
                 '--vault', str(vault), '--state', str(state), '--reconcile-hooks'],
                cwd=str(root), env=env, capture_output=True, timeout=300,
            )
            self.assertEqual(reconcile.returncode, 0, reconcile.stderr.decode('utf-8', errors='replace'))
            payload = json.loads(reconcile.stdout.decode('utf-8'))
            self.assertIn('status', payload)
            self.assertIn('\u015eule', json.dumps(payload, ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
