"""Discover isolated, synthetic tests without importing skill or lab modules into V3."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
# Only a hang guard. The research suite takes 5 s on a desktop Mac and minutes on a Windows runner: this
# module passed there in 222 s on Python 3.11 (job 155848931129) and then hit the former 180 s
# limit of one suite (job 156856868104), while 3.13 passed the same commit in 132 s.
SUITE_TIMEOUT = 600


class RuyaLab(unittest.TestCase):
    def suite(self, path):
        with tempfile.TemporaryDirectory() as tmp:
            env = inherited_env(BEYIN_ENGINE_ROOT=str(ROOT/"template/.claude/scripts"),
                                RUYA_CONFIG=str(Path(tmp)/"absent.json"))
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT/"tests"/"ruya_lab_discover.py"), "discover",
                 "-s", str(ROOT/"extras"/path), "-p", "test_*.py"],
                env=env, cwd=tmp, capture_output=True, text=True, encoding="utf8", timeout=SUITE_TIMEOUT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stderr, r"Ran [1-9]\d* tests")

    def test_upgrade_accepts_windows_newlines_but_not_changed_escape_sequences(self):
        import runpy
        files = runpy.run_path(str(ROOT/"extras/ruya-lab/upgrade.py"))["files"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            script = folder/"example.py"
            script.write_bytes(b'line = "\\r\\n"\n')
            original = files(folder)
            script.write_bytes(b'line = "\\r\\n"\r\n')
            self.assertEqual(files(folder), original)
            script.write_bytes(b'line = "\\n"\n')
            self.assertNotEqual(files(folder), original)

    def test_imported_guide_does_not_require_the_adjacent_lab_directory(self):
        guide = (ROOT/"extras/ruya/README.md").read_text(encoding="utf8")
        self.assertNotIn("](../ruya-lab/", guide)
        self.assertRegex(guide, r"https://github\.com/avenoxai/avenoxbeyin/blob/[0-9a-f]{40}/extras/ruya-lab/README\.md")

    def test_rollback_refuses_ambiguous_original_bytes(self):
        import runpy
        lab = runpy.run_path(str(ROOT/"extras/ruya-lab/upgrade.py"))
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
        lab = runpy.run_path(str(ROOT/"extras/ruya-lab/upgrade.py"))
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
            self.assertEqual(sorted(p.name for p in skill.iterdir() if p.is_dir()), [])

    def test_upgrade_follows_client_links_to_the_shared_copy(self):
        # Outside Windows skill-import links .claude and .kiro to the .agents copy by default.
        import os
        import runpy
        import shutil
        lab = runpy.run_path(str(ROOT/"extras/ruya-lab/upgrade.py"))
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
        lab = runpy.run_path(str(ROOT/"extras/ruya-lab/upgrade.py"))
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

    def test_research(self):
        self.suite("ruya-lab/research")

    def test_reviews(self):
        self.suite("ruya")

    def test_automation(self):
        self.suite("ruya-lab/auto")


if __name__ == "__main__":
    unittest.main()
