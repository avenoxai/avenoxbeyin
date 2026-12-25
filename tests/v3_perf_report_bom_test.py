#!/usr/bin/env python3
"""Regression test for UTF-8 BOM handling in scripts/perf_v3.py report()."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import perf_v3  # noqa: E402


class PerfReportBomTest(unittest.TestCase):
    def test_report_reads_utf8_bom_results_file(self):
        with tempfile.TemporaryDirectory(prefix="v3-perf-bom-") as tmp:
            results = Path(tmp) / "results.json"
            payload = {
                "scenarios": {
                    "sync_warm": {
                        "n": 1,
                        "median_ms": 12.34,
                        "p95_ms": 12.34,
                        "min_ms": 12.34,
                        "max_ms": 12.34,
                    }
                }
            }
            results.write_text(json.dumps(payload), encoding="utf-8-sig")
            buf = io.StringIO()
            with redirect_stdout(buf):
                perf_v3.report(results)
            self.assertIn("sync_warm", buf.getvalue())
            self.assertIn("12.34", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
