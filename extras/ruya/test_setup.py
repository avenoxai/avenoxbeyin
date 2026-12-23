"""No real vault, model, scheduled task or client setting is used."""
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
