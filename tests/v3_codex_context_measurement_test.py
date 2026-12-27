"""Local command-line reports omit private contents and incomplete usage."""
import json
from pathlib import Path
from v3_in_process import run_here
import tempfile
import unittest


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


if __name__ == '__main__':
    unittest.main()
