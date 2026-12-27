"""A vault whose client hooks are replaced gets passage context from the standalone prompt job.

Nobody runs the lifecycle hook there, and the job itself never writes the state folder: the index
is as current as the dispatcher's documented upkeep step left it
(docs/v3/PARTS.md, "Dağıtıcıdan istem bağlamı alma").
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env
from v3_perf_budget_test import installed_runtime

PARTS = {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'}}
PROMPT = 'Turnusol feneri'


class ReplacedHooksWarmTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-hook-run-warm-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(root / 'home')
        self.env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        (self.vault / '.beyin-parts.json').write_text(json.dumps(PARTS), encoding='utf-8')
        result = install(self.vault, self.state, inherited_env(**self.env))
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        (self.vault / 'Kuzey.md').write_text('# Kuzey\nTurnusol feneri mora boyanacak.\n', encoding='utf-8')
        for number in range(12):
            (self.vault / f'Dolgu-{number}.md').write_text(f'# Dolgu {number}\nAyrı bir konu {number}.\n',
                                                         encoding='utf-8')
        self.cache = self.state / 'search.sqlite3'

    def sync(self, *args):
        result = subprocess.run([sys.executable, 'beyin.py', 'sync', '--json', *args], cwd=self.vault,
                                env=inherited_env(**self.env), capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        return json.loads(result.stdout)

    def job(self, hook):
        """One standalone prompt-context call, in process so the shrunken limits apply."""
        read, write = os.pipe()
        os.write(write, json.dumps({'prompt': PROMPT, 'session_id': 'abc'}).encode())
        os.close(write)
        with open(read, 'rb') as stdin, patch.object(sys, 'stdin', stdin):
            answer = hook.run_prompt_context(self.vault, self.state, 'claude', 60000, time.monotonic())
        self.assertEqual(answer['contract_version'], 1)
        self.assertIs(answer['timed_out'], False)
        return answer['context']

    def test_the_job_answers_from_the_index_a_sync_keeps(self):
        with installed_runtime(self.vault) as (_runtime, _sync, hook, _continuity, search):
            self.assertFalse(self.cache.exists())
            first = self.sync()
            self.assertEqual(first['status'], 'succeeded')
            self.assertNotIn('passages', first)
            before = self.cache.read_bytes()
            context = self.job(hook)
            self.assertIn('V3 source-backed context', context)
            self.assertIn('mora boyanacak', context)
            self.assertEqual(self.cache.read_bytes(), before)  # the job writes nothing
            # A large vault whose index is not complete: no answer from a part of it, until the documented step.
            with patch.object(search, 'FEW', -1), patch.object(search, 'PENDING', 0):
                search.forget_index(self.state)
                self.assertEqual(self.job(hook), '')
                self.assertFalse(self.cache.exists())
            warm = self.sync('--passages')
            self.assertEqual((warm['status'], warm['passages']['status']), ('succeeded', 'complete'))
            self.assertIn('mora boyanacak', self.job(hook))

    def test_warm_sync_on_unchanged_vault_leaves_the_cache_alone(self):
        self.assertEqual(self.sync('--passages')['passages']['status'], 'complete')
        before = self.cache.stat().st_mtime_ns, self.cache.read_bytes()
        again = self.sync('--passages')['passages']
        self.assertEqual(again['status'], 'complete')
        self.assertEqual((self.cache.stat().st_mtime_ns, self.cache.read_bytes()), before)
        # A changed note is read again.
        (self.vault / 'Kuzey.md').write_text('# Kuzey\nTurnusol feneri yeşile boyanacak.\n', encoding='utf-8')
        self.assertEqual(self.sync('--passages')['passages']['status'], 'complete')
        self.assertNotEqual(self.cache.read_bytes(), before[1])
        human = subprocess.run([sys.executable, 'beyin.py', 'sync', '--passages', '--human'], cwd=self.vault,
                               env=inherited_env(**self.env), capture_output=True, timeout=120)
        self.assertEqual(human.returncode, 0, human.stderr[-400:])
        self.assertIn('Pasaj önbelleği hazır', human.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
