"""A topic's opening date is read even when the field name has a space before the colon."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_in_process import beyin_here, install_here
from v3_package_helpers import ScratchDirectory, isolated_env


class JourneyOpeningTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.threads = self.vault / '🔮 850-Companion/Threads.md'

    def output(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode('utf-8')

    def run_json(self, *args):
        return json.loads(self.output(*args))

    def test_a_space_before_the_colon_does_not_hide_the_opening_date(self):
        # The status and the closing fields accept a space before the colon; the opening date did not,
        # so the topic left the monthly opening count without a word.
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n'
            '### Konu\n**Opened:** 2026-03-03\n\n'
            '### Başka konu\n**Opened :** 2026-03-04\n\n'
            '## Closed Threads\n', encoding='utf-8')
        result = self.run_json('journey', '--details')
        self.assertEqual(result['opened_threads'], {'2026-03': 2})
        human = self.output('journey', '--details', '--human')
        self.assertIn('2026-03 · Açılış tarihi yazılı konular: 2', human)



if __name__ == '__main__':
    unittest.main()
