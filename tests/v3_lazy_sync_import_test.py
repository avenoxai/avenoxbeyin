"""#233. A fresh command or hook should load the sync engine only when needed."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from v3_in_process import fresh_runtime
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env

SCRIPTS = ROOT / 'template/.claude/scripts'


class LazySyncImportTest(unittest.TestCase):
    def test_commands_and_hooks(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault, state, env = root / 'vault', root / 'state', isolated_env(root / 'home')
        args = ['--vault', str(vault), '--state', str(state)]
        vault.mkdir()
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        (vault / 'notes').mkdir()
        (vault / 'notes/lazy.md').write_text(
            '---\nid: lazy-note\nkind: fact\n---\nQuartzlazyanchor karari kesinlesti.\n', encoding='utf-8')
        (vault / 'notes/review.md').write_text(
            '---\nid: lazy-review\nkind: idea\nreview_at: 2020-01-02\n---\nRevisit the idea.\n', encoding='utf-8')

        def command(*argv, sync=False):
            with fresh_runtime(ROOT, env, ROOT / 'scripts'):
                main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
                result, code = main([*args, *argv], return_result=True)
                self.assertEqual(code, 0, result)
                if sync is not None:
                    self.assertEqual('beyin_v3_sync' in sys.modules, sync, argv)
                engines = [name for name, module in sys.modules.items()
                           if getattr(module, '__file__', None) == str(SCRIPTS / 'beyin_v3.py')]
                self.assertEqual(engines, ['beyin_v3'], argv)  # one copy, from the compiled cache
                return result

        def hook(event='UserPromptSubmit', **payload):
            stdin = json.dumps(dict(payload, session_id='lazy-sync', hook_event_name=event))
            with fresh_runtime(ROOT, env, SCRIPTS), patch.object(sys, 'stdin', io.StringIO(stdin)):
                import beyin_v3_hook
                beyin_v3_hook.HOOK_BUDGET = 60
                sys.argv = ['hook', *args, '--harness', 'claude']
                with redirect_stdout(io.StringIO()) as out:
                    beyin_v3_hook.main()
                self.assertNotIn('beyin_v3_sync', sys.modules)
                return out.getvalue()

        command('sync', sync=True)
        self.assertIn('context_mode', command('preferences')['preferences'])
        self.assertIn('synced', command('skill-sync'))
        command('companion-compact', '--dry-run')
        command('jev', 'status')
        limits = command('preferences', '--threads-chars', '7000', sync=None)['companion_limits']
        self.assertEqual(limits['Threads.md'], 7000)
        self.assertNotIn('error', command('doctor', sync=None)['task_completion'])
        prompt = 'quartzlazyanchor karari neydi'
        self.assertIn('lazy-note', hook(prompt=prompt))
        command('receipt', '--event-id', 'lazy-receipt', '--harness', 'claude', '--session', 'lazy-author',
                '--summary', 'Calibration was checked.', '--ref', 'notes/lazy.md', sync=None)
        receipt = hook(prompt=prompt)
        self.assertIn('Calibration was checked.', receipt)
        self.assertIn('Referenced writes at submission:', receipt)
        command('sync', sync=True)  # Drain the pending prompt events before the next session.
        self.assertIn('Due reviews: 1; oldest 2020-01-02.', hook('SessionStart', source='startup'))

    def test_sync_engine_loads_the_secret_scanner_only_to_scan(self):
        root = Path(self.enterContext(ScratchDirectory()))
        with fresh_runtime(ROOT, isolated_env(root / 'home'), SCRIPTS):
            import beyin_v3_sync
            self.assertNotIn('beyin_v3_secrets', sys.modules)
            text, count = beyin_v3_sync.redact_secrets('token: ' + 'ghp_' + 'A' * 36, root / 'state')
            self.assertIn('beyin_v3_secrets', sys.modules)
            self.assertEqual(count, 1)
            self.assertNotIn('A' * 36, text)


if __name__ == '__main__':
    unittest.main()
