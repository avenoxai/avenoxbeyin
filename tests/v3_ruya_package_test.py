"""Discover isolated, synthetic tests without importing skill or lab modules into V3."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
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
}


class RuyaPackage(unittest.TestCase):
    def suite(self, path):
        with tempfile.TemporaryDirectory() as tmp:
            env = inherited_env(BEYIN_ENGINE_ROOT=str(ROOT/"template/.claude/scripts"),
                                RUYA_CONFIG=str(Path(tmp)/"absent.json"))
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT/"tests"/"ruya_discover.py"), "discover",
                 "-s", str(ROOT/"extras"/path), "-p", "test_*.py"],
                env=env, cwd=tmp, capture_output=True, text=True, encoding="utf8", timeout=SUITE_TIMEOUT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stderr, r"Ran [1-9]\d* tests")

    def test_upgrade_accepts_windows_newlines_but_not_changed_escape_sequences(self):
        import runpy
        files = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))["files"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            script = folder/"example.py"
            script.write_bytes(b'line = "\\r\\n"\n')
            original = files(folder)
            script.write_bytes(b'line = "\\r\\n"\r\n')
            self.assertEqual(files(folder), original)
            script.write_bytes(b'line = "\\n"\n')
            self.assertNotEqual(files(folder), original)

    def test_guide_ships_with_automation(self):
        package = ROOT / "extras/ruya"
        self.assertIn("](OTOMASYON.md)", (package/"README.md").read_text("utf8"))
        self.assertTrue((package/"OTOMASYON.md").is_file())

    def test_rollback_refuses_ambiguous_original_bytes(self):
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            target.mkdir(parents=True)
            (target/"README.md").write_bytes(b"sample\r\n")
            lab["BASE"].clear()
            lab["BASE"].update(lab["files"](target))
            lab["apply"](vault, write=True)
            stale = vault/".agents/.ruya-backup-0000"
            stale.mkdir()
            (stale/"README.md").write_bytes(b"sample\n")
            before = lab["files"](target)
            for write in (False, True):
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    lab["apply"](vault, write=write, rollback=True)
            self.assertEqual(lab["files"](target), before)

    def test_rollback_refuses_ambiguous_bytes_whichever_backup_sorts_first(self):
        # "g" sorts after every UUID hex name, so the real backup is the first candidate here.
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            target.mkdir(parents=True)
            (target/"README.md").write_bytes("Arşiv\r\n".encode("utf8"))
            lab["BASE"].clear()
            lab["BASE"].update(lab["files"](target))
            lab["apply"](vault, write=True)
            stale = vault/".agents/.ruya-backup-g"
            stale.mkdir()
            (stale/"README.md").write_bytes("Arşiv\n".encode("utf8"))
            before = lab["files"](target, normalize=False)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                lab["apply"](vault, write=True, rollback=True)
            self.assertEqual(lab["files"](target, normalize=False), before)

    def test_imported_entry_point_writes_no_bytecode_into_the_skill(self):
        # An imported skill lives inside the vault; a later upgrade also refuses a folder in it.
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            skill = base/"vault/.agents/skills/ruya"
            shutil.copytree(ROOT/"extras/ruya", skill, ignore=shutil.ignore_patterns("__pycache__"))
            (base/"home").mkdir()
            env = inherited_env(HOME=str(base/"home"), USERPROFILE=str(base/"home"))
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            result = subprocess.run([sys.executable, "-I", "-X", "utf8", str(skill/"ruya.py"), "projects", "--enable"],
                                    env=env, cwd=base, capture_output=True, text=True, encoding="utf8", timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(skill.rglob("__pycache__")), [])

    def test_the_installer_leaves_its_source_folder_as_it_was(self):
        # Without -B too: the source folder is what skill-import copies and the upgrade compares.
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            source, vault = base/"kaynak/ruya", base/"kasa"
            shutil.copytree(ROOT/"extras/ruya", source, ignore=shutil.ignore_patterns("__pycache__"))
            vault.mkdir()
            (vault/"beyin.py").write_text("import sys; print(sys.argv[1:])\n", encoding="utf8")
            (vault/".beyin-runtime.json").write_text("{}", encoding="utf8")
            env = inherited_env()
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            env.pop("PYTHONPYCACHEPREFIX", None)
            before = sorted(str(p) for p in source.rglob("*"))
            result = subprocess.run([sys.executable, "-I", "-X", "utf8", str(source/"kur.py"), "install", "--vault", str(vault)],
                                    env=env, cwd=base, capture_output=True, text=True, encoding="utf8", timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--plan", result.stdout)
            self.assertEqual(sorted(str(p) for p in source.rglob("*")), before)

    def test_upgrade_follows_client_links_to_the_shared_copy(self):
        # Outside Windows skill-import links .claude and .kiro to the .agents copy by default.
        import os
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            shared = vault/".agents/skills/ruya"
            shared.mkdir(parents=True)
            (shared/"SKILL.md").write_text("Örnek Müşteri Arşivi\n", encoding="utf8")
            links = [vault/s/"skills/ruya" for s in (".claude", ".kiro")]
            try:
                for link in links:
                    link.parent.mkdir(parents=True)
                    link.symlink_to(os.path.relpath(shared, link.parent), target_is_directory=True)
            except OSError:
                self.skipTest("symbolic links are not available")
            lab["BASE"].clear()
            lab["BASE"].update(lab["files"](shared))
            self.assertEqual(lab["apply"](vault), [str(shared)])
            lab["apply"](vault, write=True)
            for link in links:
                self.assertTrue(link.is_symlink())
                self.assertEqual(lab["files"](link.resolve()), lab["files"](lab["SOURCE"]))
            lab["apply"](vault, write=True, rollback=True)
            self.assertEqual([lab["files"](link.resolve()) for link in links], [lab["BASE"]] * 2)
            # A link to any other folder is not one of these mirrors.
            other = shutil.copytree(shared, vault/"Arşiv")
            links[1].unlink()
            links[1].symlink_to(other, target_is_directory=True)
            for rollback in (False, True):
                with self.assertRaisesRegex(ValueError, "unexpected installation"):
                    lab["apply"](vault, rollback=rollback)

    def test_roundtrip(self):
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        apply = lab["apply"]
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            target.mkdir(parents=True)
            (target/"SKILL.md").write_text("fictional", encoding="utf8")
            with self.assertRaises(ValueError):
                apply(vault,write=True)
            lab["BASE"].clear()
            lab["BASE"].update(lab["files"](target))
            self.assertEqual(len(apply(vault)),1)
            apply(vault,write=True)
            self.assertEqual(lab["files"](target),lab["files"](lab["SOURCE"]))
            apply(vault,write=True,rollback=True)
            self.assertEqual(lab["files"](target),lab["BASE"])
            apply(vault,write=True)
            apply(vault,write=True,rollback=True)
            self.assertEqual(lab["files"](target),lab["BASE"])

    def test_a_killed_upgrade_or_rollback_finishes_on_the_next_run(self):
        # A client copy takes two renames. The child process dies between the two of the first copy,
        # after the finished first copy, and between the two of the last copy.
        import runpy
        script = """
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
"""
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        apply, files = lab["apply"], lab["files"]
        for renames in (1, 2, 5):
            for start in ("upgrade", "rollback"):
                for finish in ("upgrade", "rollback"):
                    with self.subTest(renames=renames, start=start, finish=finish), \
                            tempfile.TemporaryDirectory() as tmp:
                        base = Path(tmp).resolve()
                        vault, package = base/"kasa", base/"paket"
                        targets = [vault/s/"skills/ruya" for s in (".agents", ".claude", ".kiro")]
                        for folder, text in [(package, "Yeni sürüm\n"), (vault/"original", "Müşteri Arşivi\n"),
                                             *((target, "Müşteri Arşivi\n") for target in targets)]:
                            folder.mkdir(parents=True)
                            (folder/"SKILL.md").write_text(text, encoding="utf8")
                        (vault/"beyin.py").touch()
                        lab["BASE"].clear()
                        lab["BASE"].update(files(vault/"original"))
                        with patch.dict(apply.__globals__, SOURCE=package):
                            if start == "rollback":
                                apply(vault, write=True)
                            died = subprocess.run(
                                [sys.executable, "-I", "-B", "-X", "utf8", "-c", script,
                                 str(ROOT/"extras/ruya/upgrade.py"), str(vault), str(package), str(renames), start],
                                env=inherited_env(), capture_output=True, text=True, encoding="utf8", timeout=120)
                            self.assertEqual(died.returncode, 9, died.stderr)
                            before = sorted(str(p) for p in vault.rglob("*"))
                            self.assertTrue(apply(vault, rollback=finish == "rollback"))
                            self.assertEqual(sorted(str(p) for p in vault.rglob("*")), before)
                            apply(vault, write=True, rollback=finish == "rollback")
                        expected = files(package if finish == "upgrade" else vault/"original")
                        self.assertEqual([files(target) for target in targets], [expected] * 3)
                        if renames != 2:  # There the original never moved: an unused stage beside it is inert.
                            self.assertEqual(list(vault.glob(".*/.ruya-stage-*")), [])

    def test_an_unknown_copy_beside_a_finished_one_stays_manual(self):
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            shutil.copytree(lab["SOURCE"], vault/".agents/skills/ruya",
                            ignore=shutil.ignore_patterns("__pycache__"))
            other = vault/".claude/skills/ruya"
            other.mkdir(parents=True)
            (other/"SKILL.md").write_text("Kişisel sürüm\n", encoding="utf8")
            for rollback in (False, True):
                with self.assertRaisesRegex(ValueError, "unexpected installation"):
                    lab["apply"](vault, write=True, rollback=rollback)
            # Two different originals are two different histories, even when both are known.
            kiro = vault/".kiro/skills/ruya"
            kiro.mkdir(parents=True)
            (kiro/"SKILL.md").write_text("Eski sürüm\n", encoding="utf8")
            for name, folder in (("BASE", other), ("PREVIOUS", kiro)):
                lab[name].clear()
                lab[name].update(lab["files"](folder))
            with self.assertRaisesRegex(ValueError, "unexpected installation"):
                lab["apply"](vault, write=True)

    def test_rollback_restores_the_release_each_backup_came_from(self):
        import os
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        apply, files = lab["apply"], lab["files"]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, package = base/"kasa", base/"paket"
            shared, claude = vault/".agents/skills/ruya", vault/".claude/skills/ruya"
            for folder, text in ((package, "Yeni\n"), (shared, "0.5.7\n"), (claude, "0.5.7\n")):
                folder.mkdir(parents=True)
                (folder/"SKILL.md").write_text(text, encoding="utf8")
            (package/"auto").mkdir()
            (package/"auto/runner.py").write_text("pass\n", encoding="utf8")
            (vault/"beyin.py").touch()
            lab["PREVIOUS"].clear()
            lab["PREVIOUS"].update(files(shared))
            with patch.dict(apply.__globals__, SOURCE=package):
                first, second = map(Path, apply(vault, write=True))
                (base/"bos").mkdir()
                for empty in (vault, base/"bos"):  # Already current, and no Rüya at all.
                    (empty/"beyin.py").touch()
                    with self.assertRaisesRegex(ValueError, "unexpected installation"):
                        apply(empty, write=True)
                self.assertEqual(files(claude), files(package))
                self.assertEqual(sorted(files(claude)), ["SKILL.md", "auto/runner.py"])
                # Only the two code folders belong to the package.
                extra = claude/"notlar"
                extra.mkdir()
                with self.assertRaisesRegex(ValueError, "unexpected directory"):
                    apply(vault, rollback=True)
                extra.rmdir()
                # Clients that came from different releases have no common version to return to.
                kept = files(second)
                (second/"SKILL.md").write_text("Dört dosya\n", encoding="utf8")
                lab["BASE"].clear()
                lab["BASE"].update(files(second))
                with self.assertRaisesRegex(ValueError, "different client backups"):
                    apply(vault, write=True, rollback=True)
                (second/"SKILL.md").write_text("0.5.7\n", encoding="utf8")
                self.assertEqual(files(second), kept)
                apply(vault, write=True, rollback=True)
                self.assertEqual([files(shared), files(claude)], [lab["PREVIOUS"]] * 2)
                # One client left between two renames: a rollback only has to put the original back.
                shutil.rmtree(claude)
                shutil.copytree(package, vault/".agents/.ruya-stage-son")
                shared.rename(vault/".agents/.ruya-backup-son")
                self.assertEqual(apply(vault, rollback=True), [str(shared)])
                self.assertFalse(shared.exists())
                apply(vault, write=True, rollback=True)
                self.assertEqual(files(shared), lab["PREVIOUS"])
                # Two unfinished originals, or a skills folder that leads elsewhere, are not guessed at.
                for tag in ("a", "b"):
                    shutil.copytree(shared, vault/f".agents/.ruya-backup-{tag}")
                    shutil.copytree(package, vault/f".agents/.ruya-stage-{tag}")
                shutil.rmtree(shared)
                with self.assertRaisesRegex(ValueError, "several interrupted"):
                    apply(vault, write=True)
                shutil.rmtree(vault/".agents/.ruya-stage-a")
                self.assertEqual(lab["interrupted"](shared), vault/".agents/.ruya-backup-b")
                shared.parent.rmdir()
                try:
                    shared.parent.symlink_to(os.path.relpath(package, shared.parent.parent), target_is_directory=True)
                except OSError:
                    return
                self.assertIsNone(lab["interrupted"](shared))

    def test_every_0_5_7_tree_on_main_is_known(self):
        # Four trees carried that version on 22 December. Only the last one was in a release.
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        readmes = [pack["README.md"][:8] for pack in lab["RELEASES"]]
        self.assertEqual(readmes, ["2b77d95d", "94d0f665", "43baa192", "43baa192", "43baa192"])
        for pack in lab["RELEASES"][2:]:
            self.assertEqual(pack.keys(), lab["PREVIOUS"].keys())
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            target.mkdir(parents=True)
            (target/"SKILL.md").write_text("fixture", encoding="utf8")
            for index in range(len(lab["RELEASES"])):
                pack = lab["RELEASES"][index]
                kept = dict(pack)
                pack.clear()
                pack.update(lab["files"](target))
                self.assertEqual(lab["apply"](vault), [str(target)], index)
                pack.clear()
                pack.update(kept)

    def package(self, lab, folder):
        import shutil
        shutil.copytree(ROOT/"extras/ruya", folder, ignore=shutil.ignore_patterns("__pycache__"))
        return lab["pack_digest"](lab["files"](folder))

    def test_every_published_package_is_known_before_the_package_changes(self):
        # 3.32.0 changed one file and could not upgrade the 3.31.0 package any more. Needs no tags.
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        version = (ROOT/"VERSION").read_text(encoding="utf-8-sig").strip()
        with tempfile.TemporaryDirectory() as tmp:
            now = self.package(lab, Path(tmp).resolve()/"ruya")
        self.assertIn(version, PACKAGES, f'New VERSION: add  "{version}": "{now}",  to PACKAGES in this file.')
        for release, digest in PACKAGES.items():
            self.assertTrue(digest == now or digest in lab["PUBLISHED"].values(), (
                f'The Rüya package differs from the one of {release}. If {release} is published, add  '
                f'"{release}": "{digest}",  to PUBLISHED in extras/ruya/upgrade.py, or nobody can upgrade it. '
                f'If it is not published yet, its line in PACKAGES becomes "{now}".'))

    def test_a_later_package_is_upgraded_only_while_nobody_edited_it(self):
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        apply, files = lab["apply"], lab["files"]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, old = base/"kasa", base/"eski"
            self.package(lab, old)
            (old/"SKILL.md").write_bytes("Önceki sürüm\n".encode("utf8"))
            lab["PUBLISHED"]["test"] = lab["pack_digest"](files(old))
            (vault/".agents/skills").mkdir(parents=True)
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            shutil.copytree(old, target)
            script = target/"auto/runner.py"  # Windows checks files out with CRLF.
            script.write_bytes(script.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            kept = files(target, normalize=False)
            apply(vault, write=True)
            self.assertEqual(files(target), files(lab["SOURCE"]))
            script.write_bytes(script.read_bytes() + b"# Benim\n")
            for rollback, step in ((False, "kur.py install --apply"), (True, "elle yerine koyun")):
                edited = files(target, normalize=False)
                with self.assertRaisesRegex(ValueError, "unexpected installation: .agents/skills/ruya .*" + step):
                    apply(vault, write=True, rollback=rollback)
                self.assertEqual(files(target, normalize=False), edited)
            script.write_bytes(script.read_bytes().removesuffix(b"# Benim\n"))
            apply(vault, write=True, rollback=True)
            self.assertEqual(files(target, normalize=False), kept)

    def test_real_released_packages_are_upgraded_and_come_back(self):
        # Only where the release tags are present. This also proves the digests recorded above.
        import io
        import runpy
        import tarfile
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        apply, files, seen = lab["apply"], lab["files"], 0
        for release in ("3.28.2", "3.29.0", "3.30.0", *PACKAGES):
            try:
                found = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", f"v{release}", "extras/ruya"],
                                       capture_output=True, timeout=120)
            except OSError:
                self.skipTest("git is not available")
            if found.returncode:
                continue
            with self.subTest(release=release), tempfile.TemporaryDirectory() as tmp:
                vault = Path(tmp).resolve()
                with tarfile.open(fileobj=io.BytesIO(found.stdout)) as tar:
                    tar.extractall(vault, filter="data")
                target = vault/".agents/skills/ruya"
                target.parent.mkdir(parents=True)
                (vault/"extras/ruya").rename(target)
                (vault/"beyin.py").touch()
                kept, seen = files(target, normalize=False), seen + 1
                if release in PACKAGES:
                    self.assertEqual(lab["pack_digest"](files(target)), PACKAGES[release])
                if files(target) == files(lab["SOURCE"]):
                    continue
                apply(vault, write=True)
                self.assertEqual(files(target), files(lab["SOURCE"]))
                apply(vault, write=True, rollback=True)
                self.assertEqual(files(target, normalize=False), kept)
        if not seen:
            self.skipTest("release tags are not available")

    def test_the_installed_copy_cannot_vouch_for_itself(self):
        import runpy
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve()
            (vault/"beyin.py").touch()
            target = vault/".agents/skills/ruya"
            shutil.copytree(ROOT/"extras/ruya", target, ignore=shutil.ignore_patterns("__pycache__"))
            (target/"weekly.py").write_text("# Kişisel düzenleme\n", encoding="utf8")
            backup = vault/".agents/.ruya-backup-a"
            backup.mkdir()
            (backup/"SKILL.md").write_text("0.5.7\n", encoding="utf8")
            lab = runpy.run_path(str(target/"upgrade.py"))
            lab["PREVIOUS"].clear()
            lab["PREVIOUS"].update(lab["files"](backup))
            for write in (False, True):
                with self.assertRaisesRegex(ValueError, "outside the vault"):
                    lab["apply"](vault, write=write, rollback=True)
            self.assertEqual((target/"weekly.py").read_text(encoding="utf8"), "# Kişisel düzenleme\n")

    def test_the_installed_copy_is_recognised_under_another_spelling_of_the_vault(self):
        # macOS and Windows open one folder under many spellings, and a mount can give it a second path.
        import runpy
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, other = base/"Kasa", base/"kasa"
            target = vault/".agents/skills/ruya"
            shutil.copytree(ROOT/"extras/ruya", target, ignore=shutil.ignore_patterns("__pycache__"))
            (vault/"beyin.py").touch()
            (vault/".beyin-runtime.json").touch()
            (target/"weekly.py").write_text("# Kişisel düzenleme\n", encoding="utf8")
            backup = vault/".agents/.ruya-backup-a"
            backup.mkdir()
            (backup/"SKILL.md").write_text("0.5.7\n", encoding="utf8")
            lab = runpy.run_path(str(target/"upgrade.py"))
            self.assertTrue(lab["inside"](target, vault))
            self.assertTrue(lab["inside"](vault/"yok/henuz", vault))
            self.assertFalse(lab["inside"](base/"Kasa2", vault))
            self.assertFalse(lab["inside"](ROOT/"extras/ruya", vault))
            if not other.exists():
                self.skipTest("this disk tells the two spellings apart")
            lab["PREVIOUS"].clear()
            lab["PREVIOUS"].update(lab["files"](backup))
            for write in (False, True):
                with self.assertRaisesRegex(ValueError, "outside the vault"):
                    lab["apply"](other, write=write, rollback=True)
            result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(target/"kur.py"), "install", "--vault", str(other)],
                                    env=inherited_env(), cwd=base, capture_output=True, text=True, encoding="utf8", timeout=120)
            self.assertIn("kasa dışındaki", result.stderr)
            self.assertEqual((target/"weekly.py").read_text(encoding="utf8"), "# Kişisel düzenleme\n")

    def test_recovery_keeps_a_stage_the_user_touched(self):
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya/upgrade.py"))
        edits = {"none": lambda stage: None,
                 "edited": lambda stage: (stage/"SKILL.md").write_text("Yeni\nEk not\n", encoding="utf8"),
                 "added": lambda stage: (stage/"notum.md").write_text("Müşteri\n", encoding="utf8"),
                 "folder": lambda stage: (stage/"notlar").mkdir()}
        for name, edit in edits.items():
            with self.subTest(stage=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                vault, package = base/"kasa", base/"paket"
                target = vault/".agents/skills/ruya"
                backup, stage = vault/".agents/.ruya-backup-a", vault/".agents/.ruya-stage-a"
                target.parent.mkdir(parents=True)
                (vault/"beyin.py").touch()
                for folder, text in ((package, "Yeni\n"), (backup, "Eski\n")):
                    folder.mkdir(parents=True)
                    (folder/"SKILL.md").write_text(text, encoding="utf8")
                shutil.copytree(package, stage)
                edit(stage)
                before = sorted(p.name for p in stage.iterdir())
                lab["BASE"].clear()
                lab["BASE"].update(lab["files"](backup))
                with patch.dict(lab["apply"].__globals__, SOURCE=package):
                    lab["apply"](vault, write=True)
                self.assertEqual(lab["files"](target), lab["files"](package))
                self.assertEqual(stage.exists(), name != "none")
                if name != "none":
                    self.assertEqual(sorted(p.name for p in stage.iterdir()), before)

    def test_research(self):
        self.suite("ruya/research")

    def test_reviews(self):
        self.suite("ruya")

    def test_automation(self):
        self.suite("ruya/auto")


if __name__ == "__main__":
    unittest.main()
