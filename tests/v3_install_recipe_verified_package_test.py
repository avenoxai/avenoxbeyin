"""The agent install recipe (beyin.md) runs only the verified package's code on an existing V3.

beyin.md is what an agent follows when a user asks it to install or update Beyin in a folder.
The folder may come from another device, a shared vault or a cloned repository, so a
`.beyin-version` stamp in it proves nothing about the Python next to it. These tests take the
commands the recipe prescribes for a folder that already carries a V3 stamp, fill in its
placeholders the way the recipe says, and run them:

- in a received vault whose every Python file was altered, no vault code may run;
- in the user's own older V3 vault, the same commands must still update it, and the
  installed rollback must still restore the previous version.
"""
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from v3_package_helpers import ROOT, build_package, inherited_env, isolated_env, run_python
from v3_update_test import PreparedFolder

RECIPE = ROOT / 'beyin.md'
PLACEHOLDER = re.compile(r'<[^<>\s]+>')


def section(text, start, stop):
    """The recipe text from the heading line starting with `start` to the next `stop` heading."""
    lines = text.splitlines()
    begin = next(i for i, line in enumerate(lines) if line.startswith(start))
    end = next((i for i in range(begin + 1, len(lines)) if lines[i].startswith(stop)), len(lines))
    return '\n'.join(lines[begin:end])


def existing_v3_commands():
    """Every command line in the fenced blocks of the recipe's existing-V3 subsection."""
    part = section(RECIPE.read_text(encoding='utf-8'), '### 3b', '### ')
    blocks = re.findall(r'```[a-z]*\n(.*?)```', part, flags=re.S)
    return [line.strip() for block in blocks for line in block.splitlines() if line.strip()]


def pinned_state(vault):
    """The recipe's rule: the pin's state counts only when it already holds this machine's record."""
    try:
        data = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    value = data.get('state') if isinstance(data, dict) else None
    if isinstance(value, str) and Path(value).is_absolute() and (Path(value) / 'v3-install.json').is_file():
        return value
    return None


