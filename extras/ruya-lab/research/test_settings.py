"""No grants from the repository, no implicit escalation or persistent consent."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ruya_settings as cfg


class Consent(unittest.TestCase):
    def test_revoke_or_rebind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = {k:str(root/k) for k in ("vault","private","project","skill","state","trial","auto_dir")}
            path = root/"local.json"
            with patch.object(cfg, "CONFIG", path):
                self.assertEqual(cfg.read(), {})
                obj = dict(paths, version=cfg.VERSION, research_dir=str(cfg.ROOT), astra=True)
                path.write_text(json.dumps(obj))
                with patch.object(cfg, "SETTINGS", cfg.read()):
                    self.assertTrue(cfg.allowed("astra"))
                    self.assertFalse(cfg.allowed("weekly_jev"))
                    self.assertFalse(cfg.allowed("expanded_astra"))
                    for update in (dict(astra=False), dict(private=paths["vault"]),
                                   dict(research_dir=str(root)), dict(weekly_jev=True)):
                        path.write_text(json.dumps({**obj, **update}))
                        self.assertFalse(cfg.allowed("astra"))
                    path.write_text("{")
                    self.assertFalse(cfg.allowed("astra"))
