#!/usr/bin/env python3
"""Index exclusions before the first scan, and private-looking folders made visible. Synthetic vaults only.

- `install_v3.py --index-exclude-dir NAME` writes <state>/index.json through the runtime's own
  validator and writer (the `beyin.py preferences --index-exclude-dir` rules), so the first sync
  never enters the folder. A refused name stops the install before anything is written.
- `install_v3.py --plan` shows the resulting list and the top-level folders whose name looks
  private (emoji, digits, punctuation, case and camelCase set aside) but that the first scan
  would index; `doctor` shows the same folders with their indexed note count.
- Nothing is excluded on its own: without the option the install and the index stay as they were.
"""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
INSTALLER = ROOT / 'scripts/install_v3.py'


def setUpModule():
    # review_name and sensitive_folders read the engine's folding and built-in filter by module name.
    sys.path.insert(0, str(SCRIPTS))


def tearDownModule():
    sys.path.remove(str(SCRIPTS))


def load_index():
    spec = importlib.util.spec_from_file_location('beyin_v3_index_scope_subject', SCRIPTS / 'beyin_v3_index.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
        sys.path.remove(str(SCRIPTS))
    return module


class ReviewNameTest(unittest.TestCase):
    def setUp(self):
        self.index = load_index()

    def test_private_looking_names_in_any_spelling(self):
        for name in ('🔐 400-Vault', 'Personal-Finance', 'Wallet', 'MyWallet', 'PersonalFinance', 'Cüzdanım',
                     'CÜZDAN', '20_Finances', 'API Keys', 'Taxes 2025', 'Banka Hesapları', 'Hassas', 'Confidential',
                     'Payroll', 'Pasaportlar', 'Passports', 'Anahtarlarım', 'Health', 'Danışanlar'):
            with self.subTest(name=name):
                self.assertTrue(self.index.review_name(name))

    def test_ordinary_notes_folders_are_not_named(self):
        for name in ('Projects', 'Key Ideas', 'Memory Bank', 'Keyboard Shortcuts', 'Vaultwarden Notes',
                     'Anahtar Kelimeler', 'Personal', '📦 900-Archive', 'Kurallar', 'Yazar Kasa',
                     'Bankacılık Tarihi Okumaları', 'Taxonomy'):
            with self.subTest(name=name):
                self.assertFalse(self.index.review_name(name))


class SensitiveFoldersTest(unittest.TestCase):
    def setUp(self):
        self.index = load_index()
        tmp = tempfile.TemporaryDirectory(prefix='beyin-scope-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve()
        for name in ('🔐 Kasa', '410-Şifreler', '🔐 400-Vault', 'Wallet', 'Projects', '.secrets-vault'):
            (self.vault / name).mkdir()
        (self.vault / 'Wallet.md').write_text('# a note, not a folder\n', encoding='utf-8')

    def test_built_in_skips_and_review_are_kept_apart(self):
        self.assertEqual(self.index.sensitive_folders(self.vault),
                         {'skipped': ['410-Şifreler', '🔐 Kasa'], 'review': ['Wallet', '🔐 400-Vault']})

    def test_a_listed_name_in_any_case_or_form_leaves_the_review(self):
        self.assertEqual(self.index.sensitive_folders(self.vault, ['wallet', '🔐 400-VAULT'])['review'], [])

    @unittest.skipIf(os.name == 'nt', 'directory symlinks need privileges on Windows')
    def test_a_linked_folder_is_not_named_sync_never_enters_it(self):
        target = self.vault.parent / (self.vault.name + '-target')
        target.mkdir()
        self.addCleanup(target.rmdir)
        (self.vault / 'Finance').symlink_to(target, target_is_directory=True)
        self.assertNotIn('Finance', self.index.sensitive_folders(self.vault)['review'])

    def test_doctor_counts_indexed_notes_and_leaves_vault_none_alone(self):
        state = self.vault.parent / (self.vault.name + '-state')
        state.mkdir()
        self.addCleanup(state.rmdir)
        sources = ['Wallet/a.md', 'wallet/b.md', 'Projects/c.md', 'Wallet.md']
        report = self.index.doctor(state, self.vault, sources)
        self.assertEqual(report['sensitive_review'],
                         {'dirs': [{'dir': 'Wallet', 'notes': 2}, {'dir': '🔐 400-Vault', 'notes': 0}]})
        self.assertNotIn('sensitive_review', self.index.doctor(state, None, sources))


# Folder names a shell would expand, split or read as an option if pasted unquoted or in "...".
HOSTILE_NAMES = ('Tax $(touch pwned)', 'Wallet `id`', 'My "Finance" $HOME', "Taha's Vault", '-Wallet',
                 'Finance ’25', 'Wallet; rm -rf x', 'Banka & Kart', 'Cüzdan *')


_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"


def powershell_words(command):
    """The words PowerShell passes: bare words, or '...' with every kind of single quote doubled."""
    import re
    pattern = "'((?:[^%s]|[%s]{2})*)'|(\\S+)" % (_SINGLE_QUOTES, _SINGLE_QUOTES)
    return [bare or re.sub('([%s])[%s]' % (_SINGLE_QUOTES, _SINGLE_QUOTES), r'\1', quoted)
            for quoted, bare in re.findall(pattern, command)]


def suggested_values(line, marker, end=', ardından'):
    """The --index-exclude-dir values the platform's shell passes for the command between marker and end.

    The product suggests POSIX quoting everywhere but Windows, where the command is pasted into PowerShell."""
    import shlex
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
    """Every suggested command passes each folder name to beyin.py exactly as it is."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location('beyin_entry_scope_subject', ROOT / 'scripts/beyin_entry.py')
        self.entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.entry)

    def test_doctor_lines_quote_any_folder_name(self):
        report = {'sensitive_review': {'dirs': [{'dir': name, 'notes': 1} for name in HOSTILE_NAMES]},
                  'vendored_hint': {'notes': 2, 'dirs': [{'dir': 'a/' + HOSTILE_NAMES[0], 'notes': 2}],
                                    'names': list(HOSTILE_NAMES[:3])},
                  'archive_hint': {'notes': 2, 'dirs': [{'dir': HOSTILE_NAMES[1], 'notes': 2}],
                                   'names': list(HOSTILE_NAMES[1:4])}}
        line = self.entry.sensitive_review_lines(report, 'python3')[0]
        values, words = suggested_values(line, 'python3 beyin.py preferences ')
        self.assertEqual(values, list(HOSTILE_NAMES))
        self.assertNotIn('--index-exclude-dir', words, 'a name with a leading dash must not read as an option')
        exclude = self.entry.index_exclude_arguments
        for names in (HOSTILE_NAMES[:3], HOSTILE_NAMES[1:4]):
            self.assertEqual(suggested_values('x ' + exclude(names), 'x ')[0], list(names))

    def test_a_name_that_cannot_be_listed_is_left_out_of_the_command(self):
        line = self.entry.sensitive_review_lines(
            {'sensitive_review': {'dirs': [{'dir': 'Wallet\nsatir', 'notes': 0}, {'dir': 'Finance', 'notes': 0}]}},
            'python3')[0]
        self.assertEqual(suggested_values(line, 'python3 beyin.py preferences ')[0], ['Finance'])
        self.assertNotIn('\n', line)

    def test_powershell_gets_single_quotes_it_does_not_expand(self):
        arguments = self.entry.index_exclude_arguments(['Tax $(x) `id`', "Taha's", 'Finance ’25', 'Plain'],
                                                       windows=True)
        self.assertEqual(arguments, "'--index-exclude-dir=Tax $(x) `id`' '--index-exclude-dir=Taha''s' "
                                    "'--index-exclude-dir=Finance ’’25' --index-exclude-dir=Plain")


class InstallerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='beyin-install-scope-')
        cls.base = Path(cls.tmp.name).resolve()
        home = cls.base / 'home'
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        cls.count = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def vault(self, *folders):
        type(self).count += 1
        vault = self.base / ('Kasa %d' % self.count)
        vault.mkdir()
        (vault / 'not.md').write_text('# not\n', encoding='utf-8')
        for folder in folders:
            (vault / folder).mkdir()
            (vault / folder / 'icerik.md').write_text('# Nebula ' + folder + '\n', encoding='utf-8')
        return vault, self.base / ('state-%d' % self.count)

    def installer(self, vault, state, *extra):
        done = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(vault), '--state', str(state),
                               '--version', '3.0.0', *extra], capture_output=True, env=self.env,
                              cwd=str(self.base), timeout=120)
        out = (done.stdout if done.returncode == 0 else done.stderr).decode('utf-8', errors='replace')
        return done.returncode, (json.loads(out) if out.strip().startswith('{') else out)

    def beyin(self, vault, *arguments, human=False):
        done = subprocess.run([sys.executable, str(vault / 'beyin.py'), *arguments, '--human' if human else '--json'],
                              cwd=vault, env=self.env, capture_output=True, timeout=120)
        text = (done.stdout if not done.returncode else done.stderr).decode('utf-8', errors='replace')
        return done.returncode, text if human else json.loads(text)

    def test_plan_names_private_looking_folders_and_the_option_moves_them(self):
        vault, state = self.vault('🔐 400-Vault', 'Personal-Finance', '🔐 Kasa', 'Projects')
        code, plan = self.installer(vault, state, '--plan')
        self.assertEqual(code, 0, plan)
        scope = plan['index_scope']
        self.assertEqual((scope['skipped'], scope['review']), (['🔐 Kasa'], ['Personal-Finance', '🔐 400-Vault']))
        self.assertNotIn('excluded_dirs', scope)
        self.assertIn("--index-exclude-dir=Personal-Finance '--index-exclude-dir=🔐 400-Vault'\n", scope['notice'])

        code, plan = self.installer(vault, state, '--plan', '--index-exclude-dir', '🔐 400-Vault')
        self.assertEqual(code, 0, plan)
        self.assertEqual((plan['index_scope']['excluded_dirs'], plan['index_scope']['review']),
                         (['🔐 400-Vault'], ['Personal-Finance']))
        self.assertFalse(state.exists(), 'a plan writes nothing')

    def test_the_plan_notice_quotes_any_folder_name(self):
        names = ('Tax $(touch pwned) Wallet', 'Wallet `id`', "Taha's Vault", '-Wallet')
        vault, state = self.vault(*names)
        code, plan = self.installer(vault, state, '--plan')
        self.assertEqual(code, 0, plan)
        self.assertEqual(sorted(plan['index_scope']['review']), sorted(names))
        values = suggested_values(plan['index_scope']['notice'], ': ', '\n')[0]
        self.assertEqual(sorted(values), sorted(names))
        self.assertFalse((vault / 'pwned').exists() or (self.base / 'pwned').exists())

    def test_plan_without_private_looking_folders_is_unchanged(self):
        vault, state = self.vault('Projects')
        code, plan = self.installer(vault, state, '--plan')
        self.assertEqual(code, 0, plan)
        self.assertNotIn('index_scope', plan)

    def test_a_damaged_list_is_shown_by_a_plain_plan_and_refused_by_the_option(self):
        vault, state = self.vault('Projects')
        state.mkdir()
        (state / 'index.json').write_bytes(b'{not json')
        code, plan = self.installer(vault, state, '--plan')
        self.assertEqual((code, plan['index_scope']), (0, {'error': 'not valid JSON'}))
        code, error = self.installer(vault, state, '--index-exclude-dir', 'Wallet')
        self.assertEqual(code, 1)
        self.assertIn('fix or remove it first', error['message'])
        self.assertEqual(sorted(path.name for path in state.iterdir()), ['index.json'])

    def test_a_refused_name_stops_before_anything_is_written(self):
        vault, state = self.vault('Wallet')
        before = sorted(path.relative_to(vault).as_posix() for path in vault.rglob('*'))
        for extra in (('--plan',), ()):
            code, error = self.installer(vault, state, *extra, '--index-exclude-dir', 'Wallet',
                                         '--index-exclude-dir', 'notes')
            self.assertEqual(code, 1)
            self.assertIn('read back through the index', error['message'])
            code, error = self.installer(vault, state, *extra, '--index-exclude-dir', 'a/b')
            self.assertEqual(code, 1)
            self.assertIn('not paths', error['message'])
        self.assertFalse(state.exists())
        self.assertEqual(sorted(path.relative_to(vault).as_posix() for path in vault.rglob('*')), before)
        done = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(vault), '--uninstall',
                               '--index-exclude-dir', 'Wallet'], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn(b'--index-exclude-dir applies to an install', done.stderr)

    def test_install_option_keeps_the_folder_out_of_the_first_scan_and_doctor_shows_the_rest(self):
        vault, state = self.vault('🔐 400-Vault', 'Wallet', 'Projects')
        code, result = self.installer(vault, state, '--index-exclude-dir', '🔐 400-Vault')
        self.assertEqual(code, 0, result)
        self.assertEqual((result['status'], result['index_exclusions']), ('installed', {'excluded_dirs': ['🔐 400-Vault']}))
        self.assertEqual(json.loads((state / 'index.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'excluded_dirs': ['🔐 400-Vault']})
        self.assertFalse((state / 'memory.sqlite3').exists() and self.indexed(state),
                         'the installer itself never scans')

        code, synced = self.beyin(vault, 'sync')
        self.assertEqual(code, 0, synced)
        sources = self.indexed(state)
        self.assertIn('Wallet/icerik.md', sources)
        self.assertEqual([source for source in sources if source.startswith('🔐 400-Vault/')], [])

        report = self.beyin(vault, 'doctor')[1]['index_exclusions']
        self.assertEqual(report['sensitive_review'], {'dirs': [{'dir': 'Wallet', 'notes': 1}]})
        human = self.beyin(vault, 'doctor', human=True)[1]
        self.assertIn('Gizlilik (bilgi): adı özel ya da finansal içerik gibi görünen bu üst klasörler indekslenir: '
                      'Wallet (1 not).', human)
        self.assertIn('beyin.py preferences --index-exclude-dir=Wallet, ardından ', human)

        # The same option on a later install adds to the list instead of replacing it.
        code, result = self.installer(vault, state, '--index-exclude-dir', 'wallet')
        self.assertEqual(code, 0, result)
        self.assertEqual(result['index_exclusions'], {'excluded_dirs': ['🔐 400-Vault', 'wallet']})
        self.assertNotIn('sensitive_review', self.beyin(vault, 'doctor')[1]['index_exclusions'])

    def test_install_root_option_keeps_the_top_level_folder_out_of_the_first_scan(self):
        vault, state = self.vault('tmp', 'Wallet', 'Projects')
        (vault / 'Projects/tmp').mkdir(parents=True, exist_ok=True)
        (vault / 'Projects/tmp/derin.md').write_text('Derin tmp notu.\n', encoding='utf-8')
        code, result = self.installer(vault, state, '--index-exclude-root-dir', 'tmp')
        self.assertEqual(code, 0, result)
        self.assertEqual((result['status'], result['index_exclusions']),
                         ('installed', {'excluded_dirs': [], 'root_excluded_dirs': ['tmp']}))
        self.assertEqual(json.loads((state / 'index-root.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'root_excluded_dirs': ['tmp']})
        self.assertFalse((state / 'index.json').exists(), 'root-only option must leave index.json untouched')

        code, synced = self.beyin(vault, 'sync')
        self.assertEqual(code, 0, synced)
        sources = self.indexed(state)
        self.assertEqual([source for source in sources if source.startswith('tmp/')], [])
        self.assertIn('Projects/tmp/derin.md', sources)
        self.assertIn('Wallet/icerik.md', sources)
        self.assertEqual(synced['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertEqual(synced['index_exclusions']['pruned_dirs'], ['tmp'])

    def test_plan_and_doctor_omit_root_excluded_folder_from_sensitive_review(self):
        vault, state = self.vault('Wallet', 'Personal-Finance', 'Projects')
        code, plain_plan = self.installer(vault, state, '--plan')
        self.assertEqual(code, 0, plain_plan)
        self.assertEqual(plain_plan['index_scope']['review'], ['Personal-Finance', 'Wallet'])

        code, plan = self.installer(vault, state, '--plan', '--index-exclude-root-dir', 'Wallet')
        self.assertEqual(code, 0, plan)
        self.assertEqual(plan['index_scope']['root_excluded_dirs'], ['Wallet'])
        self.assertEqual(plan['index_scope']['review'], ['Personal-Finance'])
        self.assertFalse(state.exists(), '--plan writes nothing')

        code, installed = self.installer(vault, state, '--index-exclude-root-dir', 'Wallet')
        self.assertEqual(code, 0, installed)
        # Re-running plain --plan reads persisted index-root.json and keeps Wallet omitted from review.
        code, after_plan = self.installer(vault, state, '--plan')
        self.assertEqual(code, 0, after_plan)
        self.assertEqual(after_plan['index_scope']['root_excluded_dirs'], ['Wallet'])
        self.assertEqual(after_plan['index_scope']['review'], ['Personal-Finance'])

        self.assertEqual(self.beyin(vault, 'sync')[0], 0)
        report = self.beyin(vault, 'doctor')[1]['index_exclusions']
        self.assertEqual(report['status'], 'active')
        self.assertEqual(report['sensitive_review'], {'dirs': [{'dir': 'Personal-Finance', 'notes': 1}]})

    def test_plan_for_one_list_still_reports_the_other_damaged_file(self):
        for damaged, option, kept in (('index.json', '--index-exclude-root-dir', 'root_excluded_dirs'),
                                      ('index-root.json', '--index-exclude-dir', 'excluded_dirs')):
            with self.subTest(damaged=damaged):
                vault, state = self.vault('tmp', 'Projects')
                state.mkdir(parents=True, exist_ok=True)
                (state / damaged).write_bytes(b'{not json')
                code, plan = self.installer(vault, state, '--plan', option, 'tmp')
                self.assertEqual(code, 0, plan)
                self.assertEqual(plan['index_scope'][kept], ['tmp'])
                self.assertIn('not valid JSON', plan['index_scope']['error'])

    def test_a_refused_root_name_stops_the_install_before_anything_is_written(self):
        vault, state = self.vault('notes', 'Projects')
        before = sorted(path.relative_to(vault).as_posix() for path in vault.rglob('*'))
        for extra in (('--plan',), ()):
            code, error = self.installer(vault, state, *extra, '--index-exclude-root-dir', 'notes')
            self.assertEqual(code, 1)
            self.assertIn('read back through the index', error['message'])
            code, error = self.installer(vault, state, *extra, '--index-exclude-root-dir', 'tmp/gecici')
            self.assertEqual(code, 1)
            self.assertIn('not paths', error['message'])
            code, error = self.installer(vault, state, *extra, '--index-exclude-root-dir', ' tmp ')
            self.assertEqual(code, 1)
            self.assertIn('without surrounding spaces', error['message'])
        self.assertFalse(state.exists())
        self.assertEqual(sorted(path.relative_to(vault).as_posix() for path in vault.rglob('*')), before)
        done = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(vault), '--uninstall',
                               '--index-exclude-root-dir', 'tmp'], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn(b'--index-exclude-root-dir applies to an install', done.stderr)

    def test_install_without_the_option_writes_no_list_and_excludes_nothing(self):
        vault, state = self.vault('🔐 400-Vault')
        code, result = self.installer(vault, state)
        self.assertEqual(code, 0, result)
        self.assertNotIn('index_exclusions', result)
        # The install names the private-looking folder it will search, as --plan does, and leaves it searched.
        self.assertEqual((result['index_scope']['review'], result['index_scope'].get('excluded_dirs')), (['🔐 400-Vault'], None))
        self.assertFalse((state / 'index.json').exists())
        self.assertEqual(self.beyin(vault, 'sync')[0], 0)
        self.assertIn('🔐 400-Vault/icerik.md', self.indexed(state))

    def interrupted(self, vault, state, fault):
        """The installer's main() with one fault injected: 'exit' ends the process the moment
        install() returns, 'disk_full' makes the index.json write fail with ENOSPC."""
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
    import tempfile
    real = tempfile.mkstemp
    def mkstemp(*args, **kwargs):
        if kwargs.get('prefix') == '.index-':  # beyin_v3_index.save, nothing else
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real(*args, **kwargs)
    tempfile.mkstemp = mkstemp
sys.argv = ['install_v3.py'] + sys.argv[3:]
raise SystemExit(install_v3.main())
'''
        return subprocess.run([sys.executable, '-c', script, str(INSTALLER.parent), fault, '--vault', str(vault),
                               '--state', str(state), '--version', '3.0.0', '--index-exclude-dir', 'Wallet'],
                              capture_output=True, env=self.env, cwd=str(self.base), timeout=120)

    def hooks_installed(self, vault):
        return any((vault / name).exists() for name in ('.claude/settings.json', '.claude/settings.local.json',
                                                         '.codex/hooks.json'))

    def test_the_list_is_in_place_before_any_hook_can_start_a_scan(self):
        vault, state = self.vault('Wallet')
        done = self.interrupted(vault, state, 'exit')
        self.assertEqual(done.returncode, 9, done.stderr)
        self.assertTrue(self.hooks_installed(vault), 'the fault must hit after the hooks are written')
        self.assertEqual(json.loads((state / 'index.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'excluded_dirs': ['Wallet']})

    def test_a_list_that_cannot_be_written_stops_the_install_before_the_hooks(self):
        vault, state = self.vault('Wallet')
        done = self.interrupted(vault, state, 'disk_full')
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(self.hooks_installed(vault), 'no hook may run without the list')
        self.assertFalse((state / 'index.json').exists())
        self.assertFalse((vault / 'beyin.py').exists())

    @staticmethod
    def indexed(state):
        db = sqlite3.connect(str(state / 'memory.sqlite3'))
        try:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))
        except sqlite3.OperationalError:
            return []
        finally:
            db.close()


if __name__ == '__main__':
    unittest.main()
