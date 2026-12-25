"""Security regression tests for extras/ruya/research/embedding.py."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EMBEDDING_PATH = ROOT / "extras" / "ruya" / "research" / "embedding.py"


def _load_embedding():
    fake_settings = types.ModuleType("ruya_settings")
    fake_settings.path = lambda key: Path("/nonexistent") / key
    spec = importlib.util.spec_from_file_location("ruya_embedding_sec_test", EMBEDDING_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ruya_settings"] = fake_settings
    spec.loader.exec_module(module)
    return module, fake_settings


class EmbeddingEnvSecurityTest(unittest.TestCase):
    def test_worker_start_strips_sensitive_env_vars(self):
        with mock.patch.dict(sys.modules, {}):
            embedding, fake_settings = _load_embedding()
            captured = {}

            class FakeProc:
                def __init__(self, *args, **kwargs):
                    captured["env"] = kwargs.get("env")
                    self.stdin = mock.MagicMock()
                    self.stdout = mock.MagicMock()
                    self.stdout.__iter__.return_value = iter(())

                def wait(self, timeout=None):
                    return 0

                def kill(self):
                    pass

            with tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp) / "cache.bin"
                model_dir = Path(tmp) / "model"
                model_dir.mkdir()
                idx = embedding.EmbeddingIndex(
                    cache, model="e5-small", python=sys.executable, model_dir=model_dir
                )
                env = {
                    "PATH": os.environ.get("PATH", ""),
                    "OPENAI_API_KEY": "sk-test-openai",
                    "ANTHROPIC_API_KEY": "sk-ant-test",
                    "TYPESAFE_API_KEY": "ts-test",
                    "JEV_API_KEY": "jev-test",
                    "GH_TOKEN": "ghp-test",
                    "GITHUB_TOKEN": "ghp-test-2",
                    "MCP_SECRET": "mcp-test",
                    "CODEX_API_KEY": "codex-test",
                    "HF_TOKEN": "hf-test",
                    "HUGGING_FACE_HUB_TOKEN": "hf-hub-test",
                    "SAFE_MARKER": "keep-me",
                }
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(embedding.subprocess, "Popen", side_effect=FakeProc),
                ):
                    idx._start()
                    idx.close()

            child_env = captured.get("env")
            self.assertIsNotNone(child_env)
            for key in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "TYPESAFE_API_KEY",
                "JEV_API_KEY",
                "GH_TOKEN",
                "GITHUB_TOKEN",
                "MCP_SECRET",
                "CODEX_API_KEY",
                "HF_TOKEN",
                "HUGGING_FACE_HUB_TOKEN",
            ):
                self.assertNotIn(key, child_env, f"secret env var leaked to E5 worker: {key}")
            self.assertEqual(child_env.get("SAFE_MARKER"), "keep-me")
            self.assertEqual(child_env.get("HF_HUB_OFFLINE"), "1")
            self.assertEqual(child_env.get("TOKENIZERS_PARALLELISM"), "false")


if __name__ == "__main__":
    unittest.main()
