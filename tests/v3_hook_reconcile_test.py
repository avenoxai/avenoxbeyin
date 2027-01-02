#!/usr/bin/env python3
"""Offline tests for explicit hook reconciliation (#205)."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import unittest
from unittest import mock

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, clean_environ, isolated_env

CLAUDE = '.claude/settings.local.json'
LAUNCHER = ('Beyni Guncelle.cmd' if os.name == 'nt' else
            'Beyni Güncelle.command' if sys.platform == 'darwin' else 'Beyni Güncelle.sh')


def decoded_command(command):
    import base64
    import re
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.IGNORECASE)
    return base64.b64decode(match.group(1)).decode("utf-16le") if match else command


class HookReconcileTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / "Synthetic Beyin Space"
        self.vault.mkdir()
        self.state = self.root / "state outside vault"
        self.env = isolated_env(self.root / 'home')
        self.enterContext(clean_environ(**self.env))
        self.enterContext(mock.patch.object(sys, 'path',
            [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'scripts'), *sys.path]))
        import install_v3
        self.installer = install_v3
        self.main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
        self.record = self.state / 'v3-install.json'

    def success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, *args):
        return self.success(install_here(self.vault, self.state, self.env, *args, cwd=self.vault))

    def installed(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        if '--human' in args:
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.decode('utf-8')
        return self.success(done)

    def raw(self, *args):
        return self.main(['--vault', str(self.vault), '--state', str(self.state), *args], return_result=True)

    def cli(self, *args):
        data, code = self.raw(*args)
        self.assertEqual(code, 0, data)
        return data

    def stale_hook_commands(self):
        old = self.root / "other account" / "Old Vault"
        return self.installer.commands([str(old.parent / 'python.exe'), str(old / '.claude/scripts/beyin_v3_hook.py'),
                                        '--vault', str(old), '--state', str(old.parent / 'state'), '--harness', 'claude'])

    def seen(self, harness):
        (self.state / "hook-done").mkdir(parents=True, exist_ok=True)
        (self.state / "hook-done" / (harness + ".json")).write_text(
            json.dumps({"harness": harness, "event": "SessionStart"}), encoding="utf-8")

    def without_events(self, *events):
        path = self.vault / CLAUDE
        data = json.loads(path.read_bytes())
        for event in events:
            data["hooks"].pop(event)
        data["hooks"].setdefault("Stop", []).append({"hooks": [{"type": "command", "command": "echo benim"}]})
        data["permissions"] = {"allow": ["Bash(ls:*)"]}
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_doctor_names_the_hook_entries_a_seen_client_lost_and_reconcile_puts_them_back(self):
        self.install()
        path = self.vault / CLAUDE
        events = list(json.loads(path.read_bytes())["hooks"])
        self.seen("claude")
        self.assertEqual(self.cli('doctor')["hook_paths"]["status"], "ok")
        (self.vault / ".codex/hooks.json").unlink()  # nobody opened Codex here: no nagging about it
        for lost in (["Stop"], events):
            with self.subTest(lost=lost):
                before = json.loads(path.read_bytes())
                self.without_events(*lost)
                report = self.cli('doctor')
                self.assertEqual(report["status"], "needs_attention")
                self.assertEqual(report["hook_paths"]["missing"], [{"file": CLAUDE, "events": lost}])
                from beyin_entry import human_result
                text = human_result(report, "doctor", "3.4.0")
                self.assertIn('claude', text.lower())
                line = next(line for line in text.splitlines() if CLAUDE in line)
                for part in (*lost, "beyin.py hook-reconcile", ".beyin-parts.json", "hooks/claude"):
                    self.assertIn(part, line)
                result = self.cli("hook-reconcile")
                row = next(row for row in result["files"] if row["file"] == CLAUDE)
                self.assertEqual((result["status"], row["added"], row["reconciled"]), ("reconciled", lost, len(lost)))
                self.assertIn(", ".join(lost), human_result(result, "hook-reconcile"))
                after = json.loads(path.read_bytes())
                self.assertEqual(after["permissions"], {"allow": ["Bash(ls:*)"]})
                own = {"hooks": [{"type": "command", "command": "echo benim"}]}
                self.assertEqual([group for group in after["hooks"].pop("Stop") if group != own],
                                 [group for group in before["hooks"].pop("Stop") if group != own])
                self.assertEqual(after["hooks"], before["hooks"])
                self.assertFalse((self.vault / '.codex/hooks.json').exists())
                self.assertTrue((self.vault / row['backup']).is_file())
                self.assertEqual(self.cli('doctor')["hook_paths"]["status"], "ok")
                self.assertEqual(self.cli("hook-reconcile")["status"], "ok")
        self.install()  # the entries are the recorded ones again, so an update does not stop

    def test_reconcile_writes_a_deleted_hook_file_again_with_beyins_entries_only(self):
        path = self.vault / CLAUDE
        path.parent.mkdir()
        path.write_text('{"permissions": {"allow": ["Bash(eski:*)"]}}', encoding="utf-8")
        self.install()
        hooks = json.loads(path.read_bytes())["hooks"]
        self.seen("claude")
        path.unlink()  # to reset the permissions
        self.assertEqual(self.cli('doctor')["hook_paths"]["missing"], [{"file": CLAUDE, "events": list(hooks)}])
        self.cli("hook-reconcile")
        self.assertEqual(json.loads(path.read_bytes()), {"hooks": hooks})
        self.assertEqual(self.cli('doctor')["hook_paths"]["status"], "ok")
        self.install()
        for bad in (None, [], dict(hooks, Stop=None)):
            with self.subTest(hooks=bad):
                path.write_bytes(json.dumps({'hooks': bad}).encode())
                self.assertIn('missing', self.cli('doctor')['hook_paths'])
                self.cli('hook-reconcile')
                self.assertEqual(json.loads(path.read_bytes()), {'hooks': hooks})
        path.write_text('{"hooks": "kapalı"}', encoding="utf-8")  # the user's own text: say so, change nothing
        self.seen("codex")
        codex = self.vault / ".codex/hooks.json"
        codex.unlink()
        raw = path.read_bytes()
        result = self.cli("hook-reconcile")
        self.assertEqual(result["unreadable_files"], [CLAUDE])
        self.assertEqual([row["file"] for row in result["files"]], [".codex/hooks.json"])  # one file does not stop the other
        self.assertEqual(path.read_bytes(), raw)
        path.write_bytes(b'{not valid json')
        self.assertEqual(self.install('--reconcile-hooks')['unreadable_files'], [CLAUDE])
        self.assertEqual(path.read_bytes(), b'{not valid json')

    def test_entries_switched_off_or_kept_in_the_shared_settings_are_not_missing(self):
        self.install()
        self.seen("claude")
        path = self.vault / CLAUDE
        data = json.loads(path.read_bytes())
        path.write_text("{}", encoding="utf-8")
        parts = self.vault / ".beyin-parts.json"
        for state in ("off", "replaced"):
            parts.write_text(json.dumps({"version": 1, "parts": {"hooks/claude": state}}), encoding="utf-8")
            self.assertNotIn("missing", self.cli('doctor')["hook_paths"])
            self.cli("hook-reconcile")
            self.assertEqual(path.read_text(encoding="utf-8"), "{}")
        parts.unlink()
        self.assertIn("missing", self.cli('doctor')["hook_paths"])
        (self.vault / ".claude/settings.json").write_text(json.dumps({"hooks": data["hooks"]}), encoding="utf-8")
        self.assertNotIn("missing", self.cli('doctor')["hook_paths"])
        self.cli("hook-reconcile")
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")


    def stale_claude_hook(self):
        self.install()
        stale = self.stale_hook_commands()[os.name == 'nt']
        path = self.vault / CLAUDE
        data = json.loads(path.read_bytes())
        start = data['hooks']['SessionStart']
        start[0]['hooks'][0]['command'] = stale
        start.append({'hooks': [{'type': 'command', 'command': 'echo user-owned-custom-hook'}]})
        path.write_text(json.dumps(data), encoding='utf-8')
        return path, stale

    def test_repair_preserves_user_hooks_and_original_backup(self):
        path, stale = self.stale_claude_hook()
        original = path.read_bytes()
        self.assertEqual(self.cli('doctor')['hook_paths']['status'], 'stale')
        self.assertIn('hook-reconcile', self.installed('doctor', '--human'))
        text = self.installed('hook-reconcile', '--human')
        self.assertIn('Hook mutabakatı tamamlandı', text)
        self.assertIn(CLAUDE, text)
        self.assertIn('.bak', text)
        self.assertNotIn('Codex', text)  # only Claude Code's file changed
        self.assertEqual(path.with_suffix('.json.bak').read_bytes(), original)
        start = json.loads(path.read_bytes())['hooks']['SessionStart']
        self.assertNotIn(stale, [h['command'] for group in start for h in group['hooks']])
        self.assertIn({'hooks': [{'type': 'command', 'command': 'echo user-owned-custom-hook'}]}, start)
        self.assertEqual(self.cli('doctor')['hook_paths']['status'], 'ok')

    def test_antigravity_session_start_and_grouped_post_tool_use_are_reconciled(self):
        # #903: SessionStart is flat, PostToolUse sits under a matcher group; a moved vault repairs both.
        self.install()
        stale_cmd = self.stale_hook_commands()[os.name == 'nt']
        path = self.vault / ".agents/hooks.json"
        data = json.loads(path.read_bytes())
        managed = data["beyin-v3"]
        managed["SessionStart"][0]["command"] = stale_cmd
        managed["PostToolUse"][0]["hooks"][0]["command"] = stale_cmd
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.assertEqual(self.cli('doctor')["hook_paths"]["status"], "stale")
        self.cli('hook-reconcile')
        managed = json.loads(path.read_bytes())["beyin-v3"]
        hook = (self.vault / ".claude/scripts/beyin_v3_hook.py").resolve()
        for event, command in (("SessionStart", managed["SessionStart"][0]["command"]),
                               ("PostToolUse", managed["PostToolUse"][0]["hooks"][0]["command"])):
            with self.subTest(event=event):
                decoded = decoded_command(command)
                self.assertNotEqual(command, stale_cmd)
                self.assertTrue(str(hook) in decoded or hook.as_posix() in decoded, decoded)
                self.assertIn("--event " + event, decoded.replace("'", "").replace('"', ""))
        self.assertTrue(managed["PostToolUse"][0]["matcher"])
        self.assertEqual(self.cli('doctor')["hook_paths"]["status"], "ok")

        data = json.loads(path.read_bytes())
        custom = {'command': 'echo user-owned-agent-command', 'timeout': 77}
        data['beyin-v3']['PreInvocation'].append(custom)
        path.write_text(json.dumps(data), encoding='utf-8')
        backup = path.with_suffix('.json.bak')
        backup.write_bytes(b'Old backup is user data')
        self.installed('hook-reconcile', '--force')
        self.assertEqual(backup.read_bytes(), b'Old backup is user data')
        first_archive = path.with_suffix('.json.1.bak')
        archived = first_archive.read_bytes()
        self.installed('hook-reconcile', '--force')
        self.assertEqual(first_archive.read_bytes(), archived)
        self.assertTrue(path.with_name(path.name + '.2.bak').is_file())
        self.assertIn(custom, json.loads(path.read_bytes())['beyin-v3']['PreInvocation'])

    def test_symlinked_hook_config_is_preserved(self):
        self.install()
        path = self.vault / '.codex/hooks.json'
        outside = self.root / 'outside-hooks.json'
        path.rename(outside)
        try:
            path.symlink_to(outside)
        except OSError:
            outside.rename(path)
            self.skipTest('symlink unavailable')
        raw = outside.read_bytes()
        result = beyin_here(self.vault, self.env, 'hook-reconcile', '--force')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_bytes(), raw)

    def test_installer_reconcile_without_state_uses_existing_custom_pin(self):
        path, _ = self.stale_claude_hook()
        result = self.success(run_here(INSTALLER, ['--vault', self.vault, '--reconcile-hooks'], self.vault, self.env))
        self.assertEqual(result['status'], 'reconciled')
        self.assertTrue(path.with_suffix('.json.bak').is_file())
        command = json.loads(path.read_bytes())['hooks']['SessionStart'][0]['hooks'][0]['command']
        self.assertIn(str(self.state.resolve()), decoded_command(command))

    def hook_states(self, vault=None):
        from beyin_v3_bridge import hook_arguments

        def commands(data):
            for key, value in data.items() if isinstance(data, dict) else enumerate(data):
                if key in ('command', 'commandWindows'):
                    yield hook_arguments(value)
                elif isinstance(value, (list, dict)):
                    yield from commands(value)

        found = {}
        for name in (CLAUDE, '.codex/hooks.json', '.agents/hooks.json', '.kiro/hooks/beyin-v3.json'):
            for args in commands(json.loads(((vault or self.vault) / name).read_bytes())):
                if any(a.replace('\\', '/').endswith(('/beyin_v3_hook.py', '/beyin_v3_kiro.py')) for a in args):
                    states = [args[i+1] for i, a in enumerate(args[:-1]) if a == '--state']
                    states += [a.split('=', 1)[1] for a in args if a.startswith('--state=')]
                    found.setdefault(name, set()).add(str(Path(states[-1]).resolve()) if states else None)
        return found if vault else found[CLAUDE]

    def copied_state(self):
        self.install()
        other = self.root / 'copied state'
        shutil.copytree(self.state, other)
        return str(other.resolve())

    def test_reconcile_moves_the_hooks_with_the_pin_even_with_bom(self):
        other = self.copied_state()
        path = self.vault / CLAUDE
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        self.installed('--state', other, 'hook-reconcile')
        self.assertEqual(json.loads((self.vault / '.beyin-runtime.json').read_bytes())['state'], other)
        self.assertEqual(self.hook_states(), {other})

    def test_doctor_reports_hooks_bound_to_another_state_and_reconcile_repairs_them(self):
        other = self.copied_state()
        self.pin(other)
        self.assertEqual(self.hook_states(), {str(self.state.resolve())})
        report = self.installed('doctor')
        self.assertEqual(report['hook_paths']['status'], 'stale', report['hook_paths'])
        self.assertIn('other_state', {row['reason'] for row in report['hook_paths']['stale']})
        self.assertEqual(self.installed('hook-reconcile')['status'], 'reconciled')
        self.assertEqual(self.hook_states(), {other})

    def test_reconcile_of_a_copied_vault_moves_every_hook_file_to_the_new_state(self):
        other = self.copied_state()
        copy = self.root / 'Copied Beyin Space'
        shutil.copytree(self.vault, copy)
        done = beyin_here(copy, self.env, '--state', other, 'hook-reconcile', '--human')
        self.assertIn('Codex değişen kancaları siz onaylayana kadar çalıştırmaz', done.stdout.decode('utf-8'), done.stderr)
        states = self.hook_states(copy)
        self.assertEqual(set(states), {CLAUDE, '.codex/hooks.json', '.agents/hooks.json',
                                       '.kiro/hooks/beyin-v3.json'})
        for name, found in states.items():
            self.assertEqual(found, {other}, name)

    def test_doctor_reads_every_form_of_the_hook_state(self):
        self.install()
        old = str(self.root / 'old state')
        hook = str((self.vault / '.claude/scripts/beyin_v3_hook.py').resolve())
        here, state = str(self.vault.resolve()), str(self.state.resolve())
        def commands(*state_args):
            return self.installer.commands([sys.executable, hook, '--vault', here, *state_args, '--harness', 'codex'])
        native = os.name == 'nt'
        path = self.vault / '.codex/hooks.json'
        saved = path.read_bytes()
        for key, cmd in [('command', commands('--state', '')[native]),
                         ('commandWindows', commands('--state', old)[1]),
                         ('command', commands('--state=' + old)[native]),
                         ('command', commands('--state', state, '--state', old)[native])]:
            with self.subTest(form=key):
                data = json.loads(saved)
                data['hooks']['SessionStart'][0]['hooks'][0][key] = cmd
                path.write_text(json.dumps(data, indent=2), encoding='utf-8')
                report = self.cli('doctor')['hook_paths']
                self.assertEqual(report['status'], 'stale', report)
                self.assertIn('other_state', {row['reason'] for row in report['stale']})

    def moved_vault(self):
        self.install()
        self.vault = self.vault.rename(self.root / 'Moved Vault')
        return self.vault / CLAUDE

    def check_hash(self, name):
        row = json.loads(self.record.read_bytes())['files'][name]
        self.assertEqual(row['installed_hash'], hashlib.sha256((self.vault / name).read_bytes()).hexdigest())

    def test_reconcile_does_not_adopt_user_settings(self):
        path = self.moved_vault()
        data = json.loads(path.read_bytes())
        data['user_setting'] = 'preserve me'
        data['permissions'] = {'allow': ['Bash(git status)']}  # what Claude Code adds by itself
        path.write_text(json.dumps(data))
        self.assertEqual(self.installed('hook-reconcile')['status'], 'reconciled')
        # The record follows the reconciled hook commands but never takes the user's own keys (#353).
        import base64
        record = json.loads(self.record.read_bytes())['files'][CLAUDE]
        baseline = json.loads(base64.b64decode(record['installed_content']))
        self.assertNotIn('user_setting', baseline)
        self.assertNotIn('permissions', baseline)
        self.assertEqual(self.install('--uninstall')['status'], 'uninstalled')
        left = json.loads(path.read_bytes())
        self.assertEqual(left['user_setting'], 'preserve me')
        self.assertEqual(left['permissions'], {'allow': ['Bash(git status)']})
        self.assertNotIn('hooks', left)

    def test_failed_record_write_is_reported_and_force_repairs_it(self):
        self.moved_vault()
        record = self.record
        before = record.read_bytes()
        def snapshot():
            return {p: p.read_bytes() for p in self.vault.rglob('*') if p.is_file() and p.suffix != '.bak'}
        vault_before = snapshot()
        cli = self.main.__globals__
        write = cli['_write_hook_json']
        refused = []

        def refuse_record(path, data):
            if Path(path) == record.resolve():
                refused.append(path)
                raise PermissionError(13, 'Permission denied', str(path))
            return write(path, data)

        with mock.patch.dict(cli, _write_hook_json=refuse_record):
            error, code = self.raw('hook-reconcile')
        self.assertEqual(len(refused), 1, error)  # the setup must reach the record write
        self.assertNotEqual(code, 0, error)
        self.assertIn('v3-install.json', error['message'])
        self.assertEqual(record.read_bytes(), before)
        self.assertEqual(snapshot(), vault_before)
        self.installed('hook-reconcile', '--force')
        self.assertEqual(self.cli('doctor')['hook_paths']['status'], 'ok')
        self.check_hash(CLAUDE)
        self.install('--uninstall')

    def test_a_hook_file_saved_while_the_write_waits_is_kept(self):
        settings = self.moved_vault()
        files = self.main.__globals__['_files']()
        real, saved = os.replace, []

        def busy(source, target):
            if Path(target) == settings.resolve() and not saved:
                saved.append(b'{"kullanici": true}')
                settings.write_bytes(saved[0])
                error = PermissionError(13, 'synthetic refusal', str(source))
                error.winerror = 32
                raise error
            return real(source, target)

        class Windows:
            name = 'nt'

            def __getattr__(self, name):
                return getattr(os, name)

        with mock.patch.object(os, 'replace', busy), mock.patch.object(files, 'os', Windows()):
            error, code = self.raw('hook-reconcile')
        self.assertEqual(settings.read_bytes(), saved[0])
        self.assertNotEqual(code, 0)
        self.assertIn('preserved', error['message'])

    def test_hash_only_hook_record_follows_the_reconcile(self):
        self.moved_vault()
        record = self.record
        manifest = json.loads(record.read_bytes())
        manifest['files'][CLAUDE].pop('installed_content')  # an older record keeps only the hash
        record.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        self.installed('hook-reconcile')
        self.install('--uninstall')

    def test_hook_reconcile_syncs_runtime_json_and_launchers_and_manifest(self):
        self.moved_vault()
        runtime_path = self.vault / '.beyin-runtime.json'
        old_runtime_bytes = self.pin(str(self.root / 'stale-state'))
        launcher_path = self.vault / LAUNCHER
        old_launcher_bytes = launcher_path.read_bytes()
        recon_data = self.installed('--state', self.state, 'hook-reconcile')
        self.assertEqual(recon_data['status'], 'reconciled')
        reconciled_file_names = [f['file'] for f in recon_data['files']]
        self.assertIn('.beyin-runtime.json', reconciled_file_names)
        self.assertEqual(self.vault.joinpath('.beyin-runtime.json.bak').read_bytes(), old_runtime_bytes)
        self.assertEqual(json.loads(runtime_path.read_bytes())['state'], str(self.state.resolve()))

        self.assertEqual(LAUNCHER in reconciled_file_names, os.name == 'nt')
        self.assertEqual(launcher_path.read_bytes() != old_launcher_bytes, os.name == 'nt')
        if os.name == 'nt':
            self.assertEqual(launcher_path.with_name(LAUNCHER + '.bak').read_bytes(), old_launcher_bytes)
        for name in ('.beyin-runtime.json', LAUNCHER, CLAUDE):
            self.check_hash(name)
        # #353 A reconciled installation must still uninstall.
        self.assertEqual(self.install('--uninstall')['status'], 'uninstalled')

    def test_a_rollback_after_a_reconcile_still_undoes_the_update(self):
        self.install('--version', '3.0.1')
        launcher, plugin = (self.vault / name for name in (LAUNCHER, '.opencode/plugins/beyin-v3.js'))
        first = launcher.read_bytes(), plugin.read_bytes()
        self.install('--version', '3.0.2')
        settings = self.vault / CLAUDE
        data = json.loads(settings.read_bytes())
        data['permissions'] = {'allow': ['Bash(ls:*)']}
        settings.write_text(json.dumps(data), encoding='utf-8')
        with mock.patch.object(sys, 'executable', str(self.root / 'new python' / 'python3')):
            self.assertEqual(self.cli('hook-reconcile')['status'], 'reconciled')
        self.assertNotEqual(plugin.read_bytes(), first[1])
        self.assertEqual(self.installed('rollback')['version'], '3.0.1')
        self.assertEqual((launcher.read_bytes(), plugin.read_bytes()), first)
        self.assertEqual(json.loads(settings.read_bytes())['permissions'], {'allow': ['Bash(ls:*)']})

    def test_linked_launcher_stays_and_the_rest_is_reconciled_with_its_record(self):
        self.install()
        launcher, own = self.vault / LAUNCHER, self.root / 'own launcher'
        os.replace(launcher, own)
        try:
            launcher.symlink_to(own)
        except OSError:
            self.skipTest('symlink unavailable')
        before = own.read_bytes()
        result = self.cli('hook-reconcile', '--force')
        self.assertEqual(result['status'], 'reconciled')
        self.assertIn(CLAUDE, [row['file'] for row in result['files']])
        self.assertTrue(launcher.is_symlink())
        self.assertEqual(own.read_bytes(), before)
        self.assertFalse(launcher.with_name(LAUNCHER + '.bak').exists())
        self.check_hash(CLAUDE)

    def pin(self, state):
        path = self.vault / '.beyin-runtime.json'
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), state=state), indent=2) + '\n',
                        encoding='utf-8')
        return path.read_bytes()

    def test_custom_pin_of_the_other_system_stays_until_forced(self):
        # Two systems open one vault folder (#1768); the other one keeps its state outside the default place.
        self.install()
        theirs = '/mnt/veri/beyin-state' if os.name == 'nt' else 'E:\\Beyin-State'
        before = self.pin(theirs)
        runtime = self.vault / '.beyin-runtime.json'
        result = self.installed('hook-reconcile')
        self.assertEqual(result['status'], 'reconciled')
        self.assertEqual(runtime.read_bytes(), before)
        self.assertFalse(runtime.with_name(runtime.name + '.bak').exists())
        (here,) = self.hook_states()
        self.assertNotEqual(here, str(self.state.resolve()))
        self.assertEqual(result['kept_state_pin'], {'pinned': theirs, 'hooks_state': here})
        again = self.installed('hook-reconcile')
        self.assertEqual((again['status'], again['kept_state_pin']), ('pin_kept', result['kept_state_pin']))
        self.assertIn('--force', again['message'])
        text = self.installed('--state', here, 'hook-reconcile', '--human')
        self.assertNotIn('zaten güncel', text)
        for part in (theirs, '--force'):
            self.assertIn(part, text)
        self.assertEqual(runtime.read_bytes(), before)
        # An adapter this system has no install record for stays stale: still nothing to call current.
        adapter = self.vault / '.pi/extensions/beyin-v3.ts'
        installed = adapter.read_bytes()
        here_json = json.dumps(str(self.vault.resolve())).encode('utf-8')
        self.assertIn(here_json, installed)
        adapter.write_bytes(installed.replace(here_json, json.dumps(str(self.root / 'eski kasa')).encode('utf-8')))
        self.assertEqual(self.installed('hook-reconcile')['status'], 'pin_kept')
        self.assertNotIn('guncel', self.installed('hook-reconcile', '--human'))
        adapter.write_bytes(installed)
        forced = self.installed('hook-reconcile', '--force')
        self.assertNotIn('kept_state_pin', forced)
        self.assertEqual(json.loads(runtime.read_bytes())['state'], here)
        self.assertEqual(self.hook_states(), {here})

    def test_default_pin_of_the_other_system_is_replaced_as_before(self):
        self.install()
        self.pin('/home/ada/.local/state/beyin-v3/0123456789abcdef' if os.name == 'nt'
                 else 'C:\\Users\\Ada\\AppData\\Local\\beyin-v3\\0123456789abcdef')
        result = self.installed('hook-reconcile')
        self.assertNotIn('kept_state_pin', result)
        (here,) = self.hook_states()
        self.assertEqual(json.loads((self.vault / '.beyin-runtime.json').read_bytes())['state'], here)

    @unittest.skipIf(os.name == 'nt', 'commandWindows belongs to this machine on Windows')
    def test_windows_command_of_a_shared_vault_stays_until_forced(self):
        self.install()
        theirs = self.installer.commands(['C:\\Python314\\python.exe', 'E:\\Kasa\\.claude\\scripts\\beyin_v3_hook.py',
                                     '--vault', 'E:\\Kasa', '--state', 'E:\\Beyin-State', '--harness', 'codex'])[1]
        path = self.vault / '.codex/hooks.json'
        def handlers():
            data = json.loads(path.read_bytes())
            return data, [h for groups in data['hooks'].values() for group in groups for h in group['hooks']]
        data, rows = handlers()
        for row in rows:
            row.update(command=theirs, commandWindows=theirs)
        # A second Beyin handler of one event without a Windows path is repaired, not given the first one's.
        stale = self.stale_hook_commands()
        data['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': stale[0], 'commandWindows': stale[1]}]})
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.installed('hook-reconcile')
        stop = [h['commandWindows'] for group in handlers()[0]['hooks']['Stop'] for h in group['hooks']]
        self.assertEqual(stop[0], theirs)
        self.assertIn(str(self.state.resolve()), decoded_command(stop[1]))
        data, rows = handlers()
        data['hooks']['Stop'].pop()
        for row in rows:
            row.update(command=theirs)
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.assertEqual(self.cli('doctor')['hook_paths']['status'], 'stale')
        self.installed('hook-reconcile')
        rows = handlers()[1]
        self.assertEqual({row['commandWindows'] for row in rows}, {theirs})
        for row in rows:
            self.assertIn(str(self.state.resolve()), row['command'])
        self.assertEqual(self.cli('doctor')['hook_paths']['status'], 'ok')
        # The install record follows, so an update or uninstall does not read the kept command as a user edit.
        self.install('--plan')
        self.installed('hook-reconcile', '--force')
        self.assertNotIn(theirs, {row['commandWindows'] for row in handlers()[1]})
        self.install('--uninstall')

    def test_repair_preserves_edited_launcher_and_adapter_and_manifest_baselines(self):
        self.moved_vault()
        baseline = json.loads(self.record.read_bytes())['files']
        edited = {}
        for name in (LAUNCHER, '.claude/hermes-plugin/__init__.py'):
            path = self.vault / name
            edited[name] = path.read_bytes() + b'\n# USER CUSTOMIZATION\n'
            path.write_bytes(edited[name])
        for args in ((), ('--force',)):
            self.installed('hook-reconcile', *args)
            current = json.loads(self.record.read_bytes())['files']
            for name, data in edited.items():
                self.assertEqual((self.vault / name).read_bytes(), data)
                self.assertEqual(current[name], baseline[name])

    def test_installer_repairs_bom_settings_and_adapters_after_move(self):
        old_name = self.vault.name
        settings = self.moved_vault()
        settings.write_bytes(b'\xef\xbb\xbf' + settings.read_bytes())

        before = self.cli('doctor')['hook_paths']
        self.assertEqual(before['status'], 'stale')
        self.assertNotIn('unreadable', [f['reason'] for f in before['stale'] if f['file'] == CLAUDE])
        payload = self.install('--reconcile-hooks')
        self.assertEqual(payload['status'], 'reconciled')
        self.assertTrue(any(f['file'] == CLAUDE for f in payload['files']), payload)
        self.assertNotIn('unreadable_files', payload)
        stale_files = {item['file'] for item in before.get('stale', [])}
        reconciled_names = {entry['file'] for entry in payload['files']}
        for adapter in ('.claude/hermes-plugin/__init__.py', '.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(adapter, stale_files, before)
            self.assertIn(adapter, reconciled_names, payload)
            self.assertNotIn(old_name, (self.vault / adapter).read_text(encoding='utf-8'))
            self.assertTrue((self.vault / (adapter + '.bak')).is_file())

        after = self.cli('doctor')['hook_paths']
        self.assertEqual(after['status'], 'ok', after)
        self.assertEqual(after.get('adapters_checked'), 4, after)


if __name__ == "__main__":
    unittest.main()
