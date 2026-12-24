"""Only redundant, known Rüya copies in a synthetic vault may be removed."""
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name).resolve()/"vault"
        self.vault.mkdir()
        (self.vault/"beyin.py").touch()
        self.client = self.vault/".agents"
        self.target = self.client/"skills/ruya"
        self.target.mkdir(parents=True)
        (self.target/"SKILL.md").write_bytes(b"installed\n")
        lab = runpy.run_path(str(Path(__file__).resolve().parents[1]/"extras/ruya/upgrade.py"))
        self.backup = self.client/(".ruya-backup-" + "a"*32)
        self.backup.mkdir()
        (self.backup/"SKILL.md").write_bytes(b"previous\n")
        lab["BASE"].clear()
        lab["BASE"].update(lab["files"](self.backup))
        lab["files"].__globals__["SOURCE"] = self.vault.parent/"source"
        source = lab["files"].__globals__["SOURCE"]
        shutil.copytree(self.target, source)
        self.cleanup = lab["cleanup"]
        self.stage = self.client/(".ruya-stage-" + "b"*32)
        shutil.copytree(self.target, self.stage)

    def test_explicit_stage_only_after_apply(self):
        self.cleanup(self.vault, self.stage)
        self.assertTrue(self.stage.is_dir())
        self.cleanup(self.vault, self.stage, write=True)
        self.assertFalse(self.stage.exists())
        self.assertTrue(self.target.exists() and self.backup.exists())

    def test_original_bytes_must_survive(self):
        duplicate = self.client/(".ruya-backup-" + "c"*32)
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.backup, write=True)
        shutil.copytree(self.backup, duplicate)
        (duplicate/"SKILL.md").write_bytes(b"previous\r\n")
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.backup, write=True)
        (duplicate/"SKILL.md").write_bytes(b"previous\n")
        self.cleanup(self.vault, self.backup, write=True)
        self.assertFalse(self.backup.exists())
        self.assertTrue(duplicate.exists())

    def test_interrupted_install_and_edits_are_preserved(self):
        held = self.client/(".ruya-backup-" + "b"*32)
        self.target.rename(held)
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.stage, write=True)
        held.rename(self.target)
        (self.stage/"SKILL.md").write_bytes(b"custom\n")
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.stage, write=True)
        self.assertEqual((self.stage/"SKILL.md").read_bytes(), b"custom\n")

    def test_custom_paths_hardlinks_and_concurrent_operations_stop_cleanup(self):
        import os
        wrong = self.client/".ruya-stage-user"
        shutil.copytree(self.target, wrong)
        for path in (wrong, self.target):
            with self.assertRaises(ValueError):
                self.cleanup(self.vault, path, write=True)
            self.assertTrue(path.exists())
        lock = self.cleanup.__globals__["upgrade_lock"]
        with lock(self.vault, True):
            with self.assertRaisesRegex(ValueError, "running"):
                self.cleanup(self.vault, self.stage, write=True)
        original = self.vault/"original"
        os.link(self.stage/"SKILL.md", original)
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.stage, write=True)
        self.assertTrue(self.stage.exists())
        self.assertEqual(original.read_bytes(), b"installed\n")

    def test_cleanup_keeps_rollback_working(self):
        duplicate = self.client/(".ruya-backup-" + "e"*32)
        shutil.copytree(self.backup, duplicate)
        self.cleanup(self.vault, duplicate, write=True)
        self.cleanup.__globals__["apply"](self.vault, rollback=True, write=True)
        self.assertEqual((self.target/"SKILL.md").read_bytes(), b"previous\n")

    def test_unrelated_lock_content_survives(self):
        lock = self.vault/".ruya-upgrade.lock"
        lock.write_bytes(b"user text")
        with self.assertRaises(ValueError):
            self.cleanup(self.vault, self.stage, write=True)
        self.assertEqual(lock.read_bytes(), b"user text")
        self.assertTrue(self.stage.is_dir())


if __name__ == "__main__":
    unittest.main()
