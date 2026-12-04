"""The .gitignore that MULTI-MACHINE.md recommends covers every file a fresh install writes."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from v3_package_helpers import inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / 'docs/v3/MULTI-MACHINE.md'
# Shared on purpose: the managed part is a marked region inside the user's own file.
USER_FILES = {'.gitignore', 'AGENTS.md', 'CLAUDE.md'}


def recommended_gitignore():
    text = DOC.read_text(encoding='utf-8')
    section = text.split('## Önerilen `.gitignore`', 1)[1]
    return section.split('```gitignore\n', 1)[1].split('```', 1)[0]


@unittest.skipUnless(shutil.which('git'), 'Git optional; executable unavailable')
class MultiMachineGitignoreTest(unittest.TestCase):
    def test_fresh_install_leaves_only_user_files_for_git(self):
        with tempfile.TemporaryDirectory(prefix='v3-multi-machine-') as tmp:
            root = Path(tmp)
            vault, state, home = root / 'vault', root / 'state', root / 'home'
            vault.mkdir()
            home.mkdir()
            env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'local'), PYTHONDONTWRITEBYTECODE='1')
            env = {k: v for k, v in env.items() if not k.startswith('GIT_')}
            result = install(str(vault), str(state), env)
            self.assertEqual(result.returncode, 0, result.stderr)
            (vault / '.gitignore').write_text(recommended_gitignore(), encoding='utf-8')
            subprocess.run(['git', 'init', '-q', str(vault)], env=env, check=True, timeout=10)
            listed = subprocess.run(['git', '-C', str(vault), '-c', 'core.quotepath=false',
                                     'ls-files', '--others', '--exclude-standard', '-z'],
                                    env=env, capture_output=True, text=True, encoding='utf-8',
                                    check=True, timeout=10).stdout
            untracked = {name for name in listed.split('\0') if name}
            # Note folders from the template are user content; installer files sit at the vault
            # root or under a client's dot folder.
            installed = {name for name in untracked if '/' not in name or name.startswith('.')}
            self.assertEqual(installed - USER_FILES, set())


if __name__ == '__main__':
    unittest.main()
