"""Corrupt user hook configuration must never be replaced by an empty object."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_launchers as launchers
import render_antigravity_hooks as antigravity
import render_codex_hooks as codex


class HookRendererInputTest(unittest.TestCase):
    def test_codex_refresh_preserves_similarly_named_user_hooks(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        destination = vault / '.codex' / 'hooks.json'
        destination.parent.mkdir()
        custom = [
            {'type': 'command', 'command': '/example/.codex/hooks/session-start.sh.local'},
            {'type': 'command', 'command': 'pwsh -File "/example/.claude/hooks/session-start.ps1.bak"'},
            {'type': 'command', 'command': '/example/.claude/hooks/session-start.sh-extra'},
        ]
        old = {'type': 'command', 'command': "'/old space/.codex/hooks/session-start.sh'"}
        payload = {'hooks': {'SessionStart': [{'hooks': [old, *custom]}]}}
        for platform in ('posix', 'windows'):
            with self.subTest(platform=platform):
                destination.write_text(json.dumps(payload), encoding='utf-8')
                for _ in range(2):
                    codex.write(vault, platform)
                    groups = json.loads(destination.read_text(encoding='utf-8'))['hooks']['SessionStart']
                    self.assertEqual(groups[0]['hooks'], custom)
                    self.assertEqual(len(groups), 2)
                    self.assertEqual(len(groups[1]['hooks']), 1)

    def test_missing_python_executable_is_rejected(self):
        for executable in (None, ''):
            with self.subTest(executable=executable), patch.object(sys, 'executable', executable):
                with self.assertRaisesRegex(ValueError, 'python-executable-missing'):
                    launchers.plan_launchers('/unused-vault', {})

    def test_corrupt_or_unreadable_configuration_is_preserved(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        adapter = vault / '.claude/scripts/antigravity_hooks.py'
        adapter.parent.mkdir(parents=True)
        adapter.touch()
        for module, folder in ((antigravity, '.agents'), (codex, '.codex')):
            destination = vault / folder / 'hooks.json'
            destination.parent.mkdir()
            for raw in (b'{"user-hook": broken', b'\xff', b'[1, 2]'):
                with self.subTest(folder=folder, raw=raw):
                    destination.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        module.write(vault, 'posix')
                    self.assertEqual(destination.read_bytes(), raw)
            with patch.object(Path, 'read_text', side_effect=PermissionError('test read denial')):
                with self.assertRaises(PermissionError):
                    module.write(vault, 'posix')
            self.assertEqual(destination.read_bytes(), raw)
            for bom in (b'', b'\xef\xbb\xbf'):
                with self.subTest(folder=folder, bom=bom):
                    destination.write_bytes(bom + b'{"user-key":{"keep":true}}')
                    module.write(vault, 'posix')
                    merged = destination.read_bytes()
                    self.assertFalse(merged.startswith(b'\xef\xbb\xbf'))
                    self.assertEqual(json.loads(merged)['user-key'], {'keep': True})


if __name__ == '__main__':
    unittest.main()
