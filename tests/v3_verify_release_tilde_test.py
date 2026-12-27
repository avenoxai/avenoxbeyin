"""The release checker finds a package given as ~/name, and creates no folder called ~."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import verify_v3_release  # noqa: E402


class VerifyReleaseTildeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='avx-verify-release-tilde-')
        self.addCleanup(tmp.cleanup)
        self.home, self.cwd = Path(tmp.name) / 'home', Path(tmp.name) / 'cwd'
        self.home.mkdir()
        self.cwd.mkdir()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.cwd)
        env = patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def package(self, name):
        path = self.home / name
        path.write_bytes(name.encode('ascii'))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        path.with_name(name + '.sha256').write_text(f'{digest}  {name}\n', encoding='ascii')
        return path

    def test_verified_expands_tilde_package_path(self):
        package = self.package('release.zip')
        with patch.object(verify_v3_release, 'validate_package', return_value=({'version': '9.9.9'}, {})) as validate:
            self.assertEqual(verify_v3_release.verified('~/release.zip')['version'], '9.9.9')
        validate.assert_called_once_with(package.resolve())
        self.assertFalse((self.cwd / '~').exists())

    def test_verify_expands_tilde_candidate_and_baseline(self):
        candidate = self.package('cand.zip')
        self.package('base.zip')
        with patch.object(verify_v3_release, 'verified', side_effect=RuntimeError('stop-after-verified')) as verified:
            with self.assertRaisesRegex(RuntimeError, 'stop-after-verified'):
                verify_v3_release.verify('~/cand.zip', '~/base.zip')
        verified.assert_called_once_with(candidate.resolve())
        self.assertFalse((self.cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