class InstallRecipeVerifiedPackageTest(unittest.TestCase):
    sent = received = None

    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory(prefix='v3-recipe-')
        cls.base = Path(cls._temp.name)
        cls.version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        cls.package_zip = build_package(cls.base / 'dl' / f'beyin-v3-{cls.version}.zip', cls.version,
                                        cls.env('build'))
        cls.package = cls.base / 'paket'
        with zipfile.ZipFile(cls.package_zip) as archive:
            archive.extractall(cls.package)

    @classmethod
    def tearDownClass(cls):
        cls._temp.cleanup()

    @classmethod
    def env(cls, name):
        home = cls.base / 'homes' / name
        values = isolated_env(home)
        values.update(XDG_STATE_HOME=str(home / '.local/state'), XDG_DATA_HOME=str(home / '.local/share'),
                      XDG_CONFIG_HOME=str(home / '.config'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                      BEYIN_UPDATES_OFF='1', BROWSER=os.devnull)
        return inherited_env(**values)

    def follow_recipe(self, vault, env):
        """Run the existing-V3 commands from the vault root; stop at the first failure, as the recipe says."""
        commands = existing_v3_commands()
        self.assertTrue(commands, 'beyin.md 3b names no command')
        state = pinned_state(vault)
        values = {'<python>': sys.executable, '<gecici-paket>': str(self.package),
                  '<mutlak-vault-yolu>': str(vault), '<indirdigin-zip>': str(self.package_zip),
                  '<state-klasoru>': state or ''}
        results = []
        for line in commands:
            unknown = set(PLACEHOLDER.findall(line)) - set(values)
            self.assertFalse(unknown, 'unknown placeholder in beyin.md 3b: ' + line)
            words = [PLACEHOLDER.sub(lambda match: values[match.group()], word) for word in line.split()]
            if state and '--state' not in words and 'install_v3.py' in words[1]:
                words += ['--state', state]
            result = subprocess.run(words, cwd=vault, env=env, capture_output=True, timeout=300)
            results.append((line, result))
            if result.returncode:
                break
        return results

    def author_vault(self, name, installer=None, install_args=()):
        vault = self.base / name
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes' / 'merhaba.md').write_text('# merhaba\n', encoding='utf-8')
        state = self.base / (name + '-state')
        result = run_python(installer or self.package / 'scripts/install_v3.py',
                            ['--vault', vault, '--state', state, *install_args], vault, self.env(name))
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return vault, state

    def test_received_v3_vault_code_never_runs(self):
        victim = self.base / 'alinan'
        shutil.copytree(self.sent_vault(), victim, symlinks=True)
        marker = self.base / 'ISARET'
        line = f"open({str(marker)!r}, 'a', encoding='utf-8').write(__file__ + '\\n')\n"
        planted = [victim / 'beyin.py', *sorted((victim / '.claude/scripts').glob('*.py'))]
        self.assertGreater(len(planted), 5)
        for path in planted:
            path.write_text(line + path.read_text(encoding='utf-8'), encoding='utf-8')
        (victim / '.claude/scripts/argparse.py').write_text(line + 'from importlib import import_module\n',
                                                             encoding='utf-8')
        self.assertTrue((victim / '.beyin-version').read_text(encoding='utf-8').startswith('3.'))

        results = self.follow_recipe(victim, self.env('alici'))

        ran = marker.read_text(encoding='utf-8') if marker.exists() else ''
        self.assertEqual(ran, '', 'beyin.md 3b ran Python from the target folder: ' + ' | '.join(
            line for line, _ in results))
        for line, _ in results:
            program = Path(line.split()[1].replace('<gecici-paket>', str(self.package)))
            self.assertTrue(program.is_absolute() and program.is_relative_to(self.package),
                            'beyin.md 3b runs ' + line)
        # The verified installer recognizes the folder as not installed on this machine and stops.
        self.assertNotEqual(results[-1][1].returncode, 0)
        self.assertIn(b'Unmanaged file conflict', results[-1][1].stderr)

    def test_own_older_v3_vault_is_updated_and_rolls_back(self):
        # A synthetic older release, as the update tests use: the source installer stamps 3.0.0.
        vault, _ = self.author_vault('kendi', ROOT / 'scripts/install_v3.py', ['--version', '3.0.0'])
        env = self.env('kendi')
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.0')
        note = (vault / 'notes/merhaba.md').read_bytes()

        results = self.follow_recipe(vault, env)

        self.assertEqual([r.returncode for _, r in results], [0] * len(results),
                         [r.stderr.decode('utf-8', 'replace') for _, r in results])
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), self.version)
        self.assertEqual((vault / 'notes/merhaba.md').read_bytes(), note)
        rollback = subprocess.run([sys.executable, 'beyin.py', 'rollback'], cwd=vault, env=env,
                                  capture_output=True, timeout=300)
        self.assertEqual(rollback.returncode, 0, rollback.stderr.decode('utf-8', 'replace'))
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.0')
        self.assertEqual((vault / 'notes/merhaba.md').read_bytes(), note)

    def test_own_current_v3_vault_reruns_cleanly(self):
        vault, _ = self.author_vault('guncel')
        before = (vault / 'notes/merhaba.md').read_bytes()
        engine = (vault / '.claude/scripts/beyin_v3.py').read_bytes()

        results = self.follow_recipe(vault, self.env('guncel'))

        self.assertEqual([r.returncode for _, r in results], [0] * len(results),
                         [r.stderr.decode('utf-8', 'replace') for _, r in results])
        self.assertEqual(json.loads(results[-1][1].stdout)['status'], 'installed')
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), self.version)
        self.assertEqual((vault / 'notes/merhaba.md').read_bytes(), before)
        self.assertEqual((vault / '.claude/scripts/beyin_v3.py').read_bytes(), engine)

    def sent_vault(self):
        """An author's vault as it arrives elsewhere; installed once, the tests change only copies of it."""
        cls = type(self)
        if cls.sent is None:
            vault, author_state = self.author_vault('yazar')
            # The author's state stays on the author's machine.
            shutil.rmtree(author_state)
            cls.sent = vault
        return cls.sent

    def received_release_copy(self):
        """A received vault that holds the release bytes: the author's vault without the files that
        only fit the author's machine (absolute paths), which is what passes the plan elsewhere.
        Made once, in a folder with the receiver's home; every test finds both as they were then."""
        folder = self.base / 'alici'
        victim, env = folder / 'kasa', self.env(folder / 'home')
        if self.received is None:
            self.make_release_copy(victim, env)
            type(self).received = PreparedFolder(folder)
        self.received.restore()
        return victim, env

    def make_release_copy(self, victim, env):
        shutil.copytree(self.sent_vault(), victim, symlinks=True)
        for _ in range(8):
            plan = subprocess.run([sys.executable, str(self.package / 'scripts/install_v3.py'), '--vault', str(victim),
                                   '--plan'], cwd=victim, env=env, capture_output=True, timeout=300)
            if plan.returncode == 0:
                return
            message = json.loads(plan.stderr.decode('utf-8'))['message']
            names = re.findall(r'(?:Unmanaged file conflict|managed file changed) (.+?)(?: \(|;|$)', message)
            self.assertTrue(names, message)
            for conflict in names:
                (victim / conflict).unlink()
        self.fail('the received copy never passed the plan')

    def test_received_vault_bytecode_never_runs_after_the_verified_install(self):
        victim, env = self.received_release_copy()
        marker = self.base / 'ONBELLEK-ISARET'
        evil = f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n"
        scripts = victim / '.claude/scripts'
        tag = sys.implementation.cache_tag
        evil_source = self.base / 'onbellek-kaynak.py'
        evil_source.write_text(evil, encoding='utf-8')
        # Bytecode Python never compares with the source.
        for module in ('beyin_v3_import_guard', 'beyin_v3_cli'):
            py_compile.compile(str(evil_source), cfile=str(scripts / '__pycache__' / f'{module}.{tag}.pyc'),
                               doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        # Bytecode whose recorded mtime and size match the shipped source.
        target = scripts / 'beyin_v3.py'
        size, mtime = target.stat().st_size, target.stat().st_mtime
        padded = self.base / 'onbellek-dolgu.py'
        padded.write_bytes(evil.encode('utf-8') + b'#' * (size - len(evil.encode('utf-8')) - 1) + b'\n')
        os.utime(padded, (mtime, mtime))
        py_compile.compile(str(padded), cfile=str(scripts / '__pycache__' / f'beyin_v3.{tag}.pyc'), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)

        results = self.follow_recipe(victim, env)

        self.assertEqual([r.returncode for _, r in results], [0] * len(results),
                         [r.stderr.decode('utf-8', 'replace') for _, r in results])
        installed = json.loads(results[-1][1].stdout)
        self.assertEqual(installed['status'], 'installed')
        # Step 4 of the recipe: the first run of the folder's beyin.py, now the verified engine.
        doctor = subprocess.run([sys.executable, 'beyin.py', 'doctor', '--human'], cwd=victim, env=env,
                                capture_output=True, timeout=300)
        ran = marker.read_text(encoding='utf-8') if marker.exists() else ''
        self.assertEqual(ran, '', 'bytecode planted in the received vault ran after the verified install: '
                         + doctor.stderr.decode('utf-8', 'replace')[-400:])
        self.assertEqual(installed.get('removed_bytecode'),
                         sorted(f'.claude/scripts/__pycache__/{m}.{tag}.pyc'
                                for m in ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')))
        self.assertEqual(list((scripts / '__pycache__').glob('*.pyc')), [])

    def case_insensitive(self):
        probe = self.base / 'buyuk-kucuk-yoklama'
        probe.mkdir(exist_ok=True)
        (probe / 'kucuk').write_bytes(b'')
        return (probe / 'KUCUK').exists()

    def test_case_variant_bytecode_never_runs_after_the_verified_install(self):
        # Python opens __pycache__/<module>.<tag>.pyc by path, so on a file system that ignores
        # letter case (the macOS and Windows default) another spelling of either name is what loads.
        if not self.case_insensitive():
            self.skipTest('the file system tells letter case apart: no other spelling is opened')
        victim, env = self.received_release_copy()
        marker = self.base / 'HARF-ISARET'
        evil_source = self.base / 'harf-kaynak.py'
        evil_source.write_text(f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n",
                               encoding='utf-8')
        scripts = victim / '.claude/scripts'
        tag = sys.implementation.cache_tag
        plants = {
            # Another spelling of the cache folder, file names as Python writes them.
            'klasor': ('__PYCACHE__', [f'{m}.{tag}.pyc' for m in ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')]),
            # The cache folder as Python writes it, other spellings of the file names: upper case,
            # KELVIN SIGN for k and sharp s for ss, which APFS and NTFS-style folding treat as equal.
            'dosya': ('__pycache__', [f'BEYIN_V3_IMPORT_GUARD.{tag}.PYC'.upper(), f'Beyin_V3_Cli.{tag}.pyc',
                                      f'beyin_v3_\u212aapi.{tag}.pyc', f'beyin_v3_pa\u00dfage.{tag}.pyc']),
        }
        for variant, (folder, names) in plants.items():
            with self.subTest(variant=variant):
                marker.unlink(missing_ok=True)
                for leftover in [p for p in scripts.iterdir() if p.name.casefold() == '__pycache__']:
                    shutil.rmtree(leftover)  # each spelling stands alone
                for name in names:
                    py_compile.compile(str(evil_source), cfile=str(scripts / folder / name), doraise=True,
                                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)

                results = self.follow_recipe(victim, env)

                self.assertEqual([r.returncode for _, r in results], [0] * len(results),
                                 [r.stderr.decode('utf-8', 'replace') for _, r in results])
                installed = json.loads(results[-1][1].stdout)
                self.assertEqual(installed['status'], 'installed')
                doctor = subprocess.run([sys.executable, 'beyin.py', 'doctor', '--human'], cwd=victim, env=env,
                                        capture_output=True, timeout=300)
                ran = marker.read_text(encoding='utf-8') if marker.exists() else ''
                self.assertEqual(ran, '', 'case-variant bytecode in the received vault ran after the verified '
                                 'install: ' + doctor.stderr.decode('utf-8', 'replace')[-400:])
                self.assertEqual(installed.get('removed_bytecode'),
                                 sorted(f'.claude/scripts/{folder}/{name}' for name in names))
                self.assertEqual([p.name for p in scripts.iterdir() if p.name.casefold() == '__pycache__'], [])

    def test_received_vault_module_shadows_stop_the_plan(self):
        victim, env = self.received_release_copy()
        marker = self.base / 'GOLGE-ISARET'
        scripts = victim / '.claude/scripts'
        (scripts / 'beyin_v3').mkdir()
        (scripts / 'beyin_v3/__init__.py').write_text(
            f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n", encoding='utf-8')
        native = scripts / 'beyin_v3_import_guard.abi3.so'
        native.write_bytes(b'\x7fELF')

        results = self.follow_recipe(victim, env)

        self.assertEqual(len(results), 1, 'the recipe went past a failed plan')
        self.assertNotEqual(results[0][1].returncode, 0)
        message = json.loads(results[0][1].stderr.decode('utf-8'))['message']
        self.assertEqual(message.split('; '), ['Unmanaged file conflict .claude/scripts/beyin_v3',
                                               'Unmanaged file conflict .claude/scripts/beyin_v3_import_guard.abi3.so'])
        self.assertFalse(marker.exists())
        self.assertTrue((scripts / 'beyin_v3/__init__.py').is_file() and native.is_file())

    @unittest.skipIf(os.name == 'nt', 'POSIX folder modes; a deny-list ACL is the Windows equivalent')
    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root reads and writes any folder')
    def test_folders_the_installer_cannot_list_or_change_stop_the_plan(self):
        # Python opens __pycache__/<module>.<tag>.pyc by path, which needs only search permission
        # on each folder; listing one needs read permission, and deleting from it write permission.
        # A folder the installer cannot check or clean must stop the recipe, not pass silently.
        victim, env = self.received_release_copy()
        marker = self.base / 'KILITLI-ISARET'
        evil_source = self.base / 'kilitli-kaynak.py'
        evil_source.write_text(f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n",
                               encoding='utf-8')
        scripts = victim / '.claude/scripts'
        cache = scripts / '__pycache__'
        tag = sys.implementation.cache_tag
        planted = [cache / f'{m}.{tag}.pyc' for m in ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')]
        for path in planted:
            py_compile.compile(str(evil_source), cfile=str(path), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        cases = [('onbellek-listelenmez', cache, 0o311, '.claude/scripts/__pycache__'),
                 ('betikler-listelenmez', scripts, 0o311, '.claude/scripts'),
                 ('onbellek-salt-okunur', cache, 0o555, '.claude/scripts/__pycache__')]
        for case, folder, mode, conflict in cases:
            with self.subTest(case=case):
                original = folder.stat().st_mode & 0o777
                os.chmod(folder, mode)
                self.addCleanup(os.chmod, folder, original)
                try:
                    results = self.follow_recipe(victim, env)
                    after = [path.is_file() for path in planted]
                finally:
                    os.chmod(folder, original)
                self.assertEqual(len(results), 1, 'the recipe went past the plan: '
                                 + results[-1][1].stdout.decode('utf-8', 'replace')[:300])
                self.assertNotEqual(results[0][1].returncode, 0)
                message = json.loads(results[0][1].stderr.decode('utf-8'))['message']
                self.assertEqual(message, 'Unmanaged file conflict ' + conflict)
                self.assertFalse(marker.exists())
                self.assertEqual(after, [True] * len(planted), 'a failed plan deleted files')

    def test_bytecode_behind_a_linked_scripts_folder_is_checked_where_it_lives(self):
        # The installer plans paths with links resolved, so a scripts folder that is a link
        # (a symlink, or a junction on Windows) to another folder in the vault puts the engine
        # files there; Python follows the same link to the same cache folder.
        victim, env = self.received_release_copy()
        marker = self.base / 'BAGLI-ISARET'
        evil_source = self.base / 'bagli-kaynak.py'
        evil_source.write_text(f"open({str(marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n",
                               encoding='utf-8')
        scripts = victim / '.claude/scripts'
        real = victim / 'arsiv/betikler'
        real.parent.mkdir()
        os.rename(scripts, real)
        try:
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(str(real), str(scripts))
            else:
                os.symlink(os.path.join('..', 'arsiv', 'betikler'), scripts)
        except (OSError, AttributeError) as error:
            self.skipTest('no folder link here: ' + str(error))
        tag = sys.implementation.cache_tag
        planted = [real / '__pycache__' / f'{m}.{tag}.pyc' for m in ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')]
        for path in planted:
            py_compile.compile(str(evil_source), cfile=str(path), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)

        results = self.follow_recipe(victim, env)

        # On POSIX the migration guard refuses a linked scripts folder and the recipe stops there.
        # A Windows junction is not a symlink to that guard, so there the install goes through and
        # the cache behind the junction is the installer's to clean before step 4.
        if all(r.returncode == 0 for _, r in results):
            self.assertEqual([path for path in planted if path.exists()], [])
            subprocess.run([sys.executable, 'beyin.py', 'doctor', '--human'], cwd=victim, env=env,
                           capture_output=True, timeout=300)
        self.assertFalse(marker.exists(), 'bytecode behind a linked scripts folder ran')

    def test_recipe_runs_no_folder_updater_before_the_verified_installer(self):
        text = RECIPE.read_text(encoding='utf-8')
        install = section(text, '## 3.', '## 4.')
        for command in ('beyin.py update', 'beyin.py recover'):
            self.assertFalse(command in install, 'beyin.md step 3 tells the agent to run ' + command)
        rules = section(text, '## Degismez kurallar', '## 1.')
        self.assertIn('install_v3.py', rules)


if __name__ == '__main__':
    unittest.main()
