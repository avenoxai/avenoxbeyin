"""Regression tests for Antigravity global bridge install rollback atomicity."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge


class AntigravityBridgeAtomicityTest(unittest.TestCase):
    def _setup_dirs(self, base: Path):
        home = base / 'home'
        vault = base / 'vault'
        state = base / 'state'
        project = base / 'project'
        for path in (home, vault, state, project):
            path.mkdir(parents=True, exist_ok=True)
        return home, vault, state, project

    def test_first_install_rolls_back_hooks_json_when_gemini_md_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, vault, state, project = self._setup_dirs(Path(tmp))
            hooks_path = bridge.global_hook_path('antigravity', home=home)
            with mock.patch.object(bridge, 'update_gemini_md', side_effect=PermissionError('read-only GEMINI.md')):
                with self.assertRaises(PermissionError):
                    bridge.install_bridge(vault, state, 'antigravity', [project], home=home)
            self.assertFalse(hooks_path.exists(), 'failed first install must not leave orphan hooks.json')
            self.assertEqual(bridge.bridge_owner('antigravity', state, home=home)['state'], 'absent')

    def test_replace_rolls_back_previous_owner_when_gemini_md_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, vault1, state1, project = self._setup_dirs(Path(tmp))
            vault2 = Path(tmp) / 'vault2'
            state2 = Path(tmp) / 'state2'
            vault2.mkdir()
            state2.mkdir()
            bridge.install_bridge(vault1, state1, 'antigravity', [project], home=home)
            hooks_path = bridge.global_hook_path('antigravity', home=home)
            original_bytes = hooks_path.read_bytes()

            with mock.patch.object(bridge, 'update_gemini_md', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    bridge.install_bridge(vault2, state2, 'antigravity', [project], home=home, replace=True)

            self.assertEqual(hooks_path.read_bytes(), original_bytes,
                             'failed --replace must restore previous hooks.json bytes')
            self.assertEqual(bridge.bridge_owner('antigravity', state1, home=home)['state'], 'mine')

    def test_existing_hooks_json_without_bridge_is_restored_when_gemini_md_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, vault, state, project = self._setup_dirs(Path(tmp))
            hooks_path = bridge.global_hook_path('antigravity', home=home)
            hooks_path.parent.mkdir(parents=True, exist_ok=True)
            original = json.dumps({'other-hook': {'SessionStart': []}}, indent=2) + '\n'
            hooks_path.write_text(original, encoding='utf-8')

            with mock.patch.object(bridge, 'update_gemini_md', side_effect=PermissionError('denied')):
                with self.assertRaises(PermissionError):
                    bridge.install_bridge(vault, state, 'antigravity', [project], home=home)

            self.assertEqual(hooks_path.read_text(encoding='utf-8'), original)
            self.assertEqual(bridge.bridge_owner('antigravity', state, home=home)['state'], 'absent')

    def test_rollback_skips_clobber_if_hooks_json_changed_concurrently(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, vault, state, project = self._setup_dirs(Path(tmp))
            hooks_path = bridge.global_hook_path('antigravity', home=home)
            external_text = json.dumps({'external-tool': {'enabled': True}}, indent=2) + '\n'

            def concurrent_edit(home=None):
                hooks_path.write_text(external_text, encoding='utf-8')
                raise OSError('failed after concurrent edit')

            with mock.patch.object(bridge, 'update_gemini_md', side_effect=concurrent_edit):
                with self.assertRaises(OSError):
                    bridge.install_bridge(vault, state, 'antigravity', [project], home=home)

            self.assertEqual(hooks_path.read_text(encoding='utf-8'), external_text)


if __name__ == '__main__':
    unittest.main()
