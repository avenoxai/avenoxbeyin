"""Both users of a Windows Notepad manifest must still see its jobs."""
from contextlib import redirect_stderr
import io
import json
import unittest

from tests.v3_extras_kapak_uretimi_test import Base, run_main, uret


class TestKapakManifestBom(Base):
    def setUp(self):
        super().setUp()
        data = {"kosular": [{"yol": "api"}], "isler": [{"id": "kapak-1", "durum": "tamam"}]}
        (self.tmp / "manifest.json").write_text(json.dumps(data), encoding="utf-8-sig")

    def test_cikti_reads_manifest_with_utf8_bom(self):
        with redirect_stderr(io.StringIO()) as err:
            output = uret.Cikti(self.tmp, "api")
        self.assertEqual(err.getvalue(), "")
        self.assertIn("kapak-1", output.rows)
        self.assertEqual(output.runs, [{"yol": "api"}])

    def test_cmd_denetle_reads_manifest_with_utf8_bom(self):
        code, report, err = run_main(["denetle", str(self.tmp)])
        self.assertEqual(err, "")
        self.assertEqual(code, 1)
        self.assertIn("kapak-1: eksik", report)


if __name__ == "__main__":
    unittest.main()
