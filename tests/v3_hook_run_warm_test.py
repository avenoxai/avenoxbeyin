"""A vault whose client hooks are replaced gets passage context from the standalone prompt job.

Nobody runs the lifecycle hook there, and the job itself never writes the state folder, so the
passage cache stays cold unless the dispatcher's documented upkeep step builds it
(docs/v3/PARTS.md, "Dağıtıcıdan istem bağlamı alma").
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, install, isolated_env
from v3_perf_budget_test import installed_runtime

PARTS = {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'}}
PROMPT = 'Turnusol feneri'
ROUNDS = 4


class ReplacedHooksWarmTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-hook-run-warm-')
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
        self.cache = self.state / 'passages.sqlite3'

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

    def test_cold_cache_job_answers_after_warm_sync(self):
        first = self.sync()
        self.assertEqual(first['status'], 'succeeded')
        self.assertNotIn('passages', first)
        # Plain sync stays as cheap as before: it does not build the passage cache.
        self.assertFalse(self.cache.exists())
        with installed_runtime(self.vault) as (runtime, _sync, hook, _continuity, passage):
            def too_slow(*_args, **_kwargs):
                raise runtime.ContextDeadlineExceeded

            # A large vault in small: one record of passage progress per call, and a note-level
            # fallback that does not fit the budget.
            with patch.object(passage, 'BUILD_SECONDS', -1.0), \
                    patch.object(runtime.MemoryStore, '_retrieve', too_slow):
                # Repeated jobs with plain sync never warm up: the job keeps its no-write contract.
                for _ in range(ROUNDS):
                    self.assertEqual(self.job(hook), '')
                    self.sync()
                self.assertFalse(self.cache.exists())
                # The documented upkeep step completes the cache; the next job answers from it.
                warm = self.sync('--passages')
                self.assertEqual(warm['status'], 'succeeded')
                self.assertEqual(warm['passages']['status'], 'complete')
                self.assertGreaterEqual(warm['passages']['records'], 13)
                self.assertTrue(self.cache.is_file())
                context = self.job(hook)
        self.assertIn('V3 source-backed context', context)
        self.assertIn('mora boyanacak', context)

    def test_warm_sync_on_unchanged_vault_leaves_the_cache_alone(self):
        self.assertEqual(self.sync('--passages')['passages']['status'], 'complete')
        before = self.cache.stat().st_mtime_ns, self.cache.read_bytes()
        again = self.sync('--passages')['passages']
        self.assertEqual(again['status'], 'complete')
        self.assertEqual((self.cache.stat().st_mtime_ns, self.cache.read_bytes()), before)
        # A changed note is re-tokenised and the cache saved again.
        (self.vault / 'Kuzey.md').write_text('# Kuzey\nTurnusol feneri yeşile boyanacak.\n', encoding='utf-8')
        self.assertEqual(self.sync('--passages')['passages']['status'], 'complete')
        self.assertNotEqual(self.cache.read_bytes(), before[1])
        human = subprocess.run([sys.executable, 'beyin.py', 'sync', '--passages', '--human'], cwd=self.vault,
                               env=inherited_env(**self.env), capture_output=True, timeout=120)
        self.assertEqual(human.returncode, 0, human.stderr[-400:])
        self.assertIn('Pasaj önbelleği hazır', human.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
