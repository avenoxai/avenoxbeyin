"""Regression tests for UTF-8 stdout handling in scripts/evaluate_v3.py."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(ROOT / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import evaluate_v3


class EvaluateV3StdoutUtf8Test(unittest.TestCase):
    def test_main_emits_turkish_error_under_cp1252_stdout(self):
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        message = "Sentetik hata: kasa-Şule ışık ölçümü başarısız"
        with patch.object(evaluate_v3, "evaluate", side_effect=ValueError(message)), \
             patch.object(sys, "stdout", stdout), \
             patch.object(sys, "argv", ["evaluate_v3.py"]):
            code = evaluate_v3.main()
        stdout.flush()
        payload = json.loads(raw.getvalue().decode("utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "evaluation_error")
        self.assertEqual(payload["error"], message)
        self.assertFalse(payload["passed"])

    def test_main_writes_output_with_turkish_text_under_cp1252_stdout(self):
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        report = {"status": "evaluated", "note": "kasa-Şule ölçüm", "passed": True}
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "rapor.json"
            with patch.object(evaluate_v3, "evaluate", return_value=report), \
                 patch.object(sys, "stdout", stdout), \
                 patch.object(sys, "argv", ["evaluate_v3.py", "--output", str(out_path)]):
                code = evaluate_v3.main()
            stdout.flush()
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out_path.read_text(encoding="utf-8")), report)
            self.assertEqual(json.loads(raw.getvalue().decode("utf-8")), report)


if __name__ == "__main__":
    unittest.main()
