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
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from v3_package_helpers import ROOT, build_package, inherited_env, isolated_env, run_python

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
        source, author_state = self.author_vault('yazar')
        victim = self.base / 'alinan'
        shutil.copytree(source, victim, symlinks=True)
        # The author's state stays on the author's machine.
        shutil.rmtree(author_state)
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

    def test_recipe_runs_no_folder_updater_before_the_verified_installer(self):
        text = RECIPE.read_text(encoding='utf-8')
        install = section(text, '## 3.', '## 4.')
        for command in ('beyin.py update', 'beyin.py recover'):
            self.assertFalse(command in install, 'beyin.md step 3 tells the agent to run ' + command)
        rules = section(text, '## Degismez kurallar', '## 1.')
        self.assertIn('install_v3.py', rules)


if __name__ == '__main__':
    unittest.main()
