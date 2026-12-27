"""The always loaded AGENTS.md block sends vault searches to `beyin.py context`, which leaves private notes out.

The rule stood only in the beyin skill, which is not open in an ordinary chat: the agent searched the
folders with grep and read lines of private notes that nobody had asked for.
"""
import re
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import install, isolated_env, run_python

BLOCK = re.compile(r'(?ms)^<!-- beyin-v3:start -->.*?^<!-- beyin-v3:end -->')


class AgentsPrivateSearchRuleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-private-search-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')

    def block(self):
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return BLOCK.findall((self.vault / 'AGENTS.md').read_text(encoding='utf-8'))[0]

    def test_the_block_names_the_search_and_the_search_leaves_private_notes_out(self):
        notes = self.vault / 'notes'
        notes.mkdir()
        (notes / 'fatura.md').write_text('Zirkon faturası 120 lira.\n', encoding='utf-8')
        (self.vault / 'Özel').mkdir()
        (self.vault / 'Özel' / 'd.md').write_text('Zirkon faturası KAPALI_d\n', encoding='utf-8')
        for name, front in (('a', 'visibility: private'), ('b', 'gizli: true'), ('c', 'tags: [gizli]')):
            (notes / f'{name}.md').write_text(f'---\n{front}\n---\nZirkon faturası KAPALI_{name}\n', encoding='utf-8')
        block = self.block()
        # Only the question decides: the person can still ask what their own private note holds.
        self.assertIn('If the question is about what a private note holds, find it by file name and open it; '
                      'otherwise leave it alone.', block)
        command = re.search(r'search with two wordings at once: `python3 (beyin\.py) (context) "[^"]+" (--also) "[^"]+" (--compact-json)` \(`(--list)`', block)
        self.assertTrue(command, 'the block does not name the vault search')
        for extra in ([], [command[5]]):
            found = run_python(self.vault / command[1], [command[2], 'turmalin senedi', command[3], 'zirkon faturası', command[4], *extra],
                               self.vault, self.env)
            self.assertEqual(found.returncode, 0, found.stderr)
            shown = found.stdout.decode('utf-8')
            self.assertIn('notes/fatura.md', shown)
            for name in 'abcd':
                self.assertNotIn(f'KAPALI_{name}', shown)
                self.assertNotIn(f'/{name}.md', shown)


if __name__ == '__main__':
    unittest.main()
