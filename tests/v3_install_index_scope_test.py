#!/usr/bin/env python3
"""Index exclusions apply before the first scan."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import unittest

from v3_line_endings_test import module
from v3_in_process import run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, isolated_env, run_installer, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_index

class FolderNameTest(unittest.TestCase):
    def test_private_looking_names_in_any_spelling(self):
        for name in ('🔐 400-Vault', 'Personal-Finance', 'Wallet', 'MyWallet', 'PersonalFinance', 'Cüzdanım',
                     'CÜZDAN', '20_Finances', 'API Keys', 'Taxes 2025', 'Banka Hesapları', 'Hassas', 'Confidential',
                     'Payroll', 'Pasaportlar', 'Passports', 'Anahtarlarım', 'Health', 'Danışanlar'):
            self.assertTrue(beyin_v3_index.review_name(name), name)
        for name in ('Projects', 'Key Ideas', 'Memory Bank', 'Keyboard Shortcuts', 'Vaultwarden Notes',
                     'Anahtar Kelimeler', 'Personal', '📦 900-Archive', 'Kurallar', 'Yazar Kasa',
                     'Bankacılık Tarihi Okumaları', 'Taxonomy'):
            self.assertFalse(beyin_v3_index.review_name(name), name)

class SensitiveFoldersTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.base / 'Kasa'
        for name in ('🔐 Kasa', '410-Şifreler', '🔐 400-Vault', 'Wallet', 'Projects', '.secrets-vault'):
            (self.vault / name).mkdir(parents=True)
        (self.vault / 'Wallet.md').write_text('# a note, not a folder\n', encoding='utf-8')

    def test_built_in_skips_and_review_are_kept_apart(self):
        self.assertEqual(beyin_v3_index.sensitive_folders(self.vault),
                         {'skipped': ['410-Şifreler', '🔐 Kasa'], 'review': ['Wallet', '🔐 400-Vault']})
        self.assertEqual(beyin_v3_index.sensitive_folders(self.vault, ['wallet', '🔐 400-VAULT'])['review'], [])

    @unittest.skipIf(os.name == 'nt', 'directory symlinks need privileges on Windows')
    def test_a_linked_folder_is_not_named_sync_never_enters_it(self):
        (self.base / 'target').mkdir()
        (self.vault / 'Finance').symlink_to(self.base / 'target', target_is_directory=True)
        self.assertNotIn('Finance', beyin_v3_index.sensitive_folders(self.vault)['review'])

    def test_doctor_counts_indexed_notes_and_leaves_vault_none_alone(self):
        state = self.base / 'state'
        state.mkdir()
        sources = ['Wallet/a.md', 'wallet/b.md', 'Projects/c.md', 'Wallet.md']
        report = beyin_v3_index.doctor(state, self.vault, sources)
        self.assertEqual(report['sensitive_review'],
                         {'dirs': [{'dir': 'Wallet', 'notes': 2}, {'dir': '🔐 400-Vault', 'notes': 0}]})
        self.assertNotIn('sensitive_review', beyin_v3_index.doctor(state, None, sources))

    def test_doctor_does_not_call_a_folder_of_private_notes_open(self):
        private = {'visibility': 'private'}
        for notes, dirs in (({'a': private, 'b': {'tags': ['gizli']}}, []),
                            ({'a': private, 'b': {'status': 'archived'}, 'c': {}}, [{'dir': 'Wallet', 'notes': 1}])):
            records = [dict(meta, source=f'Wallet/{name}.md') for name, meta in notes.items()]
            report = beyin_v3_index.doctor(self.base, self.vault, [r['source'] for r in records], records=records)
            self.assertEqual(report['sensitive_review']['dirs'], dirs + [{'dir': '🔐 400-Vault', 'notes': 0}])
        (self.vault / '🔐 400-Vault').rmdir()
        records = [dict(private, source='Wallet/a.md')]
        self.assertNotIn('sensitive_review', beyin_v3_index.doctor(self.base, self.vault, ['Wallet/a.md'], records=records))

HOSTILE_NAMES = ('Tax $(touch pwned)', 'Wallet `id`', 'My "Finance" $HOME', "Taha's Vault", '-Wallet',
                 'Finance ’25', 'Wallet; rm -rf x', 'Banka & Kart', 'Cüzdan *', 'Finance\u2028Eski')
_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"

def powershell_words(command):
    pattern = "'((?:[^%s]|[%s]{2})*)'|(\\S+)" % (_SINGLE_QUOTES, _SINGLE_QUOTES)
    return [bare or re.sub('([%s])[%s]' % (_SINGLE_QUOTES, _SINGLE_QUOTES), r'\1', quoted)
            for quoted, bare in re.findall(pattern, command)]

def suggested_values(line, marker, end=', ardından'):
    command = line.split(marker, 1)[1].split(end, 1)[0]
    words = powershell_words(command) if sys.platform == 'win32' else shlex.split(command)
    values = []
    for index, word in enumerate(words):
        if word.startswith('--index-exclude-dir='):
            values.append(word.split('=', 1)[1])
        elif word == '--index-exclude-dir':
            values.append(words[index + 1])
    return values, words

class SuggestedCommandTest(unittest.TestCase):
    entry = module(ROOT / 'scripts/beyin_entry.py', 'beyin_entry_scope_subject')

    def test_doctor_lines_quote_any_folder_name(self):
        report = {'sensitive_review': {'dirs': [{'dir': name, 'notes': 1} for name in HOSTILE_NAMES]}}
        line = self.entry._human_texts().sensitive_review_lines(report, 'python3')[0]
        values, words = suggested_values(line, 'python3 beyin.py preferences ')
        self.assertEqual(values, list(HOSTILE_NAMES))
        self.assertNotIn('--index-exclude-dir', words, 'a name with a leading dash must not read as an option')

    def test_a_name_that_cannot_be_listed_is_left_out_of_the_command(self):
        line = self.entry._human_texts().sensitive_review_lines(
            {'sensitive_review': {'dirs': [{'dir': 'Wallet\nsatir', 'notes': 0}, {'dir': 'Finance', 'notes': 0}]}},
            'python3')[0]
        self.assertEqual(suggested_values(line, 'python3 beyin.py preferences ')[0], ['Finance'])
        self.assertNotIn('\n', line)

    def test_powershell_gets_single_quotes_it_does_not_expand(self):
        arguments = self.entry._human_texts().index_exclude_arguments(['Tax $(x) `id`', "Taha's", 'Finance ’25', 'Plain'],
                                                       windows=True)
        self.assertEqual(arguments, "'--index-exclude-dir=Tax $(x) `id`' '--index-exclude-dir=Taha''s' "
                                    "'--index-exclude-dir=Finance ’’25' --index-exclude-dir=Plain")

class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.env = isolated_env(self.base / 'home')

    def new_vault(self, *folders, name='Kasa'):
        self.vault, self.state = self.base / name, self.base / ('state ' + name)
        self.vault.mkdir()
        (self.vault / 'not.md').write_text('# not\n', encoding='utf-8')
        for folder in folders:
            (self.vault / folder).mkdir(parents=True)
            (self.vault / folder / 'icerik.md').write_text('# Nebula ' + folder + '\n', encoding='utf-8')

    def installer(self, *extra, code=0, process=False):
        extra = ('--version', '3.0.0', *extra)
        if process:
            done = run_installer(self.vault, self.state, self.env, *extra, cwd=self.base)
        else:
            done = run_here(INSTALLER, ['--vault', self.vault, '--state', self.state, *extra], self.base, self.env)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return json.loads(done.stderr)['message'] if code else json.loads(done.stdout)

    def beyin(self, *arguments, human=False, process=False):
        arguments = [*arguments, '--human' if human else '--json']
        done = (run_python if process else run_here)(self.vault / 'beyin.py', arguments, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        text = done.stdout.decode('utf-8')
        return text if human else json.loads(text)

    def saved(self, name='index.json'):
        return json.loads((self.state / name).read_text(encoding='utf-8'))

    def indexed(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

    def test_plan_names_private_looking_folders_and_the_option_moves_them(self):
        self.new_vault('🔐 400-Vault', 'Personal-Finance', '🔐 Kasa', 'Projects')
        scope = self.installer('--plan', process=True)['index_scope']
        self.assertEqual((scope['skipped'], scope['review']), (['🔐 Kasa'], ['Personal-Finance', '🔐 400-Vault']))
        self.assertNotIn('excluded_dirs', scope)
        self.assertEqual(suggested_values(scope['notice'], ': ', '\n')[0], scope['review'])
        scope = self.installer('--plan', '--index-exclude-dir', '🔐 400-Vault')['index_scope']
        self.assertEqual((scope['excluded_dirs'], scope['review']), (['🔐 400-Vault'], ['Personal-Finance']))
        self.assertFalse(self.state.exists(), 'a plan writes nothing')

        names = ('Tax $(touch pwned) Wallet', 'Wallet `id`', "Taha's Vault", '-Wallet')
        self.new_vault(*names, name='hostile')
        scope = self.installer('--plan')['index_scope']
        self.assertCountEqual(scope['review'], names)
        self.assertEqual(sorted(suggested_values(scope['notice'], ': ', '\n')[0]), sorted(names))

        self.new_vault('Projects', name='ordinary')
        self.assertNotIn('index_scope', self.installer('--plan'))

    def test_a_damaged_list_is_shown_by_a_plan_and_refused_by_the_option(self):
        self.new_vault('tmp', 'Projects')
        self.state.mkdir()
        (self.state / 'index.json').write_bytes(b'{not json')
        self.assertEqual(self.installer('--plan')['index_scope'], {'error': 'not valid JSON'})
        self.assertIn('fix or remove it first', self.installer('--index-exclude-dir', 'Wallet', code=1))
        self.assertEqual([path.name for path in self.state.iterdir()], ['index.json'])
        for damaged, option, kept in (('index.json', '--index-exclude-root-dir', 'root_excluded_dirs'),
                                      ('index-root.json', '--index-exclude-dir', 'excluded_dirs')):
            with self.subTest(damaged=damaged):
                self.new_vault('tmp', 'Projects', name=damaged)
                self.state.mkdir()
                (self.state / damaged).write_bytes(b'{not json')
                scope = self.installer('--plan', option, 'tmp')['index_scope']
                self.assertEqual(scope[kept], ['tmp'])
                self.assertIn('not valid JSON', scope['error'])

    def test_a_refused_name_stops_before_anything_is_written(self):
        self.new_vault('Wallet', 'notes')
        before = snapshot(self.vault)
        everywhere, top = '--index-exclude-dir', '--index-exclude-root-dir'
        for options, message in (((everywhere, 'Wallet', everywhere, 'notes'), 'read back through the index'),
                                 ((everywhere, 'a/b'), 'not paths'),
                                 ((top, 'notes'), 'read back through the index'),
                                 ((top, 'tmp/gecici'), 'not paths'),
                                 ((top, ' tmp '), 'without surrounding spaces')):
            for extra in (('--plan',), ()):
                with self.subTest(options=options, extra=extra):
                    self.assertIn(message, self.installer(*extra, *options, code=1))
        self.assertFalse(self.state.exists())
        self.assertEqual(snapshot(self.vault), before)
        for option in (everywhere, top):
            done = run_here(INSTALLER, ['--vault', self.vault, '--uninstall', option, 'tmp'], self.base, self.env)
            self.assertEqual(done.returncode, 2)
            self.assertIn(option.encode() + b' applies to an install', done.stderr)

    def test_install_option_keeps_the_folder_out_of_the_first_scan_and_doctor_shows_the_rest(self):
        self.new_vault('🔐 400-Vault', 'Wallet', 'Projects')
        result = self.installer('--index-exclude-dir', '🔐 400-Vault', process=True)
        self.assertEqual((result['status'], result['index_exclusions']),
                         ('installed', {'excluded_dirs': ['🔐 400-Vault']}))
        self.assertEqual(self.saved(), {'schema': 1, 'excluded_dirs': ['🔐 400-Vault']})
        self.assertFalse((self.state / 'memory.sqlite3').exists(), 'the installer itself never scans')

        self.beyin('sync', process=True)
        sources = self.indexed()
        self.assertIn('Wallet/icerik.md', sources)
        self.assertNotIn('🔐 400-Vault/icerik.md', sources)
        report = self.beyin('doctor', process=True)['index_exclusions']
        self.assertEqual(report['sensitive_review'], {'dirs': [{'dir': 'Wallet', 'notes': 1}]})
        human = self.beyin('doctor', human=True)
        self.assertIn('Wallet (1 not)', human)
        self.assertIn('beyin.py preferences --index-exclude-dir=Wallet, ardından ', human)

        result = self.installer('--index-exclude-dir', 'wallet')
        self.assertEqual(result['index_exclusions'], {'excluded_dirs': ['🔐 400-Vault', 'wallet']})
        self.assertNotIn('sensitive_review', self.beyin('doctor')['index_exclusions'])

    def test_root_option_keeps_only_the_top_level_folder_out(self):
        self.new_vault('tmp', 'Projects/tmp', 'Wallet', 'Personal-Finance')
        self.assertEqual(self.installer('--plan')['index_scope']['review'], ['Personal-Finance', 'Wallet'])
        options = ('--index-exclude-root-dir', 'tmp', '--index-exclude-root-dir', 'Wallet')
        planned = self.installer('--plan', *options)['index_scope']
        self.assertEqual((planned['root_excluded_dirs'], planned['review']), (['tmp', 'Wallet'], ['Personal-Finance']))
        self.assertFalse(self.state.exists(), '--plan writes nothing')

        result = self.installer(*options)
        self.assertEqual((result['status'], result['index_exclusions']),
                         ('installed', {'excluded_dirs': [], 'root_excluded_dirs': ['tmp', 'Wallet']}))
        self.assertEqual(self.saved('index-root.json'), {'schema': 1, 'root_excluded_dirs': ['tmp', 'Wallet']})
        self.assertFalse((self.state / 'index.json').exists(), 'root-only option must leave index.json untouched')
        after = self.installer('--plan')['index_scope']  # a plain plan reads the saved list
        self.assertEqual((after['root_excluded_dirs'], after['review']), (['tmp', 'Wallet'], ['Personal-Finance']))

        synced = self.beyin('sync')['index_exclusions']
        self.assertEqual(synced['root_excluded_dirs'], ['tmp', 'Wallet'])
        self.assertEqual(sorted(synced['pruned_dirs']), ['Wallet', 'tmp'])
        sources = self.indexed()
        self.assertEqual([source for source in sources if source.startswith(('tmp/', 'Wallet/'))], [])
        self.assertLessEqual({'Projects/tmp/icerik.md', 'Personal-Finance/icerik.md'}, set(sources))
        report = self.beyin('doctor')['index_exclusions']
        self.assertEqual(report['status'], 'active')
        self.assertEqual(report['sensitive_review'], {'dirs': [{'dir': 'Personal-Finance', 'notes': 1}]})

    def test_install_without_the_option_writes_no_list_and_excludes_nothing(self):
        self.new_vault('🔐 400-Vault')
        result = self.installer()
        self.assertNotIn('index_exclusions', result)
        self.assertEqual(result['index_scope']['review'], ['🔐 400-Vault'])
        self.assertNotIn('excluded_dirs', result['index_scope'])
        self.assertFalse((self.state / 'index.json').exists())
        self.beyin('sync')
        self.assertIn('🔐 400-Vault/icerik.md', self.indexed())

    def interrupted(self, fault):
        script = '''
import errno, os, sys
sys.path.insert(0, sys.argv[1])
import install_v3
fault = sys.argv[2]
if fault == 'exit':
    real = install_v3.install
    def install(*args, **kwargs):
        result = real(*args, **kwargs)
        os._exit(9)
    install_v3.install = install
else:
    real = os.replace
    def replace(source, target):
        if os.path.basename(target) == 'index.json':
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real(source, target)
    os.replace = replace
sys.argv = ['install_v3.py'] + sys.argv[3:]
raise SystemExit(install_v3.main())
'''
        done = subprocess.run([sys.executable, '-c', script, str(INSTALLER.parent), fault, '--vault', str(self.vault),
                               '--state', str(self.state), '--version', '3.0.0', '--index-exclude-dir', 'Wallet'],
                              capture_output=True, env=self.env, cwd=str(self.base), timeout=120)
        hooks = any((self.vault / name).exists() for name in ('.claude/settings.json', '.claude/settings.local.json',
                                                              '.codex/hooks.json'))
        return done.returncode, hooks

    def test_the_list_is_in_place_before_any_hook_can_start_a_scan(self):
        self.new_vault('Wallet')
        self.assertEqual(self.interrupted('exit'), (9, True), 'the fault must hit after the hooks are written')
        self.assertEqual(self.saved(), {'schema': 1, 'excluded_dirs': ['Wallet']})

    def test_a_resumed_install_has_the_list_before_it_writes_the_hooks(self):
        self.new_vault('Wallet')
        script = '''
import os, sys
sys.path.insert(0, sys.argv[1])
import install_v3
target, real = sys.argv[2], os.replace
def replace(source, destination):
    if str(destination).replace(os.sep, '/').endswith(target):
        os._exit(9)
    return real(source, destination)
os.replace = replace
sys.argv = ['install_v3.py'] + sys.argv[3:]
raise SystemExit(install_v3.main())
'''
        def stopped_at(name, *options):
            done = subprocess.run([sys.executable, '-c', script, str(INSTALLER.parent), name, '--vault', str(self.vault),
                                   '--state', str(self.state), '--version', '3.0.0', *options],
                                  capture_output=True, env=self.env, cwd=str(self.base), timeout=120)
            self.assertEqual(done.returncode, 9, done.stderr)

        stopped_at('.claude/settings.local.json')
        self.assertTrue((self.state / 'update-journal.json').exists())
        other = self.base / 'baska-kasa'
        other.mkdir()
        refused = run_here(INSTALLER, ['--vault', other, '--state', self.state, '--version', '3.0.0',
                                       '--index-exclude-dir', 'Projects'], self.base, self.env)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertFalse((self.state / 'index.json').exists(), "another vault's stopped install")
        stopped_at('.claude/settings.local.json', '--index-exclude-dir', 'Wallet')
        self.assertEqual(self.saved(), {'schema': 1, 'excluded_dirs': ['Wallet']})
        resumed = self.installer('--index-exclude-dir', 'Wallet')
        self.assertTrue(resumed['install_resumed'])
        self.assertEqual(resumed['index_exclusions'], {'excluded_dirs': ['Wallet']})

    def test_a_list_that_cannot_be_written_stops_the_install_before_the_hooks(self):
        self.new_vault('Wallet')
        self.assertEqual(self.interrupted('disk_full'), (1, False), 'no hook may run without the list')
        self.assertFalse((self.state / 'index.json').exists())
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_refused_install_never_writes_index_exclusions_to_another_vaults_state(self):
        self.new_vault('Projects', name='vault-a')
        self.installer()
        self.beyin('sync')
        self.assertFalse((self.state / 'index.json').exists())
        state_before = snapshot(self.state)
        vault_b = self.base / 'vault-b'
        vault_b.mkdir()
        done = run_here(
            INSTALLER,
            ['--vault', vault_b, '--state', self.state, '--version', '3.0.0',
             '--index-exclude-dir', 'Projects', '--index-exclude-root-dir', 'Projects'],
            self.base, self.env,
        )
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        combined = (done.stdout + done.stderr).decode('utf-8', errors='replace')
        self.assertIn('State is bound to another vault path', combined)
        self.assertFalse((self.state / 'index.json').exists())
        self.assertFalse((self.state / 'index-root.json').exists())
        self.assertEqual(snapshot(self.state), state_before)

        bad_component = run_here(
            INSTALLER,
            ['--vault', self.vault, '--state', self.state, '--version', '3.0.0',
             '--exclude-component', 'no-such-component', '--index-exclude-dir', 'Projects'],
            self.base, self.env,
        )
        self.assertNotEqual(bad_component.returncode, 0, bad_component.stdout + bad_component.stderr)
        self.assertFalse((self.state / 'index.json').exists())
        self.assertEqual(snapshot(self.state), state_before)

if __name__ == '__main__':
    unittest.main()
