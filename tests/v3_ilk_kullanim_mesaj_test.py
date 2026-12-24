"""What doctor, sync, search, update and help say to a person who has just started.

Each case was reported by someone who tried 3.33.0 for the first time and got a message that was
wrong, silent or led nowhere. Synthetic notes, a private HOME and no network.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
PY = 'py -3' if sys.platform == 'win32' else 'python3'
ROOTED = os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = load('ilk_kullanim_entry', ROOT / 'scripts/beyin_entry.py')
cli = load('ilk_kullanim_cli', ROOT / 'scripts/beyin_v3.py')


class InstalledCase(unittest.TestCase):
    """One installed vault with ordinary notes and two folders the built-in privacy filter holds."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-ilk-kullanim-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'Beynim', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        self.note('Müşteriler/Selin.md', 'Selin ile sözleşme eylülde yenilenecek.\n')
        self.note('Finans/kira.md', 'Kira gideri.\n')
        self.note('Notlar/kahve.md', 'Kahve tarifi on beş gram.\n')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def run_beyin(self, *args, vault=None):
        vault = vault or self.vault
        return run_python(vault / 'beyin.py', args, vault, self.env)

    def beyin(self, *args, code=0, vault=None):
        done = self.run_beyin(*args, vault=vault)
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', 'replace'))
        return (done.stdout if code == 0 else done.stderr).decode('utf-8').replace('\r\n', '\n')

    def data(self, *args, code=0):
        return json.loads(self.beyin(*args, code=code))


class UnsearchedFolderTest(InstalledCase):
    def test_an_empty_search_names_the_folders_it_did_not_look_in(self):
        self.note('Projeler/Gizli/plan.md', 'Selin plan.\n')
        for flags in ((), ('--no-sync',)):
            with self.subTest(flags=flags):
                self.beyin('sync')
                found = self.data('context', 'Selin sözleşme', *flags)
                self.assertEqual(found['records'], [])
                # A deeper folder is counted only: this answer reaches agents and its path may say too much.
                self.assertEqual((found['unsearched_folders'], found['unsearched_subfolder_count']), (['Finans', 'Müşteriler'], 1))
                self.assertIn('Aranmayan klasörler: Finans, Müşteriler ve 1 alt klasör.', found['hint'])
                self.assertNotIn('Projeler', json.dumps(found, ensure_ascii=False))
                self.assertIn(found['hint'], self.beyin('context', 'Selin sözleşme', *flags, '--human'))

    def test_a_search_that_finds_something_or_a_public_one_says_nothing_about_them(self):
        found = self.data('context', 'kahve tarifi')
        self.assertTrue(found['records'])
        public = self.data('context', 'Selin sözleşme', '--audience', 'public')
        for result in (found, public):
            self.assertNotIn('unsearched_folders', result)
            self.assertNotIn('Müşteriler', json.dumps(result, ensure_ascii=False))

    def test_a_vault_without_such_folders_keeps_its_answer(self):
        for name in ('Müşteriler', 'Finans'):
            (self.vault / name).rename(self.vault / ('Alan ' + name[:1]))
        found = self.data('context', 'zürafa')
        self.assertEqual(found['records'], [])
        self.assertNotIn('unsearched_folders', found)
        self.assertNotIn('hint', found)

    def test_doctor_counts_private_notes_and_says_what_the_folders_mean(self):
        self.note('Notlar/gunluk.md', '---\nvisibility: private\n---\nÖzel.\n')
        self.beyin('sync')
        human = self.beyin('doctor', '--human')
        line = next(line for line in human.splitlines() if line.startswith('Özel: '))
        self.assertTrue(line.startswith('Özel: 1 not, aranmayan klasörler: Finans, Müşteriler (bilgi).'), line)
        self.assertIn('aranmaz ve hatırlanmaz', line)
        self.assertNotIn('hijyen taramaları', human)
        self.assertNotIn('gunluk', human)
        self.assertEqual(self.data('doctor')['privacy'],
                         {'private_notes': 1, 'remote_only_notes': 0, 'unsearched_folders': ['Finans', 'Müşteriler'],
                          'unsearched_subfolder_count': 0})

    def test_the_include_option_does_not_claim_to_open_a_filtered_folder(self):
        result = self.data('preferences', '--index-include-dir', 'Müşteriler')
        self.assertEqual((result['status'], result['index_include_blocked']), ('current', ['Müşteriler']))
        self.assertFalse((self.state / 'index.json').exists())
        human = self.beyin('preferences', '--index-include-dir', 'Müşteriler', '--human')
        self.assertIn('yerleşik gizlilik süzgecinde: Müşteriler. Bu seçenek onu aramaya açamaz', human.splitlines()[0])
        self.assertNotIn('kaydedildi', human)
        # Taken off the user's own list it is saved, and still said to stay closed.
        self.beyin('preferences', '--index-exclude-dir', 'Finans', '--index-exclude-dir', 'taslak')
        result = self.data('preferences', '--index-include-dir', 'Finans')
        self.assertEqual((result['status'], result['index_include_blocked']), ('saved', ['Finans']))
        self.assertEqual(result['index_exclusions']['excluded_dirs'], ['taslak'])
        # An ordinary name is saved as before.
        self.assertNotIn('index_include_blocked', self.data('preferences', '--index-include-dir', 'taslak'))


