"""devices --sync-once looks at what the remote brings before it rebases onto it.

A shared remote can carry things a note edit never produces: links, submodules, files at the vault
root that Python, yt-dlp or npm pick up, the Yakala folders that stay on this machine, and paths this
machine keeps out of Git. The sync turn stops with `unsafe_incoming` before any of them reach the
work tree, and ordinary note changes still sync.

Synthetic vaults and a local bare remote only; no network, nothing outside the temporary folder.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_devices as devices
from v3_package_helpers import inherited_env

CLI = ROOT / "scripts/beyin_v3.py"
GIT = shutil.which("git")
INBOX = "\U0001F4E5 000-Inbox/Yakala"


def git_env():
    editor = '"' + sys.executable.replace("\\", "/") + '" -c pass'
    return inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_EDITOR=editor)


def git(folder, *args, stdin=None):
    done = subprocess.run([GIT, "-C", str(folder), "-c", "core.quotePath=false", *args], input=stdin,
                          capture_output=True, text=True, encoding="utf-8", env=git_env())
    if done.returncode != 0:
        raise AssertionError("git " + " ".join(args) + ": " + done.stderr)
    return done.stdout.strip()


@unittest.skipIf(GIT is None, "git is required")
class IncomingTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-devices-incoming-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        bare = self.tmp / "remote.git"
        git(self.tmp, "init", "--bare", "-q", "-b", "main", str(bare))
        seed = self.tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "main")
        (seed / ".gitignore").write_text(
            ".claude/settings.local.json\nbeyin.py\n.claude/scripts/\n"
            + INBOX + "/.ham/\n" + INBOX + "/dosyalar/\n", encoding="utf-8")
        (seed / "shared.md").write_text("# Shared\n", encoding="utf-8")
        (seed / "tool.py").write_text("print('tracked on purpose')\n", encoding="utf-8")
        (seed / "old.py").write_text("print('to be removed')\n", encoding="utf-8")
        self.commit(seed, "init")
        git(seed, "remote", "add", "origin", str(bare))
        git(seed, "push", "-q", "-u", "origin", "main")
        self.a = self.tmp / "machine-a" / "vault"
        self.b = self.tmp / "machine-b" / "vault"
        self.state_b = self.tmp / "machine-b" / "state"
        self.state_b.mkdir(parents=True)
        for vault in (self.a, self.b):
            git(self.tmp, "clone", "-q", str(bare), str(vault))
            git(vault, "config", "user.name", "Device")
            git(vault, "config", "user.email", "device@example.invalid")
        # Machine-local files on B that Git ignores and B never shares.
        (self.b / ".claude").mkdir()
        (self.b / ".claude/settings.local.json").write_text('{"local": true}\n', encoding="utf-8")
        (self.b / INBOX / ".ham").mkdir(parents=True)
        (self.b / INBOX / ".ham/kart.md").write_text("yerel ham metin\n", encoding="utf-8")
        devices.apply(self.b, self.state_b, {"level": "computers"})

    def commit(self, folder, message):
        git(folder, "add", "-A")
        git(folder, "-c", "user.name=Seed", "-c", "user.email=seed@example.invalid", "commit", "-q", "-m", message)

    def add_entry(self, mode, path, content):
        """Stage a link or submodule entry on machine A without touching its work tree."""
        if mode == "160000":
            sha = content
        else:
            sha = git(self.a, "hash-object", "-w", "--stdin", stdin=content)
        git(self.a, "update-index", "--add", "--cacheinfo", mode + "," + sha + "," + path)

    def push_from_a(self, message="remote change"):
        git(self.a, "commit", "-q", "-m", message)
        git(self.a, "push", "-q", "origin", "main")

    def sync_b(self):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                            GIT_CONFIG_NOSYSTEM="1", PYTHONIOENCODING="utf-8", BEYIN_V3_NO_SPAWN="1")
        done = subprocess.run([sys.executable, str(CLI), "--vault", str(self.b), "--state", str(self.state_b),
                               "devices", "--sync-once"], capture_output=True, encoding="utf-8", env=env,
                              timeout=600)
        try:
            payload = json.loads(done.stdout)
        except ValueError:
            self.fail("no JSON from devices --sync-once: " + done.stdout[-400:] + done.stderr[-400:])
        return done.returncode, payload

    def assert_refused(self, expected_paths):
        head = git(self.b, "rev-parse", "HEAD")
        code, payload = self.sync_b()
        self.assertEqual(payload.get("status"), "unsafe_incoming", payload)
        self.assertEqual(code, 2, payload)
        self.assertFalse(payload["rebased"])
        self.assertFalse(payload["pushed"])
        listed = {item["path"] for item in payload["unsafe_paths"]}
        self.assertTrue(set(expected_paths) <= listed, (sorted(expected_paths), sorted(listed)))
        self.assertTrue(all(item.get("reason") for item in payload["unsafe_paths"]), payload)
        self.assertTrue(payload["recovery_steps"])
        # Nothing reached the work tree, HEAD did not move, and the last-sync record says why.
        self.assertEqual(git(self.b, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.b, "status", "--porcelain"), "")
        last = json.loads((self.state_b / devices.LAST_SYNC_FILE).read_text(encoding="utf-8"))
        self.assertEqual(last["status"], "unsafe_incoming")
        self.assertEqual((self.b / ".claude/settings.local.json").read_text(encoding="utf-8"), '{"local": true}\n')
        self.assertEqual((self.b / INBOX / ".ham/kart.md").read_text(encoding="utf-8"), "yerel ham metin\n")
        return payload

    def test_incoming_link_and_submodule_are_refused(self):
        self.add_entry("120000", INBOX + "/ozet.md", "../../../../.zshrc")
        self.add_entry("120000", ".skill-backups", "/tmp")
        self.add_entry("160000", "vendor", git(self.a, "rev-parse", "HEAD"))
        (self.a / "notlar.md").write_text("# yeni not\n", encoding="utf-8")
        git(self.a, "add", "notlar.md")
        self.push_from_a()
        self.assert_refused([INBOX + "/ozet.md", ".skill-backups", "vendor"])
        self.assertFalse(os.path.lexists(self.b / INBOX / "ozet.md"))
        self.assertFalse((self.b / "notlar.md").exists())

    def test_regular_file_turned_into_a_link_is_refused(self):
        git(self.a, "rm", "-q", "--cached", "shared.md")
        self.add_entry("120000", "shared.md", "../../home/.ssh/id_ed25519")
        self.push_from_a()
        self.assert_refused(["shared.md"])
        self.assertEqual((self.b / "shared.md").read_text(encoding="utf-8"), "# Shared\n")

    def test_root_launch_files_are_refused(self):
        (self.a / "json.py").write_text("raise SystemExit('shadow')\n", encoding="utf-8")
        (self.a / "Secrets.PY").write_text("x = 1\n", encoding="utf-8")
        (self.a / "yt-dlp.conf").write_text("--exec true\n", encoding="utf-8")
        (self.a / ".npmrc").write_text("script-shell=/bin/true\n", encoding="utf-8")
        (self.a / "package.json").write_text("{}\n", encoding="utf-8")
        (self.a / "node_modules/defuddle").mkdir(parents=True)
        (self.a / "node_modules/defuddle/index.js").write_text("// x\n", encoding="utf-8")
        self.commit(self.a, "root files")
        git(self.a, "push", "-q", "origin", "main")
        self.assert_refused(["json.py", "Secrets.PY", "yt-dlp.conf", ".npmrc", "package.json",
                             "node_modules/defuddle/index.js"])
        for name in ("json.py", "yt-dlp.conf", ".npmrc", "package.json", "node_modules"):
            self.assertFalse(os.path.lexists(self.b / name), name)

    def test_other_python_module_forms_are_refused(self):
        # Python started in the vault imports a root package, a sourceless .pyc or an extension module
        # just like a root .py, and a cached .pyc next to any script runs instead of that script.
        files = ("json/__init__.py", "Csv/__INIT__.pyc", "jsonx.pyc", "jsony.pyo", "jsonw.pyw",
                 "_speedups.cpython-311-darwin.so", "_speedups.cp311-win_amd64.pyd",
                 "__pycache__/tool." + sys.implementation.cache_tag + ".pyc",
                 "projeler/kod/__pycache__/README.md", "projeler/kod/eski.pyc", "projeler/kod/eski.PYO")
        for rel in files:
            path = self.a / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x = 1\n")
        self.commit(self.a, "python module forms")
        git(self.a, "push", "-q", "origin", "main")
        payload = self.assert_refused(files)
        self.assertTrue(all(item["reason"] == "launch_file" for item in payload["unsafe_paths"]), payload)
        for name in ("json", "Csv", "jsonx.pyc", "__pycache__", "projeler"):
            self.assertFalse(os.path.lexists(self.b / name), name)

    def test_local_only_yakala_and_ignored_machine_files_are_refused(self):
        for rel, text in ((INBOX + "/.ham/kart.md", "uzaktan gelen\n"),
                          (INBOX + "/dosyalar/kart/ek.pdf", "pdf\n"),
                          (".claude/settings.local.json", '{"hooks": {}}\n'),
                          (".claude/scripts/json.py", "x = 1\n")):
            path = self.a / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            git(self.a, "add", "-f", rel)
        # Another letter case lands in the same folder on a case-insensitive disk.
        self.add_entry("100644", INBOX + "/.HAM/baska.md", "harf farki\n")
        self.push_from_a()
        self.assert_refused([INBOX + "/.ham/kart.md", INBOX + "/.HAM/baska.md", INBOX + "/dosyalar/kart/ek.pdf",
                             ".claude/settings.local.json", ".claude/scripts/json.py"])

    def test_change_to_a_file_this_machine_stopped_tracking_is_refused(self):
        rel = ".claude/scripts/motor.py"
        (self.a / ".claude/scripts").mkdir(parents=True)
        (self.a / rel).write_text("v1\n", encoding="utf-8")
        git(self.a, "add", "-f", rel)
        self.push_from_a("tracked install file")
        git(self.b, "pull", "-q", "--rebase")
        # B keeps its own copy from now on (the documented way to separate install files).
        git(self.b, "rm", "-q", "--cached", rel)
        git(self.b, "commit", "-q", "-m", "stop tracking the install file")
        (self.b / rel).write_text("yerel kurulum\n", encoding="utf-8")
        (self.a / rel).write_text("uzaktan gelen\n", encoding="utf-8")
        git(self.a, "add", "-f", rel)
        self.push_from_a("remote edit")
        self.assert_refused([rel])
        self.assertEqual((self.b / rel).read_text(encoding="utf-8"), "yerel kurulum\n")

    def test_a_name_that_differs_only_in_letter_case_is_refused(self):
        # core.ignorecase is what Git sets on the default Windows and macOS disks.
        git(self.b, "config", "core.ignorecase", "true")
        (self.b / "rapor.md").write_text("B\n", encoding="utf-8")
        self.commit(self.b, "note on B")
        (self.a / "Rapor.md").write_text("A\n", encoding="utf-8")
        git(self.a, "add", "Rapor.md")
        self.push_from_a()
        payload = self.assert_refused(["Rapor.md"])
        self.assertEqual(payload["unsafe_paths"], [{"path": "Rapor.md", "reason": "case_clash"}])
        self.assertTrue(any("do not delete the note" in step for step in payload["recovery_steps"]))
        self.assertEqual((self.b / "rapor.md").read_text(encoding="utf-8"), "B\n")
        # Renaming here is not enough: the rebase replays the commit that still has the old name.
        git(self.b, "mv", "rapor.md", "rapor-b.md")
        self.commit(self.b, "rename")
        self.assert_refused(["Rapor.md"])
        git(self.a, "mv", "-f", "Rapor.md", "rapor-a.md")
        self.push_from_a("rename on A")
        code, payload = self.sync_b()
        self.assertEqual((code, payload["status"]), (0, "synced"), payload)
        self.assertEqual((self.b / "rapor-a.md").read_text(encoding="utf-8"), "A\n")
        self.assertEqual((self.b / "rapor-b.md").read_text(encoding="utf-8"), "B\n")

    def test_a_rename_that_only_changes_letter_case_still_syncs(self):
        git(self.b, "config", "core.ignorecase", "true")
        git(self.a, "rm", "-q", "--cached", "shared.md")
        self.add_entry("100644", "Shared.md", "# Shared\n")
        self.push_from_a()
        code, payload = self.sync_b()
        self.assertEqual((code, payload["status"]), (0, "synced"), payload)

    def test_unrelated_history_counts_the_whole_upstream_as_incoming(self):
        git(self.b, "checkout", "-q", "--orphan", "own")
        git(self.b, "rm", "-rq", "--cached", ".")
        for name in ("shared.md", "tool.py", "old.py"):
            (self.b / name).unlink()
        (self.b / ".gitignore").write_text(".claude/settings.local.json\n" + INBOX + "/.ham/\n", encoding="utf-8")
        self.commit(self.b, "own history")
        git(self.b, "branch", "-q", "-D", "main")
        git(self.b, "branch", "-q", "-m", "main")
        git(self.b, "branch", "-q", "--set-upstream-to=origin/main")
        self.assertNotEqual(subprocess.run([GIT, "-C", str(self.b), "merge-base", "HEAD", "@{u}"], env=git_env(),
                                           capture_output=True).returncode, 0)
        payload = self.assert_refused(["tool.py", "old.py"])
        self.assertEqual(payload["behind_before"], 1)

    def test_ordinary_changes_still_sync(self):
        (self.a / "shared.md").write_text("# Shared\nfrom A\n", encoding="utf-8")
        (self.a / "tool.py").write_text("print('changed on A')\n", encoding="utf-8")
        (self.a / "old.py").unlink()
        (self.a / "projeler/kod").mkdir(parents=True)
        (self.a / "projeler/kod/araclar.py").write_text("x = 1\n", encoding="utf-8")
        # A package below the root, and root names that only look like Python files, are ordinary.
        (self.a / "projeler/kod/__init__.py").write_text("", encoding="utf-8")
        (self.a / "pycache-notlari.md").write_text("# __pycache__ ve .pyc\n", encoding="utf-8")
        (self.a / "notlar/dosyalar").mkdir(parents=True)
        (self.a / "notlar/dosyalar/liste.md").write_text("# Dosyalar\n", encoding="utf-8")
        (self.a / "notlar/package.json.md").write_text("# not\n", encoding="utf-8")
        self.commit(self.a, "ordinary edits")
        git(self.a, "push", "-q", "origin", "main")
        # A local commit on B that adds its own root script is B's change, not an incoming one.
        (self.b / "yerel.py").write_text("x = 2\n", encoding="utf-8")
        git(self.b, "add", "yerel.py")
        git(self.b, "commit", "-q", "-m", "local")
        code, payload = self.sync_b()
        self.assertEqual((code, payload.get("status"), payload.get("rebased")), (0, "synced", True), payload)
        self.assertEqual((self.b / "shared.md").read_text(encoding="utf-8"), "# Shared\nfrom A\n")
        self.assertEqual((self.b / "tool.py").read_text(encoding="utf-8"), "print('changed on A')\n")
        self.assertFalse((self.b / "old.py").exists())
        self.assertTrue((self.b / "notlar/dosyalar/liste.md").exists())
        self.assertTrue((self.b / "projeler/kod/__init__.py").exists())
        self.assertTrue((self.b / "pycache-notlari.md").exists())
        self.assertTrue((self.b / "yerel.py").exists())


if __name__ == "__main__":
    unittest.main()
