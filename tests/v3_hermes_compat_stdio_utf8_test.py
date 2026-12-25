"""Regression tests for UTF-8 stdout/stderr in beyin_v3_hermes_compat.py."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts" / "beyin_v3_hermes_compat.py"


class HermesCompatStdioUtf8Test(unittest.TestCase):
    def test_cp1252_pipe_preserves_turkish_checkout_path_in_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "hermes-\u015eule"
            checkout.mkdir()
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "cp1252"
            env["PYTHONUTF8"] = "0"
            env["HOME"] = str(Path(tmp) / "home")
            env["USERPROFILE"] = str(Path(tmp) / "home")
            env["APPDATA"] = str(Path(tmp) / "appdata")
            code = (
                "import sys; from pathlib import Path; from unittest.mock import patch; "
                f"sys.path.insert(0, {str(SCRIPT.parent)!r}); "
                "import beyin_v3_hermes_compat as hc; "
                f"msg = 'Hermes selects an external prebuilt TUI. Set HERMES_TUI_DIR to ' + {str(checkout / 'ui-tui')!r} + '.'; "
                "sys.argv = ['beyin_v3_hermes_compat.py', 'apply', '--checkout', "
                f"{str(checkout)!r}]; "
                "patch.object(hc, 'operate', side_effect=ValueError(msg)).start(); "
                "raise SystemExit(hc.main())"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            err = proc.stderr.decode("utf-8")
            self.assertIn("hermes-\u015eule", err)
            self.assertNotIn("\\u015e", err)


if __name__ == "__main__":
    unittest.main()
