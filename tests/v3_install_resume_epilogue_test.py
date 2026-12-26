"""An install, update or rollback that was interrupted: the rerun finishes everything, and until then commands say so.

The next installer run hands the journal to recover(). The steps the first run would have taken after the journal
(saving the component exclusions to .beyin-exclusions.json and creating the companion notes) must still happen;
otherwise the next update no longer knows a component was excluded and installs it.
"""
import json
from pathlib import Path
import unittest

from v3_in_process import run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, build_package, install, isolated_env, run_python)

START = '<!-- beyin-v3:start -->'
RECOVER = 'beyin.py recover'

# Runs the installer and ends the process, as a closed terminal would, during the journal's third
# replacement inside the vault: the journal is written and part of it is applied.
INTERRUPT = r'''
import os, runpy, sys
from pathlib import Path
state, vault = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
real, seen = os.replace, [0]
def replace(source, destination, *args, **kwargs):
    target = Path(destination).resolve()
    if (state / 'update-journal.json').exists() and vault in target.parents:
        seen[0] += 1
        if seen[0] == 3:
            os._exit(137)
    return real(source, destination, *args, **kwargs)
os.replace = replace
sys.argv = sys.argv[3:]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


class InterruptedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-install-resume-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'Örnek Vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')


class ResumedInstallEpilogueTest(InterruptedCase):
    def setUp(self):
        super().setUp()
        self.driver = self.base / 'interrupt.py'
        self.driver.write_text(INTERRUPT, encoding='utf-8')

    def command(self, *args):
        return ['--vault', self.vault, '--state', self.state, '--version', '3.0.0', *args]

    def run_installer(self, *args):
        result = run_here(INSTALLER, self.command(*args), ROOT, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def interrupted(self, *args):
        result = run_python(self.driver, [self.state, self.vault, INSTALLER, *self.command(*args)], ROOT, self.env)
        self.assertEqual(result.returncode, 137, result.stderr)
        self.assertTrue((self.state / 'update-journal.json').exists(), 'the install stopped inside its journal')

    def stored(self):
        path = self.vault / '.beyin-exclusions.json'
        return json.loads(path.read_text(encoding='utf-8'))['excluded_components'] if path.exists() else None

    def skill_files(self, name):
        return sorted(p.relative_to(self.vault).as_posix() for p in self.vault.glob('.*/skills/' + name + '/SKILL.md'))

    def test_resumed_install_keeps_its_exclusions_through_the_next_update(self):
        agents = self.vault / 'AGENTS.md'
        agents.write_text('# Kurallarim\nNotlarimi silme.\n', encoding='utf-8')
        flags = ('--exclude-component', 'skills/beyin-doktor', '--exclude-component', 'agents_block')
        self.interrupted(*flags)
        resumed = self.run_installer(*flags)
        self.assertEqual((resumed['status'], resumed['install_resumed']), ('recovered', True))
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(self.stored(), ['agents_block', 'skills/beyin-doktor'])
        self.assertEqual(resumed['excluded_components'], ['agents_block', 'skills/beyin-doktor'])
        self.assertNotIn('pending_exclusions', resumed)
        # The companion notes the interrupted install never reached are created too.
        self.assertTrue((self.state / 'companion-bootstrap.json').is_file())
        self.assertEqual(resumed['companion']['status'], 'initialized')
        self.assertIn('Core.md', resumed['companion']['created'])
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        update = run_python(self.vault / 'beyin.py', ['update', '--package', package], self.vault,
                            dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'))
        self.assertEqual(update.returncode, 0, update.stderr)
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '9.9.9')
        self.assertEqual(self.skill_files('beyin-doktor'), [], 'an excluded skill stays out after the update')
        self.assertNotIn(START, agents.read_text(encoding='utf-8'), 'an excluded AGENTS.md block stays out')
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest.get('excluded_components'), ['agents_block', 'skills/beyin-doktor'])

    def test_a_flagless_rerun_saves_what_the_journal_applied(self):
        self.interrupted('--exclude-component', 'skills/beyin-guncelle')
        # An unknown component is refused before the journal is touched.
        journal = (self.state / 'update-journal.json').read_bytes()
        refused = run_python(INSTALLER, self.command('--exclude-component', 'core'), ROOT, self.env)
        self.assertEqual(refused.returncode, 1)
        self.assertIn(b'Unknown or core component', refused.stderr)
        self.assertEqual((self.state / 'update-journal.json').read_bytes(), journal)

        self.assertEqual(self.run_installer()['status'], 'recovered')
        self.assertEqual(self.stored(), ['skills/beyin-guncelle'])
        self.assertEqual(self.skill_files('beyin-guncelle'), [])

    def test_a_rerun_of_an_interrupted_include_drops_the_exclusion(self):
        self.run_installer('--exclude-component', 'skills/beyin-guncelle')
        self.assertEqual(self.stored(), ['skills/beyin-guncelle'])
        self.interrupted('--include-component', 'skills/beyin-guncelle')
        resumed = self.run_installer('--include-component', 'skills/beyin-guncelle')
        self.assertEqual(resumed['status'], 'recovered')
        self.assertEqual(self.stored(), [])
        self.assertTrue(self.skill_files('beyin-guncelle'))
        again = self.run_installer()
        self.assertEqual(again['status'], 'installed')
        self.assertTrue(self.skill_files('beyin-guncelle'), 'the next run keeps the re-included skill')

    def test_options_the_resumed_run_did_not_apply_are_reported(self):
        self.interrupted()
        resumed = self.run_installer('--exclude-component', 'launchers', '--rebind-state')
        self.assertEqual(resumed['status'], 'recovered')
        # Saved like `beyin.py preferences` saves it: the next install or update applies it.
        self.assertEqual(self.stored(), ['launchers'])
        self.assertEqual(resumed['pending_exclusions'], ['launchers'])
        self.assertEqual(resumed['options_not_applied'], ['--rebind-state'])
        self.assertTrue(resumed['notice'])
        again = self.run_installer()
        self.assertEqual(again['status'], 'installed')
        self.assertEqual(again['excluded_components'], ['launchers'])


class PendingJournalEntryTest(InterruptedCase):
    """Until recover runs, modules of two releases lie side by side, and one can import a name the other lacks.

    Each case plants a pending journal and such a module. Commands name the recovery step instead of a bare
    ImportError, and a hook answers quietly with exit 0."""

    def setUp(self):
        super().setUp()
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.scripts = self.vault / '.claude/scripts'

    def change(self, module, before='', after=''):
        path = self.scripts / module
        path.write_text(before + path.read_text(encoding='utf-8') + after, encoding='utf-8')

    def journal(self):
        (self.state / 'update-journal.json').write_text(json.dumps(
            {'schema': 1, 'vault': str(self.vault), 'direction': 'rollback', 'operations': []}), encoding='utf-8')

    def refused(self, *command, own_process=False):
        run = run_python if own_process else run_here
        result = run(self.vault / 'beyin.py', command, self.vault, self.env)
        self.assertEqual(result.returncode, 1, result.stderr)
        return result.stderr.decode('utf-8')

    def assert_names_recover(self, *command, **options):
        error = json.loads(self.refused(*command, '--json', **options).strip().splitlines()[-1])
        self.assertEqual(error['error'], 'ImportError')
        self.assertEqual(error.get('status'), 'recovery_required', error)
        self.assertEqual(error.get('command'), RECOVER)
        self.assertIn(RECOVER, error.get('hint', ''))
        self.assertIn(RECOVER, self.refused(*command, '--human'))

    def test_cli_commands_name_recover_for_a_mixed_runtime(self):
        self.change('beyin_v3.py', after='\ndel normalize_trust_metadata\n')  # an older engine next to a newer sync
        error = json.loads(self.refused('sync', '--json').strip().splitlines()[-1])
        self.assertEqual(error['error'], 'ImportError')  # nothing was interrupted: nothing to recover
        self.assertNotIn('status', error)
        self.assertNotIn('hint', error)
        self.journal()
        for command in (['sync'], ['context', 'proje'], ['doctor']):
            with self.subTest(command=command):
                self.assert_names_recover(*command, own_process=command == ['sync'])

    def test_entry_imports_name_recover_for_a_mixed_runtime(self):
        # beyin.py imports the capture module itself, before any CLI code runs.
        self.change('beyin_v3_yakala.py', before='from beyin_v3 import name_of_a_later_release\n')
        self.journal()
        self.assert_names_recover('yakala', 'durum', own_process=True)
        # A pin saved with a BOM still locates the state.
        pin = self.vault / '.beyin-runtime.json'
        pin.write_bytes(b'\xef\xbb\xbf' + pin.read_bytes())
        self.assert_names_recover('yakala', 'durum')

    def test_hook_stays_quiet_for_a_mixed_runtime(self):
        # A name the hook imports before its own handler.
        self.change('beyin_v3_preferences.py', after='\ndel SKIP_REFUSED\n')
        self.journal()
        for event in ('SessionStart', 'UserPromptSubmit', 'Stop'):
            with self.subTest(event=event):
                result = run_python(self.scripts / 'beyin_v3_hook.py',
                                    ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                                    self.vault, self.env,
                                    {'hook_event_name': event, 'session_id': 'pending-journal', 'cwd': str(self.vault),
                                     'prompt': 'proje durumu nedir'})
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                self.assertEqual(result.stdout.decode('utf-8').strip(), '{}')
                self.assertNotIn(b'Traceback', result.stderr)
        self.assertEqual(json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))['error'], 'ImportError')


if __name__ == '__main__':
    unittest.main()
