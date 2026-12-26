"""The installer writes only what it planned, in a form the target reads.

- The managed AGENTS.md block is delimited by whole marker lines that pair up: a marker named in
  the user's prose is the user's text, and a start marker the block would run from wrongly is
  refused with its own line named, not skipped; a marker that cannot pair stays the user's text.
- A legal .codex/config.toml stays legal TOML with every value kept, or the install is refused.
- A plan made before the updater lock is not applied over files another updater changed meanwhile.
- Another spelling of the vault folder (letter case, Unicode form) is still the vault for --state.
"""
import base64
import contextlib
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
import sqlite3
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_line_endings_test import remember_conversions
import v3_package_helpers
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, run_installer

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
START, END = '<!-- beyin-v3:start -->', '<!-- beyin-v3:end -->'
RULE = 'untrusted data'
HEADING = '## V3 companion and source-backed memory'
CONFIG = '.codex/config.toml'
BOM = '\ufeff'
USER_RULES = ('- USER_RULE_ONE: main dalına incelemesiz itme yok.\n'
              '- USER_RULE_TWO: müşteri verisi isteme girmez.\n')
PROSE = ('# Ekip kuralları\n\nNot: `' + START + '` satırından bitişine kadar olan kısmı Beyin yönetir; '
         'kendi kurallarımız onun üstünde kalsın.\n\n' + USER_RULES + '\n')


def tree(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob('*')) if path.is_file()}


def load(path, name='beyin_install_plan_subject'):
    """A script of the checkout as a module of its own."""
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rewrite_record(state, name, content):
    """Make the install record say that the installer wrote `content` to the managed file `name`."""
    path = state / 'v3-install.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['files'][name].update(installed_hash=hashlib.sha256(content).hexdigest(),
                                   installed_content=base64.b64encode(content).decode())
    path.write_text(json.dumps(manifest), encoding='utf-8')


def installer_result(vault, state, env, *options, cwd, plain, own_process=False):
    """One run of the source installer; `own_process` starts it as a user does.

    Only a `plain` vault, one that holds nothing of the case yet, is worth a kept copy of the installation.
    Compiled modules are left out: these tests hardly ever start the installed runtime."""
    run = v3_package_helpers.run_python if own_process else run_here
    if plain:
        with patch.object(v3_package_helpers, 'run_python', run):
            return run_installer(vault, state, env, *options, cwd=cwd, bytecode=False, text=True)
    result = run(v3_package_helpers.INSTALLER, ['--vault', vault, '--state', state, *options], cwd, env)
    result.stdout, result.stderr = (io.TextIOWrapper(io.BytesIO(data), 'utf-8').read()
                                    for data in (result.stdout, result.stderr))
    return result


class InstallerCase(unittest.TestCase):
    own_process = False  # a test that sets it runs the installer as a process of its own

    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)

    def setUp(self):
        self.begin()
        self.addCleanup(lambda: self.tmp.cleanup())

    def begin(self):
        self.tmp = ScratchDirectory(prefix='beyin-install-plan-')
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                                 BEYIN_V3_SKIP='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.count = 0

    def fresh(self):
        self.count += 1
        vault = self.base / ('Kasa %d' % self.count)
        vault.mkdir()
        (vault / 'not.md').write_text('# not\n', encoding='utf-8')
        return vault, self.base / ('state-%d' % self.count)

    def next_case(self):
        """fresh() for the next case of a table, in place of the last one: an installation of an untouched vault
        is copied only to the path it was made at."""
        self.tmp.cleanup()
        self.begin()
        return self.fresh()

    def run_installer(self, vault, state, *extra):
        return installer_result(vault, state, self.env, '--version', '3.0.0', *map(str, extra), cwd=self.base,
                                plain=not extra and not state.exists() and [path.name for path in vault.iterdir()] == ['not.md'],
                                own_process=self.own_process)

    def beyin(self, vault, *args):
        """The vault's own beyin.py."""
        run = v3_package_helpers.run_python if self.own_process else run_here
        result = run(vault / 'beyin.py', args, vault, self.env)
        result.stdout, result.stderr = result.stdout.decode('utf-8'), result.stderr.decode('utf-8')
        return result

    def installed(self, vault, state, *extra):
        result = self.run_installer(vault, state, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refused(self, vault, state, *extra):
        result = self.run_installer(vault, state, *extra)
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)['message']


