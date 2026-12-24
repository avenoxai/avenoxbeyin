"""Every engine module the package copies into a vault has a caller in the product (#1255)."""
import hashlib
import json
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
        def add_module(files):
            files['template/' + GONE] = SOURCE
            manifest = json.loads(files['manifest.json'])
            manifest['files']['template/' + GONE] = hashlib.sha256(SOURCE).hexdigest()
            files['manifest.json'] = json.dumps(manifest).encode()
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


if __name__ == '__main__':
    unittest.main()
