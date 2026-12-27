"""Regression tests for UTF-8 stdout/stderr in beyin_v3_hermes_compat.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_hermes_compat_test import SCRIPT
from v3_package_helpers import isolated_env


class HermesCompatStdioUtf8Test(unittest.TestCase):
    def test_cp1252_pipe_preserves_turkish_checkout_path_in_stderr(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = dict(isolated_env(root / 'home'), PYTHONIOENCODING='cp1252', PYTHONUTF8='0')
        checkout = root / 'hermes-Şule'
        checkout.mkdir()
        code = """import sys
from unittest.mock import patch
import beyin_v3_hermes_compat as compat
with patch.object(compat, 'operate', side_effect=ValueError(sys.argv[-1])):
    raise SystemExit(compat.main())
"""
        done = subprocess.run([sys.executable, '-c', code, 'apply', '--checkout', str(checkout)],
                              env=env, cwd=SCRIPT.parent, capture_output=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn('hermes-Şule', done.stderr.decode('utf-8'))


if __name__ == "__main__":
    unittest.main()
