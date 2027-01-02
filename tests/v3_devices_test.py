"""devices: the opt-in staged multi-device layout (solo and phone levels)."""
import json, os
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import shutil, subprocess, sys, tempfile, threading, unicodedata
import unittest
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3_devices as devices
from local_server import ThreadingHTTPServer
from v3_package_helpers import inherited_env
from v3_in_process import run_here
from v3_entry_test import load_entry
CLI = ROOT / "scripts/beyin_v3.py"
GIT = shutil.which("git")

def git(folder, *args):
    editor = '"' + sys.executable.replace("\\", "/") + '" -c pass'
    env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_EDITOR=editor)
    done = subprocess.run([GIT, "-C", str(folder), *args], capture_output=True, text=True, env=env)
    if done.returncode != 0:
        raise AssertionError("git " + " ".join(args) + ": " + done.stderr)
    return done.stdout.strip()

def git_subcommand(argv):
    index = 1
    while index < len(argv) and argv[index] in ("-C", "-c"):
        index += 2
    return list(argv[index:])

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-devices-test-")).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.enterContext(mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
    def machine(self, name="a"):
        vault, state = self.tmp / name / "vault", self.tmp / name / "state"
        vault.mkdir(parents=True)
        state.mkdir()
        return vault, state
    def repository(self, name="a"):
        vault, state = self.machine(name)
        remote = vault.parent / 'remote.git'
        git(vault, 'init', '--bare', '-b', 'main', str(remote))
        git(vault, 'init', '-b', 'main')
        git(vault, 'config', 'user.name', 'Device')
        git(vault, 'config', 'user.email', 'user@example.invalid')
        note = vault / 'Şule.md'
        note.write_text('base', encoding='utf-8')
        git(vault, 'add', '-A')
        git(vault, 'commit', '-m', 'initial')
        git(vault, 'remote', 'add', 'origin', str(remote))
        git(vault, 'push', '-u', 'origin', 'main')
        return vault, state, note
    prepare = None

    def run_cli(self, vault, state, *args):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                            GIT_CONFIG_NOSYSTEM="1", PYTHONIOENCODING="utf-8")
        done = run_here(CLI, ["--vault", vault, "--state", state, *args], ROOT, env, prepare=self.prepare)
        return done.returncode, done.stdout.decode(), done.stderr.decode()
    def report(self, vault, state, *args, expected=0):
        code, out, err = self.run_cli(vault, state, *args)
        self.assertEqual(code, expected, err)
        return json.loads(out)
    def tree(self, folder):
        return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))

