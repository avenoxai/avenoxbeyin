import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'evaluate_v3_passages.py'


class EvaluatePassagesStdioTest(unittest.TestCase):
    def _run_cli(self, args, home: Path, encoding: str):
        env = dict(os.environ)
        env['HOME'] = str(home)
        env['USERPROFILE'] = str(home)
        env['APPDATA'] = str(home / 'AppData' / 'Roaming')
        env['PYTHONIOENCODING'] = encoding
        return subprocess.run(
            [sys.executable, '-B', str(SCRIPT), *args],
            capture_output=True,
            env=env,
            timeout=60,
        )

    def test_cp1252_stdout_with_turkish_exclude(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-passages-') as tmp:
            home = Path(tmp) / 'home'
            vault = home / 'vault'
            (vault / 'notes').mkdir(parents=True)
            note = vault / 'notes' / 'ornek.md'
            note.write_text('Kasa Şule için ödeme planı kuvars olarak belirlendi.\n', encoding='utf-8')
            questions = home / 'questions.json'
            questions.write_text(
                json.dumps(
                    {
                        'questions': [
                            {
                                'query': 'ödeme planı neydi',
                                'source': 'notes/ornek.md',
                                'sentence': 'Kasa Şule için ödeme planı kuvars olarak belirlendi.',
                            }
                        ],
                        'controls': {'everyday': ['merhaba nasılsın']},
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            proc = self._run_cli(
                ['--vault', str(vault), '--questions', str(questions), '--exclude', 'arşiv', '--budgets', '2000'],
                home=home,
                encoding='cp1252',
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
            report = json.loads(proc.stdout.decode('utf-8'))
            self.assertIn('arşiv', report['exclude'])

    def test_tilde_vault_and_questions_expand(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-passages-tilde-') as tmp:
            home = Path(tmp) / 'home'
            vault = home / 'vault'
            (vault / 'notes').mkdir(parents=True)
            (vault / 'notes' / 'ornek.md').write_text(
                'Kasa Şule için ödeme planı kuvars olarak belirlendi.\n', encoding='utf-8'
            )
            (home / 'questions.json').write_text(
                json.dumps(
                    {
                        'questions': [
                            {
                                'query': 'ödeme planı neydi',
                                'source': 'notes/ornek.md',
                                'sentence': 'Kasa Şule için ödeme planı kuvars olarak belirlendi.',
                            }
                        ],
                        'controls': {'everyday': ['merhaba nasılsın']},
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            proc = self._run_cli(
                ['--vault', '~/vault', '--questions', '~/questions.json', '--budgets', '2000'],
                home=home,
                encoding='utf-8',
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
            report = json.loads(proc.stdout.decode('utf-8'))
            self.assertEqual(report['questions'], 1)
            self.assertEqual(report['records'], 1)


if __name__ == '__main__':
    unittest.main()
