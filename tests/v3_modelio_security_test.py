"""Security regression tests for extras/ruya/research/modelio.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODELIO_PATH = ROOT / "extras" / "ruya" / "research" / "modelio.py"


def _load_modelio(cli_path: Path, cli_sha256: str, settings: dict | None = None):
    fake_settings = types.ModuleType("ruya_settings")
    data = dict(settings or {})
    data.setdefault("cli_sha256", cli_sha256)
    fake_settings.SETTINGS = data
    fake_settings.VERSION = "0.6.0"
    fake_settings.path = lambda key: cli_path if key == "cli" else Path("/nonexistent")
    fake_settings.allowed = lambda *names: True
    fake_settings.permitted = lambda *names, **kw: True
    fake_settings.cleared = lambda *a, **kw: None
    spec = importlib.util.spec_from_file_location("ruya_modelio_sec_test", MODELIO_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"ruya_settings": fake_settings}):
        spec.loader.exec_module(module)
    return module


class ModelioSecurityTest(unittest.TestCase):
    def _make_home_and_cli(self, tmp: str, config_toml: str) -> tuple[Path, Path, str]:
        import hashlib

        home = Path(tmp) / "home"
        codex_dir = home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(config_toml, encoding="utf-8")
        cli = Path(tmp) / "codex-cli.exe"
        raw = b"fake-codex-binary"
        cli.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        return home, cli, digest

    def test_command_quotes_special_toml_keys_and_rejects_control_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = (
                '[mcp_servers."safe-name"]\ncommand = "x"\n'
                '[mcp_servers."a.b"]\ncommand = "x"\n'
                '[mcp_servers."evil=true permissions.ruya.network.enabled=true"]\ncommand = "x"\n'
                '[plugins."org.plugin"]\ncommand = "x"\n'
            )
            home, cli, digest = self._make_home_and_cli(tmp, config)
            modelio = _load_modelio(cli, digest)
            with mock.patch.object(Path, "home", return_value=home):
                args = modelio._command()

            overrides = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
            self.assertIn("mcp_servers.safe-name.enabled=false", overrides)
            self.assertIn('mcp_servers."a.b".enabled=false', overrides)
            self.assertIn(
                'mcp_servers."evil=true permissions.ruya.network.enabled=true".enabled=false',
                overrides,
            )
            self.assertIn('plugins."org.plugin".enabled=false', overrides)
            for item in overrides:
                self.assertFalse(
                    item.startswith("mcp_servers.evil=true "),
                    f"unquoted TOML override leaked: {item}",
                )

    def test_command_rejects_newline_injection_in_toml_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = '[mcp_servers."bad\\npermissions.ruya.network.enabled=true"]\ncommand = "x"\n'
            home, cli, digest = self._make_home_and_cli(tmp, config)
            modelio = _load_modelio(cli, digest)
            with mock.patch.object(Path, "home", return_value=home):
                with self.assertRaises(RuntimeError):
                    modelio._command()

    def test_limits_strips_sensitive_env_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, cli, digest = self._make_home_and_cli(tmp, "")
            modelio = _load_modelio(cli, digest)
            captured = {}

            class FakeProc:
                def __init__(self, *args, **kwargs):
                    captured["env"] = kwargs.get("env")
                    self.stdin = mock.MagicMock()
                    self.stdout = [json.dumps({"id": 2, "result": {"rateLimits": {}}}) + "\n"]

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def kill(self):
                    pass

            env = {
                "PATH": os.environ.get("PATH", ""),
                "OPENAI_API_KEY": "sk-test-openai",
                "ANTHROPIC_API_KEY": "sk-ant-test",
                "TYPESAFE_API_KEY": "ts-test",
                "JEV_API_KEY": "jev-test",
                "GH_TOKEN": "ghp-test",
                "GITHUB_TOKEN": "ghp-test-2",
                "MCP_SECRET": "mcp-test",
                "CODEX_HOME": "custom-codex",
                "SAFE_MARKER": "keep-me",
            }
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(modelio, "_command", return_value=[str(cli)]),
                mock.patch.object(modelio.subprocess, "Popen", side_effect=FakeProc),
            ):
                modelio._limits()

            child_env = captured.get("env")
            self.assertIsNotNone(child_env, "_limits() must pass a filtered env dict to Popen")
            for key in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "TYPESAFE_API_KEY",
                "JEV_API_KEY",
                "GH_TOKEN",
                "GITHUB_TOKEN",
                "MCP_SECRET",
                "CODEX_HOME",
            ):
                self.assertNotIn(key, child_env, f"secret env var leaked in _limits(): {key}")
            self.assertEqual(child_env.get("SAFE_MARKER"), "keep-me")


if __name__ == "__main__":
    unittest.main()
