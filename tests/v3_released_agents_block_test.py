"""The Beyin block another machine's release wrote may be replaced; a user's edit in it may not (#1215)."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest

from v3_package_helpers import build_package, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
# The default block exactly as 3.20.0 installed it: what a shared vault brings from the other machine.
SYNCED = (ROOT / 'tests/fixtures/v3/agents-block-3.20.0.md').read_bytes().replace(b'\r\n', b'\n').rstrip(b'\n')
BLOCK = re.compile(rb'(?ms)^<!-- beyin-v3:start -->.*?^<!-- beyin-v3:end -->')
ABOVE, BELOW = '# Kendi kurallar\u0131m\n\n'.encode(), '\n\n\u0130mza: Defne\n'.encode()


class ReleasedAgentsBlockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-released-block-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        self.assertEqual(self.install().returncode, 0)
        self.router = self.vault / 'AGENTS.md'
        self.current = BLOCK.findall(self.router.read_bytes().replace(b'\r\n', b'\n'))[0]

    def install(self):
        return install(self.vault, self.state, self.env)

    def test_the_shipped_block_is_listed_for_the_next_release(self):
        self.assertNotEqual(self.current, SYNCED)
        listed = (ROOT / 'scripts/install_v3.py').read_text(encoding='utf-8')
        value = hashlib.sha256(self.current).hexdigest()
        self.assertIn('"' + value + '"', listed, 'the AGENTS.md block changed: append this digest to RELEASED_AGENTS_BLOCKS')

    def test_a_block_synced_from_another_release_is_replaced_and_rolled_back(self):
        for ending in (b'\n', b'\r\n'):
            with self.subTest(ending=ending):
                synced = (ABOVE + SYNCED + BELOW).replace(b'\n', ending)
                self.router.write_bytes(synced)
                package = build_package(self.root / 'update.zip', '9.9.9', self.env)
                updated = run_python(self.vault / 'beyin.py', ['--json', 'update', '--package', package], self.vault, self.env)
                self.assertEqual(updated.returncode, 0, updated.stderr)
                self.assertEqual(self.router.read_bytes().replace(b'\r\n', b'\n'), ABOVE + self.current + BELOW)
                back = run_python(self.vault / 'beyin.py', ['--json', 'rollback'], self.vault, self.env)
                self.assertEqual(back.returncode, 0, back.stderr)
                self.assertEqual(self.router.read_bytes(), synced)

    def test_claude_md_with_its_own_synced_block(self):
        claude = self.vault / 'CLAUDE.md'
        claude.write_bytes(ABOVE + SYNCED + BELOW)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(claude.read_bytes().replace(b'\r\n', b'\n'), ABOVE + self.current + BELOW)

    def test_an_edit_inside_the_synced_block_still_stops_the_install(self):
        edited = SYNCED.replace(b'## V3 companion', b'## Benim companion')
        self.assertNotEqual(edited, SYNCED)
        for name, body in (('edited', edited), ('added line', SYNCED.replace(b'\n', b'\nEk kural.\n', 1)),
                           ('two blocks', SYNCED + b'\n\n' + SYNCED), ('trailing space', SYNCED.replace(b'\n', b' \n', 1))):
            with self.subTest(case=name):
                self.router.write_bytes(ABOVE + body + BELOW)
                before = snapshot(self.vault), snapshot(self.state)
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'managed file changed AGENTS.md (content differs)', result.stderr + result.stdout)
                self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_doctor_still_names_a_block_this_machine_did_not_install(self):
        self.router.write_bytes(ABOVE + SYNCED + BELOW)
        result = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)['katman']['degisen_yonetilen']
        self.assertEqual([row['path'] for row in rows], ['AGENTS.md'])


if __name__ == '__main__':
    unittest.main()
