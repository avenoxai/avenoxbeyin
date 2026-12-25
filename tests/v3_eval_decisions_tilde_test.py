import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "evaluate_v3_decisions.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("beyin_eval_decisions_tilde_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _isolated_env(home: Path) -> dict:
    appdata = home / "AppData" / "Roaming"
    appdata.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


class EvalDecisionsTildeTest(unittest.TestCase):
    def test_main_expands_tilde_for_source_and_output(self):
        with tempfile.TemporaryDirectory(prefix="avx-eval-dec-tilde-") as tmp:
            root = Path(tmp)
            home = root / "home"
            cwd = root / "cwd"
            src = home / "checkout"
            src.mkdir(parents=True)
            cwd.mkdir()
            mod = _load_script()
            captured = []

            def fake_experiment(source, fixture, mode, ablation, repetitions):
                captured.append(source)
                return {
                    "mode": mode,
                    "ablation": ablation,
                    "results": {"turns": {}, "manual": {}},
                    "stability": {"turns": {}, "manual": {}},
                    "raw": [],
                }

            old_cwd = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, _isolated_env(home), clear=True), \
                     patch.object(mod, "experiment", side_effect=fake_experiment), \
                     patch.object(sys, "argv", [
                         str(SCRIPT), "--source", "~/checkout", "--output", "~/reports/decision.json",
                         "--repetitions", "1",
                     ]):
                    mod.main()
            finally:
                os.chdir(old_cwd)

            self.assertFalse((cwd / "~").exists(), "evaluate_v3_decisions wrote literal ~ under cwd")
            self.assertTrue((home / "reports" / "decision.json").is_file())
            self.assertTrue(captured)
            self.assertEqual(Path(captured[0]).resolve(), src.resolve())
            saved = json.loads((home / "reports" / "decision.json").read_text(encoding="utf-8"))
            self.assertEqual(Path(saved["source"]).resolve(), src.resolve())


if __name__ == "__main__":
    unittest.main()
