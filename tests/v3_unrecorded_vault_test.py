"""A vault installed elsewhere whose state is gone (#1148): the steps in docs/v3/MULTI-MACHINE.md.

The installer refuses files it has no record of. Moving exactly the files it lists out of the
vault and running it again must be enough, without touching a note or losing an edited file."""
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

from v3_package_helpers import INSTALLER, ROOT, isolated_env, run_python, snapshot

VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip()
SKILL = '.agents/skills/beyin/SKILL.md'
OLD_ENGINE = '.claude/scripts/beyin_v3_hook.py'


class UnrecordedVaultTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-unrecorded-')
        self.addCleanup(temp.cleanup)
        # Windows TEMP may use an 8.3 alias; the installer persists resolved paths.
        self.root = Path(temp.name).resolve()
        self.env = isolated_env(self.root / 'home')
        self.other = self.root / 'other machine/vault'
        self.other.mkdir(parents=True)
        (self.other / 'Müşteri.md').write_text('Sentetik not.\n', encoding='utf-8', newline='\n')
        self.install(self.other, 'other state')
        self.vault = self.root / 'here/vault'
        shutil.copytree(self.other, self.vault, symlinks=True)

    def run_installer(self, vault, state, *arguments):
        return run_python(INSTALLER, ['--vault', vault, '--state', self.root / state, '--version', VERSION, *arguments],
                          ROOT, self.env)

    def install(self, vault, state):
        result = self.run_installer(vault, state)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_moving_the_listed_files_out_is_enough(self):
        # One user edit and one engine file of another release, besides the files that pin paths.
        for name, line in ((SKILL, '\nKullanıcının kendi satırı\n'), (OLD_ENGINE, '# another release\n')):
            path = self.vault / name
            path.write_bytes(path.read_bytes() + line.encode('utf-8'))
        edited, before = (self.vault / SKILL).read_bytes(), snapshot(self.vault)
        plan = self.run_installer(self.vault, 'state here', '--plan')
        self.assertEqual(plan.returncode, 1, plan.stdout)
        self.assertEqual(snapshot(self.vault), before)
        listed = re.findall(r'Unmanaged file conflict (.+?)(?:; |$)', json.loads(plan.stderr)['message'])
        self.assertLessEqual({'.beyin-runtime.json', '.omp/hooks/pre/beyin-v3.ts', SKILL, OLD_ENGINE}, set(listed))
        aside = self.root / 'aside'
        for name in listed:
            (aside / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.vault / name, aside / name)
        self.assertEqual(self.install(self.vault, 'state here')['status'], 'installed')
        self.assertEqual((self.vault / 'Müşteri.md').read_text(encoding='utf-8'), 'Sentetik not.\n')
        self.assertEqual((aside / SKILL).read_bytes(), edited)
        self.assertNotIn(b'# another release', (self.vault / OLD_ENGINE).read_bytes())
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(json.loads(doctor.stdout)['hook_paths']['status'], 'ok', doctor.stdout)
        # Nothing the installer wrote still names the other machine's vault or state.
        old = (str(self.other), str(self.root / 'other state'))
        for name in listed:
            text = (self.vault / name).read_text(encoding='utf-8')
            self.assertFalse(any(path in text or json.dumps(path)[1:-1] in text for path in old), name)


if __name__ == '__main__':
    unittest.main()
