"""Regression tests for secret and hook env filtering in threejs-motoru kontrol.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
KONTROL = ROOT / "extras" / "threejs-motoru" / "arac" / "kontrol.py"


def _load_kontrol():
    spec = importlib.util.spec_from_file_location("threejs_kontrol_env_test", KONTROL)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class KontrolEnvLeakTest(unittest.TestCase):
    def test_calistir_strips_secrets_and_injection_vars(self):
        kontrol = _load_kontrol()
        probe = (
            "import json, os; "
            "print(json.dumps(dict(os.environ), sort_keys=True))"
        )
        poison = {
            "ANTHROPIC_API_KEY": "sk-ant-synthetic-secret-value",
            "OPENAI_API_KEY": "sk-synthetic-openai-value",
            "GITHUB_TOKEN": "ghp_synthetic_token_value",
            "AWS_SECRET_ACCESS_KEY": "synthetic-aws-secret",
            "BEYIN_API_KEY": "synthetic-beyin-key",
            "NODE_OPTIONS": "--require=/nonexistent/inject.js",
            "NODE_PATH": "/tmp/evil-node-modules",
            "npm_config_registry": "https://evil.example/",
            "NPM_CONFIG_USERCONFIG": "/tmp/evil.npmrc",
            "LD_PRELOAD": "/tmp/evil.so",
            "DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib",
            "PYTHONSTARTUP": "/tmp/evil.py",
            "CUSTOM_SECRET": "top-secret-value",
        }
        with mock.patch.dict(os.environ, poison, clear=False):
            code, out = kontrol.calistir([sys.executable, "-c", probe])
        self.assertEqual(code, 0, out)
        child_env = json.loads(out)
        for key in poison:
            self.assertNotIn(key, child_env, f"{key} leaked to subprocess")
        if os.name == "nt":
            self.assertEqual(child_env.get("NODEFAULTCURRENTDIRECTORYINEXEPATH"), "1")
        if "PATH" in child_env:
            for entry in child_env["PATH"].split(os.pathsep):
                if entry:
                    self.assertTrue(kontrol.mutlak_girdi(entry), f"relative PATH leaked: {entry!r}")

    def test_calistir_keeps_safe_system_vars_and_absolute_path(self):
        kontrol = _load_kontrol()
        probe = (
            "import json, os; "
            "print(json.dumps({'HOME': os.environ.get('HOME'), "
            "'USERPROFILE': os.environ.get('USERPROFILE'), "
            "'SYSTEMROOT': os.environ.get('SYSTEMROOT'), "
            "'PATH': os.environ.get('PATH', '')}))"
        )
        safe_path = os.pathsep.join([".", "", str(Path(sys.executable).parent)])
        extra = {
            "PATH": safe_path,
            "HOME": str(Path(sys.executable).parent),
            "USERPROFILE": str(Path(sys.executable).parent),
            "OPENAI_API_KEY": "sk-should-not-leak",
        }
        with mock.patch.dict(os.environ, extra, clear=False):
            code, out = kontrol.calistir([sys.executable, "-c", probe])
        self.assertEqual(code, 0, out)
        child_env = json.loads(out)
        self.assertEqual(child_env["HOME"], str(Path(sys.executable).parent))
        self.assertEqual(child_env["USERPROFILE"], str(Path(sys.executable).parent))
        if os.name == "nt":
            self.assertTrue(child_env["SYSTEMROOT"])
        entries = [e for e in child_env["PATH"].split(os.pathsep) if e]
        self.assertNotIn(".", entries)
        self.assertIn(str(Path(sys.executable).parent), entries)


if __name__ == "__main__":
    unittest.main()