class MovedVaultTest(InstalledCase):
    def test_the_error_names_both_folders_the_simplest_fix_and_one_command(self):
        self.beyin('sync')
        new = self.root / 'Yeni Beynim'
        self.vault.rename(new)
        error = json.loads(self.beyin('context', 'kahve', code=1, vault=new))
        self.assertEqual(error['message'], 'runtime belongs to another vault')
        for text in (str(self.vault), str(new), 'eski adını geri verin ("Beynim")', PY + ' beyin.py update --rebind-state'):
            self.assertIn(text, error['hint'])
        human = self.beyin('doctor', '--human', code=1, vault=new)
        self.assertIn(error['hint'], human)  # with its Turkish letters
        self.assertNotIn('belongs to another', human)

    def test_a_copy_beside_the_original_is_not_told_to_take_the_state_over(self):
        self.beyin('sync')
        hint = cli.moved_vault_hint(self.state, self.root / 'kopya')
        self.assertIn('Eski klasör hala duruyor', hint)
        self.assertNotIn('eski adını geri verin', hint)

    def test_before_the_first_sync_the_install_record_names_the_old_folder(self):
        self.assertFalse((self.state / 'memory.sqlite3').exists())
        self.assertIn(str(self.vault), cli.moved_vault_hint(self.state, self.root / 'x'))

    def test_update_hands_the_two_repair_options_to_the_updater(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(vault, state, package=None, check=False, **options):\n'
            '    return {"status": "noop", "version": "3.0.0", "options": options}\n', encoding='utf-8')
        cases = ((('--rebind-state',), {'rebind_state': True}), (('--restore-changed',), {'restore_changed': True}),
                 (('--plan', '--rebind-state', '--restore-changed'),
                  {'preview': True, 'rebind_state': True, 'restore_changed': True}), ((), {}))
        for flags, options in cases:
            with self.subTest(flags=flags):
                self.assertEqual(self.data('update', *flags)['options'], options)
        for args in (('update', '--check', '--rebind-state'), ('rollback', '--rebind-state'), ('recover', '--restore-changed')):
            with self.subTest(args=args):
                self.assertEqual(self.run_beyin(*args).returncode, 2)

    def test_the_updaters_own_moved_vault_error_gets_the_same_way_out(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(*args, **options):\n    raise ValueError("runtime belongs to another vault")\n', encoding='utf-8')
        self.assertIn('--rebind-state', self.data('update', code=1)['hint'])


class HookGuardTest(unittest.TestCase):
    ARGV = ['/opt/py 3/bin/python3', "/tmp/Ali'nin Kasası/.claude/scripts/beyin_v3_hook.py", '--vault', "/tmp/Ali'nin Kasası",
            '--state', '/tmp/state', '--harness', 'claude']

    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_bridge
        self.bridge = beyin_v3_bridge

    @unittest.skipIf(os.name == 'nt', 'the POSIX form')
    def test_the_posix_command_has_the_guard_of_the_installer_and_the_bridge(self):
        posix, _ = cli._hook_commands(self.ARGV)
        self.assertEqual(posix, 'test -f ' + shlex.quote(self.ARGV[1]) + ' && exec ' + shlex.join(self.ARGV) + ' ; exit 0')
        self.assertEqual(posix, self.bridge.shell_command(self.ARGV))
        self.assertEqual(self.bridge.hook_arguments(posix), self.ARGV)

    def test_the_windows_command_has_the_guard_of_the_bridge(self):
        import base64
        _, windows = cli._hook_commands(self.ARGV)
        script = base64.b64decode(windows.rsplit(' ', 1)[1]).decode('utf-16le')
        quoted = "'/tmp/Ali''nin Kasası/.claude/scripts/beyin_v3_hook.py'"
        self.assertTrue(script.startswith('if (-not (Test-Path -LiteralPath ' + quoted + ' -PathType Leaf)) { exit 0 }; & '), script)
        self.assertTrue(script.endswith('; exit $LASTEXITCODE'))
        self.assertEqual(self.bridge.hook_arguments(windows), self.ARGV)

    @unittest.skipIf(os.name == 'nt', 'runs /bin/sh')
    def test_the_command_ends_quietly_once_the_script_is_gone(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-kanca-') as temp:
            script = Path(temp) / 'kanca.py'
            script.write_text('import sys; sys.exit(3)\n', encoding='utf-8')
            command = cli._hook_commands([sys.executable, script])[0]
            self.assertEqual(subprocess.run(['/bin/sh', '-c', command]).returncode, 3)
            script.rename(script.with_name('tasindi.py'))
            done = subprocess.run(['/bin/sh', '-c', command], capture_output=True)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))

    def test_hook_paths_reads_the_old_and_the_new_form(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-yol-') as temp:
            vault, state = Path(temp).resolve() / 'kasa', Path(temp).resolve() / 'state'
            hook = vault / '.claude/scripts/beyin_v3_hook.py'
            hook.parent.mkdir(parents=True)
            hook.write_text('', encoding='utf-8')
            settings = vault / '.claude/settings.local.json'

            def report(owner):
                argv = [sys.executable, str(owner / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(owner), '--state', str(state)]
                found = []
                for command in (shlex.join(argv), cli._hook_commands(argv)[0], cli._hook_commands(argv)[1]):
                    settings.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}),
                                        encoding='utf-8')
                    result = cli.hook_paths(vault, state)
                    found.append((result['status'], result['checked'], sorted(row['reason'] for row in result.get('stale', []))))
                return found

            self.assertEqual(report(vault), [('ok', 1, [])] * 3)
            self.assertEqual(report(vault.with_name('eski')), [('stale', 1, ['hook_script_missing', 'other_vault'])] * 3)


if __name__ == '__main__':
    unittest.main()
