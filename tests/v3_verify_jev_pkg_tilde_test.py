import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
import verify_v3_jev_package


class VerifyJevPackageTildeTest(unittest.TestCase):
    def _fake_home_env(self, home: Path) -> dict:
        return {
            'HOME': str(home),
            'USERPROFILE': str(home),
            'APPDATA': str(home / 'AppData' / 'Roaming'),
            'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
        }

    def test_check_expands_tilde_candidate_and_baseline(self):
        with tempfile.TemporaryDirectory(prefix='avx-verify-jev-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            cand = home / 'cand.zip'
            base = home / 'base.zip'
            cand.write_bytes(b'cand')
            base.write_bytes(b'base')

            seen = []

            def fake_verified(path):
                seen.append(path)
                if len(seen) == 2:
                    raise RuntimeError('stop-after-verified')
                return {'version': '3.35.0'}

            cwd = root / 'cwd'
            cwd.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, self._fake_home_env(home), clear=False), \
                     patch.object(verify_v3_jev_package, 'verified', side_effect=fake_verified):
                    with self.assertRaisesRegex(RuntimeError, 'stop-after-verified'):
                        verify_v3_jev_package.check('~/cand.zip', '~/base.zip')
            finally:
                os.chdir(previous)

            self.assertEqual(seen, [cand.resolve(), base.resolve()])
            self.assertFalse((cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
