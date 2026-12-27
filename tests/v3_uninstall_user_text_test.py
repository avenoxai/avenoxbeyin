"""Uninstall takes out only what V3 manages. Text the user added to a managed file stays, also after a
reinstall or update recorded that text as installed content of a file V3 created."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_install_plan_integrity_test import installer_result
from v3_line_endings_test import remember_conversions
from v3_package_helpers import ScratchDirectory, build_package, inherited_env, isolated_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
START, END = '<!-- beyin-v3:start -->', '<!-- beyin-v3:end -->'
NOTE = 'Kullanıcının kendi notu: kurulumdan sonra eklendi ve korunmalı.\n'
RULES = '# Kurallarım\nUSER_RULE_SENTINEL: yalnız benim.\n'
CLAUDE = '# Claude kurallarım\nBu dosya kendi talimatlarını taşır.\n'
IMPORT = '@AGENTS.md\n'
CREATED = ('AGENTS.md', 'CLAUDE.md', '.claude/settings.local.json', '.codex/hooks.json',
           '.agents/hooks.json', '.codex/config.toml')
CONFLICT = 'Uninstall conflict: managed file changed; preserve and reconcile '


class UninstallKeepsUserTextTest(unittest.TestCase):
    own_process = False  # a test that sets it runs the installer as a process of its own
    tmp = None

    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)

    def setUp(self):
        self.addCleanup(lambda: self.tmp.cleanup())
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.fresh()

    def fresh(self):
        """An empty vault in place of the last one: an installation of an untouched vault is copied only to
        the path it was made at."""
        if self.tmp:
            self.tmp.cleanup()
        self.tmp = ScratchDirectory(prefix='beyin-uninstall-user-text-')
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'Örnek Beyin'
        self.vault.mkdir()
        self.state = self.base / 'state'

    def run_cli(self, script, *args):
        if script == ROOT / 'scripts/install_v3.py' and not self.own_process:
            result = run_here(script, args, self.vault, self.env)
            result.stdout, result.stderr = result.stdout.decode('utf-8'), result.stderr.decode('utf-8')
            return result
        return subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True,
                              encoding='utf-8', env=self.env, cwd=self.vault, timeout=120)

    def ok(self, script, *args):
        result = self.run_cli(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, *extra):
        # These upgrade fixtures intentionally start from the synthetic 3.0.0 release.
        result = installer_result(self.vault, self.state, self.env, '--version', '3.0.0', *extra, cwd=self.vault,
                                  plain=not (extra or self.state.exists() or any(self.vault.iterdir())),
                                  own_process=self.own_process)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def uninstall(self):
        return self.install('--uninstall')

    def test_uninstall_without_state_uses_the_folder_the_vault_names(self):
        self.own_process = True
        self.env.update(isolated_env(self.base / 'home'))
        self.install()
        installer = (ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--uninstall')
        wrong = self.run_cli(*installer, '--state', self.base / 'baska')
        self.assertEqual(wrong.returncode, 1, wrong.stdout)
        message = json.loads(wrong.stderr)['message']
        self.assertIn('Hiçbir şey değiştirilmedi', message)
        self.assertIn('--state ' + str(self.state.resolve()), message)
        self.assertTrue((self.vault / 'beyin.py').exists())
        self.assertGreater(self.ok(*installer)['restored'], 0)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertEqual(self.run_cli(*installer).returncode, 1)  # nothing left to uninstall

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_a_file_that_stays_keeps_its_mode(self):
        for name, mode in (('AGENTS.md', 0o644), ('CLAUDE.md', 0o640), ('.codex/config.toml', 0o600)):
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('# benim\n', encoding='utf-8')
            path.chmod(mode)
        self.install()
        self.uninstall()
        for name, mode in (('AGENTS.md', 0o644), ('CLAUDE.md', 0o640), ('.codex/config.toml', 0o600)):
            self.assertEqual((self.vault / name).read_text(encoding='utf-8'), '# benim\n')
            self.assertEqual((self.vault / name).stat().st_mode & 0o777, mode, name)

    def test_a_stopped_uninstall_is_finished_by_the_same_command(self):
        self.env.update(isolated_env(self.base / 'home'))
        self.install()
        script = self.base / 'stop.py'
        script.write_text("import os, pathlib, runpy, sys\nreal = os.unlink\n"
                          "def unlink(path, *args, **kwargs):\n"
                          "    if os.path.basename(path) == 'AGENTS.md': raise PermissionError('in use')\n"
                          "    return real(path, *args, **kwargs)\n"
                          "os.unlink = unlink\nsys.argv = sys.argv[1:]\n"
                          "sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent))\n"
                          "runpy.run_path(sys.argv[0], run_name='__main__')\n", encoding='utf-8')
        installer = (ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--uninstall')
        self.assertEqual(self.run_cli(script, *installer).returncode, 1)
        self.assertTrue((self.state / 'update-journal.json').exists())
        finished = self.ok(*installer)
        self.assertTrue(finished.get('resumed'), finished)
        self.assertEqual([name for name in ('AGENTS.md', 'beyin.py', '.beyin-runtime.json')
                          if (self.vault / name).exists()], [])
        self.assertFalse((self.state / 'update-journal.json').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_a_mode_changed_after_a_stopped_uninstall_is_kept(self):
        self.env.update(isolated_env(self.base / 'home'))
        config = self.vault / '.codex/config.toml'
        config.parent.mkdir()
        config.write_text('# benim\n', encoding='utf-8')
        config.chmod(0o644)
        self.install()
        script = self.base / 'stop.py'
        script.write_text("import os, pathlib, runpy, sys\nreal = os.unlink\n"
                          "def unlink(path, *args, **kwargs):\n"
                          "    if os.path.basename(path) == 'v3-install.json': raise PermissionError('in use')\n"
                          "    return real(path, *args, **kwargs)\n"
                          "os.unlink = unlink\nsys.argv = sys.argv[1:]\n"
                          "sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent))\n"
                          "runpy.run_path(sys.argv[0], run_name='__main__')\n", encoding='utf-8')
        installer = (ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--uninstall')
        self.assertEqual(self.run_cli(script, *installer).returncode, 1)
        self.assertEqual(config.read_text(encoding='utf-8'), '# benim\n')
        config.chmod(0o600)  # it may hold a key: the user closes it before the uninstall is finished
        self.assertTrue(self.ok(*installer).get('resumed'))
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_uninstalling_a_copy_keeps_the_record_of_the_original(self):
        self.env.update(isolated_env(self.base / 'home'))
        self.install()
        copy = self.base / 'kopya'
        shutil.copytree(self.vault, copy, symlinks=True)
        installer = ROOT / 'scripts/install_v3.py'
        def everything():
            return {path: path.read_bytes() for root in (self.vault, copy, self.state)
                    for path in root.rglob('*') if path.is_file() and path.name != 'update-lock.sqlite3'}
        def refused():
            before = everything()
            for flags in ((), ('--state', self.state)):
                with self.subTest(flags=flags):
                    result = self.run_cli(installer, '--vault', copy, '--uninstall', *flags)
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
        self.assertGreater(self.ok(installer, '--vault', self.vault, '--uninstall')['restored'], 0)
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_a_moved_or_linked_vault_can_still_be_uninstalled(self):
        installer = ROOT / 'scripts/install_v3.py'
        self.install()
        moved = self.base / 'taşınan'
        os.rename(self.vault, moved)
        self.vault = moved
        self.assertGreater(self.ok(installer, '--vault', moved, '--uninstall')['restored'], 0)
        self.fresh()
        self.install()
        real = self.base / 'asıl'
        os.rename(self.vault, real)
        try:
            self.vault.symlink_to(real, target_is_directory=True)
        except OSError as exc:
            self.skipTest('links are not available: ' + str(exc))
        # The record names the link, the uninstall the folder behind it.
        self.assertGreater(self.ok(installer, '--vault', real, '--uninstall')['restored'], 0)

    def uninstall_conflict(self):
        result = self.run_cli(ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state, '--uninstall')
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)['message']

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

    def snapshot(self):
        return {p.relative_to(self.vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.vault.rglob('*')) if p.is_file()}

    def test_created_routers_keep_text_added_after_install(self):
        for via in ('none', 'reinstall', 'update'):
            with self.subTest(via=via):
                self.fresh()
                self.install()
                self.assertIsNone(self.record('AGENTS.md')['original'])
                self.append('AGENTS.md', NOTE)
                self.append('CLAUDE.md', NOTE)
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
                self.assertEqual(result.get('kept_user_text'), ['AGENTS.md', 'CLAUDE.md'])

    def test_existing_routers_get_original_back_with_later_text(self):
        for crlf in (False, True):
            with self.subTest(crlf=crlf):
                self.fresh()
                self.seed('AGENTS.md', RULES)
                self.seed('CLAUDE.md', CLAUDE)
                self.install()
                for name in ('AGENTS.md', 'CLAUDE.md'):
                    self.append(name, NOTE)
                    if crlf:
                        self.path(name).write_bytes(self.path(name).read_bytes().replace(b'\n', b'\r\n'))
                self.install()
                if crlf:
                    for name in ('AGENTS.md', 'CLAUDE.md'):
                        self.path(name).write_bytes(self.path(name).read_bytes().replace(b'\n', b'\r\n'))
                self.uninstall()
                for name, original in (('AGENTS.md', RULES), ('CLAUDE.md', CLAUDE)):
                    expected = (original.rstrip() + '\n\n' + NOTE).encode('utf-8')
                    self.assertEqual(self.path(name).read_bytes(), expected.replace(b'\n', b'\r\n') if crlf else expected)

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

    def test_created_hook_files_keep_user_entries(self):
        own_hook = {'type': 'command', 'command': 'echo kendi-hook'}
        self.install()
        self.edit_json('.claude/settings.local.json', lambda d: d.setdefault('permissions', {'allow': ['Bash(git status)']}))
        self.edit_json('.codex/hooks.json', lambda d: d['hooks']['SessionStart'].append({'hooks': [own_hook]}))
        self.edit_json('.agents/hooks.json', lambda d: d.update(kendi={'Stop': [own_hook]}))
        self.install()
        result = self.uninstall()
        self.assertEqual(self.read_json('.claude/settings.local.json'), {'permissions': {'allow': ['Bash(git status)']}})
        self.assertEqual(self.read_json('.codex/hooks.json'), {'hooks': {'SessionStart': [{'hooks': [own_hook]}]}})
        self.assertEqual(self.read_json('.agents/hooks.json'), {'kendi': {'Stop': [own_hook]}})
        self.assertEqual(result.get('kept_user_text'), ['.agents/hooks.json', '.claude/settings.local.json', '.codex/hooks.json'])

    def test_hook_files_with_a_byte_order_mark_keep_user_entries(self):
        # Windows PowerShell 5.1 (Set-Content -Encoding UTF8) and many editors save JSON with a
        # UTF-8 BOM; install and update read these files as plain UTF-8 and stopped with
        # "Unexpected UTF-8 BOM (decode using utf-8-sig)".
        own_hook = {'type': 'command', 'command': 'echo kendi-hook'}
        bom = b'\xef\xbb\xbf'
        plain = {name: json.dumps({'hooks': {'Stop': [{'hooks': [own_hook]}]}}, indent=2).encode('utf-8')
                 for name in ('.claude/settings.json', '.claude/settings.local.json', '.codex/hooks.json')}
        plain['.agents/hooks.json'] = json.dumps({'kendi': {'Stop': [own_hook]}}, indent=2).encode('utf-8')
        for via in ('none', 'update'):
            with self.subTest(via=via):
                self.fresh()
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
                    if name == '.agents/hooks.json':
                        self.assertEqual(data['kendi'], {'Stop': [own_hook]})
                        self.assertEqual(set(data['beyin-v3']), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
                        continue
                    handlers = [h for group in data['hooks']['Stop'] for h in group['hooks']]
                    self.assertIn(own_hook, handlers, name)
                    if name != '.claude/settings.json':  # V3 adds its own hooks to the other two
                        self.assertEqual(len(handlers), 2, name)
                        self.assertEqual(set(data['hooks']), {'SessionStart', 'UserPromptSubmit', 'Stop',
                                                              'PostToolUse', 'PreCompact', 'SessionEnd'}, name)
                self.uninstall()
                for name, data in seeded.items():
                    self.assertEqual(self.path(name).read_bytes(), data, name)

    def test_existing_hook_files_get_original_back_with_later_entries(self):
        untouched = self.seed('.codex/hooks.json', json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo dur'}]}]}}))
        # A V2 entry install retires comes back next to the permission added after install.
        legacy = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"', 'timeout': 15}]}]}}
        self.seed('.claude/settings.local.json', json.dumps(dict(legacy, permissions={'allow': ['Bash(ls)']})))
        self.install()
        self.assertNotIn('session-start.sh', self.path('.claude/settings.local.json').read_text(encoding='utf-8'))
        self.edit_json('.claude/settings.local.json', lambda d: d['permissions']['allow'].append('Bash(git status)'))
        self.install()
        self.uninstall()
        self.assertEqual(self.path('.codex/hooks.json').read_bytes(), untouched)
        self.assertEqual(self.read_json('.claude/settings.local.json'),
                         dict(legacy, permissions={'allow': ['Bash(ls)', 'Bash(git status)']}))

    def test_an_empty_hook_list_from_before_does_not_stop_the_uninstall(self):
        mine = {'hooks': [{'type': 'command', 'command': 'echo benim'}]}
        names = ('.claude/settings.json', '.claude/settings.local.json', '.codex/hooks.json')
        for empty in ({}, {'Stop': []}, {'Stop': [{'hooks': []}]}):
            # One vault per list: the installer treats each of the three files on its own.
            self.fresh()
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

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_restored_files_keep_their_permissions(self):
        files = {'.claude/settings.json': 0o644, 'AGENTS.md': 0o644, '.codex/config.toml': 0o600}
        for name, mode in files.items():
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_text({'.json': '{"model": "m1"}', '.md': RULES, '.toml': 'model = "m1"\n'}[path.suffix], encoding='utf-8')
            path.chmod(mode)
        runner = self.vault / '.claude/hooks/session-start.sh'
        runner.parent.mkdir()
        runner.write_bytes((ROOT / 'template/.claude/hooks/session-start.sh').read_bytes())
        runner.chmod(0o755)
        self.install()
        self.assertIn(b'LEGACY_RETIRED', runner.read_bytes())
        self.uninstall()
        self.assertEqual({name: (self.vault / name).stat().st_mode & 0o777 for name in files}, files)
        self.assertEqual(runner.stat().st_mode & 0o777, 0o755)

    def test_a_hook_entry_of_an_unknown_shape_is_not_dropped(self):
        path = self.vault / '.claude/settings.local.json'
        path.parent.mkdir()
        flat = {'matcher': 'x', 'type': 'command', 'command': '/benim.sh'}
        path.write_text(json.dumps({'hooks': {'Stop': [flat]}}), encoding='utf-8')
        self.install()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': 'echo benim'}]})
        path.write_text(json.dumps(data), encoding='utf-8')
        self.assertIn(CONFLICT, self.uninstall_conflict())
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), data)

    def test_the_advice_to_delete_the_state_folder_names_the_only_copy_of_an_edit(self):
        name = '.claude/skills/beyin/SKILL.md'
        self.install()
        self.append(name, NOTE)
        self.assertIn('changed-files', self.ok(self.path('beyin.py'), 'kaldir', '--json')['message'])
        result = self.install('--uninstall', '--restore-changed')
        self.assertIn(NOTE, (Path(result['restored_changed']['folder']) / name).read_text(encoding='utf-8'))
        self.assertIn('changed-files', '\n'.join(result['remaining']))

    def test_an_edited_settings_file_keeps_its_key_order(self):
        mine = {'hooks': [{'type': 'command', 'command': 'echo benim'}]}
        path = self.vault / '.claude/settings.json'
        path.parent.mkdir()
        path.write_text(json.dumps({'model': 'm1', 'hooks': {'Stop': [mine]}, 'env': {'A': '1'}}), encoding='utf-8')
        self.install()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['env']['B'] = '2'
        path.write_text(json.dumps(data), encoding='utf-8')
        self.uninstall()
        after = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(after, {'model': 'm1', 'hooks': {'Stop': [mine]}, 'env': {'A': '1', 'B': '2'}})
        self.assertEqual(list(after), ['model', 'hooks', 'env'])
        # The same when the edit has to be merged with an empty list from before the install.
        self.fresh()
        path = self.vault / '.claude/settings.json'
        path.parent.mkdir()
        keys = ['z', 'model', 'env', 'b', 'y', 'c', 'x', 'd']
        path.write_text(json.dumps(dict({key: 1 for key in keys}, hooks={'Stop': []})), encoding='utf-8')
        self.install()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['z'] = 2
        path.write_text(json.dumps(data), encoding='utf-8')
        self.uninstall()
        after = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual([key for key in after if key != 'hooks'], keys)
        self.assertEqual(after['z'], 2)

    def test_codex_config_with_hooks_already_on_is_left_alone(self):
        for text in ('features = { hooks = true }\n', '[features]\n  hooks = true # benim\n', '[features]\n"hooks" = true\n', '[features]\nhooks = true # benim\n',
                     '\ufeff[features]\r\n\thooks = true\r\nother = false\r\n', 'features.hooks = true\n'):
            with self.subTest(text=text):
                self.fresh()
                path = self.vault / '.codex/config.toml'
                path.parent.mkdir()
                path.write_bytes(text.encode('utf-8'))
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
        self.fresh()
        path = self.vault / '.codex/config.toml'
        path.parent.mkdir()
        path.write_text('features = { hooks = true }\n', encoding='utf-8')
        self.install()
        path.write_bytes(b'[features]\nhooks = true\n')
        self.uninstall()
        self.assertEqual(path.read_bytes(), b'[features]\nhooks = true\n')

    def test_codex_line_rewritten_by_an_older_version_comes_back(self):
        for text, older in (('[features]\nhooks = true # benim\n', '[features]\nhooks = true\n'),
                            ('\ufeff[features]\nhooks = true\n', '\ufeff[features]\nhooks = true\n\n[features]\nhooks = true\n')):
            with self.subTest(text=text):
                self.fresh()
                path = self.vault / '.codex/config.toml'
                path.parent.mkdir()
                path.write_bytes(text.encode('utf-8'))
                self.install()
                # What 3.33.0 and older wrote, and recorded, for this file.
                path.write_bytes(older.encode('utf-8'))
                record = self.state / 'v3-install.json'
                manifest = json.loads(record.read_text(encoding='utf-8'))
                manifest['files']['.codex/config.toml'].update(
                    installed_content=base64.b64encode(older.encode('utf-8')).decode('ascii'),
                    installed_hash=hashlib.sha256(older.encode('utf-8')).hexdigest())
                record.write_text(json.dumps(manifest), encoding='utf-8')
                self.uninstall()
                self.assertEqual(path.read_bytes(), text.encode('utf-8'))

    def test_codex_hooks_comment_added_after_install_stays(self):
        name = '.codex/config.toml'
        for extra in ((), ('--restore-changed',)):
            with self.subTest(extra=extra):
                self.fresh()
                self.install()
                path = self.path(name)
                path.write_bytes(path.read_bytes().replace(b'hooks = true', b'hooks = true # Beyin'))
                result = self.install('--uninstall', *extra)
                self.assertIn(name, result['kept_user_text'])
                self.assertEqual(path.read_bytes().strip(), b'# Beyin')

    def test_codex_hooks_comment_does_not_hide_a_changed_switch(self):
        self.install()
        name = '.codex/config.toml'
        path = self.path(name)
        installed = path.read_bytes()
        for line in (b'hooks = false # Beyin', b'other = true # Beyin', b'hooks = "true # x"'):
            with self.subTest(line=line):
                edited = installed.replace(b'hooks = true', line)
                path.write_bytes(edited)
                self.assertIn(CONFLICT + name, self.uninstall_conflict())
                self.assertEqual(path.read_bytes(), edited)

    def test_codex_config_keeps_user_tables(self):
        profile = '\n[profiles.kendi]\nmodel = "x"\n'
        self.install()
        self.append('.codex/config.toml', profile)
        self.install()
        self.uninstall()
        text = self.path('.codex/config.toml').read_text(encoding='utf-8')
        self.assertEqual(text.strip(), profile.strip())
        # An existing [features] table gets its own hooks value back; untouched files come back byte for byte.
        self.fresh()
        original = self.seed('.codex/config.toml', '[features]\nhooks = false\nweb_search = true\n')
        self.install()
        self.assertIn('hooks = true', self.path('.codex/config.toml').read_text(encoding='utf-8'))
        self.append('.codex/config.toml', profile)
        self.install()
        self.uninstall()
        self.assertEqual(self.path('.codex/config.toml').read_bytes(), original + profile.encode('utf-8'))
        self.fresh()
        original = self.seed('.codex/config.toml', '[features]\nweb_search = true\n')
        self.install()
        self.install()
        self.uninstall()
        self.assertEqual(self.path('.codex/config.toml').read_bytes(), original)

    def test_untouched_install_still_removes_every_created_file(self):
        self.own_process = True
        self.install()
        self.install()
        result = self.uninstall()
        self.assertNotIn('kept_user_text', result)
        for name in CREATED:
            self.assertFalse(self.path(name).exists(), name)

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores directory permissions')
    def test_uninstall_stopped_part_way_finishes_on_rerun(self):
        self.install()
        files = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        # The last file uninstall deletes, so the files before it are already gone when it fails.
        blocked = self.path([name for name, item in files.items() if item.get('original') is None][-1])
        if os.name == 'nt':
            holder = open(blocked, 'rb')  # an editor or antivirus scan holding the file: no delete
            release = holder.close
        else:
            mode = blocked.parent.stat().st_mode
            blocked.parent.chmod(0o500)
            release = lambda: blocked.parent.chmod(mode)
        try:
            failed = self.run_cli(ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state, '--uninstall')
        finally:
            release()
        self.assertEqual(failed.returncode, 1, failed.stdout)
        self.assertTrue(blocked.exists())
        result = self.uninstall()
        self.assertEqual(result['status'], 'uninstalled')
        self.assertFalse((self.state / 'v3-install.json').exists())
        for name, item in files.items():
            if item.get('original') is None:
                self.assertFalse(self.path(name).exists(), name)
        self.assertEqual(self.install()['status'], 'installed')

    def interrupted_uninstall(self):
        """Stop an uninstall at the last file it deletes; return the record's file list."""
        files = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        created = [name for name, item in files.items() if item.get('original') is None]
        blocked = self.path(created[-1])
        if os.name == 'nt':
            holder = open(blocked, 'rb')
            release = holder.close
        else:
            mode = blocked.parent.stat().st_mode
            blocked.parent.chmod(0o500)
            release = lambda: blocked.parent.chmod(mode)
        try:
            failed = self.run_cli(ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state, '--uninstall')
        finally:
            release()
        self.assertEqual(failed.returncode, 1, failed.stdout)
        self.assertTrue(blocked.exists())
        self.assertFalse(self.path(created[0]).exists(), created[0])  # earlier files are already gone
        return files

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores directory permissions')
    def test_resumed_uninstall_reports_what_it_restored(self):
        self.install()
        files = self.interrupted_uninstall()
        result = self.uninstall()
        self.assertEqual(result['status'], 'uninstalled')
        self.assertEqual(result['restored'], len(files))

    def stop_uninstall(self, stop_after):
        """Stop an uninstall after the file `stop_after` is done; None stops it before the first one."""
        import importlib.util
        spec = importlib.util.spec_from_file_location('v3_uninstall_stop', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        load = importlib.util.module_from_spec

        def with_stop(spec):
            module = load(spec)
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
        for stop_after in ('AGENTS.md', '.claude/settings.local.json', None, 'v3-install.json'):
            with self.subTest(stop_after=stop_after):
                self.fresh()
                self.seed('CLAUDE.md', CLAUDE)
                self.seed('.claude/settings.local.json', '{"model": "opus"}\n')
                self.install()
                self.stop_uninstall(stop_after)
                settings = json.loads(self.path('.claude/settings.local.json').read_text(encoding='utf-8'))
                settings['kendi'] = True
                self.path('.claude/settings.local.json').write_text(json.dumps(settings), encoding='utf-8')
                with open(self.path('CLAUDE.md'), 'a', encoding='utf-8', newline='') as stream:
                    stream.write(NOTE)
                self.path('AGENTS.md').unlink(missing_ok=True)
                result = self.uninstall()
                self.assertTrue(result['resumed'])
                self.assertEqual(json.loads(self.path('.claude/settings.local.json').read_text(encoding='utf-8')),
                                 {'model': 'opus', 'kendi': True})
                self.assertEqual(self.path('CLAUDE.md').read_text(encoding='utf-8').replace('\n\n', '\n'), CLAUDE + NOTE)
                self.assertFalse(self.path('AGENTS.md').exists())
                self.assertFalse(self.path('beyin.py').exists())
                self.assertFalse((self.state / 'update-journal.json').exists())

    def test_a_codex_config_edited_after_a_stopped_uninstall_does_not_block_it(self):
        self.seed('.codex/config.toml', '[features]\nhooks = false\n')
        self.install()
        self.stop_uninstall('.codex/config.toml')
        with open(self.path('.codex/config.toml'), 'a', encoding='utf-8', newline='') as stream:
            stream.write('# benim notum\n')
        self.install('--uninstall', '--restore-changed')
        self.assertEqual(self.path('.codex/config.toml').read_text(encoding='utf-8'), '[features]\nhooks = false\n# benim notum\n')
        self.assertFalse(self.path('beyin.py').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores directory permissions')
    def test_install_after_a_stopped_uninstall_installs(self):
        self.install()
        self.interrupted_uninstall()
        result = self.install()
        self.assertEqual(result['status'], 'installed')
        self.assertNotIn('install_resumed', result)
        self.assertTrue(self.path('beyin.py').is_file())
        self.assertTrue((self.state / 'v3-install.json').is_file())

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores directory permissions')
    def test_rollback_refuses_a_stopped_uninstall_and_keeps_the_update_backup(self):
        import importlib.util
        self.install()
        backup = self.state / 'last-update.json'
        backup.write_bytes(b'{"schema": 1, "synthetic": "previous update backup"}\n')
        self.interrupted_uninstall()
        spec = importlib.util.spec_from_file_location('v3_uninstall_rollback', ROOT / 'template/.claude/scripts/beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        with self.assertRaises(ValueError) as refused:
            updater.rollback(self.vault, self.state)
        self.assertIn('uninstall', str(refused.exception))
        self.assertTrue(backup.is_file())
        self.assertTrue((self.state / 'update-journal.json').is_file())

    def test_uninstall_does_not_need_a_healthy_index(self):
        import sqlite3
        from contextlib import closing
        self.install()
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('DROP TABLE IF EXISTS records')
            db.execute('CREATE TABLE records(id TEXT)')  # an index this runtime cannot read
        result = self.run_cli(ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state, '--uninstall')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_uninstall_plans_under_the_lock_a_concurrent_install_needs(self):
        import importlib.util
        from concurrent.futures import ThreadPoolExecutor
        import sqlite3
        from types import SimpleNamespace
        self.install()
        spec = importlib.util.spec_from_file_location('v3_uninstall_race', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        update_spec = importlib.util.spec_from_file_location('v3_uninstall_race_lock', ROOT / 'template/.claude/scripts/beyin_v3_update.py')
        updater = importlib.util.module_from_spec(update_spec)
        update_spec.loader.exec_module(updater)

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

    def test_changed_managed_part_still_conflicts_without_writing(self):
        self.install()
        self.append('AGENTS.md', NOTE)
        self.install()
        agents = self.path('AGENTS.md')
        cases = (
            ('AGENTS.md', lambda: agents.write_text(agents.read_text(encoding='utf-8').replace(
                'beyin.py sync', 'beyin.py sync # benim'), encoding='utf-8')),
            ('.claude/settings.local.json', lambda: self.edit_json('.claude/settings.local.json',
                                                                   lambda d: d['hooks'].pop('Stop'))),
            ('.kiro/skills/beyin/SKILL.md', lambda: self.append('.kiro/skills/beyin/SKILL.md', NOTE)),
        )
        for name, change in cases:
            with self.subTest(file=name):
                saved = self.path(name).read_bytes()
                change()
                before = self.snapshot()
                self.assertIn(CONFLICT + name, self.uninstall_conflict())
                self.assertEqual(self.snapshot(), before)
                self.path(name).write_bytes(saved)
        self.uninstall()
        self.assertEqual(agents.read_text(encoding='utf-8'), NOTE)


if __name__ == '__main__':
    unittest.main()
