"""Recovery must also persist exclusions and create companion notes."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_install_legacy_test import InstallCase
from v3_package_helpers import ROOT, build_package

INSTALLER = ROOT / 'scripts/install_v3.py'
START = '<!-- beyin-v3:start -->'

# Interrupt a real installer inside journal application.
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

class ResumedInstallEpilogueTest(InstallCase):
    def run_installer(self, *args):
        return self.cli('--version', '3.0.0', *args)

    def interrupted(self, *args):
        result = subprocess.run([sys.executable, '-c', INTERRUPT, str(self.state), str(self.vault),
                                 str(INSTALLER), '--vault', self.vault, '--state', self.state, '--version', '3.0.0', *args], cwd=ROOT, env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=600)
        self.assertEqual(result.returncode, 137, result.stderr)
        self.assertTrue((self.state / 'update-journal.json').exists(), 'the install stopped inside its journal')

    def stored(self):
        path = self.vault / '.beyin-exclusions.json'
        return json.loads(path.read_text(encoding='utf-8'))['excluded_components'] if path.exists() else None

    def skill_files(self, name):
        return sorted(p.relative_to(self.vault).as_posix() for p in self.vault.glob('.*/skills/' + name + '/SKILL.md'))

    def test_a_note_edited_before_the_install_finished_is_answered_with_the_way_out(self):
        def run(*command):
            return subprocess.run([sys.executable, *map(str, command)], cwd=ROOT, env=self.env, capture_output=True,
                                  text=True, encoding='utf-8', timeout=600)
        note, entry = self.vault / 'Günlük.md', self.vault / 'beyin.py'
        note.write_text('# bugün\n', encoding='utf-8')
        self.interrupted()
        note.write_text('# bugün\nöğle notu\n', encoding='utf-8')
        for command in ((INSTALLER, '--vault', self.vault, '--state', self.state), (entry, 'recover')):
            stopped = run(*command)  # neither can ever finish it
            self.assertEqual(stopped.returncode, 1, stopped.stdout)
            self.assertIn('beyin.py rollback', json.loads(stopped.stderr)['message'])
        undone = run(entry, 'rollback')
        self.assertEqual(undone.returncode, 0, undone.stderr)
        self.assertEqual(self.run_installer()['status'], 'installed')
        self.assertEqual(note.read_text(encoding='utf-8'), '# bugün\nöğle notu\n')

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
        self.assertEqual(self.record()['excluded_components'], ['agents_block', 'skills/beyin-doktor'])

    def test_a_flagless_rerun_saves_what_the_journal_applied(self):
        self.interrupted('--exclude-component', 'skills/beyin-guncelle')
        resumed = self.run_installer()
        self.assertEqual(resumed['status'], 'recovered')
        self.assertEqual(self.stored(), ['skills/beyin-guncelle'])
        self.assertEqual(self.skill_files('beyin-guncelle'), [])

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
        self.assertEqual((again['status'], again['excluded_components']), ('installed', ['launchers']))

    def test_a_resumed_uninstall_saves_both_edits_made_in_the_same_second(self):
        def encoded(data):
            return base64.b64encode(data).decode('ascii')
        self.state.mkdir()
        original = b'<!-- beyin-v3:start -->\nstock\n<!-- beyin-v3:end -->\n'
        item = dict(original=None, installed_content=encoded(original), installed_hash=hashlib.sha256(original).hexdigest())
        (self.state / 'v3-install.json').write_bytes(json.dumps({'files': {'AGENTS.md': item}}).encode())
        # The uninstall stopped after its journal was written, and the user edited the block meanwhile.
        operation = dict(scope='vault', name='AGENTS.md', old=encoded(original), new=None)
        journal = self.state / 'update-journal.json'
        journal.write_text(json.dumps(dict(schema=1, vault=str(self.vault), direction='uninstall',
                                           operations=[operation])), encoding='utf-8')
        edited = original.replace(b'stock', b'Kendi metnim')
        (self.vault / 'AGENTS.md').write_bytes(edited)
        first = self.state / 'changed-files/20261225-120000/AGENTS.md'
        first.parent.mkdir(parents=True)
        first.write_bytes(b'first')
        with patch('time.strftime', return_value=first.parent.name):
            saved = self.cli('--uninstall', '--restore-changed')['restored_changed']
        self.assertEqual(saved['files'], ['AGENTS.md'])
        self.assertEqual((Path(saved['folder']) / 'AGENTS.md').read_bytes(), edited)
        self.assertEqual(first.read_bytes(), b'first')
        self.assertFalse(journal.exists())
        self.assertFalse((self.vault / 'AGENTS.md').exists())

    def test_an_unknown_component_is_refused_before_the_journal_is_touched(self):
        self.interrupted()
        journal = (self.state / 'update-journal.json').read_bytes()
        error = self.cli('--exclude-component', 'core', code=1)
        self.assertIn('Unknown or core component', error['message'])
        self.assertEqual((self.state / 'update-journal.json').read_bytes(), journal)

if __name__ == '__main__':
    unittest.main()
