"""extras/english: every line of the ordinary path comes out in English, with the user's own names unchanged."""
from pathlib import Path
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, build_package, isolated_env, patient_hook, run_python

TOOL = ROOT / 'extras/english/beyin_en.py'


class EnglishTest(unittest.TestCase):
    def test_install_first_prompt_doctor_and_update(self):
        with ScratchDirectory() as temp:
            base = Path(temp).resolve()
            vault, env = base / 'Defterim', isolated_env(base / 'home')
            (vault / 'Finans').mkdir(parents=True)
            (vault / 'Danışan').mkdir()

            def run(command, *options, code=0):
                done = run_python(TOOL, [command, '--vault', vault, *options], base, env)
                self.assertEqual(done.returncode, code, done.stderr)
                text = done.stdout.decode('utf-8')
                if command != 'update':  # the steps of a release are Turkish
                    self.assertNotIn('only in Turkish', text)
                    self.assertNotRegex(text.replace('Danışan', '').replace('şifreli', ''), '[çğışöüÇĞİŞÖÜ]')
                return text

            text = run('install', '--state', str(base / 'state'), '--version', '3.0.0')
            self.assertIn('Beyin installed in ' + str(vault), text)
            self.assertIn('ARE searched: Danışan.', text)
            core = vault / '🔮 850-Companion/Core.md'
            self.assertIn('Thinking partner', core.read_text(encoding='utf-8'))
            self.assertIn('have not been read yet', run('doctor'))
            (vault / 'şifreli.md').write_text('x\n---\nvisibility: private\n---\n', encoding='utf-8')
            (vault / 'bad.md').write_text('---\nx: [\n---\nz', encoding='utf-8')
            (vault / 'wish.md').write_text('---\ngizlilik: gizli\n---\nz', encoding='utf-8')
            for text in (run('sync'), run('doctor')):
                self.assertIn('PRIVACY', text)
                self.assertIn('- bad.md: line 2 of the header is not valid', text)
            (vault / 'şifreli.md').write_text('fine', encoding='utf-8')
            (vault / 'wish.md').write_text('fine', encoding='utf-8')
            (vault / 'bad.md').write_text('fine', encoding='utf-8')
            self.assertNotIn('{', run('install', '--state', str(vault / 'inside'), code=1))
            hook = patient_hook(base, vault / '.claude/scripts/beyin_v3_hook.py')
            opening = run_python(hook, ['--vault', vault, '--state', base / 'state', '--harness', 'codex', '--event', 'SessionStart'],
                                 vault, env, {'session_id': 's', 'cwd': str(vault)}).stdout.decode()
            self.assertIn('Thinking partner', opening)
            run('sync')
            self.assertIn('All is well', run('doctor'))
            core.write_text('Benim notum', encoding='utf-8')
            run('install', '--state', str(base / 'state'), '--version', '3.0.0')
            self.assertEqual(core.read_text(encoding='utf-8'), 'Benim notum')
            package = build_package(base / 'r.zip', '3.0.1', env)
            self.assertIn('New version: 3.0.0 -> 3.0.1', run('update', '--package', str(package), '--check'))
            self.assertIn('Changes: .beyin-version', run('update', '--package', str(package), '--plan'))
            self.assertIn('Beyin updated: 3.0.0 -> 3.0.1', run('update', '--package', str(package)))
            self.assertIn('Beyin is up to date: 3.0.1', run('update', '--package', str(package)))
            self.assertIn('Failed: ', run('update', '--package', str(base / 'no.zip'), code=1))


if __name__ == '__main__':
    unittest.main()
