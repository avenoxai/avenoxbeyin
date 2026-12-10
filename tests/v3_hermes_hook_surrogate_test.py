"""Hermes plugin hooks never raise on text the codec cannot carry (synthetic, offline).

A Hermes ``user_message`` or ``cwd`` can hold a lone UTF-16 surrogate (a JSON body with a
``\\udcXX`` escape, a truncated emoji pasted into the TUI, a non-UTF-8 directory name). The
plugin must hand it to the adapter or drop the turn quietly with a logged transport failure;
it must never raise out of a Hermes callback.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

MODULE = Path(__file__).resolve().parents[1] / 'template/.claude/scripts/beyin_v3_hermes.py'

# Stands in for beyin_v3_hook.py: records the exact stdin bytes and answers with context.
ADAPTER = r'''
import json, sys
from pathlib import Path
data = sys.stdin.buffer.read()
log = Path(sys.argv[1])
with log.open('ab') as handle:
    handle.write(data + b'\n')
print(json.dumps({"hookSpecificOutput": {"additionalContext": "kasa"}}))
'''

# An adapter whose output is not valid UTF-8.
BROKEN_OUTPUT = r'''
import sys
sys.stdin.buffer.read()
sys.stdout.buffer.write(b'{"hookSpecificOutput": {"additionalContext": "\xff"}}')
'''


def load_module():
    spec = importlib.util.spec_from_file_location('test_hermes_surrogate', MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HermesHookSurrogateTest(unittest.TestCase):
    CHAT = 'webhook'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='hermes-surrogate-synthetic-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        home = self.root / 'home'
        home.mkdir()
        environment = patch.dict(os.environ, inherited_env(HOME=str(home), USERPROFILE=str(home),
                                              BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.vault = self.root / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.log = self.root / 'stdin.log'
        self.module = load_module()
        self.use_adapter(ADAPTER)

    def use_adapter(self, body):
        script = self.root / 'adapter.py'
        script.write_text(body, encoding='utf-8')
        command = patch.object(self.module, 'hook_command',
                               return_value=[sys.executable, str(script), str(self.log)])
        command.start()
        self.addCleanup(command.stop)

    def received(self):
        """Every payload the adapter got, decoded the way the adapter decodes stdin."""
        raw = self.log.read_bytes().splitlines() if self.log.exists() else []
        # Strict decoding: the wire form is valid UTF-8, nothing for a codec to reject.
        return [json.loads(line.decode('utf-8')) for line in raw]

    def test_lone_surrogate_prompt_reaches_adapter_on_messaging_turn(self):
        hooks = self.module.make_hooks(self.vault, self.state)
        prompt = json.loads('{"text": "merhaba \\udcff"}')['text']
        result = hooks['pre_llm_call'](session_id='sess-1', turn_id='t', user_message=prompt,
                                       is_first_turn=False, platform=self.CHAT)
        self.assertEqual(result, {'context': 'kasa'})
        self.assertEqual([p['prompt'] for p in self.received()], [prompt])

    def test_lone_surrogate_prompt_reaches_adapter_on_viewer_turn(self):
        hooks = self.module.make_hooks(self.vault, self.state, is_viewer_submission=lambda: True,
                                       submission_cwd=lambda: str(self.vault))
        result = hooks['pre_llm_call'](session_id='sess-2', turn_id='t', user_message='\udcff',
                                       is_first_turn=True, platform='cli')
        self.assertEqual(result, {'context': 'kasa'})
        payload, = self.received()
        self.assertEqual((payload['hook_event_name'], payload['prompt']), ('SessionStart', '\udcff'))

    def test_finalize_with_surrogate_escaped_cwd_does_not_raise(self):
        hooks = self.module.make_hooks(self.vault, self.state)
        hooks['pre_llm_call'](session_id='sess-3', turn_id='t', user_message='selam',
                              is_first_turn=True, platform='mattermost')
        # How POSIX Python names a non-UTF-8 directory (byte 0xf6 under surrogateescape).
        directory = str(self.vault / 'klas\udcf6r')
        self.assertIsNone(hooks['on_session_finalize'](session_id='sess-3', platform='gateway', cwd=directory))
        end = [p for p in self.received() if p['hook_event_name'] == 'SessionEnd']
        self.assertEqual([p['cwd'] for p in end], [directory])

    def test_turkish_prompt_round_trips_unchanged(self):
        hooks = self.module.make_hooks(self.vault, self.state)
        prompt = 'İstanbul ışığı, çiğ köfte 🍋'
        hooks['pre_llm_call'](session_id='sess-4', turn_id='t', user_message=prompt,
                              is_first_turn=False, platform=self.CHAT)
        self.assertEqual([p['prompt'] for p in self.received()], [prompt])
        # Valid text keeps its compact UTF-8 form: no escaping that would grow a long
        # prompt past the adapter's stdin read limit.
        self.assertIn(prompt.encode('utf-8'), self.log.read_bytes())

    def test_undecodable_adapter_output_is_a_logged_transport_failure(self):
        self.use_adapter(BROKEN_OUTPUT)
        hooks = self.module.make_hooks(self.vault, self.state)
        with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            result = hooks['pre_llm_call'](session_id='sess-5', turn_id='t', user_message='selam',
                                           is_first_turn=False, platform=self.CHAT)
        self.assertIsNone(result)
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn('transport failed', logs.output[0])
        self.assertNotIn('\\xff', logs.output[0], 'Raw child output must not be logged')


if __name__ == '__main__':
    unittest.main()
