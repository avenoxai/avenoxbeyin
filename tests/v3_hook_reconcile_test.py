#!/usr/bin/env python3
"""Offline tests for explicit hook reconciliation (#205)."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import clean_environ, isolated_path, inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
INSTALLER = ROOT / "scripts/install_v3.py"
CLI = ROOT / "scripts/beyin_v3.py"
ENTRY = ROOT / "scripts/beyin_entry.py"


def decoded_command(command):
    import base64
    import re
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.IGNORECASE)
    return base64.b64decode(match.group(1)).decode("utf-16le") if match else command


class HookReconcileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-hook-reconcile-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "Synthetic Beyin Space"
        self.vault.mkdir()
        self.state = self.root / "state outside vault"
        home = self.root / "isolated-home"
        home.mkdir()
        self.env = {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "appdata"),
            "LOCALAPPDATA": str(home / "localappdata"),
            "TEMP": str(self.root),
            "TMP": str(self.root),
            "PATH": isolated_path(),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "BEYIN_V3_NO_SPAWN": "1",
        }
        for key in ("SYSTEMROOT", "WINDIR"):
            if key in os.environ:
                self.env[key] = os.environ[key]
        self.env = inherited_env(**self.env)
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))

    def install(self):
        result = subprocess.run(
            [sys.executable, str(INSTALLER), "--vault", str(self.vault), "--state", str(self.state)],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def doctor_report(self):
        doctor = subprocess.run(
            [sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state), "doctor"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        return json.loads(doctor.stdout)

    def stale_hook_commands(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_hook_installer", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        old = self.root / "other account" / "Old Vault"
        return installer.commands([
            str(self.root / "other account" / "python.exe"),
            str(old / ".claude/scripts/beyin_v3_hook.py"),
            "--vault", str(old),
            "--state", str(self.root / "other account" / "state"),
            "--harness", "claude",
        ])

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state), *args],
                                capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def seen(self, harness):
        """A processed event of this client, as the worker leaves it."""
        (self.state / "hook-done").mkdir(parents=True, exist_ok=True)
        (self.state / "hook-done" / (harness + ".json")).write_text(
            json.dumps({"harness": harness, "event": "SessionStart"}), encoding="utf-8")

    def without_events(self, *events):
        """The Claude settings as another tool or the user leaves them: these events gone, a permission and a hook added."""
        path = self.vault / ".claude/settings.local.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for event in events:
            data["hooks"].pop(event)
        data["hooks"].setdefault("Stop", []).append({"hooks": [{"type": "command", "command": "echo benim"}]})
        data["permissions"] = {"allow": ["Bash(ls:*)"]}
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_doctor_names_the_hook_entries_a_seen_client_lost_and_reconcile_puts_them_back(self):
        self.install()
        path = self.vault / ".claude/settings.local.json"
        events = list(json.loads(path.read_text(encoding="utf-8"))["hooks"])
        self.seen("claude")
        self.assertEqual(self.doctor_report()["hook_paths"]["status"], "ok")
        (self.vault / ".codex/hooks.json").unlink()  # nobody opened Codex here: no nagging about it
        for lost in (["Stop"], events):
            with self.subTest(lost=lost):
                before = json.loads(path.read_text(encoding="utf-8"))
                self.without_events(*lost)
                report = self.doctor_report()
                self.assertEqual(report["status"], "needs_attention")
                self.assertEqual(report["hook_paths"]["missing"], [{"file": ".claude/settings.local.json", "events": lost}])
                sys.path.insert(0, str(ROOT / "scripts"))
                self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
                import beyin_entry
                text = beyin_entry.human_result(report, "doctor", "3.4.0")
                self.assertNotIn("Her şey yolunda", text)
                self.assertNotIn("Oturum olayları normal", text)
                self.assertIn("claude: olay görüldü (kanca kaydı eksik)", text)
                line = next(line for line in text.splitlines() if ".claude/settings.local.json" in line)
                for part in (*lost, "beyin.py hook-reconcile", ".beyin-parts.json", "hooks/claude"):
                    self.assertIn(part, line)
                self.assertNotIn("başka bir kuruluma", text)

                result = self.cli("hook-reconcile")
                row = next(row for row in result["files"] if row["file"] == ".claude/settings.local.json")
                self.assertEqual((result["status"], row["added"], row["reconciled"]), ("reconciled", lost, len(lost)))
                self.assertIn(", ".join(lost), beyin_entry.human_result(result, "hook-reconcile"))
                after = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(after["permissions"], {"allow": ["Bash(ls:*)"]})
                own = {"hooks": [{"type": "command", "command": "echo benim"}]}
                self.assertEqual([group for group in after["hooks"].pop("Stop") if group != own],
                                 [group for group in before["hooks"].pop("Stop") if group != own])
                self.assertEqual(after["hooks"], before["hooks"])
                self.assertNotIn("permissions", json.loads((self.vault / row["backup"]).read_text(encoding="utf-8"))["hooks"])
                self.assertEqual(self.doctor_report()["hook_paths"]["status"], "ok")
                self.assertEqual(self.cli("hook-reconcile")["status"], "ok")
        self.install()  # the entries are the recorded ones again, so an update does not stop

    def test_reconcile_writes_a_deleted_hook_file_again_with_beyins_entries_only(self):
        path = self.vault / ".claude/settings.local.json"
        path.parent.mkdir()
        path.write_text('{"permissions": {"allow": ["Bash(eski:*)"]}}', encoding="utf-8")
        self.install()
        hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
        self.seen("claude")
        path.unlink()  # to reset the permissions
        self.assertEqual(self.doctor_report()["hook_paths"]["missing"], [{"file": ".claude/settings.local.json", "events": list(hooks)}])
        self.cli("hook-reconcile")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"hooks": hooks})
        self.assertEqual(self.doctor_report()["hook_paths"]["status"], "ok")
        self.install()

    def test_reconcile_follows_doctor_when_hooks_has_another_shape(self):
        self.install()
        self.seen("claude")
        path = self.vault / ".claude/settings.local.json"
        full = json.loads(path.read_text(encoding="utf-8"))["hooks"]
        for hooks, expected in ((None, full), ([], full), (dict(full, Stop=None), full)):
            with self.subTest(hooks=hooks):
                path.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
                self.assertIn("missing", self.doctor_report()["hook_paths"])
                self.cli("hook-reconcile")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"hooks": expected})
                self.assertEqual(self.doctor_report()["hook_paths"]["status"], "ok")
        path.write_text('{"hooks": "kapalı"}', encoding="utf-8")  # the user's own text: say so, change nothing
        self.seen("codex")
        codex = self.vault / ".codex/hooks.json"
        codex.unlink()
        result = self.cli("hook-reconcile")
        self.assertEqual(result["unreadable_files"], [".claude/settings.local.json"])
        self.assertEqual([row["file"] for row in result["files"]], [".codex/hooks.json"])  # one file does not stop the other
        self.assertEqual(path.read_text(encoding="utf-8"), '{"hooks": "kapalı"}')
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        from beyin_entry import human_result
        text = human_result(self.cli("hook-reconcile"), "hook-reconcile")
        self.assertIn(".claude/settings.local.json", text)
        self.assertNotIn("zaten guncel", text)

    def test_reconcile_leaves_a_client_that_never_ran_here_alone(self):
        self.install()
        self.seen("claude")
        codex = self.vault / ".codex/hooks.json"
        codex.unlink()  # never opened Codex: doctor does not miss it
        (self.vault / ".claude/settings.local.json").write_text("{}", encoding="utf-8")
        self.assertEqual([row["file"] for row in self.cli("hook-reconcile")["files"]], [".claude/settings.local.json"])
        self.assertFalse(codex.exists())

    def test_entries_switched_off_or_kept_in_the_shared_settings_are_not_missing(self):
        self.install()
        self.seen("claude")
        path = self.vault / ".claude/settings.local.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text("{}", encoding="utf-8")
        parts = self.vault / ".beyin-parts.json"
        for state in ("off", "replaced"):
            parts.write_text(json.dumps({"version": 1, "parts": {"hooks/claude": state}}), encoding="utf-8")
            self.assertNotIn("missing", self.doctor_report()["hook_paths"])
            self.cli("hook-reconcile")
            self.assertEqual(path.read_text(encoding="utf-8"), "{}")
        parts.unlink()
        self.assertIn("missing", self.doctor_report()["hook_paths"])
        # Claude Code merges settings.json with settings.local.json: the entries still run from there.
        (self.vault / ".claude/settings.json").write_text(json.dumps({"hooks": data["hooks"]}), encoding="utf-8")
        self.assertNotIn("missing", self.doctor_report()["hook_paths"])
        self.cli("hook-reconcile")
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")

    def test_hook_reconcile_noop_when_valid(self):
        self.install()
        # Hooks are valid initially; reconcile should do nothing
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_cli", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        result = cli.hook_reconcile(self.vault, self.state)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["reconciled_count"], 0)
        self.assertEqual(result["files"], [])

    def test_hook_reconcile_fixes_stale_hooks_and_creates_backup(self):
        self.install()
        stale_posix, stale_win = self.stale_hook_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix

        claude_settings = self.vault / ".claude/settings.local.json"
        data = json.loads(claude_settings.read_text(encoding="utf-8"))
        user_hook = {"type": "command", "command": "echo user-owned-custom-hook"}
        data["hooks"]["SessionStart"] = [
            {"hooks": [{"type": "command", "command": stale_cmd, "timeout": 20}]},
            {"hooks": [user_hook]},
        ]
        claude_settings.write_text(json.dumps(data, indent=2), encoding="utf-8")

        # Doctor must report stale
        report = self.doctor_report()
        self.assertEqual(report["status"], "needs_attention")
        self.assertEqual(report["hook_paths"]["status"], "stale")

        # Run hook-reconcile
        result = subprocess.run(
            [sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state), "hook-reconcile"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        recon_data = json.loads(result.stdout)
        self.assertEqual(recon_data["status"], "reconciled")
        self.assertGreaterEqual(recon_data["reconciled_count"], 1)

        # Verify backup exists and contains stale command
        backup_file = self.vault / ".claude/settings.local.json.bak"
        self.assertTrue(backup_file.is_file(), "Backup file must be created")
        backup_data = json.loads(backup_file.read_text(encoding="utf-8"))
        backup_commands = [h["command"] for g in backup_data["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertIn(stale_cmd, backup_commands)

        # Verify updated settings file
        new_data = json.loads(claude_settings.read_text(encoding="utf-8"))
        new_commands = [h["command"] for g in new_data["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertNotIn(stale_cmd, new_commands)
        # User hook is completely preserved
        self.assertIn(user_hook["command"], new_commands)

        # Doctor now reports ok
        report_after = self.doctor_report()
        self.assertEqual(report_after["hook_paths"]["status"], "ok")

    def test_antigravity_session_start_and_grouped_post_tool_use_are_reconciled(self):
        # #903: SessionStart is flat, PostToolUse sits under a matcher group; a moved vault repairs both.
        self.install()
        stale_posix, stale_win = self.stale_hook_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix
        path = self.vault / ".agents/hooks.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        managed = data["beyin-v3"]
        self.assertEqual(set(managed), {"SessionStart", "PreInvocation", "PostToolUse", "Stop"})
        managed["SessionStart"][0]["command"] = stale_cmd
        managed["PostToolUse"][0]["hooks"][0]["command"] = stale_cmd
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.assertEqual(self.doctor_report()["hook_paths"]["status"], "stale")
        result = subprocess.run(
            [sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state), "hook-reconcile"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        managed = json.loads(path.read_text(encoding="utf-8"))["beyin-v3"]
        # The installer records the resolved vault; a Windows temp root may carry an 8.3 short name.
        hook = (self.vault / ".claude/scripts/beyin_v3_hook.py").resolve()
        for event, command in (("SessionStart", managed["SessionStart"][0]["command"]),
                               ("PostToolUse", managed["PostToolUse"][0]["hooks"][0]["command"])):
            with self.subTest(event=event):
                decoded = decoded_command(command)
                self.assertNotEqual(command, stale_cmd)
                self.assertTrue(str(hook) in decoded or hook.as_posix() in decoded, decoded)
                self.assertIn("--event " + event, decoded.replace("'", "").replace('"', ""))
        self.assertTrue(managed["PostToolUse"][0]["matcher"])
        self.assertEqual(self.doctor_report()["hook_paths"]["status"], "ok")

    def test_hook_reconcile_human_output_and_doctor_hint(self):
        self.install()
        stale_posix, stale_win = self.stale_hook_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix

        claude_settings = self.vault / ".claude/settings.local.json"
        data = json.loads(claude_settings.read_text(encoding="utf-8"))
        data["hooks"]["SessionStart"] = [
            {"hooks": [{"type": "command", "command": stale_cmd, "timeout": 20}]}
        ]
        claude_settings.write_text(json.dumps(data, indent=2), encoding="utf-8")

        # Doctor human output contains reconciliation hint
        doc_res = subprocess.run(
            [sys.executable, str(self.vault / "beyin.py"), "doctor", "--human"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        doc_output = doc_res.stdout + doc_res.stderr
        self.assertIn("hook-reconcile", doc_output)

        # Run beyin.py hook-reconcile --human
        rec_res = subprocess.run(
            [sys.executable, str(self.vault / "beyin.py"), "hook-reconcile", "--human"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        rec_output = rec_res.stdout + rec_res.stderr
        self.assertEqual(rec_res.returncode, 0, rec_res.stderr)
        self.assertIn("Hook mutabakati tamamlandi", rec_output)
        self.assertIn(".claude/settings.local.json", rec_output)
        self.assertIn(".bak", rec_output)

    def test_hook_reconcile_installer_flag(self):
        self.install()
        stale_posix, stale_win = self.stale_hook_commands()
        stale_cmd = stale_win if os.name == "nt" else stale_posix

        claude_settings = self.vault / ".claude/settings.local.json"
        data = json.loads(claude_settings.read_text(encoding="utf-8"))
        data["hooks"]["SessionStart"] = [
            {"hooks": [{"type": "command", "command": stale_cmd, "timeout": 20}]}
        ]
        claude_settings.write_text(json.dumps(data, indent=2), encoding="utf-8")

        # Run install_v3.py --reconcile-hooks
        result = subprocess.run(
            [sys.executable, str(INSTALLER), "--vault", str(self.vault), "--state", str(self.state), "--reconcile-hooks"],
            capture_output=True, text=True, encoding="utf-8", cwd=self.vault, env=self.env, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        recon_data = json.loads(result.stdout)
        self.assertEqual(recon_data["status"], "reconciled")
        self.assertTrue((self.vault / ".claude/settings.local.json.bak").is_file())

    def test_force_preserves_custom_managed_group_and_every_old_backup(self):
        self.install()
        path = self.vault / '.agents/hooks.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        custom = {'command': 'echo user-owned-agent-command', 'timeout': 77}
        data['beyin-v3']['PreInvocation'].append(custom)
        path.write_text(json.dumps(data), encoding='utf-8')
        backup = path.with_name(path.name + '.bak')
        backup.write_bytes(b'Old backup is user data')
        def reconcile():
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile', '--force'],
                                    env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        first = reconcile()
        self.assertEqual(backup.read_bytes(), b'Old backup is user data')
        first_archive = path.with_name(path.name + '.1.bak')
        archived = first_archive.read_bytes()
        reconcile()
        self.assertEqual(first_archive.read_bytes(), archived)
        self.assertTrue(path.with_name(path.name + '.2.bak').is_file())
        self.assertIn(custom, json.loads(path.read_text(encoding='utf-8'))['beyin-v3']['PreInvocation'])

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
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile', '--force'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_bytes(), raw)

    def test_installer_reconcile_without_state_uses_existing_custom_pin(self):
        self.install()
        stale_posix, stale_win = self.stale_hook_commands()
        path = self.vault / '.claude/settings.local.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['hooks']['SessionStart'][0]['hooks'][0]['command'] = stale_win if os.name == 'nt' else stale_posix
        path.write_text(json.dumps(data), encoding='utf-8')
        result = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--reconcile-hooks'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = json.loads(path.read_text(encoding='utf-8'))['hooks']['SessionStart'][0]['hooks'][0]['command']
        self.assertIn(str(self.state.resolve()), decoded_command(command))

    def hook_states(self):
        from beyin_v3_bridge import hook_arguments
        data = json.loads((self.vault / '.claude/settings.local.json').read_text(encoding='utf-8'))
        found = set()
        for groups in data['hooks'].values():
            for group in groups:
                for handler in group.get('hooks', []):
                    arguments = hook_arguments(handler.get('command', ''))
                    if '--state' in arguments:
                        found.add(str(Path(arguments[arguments.index('--state') + 1]).resolve()))
        return found

    def test_reconcile_with_another_state_moves_the_hooks_with_the_pin(self):
        import shutil
        self.install()
        other = self.root / 'copied state'
        shutil.copytree(self.state, other)
        beyin = [sys.executable, str(self.vault / 'beyin.py')]
        result = subprocess.run([*beyin, '--state', str(other), 'hook-reconcile'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        pin = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))['state']
        self.assertEqual(pin, str(other.resolve()))
        self.assertEqual(self.hook_states(), {str(other.resolve())})

    def test_doctor_reports_hooks_bound_to_another_state_and_reconcile_repairs_them(self):
        # The split an earlier hook-reconcile --state left behind: the pin names a copy, the hooks the original.
        import shutil
        self.install()
        other = self.root / 'copied state'
        shutil.copytree(self.state, other)
        runtime = self.vault / '.beyin-runtime.json'
        data = json.loads(runtime.read_text(encoding='utf-8'))
        data['state'] = str(other.resolve())
        runtime.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.assertEqual(self.hook_states(), {str(self.state.resolve())})
        beyin = [sys.executable, str(self.vault / 'beyin.py')]
        doctor = subprocess.run([*beyin, 'doctor'], env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        report = json.loads(doctor.stdout)
        self.assertEqual(report['hook_paths']['status'], 'stale', report['hook_paths'])
        self.assertIn('other_state', {row['reason'] for row in report['hook_paths']['stale']})
        repaired = subprocess.run([*beyin, 'hook-reconcile'], env=self.env, capture_output=True, text=True,
                                  encoding='utf-8', timeout=30)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual(json.loads(repaired.stdout)['status'], 'reconciled')
        self.assertEqual(self.hook_states(), {str(other.resolve())})

    def all_hook_states(self, vault):
        # Every managed handler of every hook file, `command` and `commandWindows`, `--state X` and `--state=X`.
        from beyin_v3_bridge import hook_arguments
        found = {}
        def walk(name, value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in ('command', 'commandWindows') and isinstance(item, str):
                        arguments = hook_arguments(item)
                        if any(a.replace('\\', '/').endswith(('/beyin_v3_hook.py', '/beyin_v3_kiro.py')) for a in arguments):
                            states = [arguments[i + 1] for i, a in enumerate(arguments[:-1]) if a == '--state']
                            states += [a[len('--state='):] for a in arguments if a.startswith('--state=')]
                            found.setdefault(name, set()).add(str(Path(states[-1]).resolve()) if states else None)
                    else:
                        walk(name, item)
            elif isinstance(value, list):
                for item in value:
                    walk(name, item)
        for name in ('.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json', '.kiro/hooks/beyin-v3.json'):
            path = vault / name
            if path.is_file():
                walk(name, json.loads(path.read_text(encoding='utf-8-sig')))
        return found

    def test_reconcile_of_a_copied_vault_moves_every_hook_file_to_the_new_state(self):
        # A copy with the original still present: each handler names another vault and another state,
        # which is more than the 20 report rows hold.
        import shutil
        self.install()
        copy = self.root / 'Copied Beyin Space'
        shutil.copytree(self.vault, copy)
        other = self.root / 'copy state'
        shutil.copytree(self.state, other)
        result = subprocess.run([sys.executable, str(copy / 'beyin.py'), '--state', str(other), 'hook-reconcile'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        states = self.all_hook_states(copy)
        self.assertEqual(set(states), {'.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json',
                                       '.kiro/hooks/beyin-v3.json'})
        for name, found in states.items():
            self.assertEqual(found, {str(other.resolve())}, name)

    def test_doctor_reads_every_form_of_the_hook_state(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_hook_installer", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.install()
        old = str(self.root / 'old state')
        hook = str((self.vault / '.claude/scripts/beyin_v3_hook.py').resolve())
        here, state = str(self.vault.resolve()), str(self.state.resolve())
        def commands(*state_args):
            return installer.commands([sys.executable, hook, '--vault', here, *state_args, '--harness', 'codex'])
        cases = {
            'commandWindows': lambda handler: handler.update(commandWindows=commands('--state', old)[1]),
            '--state=OLD': lambda handler: handler.update(command=commands('--state=' + old)[0 if os.name != 'nt' else 1]),
            '--state NEW --state OLD': lambda handler: handler.update(
                command=commands('--state', state, '--state', old)[0 if os.name != 'nt' else 1]),
        }
        path = self.vault / '.codex/hooks.json'
        saved = path.read_bytes()
        for label, change in cases.items():
            with self.subTest(form=label):
                data = json.loads(saved)
                change(data['hooks']['SessionStart'][0]['hooks'][0])
                path.write_text(json.dumps(data, indent=2), encoding='utf-8')
                report = self.doctor_report()['hook_paths']
                self.assertEqual(report['status'], 'stale', report)
                self.assertIn('other_state', {row['reason'] for row in report['stale']})
        path.write_bytes(saved)

    def test_reconcile_moves_a_hook_file_saved_with_a_byte_order_mark(self):
        import shutil
        self.install()
        path = self.vault / '.claude/settings.local.json'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        other = self.root / 'copied state'
        shutil.copytree(self.state, other)
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), '--state', str(other), 'hook-reconcile'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.all_hook_states(self.vault)['.claude/settings.local.json'], {str(other.resolve())})

    def test_reconciled_vault_uninstalls_cleanly(self):
        # Issue #353: install, simulate stale hook or reconcile, verify uninstall succeeds without conflict
        self.install()
        import shutil
        moved = self.root / 'Moved Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved
        path = self.vault / '.claude/settings.local.json'

        # Reconcile hooks
        res_recon = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile'],
                                   env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res_recon.returncode, 0, res_recon.stderr)
        self.assertEqual(json.loads(res_recon.stdout)['status'], 'reconciled')

        # Verify manifest files hash was updated
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['files']['.claude/settings.local.json']['installed_hash'],
                         hashlib.sha256(path.read_bytes()).hexdigest())

        # Uninstall must succeed without "managed file changed" conflict
        res_uninst = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                                     '--state', str(self.state), '--uninstall'],
                                    env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res_uninst.returncode, 0, res_uninst.stderr)
        self.assertEqual(json.loads(res_uninst.stdout)['status'], 'uninstalled')

    def test_reconcile_does_not_adopt_user_settings(self):
        self.install()
        import shutil
        moved = self.root / 'Moved Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved
        path = self.vault / '.claude/settings.local.json'
        data = json.loads(path.read_text())
        data['user_setting'] = 'preserve me'
        data['permissions'] = {'allow': ['Bash(git status)']}  # what Claude Code adds by itself
        path.write_text(json.dumps(data))
        res = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile'], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)['status'], 'reconciled')
        # The record follows the reconciled hook commands but never takes the user's own keys (#353).
        import base64
        record = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']['.claude/settings.local.json']
        baseline = json.loads(base64.b64decode(record['installed_content']))
        self.assertNotIn('user_setting', baseline)
        self.assertNotIn('permissions', baseline)
        uninstall = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state), '--uninstall'], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(json.loads(uninstall.stdout)['status'], 'uninstalled')
        left = json.loads(path.read_text())
        self.assertEqual(left['user_setting'], 'preserve me')
        self.assertEqual(left['permissions'], {'allow': ['Bash(git status)']})
        self.assertNotIn('hooks', left)


    def moved_vault(self):
        import shutil
        moved = self.root / 'Moved Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved

    def uninstall_result(self):
        return subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state),
                               '--uninstall'], env=self.env, capture_output=True, text=True, timeout=30)

    def test_failed_record_write_is_reported_and_force_repairs_it(self):
        import importlib.util
        from unittest import mock
        self.install()
        self.moved_vault()
        record = self.state / 'v3-install.json'
        before = record.read_bytes()
        vault_before = {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()
                        and not path.name.endswith('.bak')}
        # A file-system fault cannot hold on POSIX: the CLI opens its store first, which sets the
        # state folder back to 0o700 (MemoryStore), so only the record write itself is made to fail.
        spec = importlib.util.spec_from_file_location('v3_cli_record_fault', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        write = cli._write_hook_json
        refused = []

        def refuse_record(path, data):
            if Path(path) == record.resolve():
                refused.append(path)
                raise PermissionError(13, 'Permission denied', str(path))
            return write(path, data)

        with clean_environ(**self.env), mock.patch.object(cli, '_write_hook_json', refuse_record):
            error, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'hook-reconcile'],
                                   return_result=True)
        self.assertEqual(len(refused), 1, error)  # the setup must reach the record write
        self.assertNotEqual(code, 0, error)
        self.assertIn('v3-install.json', error['message'])
        self.assertEqual(record.read_bytes(), before)
        after = {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()
                 and not path.name.endswith('.bak')}
        self.assertEqual(after, vault_before)
        repaired = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile', '--force'],
                                  env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        # The rollback left the old hooks and record in step, so uninstall alone cannot tell a repair.
        self.assertEqual(self.doctor_report()['hook_paths']['status'], 'ok')
        settings = self.vault / '.claude/settings.local.json'
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['files']['.claude/settings.local.json']['installed_hash'],
                         hashlib.sha256(settings.read_bytes()).hexdigest())
        uninstall = self.uninstall_result()
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)

    def test_a_hook_file_saved_while_the_write_waits_is_kept(self):
        import importlib.util
        from unittest import mock
        self.install()
        self.moved_vault()
        settings = self.vault / '.claude/settings.local.json'
        spec = importlib.util.spec_from_file_location('v3_cli_busy_settings', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        files = cli._files()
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

        with clean_environ(**self.env), mock.patch.object(os, 'replace', busy), mock.patch.object(files, 'os', Windows()):
            error, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'hook-reconcile'],
                                   return_result=True)
        self.assertEqual(settings.read_bytes(), saved[0])
        self.assertNotEqual(code, 0)
        self.assertIn('preserved', error['message'])

    def test_hash_only_hook_record_follows_the_reconcile(self):
        self.install()
        record = self.state / 'v3-install.json'
        manifest = json.loads(record.read_text(encoding='utf-8'))
        manifest['files']['.claude/settings.local.json'].pop('installed_content')  # an older record keeps only the hash
        record.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        self.moved_vault()
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        uninstall = self.uninstall_result()
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)

    def test_hook_reconcile_syncs_runtime_json_and_launchers_and_manifest(self):
        self.install()
        import shutil
        moved = self.root / 'Moved Space'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved

        runtime_path = self.vault / '.beyin-runtime.json'
        rdata = json.loads(runtime_path.read_text(encoding='utf-8'))
        rdata['state'] = str(self.root / 'stale-state')
        runtime_path.write_text(json.dumps(rdata, indent=2) + '\n', encoding='utf-8')
        old_runtime_bytes = runtime_path.read_bytes()

        launcher_name = 'Beyni Guncelle.cmd' if os.name == 'nt' else ('Beyni Güncelle.command' if sys.platform == 'darwin' else 'Beyni Güncelle.sh')
        launcher_path = self.vault / launcher_name
        old_launcher_bytes = launcher_path.read_bytes() if launcher_path.is_file() else None

        # Run hook-reconcile
        recon = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), '--state', str(self.state), 'hook-reconcile'],
                               env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(recon.returncode, 0, recon.stderr)
        recon_data = json.loads(recon.stdout)
        self.assertEqual(recon_data['status'], 'reconciled')

        # Verify .beyin-runtime.json and launcher were reconciled
        reconciled_file_names = [f['file'] for f in recon_data['files']]
        self.assertIn('.beyin-runtime.json', reconciled_file_names)
        self.assertTrue(self.vault.joinpath('.beyin-runtime.json.bak').is_file())
        self.assertNotEqual(runtime_path.read_bytes(), old_runtime_bytes)
        self.assertEqual(json.loads(runtime_path.read_text(encoding='utf-8'))['state'], str(self.state.resolve()))

        if os.name == 'nt':  # padded to the byte layout of the path it is installed at
            self.assertIn(launcher_name, reconciled_file_names)
            self.assertTrue(launcher_path.with_name(launcher_name + '.bak').is_file())
            self.assertNotEqual(launcher_path.read_bytes(), old_launcher_bytes)
        else:  # it finds beyin.py beside itself, so the move leaves nothing to repair
            self.assertNotIn(launcher_name, reconciled_file_names)
            self.assertEqual(launcher_path.read_bytes(), old_launcher_bytes)

        # Verify manifest was updated with new hashes
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['files']['.beyin-runtime.json']['installed_hash'],
                         hashlib.sha256(runtime_path.read_bytes()).hexdigest())
        if launcher_path.is_file():
            self.assertEqual(manifest['files'][launcher_name]['installed_hash'],
                             hashlib.sha256(launcher_path.read_bytes()).hexdigest())

        # Update and uninstall both succeed without conflict
        res_update = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state)],
                                    env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res_update.returncode, 0, res_update.stderr)

        res_uninst = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                                     '--state', str(self.state), '--uninstall'],
                                    env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res_uninst.returncode, 0, res_uninst.stderr)
        self.assertEqual(json.loads(res_uninst.stdout)['status'], 'uninstalled')

    def pin(self, state):
        path = self.vault / '.beyin-runtime.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), state=state), indent=2) + '\n',
                        encoding='utf-8')
        return path.read_bytes()

    def reconcile(self, *arguments):
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_custom_pin_of_the_other_system_stays_until_forced(self):
        # Two systems open one vault folder (#1768); the other one keeps its state outside the default place.
        self.install()
        theirs = '/mnt/veri/beyin-state' if os.name == 'nt' else 'E:\\Beyin-State'
        before = self.pin(theirs)
        runtime = self.vault / '.beyin-runtime.json'
        result = json.loads(self.reconcile('hook-reconcile'))
        self.assertEqual(result['status'], 'reconciled')
        self.assertEqual(runtime.read_bytes(), before)
        self.assertFalse(runtime.with_name(runtime.name + '.bak').exists())
        (here,) = self.hook_states()
        self.assertNotEqual(here, str(self.state.resolve()))
        self.assertEqual(result['kept_state_pin'], {'pinned': theirs, 'hooks_state': here})
        # The hooks are repaired, so the next run changes nothing; it does not answer a plain ok.
        again = json.loads(self.reconcile('hook-reconcile'))
        self.assertEqual((again['status'], again['kept_state_pin']), ('pin_kept', result['kept_state_pin']))
        self.assertIn('--force', again['message'])
        text = self.reconcile('--state', here, 'hook-reconcile', '--human')
        self.assertIn('hala baska bir isletim sistemini gosteriyor', text)
        self.assertNotIn('zaten guncel', text)
        self.assertIn(theirs, text)
        self.assertIn('--force', text)
        self.assertEqual(runtime.read_bytes(), before)
        # An adapter this system has no install record for stays stale: still nothing to call current.
        adapter = self.vault / '.pi/extensions/beyin-v3.ts'
        installed = adapter.read_bytes()
        here_json = json.dumps(str(self.vault.resolve())).encode('utf-8')
        self.assertIn(here_json, installed)
        adapter.write_bytes(installed.replace(here_json, json.dumps(str(self.root / 'eski kasa')).encode('utf-8')))
        self.assertEqual(json.loads(self.reconcile('hook-reconcile'))['status'], 'pin_kept')
        self.assertNotIn('guncel', self.reconcile('hook-reconcile', '--human'))
        adapter.write_bytes(installed)
        # The vault moved here for good: one explicit flag takes the pin over too.
        forced = json.loads(self.reconcile('hook-reconcile', '--force'))
        self.assertNotIn('kept_state_pin', forced)
        self.assertEqual(json.loads(runtime.read_text(encoding='utf-8'))['state'], here)
        self.assertEqual(self.hook_states(), {here})

    def test_default_pin_of_the_other_system_is_replaced_as_before(self):
        self.install()
        self.pin('/home/ada/.local/state/beyin-v3/0123456789abcdef' if os.name == 'nt'
                 else 'C:\\Users\\Ada\\AppData\\Local\\beyin-v3\\0123456789abcdef')
        result = json.loads(self.reconcile('hook-reconcile'))
        self.assertNotIn('kept_state_pin', result)
        (here,) = self.hook_states()
        self.assertEqual(json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'], here)

    @unittest.skipIf(os.name == 'nt', 'commandWindows belongs to this machine on Windows')
    def test_windows_command_of_a_shared_vault_stays_until_forced(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_hook_installer", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.install()
        theirs = installer.commands(['C:\\Python314\\python.exe', 'E:\\Kasa\\.claude\\scripts\\beyin_v3_hook.py',
                                     '--vault', 'E:\\Kasa', '--state', 'E:\\Beyin-State', '--harness', 'codex'])[1]
        path = self.vault / '.codex/hooks.json'
        def handlers():
            data = json.loads(path.read_text(encoding='utf-8'))
            return data, [h for groups in data['hooks'].values() for group in groups for h in group['hooks']]
        data, rows = handlers()
        for row in rows:
            row.update(command=theirs, commandWindows=theirs)
        # A second Beyin handler of one event without a Windows path is repaired, not given the first one's.
        stale = self.stale_hook_commands()
        data['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': stale[0], 'commandWindows': stale[1]}]})
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.reconcile('hook-reconcile')
        stop = [h['commandWindows'] for group in handlers()[0]['hooks']['Stop'] for h in group['hooks']]
        self.assertEqual(stop[0], theirs)
        self.assertIn(str(self.state.resolve()), decoded_command(stop[1]))
        data, rows = handlers()
        data['hooks']['Stop'].pop()
        for row in rows:
            row.update(command=theirs)
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.assertEqual(self.doctor_report()['hook_paths']['status'], 'stale')
        self.reconcile('hook-reconcile')
        rows = handlers()[1]
        self.assertEqual({row['commandWindows'] for row in rows}, {theirs})
        for row in rows:
            self.assertIn(str(self.state.resolve()), row['command'])
        self.assertEqual(self.doctor_report()['hook_paths']['status'], 'ok')
        # The install record follows, so an update or uninstall does not read the kept command as a user edit.
        plan = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state), '--plan'],
                              env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.reconcile('hook-reconcile', '--force')
        self.assertNotIn(theirs, {row['commandWindows'] for row in handlers()[1]})
        uninstall = self.uninstall_result()
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)

    def test_other_os_path_is_read_per_system(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_cli", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        cases = (('E:\\Beyin-State', True, False), ('E:/Beyin-State', True, False), ('\\\\sunucu\\pay\\state', True, False),
                 ('/mnt/veri/state', False, True), ('//sunucu/pay/state', False, False),
                 ('goreli/state', False, False), ('E:goreli', False, False), ('', False, False), (None, False, False))
        for raw, on_posix, on_windows in cases:
            with self.subTest(raw=raw):
                self.assertEqual(cli._other_os_path(raw, windows=False), on_posix)
                self.assertEqual(cli._other_os_path(raw, windows=True), on_windows)

    def test_semantic_unchanged_runtime_json_default_layout_and_msix(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("v3_installer", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)

        base_data = {"schema": 1, "state": "C:\\Users\\Alice\\AppData\\Local\\beyin-v3\\0123456789abcdef"}
        moved_data = {"schema": 1, "state": "C:\\Users\\Bob\\AppData\\Local\\beyin-v3\\fedcba9876543210"}
        msix_data = {"schema": 1, "state": "C:\\Users\\Alice\\AppData\\Local\\Packages\\PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0\\LocalCache\\Local\\beyin-v3\\0123456789abcdef"}

        # Across moves with default layout: unchanged
        self.assertTrue(installer.semantic_unchanged(".beyin-runtime.json", json.dumps(moved_data).encode(), json.dumps(base_data).encode(), (), (), ()))
        # MSIX package redirect: unchanged
        self.assertTrue(installer.semantic_unchanged(".beyin-runtime.json", json.dumps(msix_data).encode(), json.dumps(base_data).encode(), (), (), ()))
        # Custom non-default state change must NOT be considered unchanged (must conflict)
        custom_data = {"schema": 1, "state": "D:\\CustomStateLocation"}
        self.assertFalse(installer.semantic_unchanged(".beyin-runtime.json", json.dumps(custom_data).encode(), json.dumps(base_data).encode(), (), (), ()))
        # Schema change or extra field is not unchanged
        altered_data = {"schema": 2, "state": "C:\\Users\\Alice\\AppData\\Local\\beyin-v3\\0123456789abcdef"}
        self.assertFalse(installer.semantic_unchanged(".beyin-runtime.json", json.dumps(altered_data).encode(), json.dumps(base_data).encode(), (), (), ()))

    def test_reconcile_preserves_edited_launcher_and_its_manifest_baseline(self):
        self.install()
        import shutil
        moved = self.root / 'Moved Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved
        name = 'Beyni Guncelle.cmd' if os.name == 'nt' else ('Beyni Güncelle.command' if sys.platform == 'darwin' else 'Beyni Güncelle.sh')
        launcher = self.vault / name
        edited = launcher.read_bytes() + b'\necho USER_CUSTOMIZATION\n'
        launcher.write_bytes(edited)
        manifest_path = self.state / 'v3-install.json'
        baseline = json.loads(manifest_path.read_text(encoding='utf-8'))['files'][name]
        for extra in ([], ['--force']):
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'hook-reconcile', *extra],
                                    env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(launcher.read_bytes(), edited)
            self.assertEqual(json.loads(manifest_path.read_text(encoding='utf-8'))['files'][name], baseline)

    def test_utf8_bom_hook_file_detected_and_reconciled(self):
        self.install()
        import shutil
        moved = self.root / 'Moved Bom Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved
        settings = self.vault / '.claude/settings.local.json'
        settings.write_bytes(b'\xef\xbb\xbf' + settings.read_bytes())

        before = self.doctor_report()['hook_paths']
        self.assertEqual(before['status'], 'stale')
        self.assertFalse(
            any(item.get('file') == '.claude/settings.local.json' and item.get('reason') == 'unreadable'
                for item in before.get('stale', [])),
            before,
        )

        rec = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                              '--state', str(self.state), '--reconcile-hooks'],
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        payload = json.loads(rec.stdout)
        self.assertEqual(payload['status'], 'reconciled')
        self.assertTrue(any(f['file'] == '.claude/settings.local.json' for f in payload['files']), payload)
        self.assertNotIn('unreadable_files', payload)

        after = self.doctor_report()['hook_paths']
        self.assertFalse(
            any(item.get('file') == '.claude/settings.local.json' for item in after.get('stale', [])),
            after,
        )

    def test_malformed_hook_json_is_reported_in_unreadable_files(self):
        self.install()
        settings = self.vault / '.claude/settings.local.json'
        settings.write_text('{not valid json', encoding='utf-8')
        rec = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                              '--state', str(self.state), '--reconcile-hooks'],
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        payload = json.loads(rec.stdout)
        self.assertEqual(payload.get('unreadable_files'), ['.claude/settings.local.json'], payload)

    def test_moved_vault_adapters_are_flagged_stale_and_reconciled(self):
        self.install()
        import shutil
        old_name = self.vault.name
        moved = self.root / 'Moved Adapters Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved

        before = self.doctor_report()['hook_paths']
        self.assertEqual(before['status'], 'stale')
        stale_files = {item['file'] for item in before.get('stale', [])}
        for adapter in ('.claude/hermes-plugin/__init__.py', '.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(adapter, stale_files, before)

        rec = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                              '--state', str(self.state), '--reconcile-hooks'],
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        payload = json.loads(rec.stdout)
        self.assertEqual(payload['status'], 'reconciled')
        reconciled_names = {entry['file'] for entry in payload['files']}
        for adapter in ('.claude/hermes-plugin/__init__.py', '.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(adapter, reconciled_names, payload)
            self.assertNotIn(old_name, (self.vault / adapter).read_text(encoding='utf-8'))
            self.assertTrue((self.vault / (adapter + '.bak')).is_file())

        after = self.doctor_report()['hook_paths']
        self.assertEqual(after['status'], 'ok', after)
        self.assertEqual(after.get('adapters_checked'), 4, after)

    def test_reconcile_preserves_user_edited_adapter_and_its_manifest_baseline(self):
        self.install()
        import shutil
        moved = self.root / 'Moved Custom Adapter Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved
        adapter_name = '.claude/hermes-plugin/__init__.py'
        adapter = self.vault / adapter_name
        edited = adapter.read_bytes() + b'\n# USER_CUSTOM_ADAPTER\n'
        adapter.write_bytes(edited)
        manifest_path = self.state / 'v3-install.json'
        baseline = json.loads(manifest_path.read_text(encoding='utf-8'))['files'][adapter_name]

        rec = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault),
                              '--state', str(self.state), '--reconcile-hooks'],
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        self.assertEqual(adapter.read_bytes(), edited)
        self.assertEqual(json.loads(manifest_path.read_text(encoding='utf-8'))['files'][adapter_name], baseline)


if __name__ == "__main__":
    unittest.main()
