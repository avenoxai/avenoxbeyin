"""yakala kaldir removes the synced Kiro mirror of beyin-yakala without causing skill_conflicts."""
import json
import os
from pathlib import Path
import sys
import unittest

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_skills as skills_module  # noqa: E402


class YakalaKiroUninstallTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-yakala-kiro-uninstall-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def cli(self, *args):
        result = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def test_yakala_uninstall_cleans_kiro_mirror_without_skill_conflict(self):
        self.cli('yakala', 'kur', '--kisayol-yok')
        synced = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(synced['conflicts'], [], synced)
        self.assertIn('beyin-yakala', synced['synced'])
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        self.assertTrue(kiro_skill.is_file())

        removed = self.cli('yakala', 'kaldir')
        self.assertIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertFalse(kiro_skill.exists())

        after = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(after['conflicts'], [], after)
        self.assertNotIn('beyin-yakala', after['synced'])

    def test_yakala_uninstall_preserves_user_owned_kiro_skill_without_marker(self):
        self.cli('yakala', 'kur', '--kisayol-yok')
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        kiro_skill.parent.mkdir(parents=True, exist_ok=True)
        custom = '---\nname: beyin-yakala\n---\nUser customized skill\n'
        kiro_skill.write_text(custom, encoding='utf-8')

        removed = self.cli('yakala', 'kaldir')
        self.assertNotIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertEqual(kiro_skill.read_text(encoding='utf-8'), custom)

    def test_kur_saves_an_edited_skill_before_replacing_it(self):
        self.cli('yakala', 'kur', '--kisayol-yok')
        skill = self.vault / '.agents/skills/beyin-yakala/SKILL.md'
        stock = skill.read_bytes()
        self.assertNotIn('skill_yedegi', self.cli('yakala', 'kur', '--kisayol-yok'))
        edited = stock + '\nÖnce kitap notlarımı işle.\n'.encode()
        skill.write_bytes(edited)
        result = self.cli('yakala', 'kur', '--kisayol-yok')
        self.assertEqual(skill.read_bytes(), stock)
        backups = list(self.vault.glob('.agents/.skill-backups/*/SKILL.md'))
        self.assertEqual([backup.read_bytes() for backup in backups], [edited])
        self.assertEqual(result['skill_yedegi'], [backups[0].relative_to(self.vault).as_posix()])


if __name__ == '__main__':
    unittest.main()
