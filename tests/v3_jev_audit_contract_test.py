"""Contract tests for `beyin.py jev-audit` read-only status and mutually exclusive flags."""
import importlib.util
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3 as runtime
import beyin_v3_jev as advisor

spec_cli = importlib.util.spec_from_file_location("beyin_v3_cli_audit_contract", str(ROOT / "scripts/beyin_v3.py"))
beyin_cli = importlib.util.module_from_spec(spec_cli)
spec_cli.loader.exec_module(beyin_cli)


class JevAuditContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / "vault"
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / "state", self.vault)
        self.state = self.store.state_dir

    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            res, code = beyin_cli.main(
                ["--vault", str(self.vault), "--state", str(self.state), *args],
                return_result=True,
            )
        return res, code

    def test_status_rejects_mutation_flags(self):
        for flag in (
            "--include-scores",
            "--no-include-scores",
            "--include-topical",
            "--no-include-topical",
        ):
            with self.subTest(flag=flag):
                res, code = self.run_cli("jev-audit", "status", flag)
                self.assertNotEqual(code, 0)
                self.assertEqual(res.get("error"), "ValueError")
                self.assertIn("jev-audit status reads only", res.get("message", ""))
                self.assertFalse(advisor.load_audit_config(self.state)["enabled"])

    def test_mutually_exclusive_scores_flags_rejected(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                self.run_cli("jev-audit", "on", "--include-scores", "--no-include-scores")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("not allowed with argument", err.getvalue())
        self.assertFalse(advisor.load_audit_config(self.state)["enabled"])

    def test_mutually_exclusive_topical_flags_rejected(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                self.run_cli("jev-audit", "on", "--include-topical", "--no-include-topical")
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("not allowed with argument", err.getvalue())
        self.assertFalse(advisor.load_audit_config(self.state)["enabled"])

    def test_direct_helper_rejects_conflicting_flags(self):
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            beyin_cli.jev_audit_config(self.state, "on", True, True, False, False)
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            beyin_cli.jev_audit_config(self.state, "on", False, False, True, True)
        self.assertFalse(advisor.load_audit_config(self.state)["enabled"])

    def test_status_and_valid_toggle_still_work(self):
        res, code = self.run_cli("jev-audit", "status")
        self.assertEqual(code, 0)
        self.assertFalse(res["changed"])
        self.assertFalse(res["audit"]["enabled"])

        res, code = self.run_cli("jev-audit", "on", "--no-include-scores", "--include-topical")
        self.assertEqual(code, 0)
        self.assertTrue(res["changed"])
        self.assertTrue(res["audit"]["enabled"])
        self.assertFalse(res["audit"]["include_scores"])
        self.assertTrue(res["audit"]["include_topical"])


if __name__ == "__main__":
    unittest.main()
