"""The installed search instruction must lead to a query that leaves private notes out."""
import re
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import isolated_env
from v3_in_process import install_here, run_here

BLOCK = re.compile(r'(?ms)^<!-- beyin-v3:start -->.*?^<!-- beyin-v3:end -->')


class AgentsPrivateSearchRuleTest(unittest.TestCase):
    def test_the_block_names_the_search_and_the_search_leaves_private_notes_out(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')

        notes = self.vault / 'notes'
        notes.mkdir()
        (notes / 'fatura.md').write_text('Zirkon faturası 120 lira.\n', encoding='utf-8')
        (self.vault / 'Özel').mkdir()
        (self.vault / 'Özel' / 'd.md').write_text('Zirkon faturası KAPALI_d\n', encoding='utf-8')
        for name, front in (('a', 'visibility: private'), ('b', 'gizli: true'), ('c', 'tags: [gizli]')):
            (notes / f'{name}.md').write_text(f'---\n{front}\n---\nZirkon faturası KAPALI_{name}\n', encoding='utf-8')
        done = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        block = BLOCK.findall((self.vault / 'AGENTS.md').read_text(encoding='utf-8'))[0]
        self.assertIn('private note', block)
        self.assertIn('otherwise leave it alone', block)
        command = re.search(r'user.s words and a short note-like phrase: `python3 (beyin\.py) (context) "[^"]+" (--also) "[^"]+" (--compact-json)` \(`(--list)`', block)
        self.assertTrue(command, 'the block does not name the vault search')
        for extra in ([], [command[5]]):
            found = run_here(self.vault / command[1], [command[2], 'turmalin senedi', command[3], 'zirkon faturası', command[4], *extra],
                             self.vault, self.env)
            self.assertEqual(found.returncode, 0, found.stderr)
            shown = found.stdout.decode('utf-8')
            self.assertIn('notes/fatura.md', shown)
            for name in 'abcd':
                self.assertNotIn(f'KAPALI_{name}', shown)
                self.assertNotIn(f'/{name}.md', shown)

        # Asked "where were we", agents read only the recap and missed a late payment in the user's own notes.
        self.assertRegex(block, r"recap --days 7 --human`.*It knows only Beyin's records: before you say where things stand .*also search `")
        # Claude Code stops a shell command that carries JSON and asks for approval; every write session lost a call to it.
        self.assertIn('write the JSON with your file tool, not the shell', block)
        skill = (self.vault / '.agents/skills/beyin/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('JSON isteğini kabukla değil dosya yazma aracınla', skill)


if __name__ == '__main__':
    unittest.main()
