"""Uninstall with in-vault symlinked skill mirrors (#1101).

Without symlink privilege (Windows) the links are junctions that the patched
Path.is_symlink/unlink treat as symlinks, so the same code path runs everywhere.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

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
        self.links, self.junctions = [], set()
        real, unlink, junctions = Path.is_symlink, Path.unlink, self.junctions

        def is_symlink(path):
            return (path in junctions and os.path.lexists(path)) or real(path)

        def remove(path, *args, **kw):
            return os.rmdir(path) if path in junctions else unlink(path, *args, **kw)
        for name, replacement in (('is_symlink', is_symlink), ('unlink', remove)):
            patcher = mock.patch.object(Path, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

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
                    self.junctions.add(mirror)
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
