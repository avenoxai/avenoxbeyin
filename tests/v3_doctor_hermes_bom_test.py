"""Regression test: BOM-prefixed hermes-local-context.json in doctor output."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DoctorHermesBomTest(unittest.TestCase):
    def test_doctor_reads_bom_prefixed_hermes_local_context(self):
        with tempfile.TemporaryDirectory(prefix='beyin-doctor-hermes-bom-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            vault = root / 'kasa-demo'
            state = root / 'state'
            home.mkdir()
            vault.mkdir()
            env = dict(os.environ)
            env.update({
                'HOME': str(home),
                'USERPROFILE': str(home),
                'APPDATA': str(home / 'AppData' / 'Roaming'),
                'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
                'PYTHONUTF8': '1',
            })
            install = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'scripts/install_v3.py'),
                 '--vault', str(vault), '--state', str(state)],
                cwd=str(root), env=env, capture_output=True, text=True, encoding='utf-8', timeout=300,
            )
            self.assertEqual(install.returncode, 0, install.stderr)
            module_digest = hashlib.sha256(
                (vault / '.claude/scripts/beyin_v3_hermes.py').read_bytes()
            ).hexdigest()
            payload = {'enabled': True, 'module_sha256': module_digest}
            (state / 'hermes-local-context.json').write_bytes(
                b'\xef\xbb\xbf' + json.dumps(payload).encode('utf-8')
            )
            doctor = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'scripts/beyin_v3.py'),
                 '--vault', str(vault), '--state', str(state), 'doctor'],
                cwd=str(root), env=env, capture_output=True, text=True, encoding='utf-8', timeout=300,
            )
            self.assertEqual(doctor.returncode, 0, doctor.stderr)
            report = json.loads(doctor.stdout)
            self.assertEqual(report.get('hermes_local_context'), {'enabled': True})
            self.assertIs(report.get('hermes_module_current'), True)


if __name__ == '__main__':
    unittest.main()
