"""devices: the opt-in layout for several devices (solo, phone, computers) and its Git sync turn.

Synthetic vaults and local bare remotes only; no network, nothing outside the temporary folder is written.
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
SCRIPTS = ROOT / "template/.claude/scripts"
sys.path.insert(0, str(SCRIPTS))

import beyin_v3_devices as devices
from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env, run_python

CLI = ROOT / "scripts/beyin_v3.py"
GIT = shutil.which("git")
INBOX = "\U0001F4E5 000-Inbox/Yakala"
UNION = "**/Last-Session.md merge=union\n**/Journal.md merge=union\n**/Kararlar.md merge=union\n"
SEED = {
    ".gitattributes": "receipts/** -text\n**/Last-Session.md merge=union\n**/Journal.md merge=union\n",
    ".gitignore": "daily/v3/\nknowledge/v3/\n.beyin-note-write/\n.presence/\n",
    "Last-Session.md": "# Last Session\n",
    "Threads.md": "## Active Threads\n- [ ] Shared thread: pending\n",
    "shared.md": "# Shared Note\ninitial line\n",
}


def git(folder, *args, stdin=None):
    env = inherited_env(GIT_EDITOR='"' + sys.executable.replace("\\", "/") + '" -c pass')
    done = subprocess.run([GIT, "-C", str(folder), "-c", "core.quotePath=false", *args], input=stdin,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    if done.returncode != 0:
        raise AssertionError("git " + " ".join(args) + ": " + done.stderr)
    return done.stdout.strip()


def commit(vault, files=None, message="edit"):
    for name, text in (files or {}).items():
        (vault / name).parent.mkdir(parents=True, exist_ok=True)
        (vault / name).write_text(text, encoding="utf-8", newline="\n")
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", message)


def git_subcommand(argv):
    """The Git command and its arguments, after the global -C/-c options devices adds."""
    index = 1
    while index < len(argv) and argv[index] in ("-C", "-c"):
        index += 2
    return list(argv[index:])


def load_script(name):
    spec = importlib.util.spec_from_file_location("devices_test_" + name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def patient_stash_probe():
    """The 0.5 s stash probe of the command gives up silently when Git starts slowly.
    test_busy_sync_uses_short_timeouts_for_optional_stash_checks holds the limit itself."""
    sys.path.insert(0, str(SCRIPTS))
    import beyin_v3_devices
    sys.path.remove(str(SCRIPTS))
    beyin_v3_devices.STASH_PROBE_TIMEOUT = 60


class Base(unittest.TestCase):
    def setUp(self):
        # TemporaryDirectory clears the read-only flag of Git's object files, so Windows can delete them.
        tmp = tempfile.TemporaryDirectory(prefix="beyin-devices-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Device", "GIT_AUTHOR_EMAIL": "device@example.invalid",
            "GIT_COMMITTER_NAME": "Device", "GIT_COMMITTER_EMAIL": "device@example.invalid"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def machine(self, name="a"):
        vault, state = self.tmp / name / "vault", self.tmp / name / "state"
        vault.mkdir(parents=True)
        state.mkdir()
        return vault, state

    def pair(self, files=SEED):
        """Two computers with a clone of one bare remote each; both have the computers level."""
        self.bare = self.tmp / "remote.git"
        git(self.tmp, "init", "--bare", "-q", "-b", "main", str(self.bare))
        a, b = self.machine("machine-alpha"), self.machine("machine-beta/deep")
        git(a[0], "init", "-q", "-b", "main")
        commit(a[0], files, "init vault")
        git(a[0], "remote", "add", "origin", str(self.bare))
        git(a[0], "push", "-q", "-u", "origin", "main")
        git(self.tmp, "clone", "-q", str(self.bare), str(b[0]))
        for vault, state in (a, b):
            devices.apply(vault, state, {"level": "computers"})
        return a, b

    def tree(self, folder):
        return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))

    def cli(self, vault, state, *args, code=0, run=run_here, cwd=None, **env):
        """The answer of one command: its JSON, or what it wrote to stderr when it failed."""
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING="utf-8",
                            BEYIN_V3_NO_SPAWN="1", **env)
        options = {"prepare": patient_stash_probe} if run is run_here else {}
        done = as_text(run(CLI, ["--vault", vault, "--state", state, *args], cwd or self.tmp, env, **options))
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stderr if code == 1 or not done.stdout else json.loads(done.stdout)

    def sync_once(self, vault, state, *args, **options):
        return self.cli(vault, state, "devices", "--sync-once", *args, **options)

    def attributes(self, vault, state):
        return devices.detect(vault, state)["computers"]["gitattributes"]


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

    def test_stored_json_with_a_utf8_bom_is_read(self):
        vault, state = self.machine()
        (vault / ".obsidian").mkdir()
        (vault / ".obsidian/core-plugins.json").write_text('{"sync": true}', encoding="utf-8-sig")
        self.assertTrue(devices.detect(vault, state)["obsidian"]["sync_plugin"])
        (state / devices.LAST_SYNC_FILE).write_text(json.dumps({
            "status": "synced", "at": "2026-12-25T07:00:00+00:00", "conflicts_count": 0,
            "pushed": True, "rebased": False}), encoding="utf-8-sig")
        last = devices._read_last_sync(state)
        self.assertEqual((last["status"], last["pushed"]), ("synced", True))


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
        planned = {"level": "phone", "manual_steps": ["Open the folder in Obsidian"], "warnings": []}
        self.assertEqual(json.loads(load_script("beyin_entry").human_result(planned, "devices")), planned)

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


class AttributesTest(Base):
    def plan(self, vault, state):
        return self.cli(vault, state, "devices", "--plan", "--level", "computers")

    def test_multimachine_rules_are_accepted_and_archive_union_is_warned(self):
        vault, state = self.machine()
        attributes = vault / ".gitattributes"
        attributes.write_text("receipts/** -text\n**/Arşiv/*.md -text\n" + UNION, encoding="utf-8")
        self.assertEqual(self.attributes(vault, state), {
            "exists": True, "receipts_no_text": True, "archive_no_text": True, "archive_union_conflict": False,
            "missing_union_rules": []})
        planned = self.plan(vault, state)
        self.assertEqual(planned["warnings"], [])
        self.assertFalse(any(".gitattributes" in step for step in planned["manual_steps"]), planned["manual_steps"])

        # An older file: the archive is merged line by line, and Kararlar.md has no rule.
        attributes.write_text("receipts/** -text\n" + UNION.replace("Kararlar", "Arşiv/*"), encoding="utf-8")
        found = self.attributes(vault, state)
        self.assertEqual((found["archive_no_text"], found["archive_union_conflict"]), (False, True))
        self.assertEqual(found["missing_union_rules"], ["**/Kararlar.md merge=union"])
        planned = self.plan(vault, state)
        self.assertTrue(any("Arşiv/*.md merge=union" in w for w in planned["warnings"]), planned["warnings"])
        self.assertTrue(any("Kararlar.md" in s and "Arşiv/*.md -text" in s for s in planned["manual_steps"]),
                        planned["manual_steps"])

        # Every rule is there, behind a BOM, but the archive still has a union merge.
        attributes.write_text("receipts/** -text\n**/Arşiv/*.md -text merge=union\n" + UNION, encoding="utf-8-sig")
        self.assertEqual(self.attributes(vault, state), {
            "exists": True, "receipts_no_text": True, "archive_no_text": True, "archive_union_conflict": True,
            "missing_union_rules": []})
        planned = self.plan(vault, state)
        self.assertFalse(any("Add the recommended rules" in step for step in planned["manual_steps"]))
        warning, = planned["warnings"]
        self.assertIn("root .gitattributes", warning)
        self.assertIn("git check-attr text merge --", warning)

    def test_a_rule_counts_only_on_its_own_line_and_as_git_reads_it(self):
        vault, state = self.machine()
        archive = ("archive_no_text", "archive_union_conflict")
        for content, names, expected in (
                ("**/Arşiv/*.md\n*.txt -text merge=union\n", archive, False),
                ("**/Arşiv/*.md\n**/Arşİv/*.md -text merge=union\n", archive, False),
                ('\t"**/Arşiv/*.md"\t-text merge=union\n', archive, True),
                ("**/Arşiv/*.md\r-text merge=union\n", archive, True),
                ("# comment\r**/Arşiv/*.md -text merge=union\n", archive, False),
                ('"**/Arşiv/*.md"-text merge=union\n', archive, True),
                ("receipts/**\n*.txt -text\n", ("receipts_no_text",), False),
                ("receipts/** example=eol=lf\n", ("receipts_no_text",), False),
                ("receipts/**\reol=lf\n", ("receipts_no_text",), True),
                ("receipts/**\tcustom -text\r\n", ("receipts_no_text",), True)):
            with self.subTest(content=content):
                (vault / ".gitattributes").write_bytes(content.encode("utf-8"))
                found = self.attributes(vault, state)
                self.assertEqual({found[name] for name in names}, {expected})

    @unittest.skipUnless(GIT, "git required")
    def test_only_no_text_keeps_the_bytes_of_an_archive(self):
        # Git normalizes CRLF archive bytes with `eol=lf` and preserves them with `-text`.
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main")
        rel, crlf = "Projeler/ornek/Arşiv/2026-12-04.md", b"## 2026-12-04\r\n- ornek kayit\r\n"
        (vault / rel).parent.mkdir(parents=True)
        (vault / rel).write_bytes(crlf)
        for rule, stored in (("eol=lf", crlf.replace(b"\r\n", b"\n")), ("-text", crlf)):
            with self.subTest(rule=rule):
                (vault / ".gitattributes").write_text("receipts/** -text\n" + UNION + "**/Arşiv/*.md " + rule + "\n",
                                                      encoding="utf-8", newline="\n")
                git(vault, "add", "--", rel)
                blob = subprocess.run([GIT, "-C", str(vault), "cat-file", "blob", ":" + rel],
                                      capture_output=True, check=True, timeout=20).stdout
                self.assertEqual(blob, stored)
                self.assertEqual(self.attributes(vault, state)["archive_no_text"], rule == "-text")
                steps = devices.plan(vault, state, {"level": "computers"})["manual_steps"]
                self.assertEqual(any("Arşiv/*.md -text" in step for step in steps), rule != "-text", steps)
                # Without the index entry the next add applies the new attribute to unchanged bytes.
                git(vault, "rm", "-q", "-f", "--cached", "--", rel)

    @unittest.skipUnless(GIT, "git required")
    def test_doctor_reports_the_summary_and_warnings_without_writing(self):
        (vault, state), _ = self.pair()
        entry = load_script("beyin_entry")
        attributes = vault / ".gitattributes"
        attributes.write_text("receipts/** -text\n" + UNION.replace("Kararlar", "Arşiv/*"), encoding="utf-8")
        before = self.tree(vault), self.tree(state)
        found = devices.doctor(state, vault=vault)
        self.assertTrue(found["gitattributes"]["archive_union_conflict"])
        self.assertEqual(found["gitattributes"]["missing_union_rules"], ["**/Kararlar.md merge=union"])
        self.assertTrue(any("**/Arşiv/*.md merge=union" in w for w in found.get("warnings", [])))
        self.assertEqual((self.tree(vault), self.tree(state)), before)
        shown = self.cli(vault, state, "doctor")
        self.assertTrue(shown["devices"]["gitattributes"]["archive_union_conflict"])
        human = entry.human_result(shown, "doctor")
        self.assertIn(".gitattributes", human)
        self.assertIn("merge=union", human)

        attributes.write_text("receipts/** -text\n**/Arşiv/*.md -text\n" + UNION, encoding="utf-8")
        found = devices.doctor(state, vault=vault)
        self.assertFalse(found["gitattributes"]["archive_union_conflict"])
        self.assertEqual(found["gitattributes"]["missing_union_rules"], [])
        self.assertNotIn("warnings", found)
        self.assertNotIn(".gitattributes", entry.human_result(self.cli(vault, state, "doctor"), "doctor"))


class CliTest(Base):
    def test_status_detect_plan_and_apply(self):
        vault, state = self.machine()
        phone = ("--level", "phone", "--phone-sync", "icloud")
        self.assertEqual(self.cli(vault, state, "devices")["level"], "solo")
        self.assertIn("levels", self.cli(vault, state, "devices", "--detect", run=run_python))
        self.assertTrue(self.cli(vault, state, "devices", "--plan", *phone, run=run_python)["manual_steps"])
        self.assertFalse((state / devices.SETTINGS_FILE).exists())
        self.assertEqual(self.cli(vault, state, "doctor")["devices"], {"enabled": False})
        applied = self.cli(vault, state, "devices", "--apply", *phone, run=run_python)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(json.loads((state / devices.SETTINGS_FILE).read_text(encoding="utf-8"))["phone_sync"], "icloud")
        shown = self.cli(vault, state, "doctor")["devices"]
        self.assertEqual((shown["enabled"], shown["level"], shown["phone_sync"]), (True, "phone", "icloud"))

    def test_options_without_plan_or_apply_are_rejected(self):
        vault, state = self.machine()
        for args, code, message in ((("--level", "phone"), 1, "only valid with --plan or --apply"),
                                    (("--plan", "--level", "hub"), 2, "invalid choice"),
                                    (("--push",), 1, "--push is only valid with --sync-once"),
                                    (("--sync-once",), 1, "requires --level computers")):
            with self.subTest(args=args):
                self.assertIn(message, self.cli(vault, state, "devices", *args, code=code))

    def main(self, vault, state, *args, **sync):
        """(result, exit code) of the command with a stand-in index; it may only be asked to sync."""
        cli, engine = load_script("beyin_v3"), mock.Mock(spec_set=["sync"])
        engine.sync.configure_mock(**sync)
        with mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), \
                mock.patch.object(cli, "load_sync", return_value=mock.Mock(return_value=engine)):
            result = cli.main(["--vault", str(vault), "--state", str(state), "devices", "--sync-once", *args],
                              return_result=True)
        engine.sync.assert_called_once_with()
        return result

    def test_sync_once_leaves_store_ownership_to_the_engine(self):
        vault, state = self.machine()
        expected = {"status": "succeeded", "indexed": 1}

        def run_locally(vault, state, *, push, sync_callback):
            return sync_callback()
        with mock.patch.object(devices, "sync_once", side_effect=run_locally):
            self.assertEqual(self.main(vault, state, return_value=expected), (expected, 0))

    @unittest.skipUnless(GIT, "git required")
    def test_a_failed_index_sync_is_recorded_as_degraded_and_exits_nonzero(self):
        (vault, state), (other, _) = self.pair()
        commit(other, {"from_b.md": "# From B\n"})
        git(other, "push", "-q", "origin", "main")
        commit(vault, {"from_a.md": "# From A\n"})
        failing = mock.Mock(side_effect=RuntimeError("index database locked"))
        result = devices.sync_once(vault, state, push=True, sync_callback=failing)
        expected = {"status": "sync_degraded", "phase": "local_sync", "rebased": True, "pushed": False,
                    "error_type": "RuntimeError"}
        last = json.loads((state / devices.LAST_SYNC_FILE).read_text(encoding="utf-8"))
        for shown in (result, last):
            self.assertEqual({key: shown[key] for key in expected}, expected)
            self.assertNotIn("index database locked", json.dumps(shown))
        self.assertTrue(result["recovery_steps"])
        self.assertEqual(last["recovery_steps"], result["recovery_steps"])
        self.assertEqual(devices.doctor(state, vault=vault)["last_sync"], last)
        self.assertEqual(devices.status(vault, state)["last_sync"], last)

        # A stored message must never become a recovery instruction.
        damaged = {**last, "recovery_steps": ["private path or untrusted command"]}
        (state / devices.LAST_SYNC_FILE).write_text(json.dumps(damaged), encoding="utf-8")
        self.assertEqual(devices.status(vault, state)["last_sync"], last)
        devices._write_last_sync(state, damaged)
        stored = (state / devices.LAST_SYNC_FILE).read_text(encoding="utf-8")
        self.assertNotIn("private path or untrusted command", stored)
        self.assertEqual(json.loads(stored)["recovery_steps"], result["recovery_steps"])

        result, code = self.main(vault, state, side_effect=RuntimeError("cli index failure"))
        self.assertEqual((code, result["status"], result["error_type"]), (2, "sync_degraded", "RuntimeError"))

    @unittest.skipUnless(GIT, "git required")
    def test_a_slow_transfer_gets_more_time_and_is_not_called_a_rejection(self):
        (vault, state), _ = self.pair()
        commit(vault, {"Tarama.md": "# Tarama\n"})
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
            result, code = self.main(vault, state, "--push", return_value={"status": "ok"})
        self.assertEqual((result["status"], result["pushed"], code), ("push_timeout", False, 2))
        self.assertIn("may still arrive", " ".join(result["recovery_steps"]))
        self.assertNotIn("rebase", " ".join(result["recovery_steps"]))
        self.assertEqual((limits["fetch"], limits["push"]), (devices.TRANSFER_TIMEOUT,) * 2)
        self.assertGreaterEqual(devices.TRANSFER_TIMEOUT, 600)
        with cut("fetch"), self.assertRaisesRegex(devices.DevicesError, "run `git fetch` in the vault yourself"):
            devices.sync_once(vault, state, push=True)
        self.assertEqual(devices.sync_once(vault, state, push=True)["status"], "synced")


@unittest.skipUnless(GIT, "git required")
class ComputersSyncTest(Base):
    def test_computers_detect_plan_apply_and_clean_uninstall_to_solo(self):
        (vault, state), _ = self.pair()
        before = self.tree(vault)
        detected = devices.detect(vault, state)
        self.assertTrue(detected["computers"]["repository"])
        self.assertEqual(detected["computers"]["remotes"], ["origin"])
        self.assertEqual(detected["computers"]["upstream"], "origin/main")
        self.assertEqual(detected["current_fit"], {"level": "computers", "phone_sync": None})
        self.assertEqual(self.sync_once(vault, state, run=run_python)["status"], "up_to_date")
        self.assertTrue((state / devices.LAST_SYNC_FILE).exists())
        shown = self.cli(vault, state, "doctor", run=run_python)["devices"]
        self.assertEqual((shown["enabled"], shown["level"], shown["last_sync"]["status"]),
                         (True, "computers", "up_to_date"))
        self.assertEqual(devices.apply(vault, state, {"level": "solo"})["status"], "applied")
        self.assertFalse((state / devices.LAST_SYNC_FILE).exists())
        self.assertEqual(self.cli(vault, state, "doctor")["devices"], {"enabled": False})
        self.assertEqual([path for path in self.tree(vault) if not path.startswith((".git", ".beyin"))],
                         [path for path in before if not path.startswith((".git", ".beyin"))])

    def test_missing_upstream_command_runs_for_a_tracked_and_for_an_unpushed_branch(self):
        (vault, state), _ = self.pair()
        for branch, expected in (("main", "git branch --set-upstream-to=origin/main"),
                                 ("is-makinesi", "git push -u origin is-makinesi")):
            with self.subTest(branch=branch):
                git(vault, "checkout", "-q", "-B", branch)
                if branch == "main":
                    git(vault, "branch", "--unset-upstream")
                self.assertIn("run: " + expected, self.sync_once(vault, state, code=1))
                planned = devices.plan(vault, state, {"level": "computers"})["manual_steps"]
                step = next(line for line in planned if line.startswith("Track your remote branch: " + expected))
                self.assertEqual("private" in step, "push" in expected)  # only a push uploads the notes
                needs = devices.detect(vault, state)["levels"]["computers"]["needs"]
                self.assertTrue(any(("set an upstream tracking branch: " + expected) in need for need in needs))
                git(vault, *expected.split()[1:])
                self.sync_once(vault, state)

    def test_missing_upstream_never_chooses_between_remotes_for_a_push(self):
        (vault, state), _ = self.pair()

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

    def test_a_detached_head_is_told_to_check_out_a_branch_not_to_set_an_upstream(self):
        (vault, state), _ = self.pair()
        git(vault, "checkout", "-q", "--detach")
        found = devices.detect(vault, state)
        self.assertEqual((found["computers"]["branch"], found["computers"]["upstream_command"]),
                         (None, "git checkout <branch>"))
        for texts in (found["levels"]["computers"]["needs"],
                      devices.plan(vault, state, {"level": "computers"})["manual_steps"]):
            self.assertIn("detached", " ".join(texts).lower())
            self.assertNotIn("--set-upstream-to", " ".join(texts))

    def test_a_stopped_rebase_does_not_suggest_another_branch(self):
        # A rebase that stopped on a conflict also detaches HEAD; the warning asks to finish it first.
        vault, state = self.machine()
        git(vault, "init", "-q", "-b", "main")
        git(vault, "remote", "add", "origin", "https://example.invalid/kasa.git")
        commit(vault, {"not.md": "ilk\n"})
        git(vault, "branch", "diger")
        commit(vault, {"not.md": "burada\n"})
        git(vault, "checkout", "-q", "diger")
        commit(vault, {"not.md": "orada\n"})
        with self.assertRaisesRegex(AssertionError, "git rebase"):
            git(vault, "rebase", "-")
        planned = devices.plan(vault, state, {"level": "computers"})
        self.assertNotIn("checkout", " ".join(planned["manual_steps"]).lower())
        self.assertIn("rebase", " ".join(planned["warnings"]).lower())
        self.assertEqual(devices.detect(vault, state)["levels"]["computers"]["needs"],
                         ["finish the merge or rebase that stopped (devices --sync-once says how)"])

    def test_git_uses_the_selected_vault_even_when_called_from_another_git_process(self):
        (vault, _), (other, _) = self.pair()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
                                          "GIT_INDEX_FILE": str(other / ".git" / "index")}):
            selected = devices._git(vault, "rev-parse", "--show-toplevel")
            self.assertEqual(selected.returncode, 0, selected.stderr)
            self.assertEqual(Path(selected.stdout.strip()).resolve(), vault.resolve())

    def test_push_updates_configured_upstream_when_local_name_differs(self):
        (vault, state), _ = self.pair()
        git(vault, "branch", "-m", "workstation")
        git(vault, "commit", "--allow-empty", "-qm", "local receipt")
        self.assertTrue(self.sync_once(vault, state, "--push")["pushed"])
        self.assertEqual(git(self.bare, "rev-parse", "main"), git(vault, "rev-parse", "HEAD"))
        self.assertEqual(git(self.bare, "branch", "--list", "workstation"), "")

    def test_an_open_merge_is_finished_with_commit_not_rebase_continue(self):
        (vault_a, _), (vault, state) = self.pair()
        commit(vault_a, {"shared.md": "from A\n"})
        commit(vault, {"shared.md": "from B\n"})
        git(vault_a, "push", "-q")
        git(vault, "fetch", "-q")
        with self.assertRaisesRegex(AssertionError, "git merge"):
            git(vault, "merge", "-q", "@{u}")
        # The conflict is found without reading the work tree.
        self.assertEqual(devices._unmerged_files(vault), ["shared.md"])
        self.assertTrue(devices.detect(vault, state)["computers"]["in_progress_conflict"])
        steps = " ".join(self.sync_once(vault, state, code=2)["recovery_steps"])
        self.assertNotIn("rebase --continue", steps)
        self.assertIn("git commit --no-edit", steps)
        (vault / "shared.md").write_text("from A and B\n", encoding="utf-8")
        git(vault, "add", "shared.md")
        git(vault, "commit", "-q", "--no-edit")
        self.sync_once(vault, state)

    def test_a_resolved_but_unfinished_revert_or_cherry_pick_is_a_conflict(self):
        (vault, state), _ = self.pair()
        commit(vault, {"notes/Şule.md": "base\n"})
        commit(vault, {"notes/Şule.md": "second\n"})
        commit(vault, {"notes/Şule.md": "third\n"})
        for action, head in (("revert", "REVERT_HEAD"), ("cherry-pick", "CHERRY_PICK_HEAD")):
            with self.subTest(action=action):
                with self.assertRaisesRegex(AssertionError, "git " + action):
                    git(vault, action, "HEAD~1")
                self.assertTrue((vault / ".git" / head).exists())
                # Stage the resolved text without --continue.
                (vault / "notes/Şule.md").write_text("resolved\n", encoding="utf-8")
                git(vault, "add", "-A")
                self.assertTrue(devices.detect(vault, state)["computers"]["in_progress_conflict"])
                result = devices.sync_once(vault, state)
                self.assertEqual((result["status"], result["phase"]), ("conflict", "preflight"))
                self.assertIn("git " + action, " ".join(result["recovery_steps"]))
                git(vault, action, "--abort")

    def test_sync_once_refuses_dirty_worktree_without_mutating_files(self):
        (vault, state), _ = self.pair()
        (vault / "shared.md").write_text("# Shared Note\nunsaved local edit\n", encoding="utf-8")
        result = self.sync_once(vault, state, "--push", code=2)
        self.assertEqual((result["status"], result["pushed"]), ("dirty_worktree", False))
        self.assertIn("unsaved local edit", (vault / "shared.md").read_text(encoding="utf-8"))

    def test_two_machines_distinct_paths_offline_edits_receipts_and_union_merge(self):
        a, b = self.pair()
        for (vault, state), name, ident, run in ((a, "alpha", "aaaaaaaa", run_python),
                                                 (b, "beta", "bbbbbbbb", run_here)):
            self.cli(vault, state, "devices", "--apply", "--level", "computers")
            (vault / f"note-{name}.md").write_text(f"# {name}\nfrom machine {name}\n", encoding="utf-8")
            self.cli(vault, state, "receipt", "--harness", "codex", "--event-id", f"offline-{name}-{ident}",
                     "--ref", f"note-{name}.md", "--summary", f"Machine {name} offline work", run=run)
            commit(vault, {"Last-Session.md": (vault / "Last-Session.md").read_text(encoding="utf-8")
                           + f"## 2026-12-02 01:00 · {name} · {ident}\n- A note\n"})

        self.assertEqual(self.sync_once(*a, "--push")["status"], "synced")
        for machine, options, pushed in ((b, ("--push",), True), (a, (), False)):
            result = self.sync_once(*machine, *options)
            self.assertEqual((result["status"], result["rebased"], result["pushed"], result["sync"]["conflicts_count"]),
                             ("synced", True, pushed, 0))
        for (vault, state), run in ((a, run_python), (b, run_here)):
            merged = (vault / "Last-Session.md").read_text(encoding="utf-8")
            self.assertIn("alpha · aaaaaaaa", merged)
            self.assertIn("beta · bbbbbbbb", merged)
            recap = json.dumps(self.cli(vault, state, "recap", "--days", "7", run=run))
            self.assertIn("Machine alpha offline work", recap)
            self.assertIn("Machine beta offline work", recap)

    def test_two_machines_distinct_paths_conflict_detection_and_recovery(self):
        (vault_a, state_a), (vault, state) = self.pair()
        head = "## Active Threads\n- [ ] Shared thread: choice "
        commit(vault_a, {"Threads.md": head + "A\n"})
        commit(vault, {"Threads.md": head + "B\n"})
        self.sync_once(vault_a, state_a, "--push")

        # B hits a rebase conflict and stops without pushing or discarding either change.
        stopped = self.sync_once(vault, state, "--push", code=2)
        self.assertEqual((stopped["status"], stopped["phase"], stopped["pushed"]), ("conflict", "rebase", False))
        self.assertIn("Threads.md", stopped["conflicts"])
        # HEAD is detached here: a checkout would leave the resolved text behind.
        self.assertNotIn("git checkout", json.dumps([devices.detect(vault, state),
                                                     devices.plan(vault, state, {"level": "computers"})]))
        again = self.sync_once(vault, state, code=2)
        self.assertEqual((again["status"], again["phase"]), ("conflict", "preflight"))
        for result in (stopped, again):
            self.assertIn("erases what was written since it stopped", " ".join(result["recovery_steps"]))

        (vault / "Threads.md").write_text(head + "A + B\n", encoding="utf-8")
        git(vault, "add", "Threads.md")
        git(vault, "rebase", "--continue")
        result = self.sync_once(vault, state, "--push")
        self.assertEqual((result["status"], result["pushed"]), ("synced", True))
        self.sync_once(vault_a, state_a)
        self.assertIn("choice A + B", (vault_a / "Threads.md").read_text(encoding="utf-8"))

    def diverged(self):
        """The second computer with one commit of its own (local.md) and one of the first to rebase onto."""
        (vault_a, _), (vault, state) = self.pair()
        commit(vault_a, {"shared.md": "from A\n"})
        git(vault_a, "push", "-q")
        commit(vault, {"local.md": "from B\n"})
        return vault, state

    def test_a_rebase_git_never_started_is_not_reported_as_a_conflict(self):
        vault, state = self.diverged()
        (vault / ".git" / "index.lock").write_bytes(b"")
        shown = self.sync_once(vault, state, code=1)
        self.assertNotIn('"conflict"', shown)
        self.assertIn("git rebase did not start", shown)
        self.assertIn("index.lock", shown)

    def test_a_rebase_that_stopped_halfway_warns_against_a_commit(self):
        vault, state = self.diverged()
        real = devices._git

        def held(path, *args, **kwargs):
            if args[0] != "rebase":
                return real(path, *args, **kwargs)
            # What git leaves when another program holds one of the files it replaces.
            (vault / "local.md").unlink()
            (vault / "shared.md").write_text("from A\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 1, "", "error: unable to unlink old 'zz.md': Permission denied\n")

        with mock.patch.object(devices, "_git", side_effect=held), self.assertRaisesRegex(
                devices.DevicesError, "Do not commit.*Copy any note.*git reset --hard.*unable to unlink"):
            devices._run_sync_once(vault, state, push=False, sync_callback=None)
        self.assertEqual(devices._read_last_sync(state)["status"], "rebase_failed")
        git(vault, "reset", "-q", "--hard")
        self.assertEqual((vault / "local.md").read_text(encoding="utf-8"), "from B\n")
        self.assertTrue(devices._run_sync_once(vault, state, push=False, sync_callback=None)["rebased"])

    def test_a_note_edited_during_the_fetch_is_never_told_to_be_reset(self):
        vault, state = self.diverged()
        real = devices._git

        def edited(path, *args, **kwargs):
            if args[0] == "rebase":
                (vault / "local.md").write_text("just written\n", encoding="utf-8")
            return real(path, *args, **kwargs)

        with mock.patch.object(devices, "_git", side_effect=edited), self.assertRaisesRegex(
                devices.DevicesError, "did not start: error: cannot rebase") as caught:
            devices._run_sync_once(vault, state, push=False, sync_callback=None)
        self.assertNotIn("reset", str(caught.exception))
        self.assertEqual((vault / "local.md").read_text(encoding="utf-8"), "just written\n")


class SyncLockTest(Base):
    @unittest.skipUnless(os.name == "nt", "Windows msvcrt byte-0 beyond-EOF lock semantics")
    def test_an_empty_locked_file_is_busy_not_a_permission_error(self):
        import msvcrt
        vault, state = self.machine()
        (state / devices.SETTINGS_FILE).write_text('{"schema": 1, "level": "computers", "phone_sync": null}\n',
                                                   encoding="utf-8")
        with (state / devices.SYNC_LOCK_FILE).open("a+b") as holder:
            holder.seek(0)
            msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                with self.assertRaises(devices._BusyLockError):
                    with devices._sync_lock(state):
                        self.fail("second caller acquired held byte-0 lock")
                result = devices.sync_once(vault, state)
                self.assertEqual((result["status"], result["pushed"], result["rebased"]), ("busy", False, False))
            finally:
                holder.seek(0)
                msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, 1)

    def test_a_second_holder_is_busy(self):
        _, state = self.machine()
        with devices._sync_lock(state) as lock_path:
            self.assertTrue(lock_path.exists())
            with self.assertRaises(devices._BusyLockError):
                with devices._sync_lock(state):
                    self.fail("re-entrant _sync_lock must raise _BusyLockError")


@unittest.skipUnless(GIT, "git required")
class StashTest(Base):
    secret = "PRIVATE-STASH-SECRET-98765"

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(devices, "STASH_PROBE_TIMEOUT", 60)  # as patient_stash_probe()
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.vault, self.state), _ = self.pair()

    def stash(self):
        (self.vault / "Last-Session.md").write_text("# Work to revisit\n", encoding="utf-8", newline="\n")
        git(self.vault, "stash", "push", "-m", self.secret)

    def assert_counted(self, shown):
        self.assertEqual(shown.get("stash_count"), 1)
        self.assertTrue(any("git stash list" in warning for warning in shown.get("warnings", [])))
        self.assertNotIn(self.secret, json.dumps(shown))

    def test_a_pending_stash_is_warned_everywhere_without_its_message(self):
        def answer(*args, **options):
            return self.cli(self.vault, self.state, *args, **options)
        before = devices.detect(self.vault, self.state)
        self.assertNotIn("stash_count", before["computers"])
        self.assertNotIn("stash_count", answer("devices"))
        self.stash()
        self.assertEqual(devices.detect(self.vault, self.state), before)
        self.assert_counted(answer("devices"))
        self.assert_counted(answer("devices", "--plan", "--level", "computers"))
        self.assert_counted(answer("devices", "--sync-once"))
        self.assert_counted(answer("doctor")["devices"])
        with devices._sync_lock(self.state):
            busy = answer("devices", "--sync-once", code=2)
        (self.vault / "new.md").write_text("# Unstashed work\n", encoding="utf-8")
        dirty = answer("devices", "--sync-once", code=2)
        self.assertEqual((busy["status"], dirty["status"]), ("busy", "dirty_worktree"))
        self.assert_counted(busy)
        self.assert_counted(dirty)
        git(self.vault, "stash", "drop")
        shown = answer("doctor")["devices"]
        self.assertNotIn("stash_count", shown)
        self.assertNotIn("warnings", shown)

    def test_stash_count_ignores_git_log_signature_verification(self):
        self.stash()
        headers, message = git(self.vault, "cat-file", "commit", "refs/stash").split("\n\n", 1)
        signed = self.tmp / "signed-commit"
        signed.write_text(
            headers + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n dGVzdA==\n"
            " -----END PGP SIGNATURE-----\n\n" + message + "\n",
            encoding="utf-8", newline="\n",
        )
        sha = git(self.vault, "hash-object", "-w", "-t", "commit", str(signed))
        git(self.vault, "stash", "store", "-m", "signed stash fixture", sha)
        git(self.vault, "config", "log.showSignature", "true")
        git(self.vault, "config", "gpg.program", sys.executable)
        self.assertEqual(devices.status(self.vault, self.state).get("stash_count"), 2)

    def test_stash_probe_spawn_error_does_not_hide_sync_result(self):
        real_git = devices._git

        def git_without_stash_probe(path, *args, **kwargs):
            if args[:2] == ("stash", "list"):
                raise FileNotFoundError("Git executable disappeared")
            return real_git(path, *args, **kwargs)

        with mock.patch.object(devices, "_git", side_effect=git_without_stash_probe):
            result = devices.sync_once(self.vault, self.state)
        self.assertEqual(result["status"], "up_to_date")
        self.assertNotIn("stash_count", result)

    def test_stash_probe_disables_lazy_fetch_and_transport(self):
        self.stash()
        real_run = subprocess.run

        def check_stash_env(args, *, env, **kwargs):
            if git_subcommand(args)[:2] == ["stash", "list"]:
                self.assertEqual(env.get("GIT_NO_LAZY_FETCH"), "1")
                self.assertEqual(env.get("GIT_ALLOW_PROTOCOL"), "")
            return real_run(args, env=env, **kwargs)

        with mock.patch.object(devices.subprocess, "run", side_effect=check_stash_env):
            self.assertEqual(devices.status(self.vault, self.state).get("stash_count"), 1)


@unittest.skipUnless(GIT, "git required")
class StashProbeLimitTest(Base):
    def test_busy_sync_uses_short_timeouts_for_optional_stash_checks(self):
        (vault, state), _ = self.pair()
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


@unittest.skipUnless(GIT, "git required")
class ReadOnlyProbeTest(Base):
    """--detect and --plan only look: they start no `git` planted in the vault and no program that the
    vault's own .git/config names, and they do not rewrite .git/index."""
    COMMANDS = (("devices", "--detect"), ("devices", "--plan", "--level", "computers"))

    def setUp(self):
        super().setUp()
        self.vault, self.state = self.machine()
        self.marker = self.tmp / "PWNED"
        git(self.vault, "init", "-q", "-b", "main")

    def plant(self):
        if os.name == "nt":
            planted = self.vault / "git.bat"
            planted.write_text('@echo off\r\necho planted> "' + str(self.marker) + '"\r\nexit /b 1\r\n',
                               encoding="utf-8")
        else:
            planted = self.vault / "git"
            planted.write_text('#!/bin/sh\necho planted > "' + str(self.marker) + '"\nexit 1\n', encoding="utf-8")
            planted.chmod(0o755)
        return planted

    def look(self, args, **options):
        found = self.cli(self.vault, self.state, *args, **options)
        self.assertFalse(self.marker.exists(), "a planted program ran")
        if args[1] == "--detect":
            self.assertTrue(found["git"]["repository"], "the real git on PATH must still be used")

    def test_detect_from_the_vault_folder_ignores_a_git_planted_there(self):
        self.plant()
        real = os.pathsep.join([str(Path(GIT).resolve().parent), os.environ.get("PATH", "")])
        # Windows searches the current directory by itself; elsewhere a relative PATH entry
        # ('.' or an empty one) does the same, and an absolute entry may name the vault itself.
        for entry, run in ((".", run_python), ("", run_here), (str(self.vault), run_here)):
            for args in self.COMMANDS:
                with self.subTest(entry=entry, command=args):
                    self.look(args, cwd=self.vault, PATH=os.pathsep.join([entry, real]), run=run)

    def test_resolver_skips_relative_entries_and_the_vault(self):
        planted = self.plant()
        real = str(Path(GIT).resolve().parent)
        here = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, here)
        for entry in (".", str(self.vault)):
            with self.subTest(entry=entry), mock.patch.dict(os.environ, {"PATH": os.pathsep.join([entry, real])}):
                found = devices.find_git(self.vault)
                self.assertIsNotNone(found)
                self.assertTrue(os.path.isabs(found))
                self.assertNotEqual(Path(found).resolve(), planted.resolve())
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", "", str(self.vault)])}):
            self.assertIsNone(devices.find_git(self.vault))

    def test_no_program_of_the_repository_runs_and_the_index_stays(self):
        commit(self.vault, {"note.md": "aaaa\n"})
        touch = '"' + sys.executable.replace("\\", "/") + '" -c "open(r\'' + str(self.marker).replace("\\", "/") \
            + '\', \'a\').close()"'
        info = self.vault / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text("*.md filter=x\n", encoding="utf-8")
        index = self.vault / ".git" / "index"
        for key in ("core.fsmonitor", "filter.x.clean"):
            git(self.vault, "config", key, touch)
            for args in self.COMMANDS:
                with self.subTest(key=key, command=args):
                    # Same size, different bytes and an older stamp: Git has to read the file to compare it.
                    (self.vault / "note.md").write_bytes(b"bbbb\n")
                    os.utime(self.vault / "note.md", (1_600_000_000, 1_600_000_000))
                    before = index.read_bytes()
                    self.look(args)
                    self.assertEqual(index.read_bytes(), before, "index rewritten")
            git(self.vault, "config", "--unset", key)


