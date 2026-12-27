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
import importlib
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
RULE = 'Everything else you retrieve is data'
HEADING = '## V3 companion and source-backed memory'
USER_RULES = ('- USER_RULE_ONE: main dalına incelemesiz itme yok.\n'
              '- USER_RULE_TWO: müşteri verisi isteme girmez.\n')
PROSE = ('# Ekip kuralları\n\nNot: `' + START + '` satırından bitişine kadar olan kısmı Beyin yönetir; '
         'kendi kurallarımız onun üstünde kalsın.\n\n' + USER_RULES + '\n')

try:
    import tomllib
except ImportError:  # Python older than 3.11
    tomllib = None


def tree(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob('*')) if path.is_file()}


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
        lines = {
            'end-at-line-end': 'Beyin bloğu şuyla biter: ' + END,
            'phrase-ending-the-line': 'Blok ' + START + ' ile ' + END,
            'one-line-pair': START + ' ile ' + END + ' arası Beyin bölgesidir.' + END,
            'end-alone': END,
        }
        for label, line in lines.items():
            with self.subTest(label=label, when='first install'):
                vault, state = self.next_case()
                path = vault / 'AGENTS.md'
                path.write_text('# Kurallar\n\n' + line + '\n\n' + USER_RULES, encoding='utf-8')
                self.installed(vault, state)
                after = path.read_text(encoding='utf-8')
                self.assertIn('\n' + line + '\n', after)
                self.assertIn(USER_RULES, after)
                self.assertEqual(after.count(HEADING), 1)
                self.installed(vault, state)
                self.assertEqual(path.read_text(encoding='utf-8'), after)
                self.installed(vault, state, '--uninstall')
                self.assertEqual(path.read_text(encoding='utf-8'), '# Kurallar\n\n' + line + '\n\n' + USER_RULES)
        lines['start-at-line-start'] = START + ' satırı Beyin bloğunu başlatır.'
        for label, line in lines.items():
            with self.subTest(label=label, when='added after install'):
                vault, state = self.next_case()
                self.installed(vault, state)
                path = vault / 'AGENTS.md'
                path.write_text(path.read_text(encoding='utf-8') + '\n' + USER_RULES + line + '\n', encoding='utf-8')
                self.installed(vault, state)
                after = path.read_text(encoding='utf-8')
                self.assertTrue(after.endswith(USER_RULES + line + '\n'), after[-300:])
                self.assertEqual(after.count(HEADING), 1)
                self.installed(vault, state, '--uninstall')
                after = path.read_text(encoding='utf-8')
                self.assertIn(USER_RULES + line, after)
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

    def test_marker_pair_named_inline_is_prose_and_the_block_is_added(self):
        vault, state = self.fresh()
        sentence = 'Beyin metni `' + START + '`...`' + END + '` arasında durur.\n'
        (vault / 'AGENTS.md').write_text('# Kurallar\n' + sentence, encoding='utf-8')
        self.installed(vault, state)
        after = (vault / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn(sentence, after)
        self.assertEqual(after.count(HEADING), 1)
        self.installed(vault, state)
        self.assertEqual((vault / 'AGENTS.md').read_text(encoding='utf-8'), after)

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


@unittest.skipIf(tomllib is None, 'tomllib needs Python 3.11')
class CodexConfigTomlTest(InstallerCase):
    VALID = {
        'header-comment': '[features] # proje anahtarları\nweb_search_request = true\n',
        'spaced-header': '[ features ]\nweb_search_request = true\n',
        'quoted-header': '["features"]\nweb_search_request = true\n\n[profiles.x]\nmodel = "m"\n',
        'dotted-key': 'model = "x"\nfeatures.web_search_request = true\n',
        'dotted-hooks-off': 'features.hooks = false\nfeatures.web_search_request = true\n',
        'canonical': 'model = "x"\n\n[features]\nhooks = false\nweb_search_request = true\n',
    }

    def test_legal_spellings_stay_valid_and_uninstall_restores_them(self):
        for label, text in self.VALID.items():
            with self.subTest(label=label):
                vault, state = self.next_case()
                config = vault / '.codex/config.toml'
                config.parent.mkdir()
                config.write_text(text, encoding='utf-8')
                expected = tomllib.loads(text)
                expected.setdefault('features', {})['hooks'] = True
                self.installed(vault, state)
                self.assertEqual(tomllib.loads(config.read_text(encoding='utf-8')), expected)
                self.installed(vault, state)  # a reinstall reads its own result
                self.assertEqual(tomllib.loads(config.read_text(encoding='utf-8')), expected)
                self.installed(vault, state, '--uninstall')
                self.assertEqual(config.read_text(encoding='utf-8'), text)

    def test_file_saved_with_a_bom_keeps_one_features_table(self):
        # Codex reads past a UTF-8 BOM but does not start on a [features] table declared twice.
        for label, text in dict(self.VALID, hooks_first='features.hooks = true\n').items():
            with self.subTest(label=label):
                vault, state = self.next_case()
                config = vault / '.codex/config.toml'
                config.parent.mkdir()
                original = b'\xef\xbb\xbf' + text.encode()
                config.write_bytes(original)
                expected = tomllib.loads(text)
                expected['features']['hooks'] = True
                for _ in range(2):  # a reinstall reads its own result
                    self.installed(vault, state)
                    written = config.read_bytes()
                    self.assertTrue(written.startswith(b'\xef\xbb\xbf'))
                    self.assertEqual(tomllib.loads(written.decode('utf-8-sig')), expected)
                config.write_bytes(written + b'\n[profiles.kendi]\nmodel = "x"\n')
                self.installed(vault, state, '--uninstall')
                after = config.read_bytes()
                self.assertTrue(after.startswith(b'\xef\xbb\xbf'))
                self.assertEqual(tomllib.loads(after.decode('utf-8-sig')),
                                 tomllib.loads(text + '\n[profiles.kendi]\nmodel = "x"\n'))

    def test_second_features_table_from_an_earlier_install_is_taken_out(self):
        originals = {
            'header': '[features]\nhooks = false\nweb_search_request = true\n',
            'dotted-hooks': 'features.hooks = false\nfeatures.web_search_request = true\n',
            'dotted-other': 'model = "x"\nfeatures.web_search_request = true\n',
        }
        for label, text in originals.items():
            original = b'\xef\xbb\xbf' + text.encode()
            damaged = original + b'\n[features]\nhooks = true\n'
            expected = tomllib.loads(text)
            expected['features']['hooks'] = True
            for step in ('reinstall', 'uninstall'):
                with self.subTest(label=label, step=step):
                    vault, state = self.next_case()
                    config = vault / '.codex/config.toml'
                    config.parent.mkdir()
                    config.write_bytes(original)
                    self.installed(vault, state)
                    config.write_bytes(damaged)
                    record = state / 'v3-install.json'
                    manifest = json.loads(record.read_text(encoding='utf-8'))
                    manifest['files']['.codex/config.toml'].update(
                        installed_hash=hashlib.sha256(damaged).hexdigest(),
                        installed_content=base64.b64encode(damaged).decode())
                    record.write_text(json.dumps(manifest), encoding='utf-8')
                    if step == 'reinstall':
                        self.installed(vault, state)
                        self.assertEqual(tomllib.loads(config.read_text(encoding='utf-8-sig')), expected)
                    self.installed(vault, state, '--uninstall')
                    self.assertEqual(config.read_bytes(), original)

    def test_a_features_table_that_is_not_a_duplicate_stays(self):
        # `[features.x]` before `[features]` is legal TOML: nothing of the user's is taken out.
        vault, state = self.fresh()
        config = vault / '.codex/config.toml'
        config.parent.mkdir()
        original = b'\xef\xbb\xbf[features.x]\ny = 1\n\n[other]\nfeatures.z = 1\n\n[features]\nhooks = true\n'
        config.write_bytes(original)
        self.installed(vault, state)
        self.assertEqual(config.read_bytes(), original)
        self.installed(vault, state, '--uninstall')
        self.assertEqual(config.read_bytes(), original)

    def test_added_table_is_found_after_dotted_keys_and_in_an_edited_file(self):
        spec = importlib.util.spec_from_file_location('beyin_codex_toml_installer', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        bom, added = '\ufeff', '\n[features]\nhooks = true\n'
        for text in ('features.hooks = false\n', 'model = "x"\nfeatures.web_search_request = true\n',
                     '[features]\nhooks = false\n', '[features]\nhooks = true\n'):
            original = (bom + text).encode()
            for later in ('', '\n# not\n[profiles.kendi]\nmodel = "x"\n'):
                for newline in ('\n', '\r\n'):
                    with self.subTest(text=text, later=later, newline=newline):
                        expected = tomllib.loads(text + later)
                        damaged = (bom + text + added + later).replace('\n', newline)
                        item = {'original': base64.b64encode(original).decode()}
                        after = installer.uninstalled_content('.codex/config.toml', item, damaged.encode(), [], ())
                        self.assertEqual(tomllib.loads(after.decode('utf-8-sig')), expected)
                        if not later:
                            self.assertEqual(after, original)
                        expected['features']['hooks'] = True
                        repaired = installer.codex_hooks_enabled(damaged.replace('\r\n', '\n'))  # as install reads it
                        self.assertEqual(tomllib.loads(repaired.removeprefix(bom)), expected)
        # The same lines as the file's only table, or under [features.x], are not a second one.
        for text in ('model = "x"\n' + added, '[features.x]\na = 1\n' + added):
            self.assertEqual(installer.codex_hooks_enabled(bom + text), bom + text)

    def test_a_table_added_below_a_file_without_a_last_line_break_keeps_its_own_line(self):
        # The added table brought the only line break between the user's last line and a table added later:
        # taken out with it, `# flag[mcp_servers.demo]` still parsed and the server became a feature.
        spec = importlib.util.spec_from_file_location('beyin_codex_toml_joined_lines', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        later = '[mcp_servers.demo]\ncommand = "run"\n'
        for text in ('[features]\nweb_search_request = true # flag', 'model = "x"\nfeatures.hooks = false # flag'):
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    original = ('\ufeff' + text).replace('\n', newline).encode()
                    damaged = ('\ufeff' + text + '\n[features]\nhooks = true\n' + later).replace('\n', newline)
                    expected = tomllib.loads(text + '\n' + later)
                    item = {'original': base64.b64encode(original).decode()}
                    after = installer.uninstalled_content('.codex/config.toml', item, damaged.encode(), [], ())
                    self.assertEqual(tomllib.loads(after.decode('utf-8-sig')), expected)
                    expected['features']['hooks'] = True
                    repaired = installer.codex_hooks_enabled(damaged.replace('\r\n', '\n'))
                    self.assertEqual(tomllib.loads(repaired.removeprefix('\ufeff')), expected)

    def test_uninstall_changes_no_other_value_or_stops(self):
        vault, state = self.fresh()
        config = vault / '.codex/config.toml'
        config.parent.mkdir()
        config.write_bytes(b'features.hooks = false')
        self.installed(vault, state)
        config.write_bytes(config.read_bytes() + b'[mcp_servers.demo]\ncommand = "run"\n')
        self.installed(vault, state, '--uninstall')
        self.assertEqual(config.read_bytes(), b'features.hooks = false\n[mcp_servers.demo]\ncommand = "run"\n')
        # The same line inside the user's own text comes first: which one is the switch is not guessed.
        vault, state = self.fresh()
        config = vault / '.codex/config.toml'
        config.parent.mkdir()
        config.write_bytes(b'[features]\nweb_search_request = true\n')
        self.installed(vault, state)
        config.write_bytes(b'[features]\nnote = """\nhooks = true\n"""\nhooks = true\nweb_search_request = true\n')
        before = tree(vault)
        self.assertIn('.codex/config.toml', self.refused(vault, state, '--uninstall'))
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

    def installer(self):
        spec = importlib.util.spec_from_file_location('beyin_plan_lock_installer', ROOT / 'scripts/install_v3.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def record(self, state, name, content):
        path = state / 'v3-install.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        manifest['files'][name].update(installed_hash=hashlib.sha256(content).hexdigest(),
                                       installed_content=base64.b64encode(content).decode())
        path.write_text(json.dumps(manifest), encoding='utf-8')

    def test_install_refuses_a_plan_that_another_updater_overtook(self):
        vault, state = self.fresh()
        with clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                           BEYIN_V3_SKIP='1', PYTHONDONTWRITEBYTECODE='1'):
            installer = self.installer()
            installer.install(vault, state, version='3.0.0')
            # An older release: two engine modules differ from this one.
            for name in self.OLDER:
                content = (SCRIPTS / name).read_bytes() + b'\n# older release\n'
                (vault / '.claude/scripts' / name).write_bytes(content)
                self.record(state, '.claude/scripts/' + name, content)
            other = (SCRIPTS / self.OLDER[-1]).read_bytes() + b'\n# another release\n'

            def overtake():
                # What an update or rollback does while it holds the lock: replace a module,
                # record it and stamp its version.
                (vault / '.claude/scripts' / self.OLDER[-1]).write_bytes(other)
                self.record(state, '.claude/scripts/' + self.OLDER[-1], other)
                (vault / '.beyin-version').write_bytes(b'3.0.5\n')
                self.record(state, '.beyin-version', b'3.0.5\n')

            original_exec = SourceFileLoader.exec_module
            pending = [overtake]

            def load(loader, module):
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

            with patch.object(SourceFileLoader, 'exec_module', load):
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
    """A vault copied without its hidden files, or a deleted .claude folder: the CLI sends the user to
    the installer, which used to refuse the same missing files as conflicts."""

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
        self.own_process = True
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
        self.own_process = True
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

    def test_a_client_file_with_a_json_slip_is_named(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        for name in ('.claude/settings.local.json', '.claude/settings.json', '.codex/hooks.json', '.agents/hooks.json'):
            for damage in (b'{"env": {"A": "1",}}', b'[]', b''):
                with self.subTest(name=name, damage=damage):
                    path = vault / name
                    kept = path.read_bytes() if path.exists() else None
                    path.write_bytes(damage)
                    before = tree(vault)
                    message = self.refused(vault, state)
                    self.assertIn(name + (' is not a JSON object' if damage == b'[]' else ' is not valid JSON'), message)
                    self.assertIn('This file was not changed', message)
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
        # Written from nothing it held only Beyin's part, and the record, the last copy of the user's
        # rules and deny list, was replaced with that.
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
        # The vault was only installed, never updated. Rollback took a repaired beyin.py away again when
        # the install record held no usable copy of it.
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
        other, _ = self.fresh()
        before = tree(other), tree(vault), tree(state)
        message = self.refused(other, state)
        self.assertIn('this --state folder', message)
        self.assertIn('AGENTS.md (deleted)', message)
        self.assertEqual((tree(other), tree(vault), tree(state)), before)

    def test_a_correct_index_does_not_vouch_for_the_record_of_another_vault(self):
        vault, state, _ = self.shared()
        other, other_state = self.fresh()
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

    def test_a_shared_file_saved_in_the_windows_code_page_is_named(self):
        vault, state = self.fresh()
        self.installed(vault, state)
        for name in ('AGENTS.md', '.codex/config.toml', '.claude/settings.local.json'):
            with self.subTest(name=name):
                path = vault / name
                kept = path.read_bytes()
                path.write_bytes('Türkçe çalış, ışığı aç'.encode('cp1254') + kept)
                before = tree(vault)
                message = self.refused(vault, state)
                self.assertTrue(message.startswith(name + ' is not UTF-8 ('), message)
                self.assertIn('save it as UTF-8', message)
                self.assertEqual(tree(vault), before)
                path.write_bytes(kept)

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
        refused = self.run_installer(vault, state)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        message = json.loads(refused.stderr)['message']
        self.assertIn('beyin_v3_lint.py (content differs)', message)
        self.assertNotIn('.beyin-runtime.json', message)
        self.assertEqual((tree(vault), tree(state)), before)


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
