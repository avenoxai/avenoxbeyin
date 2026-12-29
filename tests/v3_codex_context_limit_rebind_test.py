"""Regression tests for preserving Codex additionalContextLimit across rebind and Python upgrades."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import install_v3 as installer  # noqa: E402


def _session_start_limits(vault):
    hooks = json.loads((vault / '.codex/hooks.json').read_text(encoding='utf-8'))['hooks']
    return [h.get('additionalContextLimit') for g in hooks.get('SessionStart', []) for h in g.get('hooks', [])
            if 'additionalContextLimit' in h]


class CodexContextLimitRebindTest(unittest.TestCase):
    def test_preserved_across_vault_move_and_rebind(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            v1, v2, state = root / 'vault-old', root / 'vault-new', root / 'state'
            v1.mkdir()
            installer.install(v1, state)
            codex = v1 / '.codex/hooks.json'
            data = json.loads(codex.read_text(encoding='utf-8'))
            data['hooks']['SessionStart'][0]['hooks'][0]['additionalContextLimit'] = 4000
            codex.write_text(json.dumps(data, indent=2), encoding='utf-8')

            v1.rename(v2)
            installer.install(v2, state, rebind_state=True)
            self.assertEqual(_session_start_limits(v2), [4000])

    def test_preserved_when_python_executable_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            installer.install(vault, state)
            codex = vault / '.codex/hooks.json'
            data = json.loads(codex.read_text(encoding='utf-8'))
            data['hooks']['SessionStart'][0]['hooks'][0]['additionalContextLimit'] = 3600
            codex.write_text(json.dumps(data, indent=2), encoding='utf-8')

            other_python = str(Path(sys.executable).with_name('python3.13-other.exe'))
            with patch.object(sys, 'executable', other_python):
                installer.install(vault, state)
            self.assertEqual(_session_start_limits(vault), [3600])

    def test_negative_control_foreign_or_out_of_range_limit_not_adopted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            codex = vault / '.codex/hooks.json'
            codex.parent.mkdir(parents=True)
            codex.write_text(json.dumps({
                'hooks': {
                    'SessionStart': [{'hooks': [
                        {'type': 'command', 'command': '/usr/local/bin/other-hook', 'additionalContextLimit': 4000}
                    ]}]
                }
            }), encoding='utf-8')

            installer.install(vault, state)
            hooks = json.loads(codex.read_text(encoding='utf-8'))['hooks']['SessionStart']
            beyin_handlers = [h for g in hooks for h in g['hooks'] if h['command'] != '/usr/local/bin/other-hook']
            self.assertEqual(len(beyin_handlers), 1)
            self.assertNotIn('additionalContextLimit', beyin_handlers[0])

            # Out-of-range value on own hook is still rejected/not preserved.
            beyin_handlers[0]['additionalContextLimit'] = 5000
            codex.write_text(json.dumps({'hooks': {'SessionStart': hooks}}), encoding='utf-8')
            installer.install(vault, state, restore_changed=True)
            hooks_after = json.loads(codex.read_text(encoding='utf-8'))['hooks']['SessionStart']
            beyin_after = [h for g in hooks_after for h in g['hooks'] if h['command'] != '/usr/local/bin/other-hook']
            self.assertNotIn('additionalContextLimit', beyin_after[0])


if __name__ == '__main__':
    unittest.main()
