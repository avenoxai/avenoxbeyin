"""What an agent reads from a command carries Turkish letters, not six characters for each of them."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import ScratchDirectory, inherited_env, isolated_env

TEXT = '# Şişe\n\nSırlı çömlek şişesi “ağır” 🏺, gizli yön: \u202eters\u202c ve \x7f.\n'
COMMANDS = (('note-read', 'notlar/şişe.md'), ('context', 'çömlek şişesi', '--no-sync'),
            ('context', 'çömlek şişesi', '--no-sync', '--list'), ('context', 'çömlek şişesi', '--no-sync', '--compact-json'))


class ReadableOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-readable-output-')
        cls.addClassCleanup(tmp.cleanup)
        cls.vault = Path(tmp.name) / 'vault'
        note = cls.vault / 'notlar/şişe.md'
        note.parent.mkdir(parents=True)
        note.write_bytes(TEXT.encode())
        cls.env = inherited_env(**isolated_env(Path(tmp.name) / 'home'), BEYIN_UPDATES_OFF='1')
        cls.run_cli('sync')

    @classmethod
    def run_cli(cls, *args, encoding='utf-8'):
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(cls.vault), *args],
                              capture_output=True, env=dict(cls.env, PYTHONIOENCODING=encoding))
        if done.returncode:
            raise AssertionError(done.stderr.decode('utf-8', 'replace'))
        return done.stdout

    def test_turkish_letters_are_written_as_they_are(self):
        for command in COMMANDS:
            with self.subTest(command):
                shown = self.run_cli(*command).decode('utf-8')
                self.assertIn('Sırlı çömlek şişesi “ağır” 🏺', shown.replace('\\"', '"'))
                self.assertIn('notlar/şişe.md', shown)

    def test_what_a_terminal_hides_or_acts_on_stays_escaped(self):
        for command in COMMANDS:
            with self.subTest(command):
                shown = self.run_cli(*command).decode('utf-8')
                self.assertIn('\\u202eters\\u202c', shown)
                self.assertIn('\\u007f', shown)
                self.assertFalse({'\u202e', '\u202c', '\x7f', '\r'} & set(shown.replace('\r\n', '\n')))

    def test_a_pipe_in_another_encoding_still_gets_ascii_with_the_same_content(self):
        for command in COMMANDS[:3]:
            with self.subTest(command):
                plain = self.run_cli(*command, encoding='cp1254')
                self.assertTrue(plain.isascii())
                self.assertEqual(json.loads(plain), json.loads(self.run_cli(*command)))
        self.assertEqual(json.loads(self.run_cli(*COMMANDS[0]))['content'], TEXT)


if __name__ == '__main__':
    unittest.main()
