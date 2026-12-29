"""The human texts live beside the engine: only a person's command loads them, and none of them can fail a command (#3533)."""
import json
import subprocess
import sys

from v3_entry_test import InstalledCase
from v3_package_helpers import run_python

LOADED = ('import runpy, sys; sys.argv = sys.argv[1:]\n'
          'try: runpy.run_path(sys.argv[0], run_name="__main__")\n'
          'except SystemExit: pass\n'
          'print("beyin_v3_human" in sys.modules, file=sys.stderr)')


class HumanTextsTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.texts = self.vault / '.claude/scripts/beyin_v3_human.py'

    def run_beyin(self, *args):
        return run_python(self.vault / 'beyin.py', args, self.vault, self.env)

    def test_only_a_person_loads_them_and_an_update_command_never_does(self):
        for args, expected in ((['doctor', '--human'], 'True'), (['doctor', '--json'], 'False'),
                               (['context', 'kuantum'], 'False'), (['recover', '--human'], 'False'),
                               (['context', '--limit', 'x', '--human'], 'False')):
            with self.subTest(args):
                done = subprocess.run([sys.executable, '-c', LOADED, str(self.vault / 'beyin.py'), *args],
                                      capture_output=True, cwd=self.vault, env=self.env, timeout=120)
                self.assertEqual(done.stderr.decode().split()[-1], expected)

    def test_a_missing_damaged_or_other_release_prints_the_json(self):
        whole = self.texts.read_text(encoding='utf-8')
        cases = {'missing': None, 'empty': '', 'half': whole[:len(whole) // 2],
                 'cut before connect': whole[:whole.index('\n_FROM_ENTRY')], 'not text': '\0\0',
                 'asks for a name this beyin.py lacks': whole.replace("_FROM_ENTRY = (", "_FROM_ENTRY = ('later', "),
                 'does not know the result': whole.replace('def result_text(', 'def result_text(gone, ')}
        for name, text in cases.items():
            with self.subTest(name):
                self.texts.unlink(missing_ok=True)
                if text is not None:
                    self.texts.write_text(text, encoding='utf-8')
                done = self.run_beyin('preferences', '--human')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn('preferences', json.loads(done.stdout))
                done = self.run_beyin('recover', '--human')
                self.assertEqual((done.returncode, done.stdout.decode().split(':')[0]), (0, 'Beyin güncel'), done.stderr)

    def test_the_way_back_speaks_without_the_scripts_folder(self):
        self.texts.unlink()
        for command in ('update', 'recover', 'rollback'):
            with self.subTest(command):
                done = self.run_beyin(command, '--human', *(['--package', 'yok.zip'] if command == 'update' else []))
                self.assertNotIn('beyin_v3_human', (done.stdout + done.stderr).decode())
        self.assertFalse((self.vault / 'beyin.py').exists())  # the only release was rolled back

    def test_preferences_human_output_includes_client_context_notice(self):
        done_json = self.run_beyin('preferences', '--context-chars', '12000', '--json')
        self.assertEqual(done_json.returncode, 0, done_json.stderr)
        expected = json.loads(done_json.stdout)['client_context_notice']
        self.assertIn('9500', expected)
        done_human = self.run_beyin('preferences', '--context-chars', '12000', '--human')
        self.assertEqual(done_human.returncode, 0, done_human.stderr)
        self.assertIn(expected, done_human.stdout.decode('utf-8'))


if __name__ == '__main__':
    import unittest
    unittest.main()
