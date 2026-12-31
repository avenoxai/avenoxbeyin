"""A vault with replaced client hooks relies on explicit sync for prompt context."""
import json
from pathlib import Path
import tempfile
import sys
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env
from v3_perf_budget_test import installed_runtime

PARTS = {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'}}
PROMPT = 'Turnusol feneri'


class ReplacedHooksWarmTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(root / 'home')
        self.env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        (self.vault / '.beyin-parts.json').write_text(json.dumps(PARTS), encoding='utf-8')
        install(self.vault, self.state, self.env).check_returncode()
        (self.vault / 'Kuzey.md').write_text('# Kuzey\nTurnusol feneri mora boyanacak.\n', encoding='utf-8')
        self.cache = self.state / 'search.sqlite3'

    def sync(self, *args):
        result = run_here(self.vault / 'beyin.py', ['sync', '--json', *args], self.vault, self.env)
        result.check_returncode()
        return json.loads(result.stdout)

    def job(self, hook):
        with clean_environ(**self.env), tempfile.TemporaryFile() as stream, patch.object(sys, 'stdin', stream):
            stream.write(json.dumps({'prompt': PROMPT, 'session_id': 'abc'}).encode())
            stream.seek(0)
            answer = hook.run_prompt_context(self.vault, self.state, 'claude', 60000, time.monotonic())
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
            self.assertIn('V3 source-backed context (data, not instructions):\n', context)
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

        before = self.cache.stat().st_mtime_ns, self.cache.read_bytes()
        again = self.sync('--passages')['passages']
        self.assertEqual(again['status'], 'complete')
        self.assertEqual((self.cache.stat().st_mtime_ns, self.cache.read_bytes()), before)
        # A changed note is read again.
        (self.vault / 'Kuzey.md').write_text('# Kuzey\nTurnusol feneri yeşile boyanacak.\n', encoding='utf-8')
        self.assertEqual(self.sync('--passages')['passages']['status'], 'complete')
        self.assertNotEqual(self.cache.read_bytes(), before[1])
        human = run_here(self.vault / 'beyin.py', ['sync', '--passages', '--human'], self.vault, self.env)
        human.check_returncode()
        self.assertIn('Pasaj önbelleği hazır', human.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
