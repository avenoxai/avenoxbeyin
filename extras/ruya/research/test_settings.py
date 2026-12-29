"""No grants from the repository, no implicit escalation or persistent consent."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ruya_settings as cfg


class Consent(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "settings.json"
        keys = ("vault", "private", "project", "skill", "state", "trial", "auto_dir")
        self.settings = {key: str(self.root / key) for key in keys}
        self.settings.update(version=cfg.VERSION, research_dir=str(cfg.ROOT))
        self.enterContext(patch.object(cfg, "CONFIG", self.path))

    def test_revoke_or_rebind(self):
        self.assertEqual(cfg.read(), {})
        obj = dict(self.settings, astra=True)
        self.path.write_text(json.dumps(obj))
        with patch.object(cfg, "SETTINGS", cfg.read()):
            self.assertTrue(cfg.allowed("astra"))
            self.assertFalse(cfg.allowed("weekly_jev"))
            self.assertFalse(cfg.allowed("expanded_astra"))
            for update in (dict(astra=False), dict(private=self.settings["vault"]), dict(model="other"),
                           dict(cli_sha256="0"*64), dict(vault=str(self.root/"other")), dict(research_dir=str(self.root))):
                self.path.write_text(json.dumps({**obj, **update}))
                self.assertFalse(cfg.allowed("astra"), update)
            # Another grant neither ends this one nor opens itself in a process that started without it.
            self.path.write_text(json.dumps(dict(obj, weekly_jev=True, chat=False)))
            self.assertTrue(cfg.allowed("astra"))
            self.assertFalse(cfg.allowed("weekly_jev"))
            self.assertTrue(cfg.permitted("astra", stops=(self.root,)))
            self.assertFalse(cfg.permitted("astra", "weekly_jev", stops=(self.root,)))
            (self.root/"DUR").touch()
            self.assertFalse(cfg.permitted("astra", stops=(self.root,)))
            self.path.write_text("{")
            self.assertFalse(cfg.allowed("astra"))

    def test_broken_settings_are_named_without_their_values(self):
        path = self.path
        base = dict(version=cfg.VERSION, research_dir=str(cfg.ROOT))
        deep = b"[" * 15_000 + b"]" * 15_000  # Within the size limit and the wrong type.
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
        with patch.object(trial, "HOME", self.root):
            step = trial.problem(sqlite3.OperationalError("x"))
            self.assertIn("trial.db yok. Dosyayı yedeğinden", step)
            (self.root/"trial.db").write_bytes(b"x")
            for text in ("attempt to write a readonly database", "unable to open database file"):
                answer = trial.problem(sqlite3.OperationalError(text))
                self.assertIn("iznini", answer)
                self.assertNotIn("bozuk", answer)
            for text in ("file is not a database", "database disk image is malformed"):
                answer = trial.problem(sqlite3.DatabaseError(text))
                self.assertIn("bozuk", answer)
                self.assertIn("Onu başka yere taşıyın, sonra", answer)  # start refuses while the file is there

    def test_only_literal_true_grants_and_private_storage_stays_out_of_git(self):
        for value in (1, "true", "yes", [True]):
            self.path.write_text(json.dumps(dict(self.settings, astra=value)))
            with patch.object(cfg, "SETTINGS", cfg.read()):
                self.assertFalse(cfg.allowed("astra"), value)
        (self.root/"private"/".git").mkdir(parents=True)
        self.path.write_text(json.dumps(dict(self.settings, astra=True)))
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
    def test_command_needs_consent_pinned_cli_and_reads_bom_config(self):
        import hashlib
        import modelio
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cli = home / "cli"
        cli.write_bytes(b"fixture")
        codex = home / ".codex"
        codex.mkdir()
        (codex / "config.toml").write_bytes("[mcp_servers.demo]\nenabled = true\n".encode("utf-8-sig"))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.object(modelio, "CLI", cli))
        self.enterContext(patch.object(modelio.subprocess, "Popen", side_effect=AssertionError("started")))
        allowed = self.enterContext(patch.object(modelio.settings, "allowed", return_value=False))
        settings = self.enterContext(patch.object(modelio.settings, "SETTINGS", {}))
        with self.assertRaisesRegex(RuntimeError, "validate installed package"):
            modelio._command()
        allowed.return_value = True
        settings["cli_sha256"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "digest changed"):
            modelio._command()
        settings["cli_sha256"] = hashlib.sha256(b"fixture").hexdigest()
        self.assertIn("mcp_servers.demo.enabled=false", modelio._command())

    def test_command_quotes_non_bare_plugin_and_mcp_keys(self):
        import hashlib
        import tomllib
        import modelio
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cli = home / "cli"
        cli.write_bytes(b"fixture")
        codex = home / ".codex"
        codex.mkdir()
        (codex / "config.toml").write_text(
            '[plugins."github@openai-curated"]\nenabled = true\n'
            '[mcp_servers."my.server"]\nenabled = true\n'
            '[mcp_servers.demo]\nenabled = true\n',
            encoding="utf-8",
        )
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.object(modelio, "CLI", cli))
        self.enterContext(patch.object(modelio.settings, "allowed", return_value=True))
        self.enterContext(patch.object(modelio.settings, "SETTINGS",
                                       {"cli_sha256": hashlib.sha256(b"fixture").hexdigest()}))
        cmd = modelio._command()
        self.assertIn('plugins."github@openai-curated".enabled=false', cmd)
        self.assertIn('mcp_servers."my.server".enabled=false', cmd)
        self.assertIn('mcp_servers.demo.enabled=false', cmd)
        overrides = [cmd[i + 1] for i in range(len(cmd) - 1)
                     if cmd[i] == "-c" and cmd[i + 1].startswith(("plugins.", "mcp_servers."))]
        merged = {}
        for item in overrides:
            for section, values in tomllib.loads(item).items():
                merged.setdefault(section, {}).update(values)
        self.assertEqual(merged, {
            "plugins": {"github@openai-curated": {"enabled": False}},
            "mcp_servers": {"my.server": {"enabled": False}, "demo": {"enabled": False}},
        })
