"""Uninstall takes out only what V3 manages. Text the user added to a managed file stays, also after a
reinstall or update recorded that text as installed content of a file V3 created."""
import base64
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_install_plan_integrity_test import BOM, CONFIG, ROOT, InstallerCase, load, tree
from v3_package_helpers import build_package, isolated_env, run_python

INSTALLER = ROOT / 'scripts/install_v3.py'
NOTE = 'Kullanıcının kendi notu: kurulumdan sonra eklendi ve korunmalı.\n'
RULES = '# Kurallarım\nUSER_RULE_SENTINEL: yalnız benim.\n'
CLAUDE = '# Claude kurallarım\nBu dosya kendi talimatlarını taşır.\n'
IMPORT = '@AGENTS.md\n'
SETTINGS, LOCAL, CODEX_HOOKS, AGY_HOOKS = ('.claude/settings.json', '.claude/settings.local.json',
                                           '.codex/hooks.json', '.agents/hooks.json')
CREATED = ('AGENTS.md', 'CLAUDE.md', LOCAL, CODEX_HOOKS, AGY_HOOKS, CONFIG)
CONFLICT = 'Uninstall conflict: managed file changed; preserve and reconcile '
OWN_HOOK = {'type': 'command', 'command': 'echo kendi-hook'}
OWN_GROUP = {'hooks': [OWN_HOOK]}
PROFILE = '\n[profiles.kendi]\nmodel = "x"\n'
AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0


class UninstallCase(InstallerCase):
    def setUp(self):
        super().setUp()
        self.vault, self.state = self.fresh()

    def new_vault(self):
        self.vault, self.state = self.next_case()

    def run_cli(self, script, *args):
        """The installer runs here; anything else, or all of it under own_process, is a real process."""
        run = run_here if script == INSTALLER and not self.own_process else run_python
        result = run(script, args, self.vault, self.env)
        result.stdout, result.stderr = result.stdout.decode('utf-8'), result.stderr.decode('utf-8')
        return result

    def ok(self, script, *args):
        result = self.run_cli(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, *extra):
        return self.installed(self.vault, self.state, *extra)

    def uninstall(self):
        return self.install('--uninstall')

    def uninstall_conflict(self):
        return self.refused(self.vault, self.state, '--uninstall')

    def path(self, name):
        return self.vault / name

    def append(self, name, text):
        self.path(name).write_bytes(self.path(name).read_bytes() + text.encode('utf-8'))

    def seed(self, name, text):
        self.path(name).parent.mkdir(parents=True, exist_ok=True)
        self.path(name).write_bytes(text.encode('utf-8'))
        return text.encode('utf-8')

    def read_json(self, name):
        return json.loads(self.path(name).read_text(encoding='utf-8'))

    def edit_json(self, name, change):
        data = self.read_json(name)
        change(data)
        self.path(name).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')

    def record(self, name):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files'][name]