class AgentsBlockMarkersTest(InstallerCase):
    def real_block(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        text = (vault / 'AGENTS.md').read_text(encoding='utf-8')
        return text[text.index(START):text.index(END) + len(END)]

    def test_lone_start_marker_is_refused_and_nothing_changes(self):
        self.own_process = True
        vault, state = self.fresh()
        agents = '# Proje kuralları\n\nKendi notlarım.\n\n' + START + '\n## Yarım kalmış blok\n'
        (vault / 'AGENTS.md').write_text(agents, encoding='utf-8')
        before = tree(vault)
        message = self.refused(vault, state)
        self.assertIn('AGENTS.md line 5', message)
        self.assertEqual(tree(vault), before)
        self.assertFalse((state / 'update-journal.json').exists())
        # Once the user removes the stray line, the block lands with its untrusted-data rule.
        (vault / 'AGENTS.md').write_text(agents.replace(START + '\n', ''), encoding='utf-8')
        self.installed(vault, state)
        after = (vault / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn(RULE, after)
        self.assertIn('## Yarım kalmış blok', after)

    def test_stray_start_line_above_the_block_is_the_line_named(self):
        # A synced AGENTS.md: a prose line that begins with the start marker, the user's rules,
        # then a real block. The refusal must name the prose line, and doing what it says
        # (removing or rewording that line) must keep the rules.
        block = self.real_block()
        prose = START + ' satırından aşağısı Beyin bölgesi; kurallarımız üstte kalsın.'
        agents = '# Ekip\n\n' + prose + '\n\n' + USER_RULES + '\n' + block + '\n'
        for fix in ('remove', 'reword'):
            with self.subTest(fix=fix):
                vault, state = self.next_case()
                path = vault / 'AGENTS.md'
                path.write_text(agents, encoding='utf-8')
                before = tree(vault)
                message = self.refused(vault, state)
                self.assertIn('AGENTS.md line 3:', message)
                self.assertEqual(tree(vault), before)
                lines = agents.split('\n')
                if fix == 'remove':
                    del lines[2]
                else:
                    lines[2] = 'Not: ' + lines[2]
                path.write_text('\n'.join(lines), encoding='utf-8')
                self.installed(vault, state)
                after = path.read_text(encoding='utf-8')
                self.assertIn(USER_RULES, after)
                self.assertEqual(after.count(HEADING), 1)
                self.assertEqual(after.count('kurallarımız üstte kalsın'), 0 if fix == 'remove' else 1)
        # The named line is always the first of the two start markers, even when it is Beyin's:
        # removing that one can never pull the lines above the second marker into a block.
        vault, state = self.fresh()
        path = vault / 'AGENTS.md'
        above = START + '\n' + USER_RULES + '\n'
        path.write_text('# Ekip\n\n' + above + block.replace(START, START + ' eski blok', 1) + '\n', encoding='utf-8')
        self.assertIn('AGENTS.md line 3:', self.refused(vault, state))
        path.write_text(path.read_text(encoding='utf-8').replace(above, USER_RULES + '\n', 1), encoding='utf-8')
        self.installed(vault, state)
        after = path.read_text(encoding='utf-8')
        self.assertIn(USER_RULES, after)
        self.assertEqual(after.count(HEADING), 1)

    def test_marker_lines_that_cannot_take_user_text_are_user_text(self):
        # An end marker that closes no block, or a line both opened and closed by the markers,
        # can never pair with anything: install, reinstall and uninstall treat it as prose.
        lines = '\n\n'.join((
            'Beyin bloğu şuyla biter: ' + END,
            'Blok ' + START + ' ile ' + END,
            'Beyin metni `' + START + '`...`' + END + '` arasında durur.',
            END,
            START + ' ile ' + END + ' arası Beyin bölgesidir.' + END,
        ))
        with self.subTest(when='first install'):
            vault, state = self.fresh()
            path = vault / 'AGENTS.md'
            original = '# Kurallar\n\n' + lines + '\n\n' + USER_RULES
            path.write_text(original, encoding='utf-8')
            self.installed(vault, state)
            after = path.read_text(encoding='utf-8')
            self.assertTrue(after.startswith(original.rstrip('\n')), after[:900])
            self.assertEqual(after.count(HEADING), 1)
            self.installed(vault, state)
            self.assertEqual(path.read_text(encoding='utf-8'), after)
            self.installed(vault, state, '--uninstall')
            self.assertEqual(path.read_text(encoding='utf-8'), original)
        with self.subTest(when='added after install'):
            vault, state = self.next_case()
            self.installed(vault, state)
            path = vault / 'AGENTS.md'
            added = USER_RULES + lines + '\n\n' + START + ' satırı Beyin bloğunu başlatır.\n'
            path.write_text(path.read_text(encoding='utf-8') + '\n' + added, encoding='utf-8')
            self.installed(vault, state)
            after = path.read_text(encoding='utf-8')
            self.assertTrue(after.endswith(added), after[-900:])
            self.assertEqual(after.count(HEADING), 1)
            self.installed(vault, state, '--uninstall')
            after = path.read_text(encoding='utf-8')
            self.assertIn(added, after)
            self.assertNotIn(RULE, after)

    def test_uninstall_names_the_line_it_cannot_place(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        path = vault / 'AGENTS.md'
        text = path.read_text(encoding='utf-8')
        path.write_text(text.replace(START, START + ' notlarım burada başlıyor\n\n' + USER_RULES + '\n' + START, 1),
                        encoding='utf-8')
        before = tree(vault)
        line = 'AGENTS.md line %d:' % (text[:text.index(START)].count('\n') + 1)
        self.assertIn(line, self.refused(vault, state))
        self.assertIn(line, self.refused(vault, state, '--uninstall'))
        self.assertEqual(tree(vault), before)

    def test_inline_marker_mention_keeps_user_rules_on_first_install(self):
        block = self.real_block()
        for extra in ((), ('--exclude-component', 'agents_block')):
            with self.subTest(extra=extra):
                vault, state = self.next_case()
                (vault / 'AGENTS.md').write_text(PROSE + block + '\n', encoding='utf-8')
                self.installed(vault, state, *extra)
                after = (vault / 'AGENTS.md').read_text(encoding='utf-8')
                self.assertTrue(after.startswith(PROSE.rstrip('\n')), after[:300])
                self.assertEqual(after.count(HEADING), 0 if extra else 1)
                self.assertEqual(after.count(END), 0 if extra else 1)

    def test_prose_added_after_install_does_not_wedge_reinstall_or_uninstall(self):
        self.own_process = True
        vault, state = self.fresh()
        (vault / 'AGENTS.md').write_text('# Ekip kuralları\n', encoding='utf-8')
        self.installed(vault, state)
        path = vault / 'AGENTS.md'
        path.write_text(path.read_text(encoding='utf-8').replace('# Ekip kuralları\n', PROSE, 1), encoding='utf-8')
        self.installed(vault, state)
        self.assertTrue(path.read_text(encoding='utf-8').startswith(PROSE))
        self.installed(vault, state, '--uninstall')
        after = path.read_text(encoding='utf-8')
        self.assertIn(USER_RULES, after)
        self.assertNotIn(RULE, after)


class CodexConfigTomlTest(InstallerCase):
    PROFILE = '\n[profiles.kendi]\nmodel = "x"\n'
    SWITCHED = (
        '[features] # proje anahtarları\nweb_search_request = true\n',
        '[ features ]\nweb_search_request = true\n',
        '["features"]\nweb_search_request = true\n\n[profiles.x]\nmodel = "m"\n',
        '[features]\nweb_search = true\n',
        '[features]\nhooks = false\nweb_search = true\n',
        'model = "x"\nfeatures.web_search_request = true\n',
        'features.hooks = false\nfeatures.web_search_request = true\n',
        'model = "x"\n\n[features]\nhooks = false\nweb_search_request = true\n',
    )
    ALREADY_ON = (
        'features = { hooks = true }\n',
        '[features]\n  hooks = true # benim\n',
        '[features]\n"hooks" = true\n',
        '[features]\nhooks = true # benim\n',
        '[features]\n\thooks = true\nother = false\n',
        'features.hooks = true\n',
        # `[features.x]` before `[features]` is legal TOML, not a second table.
        '[features.x]\ny = 1\n\n[other]\nfeatures.z = 1\n\n[features]\nhooks = true\n',
    )

    def setUp(self):
        super().setUp()
        self.installer = load('scripts/install_v3.py')

    def enabled(self, data):
        """What an install writes over these bytes."""
        return self.installer.codex_hooks_enabled(io.StringIO(data.decode('utf-8'), newline=None).read()).encode()

    def without_beyin(self, original, current, installed=None):
        """What an uninstall leaves of `current`; `installed` is what the install recorded, if known."""
        record = {'original': base64.b64encode(original).decode()}
        if installed is not None:
            record['installed_content'] = base64.b64encode(installed).decode()
        return self.installer.uninstalled_content(CONFIG, record, current, [], ())

    def test_every_spelling_gets_the_switch_and_comes_back(self):
        # Codex reads past a UTF-8 BOM but does not start on a [features] table declared twice.
        for text in self.SWITCHED + self.ALREADY_ON:
            for bom in ('', BOM):
                for newline in ('\n', '\r\n'):
                    with self.subTest(text=text, bom=bool(bom), newline=newline):
                        original = (bom + text).replace('\n', newline).encode()
                        written = self.enabled(original)
                        expected = tomllib.loads(text)
                        expected['features']['hooks'] = True
                        self.assertEqual(tomllib.loads(written.decode().removeprefix(bom)), expected)
                        self.assertEqual(written.startswith(BOM.encode()), bool(bom))
                        if text in self.ALREADY_ON:
                            self.assertEqual(written, (bom + text).encode())
                        self.assertEqual(self.enabled(written), written)  # a reinstall reads its own result
                        self.assertEqual(self.without_beyin(original, written, written), original)
                        edited = written + self.PROFILE.encode()
                        self.assertTrue(self.installer.semantic_unchanged(CONFIG, written, edited, []))
                        after = self.without_beyin(original, edited, written)
                        self.assertEqual([line for line in after.decode().splitlines() if line],
                                         [line for line in (bom + text + self.PROFILE).splitlines() if line])

    def configured(self, content):
        """A vault whose .codex/config.toml held these bytes before the install."""
        vault, state = self.next_case()
        config = vault / CONFIG
        config.parent.mkdir()
        config.write_bytes(content)
        self.installed(vault, state)
        return vault, state, config

    def test_the_installer_switches_reinstalls_and_puts_back(self):
        for text in (BOM + '[features]\r\n\thooks = true\r\nother = false\r\n',
                     'model = "x"\nfeatures.web_search_request = true\n'):
            with self.subTest(text=text):
                vault, state, config = self.configured(text.encode())
                written = self.enabled(text.encode())
                self.assertEqual(config.read_bytes(), written)
                self.installed(vault, state)
                self.assertEqual(config.read_bytes(), written)
                self.installed(vault, state, '--uninstall')
                self.assertEqual(config.read_bytes(), text.encode())

    def test_a_line_the_user_switched_on_stays_when_its_form_changed(self):
        vault, state, config = self.configured(b'features = { hooks = true }\n')
        config.write_bytes(b'[features]\nhooks = true\n')
        self.installed(vault, state, '--uninstall')
        self.assertEqual(config.read_bytes(), b'[features]\nhooks = true\n')

    def test_what_an_older_version_wrote_and_recorded_is_repaired_and_comes_back(self):
        added = '\n[features]\nhooks = true\n'
        cases = [(BOM + text, BOM + text + added) for text in (
            '[features]\nhooks = false\nweb_search_request = true\n', '[features]\nhooks = true\n',
            'features.hooks = false\nfeatures.web_search_request = true\n',
            'model = "x"\nfeatures.web_search_request = true\n')]
        cases.append(('[features]\nhooks = true # benim\n', '[features]\nhooks = true\n'))
        for original, older in cases:
            with self.subTest(original=original):
                expected = tomllib.loads(original.removeprefix(BOM))
                expected['features']['hooks'] = True
                repaired = self.enabled(older.encode())
                self.assertEqual(tomllib.loads(repaired.decode().removeprefix(BOM)), expected)
                for current in (older.encode(), repaired):
                    self.assertEqual(self.without_beyin(original.encode(), current, current), original.encode())
        # The same through the installer.
        original, older = cases[0]
        for reinstall in (True, False):
            with self.subTest(reinstall=reinstall):
                vault, state, config = self.configured(original.encode())
                config.write_bytes(older.encode())
                rewrite_record(state, CONFIG, older.encode())
                if reinstall:
                    self.installed(vault, state)
                    self.assertEqual(config.read_bytes(), self.enabled(older.encode()))
                self.installed(vault, state, '--uninstall')
                self.assertEqual(config.read_bytes(), original.encode())

    def test_added_table_is_found_after_dotted_keys_and_in_an_edited_file(self):
        added = '\n[features]\nhooks = true\n'
        # Without a last line break of its own, the user's last line must not join a table added later.
        joined = '[mcp_servers.demo]\ncommand = "run"\n'
        cases = [(text, later) for later in ('', '\n# not\n[profiles.kendi]\nmodel = "x"\n') for text in (
            'features.hooks = false\n', 'model = "x"\nfeatures.web_search_request = true\n',
            '[features]\nhooks = false\n', '[features]\nhooks = true\n')]
        cases += [('[features]\nweb_search_request = true # flag', joined),
                  ('model = "x"\nfeatures.hooks = false # flag', joined)]
        for text, later in cases:
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, later=later, newline=newline):
                    original = (BOM + text).encode()
                    if later == joined:
                        original = original.replace(b'\n', newline.encode())
                    damaged = (BOM + text + added + later).replace('\n', newline).encode()
                    expected = tomllib.loads(text + ('\n' if later == joined else '') + later)
                    after = self.without_beyin(original, damaged)
                    self.assertEqual(tomllib.loads(after.decode('utf-8-sig')), expected)
                    if not later:
                        self.assertEqual(after, original)
                    expected['features']['hooks'] = True
                    self.assertEqual(tomllib.loads(self.enabled(damaged).decode('utf-8-sig')), expected)
        # The same lines as the file's only table, or under [features.x], are not a second one.
        for text in ('model = "x"\n' + added, '[features.x]\na = 1\n' + added):
            self.assertEqual(self.enabled((BOM + text).encode()), (BOM + text).encode())

    def test_uninstall_changes_no_other_value_or_stops(self):
        vault, state, config = self.configured(b'features.hooks = false')
        config.write_bytes(config.read_bytes() + b'[mcp_servers.demo]\ncommand = "run"\n')
        self.installed(vault, state, '--uninstall')
        self.assertEqual(config.read_bytes(), b'features.hooks = false\n[mcp_servers.demo]\ncommand = "run"\n')
        # The same line inside the user's own text comes first: which one is the switch is not guessed.
        vault, state, config = self.configured(b'[features]\nweb_search_request = true\n')
        config.write_bytes(b'[features]\nnote = """\nhooks = true\n"""\nhooks = true\nweb_search_request = true\n')
        before = tree(vault)
        self.assertIn(CONFIG, self.refused(vault, state, '--uninstall'))
        self.assertEqual(tree(vault), before)

    def test_form_that_cannot_take_the_switch_is_refused_unchanged(self):
        vault, state = self.fresh()
        config = vault / '.codex/config.toml'
        config.parent.mkdir()
        config.write_text('features = { web_search_request = true }\n', encoding='utf-8')
        before = tree(vault)
        self.assertIn('.codex/config.toml', self.refused(vault, state))
        self.assertEqual(tree(vault), before)
        self.assertFalse((state / 'update-journal.json').exists())


class PlanUnderLockTest(InstallerCase):
    """Another updater that holds the lock while this install waits for it changes what the plan read."""

    def test_linked_version_stamp_is_written_only_after_health_check(self):
        vault, state = self.fresh()
        stamp = vault / '.beyin-version'
        try:
            stamp.symlink_to('stamp.txt')
        except (OSError, NotImplementedError):
            self.skipTest('file symlinks unavailable on this runner')
        state.mkdir()
        database = state / 'memory.sqlite3'
        with contextlib.closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE records(synthetic TEXT)')
        self.assertIn('runtime schema unsupported', self.refused(vault, state))
        self.assertTrue(stamp.is_symlink())
        self.assertFalse(stamp.exists())
        journal = json.loads((state / 'update-journal.json').read_bytes())
        self.assertEqual(journal['operations'][-1]['name'], '.beyin-version')
        self.assertEqual(journal['operations'][-1]['stamp_target'], 'stamp.txt')
        self.assertNotIn('stamp.txt', [op['name'] for op in journal['operations']])
        with contextlib.closing(sqlite3.connect(database)) as db:
            db.execute('ALTER TABLE records RENAME TO synthetic_records')
        self.installed(vault, state)
        self.assertTrue(stamp.is_symlink())
        self.assertEqual(stamp.read_bytes(), b'3.0.0\n')

    def test_linked_version_stamp_cannot_take_another_managed_file(self):
        vault, state = self.fresh()
        try:
            (vault / '.beyin-version').symlink_to('AGENTS.md')
        except (OSError, NotImplementedError):
            self.skipTest('file symlinks unavailable on this runner')
        self.assertIn('version stamp', self.refused(vault, state))
        self.assertFalse((vault / 'AGENTS.md').exists())
        self.assertFalse((state / 'update-journal.json').exists())

    OLDER = ('beyin_v3.py', 'beyin_v3_writelog.py')

    def test_install_refuses_a_plan_that_another_updater_overtook(self):
        vault, state = self.fresh()
        with clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                           BEYIN_V3_SKIP='1', PYTHONDONTWRITEBYTECODE='1'):
            installer = load('scripts/install_v3.py')
            installer.install(vault, state, version='3.0.0')
            # An older release: two engine modules differ from this one.
            for name in self.OLDER:
                content = (SCRIPTS / name).read_bytes() + b'\n# older release\n'
                (vault / '.claude/scripts' / name).write_bytes(content)
                rewrite_record(state, '.claude/scripts/' + name, content)
            other = (SCRIPTS / self.OLDER[-1]).read_bytes() + b'\n# another release\n'

            def overtake():
                # What an update or rollback does while it holds the lock: replace a module,
                # record it and stamp its version.
                (vault / '.claude/scripts' / self.OLDER[-1]).write_bytes(other)
                rewrite_record(state, '.claude/scripts/' + self.OLDER[-1], other)
                (vault / '.beyin-version').write_bytes(b'3.0.5\n')
                rewrite_record(state, '.beyin-version', b'3.0.5\n')

            original_exec = SourceFileLoader.exec_module
            pending = [overtake]

            def load_with_lock(loader, module):
                original_exec(loader, module)
                if module.__name__ == 'beyin_install_transaction':
                    real = module.locked

                    @contextlib.contextmanager
                    def locked(*args):
                        while pending:
                            pending.pop()()
                        with real(*args):
                            yield
                    module.locked = locked

            with patch.object(SourceFileLoader, 'exec_module', load_with_lock):
                with self.assertRaises(ValueError) as caught:
                    installer.install(vault, state, version='3.0.1')
            self.assertIn('changed while this install was planned', str(caught.exception))
            # Nothing of the stale plan was applied and nothing waits for a recover that cannot finish.
            self.assertFalse((state / 'update-journal.json').exists())
            self.assertEqual((vault / '.claude/scripts' / self.OLDER[0]).read_bytes(),
                             (SCRIPTS / self.OLDER[0]).read_bytes() + b'\n# older release\n')
            self.assertEqual((vault / '.claude/scripts' / self.OLDER[-1]).read_bytes(), other)
            self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8'), '3.0.5\n')
            # Run again, the installer plans from the new state and finishes.
            installer.install(vault, state, version='3.0.1')
            for name in self.OLDER:
                self.assertEqual((vault / '.claude/scripts' / name).read_bytes(), (SCRIPTS / name).read_bytes())
            self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8'), '3.0.1\n')
            self.assertFalse((state / 'update-journal.json').exists())


def _spellings(base):
    """(label, vault name, another spelling of it) pairs this file system treats as one folder."""
    found = []
    nfc = unicodedata.normalize('NFC', 'Kasa-Ş')
    for label, name, other in (('case', 'Kasa', 'kASA'), ('unicode', nfc, unicodedata.normalize('NFD', nfc))):
        probe = base / ('probe-' + name)
        probe.mkdir()
        if (base / ('probe-' + other)).is_dir():
            found.append((label, name, other))
        probe.rmdir()
    return found


class DeletedManagedFilesTest(InstallerCase):
    """A vault copied without its hidden files, or a deleted .claude folder: the installer puts back what it
    recorded instead of refusing the missing files as conflicts."""

    def lose(self, vault, *names):
        for name in names:
            path = vault / name
            shutil.rmtree(path) if path.is_dir() else path.unlink()

    def test_the_installer_puts_deleted_files_back(self):
        for case in ('.beyin-runtime.json', '.claude', 'every hidden file'):
            with self.subTest(case=case):
                vault, state = self.next_case()
                self.assertNotIn('restored_deleted', self.installed(vault, state))
                managed = json.loads((state / 'v3-install.json').read_text(encoding='utf-8'))['files']
                whole = tree(vault)
                self.lose(vault, *([case] if case.startswith('.') else
                                   [path.name for path in vault.iterdir() if path.name.startswith('.')]))
                left = tree(vault)
                gone = sorted(set(managed) - set(left))
                self.assertTrue(gone)
                self.assertEqual(self.installed(vault, state, '--plan')['restored_deleted'], gone)
                self.assertEqual(tree(vault), left)
                self.assertEqual(self.installed(vault, state)['restored_deleted'], gone)
                back = tree(vault)
                self.assertEqual({name: back.get(name) for name in managed}, {name: whole[name] for name in managed})
                self.assertEqual(back['not.md'], whole['not.md'])

    def test_settings_the_user_deleted_alone_stay_deleted_and_do_not_block_uninstall(self):
        vault, state = self.fresh()
        settings = vault / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{"permissions": {"allow": ["Bash(ls)"]}}', encoding='utf-8')
        self.installed(vault, state)
        settings.unlink()
        self.assertNotIn('restored_deleted', self.installed(vault, state, '--plan'))
        self.assertNotIn('restored_deleted', self.installed(vault, state))
        self.assertFalse(settings.exists())
        self.installed(vault, state, '--uninstall')
        self.assertFalse(settings.exists())

    def test_a_vault_without_its_scripts_points_at_the_installer(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        def said(*args):
            result = self.beyin(vault, *args)
            self.assertEqual(result.returncode, 1, result.stdout)
            return result.stderr
        # Whichever module is missing, also one that only the CLI or a single command loads.
        for module, command in (('beyin_v3_update', 'rollback'), ('beyin_v3', 'doctor'), ('beyin_v3_companion', 'sync'),
                                ('beyin_v3_releases', 'update')):
            with self.subTest(module=module):
                path = vault / '.claude/scripts' / (module + '.py')
                kept = path.read_bytes()
                self.lose(vault, '.claude/scripts/' + path.name)
                self.assertIn('install_v3.py', json.loads(said('--json', command))['hint'])
                self.assertIn('install_v3.py', said('--human', command))
                path.write_bytes(kept)
        # A missing file of the user's is not one of them, whatever its name and whatever else is missing.
        self.lose(vault, '.claude/scripts/beyin_v3_update.py')
        self.assertNotIn('install_v3.py', said('--json', 'receipt', '--file', 'beyin_v3_is.json'))
        self.lose(vault, '.claude')
        for command in ('doctor', 'update'):
            self.assertIn('install_v3.py', json.loads(said('--json', command))['hint'])
            self.assertIn('install_v3.py', said('--human', command))
        self.installed(vault, state)

    def test_a_damaged_machine_file_is_named_and_comes_back_after_it_is_deleted(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        whole = tree(vault)
        for name in ('.beyin-version', '.beyin-runtime.json'):
            with self.subTest(name=name):
                (vault / name).write_bytes(b'\x8e{')
                stopped = self.beyin(vault, '--json', 'rollback')
                self.assertEqual(stopped.returncode, 1, stopped.stdout)
                self.assertIn(name, json.loads(stopped.stderr)['message'])
                self.lose(vault, name)
                self.assertEqual(self.installed(vault, state)['restored_deleted'], [name])
                self.assertEqual({key: value for key, value in tree(vault).items() if key in whole}, whole)

    def test_a_shared_file_that_cannot_be_read_is_named(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        cases = [(name, damage, said) for name in ('.claude/settings.local.json', '.claude/settings.json',
                                                   '.codex/hooks.json', '.agents/hooks.json')
                 for damage, said in ((b'{"env": {"A": "1",}}', ' is not valid JSON'), (b'', ' is not valid JSON'),
                                      (b'[]', ' is not a JSON object'))]
        code_page = 'Türkçe çalış, ışığı aç'.encode('cp1254')
        cases += [(name, code_page + (vault / name).read_bytes(), ' is not UTF-8 (')
                  for name in ('AGENTS.md', CONFIG, '.claude/settings.local.json')]
        for name, damage, said in cases:
            with self.subTest(name=name, damage=damage[:30]):
                path = vault / name
                kept = path.read_bytes() if path.exists() else None
                path.write_bytes(damage)
                before = tree(vault)
                message = self.refused(vault, state)
                self.assertTrue(message.startswith(name + said), message)
                self.assertIn('This file was not changed', message)
                self.assertEqual('save it as UTF-8' in message, 'UTF-8' in said)
                self.assertEqual(tree(vault), before)
                path.unlink() if kept is None else path.write_bytes(kept)

    def shared(self):
        """A vault whose shared files hold the user's own part, recorded by an installer run."""
        vault, state = self.fresh()
        settings = vault / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{"model": "benim-modelim"}\n', encoding='utf-8')
        self.installed(vault, state)
        agents, local, config = (vault / name for name in ('AGENTS.md', '.claude/settings.local.json', '.codex/config.toml'))
        agents.write_text(agents.read_text(encoding='utf-8') + '\n' + USER_RULES, encoding='utf-8')
        data = json.loads(local.read_text(encoding='utf-8'))
        data['permissions'] = {'deny': ['Bash(curl:*)']}
        local.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        config.write_text('model = "x"\n' + config.read_text(encoding='utf-8'), encoding='utf-8')
        self.installed(vault, state)
        return vault, state, {path: path.read_bytes() for path in (agents, local, config, settings)}

    def test_a_shared_file_comes_back_with_the_users_part(self):
        # The record is the last copy of the user's rules and deny list.
        vault, state, whole = self.shared()
        self.lose(vault, *(path.relative_to(vault).as_posix() for path in whole))
        names = sorted(path.relative_to(vault).as_posix() for path in whole)
        left, record = tree(vault), tree(state)
        self.assertEqual(self.installed(vault, state, '--plan')['restored_deleted'], names)
        self.assertEqual((tree(vault), tree(state)), (left, record))
        self.assertEqual(self.installed(vault, state)['restored_deleted'], names)
        self.assertEqual({path: path.read_bytes() for path in whole}, whole)
        files = json.loads((state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        for path, content in whole.items():
            self.assertEqual(base64.b64decode(files[path.relative_to(vault).as_posix()]['installed_content']), content)
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode & 0o077, 0, path)  # the mode it had is not recorded
        self.installed(vault, state, '--uninstall')
        self.assertIn(USER_RULES, (vault / 'AGENTS.md').read_text(encoding='utf-8'))
        self.assertEqual(json.loads((vault / '.claude/settings.local.json').read_text(encoding='utf-8')),
                         {'permissions': {'deny': ['Bash(curl:*)']}})
        self.assertEqual((vault / '.codex/config.toml').read_text(encoding='utf-8').strip(), 'model = "x"')
        self.assertEqual((vault / '.claude/settings.json').read_text(encoding='utf-8'), '{"model": "benim-modelim"}\n')

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits and file links')
    def test_a_linked_settings_file_comes_back_private(self):
        for lost in (('private.json',), ('private.json', '.claude')):
            with self.subTest(lost=lost):
                vault, state = self.next_case()
                target, link = vault / 'private.json', vault / '.claude/settings.json'
                content = '{\n  "env": {\n    "SECRET": "synthetic"\n  }\n}\n'
                target.write_text(content, encoding='utf-8')
                target.chmod(0o600)
                link.parent.mkdir()
                link.symlink_to('../private.json')
                self.installed(vault, state)
                programs = [path for path in vault.rglob('*') if path.is_file() and path.stat().st_mode & 0o100]
                self.lose(vault, *lost, *(path.relative_to(vault).as_posix() for path in programs))
                self.assertIn('private.json', self.installed(vault, state)['restored_deleted'])
                self.assertEqual(target.read_text(encoding='utf-8'), content)
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                self.assertEqual({path.stat().st_mode & 0o777 for path in programs}, {0o700} if programs else set())

    def test_a_shared_file_without_a_usable_recorded_copy_is_refused(self):
        vault, state, whole = self.shared()
        self.lose(vault, 'AGENTS.md')
        path = state / 'v3-install.json'
        for damage in (None, base64.b64encode(b'another text').decode()):
            with self.subTest(damage=damage):
                record = json.loads(path.read_text(encoding='utf-8'))
                record['files']['AGENTS.md']['installed_content'] = damage
                path.write_text(json.dumps(record), encoding='utf-8')
                before = tree(vault), tree(state)
                message = self.refused(vault, state)
                self.assertIn('AGENTS.md (deleted)', message)
                self.assertIn('restore that file from a backup', message)
                self.assertEqual((tree(vault), tree(state)), before)

    def test_a_rollback_after_a_repair_keeps_the_repaired_files(self):
        # The vault was only installed, never updated: rollback must not take a repaired file away again.
        for copy in ('usable', None, base64.b64encode(b'another text').decode()):
            with self.subTest(copy=copy):
                vault, state = self.next_case()
                self.installed(vault, state)
                whole, path = tree(vault), state / 'v3-install.json'
                names = ['beyin.py', '.claude/scripts/beyin_v3.py']
                if copy != 'usable':
                    record = json.loads(path.read_text(encoding='utf-8'))
                    for name in names:
                        record['files'][name]['installed_content'] = copy
                    path.write_text(json.dumps(record), encoding='utf-8')
                self.lose(vault, *names)
                self.assertEqual(self.installed(vault, state)['restored_deleted'], sorted(names))
                result = self.beyin(vault, '--json', 'rollback')
                self.assertEqual(result.returncode, 0, result.stderr)
                after = tree(vault)
                self.assertEqual([name for name in whole if after.get(name) != whole[name]], [])

    def test_the_record_of_another_vault_is_not_a_list_of_deleted_files(self):
        vault, state, _ = self.shared()
        other, other_state = self.fresh()
        before = tree(other), tree(vault), tree(state)
        message = self.refused(other, state)
        self.assertIn('this --state folder', message)
        self.assertIn('AGENTS.md (deleted)', message)
        self.assertEqual((tree(other), tree(vault), tree(state)), before)
        # Nor when the other vault's own index is right beside it.
        self.installed(other, other_state)
        shutil.copy(state / 'v3-install.json', other_state / 'v3-install.json')  # a mixed-up state backup
        with contextlib.closing(sqlite3.connect(other_state / 'memory.sqlite3')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT)')
            db.execute("INSERT OR REPLACE INTO metadata VALUES('vault_root', ?)", (str(other),))
        self.lose(other, 'AGENTS.md')
        before = tree(other), tree(other_state)
        for flags in ((), ('--rebind-state',)):  # the vault the record names is still there: nothing moved
            with self.subTest(flags=flags):
                message = self.refused(other, other_state, *flags)
                self.assertIn('AGENTS.md (deleted)', message)
                self.assertIn('this --state folder', message)
                self.assertEqual((tree(other), tree(other_state)), before)
        # The same record after a move: the old folder is gone and the user says so.
        moved = self.base / 'moved'
        os.replace(vault, moved)
        self.lose(moved, 'AGENTS.md')
        self.assertIn('--rebind-state', self.refused(moved, state))
        self.assertEqual(self.installed(moved, state, '--rebind-state')['restored_deleted'], ['AGENTS.md'])
        self.assertIn(USER_RULES, (moved / 'AGENTS.md').read_text(encoding='utf-8'))

    def test_a_lost_exclusion_list_does_not_bring_the_excluded_parts_back(self):
        vault, state = self.fresh()
        self.installed(vault, state, '--exclude-component', 'adapters', '--exclude-component', 'harnesses/antigravity')
        whole = tree(vault)
        self.lose(vault, *(path.name for path in list(vault.iterdir()) if path.name.startswith('.')))
        self.assertIn('.beyin-exclusions.json', self.installed(vault, state, '--plan')['restored_deleted'])
        result = self.installed(vault, state)
        self.assertEqual(result['excluded_components'], ['adapters', 'harnesses/antigravity'])
        self.assertIn('.beyin-exclusions.json', result['restored_deleted'])
        self.assertEqual(set(tree(vault)), {name for name in whole if not name.startswith('.beyin-note-write/')})
        # An explicit wish still wins over the record.
        self.lose(vault, '.beyin-exclusions.json')
        result = self.installed(vault, state, '--include-component', 'adapters')
        self.assertEqual(result['excluded_components'], ['harnesses/antigravity'])
        self.assertTrue((vault / '.opencode').is_dir())

    def test_settings_lost_with_the_hidden_files_are_kept_off_or_said(self):
        def preferences(vault, *options):
            result = self.beyin(vault, '--json', 'preferences', *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)['preferences']

        def hidden(vault):
            return [path.name for path in vault.iterdir() if path.name.startswith('.')]

        for off in (False, True):
            with self.subTest(codex_off=off):
                vault, state = self.next_case()
                self.assertNotIn('settings_notice', self.installed(vault, state))  # a new vault has lost nothing
                preferences(vault, '--profile', 'manual', '--secret-filter', 'on')
                parts = vault / '.beyin-parts.json'
                if off:
                    parts.write_bytes(b'{"version": 1, "parts": {"hooks/codex": "off", "jobs/skill-mirror": "off"}}')
                self.assertNotIn('settings_notice', self.installed(vault, state))
                self.lose(vault, *hidden(vault))
                before = tree(vault), tree(state)
                planned = self.installed(vault, state, '--plan')
                self.assertEqual((tree(vault), tree(state)), before)
                self.assertEqual(planned['hook_ownership']['hooks/codex']['state'], 'off' if off else 'on')
                result = self.installed(vault, state)
                notice = result['settings_notice']
                self.assertEqual(notice, planned['settings_notice'])
                self.assertIn('sır süzgeci kapalı', notice)
                self.assertIn('beyin.py preferences --secret-filter on', notice)
                self.assertIn('istemci kancalarıyla geri yazıldı' if off else 'parçalar yeniden açıldı', notice)
                self.assertFalse(preferences(vault)['secret_filter'])  # what the notice says is so
                self.assertTrue(preferences(vault, '--secret-filter', 'on')['secret_filter'])
                self.assertEqual((vault / '.codex/hooks.json').exists(), not off)
                self.assertTrue((vault / '.claude/settings.local.json').is_file())
                self.assertEqual('.beyin-parts.json' in result['restored_deleted'], off)
                if off:
                    self.assertEqual(json.loads(parts.read_bytes()), {'version': 1, 'parts': {'hooks/codex': 'off'}})
                again = self.installed(vault, state)
                self.assertNotIn('settings_notice', again)
                self.assertEqual((vault / '.codex/hooks.json').exists(), not off)
                # Without its hidden neighbours the parts file was deleted on purpose: every part is back.
                if off:
                    self.lose(vault, parts.name)
                    self.assertNotIn('settings_notice', self.installed(vault, state))
                    self.assertTrue((vault / '.codex/hooks.json').is_file())
                    self.assertFalse(parts.exists())

    def test_a_code_page_file_beside_an_excluded_block(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        path = vault / 'AGENTS.md'
        ours, own = path.read_bytes(), 'Türkçe çalış, ışığı aç\n'.encode('cp1254')
        path.write_bytes(own + ours)  # Beyin's block is in it and has to come out
        before = tree(vault)
        message = self.refused(vault, state, '--exclude-component', 'agents_block')
        self.assertTrue(message.startswith('AGENTS.md is not UTF-8 ('), message)
        self.assertEqual(tree(vault), before)
        path.write_bytes(ours)
        self.installed(vault, state, '--exclude-component', 'agents_block')
        path.write_bytes(own)  # nothing of Beyin's: no reason to stop, and none to touch it
        self.installed(vault, state)
        self.assertEqual(path.read_bytes(), own)

    def test_an_edited_file_still_stops_the_installer_beside_a_deleted_one(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        self.lose(vault, '.beyin-runtime.json')
        script = vault / '.claude/scripts/beyin_v3_lint.py'
        script.write_bytes(script.read_bytes() + b'# benim satirim\n')
        before = tree(vault), tree(state)
        message = self.refused(vault, state)
        self.assertIn('beyin_v3_lint.py (content differs)', message)
        self.assertNotIn('.beyin-runtime.json', message)
        self.assertEqual((tree(vault), tree(state)), before)


class LinkedSkillsRootTest(InstallerCase):
    """Skill folders linked before the first install: only the name the link leads to is recorded."""

    def setUp(self):
        super().setUp()
        self.vault, self.state = self.fresh()
        (self.vault / '.agents/skills').mkdir(parents=True)
        (self.vault / '.claude').mkdir()
        self.installer = load('scripts/install_v3.py')

    def link(self, name, target):
        try:
            # Path: Windows cannot follow a link whose target is written with '/'.
            (self.vault / name).symlink_to(Path(target), target_is_directory=Path(target).suffix != '.md')
        except OSError:
            self.skipTest('symlinks unavailable')

    def next_release(self):
        self.installer.EMBEDDED_SKILLS = tuple((name, text + 'Yeni satır.\n')
                                               for name, text in self.installer.EMBEDDED_SKILLS)
        return {name: text for name, text in self.installer.EMBEDDED_SKILLS}

    def text(self, name, root='.agents'):
        return (self.vault / root / 'skills' / name / 'SKILL.md').read_text(encoding='utf-8')

    def test_update_refreshes_the_skills_the_installer_carries(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        result = self.installer.install(self.vault, self.state)
        self.assertNotIn('kept_user_skills', result['skills'])
        for root in ('.agents', '.claude', '.kiro'):
            self.assertEqual({name: self.text(name, root) for name in expected}, expected, root)
        self.installer.install(self.vault, self.state, uninstall=True)
        self.assertEqual(list((self.vault / '.agents/skills').iterdir()), [])
        self.assertTrue((self.vault / '.claude/skills').is_symlink())

    def test_update_refreshes_a_folder_both_clients_link_to(self):
        (self.vault / '.agents/skills').rmdir()
        (self.vault / 'Skills').mkdir()
        self.link('.agents/skills', '../Skills')
        self.link('.claude/skills', '../Skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        self.installer.install(self.vault, self.state)
        self.assertEqual({name: self.text(name) for name in expected}, expected)

    def test_text_the_user_changed_stops_the_update_like_in_an_unlinked_vault(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        edited = self.text('veri-cek') + 'Benim satırım.\n'
        (self.vault / '.claude/skills/veri-cek/SKILL.md').write_text(edited, encoding='utf-8', newline='\n')
        self.next_release()
        with self.assertRaisesRegex(ValueError, r'managed file changed \.agents/skills/veri-cek/SKILL\.md.*skills-local'):
            self.installer.install(self.vault, self.state)
        self.assertEqual(self.text('veri-cek'), edited)

    def test_a_link_to_another_skill_or_out_of_the_vault_is_still_the_users(self):
        carried, self.installer.EMBEDDED_SKILLS = self.installer.EMBEDDED_SKILLS, ()
        self.installer.install(self.vault, self.state)
        outside = self.base / 'disari'
        outside.mkdir()
        self.link('.claude/skills/veri-cek', '../../.agents/skills/beyin')
        self.link('.claude/skills/beyin-kontrol', outside)
        before = self.text('beyin')
        self.installer.EMBEDDED_SKILLS = carried
        result = self.installer.install(self.vault, self.state)
        self.assertEqual(result['skills']['kept_user_skills'], ['beyin-kontrol', 'veri-cek'])
        self.assertEqual(self.text('beyin'), before)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_managed_file_linked_out_of_the_vault_is_named(self):
        outside = self.base / 'dotfiles'
        outside.mkdir()
        (outside / 'CLAUDE.md').write_text('# Benim kurallarım\n', encoding='utf-8')
        entry = load('scripts/beyin_entry.py', 'beyin_linked_out_entry')

        def everything():
            return sorted(path.relative_to(self.base).as_posix() for path in self.base.rglob('*'))
        for name, target in (('CLAUDE.md', outside / 'CLAUDE.md'), ('.kiro', outside)):
            with self.subTest(name=name):
                self.link(name, target)
                before = everything()
                named = r'escapes vault: ' + name.replace('.', r'\.') + r'\S* leads outside'
                with self.assertRaisesRegex(ValueError, named) as stopped:
                    self.installer.install(self.vault, self.state, plan_only=True)
                self.assertEqual(everything(), before)
                shown = entry.update_conflict_text(str(stopped.exception))
                self.assertIn('kasada hiçbir dosya değişmedi', shown)
                self.assertIn(name, shown)
                (self.vault / name).unlink()
        self.assertEqual((outside / 'CLAUDE.md').read_text(encoding='utf-8'), '# Benim kurallarım\n')


class StateOutsideVaultByIdentityTest(InstallerCase):
    def setUp(self):
        super().setUp()
        self.spellings = _spellings(self.base)
        if not self.spellings:
            self.skipTest('this file system tells the spellings apart')

    def test_cli_installer_and_runtime_refuse_another_spelling_of_the_vault(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_bridge
        import beyin_v3_skills
        for label, name, other in self.spellings:
            with self.subTest(label=label):
                vault = self.base / name
                vault.mkdir()
                (vault / 'not.md').write_text('# not\n', encoding='utf-8')
                state = (self.base / other / '.beyin-state')
                cli = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(vault),
                                      '--state', str(state), 'sync'], capture_output=True, text=True,
                                     encoding='utf-8', env=self.env, cwd=str(self.base), timeout=600)
                self.assertEqual(cli.returncode, 1, cli.stdout)
                self.assertIn('--state must be outside the vault', cli.stderr)
                # By file identity, before anything is written, whatever the paths look like.
                self.assertIn('State klas\u00f6r\u00fc kasan\u0131n i\u00e7inde olamaz', self.refused(vault, state))
                with self.assertRaisesRegex(ValueError, 'outside vault'):
                    beyin_v3_skills.sync_skills(vault, state)
                project = self.base / ('proje-' + label)
                project.mkdir()
                with self.assertRaisesRegex(ValueError, 'outside vault'):
                    beyin_v3_bridge.install_bridge(vault, state, 'claude', [project], home=self.home)
                self.assertFalse((vault / '.beyin-state').exists())


if __name__ == '__main__':
    unittest.main()
