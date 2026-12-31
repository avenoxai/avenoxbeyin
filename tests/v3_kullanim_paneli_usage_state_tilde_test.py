"""Tilde paths in the usage database, vault discovery and context measurement."""
from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, isolated_env


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'extras/kullanim-paneli' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TildeTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.cwd / 'home'
        self.env = isolated_env(self.home)
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(chdir(self.cwd))

    def test_usage_database_is_at_home(self):
        usage = load('usage')
        self.assertEqual(usage.db_path('~/durum'), self.home / 'durum' / usage.DB_NAME)
        self.assertEqual(usage.prepare_state('~/durum'), self.home / 'durum')
        self.assertTrue((self.home / 'durum').is_dir())
        Path('empty').mkdir()
        self.assertEqual(usage.main(['~/cli', '--projects-dir', 'empty']), 0)
        self.assertTrue((self.home / 'cli' / usage.DB_NAME).is_file())
        self.assertFalse(Path('~').exists())

    def test_panel_finds_installed_cli_and_state(self):
        panel = load('panel')
        vault = self.home / 'kasa'
        script = vault / '.claude/scripts/beyin_v3_cli.py'
        script.parent.mkdir(parents=True)
        script.write_text("MARKER = 'synthetic'\n", encoding='utf-8')
        for path in ('~/kasa', Path('~/kasa')):
            self.assertEqual(panel.load_cli(path).MARKER, 'synthetic')
            self.assertEqual(panel.resolve_state(path, '~/durum'), (vault, self.home / 'durum'))

    def test_context_measurement_uses_traces_hooks_and_vault_at_home(self):
        vault = self.home / 'kasa-Şule'
        vault.mkdir()
        (vault / 'AGENTS.md').write_bytes(b'synthetic agents\n')
        for name, tokens, output, hook in (('base', 100, 10, {'hookSpecificOutput': {'additionalContext': 'merhaba'}}),
                                           ('en', 80, 12, {})):
            usage = dict(input_tokens=tokens, cached_input_tokens=0, output_tokens=output)
            events = [dict(type='thread.started'), dict(type='turn.started'), dict(type='turn.completed', usage=usage)]
            (self.home / (name + '.jsonl')).write_text(''.join(json.dumps(e) + '\n' for e in events), encoding='utf-8')
            (self.home / (name + '.json')).write_text(json.dumps(hook), encoding='utf-8')
        args = ['~/base.jsonl', '~/en.jsonl', '--baseline-hook', '~/base.json', '--enabled-hook', '~/en.json',
                '--vault', '~/kasa-Şule']
        proc = run_here(ROOT / 'scripts/measure_codex_context.py', args, self.cwd, self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report['baseline']['session_start_context_bytes'], len(b'merhaba'))
        self.assertEqual(report['enabled']['session_start_context_bytes'], 0)
        self.assertEqual(report['enabled_minus_baseline']['input_tokens'], -20)
        self.assertEqual(report['static_file_bytes']['AGENTS.md'], len(b'synthetic agents\n'))


if __name__ == '__main__':
    unittest.main()
