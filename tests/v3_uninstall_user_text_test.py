"""Uninstall takes out only what V3 manages. Text the user added to a managed file stays, also after a
reinstall or update recorded that text as installed content of a file V3 created."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import re
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_install_plan_integrity_test import InstallerCase, tree
from v3_package_helpers import INSTALLER, ROOT, build_package, isolated_env, run_python, snapshot
from v3_update_test import PreparedFolder, load, load_updater

LOCAL, CODEX, AGENTS = '.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json'
CONFIG = '.codex/config.toml'
PROFILE = '\n[profiles.kendi]\nmodel = "x"\n'
OWN = {'type': 'command', 'command': 'echo kendi-hook'}
GROUP = {'hooks': [OWN]}
NOTE = 'Kullanıcının kendi notu: kurulumdan sonra eklendi ve korunmalı.\n'
RULES = '# Kurallarım\nUSER_RULE_SENTINEL: yalnız benim.\n'
CLAUDE = '# Claude kurallarım\nBu dosya kendi talimatlarını taşır.\n'
IMPORT = '@AGENTS.md\n'
CREATED = ('AGENTS.md', 'CLAUDE.md', LOCAL, CODEX, AGENTS, CONFIG)
CONFLICT = 'Uninstall conflict: managed file changed; preserve and reconcile '


class UninstallKeepsUserTextTest(InstallerCase):
    own_process = False

    def setUp(self):
        super().setUp()
        self.vault, self.state = self.fresh()

    def reset_vault(self):
        self.vault, self.state = self.next_case()

    def run_cli(self, script, *args):
        run = run_here if script == INSTALLER and not self.own_process else run_python
        return as_text(run(script, args, self.vault, self.env))

    def ok(self, script, *args):
        result = self.run_cli(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, *extra):
        return self.installed(self.vault, self.state, *extra)

    def uninstall(self):
        return self.install('--uninstall')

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
        removed = self.ok(*installer)
        self.assertGreater(removed['restored'], 0)
        self.assertNotIn('kept_user_text', removed)
        self.assertFalse(any(self.path(name).exists() for name in CREATED))
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertEqual(self.run_cli(*installer).returncode, 1)  # nothing left to uninstall

    def block_removal(self, name):
        unlink = os.unlink

        def blocked(path, *args, **kwargs):
            if os.path.basename(path) == name or path == name:
                raise PermissionError('in use')
            return unlink(path, *args, **kwargs)

        installer = (INSTALLER, '--vault', self.vault, '--uninstall')
        with patch.object(os, 'unlink', blocked):
            self.assertEqual(self.run_cli(*installer).returncode, 1)
        self.assertTrue((self.state / 'update-journal.json').exists())
        return installer

    def test_a_stopped_uninstall_is_finished_by_the_same_command(self):
        self.install()
        installer = self.block_removal('AGENTS.md')
        finished = self.ok(*installer)
        self.assertTrue(finished.get('resumed'), finished)
        self.assertEqual([name for name in ('AGENTS.md', 'beyin.py', '.beyin-runtime.json')
                          if (self.vault / name).exists()], [])
        self.assertFalse((self.state / 'update-journal.json').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_a_mode_changed_after_a_stopped_uninstall_is_kept(self):
        config = self.vault / CONFIG
        self.seed(CONFIG, '# benim\n')
        config.chmod(0o644)
        self.install()
        installer = self.block_removal('v3-install.json')
        self.assertEqual(config.read_text(encoding='utf-8'), '# benim\n')
        config.chmod(0o600)  # it may hold a key: the user closes it before the uninstall is finished
        self.assertTrue(self.ok(*installer).get('resumed'))
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)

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
        self.reset_vault()
        self.install()
        real = self.base / 'asıl'
        os.rename(self.vault, real)
        try:
            self.vault.symlink_to(real, target_is_directory=True)
        except OSError as exc:
            self.skipTest('links are not available: ' + str(exc))
        # The record names the link, the uninstall the folder behind it.
        self.assertGreater(self.ok(INSTALLER, '--vault', real, '--uninstall')['restored'], 0)

    def uninstall_conflict(self):
        return self.refused(self.vault, self.state, '--uninstall')

    def refresh(self, via):
        """Run the step that rewrites the install record over the user's edit."""
        if via == 'reinstall':
            self.install()
        elif via == 'update':
            package = self.base / 'upgrade.zip'
            if not package.exists():
                build_package(package, '3.0.3', self.env)
            self.assertEqual(self.ok(self.vault / 'beyin.py', 'update', '--package', package)['version'], '3.0.3')

    def path(self, name):
        return self.vault / name

    def append(self, name, text):
        with self.path(name).open('ab') as stream:
            stream.write(text.encode())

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

    def test_created_files_keep_user_additions(self):
        permissions = {'allow': ['Bash(git status)']}
        self.install()
        self.assertIsNone(self.record('AGENTS.md')['original'])
        installed = PreparedFolder(self.base)
        for via in ('none', 'reinstall', 'update'):
            with self.subTest(via=via):
                installed.restore()
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    self.append(name, NOTE)
                self.append(CONFIG, PROFILE)
                self.edit_json(LOCAL, lambda d: d.setdefault('permissions', permissions))
                self.edit_json(CODEX, lambda d: d['hooks']['SessionStart'].append(GROUP))
                self.edit_json(AGENTS, lambda d: d.update(kendi={'Stop': [OWN]}))
                self.refresh(via)
                if via != 'none':
                    for name in ('AGENTS.md', 'CLAUDE.md'):
                        record = self.record(name)
                        self.assertIsNone(record['original'])
                        self.assertIn(NOTE.encode(), base64.b64decode(record['installed_content']))
                self.assertEqual(self.uninstall()['kept_user_text'], sorted(CREATED))
                self.assertEqual(self.path('AGENTS.md').read_bytes(), NOTE.encode())
                self.assertEqual(self.path('CLAUDE.md').read_bytes(), (IMPORT + NOTE).encode())
                self.assertEqual(self.path(CONFIG).read_bytes().strip(), PROFILE.encode().strip())
                self.assertEqual(self.read_json(LOCAL), {'permissions': permissions})
                self.assertEqual(self.read_json(CODEX), {'hooks': {'SessionStart': [GROUP]}})
                self.assertEqual(self.read_json(AGENTS), {'kendi': {'Stop': [OWN]}})

    def test_reinstall_keeps_router_and_codex_edits(self):
        for crlf, hooks, profile in ((False, 'hooks = false\n', PROFILE), (True, '', '')):
            with self.subTest(crlf=crlf):
                self.reset_vault()
                routers = {'AGENTS.md': RULES, 'CLAUDE.md': CLAUDE}
                for name, original in routers.items():
                    self.seed(name, original)
                config = '[features]\n' + hooks + 'web_search = true\n'
                self.seed(CONFIG, config)
                self.install()
                self.assertIn(b'hooks = true', self.path(CONFIG).read_bytes())
                if profile:
                    self.append(CONFIG, profile)
                for name in routers:
                    self.append(name, NOTE)
                for action in (self.install, self.uninstall):
                    if crlf:
                        for name in routers:
                            path = self.path(name)
                            path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
                    action()
                for name, original in routers.items():
                    text = original.rstrip() + '\n\n' + NOTE
                    self.assertEqual(self.path(name).read_bytes(), (text.replace('\n', '\r\n') if crlf else text).encode())
                self.assertEqual(self.path(CONFIG).read_bytes(), (config + profile).encode())

    def test_router_with_byte_order_mark_keeps_user_text(self):
        self.install()
        self.path('AGENTS.md').write_bytes(b'\xef\xbb\xbf' + self.path('AGENTS.md').read_bytes() + NOTE.encode('utf-8'))
        self.install()
        self.uninstall()
        self.assertEqual(self.path('AGENTS.md').read_bytes(), b'\xef\xbb\xbf' + NOTE.encode('utf-8'))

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
        bom = b'\xef\xbb\xbf'
        plain = {name: json.dumps({'hooks': {'Stop': [{'hooks': [OWN]}]}}, indent=2).encode('utf-8')
                 for name in ('.claude/settings.json', LOCAL, CODEX)}
        plain[AGENTS] = json.dumps({'kendi': {'Stop': [OWN]}}, indent=2).encode('utf-8')
        for via in ('none', 'update'):
            with self.subTest(via=via):
                self.reset_vault()
                # Such an editor saves the user's files before install, or V3's between install and update.
                seeded = {name: (bom if via == 'none' else b'') + data for name, data in plain.items()}
                for name, data in seeded.items():
                    self.path(name).parent.mkdir(parents=True, exist_ok=True)
                    self.path(name).write_bytes(data)
                self.install()
                if via == 'update':
                    for name in seeded:
                        self.path(name).write_bytes(bom + self.path(name).read_bytes())
                    self.refresh(via)
                for name in seeded:
                    data = json.loads(self.path(name).read_bytes())
                    if name == AGENTS:
                        self.assertEqual(data['kendi'], {'Stop': [OWN]})
                        self.assertEqual(set(data['beyin-v3']), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
                        continue
                    handlers = [h for group in data['hooks']['Stop'] for h in group['hooks']]
                    self.assertIn(OWN, handlers, name)
                    if name != '.claude/settings.json':  # V3 adds its own hooks to the other two
                        self.assertEqual(len(handlers), 2, name)
                        self.assertEqual(set(data['hooks']), {'SessionStart', 'UserPromptSubmit', 'Stop',
                                                              'PostToolUse', 'PreCompact', 'SessionEnd'}, name)
                self.uninstall()
                for name, data in seeded.items():
                    self.assertEqual(self.path(name).read_bytes(), data, name)

    def test_existing_hook_files_get_original_back_with_later_entries(self):
        untouched = self.seed(CODEX, json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo dur'}]}]}}))
        # A V2 entry install retires comes back next to the permission added after install.
        legacy = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"', 'timeout': 15}]}]}}
        self.seed(LOCAL, json.dumps(dict(legacy, permissions={'allow': ['Bash(ls)']})))
        self.install()
        self.assertNotIn('session-start.sh', self.path(LOCAL).read_text(encoding='utf-8'))
        self.edit_json(LOCAL, lambda d: d['permissions']['allow'].append('Bash(git status)'))
        self.install()
        self.uninstall()
        self.assertEqual(self.path(CODEX).read_bytes(), untouched)
        self.assertEqual(self.read_json(LOCAL),
                         dict(legacy, permissions={'allow': ['Bash(ls)', 'Bash(git status)']}))

    def test_an_empty_hook_list_from_before_does_not_stop_the_uninstall(self):
        mine = {'hooks': [{'type': 'command', 'command': 'echo benim'}]}
        names = ('.claude/settings.json', LOCAL, CODEX)
        for empty in ({}, {'Stop': []}, {'Stop': [{'hooks': []}]}):
            # One vault per list: the installer treats each of the three files on its own.
            self.reset_vault()
            for name in names:
                self.seed(name, json.dumps({'hooks': empty, 'model': 'm1'}))
            self.install()
            for name in names:
                data = self.read_json(name)
                data.setdefault('hooks', {}).setdefault('Stop', []).append(mine)
                self.path(name).write_text(json.dumps(data), encoding='utf-8')
            self.uninstall()
            for name in names:
                with self.subTest(file=name, hooks=empty):
                    self.assertEqual(self.read_json(name), {'model': 'm1', 'hooks': {'Stop': [mine]}})

    def test_a_hook_from_before_whose_command_is_no_text_does_not_stop_the_uninstall(self):
        for odd in ({'command': ['echo', 'x']}, {'command': None}, {'command': 'echo x', 'args': None}):
            with self.subTest(odd=odd):
                before = json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', **odd}]}]}}).encode()
                self.path(AGENTS).parent.mkdir(exist_ok=True)
                self.path(AGENTS).write_bytes(before)
                self.install()
                self.uninstall()
                self.assertEqual(self.path(AGENTS).read_bytes(), before)
                self.reset_vault()

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_restored_files_keep_their_permissions(self):
        files = {'.claude/settings.json': (0o644, '{"model": "m1"}'), 'AGENTS.md': (0o644, RULES),
                 'CLAUDE.md': (0o640, '# benim\n'), CONFIG: (0o600, 'model = "m1"\n')}
        for name, (mode, text) in files.items():
            self.seed(name, text)
            self.path(name).chmod(mode)
        runner = self.vault / '.claude/hooks/session-start.sh'
        runner.parent.mkdir()
        runner.write_bytes((ROOT / 'template/.claude/hooks/session-start.sh').read_bytes())
        runner.chmod(0o755)
        self.install()
        self.assertIn(b'LEGACY_RETIRED', runner.read_bytes())
        self.uninstall()
        for name, (mode, text) in files.items():
            self.assertEqual(self.path(name).stat().st_mode & 0o777, mode, name)
            self.assertEqual(self.path(name).read_bytes(), text.encode(), name)
        self.assertEqual(runner.stat().st_mode & 0o777, 0o755)

    def test_a_hook_entry_of_an_unknown_shape_is_not_dropped(self):
        flat = {'matcher': 'x', 'type': 'command', 'command': '/benim.sh'}
        self.seed(LOCAL, json.dumps({'hooks': {'Stop': [flat]}}))
        self.install()
        self.edit_json(LOCAL, lambda d: d['hooks']['Stop'].append(GROUP))
        before = tree(self.vault)
        self.assertIn(CONFLICT, self.uninstall_conflict())
        self.assertEqual(tree(self.vault), before)

    def test_the_advice_to_delete_the_state_folder_names_the_only_copy_of_an_edit(self):
        name = '.claude/skills/beyin/SKILL.md'
        self.install()
        self.append(name, NOTE)
        self.assertIn('changed-files', self.ok(self.path('beyin.py'), 'kaldir', '--json')['message'])
        result = self.install('--uninstall', '--restore-changed')
        self.assertIn(NOTE, (Path(result['restored_changed']['folder']) / name).read_text(encoding='utf-8'))
        self.assertIn('changed-files', '\n'.join(result['remaining']))

    def test_an_edited_settings_file_keeps_its_key_order(self):
        name = '.claude/settings.json'
        original = {'model': 'm1', 'hooks': {'Stop': [GROUP]}, 'env': {'A': '1'}}
        keys = dict.fromkeys('z model env b y c x d'.split(), 1)
        for data, edit in [(original, {'env': {'A': '1', 'B': '2'}}), (dict(keys, hooks={'Stop': []}), {'z': 2})]:
            self.reset_vault()
            self.seed(name, json.dumps(data))
            self.install()
            self.edit_json(name, lambda d: d.update(edit))
            self.uninstall()
            after = self.read_json(name)
            expected = (original if data is original else keys) | edit
            self.assertEqual([k for k in after if k in expected], list(expected))
            self.assertEqual({k: after[k] for k in expected}, expected)

    def test_codex_config_with_hooks_already_on_is_left_alone(self):
        for text in ('features = { hooks = true }\n', '[features]\n  hooks = true # benim\n', '[features]\n"hooks" = true\n', '[features]\nhooks = true # benim\n',
                     '\ufeff[features]\r\n\thooks = true\r\nother = false\r\n', 'features.hooks = true\n'):
            with self.subTest(text=text):
                self.reset_vault()
                path = self.path(CONFIG)
                self.seed(CONFIG, text)
                self.install()
                self.assertEqual(path.read_bytes(), text.replace('\r\n', '\n').encode('utf-8'))
                self.install()
                self.uninstall()
                self.assertEqual(path.read_bytes(), text.encode('utf-8'))
                self.install()
                edited = path.read_bytes() + b'[tools]\nweb = true\n'
                path.write_bytes(edited)
                self.uninstall()
                self.assertEqual(path.read_bytes(), edited)
        # Rewritten in the plain form since, the line is still the user's.
        self.reset_vault()
        path = self.path(CONFIG)
        self.seed(CONFIG, 'features = { hooks = true }\n')
        self.install()
        path.write_bytes(b'[features]\nhooks = true\n')
        self.uninstall()
        self.assertEqual(path.read_bytes(), b'[features]\nhooks = true\n')

    def test_codex_line_rewritten_by_an_older_version_comes_back(self):
        for text, older in (('[features]\nhooks = true # benim\n', '[features]\nhooks = true\n'),
                            ('\ufeff[features]\nhooks = true\n', '\ufeff[features]\nhooks = true\n\n[features]\nhooks = true\n')):
            with self.subTest(text=text):
                self.reset_vault()
                path = self.path(CONFIG)
                self.seed(CONFIG, text)
                self.install()
                # What 3.33.0 and older wrote, and recorded, for this file.
                path.write_bytes(older.encode('utf-8'))
                record = self.state / 'v3-install.json'
                manifest = json.loads(record.read_text(encoding='utf-8'))
                manifest['files'][CONFIG].update(
                    installed_content=base64.b64encode(older.encode('utf-8')).decode('ascii'),
                    installed_hash=hashlib.sha256(older.encode('utf-8')).hexdigest())
                record.write_text(json.dumps(manifest), encoding='utf-8')
                self.uninstall()
                self.assertEqual(path.read_bytes(), text.encode('utf-8'))

    def test_codex_hooks_comment_added_after_install_stays(self):
        for extra in ((), ('--restore-changed',)):
            with self.subTest(extra=extra):
                self.reset_vault()
                self.install()
                path = self.vault / CONFIG
                path.write_bytes(path.read_bytes().replace(b'hooks = true', b'hooks = true # Beyin'))
                result = self.install('--uninstall', *extra)
                self.assertIn(CONFIG, result['kept_user_text'])
                self.assertEqual(path.read_bytes().split(), [b'[features]', b'#', b'Beyin'])

    def test_a_partial_uninstall_can_be_resumed_or_reinstalled_but_never_rolled_back(self):
        self.install()
        files = json.loads((self.state / 'v3-install.json').read_bytes())['files']
        created = [name for name, item in files.items() if item.get('original') is None]
        blocked = self.path(created[-1])
        if os.name == 'nt':
            with blocked.open('rb'):
                self.assertEqual(self.run_installer(self.vault, self.state, '--uninstall').returncode, 1)
        elif os.geteuid() == 0:
            self.block_removal(blocked)
        else:
            mode = blocked.parent.stat().st_mode
            blocked.parent.chmod(0o500)
            try:
                self.assertEqual(self.run_installer(self.vault, self.state, '--uninstall').returncode, 1)
            finally:
                blocked.parent.chmod(mode)
        self.assertTrue(blocked.exists())
        self.assertFalse(self.path(created[0]).exists())
        interrupted = PreparedFolder(self.base)
        backup = self.state / 'last-update.json'
        prior = b'{"schema": 1, "synthetic": "previous update backup"}\n'
        backup.write_bytes(prior)
        with self.assertRaisesRegex(ValueError, 'uninstall'):
            load_updater().rollback(self.vault, self.state)
        self.assertEqual(backup.read_bytes(), prior)
        self.assertTrue((self.state / 'update-journal.json').is_file())
        interrupted.restore()
        result = self.uninstall()
        self.assertEqual((result['status'], result['restored']), ('uninstalled', len(files)))
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertFalse(any(self.path(name).exists() for name in created))
        self.assertEqual(self.install()['status'], 'installed')
        interrupted.restore()
        result = self.install()
        self.assertEqual(result['status'], 'installed')
        self.assertNotIn('install_resumed', result)
        self.assertTrue(self.path('beyin.py').is_file())
        self.assertTrue((self.state / 'v3-install.json').is_file())

    def stop_uninstall(self, stop_after):
        installer = load(INSTALLER, 'uninstall_stop')
        load_module = installer.load_module

        def interrupt(alias, path):
            module = load_module(alias, path)
            if alias == 'beyin_uninstall_transaction':
                def stop(stage, index):
                    journal = json.loads((self.state / 'update-journal.json').read_bytes())
                    if journal['operations'][index]['name'] == stop_after:
                        raise OSError('stopped')
                if stop_after is None:
                    module._apply = unittest.mock.Mock(side_effect=OSError('stopped'))
                else:
                    module.transaction_hook = stop
            return module

        installer.load_module = interrupt
        with patch.dict(os.environ, self.env), self.assertRaisesRegex(OSError, 'stopped'):
            installer.install(self.vault, self.state, uninstall=True)

    def test_a_stopped_uninstall_follows_what_the_user_changed_meanwhile(self):
        self.seed('CLAUDE.md', CLAUDE)
        self.seed(LOCAL, '{"model": "opus"}\n')
        self.install()
        installed = PreparedFolder(self.base)
        # None stops before the first write, v3-install.json after the last vault file.
        for stop_after in ('AGENTS.md', LOCAL, None, 'v3-install.json'):
            with self.subTest(stop_after=stop_after):
                installed.restore()
                self.stop_uninstall(stop_after)
                self.edit_json(LOCAL, lambda d: d.update(kendi=True))
                self.append('CLAUDE.md', NOTE)
                self.path('AGENTS.md').unlink(missing_ok=True)
                result = self.uninstall()
                self.assertTrue(result['resumed'])
                self.assertEqual(self.read_json(LOCAL), {'model': 'opus', 'kendi': True})
                self.assertEqual(self.path('CLAUDE.md').read_text(encoding='utf-8').replace('\n\n', '\n'), CLAUDE + NOTE)
                self.assertFalse(self.path('AGENTS.md').exists())
                self.assertFalse(self.path('beyin.py').exists())
                self.assertFalse((self.state / 'update-journal.json').exists())

    def test_a_stopped_uninstall_refuses_an_edited_file_its_record_does_not_know(self):
        self.seed('CLAUDE.md', CLAUDE)
        self.install()
        self.stop_uninstall(None)
        record = self.state / 'v3-install.json'
        manifest = json.loads(record.read_bytes())
        manifest['files'].pop('CLAUDE.md')
        record.write_text(json.dumps(manifest), encoding='utf-8')
        self.append('CLAUDE.md', NOTE)
        edited = self.path('CLAUDE.md').read_bytes()
        refused = self.run_cli(INSTALLER, '--vault', self.vault, '--uninstall')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('managed target changed CLAUDE.md', json.loads(refused.stderr)['message'])
        self.assertEqual(self.path('CLAUDE.md').read_bytes(), edited)
        self.assertTrue((self.state / 'update-journal.json').exists())

    def test_a_codex_config_edited_after_a_stopped_uninstall_does_not_block_it(self):
        self.seed(CONFIG, '[features]\nhooks = false\n')
        self.install()
        self.stop_uninstall(CONFIG)
        self.append(CONFIG, '# benim notum\n')
        self.install('--uninstall', '--restore-changed')
        self.assertEqual(self.path(CONFIG).read_text(encoding='utf-8'), '[features]\nhooks = false\n# benim notum\n')
        self.assertFalse(self.path('beyin.py').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_uninstall_does_not_need_a_healthy_index(self):
        import sqlite3
        from contextlib import closing
        self.install()
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('DROP TABLE IF EXISTS records')
            db.execute('CREATE TABLE records(id TEXT)')  # an index this runtime cannot read
        self.uninstall()
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_uninstall_plans_under_the_lock_a_concurrent_install_needs(self):
        import sqlite3
        from contextlib import closing
        self.install()
        installer = load(INSTALLER, 'uninstall_race')
        planned = installer.uninstalled_content

        def planning(*args, **kwargs):
            with closing(sqlite3.connect(self.state / 'update-lock.sqlite3', timeout=0)) as db:
                with self.assertRaises(sqlite3.OperationalError) as error:
                    db.execute('BEGIN IMMEDIATE')
                self.assertEqual(error.exception.sqlite_errorcode & 0xff, sqlite3.SQLITE_BUSY)
            return planned(*args, **kwargs)

        with patch.object(installer, 'uninstalled_content', side_effect=planning) as probe:
            installer._install(self.vault, self.state, uninstall=True)
            probe.assert_called()

    def test_changed_managed_part_still_conflicts_without_writing(self):
        self.install()
        self.append('AGENTS.md', NOTE)
        self.install()
        agents = self.path('AGENTS.md')
        cases = (
            ('AGENTS.md', lambda: agents.write_text(agents.read_text(encoding='utf-8').replace(
                'beyin.py sync', 'beyin.py sync # benim'), encoding='utf-8')),
            (LOCAL, lambda: self.edit_json(LOCAL, lambda d: d['hooks'].pop('Stop'))),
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


VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip()
SKILL = '.agents/skills/beyin/SKILL.md'
OLD_ENGINE = '.claude/scripts/beyin_v3_hook.py'


class UnrecordedVaultTest(InstallerCase):
    def test_moving_the_listed_files_out_is_enough(self):
        # #1148. An install copied from another machine without the state directory.
        self.env = isolated_env(self.home)
        self.other = self.base / 'other machine/vault'
        self.other.mkdir(parents=True)
        (self.other / 'Müşteri.md').write_text('Sentetik not.\n', encoding='utf-8', newline='\n')
        def install(vault, state, *flags, code=0):
            result = install_here(vault, self.base / state, self.env, '--version', VERSION, *flags, repeated=False)
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stderr if code else result.stdout)

        install(self.other, 'other state')
        self.vault = self.base / 'here/vault'
        shutil.copytree(self.other, self.vault, symlinks=True)

        # One user edit and one engine file of another release, besides the files that pin paths.
        for name, line in ((SKILL, '\nKullanıcının kendi satırı\n'), (OLD_ENGINE, '# another release\n')):
            path = self.vault / name
            path.write_bytes(path.read_bytes() + line.encode('utf-8'))
        edited, before = (self.vault / SKILL).read_bytes(), snapshot(self.vault)
        plan = install(self.vault, 'state here', '--plan', code=1)
        self.assertEqual(snapshot(self.vault), before)
        listed = re.findall(r'Unmanaged file conflict (.+?)(?:; |$)', plan['message'])
        self.assertLessEqual({'.beyin-runtime.json', '.omp/hooks/pre/beyin-v3.ts', SKILL, OLD_ENGINE}, set(listed))
        self.assertIn('--restore-changed', plan['hint'])
        taken = self.base / 'taken/vault'
        shutil.copytree(self.vault, taken, symlinks=True)
        kept = install(taken, 'state taken', '--restore-changed')['restored_changed']
        self.assertEqual(kept['files'], sorted(listed))
        self.assertEqual((Path(kept['folder']) / SKILL).read_bytes(), edited)
        self.assertEqual((taken / 'Müşteri.md').read_text(encoding='utf-8'), 'Sentetik not.\n')
        for name in listed:
            self.assertNotIn('other machine', (taken / name).read_text(encoding='utf-8'), name)
        install(taken, 'state taken', '--uninstall')
        self.assertFalse((taken / OLD_ENGINE).exists())  # the other machine's old module does not come back
        aside = self.base / 'aside'
        for name in listed:
            (aside / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.vault / name, aside / name)
        self.assertEqual(install(self.vault, 'state here')['status'], 'installed')
        self.assertEqual((self.vault / 'Müşteri.md').read_text(encoding='utf-8'), 'Sentetik not.\n')
        self.assertEqual((aside / SKILL).read_bytes(), edited)
        self.assertNotIn(b'# another release', (self.vault / OLD_ENGINE).read_bytes())
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(json.loads(doctor.stdout)['hook_paths']['status'], 'ok', doctor.stdout)
        # Nothing the installer wrote still names the other machine's vault or state.
        old = (str(self.other), str(self.base / 'other state'))
        for name in listed:
            text = (self.vault / name).read_text(encoding='utf-8')
            self.assertFalse(any(path in text or json.dumps(path)[1:-1] in text for path in old), name)


if __name__ == '__main__':
    unittest.main()
