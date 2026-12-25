import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_skills as skills


def _make_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'mklink /J failed: {proc.stdout} {proc.stderr}')


def _remove_junction(link: Path) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


@unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction test')
class SkillsJunctionEscapeTest(unittest.TestCase):
    def test_import_skill_rejects_nested_junction_without_copying_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            state = base / 'state'
            outside = base / 'outside'
            src = base / 'src' / 'sample-skill'
            vault.mkdir()
            state.mkdir()
            outside.mkdir()
            src.mkdir(parents=True)
            (src / 'SKILL.md').write_text('---\nname: sample-skill\n---\nhello\n', encoding='utf-8')
            (outside / 'secret.txt').write_text('OUTSIDE_SENTINEL', encoding='utf-8')
            junc = src / 'linked_out'
            _make_junction(junc, outside)
            try:
                with self.assertRaisesRegex(ValueError, 'symlink|junction|link'):
                    skills.import_skill(vault, state, src, mode='copy')

                copied = vault / '.agents' / 'skills' / 'sample-skill' / 'linked_out' / 'secret.txt'
                self.assertFalse(copied.exists())
            finally:
                _remove_junction(junc)

    def test_sync_skills_marks_nested_junction_as_conflict_and_does_not_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            state = base / 'state'
            outside = base / 'outside'
            skill_dir = vault / '.agents' / 'skills' / 'sample-skill'
            skill_dir.mkdir(parents=True)
            state.mkdir()
            outside.mkdir()
            (skill_dir / 'SKILL.md').write_text('---\nname: sample-skill\n---\nhello\n', encoding='utf-8')
            (outside / 'secret.txt').write_text('OUTSIDE_SENTINEL', encoding='utf-8')
            junc = skill_dir / 'linked_out'
            _make_junction(junc, outside)
            try:
                result = skills.sync_skills(vault, state, mode='copy')

                self.assertIn('sample-skill', result['conflicts'])
                self.assertNotIn('sample-skill', result['synced'])
                mirrored = vault / '.claude' / 'skills' / 'sample-skill' / 'linked_out' / 'secret.txt'
                self.assertFalse(mirrored.exists())
            finally:
                _remove_junction(junc)

    def test_relocate_parked_skips_junction(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = base / 'kasa-ornek'
            skills_root = vault / '.agents' / 'skills'
            outside = base / 'outside-backup'
            skills_root.mkdir(parents=True)
            outside.mkdir()
            (outside / 'data.txt').write_text('KEEP', encoding='utf-8')
            parked = skills_root / '.v3-backup-sample-123'
            _make_junction(parked, outside)
            try:
                moved, refused = skills._relocate_parked(skills_root, vault)

                self.assertEqual(moved, [])
                self.assertEqual(refused, [])
                self.assertTrue(os.path.lexists(parked))
            finally:
                _remove_junction(parked)


if __name__ == '__main__':
    unittest.main()