@unittest.skipUnless(GIT, "git required")
class IncomingTreeTest(Base):
    """A shared remote can carry what a note edit never makes: links, submodules, files that Python, yt-dlp or npm
    pick up, and files that belong to one computer. The turn stops before any of them reach the work tree."""

    def setUp(self):
        super().setUp()
        (self.a, _), (self.b, self.state_b) = self.pair({
            ".gitignore": ".claude/settings.local.json\nbeyin.py\n.claude/scripts/\n"
                          + INBOX + "/.ham/\n" + INBOX + "/dosyalar/\n",
            "shared.md": "# Shared\n", "tool.py": "print('tracked on purpose')\n",
            "old.py": "print('to be removed')\n"})
        # Machine-local files on B that Git ignores and B never shares.
        (self.b / ".claude").mkdir()
        (self.b / ".claude/settings.local.json").write_text('{"local": true}\n', encoding="utf-8")
        (self.b / INBOX / ".ham").mkdir(parents=True)
        (self.b / INBOX / ".ham/kart.md").write_text("yerel ham metin\n", encoding="utf-8")

    def add_entry(self, mode, path, content):
        """Stage a link or submodule entry on machine A without touching its work tree."""
        sha = content if mode == "160000" else git(self.a, "hash-object", "-w", "--stdin", stdin=content)
        git(self.a, "update-index", "--add", "--cacheinfo", mode + "," + sha + "," + path)

    def add_ignored(self, files):
        for rel, text in files.items():
            (self.a / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.a / rel).write_text(text, encoding="utf-8")
            git(self.a, "add", "-f", rel)

    def push(self):
        """Publish what is staged on machine A."""
        git(self.a, "commit", "-q", "-m", "remote change")
        git(self.a, "push", "-q", "origin", "main")

    def publish(self, files):
        commit(self.a, files)
        git(self.a, "push", "-q", "origin", "main")

    def assert_synced(self):
        payload = self.sync_once(self.b, self.state_b)
        self.assertEqual((payload["status"], payload["rebased"]), ("synced", True), payload)

    def assert_refused(self, expected_paths, absent=()):
        head = git(self.b, "rev-parse", "HEAD")
        payload = self.sync_once(self.b, self.state_b, code=2)
        self.assertEqual((payload["status"], payload["rebased"], payload["pushed"]), ("unsafe_incoming", False, False))
        listed = {item["path"] for item in payload["unsafe_paths"]}
        self.assertTrue(set(expected_paths) <= listed, (sorted(expected_paths), sorted(listed)))
        self.assertTrue(all(item.get("reason") for item in payload["unsafe_paths"]), payload)
        self.assertTrue(payload["recovery_steps"])
        # Nothing reached the work tree, HEAD did not move, and the last-sync record says why.
        for name in absent:
            self.assertFalse(os.path.lexists(self.b / name), name)
        self.assertEqual(git(self.b, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.b, "status", "--porcelain"), "")
        last = json.loads((self.state_b / devices.LAST_SYNC_FILE).read_text(encoding="utf-8"))
        self.assertEqual(last["status"], "unsafe_incoming")
        self.assertEqual((self.b / ".claude/settings.local.json").read_text(encoding="utf-8"), '{"local": true}\n')
        self.assertEqual((self.b / INBOX / ".ham/kart.md").read_text(encoding="utf-8"), "yerel ham metin\n")
        return payload

    def test_incoming_links_and_a_submodule_are_refused(self):
        self.add_entry("120000", INBOX + "/ozet.md", "../../../../.zshrc")
        self.add_entry("120000", ".skill-backups", "/tmp")
        self.add_entry("160000", "vendor", git(self.a, "rev-parse", "HEAD"))
        # A regular note turned into a link.
        git(self.a, "rm", "-q", "--cached", "shared.md")
        self.add_entry("120000", "shared.md", "../../home/.ssh/id_ed25519")
        self.add_ignored({"notlar.md": "# yeni not\n"})
        self.push()
        self.assert_refused([INBOX + "/ozet.md", ".skill-backups", "vendor", "shared.md"],
                            absent=(INBOX + "/ozet.md", "notlar.md"))
        self.assertEqual((self.b / "shared.md").read_text(encoding="utf-8"), "# Shared\n")

    def test_files_that_a_program_started_in_the_vault_picks_up_are_refused(self):
        # Python imports a root package, a sourceless .pyc or an extension module just like a root .py,
        # and a cached .pyc next to any script runs instead of that script.
        files = ("json.py", "Secrets.PY", "yt-dlp.conf", ".npmrc", "package.json", "node_modules/defuddle/index.js",
                 "json/__init__.py", "Csv/__INIT__.pyc", "jsonx.pyc", "jsony.pyo", "jsonw.pyw",
                 "_speedups.cpython-311-darwin.so", "_speedups.cp311-win_amd64.pyd",
                 "__pycache__/tool." + sys.implementation.cache_tag + ".pyc",
                 "projeler/kod/__pycache__/README.md", "projeler/kod/eski.pyc", "projeler/kod/eski.PYO")
        self.publish(dict.fromkeys(files, "x = 1\n"))
        payload = self.assert_refused(files, absent={name.split("/")[0] for name in files})
        self.assertEqual({item["reason"] for item in payload["unsafe_paths"]}, {"launch_file"}, payload)

    def test_local_only_yakala_and_ignored_machine_files_are_refused(self):
        files = {INBOX + "/.ham/kart.md": "uzaktan gelen\n", INBOX + "/dosyalar/kart/ek.pdf": "pdf\n",
                 ".claude/settings.local.json": '{"hooks": {}}\n', ".claude/scripts/json.py": "x = 1\n"}
        self.add_ignored(files)
        # Another letter case lands in the same folder on a case-insensitive disk.
        self.add_entry("100644", INBOX + "/.HAM/baska.md", "harf farki\n")
        self.push()
        self.assert_refused([*files, INBOX + "/.HAM/baska.md"])

    def test_change_to_a_file_this_machine_stopped_tracking_is_refused(self):
        rel = ".claude/scripts/motor.py"
        self.add_ignored({rel: "v1\n"})
        self.push()
        git(self.b, "pull", "-q", "--rebase")
        # B keeps its own copy from now on (the documented way to separate install files).
        git(self.b, "rm", "-q", "--cached", rel)
        git(self.b, "commit", "-q", "-m", "stop tracking the install file")
        (self.b / rel).write_text("yerel kurulum\n", encoding="utf-8")
        self.add_ignored({rel: "uzaktan gelen\n"})
        self.push()
        self.assert_refused([rel])
        self.assertEqual((self.b / rel).read_text(encoding="utf-8"), "yerel kurulum\n")

    def test_a_name_that_differs_only_in_letter_case_is_refused(self):
        # core.ignorecase is what Git sets on the default Windows and macOS disks.
        git(self.b, "config", "core.ignorecase", "true")
        commit(self.b, {"rapor.md": "B\n"})
        self.publish({"Rapor.md": "A\n"})
        payload = self.assert_refused(["Rapor.md"])
        self.assertEqual(payload["unsafe_paths"], [{"path": "Rapor.md", "reason": "case_clash"}])
        self.assertTrue(any("do not delete the note" in step for step in payload["recovery_steps"]))
        self.assertEqual((self.b / "rapor.md").read_text(encoding="utf-8"), "B\n")
        # Renaming here is not enough: the rebase replays the commit that still has the old name.
        git(self.b, "mv", "rapor.md", "rapor-b.md")
        commit(self.b)
        self.assert_refused(["Rapor.md"])
        git(self.a, "mv", "-f", "Rapor.md", "rapor-a.md")
        self.push()
        self.assert_synced()
        self.assertEqual((self.b / "rapor-a.md").read_text(encoding="utf-8"), "A\n")
        self.assertEqual((self.b / "rapor-b.md").read_text(encoding="utf-8"), "B\n")

    def test_a_rename_that_only_changes_letter_case_still_syncs(self):
        git(self.b, "config", "core.ignorecase", "true")
        git(self.a, "rm", "-q", "--cached", "shared.md")
        self.add_entry("100644", "Shared.md", "# Shared\n")
        self.push()
        self.assert_synced()

    def test_unrelated_history_counts_the_whole_upstream_as_incoming(self):
        git(self.b, "checkout", "-q", "--orphan", "own")
        git(self.b, "rm", "-rq", "--cached", ".")
        for name in ("shared.md", "tool.py", "old.py"):
            (self.b / name).unlink()
        commit(self.b, {".gitignore": ".claude/settings.local.json\n" + INBOX + "/.ham/\n"})
        git(self.b, "branch", "-q", "-D", "main")
        git(self.b, "branch", "-q", "-m", "main")
        git(self.b, "branch", "-q", "--set-upstream-to=origin/main")
        with self.assertRaisesRegex(AssertionError, "git merge-base"):
            git(self.b, "merge-base", "HEAD", "@{u}")
        payload = self.assert_refused(["tool.py", "old.py"])
        self.assertEqual(payload["behind_before"], 1)

    def test_ordinary_changes_still_sync(self):
        (self.a / "old.py").unlink()
        # A package below the root, and root names that only look like Python files, are ordinary.
        files = {"shared.md": "# Shared\nfrom A\n", "tool.py": "print('changed on A')\n",
                 "projeler/kod/araclar.py": "x = 1\n", "projeler/kod/__init__.py": "",
                 "pycache-notlari.md": "# __pycache__ ve .pyc\n", "notlar/dosyalar/liste.md": "# Dosyalar\n",
                 "notlar/package.json.md": "# not\n"}
        self.publish(files)
        # A local commit on B that adds its own root script is B's change, not an incoming one.
        commit(self.b, {"yerel.py": "x = 2\n"})
        self.assert_synced()
        for name, text in {**files, "yerel.py": "x = 2\n"}.items():
            self.assertEqual((self.b / name).read_text(encoding="utf-8"), text, name)
        self.assertFalse((self.b / "old.py").exists())


if __name__ == "__main__":
    unittest.main()
