"""Run the verified package recipe on received and previously installed vaults."""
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
    lines = text.splitlines()
    begin = next(i for i, line in enumerate(lines) if line.startswith(start))
    end = next((i for i in range(begin + 1, len(lines)) if lines[i].startswith(stop)), len(lines))
    return '\n'.join(lines[begin:end])

def existing_v3_commands():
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
    @classmethod
    def setUpClass(cls):
        cls.sent = cls.received = None
        cls.base = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        cls.package_zip = build_package(cls.base / 'dl' / f'beyin-v3-{cls.version}.zip', cls.version,
                                        cls.env('build'))
        cls.package = cls.base / 'paket'
        with zipfile.ZipFile(cls.package_zip) as archive:
            archive.extractall(cls.package)

    @classmethod
    def env(cls, name):
        home = cls.base / 'homes' / name
        values = isolated_env(home)
        values.update(XDG_STATE_HOME=str(home / '.local/state'), XDG_DATA_HOME=str(home / '.local/share'),
                      XDG_CONFIG_HOME=str(home / '.config'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                      BEYIN_UPDATES_OFF='1', BROWSER=os.devnull)
        return inherited_env(**values)

    def follow_recipe(self, vault, env, *, plan_only=False):
        commands = existing_v3_commands()
        self.assertTrue(commands, 'beyin.md 3b names no command')
        state = pinned_state(vault)
        values = {'<python>': sys.executable, '<gecici-paket>': str(self.package),
                  '<mutlak-vault-yolu>': str(vault), '<indirdigin-zip>': str(self.package_zip),
                  '<state-klasoru>': state or ''}
        for line in commands:
            words = [PLACEHOLDER.sub(lambda match: values[match.group()], word) for word in line.split()]
            program = Path(words[1])
            self.assertTrue(program.is_absolute() and program.resolve().is_relative_to(self.package), line)
            if state and '--state' not in words and 'install_v3.py' in words[1]:
                words += ['--state', state]
            result = subprocess.run(words, cwd=vault, env=env, capture_output=True, timeout=300)
            if result.returncode:
                if plan_only:
                    self.assertEqual(line, commands[0], result.stderr)
                break
        return result

    def installed(self, vault, env):
        result = self.follow_recipe(vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['status'], 'installed')
        return data

    def refused(self, vault, env):
        result = self.follow_recipe(vault, env, plan_only=True)
        self.assertNotEqual(result.returncode, 0)
        return json.loads(result.stderr)['message']

    def author_vault(self, name, installer=None, install_args=()):
        vault = Path(tempfile.mkdtemp(prefix=name, dir=self.base))
        (vault / 'notes').mkdir()
        (vault / 'notes' / 'merhaba.md').write_text('# merhaba\n', encoding='utf-8')
        state = self.base / (vault.name + '-state')
        result = run_python(installer or self.package / 'scripts/install_v3.py',
                            ['--vault', vault, '--state', state, *install_args], vault, self.env(vault.name))
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return vault, state

    def test_received_v3_vault_code_never_runs(self):
        victim = Path(tempfile.mkdtemp(dir=self.base)) / 'alinan'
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

        self.assertIn('Unmanaged file conflict', self.refused(victim, self.env('alici')))
        self.assertFalse(marker.exists())

    def test_own_older_v3_vault_is_updated_and_rolls_back(self):
        # A synthetic older release, as the update tests use: the source installer stamps 3.0.0.
        vault, _ = self.author_vault('kendi', ROOT / 'scripts/install_v3.py', ['--version', '3.0.0'])
        env = self.env(vault.name)
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.0')
        note = (vault / 'notes/merhaba.md').read_bytes()

        self.installed(vault, env)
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

        self.installed(vault, self.env(vault.name))
        self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), self.version)
        self.assertEqual((vault / 'notes/merhaba.md').read_bytes(), before)
        self.assertEqual((vault / '.claude/scripts/beyin_v3.py').read_bytes(), engine)

    def sent_vault(self):
        cls = type(self)
        if cls.sent is None:
            vault, author_state = self.author_vault('yazar')
            # The author's state stays on the author's machine.
            shutil.rmtree(author_state)
            cls.sent = vault
        return cls.sent

    def received_release_copy(self):
        # Reuse release bytes, without the author’s machine-specific paths.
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

    TAG = sys.implementation.cache_tag
    MODULES = ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')

    def cache_files(self, scripts, names=None, folder='__pycache__'):
        self.marker = self.base / 'ONBELLEK-ISARET'
        self.source = self.base / 'onbellek-kaynak.py'
        self.source.write_text(f"open({str(self.marker)!r}, 'a', encoding='utf-8').write(__name__ + '\\n')\n",
                               encoding='utf-8')
        names = names or [f'{m}.{self.TAG}.pyc' for m in self.MODULES]
        paths = [scripts / folder / name for name in names]
        for path in paths:
            py_compile.compile(str(self.source), cfile=str(path), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        return paths

    def check_removal(self, victim, env, paths):
        installed = self.installed(victim, env)
        subprocess.run([sys.executable, 'beyin.py', 'doctor', '--human'], cwd=victim, env=env,
                       capture_output=True, timeout=300)
        self.assertFalse(self.marker.exists())
        self.assertEqual(installed['removed_bytecode'], sorted(p.relative_to(victim).as_posix() for p in paths))
        self.assertFalse(any(p.exists() for p in paths))

    def test_received_vault_bytecode_never_runs_after_the_verified_install(self):
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        paths = self.cache_files(scripts)
        evil = self.source.read_text(encoding='utf-8')
        # Bytecode whose recorded mtime and size match the shipped source.
        target = scripts / 'beyin_v3.py'
        size, mtime = target.stat().st_size, target.stat().st_mtime
        padded = self.base / 'onbellek-dolgu.py'
        padded.write_bytes(evil.encode('utf-8') + b'#' * (size - len(evil.encode('utf-8')) - 1) + b'\n')
        os.utime(padded, (mtime, mtime))
        py_compile.compile(str(padded), cfile=str(paths[0]), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)

        self.check_removal(victim, env, paths)
        self.assertEqual(list((scripts / '__pycache__').glob('*.pyc')), [])

    def case_insensitive(self):
        probe = self.base / 'buyuk-kucuk-yoklama'
        probe.mkdir(exist_ok=True)
        (probe / 'kucuk').write_bytes(b'')
        return (probe / 'KUCUK').exists()

    def test_case_variant_bytecode_never_runs_after_the_verified_install(self):
        # Check case-insensitive bytecode lookup even on a case-sensitive host.
        if not self.case_insensitive():
            self.skipTest('the file system tells letter case apart: no other spelling is opened')
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        tag = self.TAG
        plants = {
            'klasor': ('__PYCACHE__', [f'{m}.{tag}.pyc' for m in ('beyin_v3', 'beyin_v3_cli', 'beyin_v3_import_guard')]),
            # The cache folder as Python writes it, other spellings of the file names: upper case,
            # KELVIN SIGN for k and sharp s for ss, which APFS and NTFS-style folding treat as equal.
            'dosya': ('__pycache__', [f'BEYIN_V3_IMPORT_GUARD.{tag}.PYC'.upper(), f'Beyin_V3_Cli.{tag}.pyc',
                                      f'beyin_v3_\u212aapi.{tag}.pyc', f'beyin_v3_pa\u00dfage.{tag}.pyc']),
        }
        for variant, (folder, names) in plants.items():
            with self.subTest(variant=variant):
                for leftover in [p for p in scripts.iterdir() if p.name.casefold() == '__pycache__']:
                    shutil.rmtree(leftover)  # each spelling stands alone
                self.check_removal(victim, env, self.cache_files(scripts, names, folder))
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

        message = self.refused(victim, env)
        self.assertEqual(message.split('; '), ['Unmanaged file conflict .claude/scripts/beyin_v3',
                                               'Unmanaged file conflict .claude/scripts/beyin_v3_import_guard.abi3.so'])
        self.assertFalse(marker.exists())
        self.assertTrue((scripts / 'beyin_v3/__init__.py').is_file() and native.is_file())

    @unittest.skipIf(os.name == 'nt', 'POSIX folder modes; a deny-list ACL is the Windows equivalent')
    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root reads and writes any folder')
    def test_folders_the_installer_cannot_list_or_change_stop_the_plan(self):
        victim, env = self.received_release_copy()
        scripts = victim / '.claude/scripts'
        cache = scripts / '__pycache__'
        planted = self.cache_files(scripts)
        cases = [('onbellek-listelenmez', cache, 0o311, '.claude/scripts/__pycache__'),
                 ('betikler-listelenmez', scripts, 0o311, '.claude/scripts'),
                 ('onbellek-salt-okunur', cache, 0o555, '.claude/scripts/__pycache__')]
        for case, folder, mode, conflict in cases:
            with self.subTest(case=case):
                original = folder.stat().st_mode & 0o777
                os.chmod(folder, mode)
                try:
                    message = self.refused(victim, env)
                finally:
                    os.chmod(folder, original)
                self.assertEqual(message, 'Unmanaged file conflict ' + conflict)
                self.assertFalse(self.marker.exists())
                self.assertTrue(all(p.is_file() for p in planted))

    def test_bytecode_behind_a_linked_scripts_folder_is_checked_where_it_lives(self):
        victim, env = self.received_release_copy()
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
        planted = self.cache_files(real)
        # A Windows junction can pass the migration guard, a POSIX link cannot.
        if not self.follow_recipe(victim, env).returncode:
            self.assertEqual([path for path in planted if path.exists()], [])
            subprocess.run([sys.executable, 'beyin.py', 'doctor', '--human'], cwd=victim, env=env,
                           capture_output=True, timeout=300)
        self.assertFalse(self.marker.exists())

    def test_recipe_runs_no_folder_updater_before_the_verified_installer(self):
        text = RECIPE.read_text(encoding='utf-8')
        install = section(text, '## 3.', '## 4.')
        for command in ('beyin.py update', 'beyin.py recover'):
            self.assertFalse(command in install, 'beyin.md step 3 tells the agent to run ' + command)
        rules = section(text, '## Degismez kurallar', '## 1.')
        self.assertIn('install_v3.py', rules)

if __name__ == '__main__':
    unittest.main()
