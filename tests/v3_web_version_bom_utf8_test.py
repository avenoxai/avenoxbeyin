"""UTF-8 BOM and invalid-byte resilience tests for beyin_v3_web.Workspace.version()."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_web as web


class WebVersionBomUtf8Test(unittest.TestCase):
    def _core(self, vault):
        core = object.__new__(web.Core)
        core.vault = vault
        return core

    def test_version_strips_utf8_bom(self):
        with tempfile.TemporaryDirectory(prefix='v3-web-ver-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            vault.mkdir()
            (vault / '.beyin-version').write_bytes(b'\xef\xbb\xbf3.34.0\r\n')
            self.assertEqual(self._core(vault).version(), '3.34.0')

    def test_version_returns_none_on_invalid_utf8(self):
        with tempfile.TemporaryDirectory(prefix='v3-web-ver-') as tmp:
            vault = Path(tmp) / 'kasa-ornek'
            vault.mkdir()
            (vault / '.beyin-version').write_bytes(b'\xff\xfe\x80\x81')
            self.assertIsNone(self._core(vault).version())


if __name__ == '__main__':
    unittest.main()
