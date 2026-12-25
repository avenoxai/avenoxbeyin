import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import verify_v3_release


class VerifyReleaseTildeTest(unittest.TestCase):
    def _fake_home_env(self, home: Path) -> dict:
        return {
            'HOME': str(home),
            'USERPROFILE': str(home),
            'APPDATA': str(home / 'AppData' / 'Roaming'),
            'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
        }

    def test_verified_expands_tilde_package_path(self):
        with tempfile.TemporaryDirectory(prefix='avx-verify-release-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            pkg = home / 'release.zip'
            payload = b'synthetic-zip-bytes'
            pkg.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            pkg.with_name(pkg.name + '.sha256').write_text(f'{digest}  {pkg.name}\n', encoding='ascii')

            cwd = root / 'cwd'
            cwd.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, self._fake_home_env(home), clear=False), \
                     patch.object(verify_v3_release, 'validate_package', return_value=({'version': '9.9.9'}, {})) as validate:
                    manifest = verify_v3_release.verified('~/release.zip')
            finally:
                os.chdir(previous)

            self.assertEqual(manifest['version'], '9.9.9')
            validate.assert_called_once_with(pkg.resolve())
            self.assertFalse((cwd / '~').exists())

    def test_verify_expands_tilde_candidate_and_baseline(self):
        with tempfile.TemporaryDirectory(prefix='avx-verify-release-tilde-') as tmp:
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
                raise RuntimeError('stop-after-verified')

            cwd = root / 'cwd'
            cwd.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, self._fake_home_env(home), clear=False), \
                     patch.object(verify_v3_release, 'verified', side_effect=fake_verified):
                    with self.assertRaisesRegex(RuntimeError, 'stop-after-verified'):
                        verify_v3_release.verify('~/cand.zip', '~/base.zip')
            finally:
                os.chdir(previous)

            self.assertEqual(seen, [cand.resolve()])
            self.assertFalse((cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