class UninstallKeepsUserTextTest(UninstallCase):
    def refresh(self, via):
        """Run the step that rewrites the install record over the user's edit."""
        if via == 'reinstall':
            self.install()
        elif via == 'update':
            package = self.base / 'upgrade.zip'
            if not package.exists():
                build_package(package, '3.0.3', self.env)
            self.assertEqual(self.ok(self.vault / 'beyin.py', 'update', '--package', package)['version'], '3.0.3')

    def test_created_files_keep_what_the_user_added(self):
        for via in ('none', 'reinstall', 'update'):
            with self.subTest(via=via):
                self.new_vault()
                self.install()
                self.assertIsNone(self.record('AGENTS.md')['original'])
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    self.append(name, NOTE)
                self.append(CONFIG, PROFILE)
                self.edit_json(LOCAL, lambda data: data.setdefault('permissions', {'allow': ['Bash(git status)']}))
                self.edit_json(CODEX_HOOKS, lambda data: data['hooks']['SessionStart'].append(OWN_GROUP))
                self.edit_json(AGY_HOOKS, lambda data: data.update(kendi={'Stop': [OWN_HOOK]}))
                self.refresh(via)
                if via != 'none':
                    # The record now claims the user's text as V3's own, in a file V3 created.
                    for name in ('AGENTS.md', 'CLAUDE.md'):
                        record = self.record(name)
                        self.assertIsNone(record['original'])
                        self.assertIn(NOTE, base64.b64decode(record['installed_content']).decode('utf-8'))
                result = self.uninstall()
                self.assertEqual(self.path('AGENTS.md').read_text(encoding='utf-8'), NOTE)
                # The import line written with the file stays: the user's text may rely on it.
                self.assertEqual(self.path('CLAUDE.md').read_text(encoding='utf-8'), IMPORT + NOTE)
                self.assertEqual(self.path(CONFIG).read_text(encoding='utf-8').strip(), PROFILE.strip())
                self.assertEqual(self.read_json(LOCAL), {'permissions': {'allow': ['Bash(git status)']}})
                self.assertEqual(self.read_json(CODEX_HOOKS), {'hooks': {'SessionStart': [OWN_GROUP]}})
                self.assertEqual(self.read_json(AGY_HOOKS), {'kendi': {'Stop': [OWN_HOOK]}})
                self.assertEqual(result.get('kept_user_text'), sorted(CREATED))

    def test_existing_routers_get_original_back_with_later_text(self):
        def rewrite():
            """What an editor that writes this kind of line ending makes of both routers."""
            for name in ('AGENTS.md', 'CLAUDE.md'):
                self.path(name).write_bytes(self.path(name).read_bytes().replace(b'\n', newline))
        for newline in (b'\n', b'\r\n'):
            with self.subTest(newline=newline):
                self.new_vault()
                self.seed('AGENTS.md', RULES)
                self.seed('CLAUDE.md', CLAUDE)
                config = self.seed(CONFIG, '[features]\nhooks = false\nweb_search = true\n')
                self.install()
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    self.append(name, NOTE)
                self.append(CONFIG, PROFILE)
                rewrite()
                self.install()
                rewrite()
                self.uninstall()
                for name, original in (('AGENTS.md', RULES), ('CLAUDE.md', CLAUDE)):
                    expected = (original.rstrip() + '\n\n' + NOTE).encode('utf-8')
                    self.assertEqual(self.path(name).read_bytes(), expected.replace(b'\n', newline))
                self.assertEqual(self.path(CONFIG).read_bytes(), config + PROFILE.encode())

    def test_router_with_byte_order_mark_keeps_user_text(self):
        self.install()
        bom = BOM.encode()
        self.path('AGENTS.md').write_bytes(bom + self.path('AGENTS.md').read_bytes() + NOTE.encode('utf-8'))
        self.install()
        self.uninstall()
        self.assertEqual(self.path('AGENTS.md').read_bytes(), bom + NOTE.encode('utf-8'))

    def test_symlinked_router_keeps_user_text(self):
        rules = self.seed('AGENTS.md', RULES)
        try:
            self.path('CLAUDE.md').symlink_to('AGENTS.md')
        except OSError:
            self.skipTest('symlink unavailable on host')
        self.install()
        self.append('CLAUDE.md', NOTE)
        self.install()
        self.uninstall()
        self.assertTrue(self.path('CLAUDE.md').is_symlink())
        self.assertEqual(self.path('AGENTS.md').read_bytes(), rules.rstrip() + b'\n\n' + NOTE.encode('utf-8'))

    def test_hook_files_with_a_byte_order_mark_keep_user_entries(self):
        # Windows PowerShell 5.1 (Set-Content -Encoding UTF8) and many editors save JSON with a UTF-8 BOM.
        bom = BOM.encode()
        plain = {name: json.dumps({'hooks': {'Stop': [OWN_GROUP]}}, indent=2).encode('utf-8')
                 for name in (SETTINGS, LOCAL, CODEX_HOOKS)}
        plain[AGY_HOOKS] = json.dumps({'kendi': {'Stop': [OWN_HOOK]}}, indent=2).encode('utf-8')
        for via in ('none', 'update'):
            with self.subTest(via=via):
                self.new_vault()
                # Such an editor saves the user's files before install, or V3's between install and update.
                seeded = {name: (bom if via == 'none' else b'') + data for name, data in plain.items()}
                for name, data in seeded.items():
                    self.seed(name, data.decode())
                self.install()
                if via == 'update':
                    for name in seeded:
                        self.path(name).write_bytes(bom + self.path(name).read_bytes())
                    self.refresh(via)
                for name in seeded:
                    data = json.loads(self.path(name).read_bytes())
                    if name == AGY_HOOKS:
                        self.assertEqual(data['kendi'], {'Stop': [OWN_HOOK]})
                        self.assertEqual(set(data['beyin-v3']), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
                        continue
                    handlers = [handler for group in data['hooks']['Stop'] for handler in group['hooks']]
                    self.assertIn(OWN_HOOK, handlers, name)
                    if name != SETTINGS:  # V3 adds its own hooks to the other two
                        self.assertEqual(len(handlers), 2, name)
                        self.assertEqual(set(data['hooks']), {'SessionStart', 'UserPromptSubmit', 'Stop',
                                                              'PostToolUse', 'PreCompact', 'SessionEnd'}, name)
                self.uninstall()
                for name, data in seeded.items():
                    self.assertEqual(self.path(name).read_bytes(), data, name)

    def test_existing_hook_files_get_original_back_with_later_entries(self):
        untouched = self.seed(CODEX_HOOKS, json.dumps({'hooks': {'Stop': [OWN_GROUP]}}))
        # A V2 entry install retires comes back next to the permission added after install.
        old = {'type': 'command', 'command': '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"', 'timeout': 15}
        legacy = {'hooks': {'SessionStart': [{'hooks': [old]}]}}
        self.seed(LOCAL, json.dumps(dict(legacy, permissions={'allow': ['Bash(ls)']})))
        self.install()
        self.assertNotIn('session-start.sh', self.path(LOCAL).read_text(encoding='utf-8'))
        self.edit_json(LOCAL, lambda data: data['permissions']['allow'].append('Bash(git status)'))
        self.install()
        self.uninstall()
        self.assertEqual(self.path(CODEX_HOOKS).read_bytes(), untouched)
        self.assertEqual(self.read_json(LOCAL), dict(legacy, permissions={'allow': ['Bash(ls)', 'Bash(git status)']}))

    def test_an_empty_hook_list_from_before_does_not_stop_the_uninstall(self):
        names = (SETTINGS, LOCAL, CODEX_HOOKS)
        for empty in ({}, {'Stop': []}, {'Stop': [{'hooks': []}]}):
            # One vault per list: the installer treats each of the three files on its own.
            self.new_vault()
            for name in names:
                self.seed(name, json.dumps({'hooks': empty, 'model': 'm1'}))
            self.install()
            for name in names:
                self.edit_json(name, lambda data: data.setdefault('hooks', {}).setdefault('Stop', []).append(OWN_GROUP))
            self.uninstall()
            for name in names:
                with self.subTest(file=name, hooks=empty):
                    self.assertEqual(self.read_json(name), {'model': 'm1', 'hooks': {'Stop': [OWN_GROUP]}})

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_restored_files_keep_their_text_and_permissions(self):
        files = {SETTINGS: ('{"model": "m1"}', 0o644), 'AGENTS.md': (RULES, 0o644), 'CLAUDE.md': (CLAUDE, 0o640),
                 CONFIG: ('model = "m1"\n', 0o600)}
        for name, (text, mode) in files.items():
            self.seed(name, text)
            self.path(name).chmod(mode)
        runner = self.vault / '.claude/hooks/session-start.sh'
        runner.parent.mkdir()
        runner.write_bytes((ROOT / 'template/.claude/hooks/session-start.sh').read_bytes())
        runner.chmod(0o755)
        self.install()
        self.assertIn(b'LEGACY_RETIRED', runner.read_bytes())
        self.uninstall()
        for name, (text, mode) in files.items():
            self.assertEqual(self.path(name).read_text(encoding='utf-8'), text)
            self.assertEqual(self.path(name).stat().st_mode & 0o777, mode, name)
        self.assertEqual(runner.stat().st_mode & 0o777, 0o755)

    def test_a_hook_entry_of_an_unknown_shape_is_not_dropped(self):
        self.seed(LOCAL, json.dumps({'hooks': {'Stop': [{'matcher': 'x', 'type': 'command', 'command': '/benim.sh'}]}}))
        self.install()
        self.edit_json(LOCAL, lambda data: data['hooks']['Stop'].append(OWN_GROUP))
        before = self.path(LOCAL).read_bytes()
        self.assertIn(CONFLICT, self.uninstall_conflict())
        self.assertEqual(self.path(LOCAL).read_bytes(), before)

    def test_an_edited_settings_file_keeps_its_key_order(self):
        self.seed(SETTINGS, json.dumps({'model': 'm1', 'hooks': {'Stop': [OWN_GROUP]}, 'env': {'A': '1'}}))
        self.install()
        self.edit_json(SETTINGS, lambda data: data['env'].update(B='2'))
        self.uninstall()
        after = self.read_json(SETTINGS)
        self.assertEqual(after, {'model': 'm1', 'hooks': {'Stop': [OWN_GROUP]}, 'env': {'A': '1', 'B': '2'}})
        self.assertEqual(list(after), ['model', 'hooks', 'env'])
        # The same when the edit has to be merged with an empty list from before the install.
        self.new_vault()
        keys = ['z', 'model', 'env', 'b', 'y', 'c', 'x', 'd']
        self.seed(SETTINGS, json.dumps(dict({key: 1 for key in keys}, hooks={'Stop': []})))
        self.install()
        self.edit_json(SETTINGS, lambda data: data.update(z=2))
        self.uninstall()
        after = self.read_json(SETTINGS)
        self.assertEqual([key for key in after if key != 'hooks'], keys)
        self.assertEqual(after['z'], 2)

    def test_changed_managed_part_still_conflicts_without_writing(self):
        self.install()
        self.append('AGENTS.md', NOTE)
        self.install()
        agents = self.path('AGENTS.md')
        cases = (
            ('AGENTS.md', lambda: agents.write_text(agents.read_text(encoding='utf-8').replace(
                'beyin.py sync', 'beyin.py sync # benim'), encoding='utf-8')),
            (LOCAL, lambda: self.edit_json(LOCAL, lambda data: data['hooks'].pop('Stop'))),
            ('.kiro/skills/beyin/SKILL.md', lambda: self.append('.kiro/skills/beyin/SKILL.md', NOTE)),
        )
        for name, change in cases:
            with self.subTest(file=name):
                saved = self.path(name).read_bytes()
                change()
                before = tree(self.vault)
                self.assertIn(CONFLICT + name, self.uninstall_conflict())
                self.assertEqual(tree(self.vault), before)
                self.path(name).write_bytes(saved)
        self.uninstall()
        self.assertEqual(agents.read_text(encoding='utf-8'), NOTE)


class UninstallFindsItsVaultTest(UninstallCase):
    def setUp(self):
        super().setUp()
        self.env.update(isolated_env(self.base / 'home'))

    def test_uninstall_without_state_uses_the_folder_the_vault_names(self):
        self.own_process = True
        self.install()
        self.install()
        installer = (INSTALLER, '--vault', self.vault, '--uninstall')
        wrong = self.run_cli(*installer, '--state', self.base / 'baska')
        self.assertEqual(wrong.returncode, 1, wrong.stdout)
        message = json.loads(wrong.stderr)['message']
        self.assertIn('Hiçbir şey değiştirilmedi', message)
        self.assertIn('--state ' + str(self.state.resolve()), message)
        self.assertTrue((self.vault / 'beyin.py').exists())
        done = self.ok(*installer)
        self.assertGreater(done['restored'], 0)
        self.assertNotIn('kept_user_text', done)
        self.assertEqual([name for name in ('beyin.py', *CREATED) if self.path(name).exists()], [])
        self.assertEqual(self.run_cli(*installer).returncode, 1)  # nothing left to uninstall

    def test_uninstalling_a_copy_keeps_the_record_of_the_original(self):
        self.install()
        copy = self.base / 'kopya'
        shutil.copytree(self.vault, copy, symlinks=True)

        def everything():
            return {path: path.read_bytes() for root in (self.vault, copy, self.state)
                    for path in root.rglob('*') if path.is_file() and path.name != 'update-lock.sqlite3'}

        def refused():
            before = everything()
            for flags in ((), ('--state', self.state)):
                with self.subTest(flags=flags):
                    result = self.run_cli(INSTALLER, '--vault', copy, '--uninstall', *flags)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    message = json.loads(result.stderr)['message']
                    self.assertIn('başka bir kasaya ait: ' + str(self.vault.resolve()), message.replace('/', os.sep))
                    self.assertEqual(everything(), before)
        refused()
        # An uninstall of the original that stopped part way is not finished from the copy either.
        journal = self.state / 'update-journal.json'
        journal.write_text(json.dumps({'schema': 1, 'vault': str(self.vault.resolve()), 'direction': 'uninstall',
                                       'operations': []}), encoding='utf-8')
        refused()
        journal.unlink()
        self.assertGreater(self.ok(INSTALLER, '--vault', self.vault, '--uninstall')['restored'], 0)
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_a_moved_or_linked_vault_can_still_be_uninstalled(self):
        self.install()
        moved = self.base / 'taşınan'
        os.rename(self.vault, moved)
        self.vault = moved
        self.assertGreater(self.ok(INSTALLER, '--vault', moved, '--uninstall')['restored'], 0)
        self.new_vault()
        self.env.update(isolated_env(self.base / 'home'))
        self.install()
        real = self.base / 'asıl'
        os.rename(self.vault, real)
        try:
            self.vault.symlink_to(real, target_is_directory=True)
        except OSError as exc:
            self.skipTest('links are not available: ' + str(exc))
        # The record names the link, the uninstall the folder behind it.
        self.assertGreater(self.ok(INSTALLER, '--vault', real, '--uninstall')['restored'], 0)

    def test_uninstall_does_not_need_a_healthy_index_or_the_folder_of_the_note_lock(self):
        self.install()
        shutil.rmtree(self.path('.beyin-note-write'))
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('DROP TABLE IF EXISTS records')
            db.execute('CREATE TABLE records(id TEXT)')  # an index this runtime cannot read
        self.uninstall()
        self.assertFalse((self.state / 'v3-install.json').exists())


class StoppedUninstallTest(UninstallCase):
    def stopped_process(self, name):
        """Uninstall as a process in which the file `name` cannot be deleted; return the command to repeat."""
        script = self.base / 'stop.py'
        script.write_text("import os, pathlib, runpy, sys\nreal, blocked = os.unlink, sys.argv[1]\n"
                          "def unlink(path, *args, **kwargs):\n"
                          "    if os.path.basename(path) == blocked: raise PermissionError('in use')\n"
                          "    return real(path, *args, **kwargs)\n"
                          "os.unlink = unlink\nsys.argv = sys.argv[2:]\n"
                          "sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent))\n"
                          "runpy.run_path(sys.argv[0], run_name='__main__')\n", encoding='utf-8')
        installer = (INSTALLER, '--vault', self.vault, '--uninstall')
        self.assertEqual(self.run_cli(script, name, *installer).returncode, 1)
        self.assertTrue((self.state / 'update-journal.json').exists())
        return installer

    def test_a_stopped_uninstall_is_finished_by_the_same_command(self):
        self.env.update(isolated_env(self.base / 'home'))
        self.install()
        installer = self.stopped_process('AGENTS.md')
        finished = self.ok(*installer)
        self.assertTrue(finished.get('resumed'), finished)
        self.assertEqual([name for name in ('AGENTS.md', 'beyin.py', '.beyin-runtime.json')
                          if (self.vault / name).exists()], [])
        self.assertFalse((self.state / 'update-journal.json').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_a_mode_changed_after_a_stopped_uninstall_is_kept(self):
        self.env.update(isolated_env(self.base / 'home'))
        self.seed(CONFIG, '# benim\n')
        config = self.path(CONFIG)
        config.chmod(0o644)
        self.install()
        installer = self.stopped_process('v3-install.json')
        self.assertEqual(config.read_text(encoding='utf-8'), '# benim\n')
        config.chmod(0o600)  # it may hold a key: the user closes it before the uninstall is finished
        self.assertTrue(self.ok(*installer).get('resumed'))
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def interrupted_uninstall(self):
        """Stop an uninstall at the last file it deletes; return the record's file list."""
        files = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        created = [name for name, item in files.items() if item.get('original') is None]
        blocked = self.path(created[-1])
        if os.name == 'nt':
            holder = open(blocked, 'rb')  # an editor or antivirus scan holding the file: no delete
            release = holder.close
        else:
            mode = blocked.parent.stat().st_mode
            blocked.parent.chmod(0o500)
            release = lambda: blocked.parent.chmod(mode)
        try:
            self.uninstall_conflict()
        finally:
            release()
        self.assertTrue(blocked.exists())
        self.assertFalse(self.path(created[0]).exists(), created[0])  # earlier files are already gone
        return files

    @unittest.skipIf(AS_ROOT, 'root ignores directory permissions')
    def test_uninstall_stopped_part_way_finishes_on_rerun(self):
        self.install()
        files = self.interrupted_uninstall()
        result = self.uninstall()
        self.assertEqual(result['status'], 'uninstalled')
        self.assertEqual(result['restored'], len(files))
        self.assertFalse((self.state / 'v3-install.json').exists())
        for name, item in files.items():
            if item.get('original') is None:
                self.assertFalse(self.path(name).exists(), name)
        self.assertEqual(self.install()['status'], 'installed')

    @unittest.skipIf(AS_ROOT, 'root ignores directory permissions')
    def test_rollback_refuses_a_stopped_uninstall_and_install_goes_on(self):
        self.install()
        backup = self.state / 'last-update.json'
        backup.write_bytes(b'{"schema": 1, "synthetic": "previous update backup"}\n')
        self.interrupted_uninstall()
        updater = load('template/.claude/scripts/beyin_v3_update.py')
        with self.assertRaisesRegex(ValueError, 'uninstall'):
            updater.rollback(self.vault, self.state)
        self.assertTrue(backup.is_file())
        self.assertTrue((self.state / 'update-journal.json').is_file())
        result = self.install()
        self.assertEqual(result['status'], 'installed')
        self.assertNotIn('install_resumed', result)
        self.assertTrue(self.path('beyin.py').is_file())
        self.assertTrue((self.state / 'v3-install.json').is_file())

    def stop_uninstall(self, stop_after):
        """Stop an uninstall after the file `stop_after` is done; None stops it before the first one."""
        installer = load('scripts/install_v3.py')
        module_from_spec = importlib.util.module_from_spec

        def with_stop(spec):
            module = module_from_spec(spec)
            if spec.name == 'beyin_uninstall_transaction':
                run = spec.loader.exec_module

                def execute(target):
                    run(target)
                    apply = target._apply

                    def stopped(vault, state, journal, migration=None):
                        names = [row['name'] for row in journal['operations']]

                        def hook(stage, index):
                            if stop_after and names[index] == stop_after:
                                raise OSError('stopped')
                        if stop_after is None:
                            raise OSError('stopped')
                        target.transaction_hook = hook
                        return apply(vault, state, journal, migration)
                    target._apply = stopped
                spec.loader.exec_module = execute
            return module
        with patch.object(importlib.util, 'module_from_spec', with_stop), \
                patch.dict(os.environ, self.env), self.assertRaisesRegex(OSError, 'stopped'):
            installer.install(self.vault, self.state, uninstall=True)

    def test_a_stopped_uninstall_follows_what_the_user_changed_meanwhile(self):
        # None: before the first file. v3-install.json, the record, goes after every file of the vault.
        for stop_after in ('AGENTS.md', LOCAL, None, 'v3-install.json'):
            with self.subTest(stop_after=stop_after):
                self.new_vault()
                self.seed('CLAUDE.md', CLAUDE)
                self.seed(LOCAL, '{"model": "opus"}\n')
                self.install()
                self.stop_uninstall(stop_after)
                self.edit_json(LOCAL, lambda data: data.update(kendi=True))
                self.append('CLAUDE.md', NOTE)
                self.path('AGENTS.md').unlink(missing_ok=True)
                self.assertTrue(self.uninstall()['resumed'])
                self.assertEqual(self.read_json(LOCAL), {'model': 'opus', 'kendi': True})
                self.assertEqual(self.path('CLAUDE.md').read_text(encoding='utf-8').replace('\n\n', '\n'), CLAUDE + NOTE)
                self.assertFalse(self.path('AGENTS.md').exists())
                self.assertFalse(self.path('beyin.py').exists())
                self.assertFalse((self.state / 'update-journal.json').exists())

    def test_a_codex_config_edited_after_a_stopped_uninstall_does_not_block_it(self):
        self.seed(CONFIG, '[features]\nhooks = false\n')
        self.install()
        self.stop_uninstall(CONFIG)
        self.append(CONFIG, '# benim notum\n')
        self.install('--uninstall', '--restore-changed')
        self.assertEqual(self.path(CONFIG).read_text(encoding='utf-8'), '[features]\nhooks = false\n# benim notum\n')
        self.assertFalse(self.path('beyin.py').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_uninstall_plans_under_the_lock_a_concurrent_install_needs(self):
        self.install()
        installer = load('scripts/install_v3.py')
        updater = load('template/.claude/scripts/beyin_v3_update.py')

        # The uninstall waits here for its contender, so the lock cannot become free.
        def connect_nowait(path, **options):
            return sqlite3.connect(path, **(options | {'timeout': 0}))

        updater.sqlite3 = SimpleNamespace(**{**vars(sqlite3), 'connect': connect_nowait})
        record = self.state / 'v3-install.json'
        extra = self.path('extra-managed.md')
        planned = installer.uninstalled_content
        def concurrent_install():
            # A second installer finishes only when it gets the updater lock: it adds one managed file.
            try:
                with updater.locked(self.vault, self.state):
                    manifest = json.loads(record.read_text(encoding='utf-8'))
                    extra.write_bytes(b'added by another install\n')
                    manifest['files'][extra.name] = {'original': None, 'installed_hash': hashlib.sha256(
                        extra.read_bytes()).hexdigest(), 'installed_content': base64.b64encode(extra.read_bytes()).decode()}
                    record.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
            except ValueError as error:
                self.assertEqual(error.__cause__.sqlite_errorcode & 0xff, sqlite3.SQLITE_BUSY)
        ran = []
        def planning(*args, **kwargs):
            if not ran:
                ran.append(True)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(concurrent_install).result()
            return planned(*args, **kwargs)
        installer.uninstalled_content = planning
        installer._install(self.vault, self.state, uninstall=True)
        self.assertTrue(ran)
        # Never a managed file that no record lists any more.
        self.assertFalse(extra.exists() and not record.exists())


class LinkedMirrorUninstallTest(UninstallCase):
    """Skill mirrors the user replaced with links inside the vault (junctions where Windows allows no link)."""
    SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle')
    ROOTS = ('.claude', '.kiro')

    def install_with_linked_mirrors(self):
        self.new_vault()
        self.install()
        self.manifest = self.state / 'v3-install.json'
        self.links = []
        for root in self.ROOTS:
            for skill in self.SKILLS:
                mirror, canonical = self.vault / root / 'skills' / skill, self.vault / '.agents/skills' / skill
                shutil.rmtree(mirror)
                try:
                    mirror.symlink_to(os.path.relpath(canonical, mirror.parent), target_is_directory=True)
                except OSError:
                    if os.name != 'nt':
                        raise
                    subprocess.run(['cmd', '/c', 'mklink', '/J', str(mirror), str(canonical)],
                                   check=True, capture_output=True)
                self.links.append(mirror)

    def change_mirror_records(self, change):
        manifest = json.loads(self.manifest.read_text(encoding='utf-8'))
        for link in self.links:
            change(manifest['files'], link.relative_to(self.vault).as_posix() + '/SKILL.md')
        self.manifest.write_text(json.dumps(manifest), encoding='utf-8')

    def test_uninstall_with_stale_or_missing_mirror_records(self):
        for records, change in (('stale', lambda files, name: files[name].update(installed_hash='0' * 64)),
                                ('missing', lambda files, name: files.pop(name))):
            with self.subTest(records=records):
                self.install_with_linked_mirrors()
                self.change_mirror_records(change)
                self.assertEqual(self.uninstall()['status'], 'uninstalled')
                self.assertFalse(self.manifest.exists())
                self.assertEqual([link for link in self.links if os.path.lexists(link)], [])
                self.assertFalse((self.vault / '.agents/skills/beyin/SKILL.md').exists())

    def test_recover_finishes_a_partially_removed_mirror_set(self):
        self.install_with_linked_mirrors()
        updater = load('template/.claude/scripts/beyin_v3_update.py')
        # Abort on the second removal, after the first link is gone and before any target is restored.
        held = self.links[1].parent.resolve() / self.links[1].name

        def guard(original):
            def call(path, *args, **kwargs):
                if path == held:
                    raise PermissionError('mirror busy')
                return original(path, *args, **kwargs)
            return call
        with patch.object(Path, 'unlink', guard(Path.unlink)), patch.object(Path, 'rmdir', guard(Path.rmdir)):
            with self.assertRaisesRegex(PermissionError, 'mirror busy'):
                load('scripts/install_v3.py').install(self.vault, self.state, uninstall=True)
        self.assertTrue((self.state / 'update-journal.json').is_file())
        updater.recover(self.vault.resolve(), self.state.resolve())
        self.assertFalse(any(os.path.lexists(link) for link in self.links))
        self.assertFalse(self.manifest.exists())

    def test_reinstall_renews_mirror_records(self):
        self.install_with_linked_mirrors()
        self.change_mirror_records(lambda files, name: files[name].update(
            installed_hash='0' * 64, installed_content=''))
        self.install()
        files = json.loads(self.manifest.read_text(encoding='utf-8'))['files']
        for link in self.links:
            target = files['.agents/skills/' + link.name + '/SKILL.md']
            mirror = files[link.relative_to(self.vault).as_posix() + '/SKILL.md']
            self.assertEqual(mirror['installed_hash'], target['installed_hash'])
            self.assertEqual(mirror['installed_content'], target['installed_content'])
        self.assertEqual(self.uninstall()['status'], 'uninstalled')


if __name__ == '__main__':
    unittest.main()
