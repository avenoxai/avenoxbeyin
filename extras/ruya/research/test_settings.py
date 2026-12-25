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

    def test_broken_settings_are_named_without_their_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()/"settings.json"
            base = dict(version=cfg.VERSION, research_dir=str(cfg.ROOT))
            deep = b"[" * 15_000 + b"]" * 15_000  # within the size limit; newer Pythons may read it, still as a wrong type
            with patch.object(cfg, "CONFIG", path):
                self.assertIn(f"{path} yok", cfg.missing())
                for data, reason in ((b"", "boş"), (b'{"version":\n"gizli-metin', "(satır 2)"), (deep, "değil"),
                                     ('{"a": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                                     (b'["gizli-metin"]', "beklenen biçimde değil"),
                                     (json.dumps(base).encode(), "'vault' alanı eksik"),
                                     (json.dumps(dict(base, vault="gizli-metin")).encode(), "'vault'")):
                    with self.subTest(reason=reason):
                        path.write_bytes(data)
                        with self.assertRaises(ValueError) as raised:
                            cfg.read()
                        self.assertTrue(str(raised.exception).startswith(f"{path} "), raised.exception)
                        self.assertIn(reason, str(raised.exception))
                        self.assertNotIn("gizli-metin", str(raised.exception))
                path.unlink()
                path.mkdir()
                self.assertEqual(cfg.read(), {})
                self.assertIn("klasör", cfg.missing())

    def test_a_trial_database_is_called_damaged_only_when_it_is(self):
        import sqlite3
        import trial
        with tempfile.TemporaryDirectory() as tmp, patch.object(trial, "HOME", Path(tmp)):
            step = trial.problem(sqlite3.OperationalError("x"))
            self.assertIn("trial.db yok. Dosyayı yedeğinden", step)
            (Path(tmp)/"trial.db").write_bytes(b"x")
            for text in ("attempt to write a readonly database", "unable to open database file"):
                answer = trial.problem(sqlite3.OperationalError(text))
                self.assertIn("iznini", answer)
                self.assertNotIn("bozuk", answer)
            for text in ("file is not a database", "database disk image is malformed"):
                answer = trial.problem(sqlite3.DatabaseError(text))
                self.assertIn("bozuk", answer)
                self.assertIn("Onu başka yere taşıyın, sonra", answer)  # start refuses while the file is there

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
