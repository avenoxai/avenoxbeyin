"""devices: the opt-in staged multi-device layout (solo and phone levels).

Synthetic vaults only; no network, nothing outside the temporary folder is written.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_devices as devices
from v3_package_helpers import inherited_env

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
    """The Git command and its arguments, after the global -C/-c options devices adds."""
    index = 1
    while index < len(argv) and argv[index] in ("-C", "-c"):
        index += 2
    return list(argv[index:])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-devices-test-")).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def machine(self, name="a"):
        vault, state = self.tmp / name / "vault", self.tmp / name / "state"
        vault.mkdir(parents=True)
        state.mkdir()
        return vault, state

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
    def test_sync_location_recognises_services_from_the_path_only(self):
        home = "/Users/x"
        cases = {
            home + "/Library/Mobile Documents/iCloud~md~obsidian/Documents/Beyin": ("icloud", True),
            home + "/Library/Mobile Documents/com~apple~CloudDocs/Beyin": ("icloud", False),
            home + "/Library/CloudStorage/Dropbox/Beyin": ("dropbox", False),
            home + "/Library/CloudStorage/OneDrive-Personal/Beyin": ("onedrive", False),
            "C:/Users/x/OneDrive/Beyin": ("onedrive", False),
            "C:/Users/x/OneDrive - Contoso/Beyin": ("onedrive", False),
            "C:/Users/x/OneDriveOld/Beyin": (None, False),
            home + "/Dropbox/Beyin": ("dropbox", False),
            home + "/Documents/Beyin": (None, False),
        }
        for path, (service, phone) in cases.items():
            found = devices.sync_location(Path(path))
            self.assertEqual((found["service"], found["obsidian_ios_folder"]), (service, phone), path)

    def test_detect_writes_nothing_and_reads_obsidian_sync_in_both_formats(self):
        vault, state = self.machine()
        (vault / ".obsidian").mkdir()
        for content, expected in (('["file-explorer", "sync"]', True), ('{"sync": true}', True),
                                  ('{"sync": false}', False), ('["graph"]', False), ("broken", False)):
            (vault / ".obsidian/core-plugins.json").write_text(content, encoding="utf-8")
            before = self.tree(vault)
            found = devices.detect(vault, state)
            self.assertEqual(found["obsidian"]["sync_plugin"], expected, content)
            self.assertEqual(self.tree(vault), before)
        self.assertEqual(list(state.iterdir()), [])
        self.assertFalse(found["git"]["repository"])
        self.assertEqual(found["current_fit"], {"level": "solo", "phone_sync": None})
        self.assertEqual(set(found["levels"]), {"solo", "phone", "computers"})
        self.assertEqual(found["levels"]["phone"]["needs_per_option"]["other"], [])

    def test_current_fit_suggests_the_phone_option_already_in_use(self):
        vault, state = self.machine()
        (vault / ".obsidian").mkdir()
        (vault / ".stfolder").mkdir()
        self.assertEqual(devices.detect(vault, state)["current_fit"], {"level": "phone", "phone_sync": "other"})

    def test_sync_core_plugin_alone_is_not_taken_as_an_obsidian_sync_subscription(self):
        # core-plugins.json travels with the vault (git, iCloud), so a server or a second
        # computer sees the flag although Sync was never set up there.
        vault, state = self.machine()
        (vault / ".obsidian").mkdir()
        (vault / ".obsidian/core-plugins.json").write_text('{"sync": true}', encoding="utf-8")
        found = devices.detect(vault, state)
        self.assertTrue(found["obsidian"]["sync_plugin"])
        self.assertEqual(found["current_fit"], {"level": "solo", "phone_sync": None})
        needs = found["levels"]["phone"]["needs_per_option"]["obsidian-sync"]
        self.assertEqual(len(needs), 1)
        self.assertIn("subscription", needs[0])
        self.assertIn("cannot see", needs[0])
        (vault / ".obsidian/core-plugins.json").write_text('{"sync": false}', encoding="utf-8")
        needs = devices.detect(vault, state)["levels"]["phone"]["needs_per_option"]["obsidian-sync"]
        self.assertIn("core plugin turned on", needs[0])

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
        # Git answers with the name on disk; Finder stores it decomposed, a person types it composed.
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


class PlanTest(Base):
    def test_human_entry_prints_the_device_result(self):
        spec = importlib.util.spec_from_file_location("devices_entry_test", ROOT / "scripts/beyin_entry.py")
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        planned = {"level": "phone", "manual_steps": ["Open the folder in Obsidian"], "warnings": []}
        self.assertEqual(json.loads(entry.human_result(planned, "devices")), planned)

    def test_level_rules(self):
        vault, state = self.machine()
        for options, message in (
                ({"level": "phone"}, "needs --phone-sync"),
                ({"level": "solo", "phone_sync": "icloud"}, "needs --level phone"),
                ({"phone_sync": "icloud"}, "needs --level phone"),
                ({"level": "hub"}, "--level must be one of"),
                ({"level": "computers", "phone_sync": "icloud"}, "needs --level phone"),
                ({"level": "phone", "phone_sync": "dropbox"}, "--phone-sync must be one of")):
            with self.assertRaisesRegex(ValueError, message, msg=str(options)):
                devices.plan(vault, state, options)
        self.assertEqual(list(state.iterdir()), [])

    def test_phone_levels_give_guidance_and_write_only_the_state_settings(self):
        vault, state = self.machine()
        for choice in devices.PHONE_SYNCS:
            planned = devices.public_plan(devices.plan(vault, state, {"level": "phone", "phone_sync": choice}))
            self.assertTrue(planned["manual_steps"], choice)
            self.assertNotIn("settings", planned)
            self.assertNotIn("actions", planned)
        self.assertEqual(list(state.iterdir()), [])
        before = self.tree(vault)
        applied = devices.apply(vault, state, {"level": "phone", "phone_sync": "obsidian-sync"})
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(devices.status(vault, state)["phone_sync"], "obsidian-sync")
        self.assertEqual(self.tree(vault), before)
        self.assertEqual(devices.apply(vault, state, {"level": "phone"})["status"], "unchanged")

    def test_going_back_to_solo_clears_the_phone_option(self):
        vault, state = self.machine()
        devices.apply(vault, state, {"level": "phone", "phone_sync": "icloud"})
        devices.apply(vault, state, {"level": "solo"})
        self.assertEqual(devices.status(vault, state)["phone_sync"], None)
        self.assertEqual(devices.doctor(state), {"enabled": False})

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
        before = self.tree(vault)
        planned = devices.plan(vault, state, {"level": "phone", "phone_sync": "other"})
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

    @unittest.skipUnless(GIT, "git required")
    def test_a_separate_git_dir_file_is_warned(self):
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main", "--separate-git-dir", str(self.tmp / "outside.git"))
        planned = devices.plan(vault, state, {"level": "phone", "phone_sync": "icloud"})
        self.assertTrue(any(".git file that points" in warning for warning in planned["warnings"]))


class CliTest(Base):
    def run_cli(self, vault, state, *args):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                            GIT_CONFIG_NOSYSTEM="1")
        done = subprocess.run([sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), *args],
                              capture_output=True, text=True, env=env)
        return done.returncode, done.stdout, done.stderr

    def test_status_detect_plan_and_apply(self):
        vault, state = self.machine()
        code, out, err = self.run_cli(vault, state, "devices")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["level"], "solo")
        code, out, err = self.run_cli(vault, state, "devices", "--detect")
        self.assertEqual(code, 0, err)
        self.assertIn("levels", json.loads(out))
        code, out, err = self.run_cli(vault, state, "devices", "--plan", "--level", "phone", "--phone-sync", "icloud")
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["manual_steps"])
        self.assertFalse((state / devices.SETTINGS_FILE).exists())
        code, out, err = self.run_cli(vault, state, "devices", "--apply", "--level", "phone", "--phone-sync", "icloud")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], "applied")
        self.assertEqual(json.loads((state / devices.SETTINGS_FILE).read_text(encoding="utf-8"))["phone_sync"], "icloud")

    def test_options_without_plan_or_apply_are_rejected(self):
        vault, state = self.machine()
        code, _, err = self.run_cli(vault, state, "devices", "--level", "phone")
        self.assertEqual(code, 1)
        self.assertIn("only valid with --plan or --apply", err)
        code, _, err = self.run_cli(vault, state, "devices", "--plan", "--level", "hub")
        self.assertNotEqual(code, 0)
        self.assertIn("invalid choice", err)
        code, _, err = self.run_cli(vault, state, "devices", "--push")
        self.assertEqual(code, 1)
        self.assertIn("--push is only valid with --sync-once", err)

    def test_doctor_reports_the_layout(self):
        vault, state = self.machine()

        def doctor():
            code, out, err = self.run_cli(vault, state, "doctor")
            self.assertEqual(code, 0, err)
            return json.loads(out)
        self.assertEqual(doctor()["devices"], {"enabled": False})
        devices.apply(vault, state, {"level": "phone", "phone_sync": "icloud"})
        shown = doctor()["devices"]
        self.assertEqual((shown["enabled"], shown["level"], shown["phone_sync"]), (True, "phone", "icloud"))

    def test_sync_once_leaves_store_ownership_to_the_engine(self):
        vault, state = self.machine()
        spec = importlib.util.spec_from_file_location("devices_cli_test", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        engine = mock.Mock(spec_set=["sync"])
        expected = {"status": "succeeded", "indexed": 1}
        engine.sync.return_value = expected
        store = mock.PropertyMock(side_effect=AttributeError("store"))

        def run_locally(vault, state, *, push, sync_callback):
            return sync_callback()

        with (
            mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
            mock.patch.object(type(engine), "store", store, create=True),
            mock.patch.object(cli, "load_sync", return_value=mock.Mock(return_value=engine)),
            mock.patch.object(devices, "sync_once", side_effect=run_locally),
        ):
            result = cli.main(["--vault", str(vault), "--state", str(state), "devices", "--sync-once"],
                              return_result=True)

        self.assertEqual(result, (expected, 0))
        engine.sync.assert_called_once_with()
        store.assert_not_called()


@unittest.skipUnless(GIT, "git required")
class ComputersSyncTest(Base):
    cli = CLI

    def patient_stash_probe(self):
        """For tests that read the count: the 0.5 s probe gives up silently when Git starts slowly.
        test_busy_sync_uses_short_timeouts_for_optional_stash_checks holds the limit itself."""
        probe = mock.patch.object(devices, "STASH_PROBE_TIMEOUT", 60)
        probe.start()
        self.addCleanup(probe.stop)
        self.cli = self.tmp / "patient_cli.py"
        self.cli.write_text(f'''import runpy, sys
sys.path.insert(0, {str(CLI.parent)!r})
sys.path.insert(0, {str(Path(devices.__file__).parent)!r})
import beyin_v3_devices
beyin_v3_devices.STASH_PROBE_TIMEOUT = 60
sys.argv[0] = {str(CLI)!r}
runpy.run_path(sys.argv[0], run_name='__main__')
''', encoding="utf-8")

    def run_cli(self, vault, state, *args):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                            GIT_CONFIG_NOSYSTEM="1", PYTHONIOENCODING="utf-8")
        done = subprocess.run([sys.executable, str(self.cli), "--vault", str(vault), "--state", str(state), *args],
                              capture_output=True, encoding="utf-8", env=env)
        return done.returncode, done.stdout, done.stderr

    def setup_bare_pair(self):
        bare = self.tmp / "remote.git"
        git(self.tmp, "init", "--bare", "-q", "-b", "main", str(bare))

        seed = self.tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "main")
        git(seed, "config", "user.name", "Seed User")
        git(seed, "config", "user.email", "seed@example.invalid")
        (seed / ".gitattributes").write_text(
            "receipts/** -text\n**/Last-Session.md merge=union\n**/Journal.md merge=union\n",
            encoding="utf-8",
        )
        (seed / ".gitignore").write_text(
            "daily/v3/\nknowledge/v3/\n.beyin-note-write/\n.presence/\n",
            encoding="utf-8",
        )
        (seed / "Last-Session.md").write_text("# Last Session\n", encoding="utf-8")
        (seed / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: pending\n", encoding="utf-8")
        (seed / "shared.md").write_text("# Shared Note\ninitial line\n", encoding="utf-8")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "init vault")
        git(seed, "remote", "add", "origin", str(bare))
        git(seed, "push", "-q", "-u", "origin", "main")

        vault_a = self.tmp / "machine-alpha" / "vault-one"
        state_a = self.tmp / "machine-alpha" / "state-one"
        vault_b = self.tmp / "machine-beta" / "deep" / "vault-two"
        state_b = self.tmp / "machine-beta" / "state-two"
        vault_a.parent.mkdir(parents=True)
        state_a.mkdir()
        vault_b.parent.mkdir(parents=True)
        state_b.mkdir()

        git(self.tmp, "clone", "-q", str(bare), str(vault_a))
        git(self.tmp, "clone", "-q", str(bare), str(vault_b))
        for vault, name, email in ((vault_a, "Machine A", "a@example.invalid"),
                                   (vault_b, "Machine B", "b@example.invalid")):
            git(vault, "config", "user.name", name)
            git(vault, "config", "user.email", email)
        return bare, (vault_a, state_a), (vault_b, state_b)

    def test_computers_detect_plan_apply_and_clean_uninstall_to_solo(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        before = self.tree(vault_a)
        detected = devices.detect(vault_a, state_a)
        self.assertTrue(detected["computers"]["repository"])
        self.assertEqual(detected["computers"]["remotes"], ["origin"])
        self.assertEqual(detected["computers"]["upstream"], "origin/main")
        self.assertEqual(detected["current_fit"], {"level": "computers", "phone_sync": None})
        self.assertEqual(devices.apply(vault_a, state_a, {"level": "computers"})["status"], "applied")
        self.assertEqual(self.tree(vault_a), before)

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], "up_to_date")
        self.assertTrue((state_a / devices.LAST_SYNC_FILE).exists())

        code, out, err = self.run_cli(vault_a, state_a, "doctor")
        self.assertEqual(code, 0, err)
        doc_dev = json.loads(out)["devices"]
        self.assertEqual((doc_dev["enabled"], doc_dev["level"]), (True, "computers"))
        self.assertEqual(doc_dev["last_sync"]["status"], "up_to_date")

        self.assertEqual(devices.apply(vault_a, state_a, {"level": "solo"})["status"], "applied")
        self.assertFalse((state_a / devices.LAST_SYNC_FILE).exists())
        code, out, err = self.run_cli(vault_a, state_a, "doctor")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["devices"], {"enabled": False})

    def test_sync_once_requires_computers_level(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        code, _, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 1)
        self.assertIn("requires --level computers", err)

    def test_missing_upstream_command_runs_for_a_tracked_and_for_an_unpushed_branch(self):
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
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
                code, _, err = self.run_cli(vault, state, "devices", "--sync-once")
                self.assertEqual(code, 0, err)

    def test_missing_upstream_never_chooses_between_remotes_for_a_push(self):
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})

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
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"),
                                          "GIT_WORK_TREE": str(other),
                                          "GIT_INDEX_FILE": str(other / ".git" / "index")}):
            selected = devices._git(vault, "rev-parse", "--show-toplevel")
            self.assertEqual(selected.returncode, 0, selected.stderr)
            self.assertEqual(Path(selected.stdout.strip()).resolve(), vault.resolve())

    def test_push_updates_configured_upstream_when_local_name_differs(self):
        bare, (vault, state), _ = self.setup_bare_pair()
        git(vault, "branch", "-m", "workstation")
        git(vault, "commit", "--allow-empty", "-qm", "local receipt")
        devices.apply(vault, state, {"level": "computers"})
        code, out, err = self.run_cli(vault, state, "devices", "--sync-once", "--push")
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["pushed"])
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

        code, out, err = self.run_cli(vault_b, state_b, "devices", "--sync-once")
        self.assertEqual(code, 2, err)
        steps = " ".join(json.loads(out)["recovery_steps"])
        self.assertNotIn("rebase --continue", steps)
        self.assertIn("git commit --no-edit", steps)

        (vault_b / "shared.md").write_text("from A and B\n", encoding="utf-8")
        git(vault_b, "add", "shared.md")
        git(vault_b, "commit", "-q", "--no-edit")
        code, out, err = self.run_cli(vault_b, state_b, "devices", "--sync-once")
        self.assertEqual(code, 0, err + out)

    def test_sync_once_refuses_dirty_worktree_without_mutating_files(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        devices.apply(vault_a, state_a, {"level": "computers"})
        (vault_a / "shared.md").write_text("# Shared Note\nunsaved local edit\n", encoding="utf-8")

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--sync-once", "--push")
        self.assertEqual(code, 2, err)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "dirty_worktree")
        self.assertFalse(payload["pushed"])
        self.assertIn("unsaved local edit", (vault_a / "shared.md").read_text(encoding="utf-8"))

    def test_sync_once_passes_a_file_that_differs_only_in_line_endings(self):
        # core.autocrlf=true is the default of Git for Windows; an update writes AGENTS.md with LF.
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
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

        code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
        self.assertEqual(code, 0, err + out)
        self.assertEqual((note.read_bytes(), git(vault, "rev-parse", "HEAD")), (lf, head))

        # The same file with a real edit beside it: refused, and nothing is staged.
        note.write_bytes(text)
        (vault / "AGENTS.md").write_text("edited\n", encoding="utf-8")
        git(vault, "add", "-N", "AGENTS.md")
        code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
        self.assertEqual((code, json.loads(out)["status"]), (2, "dirty_worktree"), err)
        self.assertEqual(git(vault, "diff", "--cached", "--name-only"), "")

    def test_two_machines_distinct_paths_offline_edits_receipts_and_union_merge(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        for v, s in ((vault_a, state_a), (vault_b, state_b)):
            code, _, err = self.run_cli(v, s, "devices", "--apply", "--level", "computers")
            self.assertEqual(code, 0, err)

        # Offline work on Machine A (distinct path)
        (vault_a / "note-alpha.md").write_text("# Alpha\nfrom machine A\n", encoding="utf-8")
        ls_a = (vault_a / "Last-Session.md").read_text(encoding="utf-8")
        (vault_a / "Last-Session.md").write_text(ls_a + "## 2026-12-02 01:00 · alpha · aaaaaaaa\n- A note\n", encoding="utf-8")
        code, _, err = self.run_cli(
            vault_a, state_a, "receipt",
            "--harness", "codex",
            "--event-id", "offline-alpha-aaaaaaaa",
            "--ref", "note-alpha.md",
            "--summary", "Machine A offline work",
        )
        self.assertEqual(code, 0, err)
        git(vault_a, "add", "note-alpha.md", "Last-Session.md", "receipts")
        git(vault_a, "commit", "-q", "-m", "offline work on A")

        # Offline work on Machine B (distinct path)
        (vault_b / "note-beta.md").write_text("# Beta\nfrom machine B\n", encoding="utf-8")
        ls_b = (vault_b / "Last-Session.md").read_text(encoding="utf-8")
        (vault_b / "Last-Session.md").write_text(ls_b + "## 2026-12-02 01:05 · beta · bbbbbbbb\n- B note\n", encoding="utf-8")
        code, _, err = self.run_cli(
            vault_b, state_b, "receipt",
            "--harness", "codex",
            "--event-id", "offline-beta-bbbbbbbb",
            "--ref", "note-beta.md",
            "--summary", "Machine B offline work",
        )
        self.assertEqual(code, 0, err)
        git(vault_b, "add", "note-beta.md", "Last-Session.md", "receipts")
        git(vault_b, "commit", "-q", "-m", "offline work on B")

        # Sync A -> remote, then B -> rebase + sync + push, then A -> pull + sync
        code, out_a1, err = self.run_cli(vault_a, state_a, "devices", "--sync-once", "--push")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out_a1)["status"], "synced")

        code, out_b, err = self.run_cli(vault_b, state_b, "devices", "--sync-once", "--push")
        self.assertEqual(code, 0, err)
        res_b = json.loads(out_b)
        self.assertEqual((res_b["status"], res_b["rebased"], res_b["pushed"]), ("synced", True, True))
        self.assertEqual(res_b["sync"]["conflicts_count"], 0)

        code, out_a2, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 0, err)
        res_a2 = json.loads(out_a2)
        self.assertEqual((res_a2["status"], res_a2["rebased"], res_a2["pushed"]), ("synced", True, False))
        self.assertEqual(res_a2["sync"]["conflicts_count"], 0)

        for v, s in ((vault_a, state_a), (vault_b, state_b)):
            merged_ls = (v / "Last-Session.md").read_text(encoding="utf-8")
            self.assertIn("alpha · aaaaaaaa", merged_ls)
            self.assertIn("beta · bbbbbbbb", merged_ls)
            code, recap_out, err = self.run_cli(v, s, "recap", "--days", "7")
            self.assertEqual(code, 0, err)
            self.assertIn("Machine A offline work", recap_out)
            self.assertIn("Machine B offline work", recap_out)

    def test_two_machines_distinct_paths_conflict_detection_and_recovery(self):
        _, (vault_a, state_a), (vault_b, state_b) = self.setup_bare_pair()
        for v, s in ((vault_a, state_a), (vault_b, state_b)):
            code, _, err = self.run_cli(v, s, "devices", "--apply", "--level", "computers")
            self.assertEqual(code, 0, err)

        (vault_a / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: choice A\n", encoding="utf-8")
        git(vault_a, "add", "Threads.md")
        git(vault_a, "commit", "-q", "-m", "A changes thread")

        (vault_b / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: choice B\n", encoding="utf-8")
        git(vault_b, "add", "Threads.md")
        git(vault_b, "commit", "-q", "-m", "B changes thread")

        code, _, err = self.run_cli(vault_a, state_a, "devices", "--sync-once", "--push")
        self.assertEqual(code, 0, err)

        # B hits rebase conflict and stops without pushing or discarding either change
        code, out_b1, err = self.run_cli(vault_b, state_b, "devices", "--sync-once", "--push")
        self.assertEqual(code, 2, err)
        res_b1 = json.loads(out_b1)
        self.assertEqual((res_b1["status"], res_b1["phase"], res_b1["pushed"]), ("conflict", "rebase", False))
        self.assertIn("Threads.md", res_b1["conflicts"])
        self.assertIn("erases what was written since it stopped", " ".join(res_b1["recovery_steps"]))

        # HEAD is detached here: a checkout would leave the resolved text behind
        self.assertNotIn("git checkout", json.dumps([devices.detect(vault_b, state_b),
                                                     devices.plan(vault_b, state_b, {"level": "computers"})]))

        # Re-running before resolution is caught in preflight
        code, out_b2, err = self.run_cli(vault_b, state_b, "devices", "--sync-once")
        self.assertEqual(code, 2, err)
        self.assertEqual((json.loads(out_b2)["status"], json.loads(out_b2)["phase"]), ("conflict", "preflight"))
        self.assertIn("erases what was written since it stopped", " ".join(json.loads(out_b2)["recovery_steps"]))

        # Manual resolution + continue -> --sync-once --push succeeds
        (vault_b / "Threads.md").write_text("## Active Threads\n- [ ] Shared thread: choice A + B\n", encoding="utf-8")
        git(vault_b, "add", "Threads.md")
        git(vault_b, "rebase", "--continue")

        code, out_b3, err = self.run_cli(vault_b, state_b, "devices", "--sync-once", "--push")
        self.assertEqual(code, 0, err)
        res_b3 = json.loads(out_b3)
        self.assertEqual((res_b3["status"], res_b3["pushed"]), ("synced", True))

        code, out_a2, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 0, err)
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
            # What git leaves when another program holds one of the files it replaces.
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

    def test_sync_once_reports_busy_when_lock_is_held(self):
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        devices.apply(vault_a, state_a, {"level": "computers"})
        with devices._sync_lock(state_a):
            code, out, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 2, err)
        self.assertEqual(json.loads(out)["status"], "busy")

    def test_gitattributes_accepts_multimachine_rules_and_warns_on_archive_union(self):
        vault_a, state_a = self.machine()
        (vault_a / ".gitattributes").write_text(
            "receipts/** -text\n"
            "**/Arşiv/*.md -text\n"
            "**/Last-Session.md merge=union\n"
            "**/Journal.md merge=union\n"
            "**/Kararlar.md merge=union\n",
            encoding="utf-8",
        )
        code, out, err = self.run_cli(vault_a, state_a, "devices", "--detect")
        self.assertEqual(code, 0, err)
        attrs = json.loads(out)["computers"]["gitattributes"]
        self.assertTrue(attrs["receipts_no_text"])
        self.assertTrue(attrs["archive_no_text"])
        self.assertFalse(attrs["archive_union_conflict"])
        self.assertEqual(attrs["missing_union_rules"], [])

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--plan", "--level", "computers")
        self.assertEqual(code, 0, err)
        planned = json.loads(out)
        self.assertEqual(planned["warnings"], [])
        self.assertFalse(any(".gitattributes" in step for step in planned["manual_steps"]), planned["manual_steps"])

        # Negative / legacy check: archive merge=union triggers explicit warning and Kararlar.md missing rule
        (vault_a / ".gitattributes").write_text(
            "receipts/** -text\n"
            "**/Last-Session.md merge=union\n"
            "**/Journal.md merge=union\n"
            "**/Arşiv/*.md merge=union\n",
            encoding="utf-8",
        )
        code, out, err = self.run_cli(vault_a, state_a, "devices", "--detect")
        self.assertEqual(code, 0, err)
        legacy_attrs = json.loads(out)["computers"]["gitattributes"]
        self.assertFalse(legacy_attrs["archive_no_text"])
        self.assertTrue(legacy_attrs["archive_union_conflict"])
        self.assertEqual(legacy_attrs["missing_union_rules"], ["**/Kararlar.md merge=union"])

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--plan", "--level", "computers")
        self.assertEqual(code, 0, err)
        legacy_plan = json.loads(out)
        self.assertTrue(any("Arşiv/*.md merge=union" in w for w in legacy_plan["warnings"]), legacy_plan["warnings"])
        self.assertTrue(any("Kararlar.md" in s and "Arşiv/*.md -text" in s for s in legacy_plan["manual_steps"]),
                        legacy_plan["manual_steps"])

        # UTF-8 BOM on first line + combined "-text merge=union" still triggers warning
        (vault_a / ".gitattributes").write_text(
            "\ufeffreceipts/** -text\n"
            "**/Arşiv/*.md -text merge=union\n"
            "**/Last-Session.md merge=union\n"
            "**/Journal.md merge=union\n"
            "**/Kararlar.md merge=union\n",
            encoding="utf-8",
        )
        code, out, err = self.run_cli(vault_a, state_a, "devices", "--detect")
        self.assertEqual(code, 0, err)
        bom_attrs = json.loads(out)["computers"]["gitattributes"]
        self.assertTrue(bom_attrs["receipts_no_text"])
        self.assertTrue(bom_attrs["archive_no_text"])
        self.assertTrue(bom_attrs["archive_union_conflict"])
        self.assertEqual(bom_attrs["missing_union_rules"], [])

    def test_gitattributes_archive_rules_stay_on_one_line(self):
        vault, state = self.machine()
        attrs = vault / ".gitattributes"
        for other_rule in ("*.txt -text merge=union", "**/Arşİv/*.md -text merge=union"):
            with self.subTest(other_rule=other_rule):
                attrs.write_text("**/Arşiv/*.md\n" + other_rule + "\n", encoding="utf-8")
                summary = devices.detect(vault, state)["computers"]["gitattributes"]
                self.assertFalse(summary["archive_no_text"])
                self.assertFalse(summary["archive_union_conflict"])

        attrs.write_text('\t"**/Arşiv/*.md"\t-text merge=union\n', encoding="utf-8")
        summary = devices.detect(vault, state)["computers"]["gitattributes"]
        self.assertTrue(summary["archive_no_text"])
        self.assertTrue(summary["archive_union_conflict"])

    def test_gitattributes_archive_rules_use_git_line_boundaries(self):
        vault, state = self.machine()
        pattern = "**/Arşiv/*.md".encode("utf-8")
        for content, matches in (
            (pattern + b"\r-text merge=union\n", True),
            (b"# comment\r" + pattern + b" -text merge=union\n", False),
            (b'"' + pattern + b'"-text merge=union\n', True),
        ):
            with self.subTest(content=content):
                (vault / ".gitattributes").write_bytes(content)
                summary = devices.detect(vault, state)["computers"]["gitattributes"]
                self.assertEqual(summary["archive_no_text"], matches)
                self.assertEqual(summary["archive_union_conflict"], matches)

    def test_gitattributes_receipt_rules_require_same_line_and_exact_attribute(self):
        vault, state = self.machine()
        for content, matches in (
            (b"receipts/**\n*.txt -text\n", False),
            (b"receipts/** example=eol=lf\n", False),
            (b"receipts/**\reol=lf\n", True),
            (b"receipts/**\tcustom -text\r\n", True),
        ):
            with self.subTest(content=content):
                (vault / ".gitattributes").write_bytes(content)
                summary = devices.detect(vault, state)["computers"]["gitattributes"]
                self.assertEqual(summary["receipts_no_text"], matches)

    def test_gitattributes_archive_union_warning_explains_scope_with_all_rules_present(self):
        vault, state = self.machine()
        (vault / ".gitattributes").write_text(
            "receipts/** -text\n"
            "**/Arşiv/*.md -text merge=union\n"
            "**/Last-Session.md merge=union\n"
            "**/Journal.md merge=union\n"
            "**/Kararlar.md merge=union\n",
            encoding="utf-8",
        )
        code, out, err = self.run_cli(vault, state, "devices", "--plan", "--level", "computers")
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        self.assertFalse(any("Add the recommended rules" in step for step in plan["manual_steps"]))
        warning, = plan["warnings"]
        self.assertIn("root .gitattributes", warning)
        self.assertIn("git check-attr text merge --", warning)

    def test_gitattributes_archive_rule_requires_text_for_byte_preservation(self):
        # Git normalizes CRLF archive bytes with `eol=lf` and preserves them with `-text`.
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        archive = vault_a / "Projeler" / "ornek" / "Arşiv" / "2026-12-04.md"
        archive.parent.mkdir(parents=True)
        crlf = b"## 2026-12-04\r\n- ornek kayit\r\n<!-- /beyin-compact-v1 -->\r\n"
        archive.write_bytes(crlf)
        rel = archive.relative_to(vault_a).as_posix()

        (vault_a / ".gitattributes").write_text("**/Arşiv/*.md eol=lf\n", encoding="utf-8", newline="\n")
        git(vault_a, "add", "--", rel)
        env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        blob = subprocess.run([GIT, "-C", str(vault_a), "cat-file", "blob", ":" + rel],
                              capture_output=True, check=True, timeout=20, env=env).stdout
        self.assertEqual(blob, crlf.replace(b"\r\n", b"\n"))

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--detect")
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["computers"]["gitattributes"]["archive_no_text"])

        code, out, err = self.run_cli(vault_a, state_a, "devices", "--plan", "--level", "computers")
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        self.assertTrue(any("Arşiv/*.md -text" in step for step in plan["manual_steps"]), plan["manual_steps"])

        (vault_a / ".gitattributes").write_text("**/Arşiv/*.md -text\n", encoding="utf-8", newline="\n")
        # A racy index entry can compare raw CRLF worktree bytes with the old LF blob.
        # Force removal of the index entry so the next add applies the new attribute.
        git(vault_a, "rm", "-q", "-f", "--cached", "--", rel)
        git(vault_a, "add", "--", rel)
        blob = subprocess.run([GIT, "-C", str(vault_a), "cat-file", "blob", ":" + rel],
                              capture_output=True, check=True, timeout=20, env=env).stdout
        self.assertEqual(blob, crlf)

    def test_pending_git_stash_is_warned_in_devices_sync_and_doctor_without_leaking_message(self):
        self.patient_stash_probe()
        _, (vault_a, state_a), _ = self.setup_bare_pair()
        code, _, err = self.run_cli(vault_a, state_a, "devices", "--apply", "--level", "computers")
        self.assertEqual(code, 0, err)

        # Negative control: clean repo with no stash reports no stash warning
        code, st_clean, err = self.run_cli(vault_a, state_a, "devices")
        self.assertEqual(code, 0, err)
        self.assertNotIn("stash_count", json.loads(st_clean))

        # Create a stashed local change with a private message that must never appear in outputs
        secret_msg = "PRIVATE-STASH-SECRET-98765"
        (vault_a / "Last-Session.md").write_text("## 2026-12-05 23:00 · stashed · a1b2c3d4\n- work\n", encoding="utf-8")
        git(vault_a, "stash", "push", "-m", secret_msg)

        # devices status warns and reports stash_count without leaking the stash message
        code, st_out, err = self.run_cli(vault_a, state_a, "devices")
        self.assertEqual(code, 0, err)
        st_data = json.loads(st_out)
        self.assertEqual(st_data.get("stash_count"), 1)
        self.assertTrue(any("git stash list" in w for w in st_data.get("warnings", [])))
        self.assertNotIn(secret_msg, st_out)

        # devices --plan warns too
        code, pl_out, err = self.run_cli(vault_a, state_a, "devices", "--plan", "--level", "computers")
        self.assertEqual(code, 0, err)
        self.assertTrue(any("git stash list" in w for w in json.loads(pl_out).get("warnings", [])))
        self.assertNotIn(secret_msg, pl_out)

        # devices --sync-once succeeds on clean worktree but warns about the pending stash
        code, so_out, err = self.run_cli(vault_a, state_a, "devices", "--sync-once")
        self.assertEqual(code, 0, err)
        so_data = json.loads(so_out)
        self.assertEqual(so_data.get("stash_count"), 1)
        self.assertTrue(any("git stash list" in w for w in so_data.get("warnings", [])))
        self.assertNotIn(secret_msg, so_out)

        # doctor reports stash_count and warning under devices (and never leaks stash message)
        code, doc_out, err = self.run_cli(vault_a, state_a, "doctor")
        self.assertEqual(code, 0, err)
        doc_devices = json.loads(doc_out)["devices"]
        self.assertEqual(doc_devices.get("stash_count"), 1)
        self.assertTrue(any("git stash list" in w for w in doc_devices.get("warnings", [])))
        self.assertNotIn(secret_msg, doc_out)

        # Dropping the stash clears the warning in both status and doctor
        git(vault_a, "stash", "drop")
        code, doc_after, err = self.run_cli(vault_a, state_a, "doctor")
        self.assertEqual(code, 0, err)
        self.assertNotIn("stash_count", json.loads(doc_after)["devices"])
        self.assertNotIn("warnings", json.loads(doc_after)["devices"])

    def test_stash_count_ignores_git_log_signature_verification(self):
        self.patient_stash_probe()
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        (vault / "Last-Session.md").write_text("# Stashed work\n", encoding="utf-8", newline="\n")
        git(vault, "stash", "push", "-m", "ordinary stash")

        headers, message = git(vault, "cat-file", "commit", "refs/stash").split("\n\n", 1)
        signed = self.tmp / "signed-commit"
        signed.write_text(
            headers + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n dGVzdA==\n"
            " -----END PGP SIGNATURE-----\n\n" + message + "\n",
            encoding="utf-8", newline="\n",
        )
        sha = git(vault, "hash-object", "-w", "-t", "commit", str(signed))
        git(vault, "stash", "store", "-m", "signed stash fixture", sha)
        git(vault, "config", "log.showSignature", "true")
        git(vault, "config", "gpg.program", sys.executable)

        self.assertEqual(devices.status(vault, state).get("stash_count"), 2)

    def test_stash_probe_spawn_error_does_not_hide_sync_result(self):
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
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
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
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

        spec = importlib.util.spec_from_file_location("devices_cli_timeout_test", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        engine = mock.Mock(spec_set=["sync"])
        engine.sync.return_value = {"status": "ok"}
        with (
            mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
            mock.patch.object(cli, "load_sync", return_value=mock.Mock(return_value=engine)),
            cut("push"),
        ):
            result, code = cli.main(["--vault", str(vault), "--state", str(state), "devices", "--sync-once", "--push"],
                                    return_result=True)
        self.assertEqual((result["status"], result["pushed"], code), ("push_timeout", False, 2))
        self.assertIn("may still arrive", " ".join(result["recovery_steps"]))
        self.assertNotIn("rebase", " ".join(result["recovery_steps"]))
        self.assertEqual((limits["fetch"], limits["push"]), (devices.TRANSFER_TIMEOUT,) * 2)
        self.assertGreaterEqual(devices.TRANSFER_TIMEOUT, 600)
        with cut("fetch"), self.assertRaisesRegex(devices.DevicesError, "run `git fetch` in the vault yourself"):
            devices.sync_once(vault, state, push=True)
        self.assertEqual(devices.sync_once(vault, state, push=True)["status"], "synced")

    def test_pending_stash_plan_and_early_sync_results_preserve_detect_shape(self):
        self.patient_stash_probe()
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        detect_before = devices.detect(vault, state)
        with self.subTest("detect without stash"):
            self.assertNotIn("stash_count", detect_before["computers"])

        (vault / "Last-Session.md").write_text("# Work to revisit\n", encoding="utf-8", newline="\n")
        git(vault, "stash", "push", "-m", "private work to revisit")
        with self.subTest("detect with stash"):
            self.assertEqual(devices.detect(vault, state), detect_before)
        with self.subTest("plan counts stash"):
            code, out, err = self.run_cli(vault, state, "devices", "--plan", "--level", "computers")
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out).get("stash_count"), 1)

        (vault / "new.md").write_text("# Unstashed work\n", encoding="utf-8", newline="\n")
        with self.subTest("dirty worktree"):
            code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
            self.assertEqual(code, 2, err)
            result = json.loads(out)
            self.assertEqual(result["status"], "dirty_worktree")
            self.assertEqual(result.get("stash_count"), 1)
            self.assertTrue(any("git stash list" in warning for warning in result["warnings"]))

        with self.subTest("sync lock held"), devices._sync_lock(state):
            code, out, err = self.run_cli(vault, state, "devices", "--sync-once")
            self.assertEqual(code, 2, err)
            result = json.loads(out)
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result.get("stash_count"), 1)
            self.assertTrue(any("git stash list" in warning for warning in result["warnings"]))

    def test_busy_sync_uses_short_timeouts_for_optional_stash_checks(self):
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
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
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        (vault / "Last-Session.md").write_bytes(b"# Pending work\n")
        git(vault, "stash", "push", "-m", "pending work")
        real_run = subprocess.run

        def check_stash_env(args, *, env, **kwargs):
            if git_subcommand(args)[:2] == ["stash", "list"]:
                self.assertEqual(env.get("GIT_NO_LAZY_FETCH"), "1")
                self.assertEqual(env.get("GIT_ALLOW_PROTOCOL"), "")
            return real_run(args, env=env, **kwargs)

        with mock.patch.object(devices.subprocess, "run", side_effect=check_stash_env):
            self.assertEqual(devices.status(vault, state).get("stash_count"), 1)

    def test_doctor_reports_gitattributes_summary_and_human_warnings_readonly(self):
        _, (vault, state), _ = self.setup_bare_pair()
        devices.apply(vault, state, {"level": "computers"})
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        # 1) Archive union conflict + missing Kararlar union rule
        (vault / ".gitattributes").write_text(
            "receipts/** -text\n**/Arşiv/*.md merge=union\n**/Last-Session.md merge=union\n**/Journal.md merge=union\n",
            encoding="utf-8",
            newline="\n",
        )
        before_tree = self.tree(vault)
        before_state = self.tree(state)
        doc_unit = devices.doctor(state, vault=vault)
        self.assertTrue(doc_unit["gitattributes"]["archive_union_conflict"])
        self.assertEqual(doc_unit["gitattributes"]["missing_union_rules"], ["**/Kararlar.md merge=union"])
        self.assertTrue(any("**/Arşiv/*.md merge=union" in w for w in doc_unit.get("warnings", [])))
        self.assertEqual(self.tree(vault), before_tree)
        self.assertEqual(self.tree(state), before_state)

        done_json = subprocess.run(
            [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "doctor"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(done_json.returncode, 0, done_json.stderr)
        doc_payload = json.loads(done_json.stdout)
        doc_json = doc_payload["devices"]
        self.assertTrue(doc_json["gitattributes"]["archive_union_conflict"])

        spec = importlib.util.spec_from_file_location("devices_doctor_entry_test", ROOT / "scripts/beyin_entry.py")
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        human_out = entry.human_result(doc_payload, "doctor")
        self.assertIn(".gitattributes", human_out)
        self.assertIn("merge=union", human_out)

        # 2) Clean multi-machine .gitattributes clears gitattributes warnings
        (vault / ".gitattributes").write_text(
            "receipts/** -text\n**/Arşiv/*.md -text\n"
            "**/Last-Session.md merge=union\n**/Journal.md merge=union\n**/Kararlar.md merge=union\n",
            encoding="utf-8",
            newline="\n",
        )
        clean_unit = devices.doctor(state, vault=vault)
        self.assertFalse(clean_unit["gitattributes"]["archive_union_conflict"])
        self.assertEqual(clean_unit["gitattributes"]["missing_union_rules"], [])
        self.assertNotIn("warnings", clean_unit)
        clean_json = subprocess.run(
            [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "doctor"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(clean_json.returncode, 0, clean_json.stderr)
        clean_human = entry.human_result(json.loads(clean_json.stdout), "doctor")
        self.assertNotIn(".gitattributes", clean_human)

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
        self.assertEqual(result["status"], "sync_degraded")
        self.assertEqual(result["phase"], "local_sync")
        self.assertTrue(result["rebased"])
        self.assertFalse(result["pushed"])
        self.assertEqual(result["error_type"], "RuntimeError")
        self.assertTrue(result.get("recovery_steps"))
        self.assertNotIn("index database locked", json.dumps(result))

        last_sync = json.loads((state_a / devices.LAST_SYNC_FILE).read_text(encoding="utf-8"))
        self.assertNotIn("index database locked", json.dumps(last_sync))
        self.assertEqual(last_sync["status"], "sync_degraded")
        self.assertTrue(last_sync["rebased"])
        self.assertFalse(last_sync["pushed"])
        self.assertEqual(last_sync["error_type"], "RuntimeError")
        self.assertEqual(last_sync["phase"], "local_sync")
        self.assertEqual(last_sync["recovery_steps"], result["recovery_steps"])
        self.assertEqual(devices.doctor(state_a, vault=vault_a)["last_sync"], last_sync)
        self.assertEqual(devices.status(vault_a, state_a)["last_sync"], last_sync)

        # A stored message must never become a recovery instruction.
        damaged = {**last_sync, "recovery_steps": ["private path or untrusted command"]}
        (state_a / devices.LAST_SYNC_FILE).write_text(json.dumps(damaged), encoding="utf-8")
        self.assertEqual(devices.status(vault_a, state_a)["last_sync"], last_sync)
        devices._write_last_sync(state_a, damaged)
        stored = (state_a / devices.LAST_SYNC_FILE).read_text(encoding="utf-8")
        self.assertNotIn("private path or untrusted command", stored)
        self.assertEqual(json.loads(stored)["recovery_steps"], result["recovery_steps"])

        # CLI must not exit 0 when sync_callback raises
        spec = importlib.util.spec_from_file_location("devices_cli_callback_err_test", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        engine = mock.Mock(spec_set=["sync"])
        engine.sync.side_effect = RuntimeError("cli index failure")
        with (
            mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
            mock.patch.object(cli, "load_sync", return_value=mock.Mock(return_value=engine)),
        ):
            cli_result, exit_code = cli.main(
                ["--vault", str(vault_a), "--state", str(state_a), "devices", "--sync-once"],
                return_result=True,
            )
        self.assertEqual(exit_code, 2)
        self.assertEqual(cli_result["status"], "sync_degraded")
        self.assertEqual(cli_result["error_type"], "RuntimeError")


if __name__ == "__main__":
    unittest.main()
