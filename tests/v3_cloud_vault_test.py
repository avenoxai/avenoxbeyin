"""A vault inside OneDrive, Dropbox, iCloud or Google Drive on Windows works like any other one."""
import importlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from cloud_folder import ATTRIBUTE, JUNCTION_TAG, SYMLINK_TAG, cloud_python
from v3_package_helpers import INSTALLER, ScratchDirectory, isolated_env

SESSION = '1234567890abcdef12345678'


def details(mode, attributes=ATTRIBUTE, tag=0):
    return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag, st_nlink=1, st_size=1)


class LinkTest(unittest.TestCase):
    """The one difference between a link and a file of such a service is the tag."""

    def test_only_a_link_counts_as_a_link(self):
        for module, name in (('beyin_v3_hook_main', '_is_link_or_reparse'), ('beyin_v3_recap', '_is_link_or_reparse'),
                             ('beyin_v3_yakala', '_is_link')):
            is_link = getattr(importlib.import_module(module), name)
            with self.subTest(module=module):
                self.assertFalse(is_link(details(stat.S_IFREG | 0o644)))
                self.assertFalse(is_link(details(stat.S_IFDIR | 0o755)))
                self.assertTrue(is_link(details(stat.S_IFDIR | 0o755, tag=JUNCTION_TAG)))
                self.assertTrue(is_link(details(stat.S_IFLNK | 0o777, tag=SYMLINK_TAG)))


@unittest.skipUnless(sys.platform == 'linux', 'the simulation reads /proc and needs symlinks')
class CloudVaultTest(unittest.TestCase):
    def cloud(self, mode):
        tmp = ScratchDirectory(prefix='v3-cloud-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = self.base / 'OneDrive - Örnek Şirketi/Belgeler/Beyin'
        self.vault.mkdir(parents=True)
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        self.python = cloud_python(self.base / 'python', self.vault.parents[1], mode)
        self.write('knowledge/bahçe.md', '# Bahçe\n\nSardunya güneş ister.\n')
        self.run_script(INSTALLER, '--vault', self.vault, '--state', self.state)

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def run_script(self, script, *args, payload=None, code=0):
        done = subprocess.run([self.python, '-I', str(script), *map(str, args)], cwd=self.vault, env=self.env,
                              input=json.dumps(payload or {}).encode(), capture_output=True, timeout=300)
        self.assertEqual(done.returncode, code, (args, done.stdout.decode(), done.stderr.decode()))
        return done.stdout.decode() + done.stderr.decode()

    def beyin(self, *args, **options):
        return self.run_script(self.vault / 'beyin.py', *args, **options)

    def note_edit(self, name, old, new, sha256=None, **options):
        sha256 = sha256 or json.loads(self.beyin('note-read', name))['sha256']
        return self.beyin('note-edit', '--file', '-', **options,
                          payload={'source': name, 'expected_sha256': sha256, 'edits': [{'old': old, 'new': new}]})

    def checkpoint(self, body, step):
        return json.loads(self.beyin('checkpoint', '--session', SESSION, '--file', '-', payload={
            'card': {'label': 'oturum', 'body': body}, 'threads': [{'heading': 'Bahçe', 'next_step': step}]}))

    def in_vault_module(self, code):
        """What `code` prints with Beyin's modules on the path, under the simulated service."""
        start = f'import sys; sys.path.insert(0, {str(self.vault / ".claude/scripts")!r}); from pathlib import Path; '
        start += f'vault, state = Path({str(self.vault)!r}), Path({str(self.state)!r}); '
        done = subprocess.run([self.python, '-I', '-c', start + code], env=self.env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        return done.stdout.decode()

    def ordinary_day(self):
        self.note_edit('knowledge/bahçe.md', 'güneş', 'bol güneş')
        self.assertIn('bol güneş', (self.vault / 'knowledge/bahçe.md').read_text(encoding='utf-8'))
        for body, step in (('Sardunya konuşuldu.', 'saksı al'), ('Toprak seçildi.', 'toprak al')):
            self.assertEqual(self.checkpoint(body, step)['status'], 'succeeded')
        companion = next(self.vault.glob('*850-Companion'))
        self.assertIn('Toprak seçildi.', (companion / 'Last-Session.md').read_text(encoding='utf-8'))
        self.assertIn('toprak al', (companion / 'Threads.md').read_text(encoding='utf-8'))
        self.assertNotIn('kontrol edilemedi', self.beyin('recap', '--human'))
        self.assertIn('"active_threads": 1', self.beyin('triage'))
        shown = self.in_vault_module('import json, beyin_v3_web as w; print(json.dumps(w.Core(vault, state).inventory()))')
        self.assertIn('Core.md', shown)

    def test_an_ordinary_day_in_onedrive(self):
        self.cloud('onedrive')
        self.ordinary_day()

    def test_an_ordinary_day_on_the_google_drive_disk(self):
        self.cloud('drive')
        self.ordinary_day()

    def test_a_link_in_onedrive_stays_refused(self):
        self.cloud('onedrive')
        outside = self.base / 'dışarı'
        outside.mkdir()
        (outside / 'gizli.md').write_text('gizli\n', encoding='utf-8')
        os.symlink(outside, self.vault / 'junction-dış')
        os.symlink(outside / 'gizli.md', self.vault / 'knowledge/bağ.md')
        sha256 = json.loads(self.beyin('note-read', 'knowledge/bahçe.md'))['sha256']
        for name in ('junction-dış/gizli.md', 'knowledge/bağ.md'):
            with self.subTest(name=name):
                self.note_edit(name, 'gizli', 'açık', sha256=sha256, code=1)
        self.assertEqual((outside / 'gizli.md').read_text(encoding='utf-8'), 'gizli\n')
        companion = next(self.vault.glob('*850-Companion'))
        companion.rename(outside / 'companion')
        os.symlink(outside / 'companion', self.vault / 'junction-850-Companion')
        checks = self.in_vault_module(
            'import beyin_v3_update as u, beyin_v3_recap as r, beyin_v3_yakala as y, beyin_v3_checkpoint as c\n'
            'linked = vault / "junction-850-Companion"\n'
            'plain = vault / "knowledge/bahçe.md"\n'
            'print(u._is_link(linked), y._agent_reparse(linked),'
            ' r._safe_regular_file(linked / "Core.md", vault))\n'
            'print(u._is_link(plain), y._agent_reparse(plain), r._safe_regular_file(plain, vault))\n'
            'try: c._read_plain_note(linked / "Core.md", vault)\n'
            'except ValueError as exc: print(exc)\n')
        self.assertEqual(checks.splitlines(), ['True True False', 'False False True',
                                               'reparse point in companion path'])


if __name__ == '__main__':
    unittest.main()
