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


if __name__ == '__main__':
    unittest.main()
