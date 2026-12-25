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
                    for update in (dict(astra=False), dict(private=paths["vault"]), dict(model="other"),
                                   dict(cli_sha256="0"*64), dict(vault=str(root/"other")), dict(research_dir=str(root))):
                        path.write_text(json.dumps({**obj, **update}))
                        self.assertFalse(cfg.allowed("astra"), update)
                    # Another grant neither ends this one nor opens itself in a process that started without it.
                    path.write_text(json.dumps(dict(obj, weekly_jev=True, chat=False)))
                    self.assertTrue(cfg.allowed("astra"))
                    self.assertFalse(cfg.allowed("weekly_jev"))
                    self.assertTrue(cfg.permitted("astra", stops=(root,)))
                    self.assertFalse(cfg.permitted("astra", "weekly_jev", stops=(root,)))
                    (root/"DUR").touch()
                    self.assertFalse(cfg.permitted("astra", stops=(root,)))
                    path.write_text("{")
                    self.assertFalse(cfg.allowed("astra"))

    def test_only_literal_true_grants_and_private_storage_stays_out_of_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = {k:str(root/k) for k in ("vault","private","project","skill","state","trial","auto_dir")}
            path = root/"local.json"
            obj = dict(paths, version=cfg.VERSION, research_dir=str(cfg.ROOT))
            with patch.object(cfg, "CONFIG", path):
                for value in (1, "true", "yes", [True]):
                    path.write_text(json.dumps(dict(obj, astra=value)))
                    with patch.object(cfg, "SETTINGS", cfg.read()):
                        self.assertFalse(cfg.allowed("astra"), value)
                (root/"private"/".git").mkdir(parents=True)
                path.write_text(json.dumps(dict(obj, astra=True)))
                with self.assertRaises(ValueError):
                    cfg.read()


class Clearance(unittest.TestCase):
    def test_the_permission_is_read_after_the_sources(self):
        asked = []
        def answer(name, value):
            return lambda: asked.append(name) or value
        for source, permission, missing in ((True, True, ""), (False, True, "source"), (True, False, "permission"),
                                            (1, True, "source"), (True, 1, "permission"), (None, None, "source")):
            asked.clear()
            self.assertEqual(cfg.cleared(answer("source", source), answer("permission", permission)), missing)
            self.assertEqual(asked, ["source", "permission"][:1 + (source is True)])


class ModelGate(unittest.TestCase):
    def test_cli_needs_astra_and_pinned_digest(self):
        import modelio
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp).resolve()/"cli"
            cli.write_bytes(b"fixture")
            with patch.object(modelio, "CLI", cli), \
                 patch.object(modelio.subprocess, "Popen", side_effect=AssertionError("started")):
                with patch.object(modelio.settings, "allowed", return_value=False), \
                     patch.object(modelio.settings, "SETTINGS", {}):
                    with self.assertRaisesRegex(RuntimeError, "validate installed package"):
                        modelio._command()
                with patch.object(modelio.settings, "allowed", return_value=True), \
                     patch.object(modelio.settings, "SETTINGS", {"cli_sha256": "0" * 64}):
                    with self.assertRaisesRegex(RuntimeError, "digest changed"):
                        modelio._command()

    def test_command_accepts_bom_codex_config(self):
        import hashlib
        import modelio
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cli = home/"cli"
            cli.write_bytes(b"fixture")
            codex = home/".codex"
            codex.mkdir()
            (codex/"config.toml").write_bytes("[mcp_servers.demo]\nenabled = true\n".encode("utf-8-sig"))
            sha = hashlib.sha256(b"fixture").hexdigest()
            with patch.object(Path, "home", return_value=home), \
                 patch.object(modelio, "CLI", cli), \
                 patch.object(modelio.settings, "allowed", return_value=True), \
                 patch.object(modelio.settings, "SETTINGS", {"cli_sha256": sha}):
                args = modelio._command()
            self.assertIn("mcp_servers.demo.enabled=false", args)
