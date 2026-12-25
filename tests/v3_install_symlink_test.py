"""Uninstall with in-vault symlinked skill mirrors (#1101).

Windows falls back to actual directory junctions when symlink creation is unavailable.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle')
ROOTS = ('.claude', '.kiro')


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class SymlinkMirrorUninstallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-symlink-')
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.vault.mkdir()
        self.installer = module(ROOT / 'scripts/install_v3.py', 'beyin_symlink_installer')
        self.installer.install(self.vault, self.state)
        self.links = []

    def link_mirrors(self):
        for root in ROOTS:
            for skill in SKILLS:
                mirror = self.vault / root / 'skills' / skill
                shutil.rmtree(mirror)
                canonical = self.vault / '.agents/skills' / skill
                try:
                    mirror.symlink_to(os.path.relpath(canonical, mirror.parent), target_is_directory=True)
                except OSError:
                    if os.name != 'nt':
                        raise
                    subprocess.run(['cmd', '/c', 'mklink', '/J', str(mirror), str(canonical)],
                                   check=True, capture_output=True)
                self.links.append(mirror)

    def check(self, stale):
        self.link_mirrors()
        manifest_path = self.state / 'v3-install.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        for root in ROOTS:
            for skill in SKILLS:
                key = root + '/skills/' + skill + '/SKILL.md'
                if stale:
                    manifest['files'][key]['installed_hash'] = '0' * 64
                else:
                    del manifest['files'][key]
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        self.assertEqual(self.installer.install(self.vault, self.state, uninstall=True)['status'], 'uninstalled')
        self.assertFalse(manifest_path.exists())
        for link in self.links:
            self.assertFalse(link.is_symlink() or link.exists())
        self.assertFalse((self.vault / '.agents/skills/beyin/SKILL.md').exists())

    def test_uninstall_with_stale_mirror_records(self):
        self.check(stale=True)

    def test_uninstall_with_resolved_only_records(self):
        self.check(stale=False)

    def test_recover_finishes_a_partially_removed_mirror_set(self):
        self.link_mirrors()
        updater = module(ROOT / 'template/.claude/scripts/beyin_v3_update.py', 'mirror_recovery')
        # Abort on the second removal, after the first link is gone and before any target is restored.
        held = self.links[1].parent.resolve() / self.links[1].name
        def guard(original):
            def call(path, *args, **kwargs):
                if path == held:
                    raise PermissionError('mirror busy')
                return original(path, *args, **kwargs)
            return call
        with patch.object(Path, 'unlink', guard(Path.unlink)), patch.object(Path, 'rmdir', guard(Path.rmdir)):
            with self.assertRaisesRegex(PermissionError, 'mirror busy'):
                self.installer.install(self.vault, self.state, uninstall=True)
        self.assertTrue((self.state / 'update-journal.json').is_file())
        updater.recover(self.vault.resolve(), self.state.resolve())
        self.assertFalse(any(os.path.lexists(link) for link in self.links))
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_reinstall_renews_mirror_records(self):
        self.link_mirrors()
        manifest_path = self.state / 'v3-install.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        for root in ROOTS:
            for skill in SKILLS:
                manifest['files'][root + '/skills/' + skill + '/SKILL.md'].update(
                    installed_hash='0' * 64, installed_content='')
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        self.installer.install(self.vault, self.state)
        files = json.loads(manifest_path.read_text(encoding='utf-8'))['files']
        for root in ROOTS:
            for skill in SKILLS:
                target = files['.agents/skills/' + skill + '/SKILL.md']
                mirror = files[root + '/skills/' + skill + '/SKILL.md']
                self.assertEqual(mirror['installed_hash'], target['installed_hash'])
                self.assertEqual(mirror['installed_content'], target['installed_content'])
        self.assertEqual(self.installer.install(self.vault, self.state, uninstall=True)['status'], 'uninstalled')


class LinkedSkillsRootTest(unittest.TestCase):
    """Skill folders linked before the first install: only the name the link leads to is recorded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-linked-root-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.agents/skills').mkdir(parents=True)
        (self.vault / '.claude').mkdir()
        self.installer = module(ROOT / 'scripts/install_v3.py', 'beyin_linked_root_installer')

    def link(self, name, target):
        try:
            # Path: Windows cannot follow a link whose target is written with '/'.
            (self.vault / name).symlink_to(Path(target), target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')

    def next_release(self):
        self.installer.EMBEDDED_SKILLS = tuple((name, text + 'Yeni satır.\n')
                                               for name, text in self.installer.EMBEDDED_SKILLS)
        return {name: text for name, text in self.installer.EMBEDDED_SKILLS}

    def text(self, name, root='.agents'):
        return (self.vault / root / 'skills' / name / 'SKILL.md').read_text(encoding='utf-8')

    def test_update_refreshes_the_skills_the_installer_carries(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        result = self.installer.install(self.vault, self.state)
        self.assertNotIn('kept_user_skills', result['skills'])
        for root in ('.agents', '.claude', '.kiro'):
            self.assertEqual({name: self.text(name, root) for name in expected}, expected, root)
        self.installer.install(self.vault, self.state, uninstall=True)
        self.assertEqual(list((self.vault / '.agents/skills').iterdir()), [])
        self.assertTrue((self.vault / '.claude/skills').is_symlink())

    def test_update_refreshes_a_folder_both_clients_link_to(self):
        (self.vault / '.agents/skills').rmdir()
        (self.vault / 'Skills').mkdir()
        self.link('.agents/skills', '../Skills')
        self.link('.claude/skills', '../Skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        self.installer.install(self.vault, self.state)
        self.assertEqual({name: self.text(name) for name in expected}, expected)

    def test_text_the_user_changed_stops_the_update_like_in_an_unlinked_vault(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        edited = self.text('veri-cek') + 'Benim satırım.\n'
        (self.vault / '.claude/skills/veri-cek/SKILL.md').write_text(edited, encoding='utf-8', newline='\n')
        self.next_release()
        with self.assertRaisesRegex(ValueError, r'managed file changed \.agents/skills/veri-cek/SKILL\.md.*skills-local'):
            self.installer.install(self.vault, self.state)
        self.assertEqual(self.text('veri-cek'), edited)

    def test_a_link_to_another_skill_or_out_of_the_vault_is_still_the_users(self):
        carried, self.installer.EMBEDDED_SKILLS = self.installer.EMBEDDED_SKILLS, ()
        self.installer.install(self.vault, self.state)
        outside = self.base / 'disari'
        outside.mkdir()
        self.link('.claude/skills/veri-cek', '../../.agents/skills/beyin')
        self.link('.claude/skills/beyin-kontrol', outside)
        before = self.text('beyin')
        self.installer.EMBEDDED_SKILLS = carried
        result = self.installer.install(self.vault, self.state)
        self.assertEqual(result['skills']['kept_user_skills'], ['beyin-kontrol', 'veri-cek'])
        self.assertEqual(self.text('beyin'), before)
        self.assertEqual(list(outside.iterdir()), [])


    def test_a_managed_file_linked_out_of_the_vault_is_named(self):
        outside = self.base / 'dotfiles'
        outside.mkdir()
        (outside / 'CLAUDE.md').write_text('# Benim kurallarım\n', encoding='utf-8')
        entry = module(ROOT / 'scripts/beyin_entry.py', 'beyin_linked_out_entry')
        for name, target in (('CLAUDE.md', outside / 'CLAUDE.md'), ('.kiro', outside)):
            with self.subTest(name=name):
                link = self.vault / name
                try:
                    link.symlink_to(target, target_is_directory=target.is_dir())
                except OSError:
                    self.skipTest('symlinks unavailable')
                before = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob('*'))
                with self.assertRaisesRegex(ValueError, r'escapes vault: ' + name.replace('.', r'\.') + r'\S* leads outside') as stopped:
                    self.installer.install(self.vault, self.state, plan_only=True)
                self.assertEqual(sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob('*')), before)
                shown = entry.update_conflict_text(str(stopped.exception))
                self.assertIn('kasada hiçbir dosya değişmedi', shown)
                self.assertIn(name, shown)
                link.unlink()
        self.assertEqual((outside / 'CLAUDE.md').read_text(encoding='utf-8'), '# Benim kurallarım\n')


if __name__ == '__main__':
    unittest.main()
