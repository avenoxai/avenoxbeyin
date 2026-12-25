"""Tests for ~ (expanduser) path handling in scripts/measure_codex_context.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'measure_codex_context.py'


def _isolated_env(home: Path) -> dict:
    env = os.environ.copy()
    env['HOME'] = str(home)
    env['USERPROFILE'] = str(home)
    env['APPDATA'] = str(home / 'AppData' / 'Roaming')
    return env


def _write_trace(path: Path, inp: int, out: int):
    events = [
        {'type': 'thread.started'},
        {'type': 'turn.started'},
        {'type': 'turn.completed', 'usage': {
            'input_tokens': inp, 'cached_input_tokens': 0, 'output_tokens': out}},
    ]
    path.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')


class MeasureCodexContextTildeTest(unittest.TestCase):
    def test_cli_expands_tilde_for_traces_hooks_and_vault(self):
        with tempfile.TemporaryDirectory(prefix='avx-codex-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            vault = home / 'kasa-Şule'
            vault.mkdir(parents=True)
            (vault / 'AGENTS.md').write_bytes(b'synthetic agents\n')
            _write_trace(home / 'base.jsonl', 100, 10)
            _write_trace(home / 'en.jsonl', 80, 12)
            hook = {'hookSpecificOutput': {'additionalContext': 'merhaba'}}
            (home / 'base-hook.json').write_text(json.dumps(hook), encoding='utf-8')
            (home / 'en-hook.json').write_text(json.dumps({}), encoding='utf-8')
            workdir = root / 'cwd'
            workdir.mkdir()
            proc = subprocess.run(
                [sys.executable, str(SCRIPT),
                 '~/base.jsonl', '~/en.jsonl',
                 '--baseline-hook', '~/base-hook.json',
                 '--enabled-hook', '~/en-hook.json',
                 '--vault', '~/kasa-Şule'],
                cwd=workdir,
                env=_isolated_env(home),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report['baseline']['session_start_context_bytes'], len(b'merhaba'))
            self.assertEqual(report['enabled']['session_start_context_bytes'], 0)
            self.assertEqual(report['enabled_minus_baseline']['input_tokens'], -20)
            self.assertEqual(report['static_file_bytes']['AGENTS.md'], len(b'synthetic agents\n'))


if __name__ == '__main__':
    unittest.main()
