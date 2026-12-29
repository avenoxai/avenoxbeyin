"""Discover isolated, synthetic tests without importing skill or lab modules into V3."""
import io
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT/"extras/ruya"
# Only a hang guard. The research suite takes 5 s on a desktop Mac and minutes on a Windows runner: this
# module passed there in 222 s on Python 3.11 (job 155848931129) and then hit the former 180 s
# limit of one suite (job 156856868104), while 3.13 passed the same commit in 132 s.
SUITE_TIMEOUT = 600
# The Rüya package of each Beyin version since 3.31.0, as upgrade.pack_digest(). The commit that raises VERSION adds
# its line. Never remove one: the test below keeps every line here known to the installer.
PACKAGES = {
    "3.31.0": "4d116ed520e8bedbae18c9d8e45fdd19bcb69d41f5b3767097ced0ccd90cc442",
    "3.32.0": "3472d830c8922de05d0efafc92f783398d6de2208d0c21a3b6db55b3538bc0a8",
    "3.33.0": "3370ea5edf347b082cbd87dd3454db5be827493f5edc4a26e32d993bc35a7edd",
    "3.34.0": "dae4b4ef0ad689b8164849bd674dc5739bad48e0163c5a2ceadb7299d83aa868",
    "3.35.0": "bde45dacd23ef549e14edf051a360a35cb77e46831dae44d2db7f8d799f15ffb",
    "3.36.0": "09462530853522b2df5093aa96064fdcd1c5adfda1dde1818731b22688f268fa",
    "3.37.0": "4be1b36e41bf35c5059d91107efa6daacea9bffdfe2dd718804405c21d943383",
    "3.38.0": "4be1b36e41bf35c5059d91107efa6daacea9bffdfe2dd718804405c21d943383",
    "3.39.0": "ca37bc8d8aba8ba236254cbbba06f49b751bef755145d51e0257572d27f3f0e0",
    "3.40.0": "15315e52e59540e0e54c02976a66550a247f05ca94724ae44e88b62a220d79db",
    "3.40.1": "15315e52e59540e0e54c02976a66550a247f05ca94724ae44e88b62a220d79db",
    "3.41.0": "e943d6cf6ea0345d4d247139357eb67e7c0d1dd86c84f155133ddebebfca715b",
    "3.41.1": "e943d6cf6ea0345d4d247139357eb67e7c0d1dd86c84f155133ddebebfca715b",
    "3.41.2": "329b53f82182f3860e6e37a572b4b2511618e804925184290d74da34c14496e7",
    "3.42.0": "258529f02a60673ab078c261bea07e0d383e334e46f5a096982cf27a5a7b59d5",
    "3.42.1": "258529f02a60673ab078c261bea07e0d383e334e46f5a096982cf27a5a7b59d5",
    "3.42.2": "258529f02a60673ab078c261bea07e0d383e334e46f5a096982cf27a5a7b59d5",
    "3.42.3": "258529f02a60673ab078c261bea07e0d383e334e46f5a096982cf27a5a7b59d5",
    "3.42.4": "fc3c9429762b868028cfa01d3836d2e88967d1ec70e90d84b4e856e191087f84",
    "3.43.0": "fc3c9429762b868028cfa01d3836d2e88967d1ec70e90d84b4e856e191087f84",
    "3.43.1": "fc3c9429762b868028cfa01d3836d2e88967d1ec70e90d84b4e856e191087f84",
    "3.43.2": "b8e8ef5a33c1b98678c50059b86808709f45b16d2d468306e44960a36f1097f3",
    "3.43.3": "e1695f7ab59dcab81b25af52d329a0031f4557dd0e528441c86e7d70bbf0aa2f",
    "3.43.4": "af218e5a5cfbdebb75d78a5459192c9a53528b76684e0cf05e91857192744e69",
    "3.44.0": "02476a698913c7b9693d22903dbaeba839df7a67c4b86a953489a72b55d1dca3",
    "3.44.1": "c314c45c67eb1751ee8397b86d112d6b4259fd3e69f2e5e4bf4ea65ddbe46256",
    "3.44.2": "c314c45c67eb1751ee8397b86d112d6b4259fd3e69f2e5e4bf4ea65ddbe46256",
    "3.45.0": "213d332af19ae1b28f81280ac4b0d2dc0d02a082c60749d58ab5b311759e7709",
    "3.45.1": "213d332af19ae1b28f81280ac4b0d2dc0d02a082c60749d58ab5b311759e7709",
    "3.45.2": "2f18c037c03bb77e47e65667db61b25e60254149cf984c7e3a3fa329b32c3efb",
}


