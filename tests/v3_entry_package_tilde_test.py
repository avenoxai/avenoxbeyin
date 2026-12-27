from v3_entry_test import InstalledCase
from v3_package_helpers import ROOT, BUILDER, run_python
import json

class EntryPackageTildeTest(InstalledCase):
    def test_update_check_expands_tilde_in_package_path(self):
        package = self.home / 'release-check.zip'
        built = run_python(BUILDER, ['--output', package, '--version', '9.9.9'], ROOT, self.env)
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertTrue(package.is_file())
        args = ['--vault', self.vault, '--state', self.state, '--json', 'update', '--check', '--package', '~/release-check.zip']
        checked = run_python(self.vault / 'beyin.py', args, self.root, self.env)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        payload = json.loads(checked.stdout)
        self.assertEqual((payload['status'], payload['version']), ('available', '9.9.9'))
