"""Regression tests for engine.py center refresh runner validation and env scrubbing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))


def _load_engine():
    # Stub trial/corpus/embedding/tools_read only if not already importable with synthetic config.
    import types

    stubs = {}
    for name in ("trial", "research", "sampler", "modelio", "ruya_settings", "corpus", "embedding", "tools_read"):
        if name not in sys.modules:
            stubs[name] = types.ModuleType(name)
    if "trial" in stubs:
        t = stubs["trial"]
        t.ROOT = Path(".")
        t.VAULT = Path(".")
        t.STATE = Path(".")
        t.HOME = Path(".")
        t.VERSION = "0.3.0"
        for fn in ("db", "gate", "claim", "get", "put", "log", "dumps", "save", "local"):
            setattr(t, fn, lambda *a, **k: None)
    if "modelio" in stubs:
        stubs["modelio"].FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if "corpus" in stubs:
        stubs["corpus"].Corpus = object
    if "embedding" in stubs:
        stubs["embedding"].EmbeddingIndex = object
    if "tools_read" in stubs:
        stubs["tools_read"].ToolsRead = object

    saved = {k: sys.modules.get(k) for k in stubs}
    sys.modules.update(stubs)
    try:
        sys.modules.pop("engine", None)
        import engine  # type: ignore
        return engine
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


class EngineRefreshGuardTest(unittest.TestCase):
    def setUp(self):
        self.engine = _load_engine()

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_junction_auto_dir_is_rejected_without_execution(self):
        with tempfile.TemporaryDirectory(prefix="avx-eng-junc-") as tmp:
            base = Path(tmp)
            outside = base / "outside-target"
            outside.mkdir()
            marker = base / "pwned.txt"
            (outside / "runner.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('exec')\n",
                encoding="utf-8",
            )
            link_dir = base / "auto-link"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f"mklink /J unavailable: {res.stderr}")
            try:
                with self.assertRaises(ValueError):
                    self.engine._run_center_view(link_dir)
                self.assertFalse(marker.exists(), "junction runner.py must never execute")
            finally:
                if link_dir.exists():
                    subprocess.run(["cmd", "/c", "rmdir", str(link_dir)], capture_output=True)

    def test_hardlink_runner_is_rejected_without_execution(self):
        with tempfile.TemporaryDirectory(prefix="avx-eng-hl-") as tmp:
            base = Path(tmp)
            auto_dir = base / "auto"
            auto_dir.mkdir()
            marker = base / "pwned.txt"
            outside = base / "real_runner.py"
            outside.write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('exec')\n",
                encoding="utf-8",
            )
            linked = auto_dir / "runner.py"
            try:
                os.link(outside, linked)
            except OSError as exc:
                self.skipTest(f"hardlink unavailable: {exc}")
            with self.assertRaises(ValueError):
                self.engine._run_center_view(auto_dir)
            self.assertFalse(marker.exists(), "hardlinked runner.py must never execute")

    def test_refresh_scrubs_secret_env_vars_and_keeps_ruya_config(self):
        with tempfile.TemporaryDirectory(prefix="avx-eng-env-") as tmp:
            base = Path(tmp)
            auto_dir = base / "auto"
            auto_dir.mkdir()
            dump = base / "env_dump.json"
            (auto_dir / "runner.py").write_text(
                "import json, os, sys\n"
                f"open({str(dump)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': sys.argv[1:], 'env': dict(os.environ)}}))\n",
                encoding="utf-8",
            )
            secrets = {
                "OPENAI_API_KEY": "sk-synthetic-openai-secret",
                "ANTHROPIC_API_KEY": "sk-ant-synthetic-secret",
                "TYPESAFE_API_KEY": "ts-synthetic-secret",
                "GITHUB_TOKEN": "ghp_synthetic_secret",
                "AWS_SECRET_ACCESS_KEY": "aws-synthetic-secret",
            }
            fake_env = dict(os.environ)
            fake_env.update(secrets)
            fake_env["RUYA_CONFIG"] = str(base / "settings.json")
            with mock.patch.dict(os.environ, fake_env, clear=True):
                self.engine._run_center_view(auto_dir)
            data = json.loads(dump.read_text(encoding="utf-8"))
            self.assertEqual(data["argv"], ["view"])
            for key in secrets:
                self.assertNotIn(key, data["env"], f"secret env {key} leaked to runner.py")
            self.assertEqual(data["env"].get("RUYA_CONFIG"), str(base / "settings.json"))


if __name__ == "__main__":
    unittest.main()
