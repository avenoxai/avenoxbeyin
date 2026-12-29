"""Local command-line reports omit private contents and incomplete usage."""
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from v3_in_process import run_here


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/measure_codex_context.py'


class CostReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def save(self, name, events):
        path = self.root / name
        path.write_text('\n'.join(json.dumps(event) for event in events), encoding='utf-8')
        return path

    def run_report(self, *args):
        return run_here(SCRIPT, args, self.root, {})

    def test_comparison(self):
        def complete(tokens, cached=None):
            usage = {'input_tokens': tokens, 'output_tokens': 10}
            if cached is not None:
                usage['cached_input_tokens'] = cached
            return {'type': 'turn.completed', 'usage': usage}
        baseline = self.save('base', [complete(100)])
        enabled = self.save('enabled', [
            {'type': 'item.completed', 'item': {'type': 'command_execution',
             'command': 'cat "/PRIVATE_FIXTURE/AGENTS.md"', 'aggregated_output': 'PRIVATE_FIXTURE'}},
            {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'tool': 'PRIVATE_FIXTURE'}},
            complete(150, 23)])
        hook = self.save('hook', [{'hookSpecificOutput': {'additionalContext': '🔑'}}])
        result = self.run_report(baseline, enabled, '--enabled-hook', hook)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(b'PRIVATE_FIXTURE', result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['enabled_minus_baseline'], {'input_tokens': 50, 'output_tokens': 0,
                                                            'cached_input_tokens': None})
        self.assertEqual(report['enabled']['session_start_context_bytes'], 4)
        self.assertIsNone(report['baseline']['session_start_context_bytes'])
        self.assertEqual(report['enabled']['memory_read_commands'], 1)
        self.assertEqual(report['enabled']['mcp_calls'], 1)

    def test_failed_and_multi_turn_are_incomparable(self):
        event = {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 1}}
        several = self.save('several', [event, event])
        failed = self.save('failed', [{'type': 'turn.failed', 'error': 'PRIVATE_FIXTURE'}])
        result = self.run_report(several, failed)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(b'PRIVATE_FIXTURE', result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['baseline']['comparable'])
        self.assertFalse(report['enabled']['comparable'])
        self.assertIsNone(report['enabled_minus_baseline']['input_tokens'])


def _session_start_limits(vault):
    hooks = json.loads((vault / '.codex/hooks.json').read_text(encoding='utf-8'))['hooks']
    return [h.get('additionalContextLimit') for g in hooks.get('SessionStart', []) for h in g.get('hooks', [])
            if 'additionalContextLimit' in h]


class CodexContextLimitRebindTest(unittest.TestCase):
    def setUp(self):
        scripts_dir = str(Path(__file__).resolve().parents[1] / 'scripts')
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import install_v3 as installer
        self.installer = installer

    def test_preserved_across_vault_move_and_rebind(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            v1, v2, state = root / 'vault-old', root / 'vault-new', root / 'state'
            v1.mkdir()
            self.installer.install(v1, state)
            codex = v1 / '.codex/hooks.json'
            data = json.loads(codex.read_text(encoding='utf-8'))
            data['hooks']['SessionStart'][0]['hooks'][0]['additionalContextLimit'] = 4000
            codex.write_text(json.dumps(data, indent=2), encoding='utf-8')

            v1.rename(v2)
            self.installer.install(v2, state, rebind_state=True)
            self.assertEqual(_session_start_limits(v2), [4000])

    def test_preserved_when_python_executable_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            self.installer.install(vault, state)
            codex = vault / '.codex/hooks.json'
            data = json.loads(codex.read_text(encoding='utf-8'))
            data['hooks']['SessionStart'][0]['hooks'][0]['additionalContextLimit'] = 3600
            codex.write_text(json.dumps(data, indent=2), encoding='utf-8')

            other_python = str(Path(sys.executable).with_name('python3.13-other.exe'))
            with patch.object(sys, 'executable', other_python):
                self.installer.install(vault, state)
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

            self.installer.install(vault, state)
            hooks = json.loads(codex.read_text(encoding='utf-8'))['hooks']['SessionStart']
            beyin_handlers = [h for g in hooks for h in g['hooks'] if h['command'] != '/usr/local/bin/other-hook']
            self.assertEqual(len(beyin_handlers), 1)
            self.assertNotIn('additionalContextLimit', beyin_handlers[0])

            beyin_handlers[0]['additionalContextLimit'] = 5000
            codex.write_text(json.dumps({'hooks': {'SessionStart': hooks}}), encoding='utf-8')
            self.installer.install(vault, state, restore_changed=True)
            hooks_after = json.loads(codex.read_text(encoding='utf-8'))['hooks']['SessionStart']
            beyin_after = [h for g in hooks_after for h in g['hooks'] if h['command'] != '/usr/local/bin/other-hook']
            self.assertNotIn('additionalContextLimit', beyin_after[0])


class CodexTomlInstallRollbackTest(unittest.TestCase):
    def setUp(self):
        root_dir = Path(__file__).resolve().parents[1]
        for folder in (root_dir / 'template/.claude/scripts', root_dir / 'scripts'):
            if str(folder) not in sys.path:
                sys.path.insert(0, str(folder))
        import beyin_v3_managed as managed
        import beyin_v3_update as updater
        import install_v3 as installer
        self.managed, self.updater, self.installer = managed, updater, installer

    def test_indented_hooks_in_features_table_installs_and_uninstalls(self):
        original = '[features]\n  hooks = false\n  other = true\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            self.installer.install(vault, state)
            installed = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(installed), {'features': {'hooks': True, 'other': True}})
            self.assertIn('  hooks = true', installed)

            self.installer.install(vault, state, uninstall=True)
            self.assertEqual(cfg.read_text(encoding='utf-8'), original)

    def test_single_quoted_dotted_features_hooks_installs_and_rolls_back(self):
        original = "'features'.hooks = false\n'features'.other = true\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            self.installer.install(vault, state)
            self.assertEqual(tomllib.loads(cfg.read_text(encoding='utf-8')), {'features': {'hooks': True, 'other': True}})

            commented = cfg.read_text(encoding='utf-8').replace('features.hooks = true', 'features.hooks = true # codex note')
            cfg.write_text(commented, encoding='utf-8')
            result = self.updater.rollback(vault, state)
            self.assertEqual(result['status'], 'uninstalled')
            reverted = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(reverted), {'features': {'hooks': False, 'other': True}})
            self.assertIn('# codex note', reverted)

    def test_indented_hooks_rollback_preserves_user_edits(self):
        original = '[features]\n  other = true\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            self.installer.install(vault, state)
            edited = '[features]\n  hooks = true\n  other = true\n  extra = 1\n'
            cfg.write_text(edited, encoding='utf-8')

            self.installer.install(vault, state, uninstall=True)
            reverted = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(reverted), {'features': {'other': True, 'extra': 1}})

    def test_negative_control_inline_features_table_still_refused(self):
        inline = 'features = { other = true }\n'
        with self.assertRaises(ValueError):
            self.installer.codex_hooks_enabled(inline)
        self.assertIsNone(self.managed.unmanaged_toml('[other]\n  hooks = true\n', '[other]\n'))


if __name__ == '__main__':
    unittest.main()
