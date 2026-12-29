"""A literal ~/ path should resolve outside the working directory."""
from contextlib import chdir
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch

from v3_package_helpers import ROOT, isolated_env

sys.path.insert(0, str(ROOT / 'scripts'))
import verify_v3_jev_package
import verify_v3_release


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.work / 'home'
        self.enterContext(patch.dict(os.environ, isolated_env(self.home)))
        self.enterContext(chdir(self.work))
        self.addCleanup(lambda: self.assertFalse((self.work / '~').exists()))

    def check_pair(self, module, verify):
        with patch.object(module, 'verified', side_effect=[{}, RuntimeError('both seen')]) as seen:
            with self.assertRaisesRegex(RuntimeError, 'both seen'):
                verify('~/cand.zip', '~/base.zip')
        self.assertEqual(seen.call_args_list, [call(self.home / 'cand.zip'), call(self.home / 'base.zip')])


class VerifyReleaseTildeTest(HomeCase):
    def test_verified_expands_tilde_package_path(self):
        pkg = self.home / 'release.zip'
        pkg.write_bytes(b'synthetic')
        digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
        pkg.with_suffix('.zip.sha256').write_text(f'{digest}  {pkg.name}\n', encoding='ascii')
        with patch.object(verify_v3_release, 'validate_package', return_value=({'version': '9.9.9'}, {})) as validate:
            self.assertEqual(verify_v3_release.verified('~/release.zip')['version'], '9.9.9')
        validate.assert_called_once_with(pkg)

    def test_verified_accepts_utf8_bom_and_spaced_package_names(self):
        for name, encoding in (('beyin-ölçüm-3.45.2.zip', 'utf-8-sig'), ('beyin 3.45.2.zip', 'utf-8')):
            with self.subTest(name=name):
                pkg = self.home / name
                pkg.write_bytes(b'synthetic')
                digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
                pkg.with_name(name + '.sha256').write_text(f'{digest}  {name}\n', encoding=encoding)
                with patch.object(verify_v3_release, 'validate_package', return_value=({'version': '3.45.2'}, {})):
                    self.assertEqual(verify_v3_release.verified(pkg)['version'], '3.45.2')
        pkg = self.home / 'bad.zip'
        pkg.write_bytes(b'synthetic')
        digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
        for content in (f'{digest}  bad.zip\nextra\n', f'{digest}  other.zip\n'):
            pkg.with_name('bad.zip.sha256').write_text(content, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'candidate/baseline outer checksum mismatch'):
                verify_v3_release.verified(pkg)

    def test_verify_expands_tilde_candidate_and_baseline(self):
        self.check_pair(verify_v3_release, verify_v3_release.verify)
        self.check_pair(verify_v3_jev_package, verify_v3_jev_package.check)


if __name__ == '__main__':
    unittest.main()