def copy_package(target):
    return shutil.copytree(PACKAGE, target, ignore=shutil.ignore_patterns("__pycache__"))


def names(folder):
    return sorted(str(p) for p in folder.rglob("*"))


class RuyaPackage(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.new_vault("kasa")
        self.target = self.vault/".agents/skills/ruya"
        self.load(PACKAGE/"upgrade.py")

    def load(self, script):
        """A fresh installer: the tests change its lists of known packages."""
        self.lab = runpy.run_path(str(script))
        self.apply, self.files = self.lab["apply"], self.lab["files"]

    def new_vault(self, name):
        vault = self.base/name
        vault.mkdir(parents=True)
        (vault/"beyin.py").touch()
        return vault

    def skill(self, folder, text, name="SKILL.md"):
        """A package of one file."""
        folder.mkdir(parents=True)
        (folder/name).write_bytes(text.encode("utf8"))
        return folder

    def know(self, folder, name="BASE"):
        self.lab[name].clear()
        self.lab[name].update(self.files(folder))

    def refused(self, reason, vault=None, **kwargs):
        with self.assertRaisesRegex(ValueError, reason):
            self.apply(vault or self.vault, **kwargs)

    def python(self, script, *args, drop=(), **env):
        env = inherited_env(**env)
        for name in drop:
            env.pop(name, None)
        command = [sys.executable, "-I", "-X", "utf8", *([] if drop else ["-B"]), str(script), *map(str, args)]
        return subprocess.run(command, env=env, cwd=self.base, capture_output=True, text=True, encoding="utf8",
                              timeout=120)

    def suite(self, path):
        env = inherited_env(BEYIN_ENGINE_ROOT=str(ROOT/"template/.claude/scripts"),
                            RUYA_CONFIG=str(self.base/"absent.json"))
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT/"tests"/"ruya_discover.py"), "discover",
             "-s", str(ROOT/"extras"/path), "-p", "test_*.py"],
            env=env, cwd=self.base, capture_output=True, text=True, encoding="utf8", timeout=SUITE_TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stderr, r"Ran [1-9]\d* tests")

    def test_upgrade_accepts_windows_newlines_but_not_changed_escape_sequences(self):
        folder = self.skill(self.base/"ornek", 'line = "\\r\\n"\n', "example.py")
        original = self.files(folder)
        (folder/"example.py").write_bytes(b'line = "\\r\\n"\r\n')
        self.assertEqual(self.files(folder), original)
        (folder/"example.py").write_bytes(b'line = "\\n"\n')
        self.assertNotEqual(self.files(folder), original)

    def test_rollback_refuses_ambiguous_original_bytes_whichever_backup_sorts_first(self):
        # "g" sorts after every UUID hex name, so the real backup is the first candidate there.
        for tag, text in (("0000", "sample"), ("g", "Arşiv")):
            with self.subTest(tag=tag):
                vault = self.new_vault(tag)
                target = self.skill(vault/".agents/skills/ruya", text + "\r\n", "README.md")
                self.know(target)
                self.apply(vault, write=True)
                self.skill(vault/f".agents/.ruya-backup-{tag}", text + "\n", "README.md")
                before = self.files(target, normalize=False)
                for write in (False, True):
                    self.refused("ambiguous", vault, write=write, rollback=True)
                self.assertEqual(self.files(target, normalize=False), before)

    def test_imported_entry_point_writes_no_bytecode_into_the_skill(self):
        # An imported skill lives inside the vault; a later upgrade also refuses a folder in it.
        copy_package(self.target)
        home = self.base/"home"
        home.mkdir()
        result = self.python(self.target/"ruya.py", "projects", "--enable", drop=["PYTHONDONTWRITEBYTECODE"],
                             HOME=str(home), USERPROFILE=str(home))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.target.rglob("__pycache__")), [])

    def test_the_installer_leaves_its_source_folder_as_it_was(self):
        # Without -B too: the source folder is what skill-import copies and the upgrade compares.
        source = copy_package(self.base/"kaynak/ruya")
        (self.vault/"beyin.py").write_text("import sys; print(sys.argv[1:])\n", encoding="utf8")
        (self.vault/".beyin-runtime.json").write_text("{}", encoding="utf8")
        before = names(source)
        result = self.python(source/"kur.py", "install", "--vault", self.vault,
                             drop=["PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--plan", result.stdout)
        self.assertEqual(names(source), before)

    def test_upgrade_follows_client_links_to_the_shared_copy(self):
        # Outside Windows skill-import links .claude and .kiro to the .agents copy by default.
        shared = self.skill(self.target, "Örnek Müşteri Arşivi\n")
        links = [self.vault/s/"skills/ruya" for s in (".claude", ".kiro")]
        try:
            for link in links:
                link.parent.mkdir(parents=True)
                link.symlink_to(os.path.relpath(shared, link.parent), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not available")
        self.know(shared)
        self.assertEqual(self.apply(self.vault), [str(shared)])
        self.apply(self.vault, write=True)
        for link in links:
            self.assertTrue(link.is_symlink())
            self.assertEqual(self.files(link.resolve()), self.files(self.lab["SOURCE"]))
        self.apply(self.vault, write=True, rollback=True)
        self.assertEqual([self.files(link.resolve()) for link in links], [self.lab["BASE"]] * 2)
        # A link to any other folder is not one of these mirrors.
        other = shutil.copytree(shared, self.vault/"Arşiv")
        links[1].unlink()
        links[1].symlink_to(other, target_is_directory=True)
        for rollback in (False, True):
            self.refused("unexpected installation", rollback=rollback)

    def test_roundtrip(self):
        self.skill(self.target, "fictional")
        with self.assertRaises(ValueError):
            self.apply(self.vault, write=True)
        self.know(self.target)
        self.assertEqual(len(self.apply(self.vault)), 1)
        for _ in range(2):
            self.apply(self.vault, write=True)
            self.assertEqual(self.files(self.target), self.files(self.lab["SOURCE"]))
            self.apply(self.vault, write=True, rollback=True)
            self.assertEqual(self.files(self.target), self.lab["BASE"])

    def test_a_killed_upgrade_or_rollback_finishes_on_the_next_run(self):
        # A client copy takes two renames. The child process dies between the two of the first copy,
        # after the finished first copy, and between the two of the last copy.
        script = self.base/"dying.py"
        script.write_text("""
import os, runpy, sys
from pathlib import Path
lab = runpy.run_path(sys.argv[1])
vault, package = Path(sys.argv[2]), Path(sys.argv[3])
lab["apply"].__globals__["SOURCE"] = package
lab["BASE"].clear()
lab["BASE"].update(lab["files"](vault/"original"))
left, rename = int(sys.argv[4]), Path.rename
def dying(self, target):
    global left
    if not left:
        os._exit(9)
    left -= 1
    return rename(self, target)
Path.rename = dying
lab["apply"](vault, write=True, rollback=sys.argv[5] == "rollback")
""", encoding="utf8")
        package = self.skill(self.base/"paket", "Yeni sürüm\n")
        for renames in (1, 2, 5):
            for start in ("upgrade", "rollback"):
                for finish in ("upgrade", "rollback"):
                    with self.subTest(renames=renames, start=start, finish=finish):
                        vault, rollback = self.new_vault(f"{renames}-{start}-{finish}"), finish == "rollback"
                        targets = [vault/s/"skills/ruya" for s in (".agents", ".claude", ".kiro")]
                        for folder in (vault/"original", *targets):
                            self.skill(folder, "Müşteri Arşivi\n")
                        self.know(vault/"original")
                        with patch.dict(self.apply.__globals__, SOURCE=package):
                            if start == "rollback":
                                self.apply(vault, write=True)
                            died = self.python(script, PACKAGE/"upgrade.py", vault, package, renames, start)
                            self.assertEqual(died.returncode, 9, died.stderr)
                            before = names(vault)
                            self.assertTrue(self.apply(vault, rollback=rollback))
                            self.assertEqual(names(vault), before)
                            self.apply(vault, write=True, rollback=rollback)
                        expected = self.files(vault/"original" if rollback else package)
                        self.assertEqual([self.files(target) for target in targets], [expected] * 3)
                        if renames != 2:  # There the original never moved: an unused stage beside it is inert.
                            self.assertEqual(list(vault.glob(".*/.ruya-stage-*")), [])

    def test_an_unknown_copy_beside_a_finished_one_stays_manual(self):
        copy_package(self.target)
        other = self.skill(self.vault/".claude/skills/ruya", "Kişisel sürüm\n")
        for rollback in (False, True):
            self.refused("unexpected installation", write=True, rollback=rollback)
        # Two different originals are two different histories, even when both are known.
        self.know(other)
        self.know(self.skill(self.vault/".kiro/skills/ruya", "Eski sürüm\n"), "PREVIOUS")
        self.refused("unexpected installation", write=True)

    def test_rollback_restores_the_release_each_backup_came_from(self):
        apply, files, vault, shared = self.apply, self.files, self.vault, self.target
        package = self.skill(self.base/"paket", "Yeni\n")
        self.skill(package/"auto", "pass\n", "runner.py")
        self.skill(shared, "0.5.7\n")
        claude = self.skill(vault/".claude/skills/ruya", "0.5.7\n")
        self.know(shared, "PREVIOUS")
        previous = dict(self.lab["PREVIOUS"])
        self.enterContext(patch.dict(apply.__globals__, SOURCE=package))
        _, second = map(Path, apply(vault, write=True))
        for empty in (vault, self.new_vault("bos")):  # Already current, and no Rüya at all.
            self.refused("unexpected installation", empty, write=True)
        self.assertEqual(files(claude), files(package))
        self.assertEqual(sorted(files(claude)), ["SKILL.md", "auto/runner.py"])
        # Only the two code folders belong to the package.
        extra = claude/"notlar"
        extra.mkdir()
        self.refused("unexpected directory", rollback=True)
        extra.rmdir()
        # Clients that came from different releases have no common version to return to.
        (second/"SKILL.md").write_text("Dört dosya\n", encoding="utf8")
        self.know(second)
        self.refused("different client backups", write=True, rollback=True)
        (second/"SKILL.md").write_text("0.5.7\n", encoding="utf8")
        apply(vault, write=True, rollback=True)
        self.assertEqual([files(shared), files(claude)], [previous] * 2)
        # One client left between two renames: a rollback only has to put the original back.
        shutil.rmtree(claude)
        shutil.copytree(package, vault/".agents/.ruya-stage-son")
        shared.rename(vault/".agents/.ruya-backup-son")
        self.assertEqual(apply(vault, rollback=True), [str(shared)])
        self.assertFalse(shared.exists())
        apply(vault, write=True, rollback=True)
        self.assertEqual(files(shared), previous)
        # Two unfinished originals, or a skills folder that leads elsewhere, are not guessed at.
        for tag in ("a", "b"):
            shutil.copytree(shared, vault/f".agents/.ruya-backup-{tag}")
            shutil.copytree(package, vault/f".agents/.ruya-stage-{tag}")
        shutil.rmtree(shared)
        self.refused("several interrupted", write=True)
        shutil.rmtree(vault/".agents/.ruya-stage-a")
        self.assertEqual(self.lab["interrupted"](shared), vault/".agents/.ruya-backup-b")
        shared.parent.rmdir()
        try:
            shared.parent.symlink_to(os.path.relpath(package, shared.parent.parent), target_is_directory=True)
        except OSError:
            return
        self.assertIsNone(self.lab["interrupted"](shared))

    def test_every_0_5_7_tree_on_main_is_known(self):
        # Four trees carried that version on 22 December. Only the last one was in a release.
        releases = self.lab["RELEASES"]
        self.assertEqual([pack["README.md"][:8] for pack in releases],
                         ["2b77d95d", "94d0f665", "43baa192", "43baa192", "43baa192"])
        for pack in releases[2:]:
            self.assertEqual(pack.keys(), self.lab["PREVIOUS"].keys())
        self.skill(self.target, "fixture")
        for index, pack in enumerate(releases):
            with patch.dict(pack, self.files(self.target), clear=True):
                self.assertEqual(self.apply(self.vault), [str(self.target)], index)

    def test_every_published_package_is_known_before_the_package_changes(self):
        # 3.32.0 changed one file and could not upgrade the 3.31.0 package any more. Needs no tags.
        version = (ROOT/"VERSION").read_text(encoding="utf-8-sig").strip()
        now = self.lab["pack_digest"](self.files(copy_package(self.base/"ruya")))
        self.assertIn(version, PACKAGES, f'New VERSION: add  "{version}": "{now}",  to PACKAGES in this file.')
        for release, digest in PACKAGES.items():
            self.assertTrue(digest == now or digest in self.lab["PUBLISHED"].values(), (
                f'The Rüya package differs from the one of {release}. If {release} is published, add  '
                f'"{release}": "{digest}",  to PUBLISHED in extras/ruya/upgrade.py, or nobody can upgrade it. '
                f'If it is not published yet, its line in PACKAGES becomes "{now}".'))

    def test_a_later_package_is_upgraded_only_while_nobody_edited_it(self):
        target, files = self.target, self.files
        copy_package(target)
        (target/"SKILL.md").write_bytes("Önceki sürüm\n".encode("utf8"))
        # Test files that the new package no longer has.
        dropped = [target/"test_eski.py", target/"research/test_eski.py", target/"auto/test_eski.py"]
        for file in dropped:
            file.write_text("pass\n", encoding="utf8")
        self.lab["PUBLISHED"]["test"] = self.lab["pack_digest"](files(target))
        script = target/"auto/runner.py"  # Windows checks files out with CRLF.
        script.write_bytes(script.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        kept = files(target, normalize=False)
        self.apply(self.vault, write=True)
        self.assertEqual(files(target), files(self.lab["SOURCE"]))
        self.assertFalse([file for file in dropped if file.exists()])
        script.write_bytes(script.read_bytes() + b"# Benim\n")
        for rollback, step in ((False, "kur.py install --apply"), (True, "elle yerine koyun")):
            edited = files(target, normalize=False)
            self.refused("unexpected installation: .agents/skills/ruya .*" + step, write=True, rollback=rollback)
            self.assertEqual(files(target, normalize=False), edited)
        script.write_bytes(script.read_bytes().removesuffix(b"# Benim\n"))
        self.apply(self.vault, write=True, rollback=True)
        self.assertEqual(files(target, normalize=False), kept)
        self.assertTrue(all(file.exists() for file in dropped))

    def test_real_released_packages_are_upgraded_and_come_back(self):
        # Only where the release tags are present. This also proves the digests recorded above.
        try:
            tags = set(subprocess.check_output(["git", "-C", str(ROOT), "tag", "-l", "v*"],
                                               text=True, encoding="utf-8", timeout=30).splitlines())
        except (OSError, subprocess.SubprocessError):
            self.skipTest("git is not available")
        files, seen = self.files, 0
        for release in ("3.28.2", "3.29.0", "3.30.0", *PACKAGES):
            if f"v{release}" not in tags:
                continue
            found = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", f"v{release}", "extras/ruya"],
                                   capture_output=True, timeout=120)
            if found.returncode:
                continue
            with self.subTest(release=release):
                vault = self.new_vault(release)
                with tarfile.open(fileobj=io.BytesIO(found.stdout)) as tar:
                    tar.extractall(vault, filter="data")
                target = vault/".agents/skills/ruya"
                target.parent.mkdir(parents=True)
                (vault/"extras/ruya").rename(target)
                kept, seen = files(target, normalize=False), seen + 1
                if release in PACKAGES:
                    self.assertEqual(self.lab["pack_digest"](files(target)), PACKAGES[release])
                if files(target) == files(self.lab["SOURCE"]):
                    continue
                self.apply(vault, write=True)
                self.assertEqual(files(target), files(self.lab["SOURCE"]))
                self.apply(vault, write=True, rollback=True)
                self.assertEqual(files(target, normalize=False), kept)
        if not seen:
            self.skipTest("release tags are not available")

    def edited_copy(self):
        """An installed package the user changed, beside a known backup. Its own installer is the one loaded."""
        copy_package(self.target)
        (self.target/"weekly.py").write_text("# Kişisel düzenleme\n", encoding="utf8")
        backup = self.skill(self.vault/".agents/.ruya-backup-a", "0.5.7\n")
        self.load(self.target/"upgrade.py")
        self.know(backup, "PREVIOUS")

    def assert_cannot_vouch(self, vault):
        for write in (False, True):
            self.refused("outside the vault", vault, write=write, rollback=True)
        self.assertEqual((self.target/"weekly.py").read_text(encoding="utf8"), "# Kişisel düzenleme\n")

    def test_the_installed_copy_cannot_vouch_for_itself(self):
        self.edited_copy()
        self.assert_cannot_vouch(self.vault)

    def test_the_installed_copy_is_recognised_under_another_spelling_of_the_vault(self):
        # macOS and Windows open one folder under many spellings, and a mount can give it a second path.
        self.edited_copy()
        (self.vault/".beyin-runtime.json").touch()
        inside, other = self.lab["inside"], self.base/"KASA"
        self.assertTrue(inside(self.target, self.vault))
        self.assertTrue(inside(self.vault/"yok/henuz", self.vault))
        self.assertFalse(inside(self.base/"kasa2", self.vault))
        self.assertFalse(inside(PACKAGE, self.vault))
        if not other.exists():
            self.skipTest("this disk tells the two spellings apart")
        self.assert_cannot_vouch(other)
        result = run_here(self.target/"kur.py", ["install", "--vault", other], self.base, inherited_env())
        self.assertIn("kasa dışındaki", result.stderr.decode("utf-8", "replace"))
        self.assert_cannot_vouch(other)

    def test_recovery_keeps_a_stage_the_user_touched(self):
        package = self.skill(self.base/"paket", "Yeni\n")
        edits = {"none": lambda stage: None,
                 "edited": lambda stage: (stage/"SKILL.md").write_text("Yeni\nEk not\n", encoding="utf8"),
                 "added": lambda stage: (stage/"notum.md").write_text("Müşteri\n", encoding="utf8"),
                 "folder": lambda stage: (stage/"notlar").mkdir()}
        for name, edit in edits.items():
            with self.subTest(stage=name):
                vault = self.new_vault(name)
                target = vault/".agents/skills/ruya"
                target.parent.mkdir(parents=True)
                self.know(self.skill(vault/".agents/.ruya-backup-a", "Eski\n"))
                stage = shutil.copytree(package, vault/".agents/.ruya-stage-a")
                edit(stage)
                before = names(stage)
                with patch.dict(self.apply.__globals__, SOURCE=package):
                    self.apply(vault, write=True)
                self.assertEqual(self.files(target), self.files(package))
                self.assertEqual(stage.exists(), name != "none")
                if name != "none":
                    self.assertEqual(names(stage), before)

    def test_research(self):
        self.suite("ruya/research")

    def test_reviews(self):
        self.suite("ruya")

    def test_automation(self):
        self.suite("ruya/auto")


if __name__ == "__main__":
    unittest.main()
