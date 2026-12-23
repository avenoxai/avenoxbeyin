"""No real vault, model, scheduled task or client setting is used."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import kur


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = self.base/"testing vault"
        self.vault.mkdir()
        self.state = self.base/"state"
        self.state.mkdir()
        (self.vault/".beyin-runtime.json").write_text(json.dumps({"state":str(self.state)}))
        (self.vault/"beyin.py").touch()

    def test_plan_does_not_apply(self):
        with patch.object(kur.subprocess,"run") as run:
            kur.install(self.vault,False)
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0][-1],"--plan")
            self.assertFalse((self.vault/".agents").exists())

    def test_install_finishes_an_interrupted_upgrade_and_accepts_a_missing_mirror(self):
        import shutil
        import upgrade
        target = self.vault/".agents/skills/ruya"
        target.parent.mkdir(parents=True)
        old = self.vault/".agents/.ruya-backup-a1"
        old.mkdir()
        (old/"SKILL.md").write_text("Örnek Arşiv\n", encoding="utf8")
        stage = self.vault/".agents/.ruya-stage-a1"
        shutil.copytree(kur.HERE, stage, ignore=shutil.ignore_patterns("__pycache__"))
        with patch.dict(upgrade.BASE, upgrade.files(old), clear=True), \
             patch.object(kur.subprocess, "run", side_effect=AssertionError("import over an unfinished upgrade")):
            kur.install(self.vault, False)
            self.assertTrue(old.is_dir() and stage.is_dir() and not target.exists())
            kur.install(self.vault, True)
            self.assertEqual(upgrade.files(target), upgrade.files(kur.HERE))
            self.assertFalse(old.exists() or stage.exists())
            # The Claude and Kiro folders are mirrors: their absence is not a different installation.
            with patch.object(upgrade, "apply", side_effect=AssertionError("already current")):
                kur.install(self.vault, True)
            # A mirror that was left between its two renames is unfinished work, not an absent mirror.
            mirror = self.vault/".kiro/skills/ruya"
            mirror.parent.mkdir(parents=True)
            shutil.copytree(target, self.vault/".kiro/.ruya-stage-b2")
            (self.vault/".kiro/.ruya-backup-b2").mkdir()
            (self.vault/".kiro/.ruya-backup-b2/SKILL.md").write_text("Örnek Arşiv\n", encoding="utf8")
            kur.install(self.vault, True)
            self.assertEqual(upgrade.files(mirror), upgrade.files(kur.HERE))

    def test_default_permissions_and_dependencies(self):
        cfg=kur.draft(self.vault,self.base/"home")
        for key in ("private","trial"):
            Path(cfg[key]).mkdir(parents=True)
        self.assertFalse(any(cfg[k] for k in kur.FLAGS))
        kur.check(self.vault,cfg)
        for key in ("continuous","chat","research","weekly_jev","research_jev","monthly","weekly"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                kur.check(self.vault,dict(cfg,**{key:True}))
        with self.assertRaises(ValueError):
            kur.check(self.vault,dict(cfg,weekly="false"))

    def test_prepare_preserves_settings(self):
        with patch.dict(kur.os.environ, {"RUYA_CONFIG":""}), patch.object(kur,"installed",return_value=self.vault), patch.object(Path,"home",return_value=self.base):
            file=self.base/".ruya/settings.json"
            kur.prepare(False)
            self.assertFalse(file.exists())
            kur.prepare(True)
            file.write_text("preserved")
            with self.assertRaises(FileExistsError):
                kur.prepare(True)
            self.assertEqual(file.read_text(),"preserved")
