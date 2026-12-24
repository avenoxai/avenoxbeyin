"""Every engine module the package copies into a vault has a caller in the product (#1255)."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
import zipfile

from v3_package_helpers import INSTALLER, build_package, isolated_env, rewrite_zip, run_python

ROOT = Path(__file__).resolve().parents[1]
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
        unused = [module.name for module in modules
                  if not any(re.search(r'\b' + module.stem + r'\b', text)
                             for path, text in texts.items() if path != module)]
        self.assertEqual(unused, [])

    def test_an_update_takes_out_a_module_the_release_no_longer_ships(self):
        with tempfile.TemporaryDirectory(prefix='v3-withdrawn-') as directory:
            base = Path(directory).resolve()
            (base / 'home').mkdir()
            env = isolated_env(base / 'home')
            old = build_package(base / 'old.zip', '3.0.0', env)
            with zipfile.ZipFile(rewrite_zip(old, base / 'older.zip', add_module)) as archive:
                archive.extractall(base / 'older')
            new = build_package(base / 'new.zip', '3.0.1', env)
            for case, edit in (('untouched', None), ('edited', lambda path: path.write_bytes(SOURCE + b'# mine\n')),
                               ('deleted', Path.unlink)):
                with self.subTest(case):
                    vault, state = base / case / 'Kasa', base / case / 'state'
                    vault.mkdir(parents=True)

                    def run(script, *args):
                        result = run_python(script, args, vault, env)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        return json.loads(result.stdout)

                    def managed():
                        return GONE in json.loads((state / 'v3-install.json').read_text(encoding='utf-8'))['files']
                    run(base / 'older/scripts/install_v3.py', '--vault', vault, '--state', state)
                    module = vault / GONE
                    self.assertEqual(module.read_bytes(), SOURCE)
                    if edit:
                        edit(module)
                    before = module.read_bytes() if module.exists() else None
                    result = run(vault / 'beyin.py', 'update', '--package', new)
                    self.assertEqual(result.get('removed', []), [GONE] if case == 'untouched' else [])
                    self.assertEqual(result.get('preserved_excluded', []), [GONE] if case == 'edited' else [])
                    self.assertEqual(module.read_bytes() if module.exists() else None, before if case == 'edited' else None)
                    self.assertFalse(managed())
                    self.assertTrue((vault / '.claude/scripts/beyin_v3_hook.py').is_file())
                    run(vault / 'beyin.py', 'rollback')
                    self.assertEqual(module.read_bytes() if module.exists() else None, before)
                    self.assertTrue(managed())
                    run(vault / 'beyin.py', 'update', '--package', new)
                    run(INSTALLER, '--vault', vault, '--state', state, '--uninstall')  # its own change stops nothing
                    self.assertEqual(module.exists(), case == 'edited')


class ReplacedModuleTest(unittest.TestCase):
    """The user put a link or a folder where an older release had its module (review of #1831)."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix='v3-replaced-module-')
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name).resolve()
        cls.env = isolated_env(cls.base / 'home')
        old = build_package(cls.base / 'old.zip', '3.0.0', cls.env)
        with zipfile.ZipFile(rewrite_zip(old, cls.base / 'older.zip', add_module)) as archive:
            archive.extractall(cls.base / 'older')
        cls.new = build_package(cls.base / 'new.zip', '3.0.1', cls.env)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=self.base))
        self.vault, self.state = self.root / 'Kasa', self.root / 'state'
        self.vault.mkdir()
        self.run_cli(self.base / 'older/scripts/install_v3.py', '--vault', self.vault, '--state', self.state)

    def run_cli(self, script, *args):
        result = run_python(script, args, self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.state / 'update-journal.json').exists())
        return json.loads(result.stdout)

    def update_and_back(self, kept, untouched):
        """update, rollback, update, uninstall: each ends whole, and `untouched()` holds after each."""
        for step in ('update', 'rollback', 'update'):
            result = self.run_cli(self.vault / 'beyin.py', step, *(('--package', self.new) if step == 'update' else ()))
            if step == 'update':
                self.assertEqual(result.get('preserved_excluded', []), kept)
            self.assertTrue(untouched(), step)
            self.run_cli(self.vault / 'beyin.py', 'doctor')
        self.run_cli(INSTALLER, '--vault', self.vault, '--state', self.state, '--uninstall')
        return untouched()

    @unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
    def test_a_link_in_the_place_of_a_withdrawn_module_is_the_users(self):
        # Out of the vault, the update stopped half way: the transaction refuses the target after the first writes.
        for name in ('elsewhere/m.py', 'Kasa/ortak/m.py', None):
            with self.subTest(name):
                self.setUp()
                path = self.vault / GONE
                target = self.root / (name or 'missing.py')
                if name:
                    target.parent.mkdir()
                    path.rename(target)
                else:
                    path.unlink()
                path.symlink_to(target)
                self.assertTrue(self.update_and_back([GONE], lambda: path.is_symlink() and (
                    target.read_bytes() == SOURCE if name else not target.exists())))

    @unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
    def test_a_linked_module_the_release_still_ships_is_not_withdrawn(self):
        # The plan names it by the link's target, so it looked withdrawn: the update deleted the link.
        path = self.vault / '.claude/scripts/beyin_v3_exclusions.py'
        target = self.vault / 'ortak/exclusions.py'
        target.parent.mkdir()
        path.rename(target)
        path.symlink_to(target)
        self.update_and_back([], lambda: path.is_symlink() and target.is_file())

    def test_a_folder_in_the_place_of_a_withdrawn_module_is_the_users(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                self.setUp()
                path = self.vault / GONE
                path.unlink()
                folder = self.root / 'elsewhere' if linked else path
                folder.mkdir()
                (folder / 'mine.txt').write_text('mine', encoding='utf-8')
                if linked and os.name == 'nt':
                    import _winapi
                    _winapi.CreateJunction(str(folder), str(path))
                elif linked:
                    path.symlink_to(folder, target_is_directory=True)
                self.assertTrue(self.update_and_back([GONE], lambda: (path / 'mine.txt').is_file()))

    def test_a_second_machine_of_a_synced_vault_removes_the_module_too(self):
        # Its install found the synced module in the vault and recorded those bytes as the user's own file.
        self.vault, self.state = self.root / 'second/Kasa', self.root / 'second/state'
        path = self.vault / GONE
        path.parent.mkdir(parents=True)
        path.write_bytes(SOURCE.replace(b'\n', b'\r\n'))
        self.run_cli(self.base / 'older/scripts/install_v3.py', '--vault', self.vault, '--state', self.state)
        self.assertIsNotNone(json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files'][GONE]['original'])
        result = self.run_cli(self.vault / 'beyin.py', 'update', '--package', self.new)
        self.assertEqual((result['removed'], path.exists()), ([GONE], False))
        self.run_cli(self.vault / 'beyin.py', 'rollback')
        self.assertEqual(path.read_bytes(), SOURCE)


if __name__ == '__main__':
    unittest.main()
