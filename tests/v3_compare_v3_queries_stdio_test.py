import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'compare_v3_queries.py'


def _write_fixture(path: Path, data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    path.with_suffix('.sha256').write_text(f'{digest}\n', encoding='utf-8')
    return digest


class CompareQueriesStdioTest(unittest.TestCase):
    def _run_case(self, use_tilde: bool, env_extra: dict | None = None):
        with tempfile.TemporaryDirectory(prefix='avx-compare-queries-') as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            fixture_path = home / 'fixture.json'
            variants_path = home / 'variants.json'
            fixture = {
                'records': [
                    {
                        'id': 'n1',
                        'source': 'notlar/kasa-Şule-özet.md',
                        'title': 'Kasa Şule özeti',
                        'text': 'Ödeme planı ve iş akışı notları güncellendi.',
                    }
                ],
                'cases': [
                    {
                        'id': 'sorgu-1',
                        'query': 'ödeme planı şule',
                        'target_id': 'n1',
                        'category': 'türkçe',
                    }
                ],
            }
            variants = {
                'variants': [
                    {
                        'id': 'sorgu-1',
                        'query': 'kasa şule ödeme iş akışı',
                    }
                ]
            }
            _write_fixture(fixture_path, fixture)
            variants_path.write_text(json.dumps(variants, ensure_ascii=False), encoding='utf-8')

            arg_fixture = '~/fixture.json' if use_tilde else str(fixture_path)
            arg_variants = '~/variants.json' if use_tilde else str(variants_path)

            env = dict(os.environ)
            env['HOME'] = str(home)
            env['USERPROFILE'] = str(home)
            env['APPDATA'] = str(home / 'AppData' / 'Roaming')
            if env_extra:
                env.update(env_extra)

            proc = subprocess.run(
                [sys.executable, '-B', str(SCRIPT), '--fixture', arg_fixture, '--variants', arg_variants, '--modes', 'non_strict'],
                cwd=str(home),
                capture_output=True,
                env=env,
                timeout=30,
            )
            return proc

    def test_cp1252_stdout_outputs_utf8_turkish(self):
        proc = self._run_case(use_tilde=False, env_extra={'PYTHONIOENCODING': 'cp1252'})
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(proc.stdout.decode('utf-8'))
        self.assertEqual(payload['cases'], 1)
        self.assertIn('non_strict', payload['modes'])

    def test_tilde_paths_expand_for_fixture_and_variants(self):
        proc = self._run_case(use_tilde=True, env_extra={'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(proc.stdout.decode('utf-8'))
        self.assertEqual(payload['cases'], 1)


if __name__ == '__main__':
    unittest.main()
