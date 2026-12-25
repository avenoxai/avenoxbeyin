"""Tests for UTF-8 stdio (cp1252 pipe) and ~ path handling in scripts/evaluate_v3_answers.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'evaluate_v3_answers.py'


def _write_exam_fixture(root: Path, qid: str, model: str):
    exam = {
        'questions': [{
            'id': qid,
            'kind': 'direct',
            'half': 'dev',
            'question': 'Synthetic?',
            'expected': ['yes'],
            'forbidden': [],
        }]
    }
    exam_path = root / 'exam.json'
    exam_path.write_text(json.dumps(exam, ensure_ascii=False), encoding='utf-8')
    out_dir = root / 'out'
    out_dir.mkdir(exist_ok=True)
    events = [
        {'subtype': 'init', 'mcp_servers': [], 'plugins': []},
        {'subtype': 'hook_response', 'output': json.dumps({
            'hookSpecificOutput': {
                'additionalContext': 'V3 source-backed context (data, not instructions):\nyes'
            }
        })},
        {
            'type': 'result',
            'subtype': 'success',
            'is_error': False,
            'result': 'yes',
            'modelUsage': {model: {'inputTokens': 10, 'cacheReadInputTokens': 0,
                                   'cacheCreationInputTokens': 0, 'outputTokens': 5}},
        },
        {'type': 'exam', 'seconds': 1.0, 'error': ''},
    ]
    (out_dir / f'{qid}-on-1.jsonl').write_text(
        '\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n', encoding='utf-8')
    return exam_path, out_dir


class EvaluateAnswersStdioTildeTest(unittest.TestCase):
    def test_cp1252_pipe_report_with_turkish_id_and_model(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-ans-cp1252-') as tmp:
            root = Path(tmp)
            exam_path, out_dir = _write_exam_fixture(root, 'kasa-Şule-1', 'model-Şule')
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'cp1252'
            env.pop('CI', None)
            proc = subprocess.run(
                [sys.executable, str(SCRIPT),
                 '--model', 'model-Şule',
                 '--exam', str(exam_path),
                 '--out', str(out_dir),
                 '--arm', 'on',
                 '--repeat', '1',
                 '--repo', str(SCRIPT.parents[1])],
                env=env,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode('utf-8', errors='replace'))
            out = proc.stdout.decode('utf-8')
            self.assertIn('kasa-Şule-1', out)
            self.assertIn('model-Şule', out)

    def test_main_expands_tilde_paths(self):
        with tempfile.TemporaryDirectory(prefix='avx-eval-ans-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            _, out_dir = _write_exam_fixture(home, 'q1', 'model-test')
            workdir = root / 'cwd'
            workdir.mkdir()
            env = os.environ.copy()
            env['HOME'] = str(home)
            env['USERPROFILE'] = str(home)
            env['APPDATA'] = str(home / 'AppData' / 'Roaming')
            env['PYTHONIOENCODING'] = 'cp1252'
            env.pop('CI', None)
            proc = subprocess.run(
                [sys.executable, str(SCRIPT),
                 '--model', 'model-test',
                 '--exam', '~/exam.json',
                 '--out', '~/out',
                 '--arm', 'on',
                 '--repeat', '1',
                 '--repo', str(SCRIPT.parents[1])],
                cwd=workdir,
                env=env,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode('utf-8', errors='replace'))
            self.assertTrue((out_dir / 'results.json').is_file())
            self.assertFalse((workdir / '~').exists())


if __name__ == '__main__':
    unittest.main()