class SettingsTest(Base):
    def test_off_by_default_and_doctor_shows_only_the_switch(self):
        vault, state = self.machine()
        self.assertEqual(devices.status(vault, state)["level"], "solo")
        self.assertFalse(devices.status(vault, state)["enabled"])
        self.assertEqual(devices.doctor(state), {"enabled": False})
        self.assertEqual(list(state.iterdir()), [])
    def test_attributes_summary_declines_oversize_and_special_files(self):
        vault, state = self.machine()
        (state / devices.SETTINGS_FILE).write_text(
            json.dumps({"schema": 1, "level": "computers", "phone_sync": None}), encoding="utf-8")
        path = vault / ".gitattributes"
        path.write_bytes(b"receipts/** -text\n" + b" " * 1048576)
        summary = devices.doctor(state, vault)["gitattributes"]
        self.assertTrue(summary.get("unavailable"))
        self.assertFalse(summary["receipts_no_text"])
        path.unlink()
        self.assertFalse(devices.doctor(state, vault)["gitattributes"]["exists"])
        if os.name == "posix":
            target = self.tmp / "outside"
            target.write_text("receipts/** -text\n", encoding="utf-8")
            path.symlink_to(target)
            self.assertTrue(devices.doctor(state, vault)["gitattributes"]["unavailable"])
            path.unlink()
            os.mkfifo(path)
            with mock.patch.object(devices.os, "open", side_effect=AssertionError("opened FIFO")):
                self.assertTrue(devices._gitattributes_summary(vault)["unavailable"])
    def test_broken_settings_read_as_off_and_are_not_overwritten(self):
        vault, state = self.machine()
        (state / devices.SETTINGS_FILE).write_text("{not json", encoding="utf-8")
        settings, valid = devices.read_settings(state)
        self.assertEqual((settings["level"], valid), ("solo", False))
        self.assertEqual(devices.doctor(state)["valid"], False)
        with self.assertRaisesRegex(ValueError, "invalid"):
            devices.apply(vault, state, {"level": "phone", "phone_sync": "other"})
        self.assertEqual((state / devices.SETTINGS_FILE).read_text(encoding="utf-8"), "{not json")
        (state / devices.SETTINGS_FILE).write_bytes(b"\xff\xfe{")
        self.assertEqual(devices.read_settings(state), (devices.default_settings(), False))
    def test_explicit_solo_resets_a_file_this_version_cannot_read(self):
        vault, state = self.machine()
        (state / devices.SETTINGS_FILE).write_text(json.dumps({"schema": 1, "level": "unknown-level"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "--level solo"):
            devices.apply(vault, state, {"level": "phone", "phone_sync": "icloud"})
        self.assertEqual(devices.apply(vault, state, {"level": "solo"})["status"], "applied")
        self.assertEqual(devices.read_settings(state), (devices.default_settings(), True))
    def test_unknown_or_inconsistent_settings_are_invalid(self):
        _, state = self.machine()
        for data in ({"schema": 1, "level": "cluster"}, {"schema": 2, "level": "solo"},
                     {"schema": 1, "level": "phone", "phone_sync": None},
                     {"schema": 1, "level": "solo", "phone_sync": "icloud"}, ["solo"]):
            (state / devices.SETTINGS_FILE).write_text(json.dumps(data), encoding="utf-8")
            self.assertFalse(devices.read_settings(state)[1], data)
    def test_settings_written_by_a_later_version_keep_their_extra_fields(self):
        vault, state = self.machine()
        stored = {"schema": 1, "level": "phone", "phone_sync": "icloud", "interval": 0}
        (state / devices.SETTINGS_FILE).write_text(json.dumps(stored), encoding="utf-8")
        self.assertTrue(devices.read_settings(state)[1])
        devices.apply(vault, state, {"phone_sync": "other"})
        saved = json.loads((state / devices.SETTINGS_FILE).read_text(encoding="utf-8"))
        self.assertEqual((saved["phone_sync"], saved["interval"]), ("other", 0))

class DetectTest(Base):
    def test_detect_writes_nothing_and_reads_obsidian_sync_in_both_formats(self):
        vault, state = self.machine()
        (vault / ".obsidian").mkdir()
        for content, expected in (('["file-explorer", "sync"]', True), ('{"sync": true}', True),
                                  ('{"sync": false}', False), ('["graph"]', False), ("broken", False)):
            (vault / ".obsidian/core-plugins.json").write_text(content, encoding="utf-8")
            before, found = self.tree(vault), devices.detect(vault, state)
            self.assertEqual(found["obsidian"]["sync_plugin"], expected, content)
            self.assertEqual(self.tree(vault), before)
            options = found['levels']['phone']['needs_per_option']
            self.assertEqual(options['other'], [])
            needs = ' '.join(options['obsidian-sync'])
            self.assertIn('subscription', needs)
            self.assertIn('cannot see' if expected else 'core plugin', needs)
            self.assertEqual(found['current_fit']['level'], 'solo')
        self.assertEqual(list(state.iterdir()), [])
        self.assertFalse(found["git"]["repository"])
        (vault / ".stfolder").mkdir()
        self.assertEqual(devices.detect(vault, state)["current_fit"], {"level": "phone", "phone_sync": "other"})

    @unittest.skipUnless(GIT, "git required")
    def test_detect_reports_the_git_directory_also_through_a_symlink(self):
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main")
        link = self.tmp / "link"
        try:
            link.symlink_to(vault, target_is_directory=True)
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest(f"symlink not permitted here: {error}")
        found = devices.detect(link, state)["git"]
        self.assertEqual(found, {"repository": True, "git_dir_inside_vault": True, "git_file_in_vault": False})

    @unittest.skipUnless(GIT, "git required")
    def test_detect_knows_the_vault_repository_in_another_spelling(self):
        tried = 0
        turkish = [unicodedata.normalize(form, "İkinci Beyin") for form in ("NFD", "NFC")]
        for disk, typed in (("Beynim", "beynim"), turkish):
            folder = self.tmp / "other" / disk
            folder.mkdir(parents=True)
            git(folder, "init", "-q", "-b", "main")
            vault, state = folder.with_name(typed), self.tmp / "state"
            if not vault.is_dir():
                continue  # this volume keeps the two spellings apart
            tried += 1
            with self.subTest(typed=ascii(typed)):
                self.assertEqual(devices.detect(vault, state)["git"],
                                 {"repository": True, "git_dir_inside_vault": True, "git_file_in_vault": False})
                planned = devices.plan(vault, state, {"level": "phone", "phone_sync": "other"})
                self.assertTrue(any(".git folder is inside" in warning for warning in planned["warnings"]))
                (folder / "alt").mkdir()  # a folder of the repository is not a repository of its own
                self.assertEqual(devices.detect(vault / "alt", state)["git"], {"repository": False})
        if not tried:
            self.skipTest("this volume tells letter case and Unicode forms apart")

    @unittest.skipUnless(GIT, "git required")
    def test_detect_reports_a_separate_git_dir_file(self):
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main", "--separate-git-dir", str(self.tmp / "outside.git"))
        found = devices.detect(vault, state)["git"]
        self.assertEqual(found, {"repository": True, "git_dir_inside_vault": False, "git_file_in_vault": True})
        planned = devices.plan(vault, state, {"level": "phone", "phone_sync": "icloud"})
        self.assertTrue(any(".git file that points" in warning for warning in planned["warnings"]))

class PlanTest(Base):
    def test_invalid_plans_do_not_write(self):
        vault, state = self.machine()
        for level, service in [('phone', None), ('solo', 'icloud'), (None, 'icloud'), ('computers', 'icloud'),
                               ('hub', None), ('phone', 'dropbox')]:
            with self.subTest(level=level, service=service), self.assertRaises(ValueError):
                devices.plan(vault, state, dict(level=level, phone_sync=service))
        self.assertEqual(list(state.iterdir()), [])
    def test_state_inside_a_sync_folder_is_warned(self):
        vault = self.tmp / "vault"
        vault.mkdir()
        state = self.tmp / "Library/CloudStorage/Dropbox/state"
        planned = devices.plan(vault, state, {"level": "phone", "phone_sync": "other"})
        self.assertTrue(any("runtime state" in warning for warning in planned["warnings"]))

    @unittest.skipUnless(GIT, "git required")
    def test_git_folder_inside_a_synced_vault_is_warned_but_not_touched(self):
        vault = self.tmp / "Library/CloudStorage/Dropbox/vault"
        vault.mkdir(parents=True)
        state = self.tmp / "state"
        git(vault, "init", "-q", "-b", "main")
        before, planned = self.tree(vault), devices.plan(vault, state, {"level": "phone", "phone_sync": "other"})
        self.assertTrue(any(".git folder is inside the synced folder" in warning for warning in planned["warnings"]))
        self.assertFalse(any("--git-dir" in text for text in planned["warnings"] + planned["manual_steps"]))
        devices.apply(vault, state, {"level": "phone", "phone_sync": "other"})
        self.assertEqual(self.tree(vault), before)

    @unittest.skipUnless(GIT, "git required")
    def test_git_warnings_follow_the_chosen_service_not_only_the_current_path(self):
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main")

        def warned(choice):
            planned = devices.plan(vault, state, {"level": "phone", "phone_sync": choice})
            return any(".git folder is inside" in warning for warning in planned["warnings"])
        self.assertTrue(warned("icloud"))  # the vault is about to move into iCloud
        self.assertTrue(warned("other"))
        self.assertFalse(warned("obsidian-sync"))  # Obsidian Sync skips hidden folders
        (vault / ".stfolder").mkdir()
        self.assertTrue(warned("obsidian-sync"))  # Syncthing carries them anyway

class CliTest(Base):
    def test_phone_and_solo(self):
        vault, state = self.machine()
        before = self.tree(vault)
        def doctor():
            return self.report(vault, state, 'doctor')['devices']
        self.assertEqual((doctor(), self.report(vault, state, 'devices')['level']), ({'enabled': False}, 'solo'))
        self.assertIn('levels', self.report(vault, state, 'devices', '--detect'))
        for service in devices.PHONE_SYNCS:
            args = ['--level', 'phone', '--phone-sync', service]
            plan = self.report(vault, state, 'devices', '--plan', *args)
            self.assertTrue(plan['manual_steps'])
            self.assertTrue({'settings', 'actions'}.isdisjoint(plan))
        self.assertFalse((state / devices.SETTINGS_FILE).exists())
        args = ['--level', 'phone', '--phone-sync', 'icloud']
        self.assertEqual(self.report(vault, state, 'devices', '--apply', *args)['status'], 'applied')
        self.assertEqual(self.tree(vault), before)
        shown = doctor()
        self.assertEqual((shown['enabled'], shown['level'], shown['phone_sync']), (True, 'phone', 'icloud'))
        self.assertEqual(devices.apply(vault, state, {'level': 'phone'})['status'], 'unchanged')
        devices.apply(vault, state, {'level': 'solo'})
        self.assertIsNone(devices.status(vault, state)['phone_sync'])
        self.assertEqual(doctor(), {'enabled': False})

    def test_invalid_cli_options(self):
        vault, state = self.machine()
        for args, flag in [(('--level', 'phone'), '--plan'), (('--plan', '--level', 'hub'), 'invalid choice'),
                           (('--push',), '--push is only valid with --sync-once'), (('--sync-once',), 'computers')]:
            code, _, err = self.run_cli(vault, state, 'devices', *args)
            self.assertNotEqual(code, 0)
            self.assertIn(flag, err)

@unittest.skipUnless(GIT, "git required")
class ComputersSyncTest(Base):

    def patient_stash_probe(self):
        self.enterContext(mock.patch.object(devices, "STASH_PROBE_TIMEOUT", 60))
        def prepare():
            sys.path.insert(0, str(Path(devices.__file__).parent))
            import beyin_v3_devices
            beyin_v3_devices.STASH_PROBE_TIMEOUT = 60
        self.prepare = prepare

    def setup_bare_pair(self):
        bare = self.tmp / "remote.git"
        git(self.tmp, "init", "--bare", "-q", "-b", "main", str(bare))
        seed = self.tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "main")
        git(seed, "config", "user.name", "Seed User")
        git(seed, "config", "user.email", "seed@example.invalid")
        (seed / ".gitattributes").write_text(
            "receipts/** -text\n**/Last-Session.md merge=union\n**/Journal.md merge=union\n", encoding="utf-8" )
        (seed / ".gitignore").write_text("daily/v3/\nknowledge/v3/\n.beyin-note-write/\n.presence/\n", encoding="utf-8" )
        (seed / "Last-Session.md").write_text("# Last Session\n", encoding="utf-8")
        (seed / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: pending\n", encoding="utf-8")
        (seed / "shared.md").write_text("# Shared Note\ninitial line\n", encoding="utf-8")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "init vault")
        git(seed, "remote", "add", "origin", str(bare))
        git(seed, "push", "-q", "-u", "origin", "main")

        def clone(machine, path):
            vault, state = self.tmp / machine / path, self.tmp / machine / "state"
            vault.parent.mkdir(parents=True)
            state.mkdir()
            git(self.tmp, "clone", "-q", str(bare), str(vault))
            git(vault, "config", "user.name", machine)
            git(vault, "config", "user.email", machine + "@example.invalid")
            return vault, state
        return bare, clone("alpha", "one"), clone("beta", "deep/two")

    def computer(self):
        _, pair, _ = self.setup_bare_pair()
        devices.apply(*pair, {"level": "computers"})
        return pair

    def test_computers_detect_plan_apply_and_clean_uninstall_to_solo(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        before, detected = self.tree(vault_a), devices.detect(vault_a, state_a)
        self.assertTrue(detected["computers"]["repository"])
        self.assertEqual((detected['computers']['remotes'], detected['computers']['upstream'], detected['current_fit']),
                         (['origin'], 'origin/main', {'level': 'computers', 'phone_sync': None}))
        self.assertEqual(devices.apply(vault_a, state_a, {"level": "computers"})["status"], "applied")
        self.assertEqual(self.tree(vault_a), before)
        self.assertEqual(self.report(vault_a, state_a, "devices", "--sync-once")["status"], "up_to_date")
        self.assertTrue((state_a / devices.LAST_SYNC_FILE).exists())
        doc_dev = self.report(vault_a, state_a, "doctor")["devices"]
        self.assertEqual((doc_dev["enabled"], doc_dev["level"]), (True, "computers"))
        self.assertEqual(doc_dev["last_sync"]["status"], "up_to_date")
        self.assertEqual(devices.apply(vault_a, state_a, {"level": "solo"})["status"], "applied")
        self.assertFalse((state_a / devices.LAST_SYNC_FILE).exists())
        self.assertEqual(self.report(vault_a, state_a, "doctor")["devices"], {"enabled": False})
    def test_missing_upstream_command_runs_for_a_tracked_and_for_an_unpushed_branch(self):
        vault, state = self.computer()
        for branch, expected in (("main", "git branch --set-upstream-to=origin/main"),
                                 ("is-makinesi", "git push -u origin is-makinesi")):
            with self.subTest(branch=branch):
                git(vault, "checkout", "-q", "-B", branch)
                if branch == "main":
                    git(vault, "branch", "--unset-upstream")
                code, _, err = self.run_cli(vault, state, "devices", "--sync-once")
                self.assertEqual(code, 1)
                self.assertIn("run: " + expected, err)
                planned = devices.plan(vault, state, {"level": "computers"})["manual_steps"]
                step = next(line for line in planned if line.startswith("Track your remote branch: " + expected))
                self.assertEqual("private" in step, "push" in expected)  # only a push uploads the notes
                needs = devices.detect(vault, state)["levels"]["computers"]["needs"]
                self.assertTrue(any(("set an upstream tracking branch: " + expected) in need for need in needs))
                git(vault, *expected.split()[1:])
                self.report(vault, state, "devices", "--sync-once")
    def test_missing_upstream_never_chooses_between_remotes_for_a_push(self):
        vault, state = self.computer()

        def command():
            return devices.detect(vault, state)["computers"]["upstream_command"]
        git(vault, "checkout", "-q", "-b", "yeni")
        git(vault, "remote", "add", "ozel", str(self.tmp / "ozel.git"))
        self.assertEqual(command(), "git push -u <remote> yeni")
        git(vault, "config", "branch.yeni.remote", "ozel")
        self.assertEqual(command(), "git push -u ozel yeni")
        git(vault, "checkout", "-q", "main")
        git(vault, "branch", "--unset-upstream")
        self.assertEqual(command(), "git push -u <remote> main")  # origin has it, but may be the public one
        git(vault, "checkout", "-q", "-b", "günlük")
        self.assertEqual(command(), "git push -u <remote> günlük")
        git(vault, "checkout", "-q", "-b", "a;b")
        self.assertEqual(command(), "git push -u <remote> 'a;b'")
        git(vault, "checkout", "-q", "--detach")
        self.assertEqual(command(), "git checkout <branch>")
    def test_git_uses_the_selected_vault_even_when_called_from_another_git_process(self):
        _, (vault, _), (other, _) = self.setup_bare_pair()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
                                          "GIT_INDEX_FILE": str(other / ".git" / "index")}):
            selected = devices._git(vault, "rev-parse", "--show-toplevel")
            self.assertEqual(selected.returncode, 0, selected.stderr)
            self.assertEqual(Path(selected.stdout.strip()).resolve(), vault.resolve())
    def test_commit_during_index_sync_defers_push(self):
        bare, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        base = git(bare, "rev-parse", "main")
        git(vault, "commit", "--allow-empty", "-qm", "first session")

        def concurrent_commit():
            git(vault, "commit", "--allow-empty", "-qm", "second session")

        result = devices.sync_once(vault, state, push=True, sync_callback=concurrent_commit)
        self.assertEqual(git(bare, "rev-parse", "main"), base)
        self.assertEqual((result["status"], result["pushed"], result["ahead_after"]), ("busy", False, 2))

    def test_commit_at_push_does_not_travel_with_the_indexed_commit(self):
        bare, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        git(vault, "commit", "--allow-empty", "-qm", "first session")
        indexed = git(vault, "rev-parse", "HEAD")
        real_git = devices._git

        def commit_at_push(folder, *args, **kwargs):
            if args[0] == "push":
                git(vault, "commit", "--allow-empty", "-qm", "second session")
            return real_git(folder, *args, **kwargs)

        with mock.patch.object(devices, "_git", side_effect=commit_at_push):
            result = devices.sync_once(vault, state, push=True)
        self.assertEqual(git(bare, "rev-parse", "main"), indexed)
        self.assertEqual((result["pushed"], result["ahead_after"]), (True, 1))

    def test_push_updates_configured_upstream_when_local_name_differs(self):
        bare, (vault, state), _ = self.setup_bare_pair()
        git(vault, "branch", "-m", "workstation")
        git(vault, "commit", "--allow-empty", "-qm", "local receipt")
        devices.apply(vault, state, {"level": "computers"})
        self.assertTrue(self.report(vault, state, "devices", "--sync-once", "--push")["pushed"])
        self.assertEqual(git(bare, "rev-parse", "main"), git(vault, "rev-parse", "HEAD"))
        self.assertEqual(git(bare, "branch", "--list", "workstation"), "")
    def test_an_open_merge_is_finished_with_commit_not_rebase_continue(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        devices.apply(vault_b, state_b, {"level": "computers"})
        for vault, text in ((vault_a, "from A\n"), (vault_b, "from B\n")):
            (vault / "shared.md").write_text(text, encoding="utf-8")
            git(vault, "commit", "-qam", text.strip())
        git(vault_a, "push", "-q")
        git(vault_b, "fetch", "-q")
        with self.assertRaisesRegex(AssertionError, "git merge"):
            git(vault_b, "merge", "-q", "@{u}")
        steps = " ".join(self.report(vault_b, state_b, "devices", "--sync-once", expected=2)["recovery_steps"])
        self.assertNotIn("rebase --continue", steps)
        self.assertIn("git commit --no-edit", steps)
        (vault_b / "shared.md").write_text("from A and B\n", encoding="utf-8")
        git(vault_b, "add", "shared.md")
        git(vault_b, "commit", "-q", "--no-edit")
        self.report(vault_b, state_b, "devices", "--sync-once")
    def test_sync_once_refuses_dirty_worktree_without_mutating_files(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        devices.apply(vault_a, state_a, {"level": "computers"})
        (vault_a / "shared.md").write_text("# Shared Note\nunsaved local edit\n", encoding="utf-8")
        payload = self.report(vault_a, state_a, "devices", "--sync-once", "--push", expected=2)
        self.assertEqual(payload["status"], "dirty_worktree")
        self.assertFalse(payload["pushed"])
        self.assertIn("unsaved local edit", (vault_a / "shared.md").read_text(encoding="utf-8"))

    def test_sync_once_passes_a_file_that_differs_only_in_line_endings(self):
        # core.autocrlf=true is the default of Git for Windows; an update writes AGENTS.md with LF.
        vault, state = self.computer()
        git(vault, "config", "core.autocrlf", "true")
        note, lf = vault / "note.md", b"# Note\n\nshared text\n"
        note.write_bytes(lf)
        git(vault, "add", "note.md")
        git(vault, "commit", "-qm", "note")
        note.unlink()
        git(vault, "checkout", "-q", "--", "note.md")
        text = note.read_bytes()
        self.assertEqual(text, lf.replace(b"\n", b"\r\n"))
        note.write_bytes(lf)
        self.assertEqual(git(vault, "status", "--porcelain"), "M note.md")
        head = git(vault, "rev-parse", "HEAD")
        self.report(vault, state, "devices", "--sync-once")
        self.assertEqual((note.read_bytes(), git(vault, "rev-parse", "HEAD")), (lf, head))
        note.write_bytes(text)
        (vault / "AGENTS.md").write_text("edited\n", encoding="utf-8")
        git(vault, "add", "-N", "AGENTS.md")
        code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
        self.assertEqual((code, json.loads(out)["status"]), (2, "dirty_worktree"), err)
        self.assertEqual(git(vault, "diff", "--cached", "--name-only"), "")

    def test_two_machines_distinct_paths_offline_edits_receipts_and_union_merge(self):
        _, a, b = self.setup_bare_pair()
        for (vault, state), name, label in ((a, "alpha", "A"), (b, "beta", "B")):
            self.report(vault, state, "devices", "--apply", "--level", "computers")
            source, ident = f"note-{name}.md", label.lower() * 8
            (vault / source).write_text(f"# {name}\nfrom machine {label}\n", encoding="utf-8")
            with (vault / "Last-Session.md").open("a", encoding="utf-8") as log:
                log.write(f"## 2026-12-02 01:00 · {name} · {ident}\n- {label} note\n")
            self.report(vault, state, "receipt", "--harness", "codex", "--event-id", f"offline-{name}-{ident}",
                        "--ref", source, "--summary", f"Machine {label} offline work")
            git(vault, "add", source, "Last-Session.md", "receipts")
            git(vault, "commit", "-q", "-m", "offline work on " + label)
        self.assertEqual(self.report(*a, "devices", "--sync-once", "--push")["status"], "synced")
        for pair, options in ((b, ["--push"]), (a, [])):
            result = self.report(*pair, "devices", "--sync-once", *options)
            self.assertEqual((result["status"], result["rebased"], result["pushed"]), ("synced", True, bool(options)))
            self.assertEqual(result["sync"]["conflicts_count"], 0)
        for v, s in (a, b):
            merged_ls = (v / "Last-Session.md").read_text(encoding="utf-8")
            self.assertIn("alpha · aaaaaaaa", merged_ls)
            self.assertIn("beta · bbbbbbbb", merged_ls)
            code, recap_out, err = self.run_cli(v, s, "recap", "--days", "7")
            self.assertEqual(code, 0, err)
            self.assertIn("Machine A offline work", recap_out)
            self.assertIn("Machine B offline work", recap_out)

    def test_two_machines_distinct_paths_conflict_detection_and_recovery(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        for (vault, state), choice in (((vault_a, state_a), "A"), ((vault_b, state_b), "B")):
            self.report(vault, state, "devices", "--apply", "--level", "computers")
            (vault / "Threads.md").write_text(f"## Active Threads\n- [ ] Shared thread: choice {choice}\n", encoding="utf-8")
            git(vault, "add", "Threads.md")
            git(vault, "commit", "-q", "-m", f"{choice} changes thread")
        self.report(vault_a, state_a, "devices", "--sync-once", "--push")
        for phase, options in (("rebase", ["--push"]), ("preflight", [])):
            result = self.report(vault_b, state_b, "devices", "--sync-once", *options, expected=2)
            self.assertEqual((result["status"], result["phase"]), ("conflict", phase))
            self.assertIn("erases what was written since it stopped", " ".join(result["recovery_steps"]))
            if phase == "rebase":
                self.assertFalse(result["pushed"])
                self.assertIn("Threads.md", result["conflicts"])
        self.assertNotIn("git checkout", json.dumps([devices.detect(vault_b, state_b),
                                                     devices.plan(vault_b, state_b, {"level": "computers"})]))
        (vault_b / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: choice A + B\n", encoding="utf-8")
        git(vault_b, "add", "Threads.md")
        git(vault_b, "rebase", "--continue")
        resumed = self.report(vault_b, state_b, "devices", "--sync-once", "--push")
        self.assertEqual((resumed["status"], resumed["pushed"]), ("synced", True))
        self.report(vault_a, state_a, "devices", "--sync-once")
        self.assertIn("choice A + B", (vault_a / "Threads.md").read_text(encoding="utf-8"))

    def test_a_rebase_git_never_started_is_not_reported_as_a_conflict(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        devices.apply(vault_b, state_b, {"level": "computers"})
        (vault_a / "shared.md").write_text("from A\n", encoding="utf-8")
        git(vault_a, "commit", "-qam", "A")
        git(vault_a, "push", "-q")
        (vault_b / "local.md").write_text("from B\n", encoding="utf-8")
        git(vault_b, "add", "local.md")
        git(vault_b, "commit", "-q", "-m", "B")
        (vault_b / ".git" / "index.lock").write_bytes(b"")
        code, out, err = self.run_cli(vault_b, state_b, "devices", "--sync-once")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn('"conflict"', out)
        self.assertIn("git rebase did not start", out + err)
        self.assertIn("index.lock", out + err)

    def test_a_rebase_that_stopped_halfway_warns_against_a_commit(self):
        _, (vault_a, _), (vault_b, state_b) = self.setup_bare_pair()
        devices.apply(vault_b, state_b, {"level": "computers"})
        (vault_a / "shared.md").write_text("from A\n", encoding="utf-8")
        git(vault_a, "commit", "-qam", "A")
        git(vault_a, "push", "-q")
        (vault_b / "local.md").write_text("from B\n", encoding="utf-8")
        git(vault_b, "add", "local.md")
        git(vault_b, "commit", "-q", "-m", "B")
        real = devices._git

        def held(vault, *args, **kwargs):
            if args[0] != 'rebase':
                return real(vault, *args, **kwargs)
            (vault_b / "local.md").unlink()
            (vault_b / "shared.md").write_text("from A\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 1, '', "error: unable to unlink old 'zz.md': Permission denied\n")
        with mock.patch.object(devices, '_git', side_effect=held), self.assertRaisesRegex(
                devices.DevicesError, 'Do not commit.*Copy any note.*git reset --hard.*unable to unlink'):
            devices._run_sync_once(vault_b, state_b, push=False, sync_callback=None)
        self.assertEqual(devices._read_last_sync(state_b)['status'], 'rebase_failed')
        git(vault_b, "reset", "-q", "--hard")
        self.assertEqual((vault_b / "local.md").read_text(encoding="utf-8"), "from B\n")
        self.assertTrue(devices._run_sync_once(vault_b, state_b, push=False, sync_callback=None)['rebased'])

    def test_a_failed_fetch_does_not_print_the_login_in_the_remote_address(self):
        class Refusing(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="notes"')
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Refusing)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        vault, state, _ = self.repository()
        devices.apply(vault, state, {"level": "computers"})
        git(vault, "config", "http.proxy", "")
        host = f"127.0.0.1:{server.server_port}"
        for login in ("SYNTHETICTOKEN", "user:SYNTHETICTOKEN"):
            with self.subTest(login=login):
                git(vault, "remote", "set-url", "origin", f"http://{login}@{host}/me/notes.git")
                code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
                self.assertEqual(code, 1)
                self.assertNotIn("SYNTHETICTOKEN", out + err)
                self.assertIn("git fetch failed: ", err)
                self.assertIn("http://" + host, err)

    def test_a_git_failure_says_why(self):
        bare, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        real, answers = devices._git, {}

        def refused(vault, *args, **kwargs):
            if args[0] in answers:
                return subprocess.CompletedProcess(args, 128, '', answers[args[0]])
            return real(vault, *args, **kwargs)
        (vault / "yeni.md").write_text("not\n", encoding="utf-8")
        git(vault, "add", "yeni.md")
        git(vault, "commit", "-qm", "yeni")
        with mock.patch.object(devices, '_git', side_effect=refused):
            # What Git 2.43 prints without a network, and GitHub for a large video.
            answers['push'] = ("remote: error: File toplanti.mp4 is 150.00 MB; this exceeds GitHub's file size limit of "
                               "100.00 MB\nTo github.com:ali/notlar.git\n ! [remote rejected] main -> main (pre-receive "
                               "hook declined)\nerror: failed to push some refs to 'github.com:ali/notlar.git'\n")
            result = devices._run_sync_once(vault, state, push=True, sync_callback=None)
            self.assertEqual(result['status'], 'push_rejected')
            self.assertIn('toplanti.mp4 is 150.00 MB', result['message'])
            answers['fetch'] = ("ssh: Could not resolve hostname github.com: Name or service not known\n"
                                "fatal: Could not read from remote repository.\n\nPlease make sure you have the correct "
                                "access rights\nand the repository exists.\n")
            with self.assertRaisesRegex(devices.DevicesError, 'git fetch failed: ssh: Could not resolve hostname'):
                devices._run_sync_once(vault, state, push=False, sync_callback=None)

    def test_a_note_edited_during_the_fetch_is_never_told_to_be_reset(self):
        _, (vault_a, _), (vault_b, state_b) = self.setup_bare_pair()
        devices.apply(vault_b, state_b, {"level": "computers"})
        (vault_a / "shared.md").write_text("from A\n", encoding="utf-8")
        git(vault_a, "commit", "-qam", "A")
        git(vault_a, "push", "-q")
        (vault_b / "local.md").write_text("from B\n", encoding="utf-8")
        git(vault_b, "add", "local.md")
        git(vault_b, "commit", "-q", "-m", "B")
        real = devices._git

        def edited(vault, *args, **kwargs):
            if args[0] == 'rebase':
                (vault_b / "local.md").write_text("just written\n", encoding="utf-8")
            return real(vault, *args, **kwargs)
        with mock.patch.object(devices, '_git', side_effect=edited), self.assertRaisesRegex(
                devices.DevicesError, 'did not start: error: cannot rebase') as caught:
            devices._run_sync_once(vault_b, state_b, push=False, sync_callback=None)
        self.assertNotIn('reset', str(caught.exception))
        self.assertEqual((vault_b / "local.md").read_text(encoding="utf-8"), "just written\n")

    def test_gitattributes_detection_plan_and_readonly_doctor(self):
        vault, state = self.computer()
        entry = load_entry()
        common = "receipts/** -text\n**/Last-Session.md merge=union\n**/Journal.md merge=union\n"
        decisions = "**/Kararlar.md merge=union"
        for rule, missing, conflict in [("-text", False, False), ("merge=union", True, True),
                                        ("-text merge=union", False, True)]:
            with self.subTest(rule=rule):
                content = common + "**/Arşiv/*.md " + rule + "\n" + ("" if missing else decisions + "\n")
                (vault / ".gitattributes").write_text(content, encoding="utf-8-sig" if rule.startswith("-") else "utf-8")
                attrs = devices.detect(vault, state)["computers"]["gitattributes"]
                self.assertTrue(attrs["receipts_no_text"])
                self.assertEqual((attrs['archive_no_text'], attrs['archive_union_conflict']), (not missing, conflict))
                self.assertEqual(attrs["missing_union_rules"], [decisions] if missing else [])
                plan = devices.plan(vault, state, {"level": "computers"})
                steps, warnings = " ".join(plan["manual_steps"]), " ".join(plan["warnings"])
                if missing:
                    self.assertIn("Kararlar.md", steps)
                    self.assertIn("Arşiv/*.md -text", steps)
                elif conflict:
                    self.assertNotIn("Add the recommended rules", steps)
                    self.assertIn("root .gitattributes", warnings)
                    self.assertIn("git check-attr text merge --", warnings)
                else:
                    self.assertFalse(warnings)
                    self.assertNotIn(".gitattributes", steps)
                self.assertEqual("Arşiv/*.md merge=union" in warnings, conflict)
                before = self.tree(vault), self.tree(state)
                doctor = devices.doctor(state, vault=vault)
                self.assertEqual(((self.tree(vault), self.tree(state)), doctor['gitattributes']), (before, attrs))
                self.assertEqual("**/Arşiv/*.md merge=union" in " ".join(doctor.get("warnings", [])), conflict)
                result = self.report(vault, state, "doctor")
                self.assertEqual(result["devices"]["gitattributes"], attrs)
                human = entry.human_result(result, "doctor")
                self.assertEqual(('.gitattributes' in human, 'merge=union' in human), (conflict, conflict))

    def test_attribute_boundaries(self):
        vault, state = self.machine()
        for attrs, key, expected in [('**/Arşiv/*.md\n*.txt -text merge=union', 'archive_no_text', False),
            ('**/Arşiv/*.md\n**/Arşİv/*.md -text merge=union', 'archive_no_text', False),
            ('\t"**/Arşiv/*.md"\t-text merge=union', 'archive_union_conflict', True),
            ('**/Arşiv/*.md\r-text merge=union', 'archive_no_text', True),
            ('# comment\r**/Arşiv/*.md -text merge=union', 'archive_no_text', False),
            ('"**/Arşiv/*.md"-text merge=union', 'archive_union_conflict', True),
            ('receipts/**\n*.txt -text', 'receipts_no_text', False),
            ('receipts/** example=eol=lf', 'receipts_no_text', False), ('receipts/**\reol=lf', 'receipts_no_text', True),
            ('receipts/**\tcustom -text\r\n', 'receipts_no_text', True) ]:
            (vault / '.gitattributes').write_bytes(attrs.encode())
            self.assertEqual(devices.detect(vault, state)['computers']['gitattributes'][key], expected, attrs)
    def test_archive_eol_lf_does_not_protect_crlf(self):
        _, (vault, state), _ = self.setup_bare_pair()
        (vault / '.gitattributes').write_bytes('**/Arşiv/*.md eol=lf\n'.encode())
        self.assertFalse(devices.detect(vault, state)['computers']['gitattributes']['archive_no_text'])
        plan = self.report(vault, state, 'devices', '--plan', '--level', 'computers')
        self.assertTrue(any('Arşiv/*.md -text' in step for step in plan['manual_steps']))

    def test_pending_git_stash_is_warned_in_devices_sync_and_doctor_without_leaking_message(self):
        self.patient_stash_probe()
        _, (vault, state), _ = self.setup_bare_pair()
        self.report(vault, state, "devices", "--apply", "--level", "computers")
        before = devices.detect(vault, state)
        self.assertNotIn("stash_count", self.report(vault, state, "devices"))
        (vault / "Last-Session.md").write_bytes(b"# Pending work\n")
        git(vault, "stash", "push", "-m", "private-canary")
        self.assertEqual(devices.detect(vault, state), before)
        for args in [("devices",), ("devices", "--plan", "--level", "computers"), ("devices", "--sync-once"), ("doctor",)]:
            code, out, err = self.run_cli(vault, state, *args)
            self.assertEqual(code, 0, err)
            self.assertNotIn("private-canary", out + err)
            report = json.loads(out)
            data = report["devices"] if args[0] == "doctor" else report
            self.assertEqual(data.get("stash_count"), 1)
            self.assertIn("git stash list", " ".join(data["warnings"]))
        (vault / "new.md").write_bytes(b"unstashed")
        for status in ("dirty_worktree", "busy"):
            if status == "busy":
                self.enterContext(devices._sync_lock(state))
            data = self.report(vault, state, "devices", "--sync-once", expected=2)
            self.assertEqual((data['status'], data.get('stash_count')), (status, 1))
            self.assertIn("git stash list", " ".join(data["warnings"]))
        git(vault, "stash", "drop")
        cleared = self.report(vault, state, "doctor")["devices"]
        self.assertNotIn("stash_count", cleared)
        self.assertNotIn("warnings", cleared)

    def test_stash_count_ignores_git_log_signature_verification(self):
        self.patient_stash_probe()
        vault, state = self.computer()
        (vault / "Last-Session.md").write_text("# Stashed work\n", encoding="utf-8", newline="\n")
        git(vault, "stash", "push", "-m", "ordinary stash")
        headers, message = git(vault, "cat-file", "commit", "refs/stash").split("\n\n", 1)
        signed = self.tmp / "signed-commit"
        signed.write_text(headers + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n dGVzdA==\n"
            " -----END PGP SIGNATURE-----\n\n" + message + "\n", encoding="utf-8", newline="\n" )
        sha = git(vault, "hash-object", "-w", "-t", "commit", str(signed))
        git(vault, "stash", "store", "-m", "signed stash fixture", sha)
        git(vault, "config", "log.showSignature", "true")
        git(vault, "config", "gpg.program", sys.executable)
        self.assertEqual(devices.status(vault, state).get("stash_count"), 2)
    def test_stash_probe_spawn_error_does_not_hide_sync_result(self):
        vault, state = self.computer()
        real_git = devices._git

        def git_without_stash_probe(path, *args, **kwargs):
            if args[:2] == ("stash", "list"):
                raise FileNotFoundError("Git executable disappeared")
            return real_git(path, *args, **kwargs)
        with mock.patch.object(devices, "_git", side_effect=git_without_stash_probe):
            result = devices.sync_once(vault, state)
        self.assertEqual(result["status"], "up_to_date")
        self.assertNotIn("stash_count", result)

    def test_a_slow_transfer_gets_more_time_and_is_not_called_a_rejection(self):
        vault, state = self.computer()
        (vault / "Tarama.md").write_text("# Tarama\n", encoding="utf-8")
        git(vault, "add", "Tarama.md")
        git(vault, "commit", "-q", "-m", "scan")
        real_run, limits = subprocess.run, {}

        def cut(command):
            def run(args, *, timeout, **kwargs):
                name = git_subcommand(args)[0]
                limits[name] = timeout
                if name == command:
                    raise subprocess.TimeoutExpired(args, timeout)
                return real_run(args, timeout=timeout, **kwargs)
            return mock.patch.object(devices.subprocess, "run", side_effect=run)
        with cut("push"):
            result = self.report(vault, state, "devices", "--sync-once", "--push", expected=2)
        self.assertEqual((result["status"], result["pushed"]), ("push_timeout", False))
        self.assertIn("may still arrive", " ".join(result["recovery_steps"]))
        self.assertNotIn("rebase", " ".join(result["recovery_steps"]))
        self.assertEqual((limits["fetch"], limits["push"]), (devices.TRANSFER_TIMEOUT,) * 2)
        self.assertGreaterEqual(devices.TRANSFER_TIMEOUT, 600)
        with cut("fetch"), self.assertRaisesRegex(devices.DevicesError, "run `git fetch` in the vault yourself"):
            devices.sync_once(vault, state, push=True)
        self.assertEqual(devices.sync_once(vault, state, push=True)["status"], "synced")

    def test_busy_sync_uses_short_timeouts_for_optional_stash_checks(self):
        vault, state = self.computer()
        real_run = subprocess.run
        for stalled_command in (("rev-parse", "--show-toplevel"), ("stash", "list")):
            def run_with_stall(args, *, timeout, **kwargs):
                if tuple(git_subcommand(args)[:2]) == stalled_command:
                    self.assertLess(timeout, 1, stalled_command)
                    raise subprocess.TimeoutExpired(args, timeout)
                return real_run(args, timeout=timeout, **kwargs)
            with self.subTest(command=stalled_command), devices._sync_lock(state):
                with mock.patch.object(devices.subprocess, "run", side_effect=run_with_stall):
                    result = devices.sync_once(vault, state)
                self.assertEqual(result["status"], "busy")
                self.assertNotIn("stash_count", result)
    def test_stash_probe_disables_lazy_fetch_and_transport(self):
        self.patient_stash_probe()
        vault, state = self.computer()
        (vault / "Last-Session.md").write_bytes(b"# Pending work\n")
        git(vault, "stash", "push", "-m", "pending work")
        real_run = subprocess.run

        def check_stash_env(args, *, env, **kwargs):
            if git_subcommand(args)[:2] == ["stash", "list"]:
                self.assertEqual((env.get('GIT_NO_LAZY_FETCH'), env.get('GIT_ALLOW_PROTOCOL')), ('1', ''))
            return real_run(args, env=env, **kwargs)
        with mock.patch.object(devices.subprocess, "run", side_effect=check_stash_env):
            self.assertEqual(devices.status(vault, state).get("stash_count"), 1)

    def test_sync_once_records_degraded_state_and_nonzero_exit_when_callback_raises(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        devices.apply(vault_a, state_a, {"level": "computers"})
        devices.apply(vault_b, state_b, {"level": "computers"})
        # Machine B pushes a commit so Machine A will rebase during --sync-once
        (vault_b / "from_b.md").write_text("# From B\n", encoding="utf-8")
        git(vault_b, "add", "from_b.md")
        git(vault_b, "commit", "-q", "-m", "commit from B")
        git(vault_b, "push", "-q", "origin", "main")
        # Machine A also has a local commit so push=True would push if callback didn't fail
        (vault_a / "from_a.md").write_text("# From A\n", encoding="utf-8")
        git(vault_a, "add", "from_a.md")
        git(vault_a, "commit", "-q", "-m", "commit from A")

        def failing_sync():
            raise RuntimeError("index database locked")
        result = devices.sync_once(vault_a, state_a, push=True, sync_callback=failing_sync)
        last_sync = json.loads((state_a / devices.LAST_SYNC_FILE).read_bytes())
        for record in (result, last_sync):
            self.assertEqual((record["status"], record["phase"]), ("sync_degraded", "local_sync"))
            self.assertTrue(record["rebased"])
            self.assertFalse(record["pushed"])
            self.assertEqual(record["error_type"], "RuntimeError")
            self.assertTrue(record["recovery_steps"])
            self.assertNotIn("index database locked", json.dumps(record))
        self.assertEqual(last_sync["recovery_steps"], result["recovery_steps"])
        self.assertEqual(devices.doctor(state_a, vault=vault_a)["last_sync"], last_sync)
        self.assertEqual(devices.status(vault_a, state_a)["last_sync"], last_sync)
        damaged = {**last_sync, "recovery_steps": ["private path or untrusted command"]}
        (state_a / devices.LAST_SYNC_FILE).write_text(json.dumps(damaged), encoding="utf-8")
        self.assertEqual(devices.status(vault_a, state_a)["last_sync"], last_sync)
        devices._write_last_sync(state_a, damaged)
        stored = (state_a / devices.LAST_SYNC_FILE).read_text(encoding="utf-8")
        self.assertNotIn("private path or untrusted command", stored)
        self.assertEqual(json.loads(stored)["recovery_steps"], result["recovery_steps"])
        cli, engine = load_entry('beyin_v3'), mock.Mock(spec_set=["sync"])
        engine.sync.side_effect = RuntimeError("cli index failure")
        with (mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
            mock.patch.object(cli, "load_sync", return_value=mock.Mock(return_value=engine)),):
            cli_result, exit_code = cli.main(
                ["--vault", str(vault_a), "--state", str(state_a), "devices", "--sync-once"], return_result=True )
        self.assertEqual(exit_code, 2)
        self.assertEqual((cli_result['status'], cli_result['error_type']), ('sync_degraded', 'RuntimeError'))

    def test_sync_once_records_local_sync_conflicts_count_in_last_sync(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        devices.apply(vault_a, state_a, {"level": "computers"})
        result = devices.sync_once(
            vault_a, state_a, push=False,
            sync_callback=lambda: {
                "status": "conflict",
                "conflicts": [{"source": "a.md"}, {"source": "b.md"}],
                "indexed": 0,
                "deleted": 0,
            },
        )
        self.assertEqual(result["status"], "sync_degraded")
        self.assertEqual(result["sync"]["conflicts_count"], 2)
        last_sync = json.loads((state_a / devices.LAST_SYNC_FILE).read_bytes())
        self.assertEqual(last_sync["status"], "sync_degraded")
        self.assertEqual(last_sync["conflicts_count"], 2)
        self.assertEqual(devices.status(vault_a, state_a)["last_sync"]["conflicts_count"], 2)
        self.assertEqual(devices.doctor(state_a, vault=vault_a)["last_sync"]["conflicts_count"], 2)

        warning_result = devices.sync_once(
            vault_a, state_a, push=False,
            sync_callback=lambda: {
                "status": "degraded",
                "conflicts": [],
                "warnings": [{"source": "a.md"}],
                "indexed": 1,
                "deleted": 0,
            },
        )
        self.assertEqual(warning_result["status"], "sync_degraded")
        warning_last_sync = json.loads((state_a / devices.LAST_SYNC_FILE).read_bytes())
        self.assertEqual(warning_last_sync["status"], "sync_degraded")
        self.assertEqual(warning_last_sync["conflicts_count"], 0)
