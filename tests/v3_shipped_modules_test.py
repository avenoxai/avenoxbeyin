"""Every engine module the package copies into a vault has a caller in the product, and an update takes out a
module the release no longer ships unless the user made something of it (#1255, #1831)."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
import zipfile

from v3_in_process import beyin_here, run_here
from v3_line_endings_test import remember_conversions
from v3_package_helpers import INSTALLER, ROOT, build_package, isolated_env, rewrite_zip
from v3_update_test import PreparedFolder

SCRIPTS = ROOT / 'template/.claude/scripts'
GONE = '.claude/scripts/beyin_v3_eski.py'
SOURCE = b'"""A module an older release shipped."""\n'


def add_module(files):
    """rewrite_zip edit: the package also ships GONE."""
    files['template/' + GONE] = SOURCE
    manifest = json.loads(files['manifest.json'])
    manifest['files']['template/' + GONE] = hashlib.sha256(SOURCE).hexdigest()
    files['manifest.json'] = json.dumps(manifest).encode()


class ShippedModulesTest(unittest.TestCase):
    def test_no_shipped_module_is_named_only_by_its_own_test(self):
        modules = sorted(SCRIPTS.glob('beyin_v3*.py'))
        self.assertGreater(len(modules), 20)
        texts = {path: path.read_text(encoding='utf-8')
                 for path in [*modules, *(ROOT / 'scripts').glob('*.py'), *(ROOT / 'extras').rglob('*.py')]}
        words = {path: set(re.findall(r'\w+', text)) for path, text in texts.items()}
        unused = [module.name for module in modules
                  if not any(module.stem in found for path, found in words.items() if path != module)]
        self.assertEqual(unused, [])


class WithdrawnModuleTest(unittest.TestCase):
    """A vault whose release shipped GONE meets a release that does not."""

    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)
        folder = tempfile.TemporaryDirectory(prefix='v3-withdrawn-')
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name).resolve()
        cls.env = isolated_env(cls.base / 'home')
        old = build_package(cls.base / 'old.zip', '3.0.0', cls.env)
        with zipfile.ZipFile(rewrite_zip(old, cls.base / 'older.zip', add_module)) as archive:
            archive.extractall(cls.base / 'older')
        cls.new = build_package(cls.base / 'new.zip', '3.0.1', cls.env)
        cls.prepared = None

    def setUp(self):
        self.root = self.base / 'case'
        self.vault, self.state = self.root / 'Kasa', self.root / 'state'
        self.module = self.vault / GONE

    def installed(self):
        """The vault as the older release installed it, for every case in the same place."""
        if self.prepared is None:
            self.vault.mkdir(parents=True)
            self.install_older()
            type(self).prepared = PreparedFolder(self.root)
        self.prepared.restore()

    def install_older(self):
        self.answer(run_here(self.base / 'older/scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                             self.vault, self.env))

    def answer(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.state / 'update-journal.json').exists())
        return json.loads(result.stdout)

    def beyin(self, *args):
        return self.answer(beyin_here(self.vault, self.env, *args))

    def record(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']

    def update_and_back(self, untouched, kept=(), removed=()):
        """update, rollback, update, uninstall: each ends whole, and `untouched()` holds after each."""
        for step in ('update', 'rollback', 'update'):
            result = self.beyin(step, *(('--package', str(self.new)) if step == 'update' else ()))
            if step == 'update':
                self.assertEqual(result.get('preserved_excluded', []), list(kept))
                self.assertEqual(result.get('removed', []), list(removed))
                self.assertNotIn(GONE, self.record())
                self.assertTrue((self.vault / '.claude/scripts/beyin_v3_hook.py').is_file())
            else:
                self.assertIn(GONE, self.record())
            self.assertTrue(untouched(step), step)
            self.beyin('doctor')
        self.answer(run_here(INSTALLER, ['--vault', self.vault, '--state', self.state, '--uninstall'],
                             self.vault, self.env))
        self.assertTrue(untouched('uninstall'))

    def test_an_update_takes_out_the_module_unless_the_user_edited_it(self):
        for case in ('untouched', 'edited', 'deleted'):
            with self.subTest(case):
                self.installed()
                self.assertEqual(self.module.read_bytes(), SOURCE)
                if case == 'edited':
                    self.module.write_bytes(SOURCE + b'# mine\n')
                elif case == 'deleted':
                    self.module.unlink()
                before = self.module.read_bytes() if self.module.exists() else None

                def as_expected(step):
                    expected = before if step == 'rollback' or case == 'edited' else None
                    return (self.module.read_bytes() if self.module.exists() else None) == expected
                self.update_and_back(as_expected, kept=[GONE] if case == 'edited' else [],
                                     removed=[GONE] if case == 'untouched' else [])

    @unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
    def test_a_link_in_the_place_of_a_withdrawn_module_is_the_users(self):
        # Out of the vault, the update stopped half way: the transaction refuses the target after the first writes.
        for name in ('elsewhere/m.py', 'Kasa/ortak/m.py', None):
            with self.subTest(name):
                self.installed()
                target = self.root / (name or 'missing.py')
                if name:
                    target.parent.mkdir()
                    self.module.rename(target)
                else:
                    self.module.unlink()
                self.module.symlink_to(target)
                self.update_and_back(lambda step: self.module.is_symlink() and (
                    target.read_bytes() == SOURCE if name else not target.exists()), kept=[GONE])

    def test_a_folder_in_the_place_of_a_withdrawn_module_is_the_users(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                self.installed()
                self.module.unlink()
                folder = self.root / 'elsewhere' if linked else self.module
                folder.mkdir()
                (folder / 'mine.txt').write_text('mine', encoding='utf-8')
                if linked and os.name == 'nt':
                    import _winapi
                    _winapi.CreateJunction(str(folder), str(self.module))
                elif linked:
                    self.module.symlink_to(folder, target_is_directory=True)
                self.update_and_back(lambda step: (self.module / 'mine.txt').is_file(), kept=[GONE])

    @unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
    def test_a_linked_module_the_release_still_ships_is_not_withdrawn(self):
        # The plan names it by the link's target, so it looked withdrawn: the update deleted the link.
        self.installed()
        path = self.vault / '.claude/scripts/beyin_v3_exclusions.py'
        target = self.vault / 'ortak/exclusions.py'
        target.parent.mkdir()
        path.rename(target)
        path.symlink_to(target)
        self.update_and_back(lambda step: step == 'uninstall' or path.is_symlink() and target.is_file(), removed=[GONE])

    def test_a_second_machine_of_a_synced_vault_removes_the_module_too(self):
        # Its install found the synced module in the vault and recorded those bytes as the user's own file.
        self.root = self.base / 'second'
        self.vault, self.state = self.root / 'Kasa', self.root / 'state'
        self.module = self.vault / GONE
        self.module.parent.mkdir(parents=True)
        self.module.write_bytes(SOURCE.replace(b'\n', b'\r\n'))
        self.install_older()
        self.assertIsNotNone(self.record()[GONE]['original'])
        result = self.beyin('update', '--package', str(self.new))
        self.assertEqual((result['removed'], self.module.exists()), ([GONE], False))
        self.beyin('rollback')
        self.assertEqual(self.module.read_bytes(), SOURCE)


if __name__ == '__main__':
    unittest.main()
