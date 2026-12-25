"""Crash-recovery and rollback-cleanliness tests for extras/ruya/upgrade.py."""
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
UPGRADE = ROOT / "extras/ruya/upgrade.py"


class RuyaUpgradeRecoveryTest(unittest.TestCase):
    def _load(self):
        return runpy.run_path(str(UPGRADE))

    def _make_vault_and_package(self, base):
        vault, package = base / "kasa", base / "paket"
        (vault / "beyin.py").parent.mkdir(parents=True, exist_ok=True)
        (vault / "beyin.py").touch()
        package.mkdir(parents=True)
        (package / "SKILL.md").write_text("v2\n", encoding="utf8")
        targets = [vault / root / "skills/ruya" for root in (".agents", ".claude")]
        for target in targets:
            target.mkdir(parents=True)
            (target / "SKILL.md").write_text("v1\n", encoding="utf8")
        return vault, package, targets

    def test_swap_failure_does_not_leak_stage_directory(self):
        lab = self._load()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, package, targets = self._make_vault_and_package(base)
            target = targets[0]
            old = lab["files"](target)
            new = lab["files"](package)
            real_rename = Path.rename

            def fail_on_stage_rename(self, dst):
                if ".ruya-stage-" in self.name and dst == target:
                    raise OSError("simulated rename failure")
                return real_rename(self, dst)

            with patch.object(Path, "rename", fail_on_stage_rename):
                with self.assertRaises(OSError):
                    lab["swap"](target, package, old, new)

            self.assertEqual(lab["files"](target), old)
            stages = list((vault / ".agents").glob(".ruya-stage-*"))
            backups = list((vault / ".agents").glob(".ruya-backup-*"))
            self.assertEqual(stages, [], f"Leaked stage dirs after failed swap: {stages}")
            self.assertEqual(backups, [], f"Leaked backup dirs after failed swap: {backups}")

    def test_partial_apply_undo_restores_directly_without_leaving_new_backup(self):
        lab = self._load()
        apply, files = lab["apply"], lab["files"]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, package, targets = self._make_vault_and_package(base)
            old_pack = files(targets[0])
            lab["BASE"].clear()
            lab["BASE"].update(old_pack)

            real_swap = lab["swap"]
            calls = []

            def fail_second_client(target, source, expected, replacement):
                calls.append(target)
                if len(calls) == 2:
                    raise OSError("simulated failure on second client")
                return real_swap(target, source, expected, replacement)

            with patch.dict(apply.__globals__, SOURCE=package, swap=fail_second_client):
                with self.assertRaises(OSError):
                    apply(vault, write=True)

            self.assertEqual([files(t) for t in targets], [old_pack, old_pack])
            backups = list(vault.glob(".*/.ruya-backup-*"))
            stages = list(vault.glob(".*/.ruya-stage-*"))
            discards = list(vault.glob(".*/.ruya-discard-*"))
            self.assertEqual(backups, [], f"Undo left backup dirs behind: {backups}")
            self.assertEqual(stages, [], f"Undo left stage dirs behind: {stages}")
            self.assertEqual(discards, [], f"Undo left discard dirs behind: {discards}")


if __name__ == "__main__":
    unittest.main()
