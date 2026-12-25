"""doctor names a shared skill whose copies have not caught up with the last edit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]


class SkillCopiesBehindTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'; self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state)], capture_output=True, env=inherited_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.shared = self.write('.agents', 'ilk')

    def write(self, side, text, name='ornek'):
        path = self.vault / side / 'skills' / name / 'SKILL.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\nname: ' + name + '\ndescription: Deneme.\n---\n' + text + '\n', encoding='utf-8', newline='\n')
        return path

    def cli(self, *args):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], cwd=self.vault,
                              capture_output=True, env=inherited_env())
        return done.stdout.decode('utf-8')

    def mirror(self):
        # Copies on every system: a link (the POSIX default) can never fall behind.
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts')); self.addCleanup(sys.path.pop, 0)
        import beyin_v3_skills
        self.assertEqual(beyin_v3_skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])

    def doctor(self):
        return json.loads(self.cli('doctor'))

    def test_edit_is_named_until_the_copies_catch_up(self):
        self.mirror()
        before = self.doctor()
        self.assertEqual(before['skill_copies_behind'], [])
        self.write('.agents', 'ikinci')
        self.cli('sync')  # Notes only; it leaves the copies to the mirroring step.
        copy = self.vault / '.claude/skills/ornek/SKILL.md'
        self.assertIn('ilk', copy.read_text(encoding='utf-8'))
        result = self.doctor()
        self.assertEqual(result['skill_copies_behind'], ['ornek'])
        self.assertEqual((result['status'], result['skill_conflicts']), (before['status'], []))
        human = self.cli('doctor', '--human')
        self.assertIn('Kopyası geride kalan beceriler (bilgi): ornek.', human)
        self.assertIn('beyin.py skill-sync', human)
        self.assertIn('ilk', copy.read_text(encoding='utf-8'))  # doctor only looks
        self.cli('skill-sync')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
        self.assertNotIn('Kopyası geride', self.cli('doctor', '--human'))

    def test_new_skill_without_copies_is_named(self):
        self.mirror()
        self.write('.agents', 'yeni', name='baska')
        self.assertEqual(self.doctor()['skill_copies_behind'], ['baska'])

    def test_two_sided_edit_is_left_to_conflict_reporting(self):
        self.mirror()
        self.write('.agents', 'bir'); self.write('.claude', 'iki')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])

    def test_switched_off_mirroring_is_not_reported(self):
        self.mirror()
        self.write('.agents', 'ikinci')
        (self.vault / '.beyin-parts.json').write_text(json.dumps({'version': 1, 'parts': {'jobs/skill-mirror': 'off'}}), encoding='utf-8')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])


if __name__ == '__main__':
    unittest.main()
