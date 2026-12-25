"""Tests for ~ (expanduser) path handling in scripts/triage_round.py."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'triage_round.py'


def _load_module():
    spec = importlib.util.spec_from_file_location('triage_round', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _isolated_env(home: Path) -> dict:
    env = os.environ.copy()
    env['HOME'] = str(home)
    env['USERPROFILE'] = str(home)
    env['APPDATA'] = str(home / 'AppData' / 'Roaming')
    env['PYTHONIOENCODING'] = ''
    return env


class TriageRoundTildeTest(unittest.TestCase):
    def test_from_json_and_save_input_expand_tilde(self):
        with tempfile.TemporaryDirectory(prefix='avx-triage-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            (home / 'pulls.json').write_text(json.dumps({
                'repo': 'example/synthetic',
                'pulls': [{
                    'number': 1,
                    'title': 'docs: kasa-Şule note update',
                    'headRefName': 'docs/sample',
                    'files': [{'filename': 'README.md', 'additions': 2, 'deletions': 1}],
                }],
            }, ensure_ascii=False), encoding='utf-8')
            workdir = root / 'cwd'
            workdir.mkdir()
            proc = subprocess.run(
                [sys.executable, str(SCRIPT),
                 '--from-json', '~/pulls.json',
                 '--save-input', '~/saved.json',
                 '--format', 'json'],
                cwd=workdir,
                env=_isolated_env(home),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report['repo'], 'example/synthetic')
            self.assertTrue((home / 'saved.json').is_file())
            self.assertFalse((workdir / '~').exists())

    def test_load_and_save_input_direct_expand_tilde(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory(prefix='avx-triage-direct-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            old_home, old_up = os.environ.get('HOME'), os.environ.get('USERPROFILE')
            os.environ['HOME'] = str(home)
            os.environ['USERPROFILE'] = str(home)
            try:
                mod.save_input('~/out.json', 'example/repo', [])
                self.assertTrue((home / 'out.json').is_file())
                repo, pulls = mod.load_input('~/out.json')
                self.assertEqual((repo, pulls), ('example/repo', []))
            finally:
                for key, val in (('HOME', old_home), ('USERPROFILE', old_up)):
                    if val is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = val


if __name__ == '__main__':
    unittest.main()
