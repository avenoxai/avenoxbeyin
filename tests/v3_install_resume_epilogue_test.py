"""A rerun that finishes an interrupted install also finishes what the install does after its journal.

An install stopped while it applies its journal is finished by the next run of the installer, which
hands the journal to recover(). The steps the first run would have taken after the journal (saving
the component exclusions to .beyin-exclusions.json and creating the companion notes) must still
happen; otherwise the next update no longer knows a component was excluded and installs it.
"""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, build_package, isolated_env

INSTALLER = ROOT / 'scripts/install_v3.py'
START = '<!-- beyin-v3:start -->'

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


class ResumedInstallEpilogueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-install-resume-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'Örnek Vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')

    def command(self, *args):
        return [str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state), '--version', '3.0.0', *args]

    def run_installer(self, *args):
        result = subprocess.run([sys.executable, *self.command(*args)], cwd=ROOT, env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def interrupted(self, *args):
        result = subprocess.run([sys.executable, '-c', INTERRUPT, str(self.state), str(self.vault),
                                 *self.command(*args)], cwd=ROOT, env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=600)
        self.assertEqual(result.returncode, 137, result.stderr)
        self.assertTrue((self.state / 'update-journal.json').exists(), 'the install stopped inside its journal')

    def stored(self):
        path = self.vault / '.beyin-exclusions.json'
        return json.loads(path.read_text(encoding='utf-8'))['excluded_components'] if path.exists() else None

    def skill_files(self, name):
        return sorted(p.relative_to(self.vault).as_posix() for p in self.vault.glob('.*/skills/' + name + '/SKILL.md'))

    def test_ruya_is_optional_only_on_initial_install(self):
        self.assertNotIn('ruya_notice', self.run_installer('--plan'))
        first = self.run_installer()
        self.assertEqual(first['status'], 'installed')
        self.assertTrue(first['ruya_notice'].isascii())
        self.assertIn('kapali', first['ruya_notice'])
        self.assertIn('Claude Code', first['ruya_notice'])
        self.assertIn('izin', first['ruya_notice'])
        self.assertIn('kota', first['ruya_notice'])
        self.assertFalse(self.skill_files('ruya'))
        self.assertFalse((self.base / 'home' / '.ruya').exists())
        self.assertNotIn('ruya_notice', self.run_installer())
        self.assertNotIn('ruya_notice', self.run_installer('--plan'))

    def test_synced_vault_does_not_repeat_notice_with_new_machine_state(self):
        self.run_installer()
        # Sync vault contents, excluding files that embed machine-specific paths.
        (self.vault / '.beyin-runtime.json').rename(self.base / 'runtime.json')
        (self.vault / '.kiro/hooks/beyin-v3.json').rename(self.base / 'kiro.json')
        self.state = self.base / 'second-machine'
        self.assertTrue((self.vault / '.beyin-version').is_file())
        self.assertNotIn('ruya_notice', self.run_installer())
        self.assertTrue((self.state / 'v3-install.json').is_file())

    def test_existing_install_manifest_is_enough_without_vault_stamp(self):
        # A deleted stamp normally stops the installer before this policy is called.
        # Check the other half of the two-marker rule independently.
        notice = runpy.run_path(str(INSTALLER))['_ruya_intro']
        result = dict(status='installed')
        notice(result, dict(direction='update', operations=[
            dict(scope='state', name='v3-install.json', old='e30='),
            dict(scope='vault', name='.beyin-version', old=None),
        ]))
        self.assertNotIn('ruya_notice', result)

    def test_recovered_rollback_of_first_install_does_not_introduce_ruya(self):
        # Both markers were absent before the interrupted install. Recovery undoes it.
        notice = runpy.run_path(str(INSTALLER))['_ruya_intro']
        result = dict(status='recovered')
        notice(result, dict(direction='rollback', operations=[
            dict(scope='state', name='v3-install.json', old=None),
            dict(scope='vault', name='.beyin-version', old=None),
        ]))
        self.assertNotIn('ruya_notice', result)

    def test_versioned_v2_migration_does_not_introduce_ruya(self):
        stamp = self.vault / '.beyin-version'
        stamp.write_text('2.0.0\n', encoding='utf-8')
        result = self.run_installer()
        self.assertEqual(result['status'], 'installed')
        self.assertEqual(stamp.read_text(encoding='utf-8').strip(), '3.0.0')
        self.assertNotIn('ruya_notice', result)

    def test_v2_runner_without_either_marker_still_gets_the_first_install_notice(self):
        runner = self.vault / '.claude/scripts/compile.py'
        runner.parent.mkdir(parents=True)
        fixture = ROOT / 'tests/fixtures/v3/legacy-v2/2026-08-29/compile.py'
        runner.write_bytes(fixture.read_bytes())
        result = self.run_installer()
        self.assertEqual(result['status'], 'installed')
        self.assertIn(b'BEYIN_V3_LEGACY_RETIRED', runner.read_bytes())
        self.assertIn('ruya_notice', result)
        self.assertNotIn('ruya_notice', self.run_installer())

    def test_unversioned_v1_migration_is_a_first_v3_install(self):
        # V1 (3961c0cb) had a Claude hook registration, but neither V3 marker.
        config = self.vault / '.claude/settings.json'
        config.parent.mkdir()
        hook = dict(type='command', command='"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"', timeout=15)
        config.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [hook]}]}}), encoding='utf-8')
        note = self.vault / 'CLAUDE.md'
        note.write_text('# Existing vault\n', encoding='utf-8')
        self.assertIn('ruya_notice', self.run_installer())
        self.assertIn('# Existing vault', note.read_text(encoding='utf-8'))
        self.assertNotIn('ruya_notice', self.run_installer())

    def test_full_uninstall_then_new_install_can_show_the_notice_again(self):
        self.run_installer()
        self.assertNotIn('ruya_notice', self.run_installer('--uninstall'))
        self.assertFalse((self.vault / '.beyin-version').exists())
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertIn('ruya_notice', self.run_installer())

    def test_noop_recovery_cannot_announce_a_successful_install(self):
        # A second installer consumes the journal after the first one read it but
        # before it acquires the recovery lock. Both use the real installer.
        self.interrupted()
        code = r'''
import runpy, subprocess, sys
from pathlib import Path
journal, winner = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
sys.argv = sys.argv[3:]
read = Path.read_text
def read_pending(path, *args, **kwargs):
    data = read(path, *args, **kwargs)
    if path.name == journal.name and path.resolve() == journal:
        Path.read_text = read
        done = subprocess.run([sys.executable, *sys.argv], capture_output=True,
                              check=True, timeout=240)
        winner.write_bytes(done.stdout)
    return data
Path.read_text = read_pending
runpy.run_path(sys.argv[0], run_name='__main__')
'''
        saved = self.base / 'winner.json'
        result = subprocess.run([sys.executable, '-c', code, str(self.state / 'update-journal.json'),
                                 str(saved), *self.command()], cwd=ROOT, env=self.env, capture_output=True,
                                text=True, encoding='utf-8', timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr)
        winner, follower = json.loads(saved.read_bytes()), json.loads(result.stdout)
        self.assertEqual(winner['status'], 'recovered')
        self.assertIn('ruya_notice', winner)
        self.assertEqual(follower['status'], 'noop')
        self.assertNotIn('ruya_notice', follower)

    def test_resumed_install_keeps_its_exclusions_through_the_next_update(self):
        agents = self.vault / 'AGENTS.md'
        agents.write_text('# Kurallarim\nNotlarimi silme.\n', encoding='utf-8')
        flags = ('--exclude-component', 'skills/beyin-doktor', '--exclude-component', 'agents_block')
        self.interrupted(*flags)
        resumed = self.run_installer(*flags)
        self.assertEqual((resumed['status'], resumed['install_resumed']), ('recovered', True))
        self.assertIn('kapali', resumed['ruya_notice'])
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(self.stored(), ['agents_block', 'skills/beyin-doktor'])
        self.assertEqual(resumed['excluded_components'], ['agents_block', 'skills/beyin-doktor'])
        self.assertNotIn('pending_exclusions', resumed)
        # The companion notes the interrupted install never reached are created too.
        self.assertTrue((self.state / 'companion-bootstrap.json').is_file())
        self.assertEqual(resumed['companion']['status'], 'initialized')
        self.assertIn('Core.md', resumed['companion']['created'])
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        update = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'update', '--package', str(package)],
                                cwd=self.vault, env=dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'),
                                capture_output=True, text=True, encoding='utf-8', timeout=600)
        self.assertEqual(update.returncode, 0, update.stderr)
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '9.9.9')
        self.assertEqual(self.skill_files('beyin-doktor'), [], 'an excluded skill stays out after the update')
        self.assertNotIn(START, agents.read_text(encoding='utf-8'), 'an excluded AGENTS.md block stays out')
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest.get('excluded_components'), ['agents_block', 'skills/beyin-doktor'])

    def test_a_flagless_rerun_saves_what_the_journal_applied(self):
        self.interrupted('--exclude-component', 'skills/beyin-guncelle')
        resumed = self.run_installer()
        self.assertEqual(resumed['status'], 'recovered')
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

    def test_an_unknown_component_is_refused_before_the_journal_is_touched(self):
        self.interrupted()
        journal = (self.state / 'update-journal.json').read_bytes()
        result = subprocess.run([sys.executable, *self.command('--exclude-component', 'core')], cwd=ROOT,
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=600)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Unknown or core component', result.stderr)
        self.assertEqual((self.state / 'update-journal.json').read_bytes(), journal)


if __name__ == '__main__':
    unittest.main()
