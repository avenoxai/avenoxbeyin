"""A user's file the installer or an update cannot read is named, with the reason, and stays as it is.

The installer merges into files that belong to the user: CLAUDE.md and AGENTS.md, the client settings
and .codex/config.toml. Saved in another encoding (Notepad's ANSI, a PowerShell 5.1 redirect) or with a
JSON typo they stopped it with Python's own error, which names no file.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import INSTALLER, build_package, isolated_env, snapshot

TURKISH = 'Türkçe yaz, kısa ol.\r\n'


class UnreadableInputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-install-okunmayan-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = isolated_env(self.base / 'ev')
        self.vault, self.state = self.base / 'Kasa', self.base / 'durum'
        self.vault.mkdir()

    def run_python(self, script, *args):
        done = subprocess.run([sys.executable, str(script), *map(str, args)], cwd=self.base, env=self.env,
                              capture_output=True, text=True, encoding='utf-8', stdin=subprocess.DEVNULL, timeout=600)
        return done.returncode, done.stdout, done.stderr

    def refused(self, script, *args):
        before = snapshot(self.vault)
        code, out, err = self.run_python(script, *args)
        self.assertEqual(code, 1, out)
        self.assertEqual(snapshot(self.vault), before)
        return json.loads(err)['message']

    def write(self, name, raw):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def test_another_encoding_is_named_and_the_file_kept(self):
        cases = [('CLAUDE.md', TURKISH.encode('cp1254')), ('CLAUDE.md', TURKISH.encode('utf-16')),
                 ('AGENTS.md', TURKISH.encode('cp1254')), ('.codex/config.toml', ('# ' + TURKISH).encode('cp1254')),
                 ('.claude/settings.json', '{"not": "ü"}'.encode('utf-16'))]
        for name, raw in cases:
            for extra in ((), ('--exclude-component', 'agents_block')) if name.endswith('.md') else ((),):
                with self.subTest(name=name, start=raw[:2], extra=extra):
                    path = self.write(name, raw)
                    message = self.refused(INSTALLER, '--vault', self.vault, '--state', self.state, *extra)
                    self.assertIn(name + ' UTF-8', message)
                    self.assertNotIn('codec', message)
                    path.unlink()

    def test_damaged_settings_are_named_with_the_place(self):
        typo = b'{\n  "permissions": {"allow": ["Bash(gizli)"],}\n}\n'
        for name in ('.claude/settings.json', '.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json'):
            for raw, part in ((typo, 'satır 2'), (b'{', 'satır 1'), (b'', 'boş'), (b'\xef\xbb\xbf\n', 'boş')):
                with self.subTest(name=name, raw=raw):
                    path = self.write(name, raw)
                    message = self.refused(INSTALLER, '--vault', self.vault, '--state', self.state, '--plan')
                    self.assertTrue(message.startswith(name + ' '), message)
                    self.assertIn(part, message)
                    self.assertNotIn('gizli', message)
                    path.unlink()

    def test_an_update_names_the_file_too(self):
        code, _, err = self.run_python(INSTALLER, '--vault', self.vault, '--state', self.state, '--version', '3.0.0')
        self.assertEqual(code, 0, err)
        package = build_package(self.base / 'paket.zip', '3.1.0', self.env)
        self.write('CLAUDE.md', 'Kısa yaz.\n@AGENTS.md\n'.encode('cp1254'))
        message = self.refused(self.vault / 'beyin.py', '--json', 'update', '--package', package)
        self.assertIn('CLAUDE.md UTF-8', message)
        self.write('CLAUDE.md', 'Kısa yaz.\n@AGENTS.md\n'.encode('utf-8'))
        code, _, err = self.run_python(self.vault / 'beyin.py', '--json', 'update', '--package', package)
        self.assertEqual(code, 0, err)


if __name__ == '__main__':
    unittest.main()
