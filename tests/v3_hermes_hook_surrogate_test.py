"""Preserve raw UTF-8 and escaped surrogates across a real pipe."""
import json
import sys
import unittest
from unittest.mock import patch

from v3_hermes_test import HermesCase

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


class HermesHookSurrogateTest(HermesCase):
    CHAT = 'webhook'

    def setUp(self):
        super().setUp()
        self.log = self.root / 'stdin.log'
        self.use_adapter(ADAPTER)

    def use_adapter(self, body):
        script = self.root / 'adapter.py'
        script.write_text(body, encoding='utf-8')
        self.enterContext(patch.object(self.module, 'hook_command', return_value=[sys.executable, str(script), str(self.log)]))

    def received(self):
        return [json.loads(line.decode('utf-8')) for line in self.log.read_bytes().splitlines()]

    def test_prompt_bytes_reach_the_adapter(self):
        for platform, text, first in ((self.CHAT, 'merhaba \udcff', False), ('cli', '\udcff', True),
                                      (self.CHAT, 'İstanbul ışığı, çiğ köfte 🍋', False)):
            with self.subTest(platform=platform, text=text):
                hooks = (self.hooks(is_viewer_submission=lambda: True, submission_cwd=lambda: str(self.vault))
                         if first else self.hooks())
                result = hooks['pre_llm_call'](session_id='s', user_message=text, is_first_turn=first, platform=platform)
                self.assertEqual(result, {'context': 'kasa'})
                payload = self.received()[-1]
                self.assertEqual(payload['prompt'], text)
                self.assertEqual(payload['hook_event_name'], 'SessionStart' if first else 'UserPromptSubmit')
                self.assertIn(text.encode('utf-8', 'backslashreplace'), self.log.read_bytes())

    def test_finalize_with_surrogate_escaped_cwd_does_not_raise(self):
        hooks = self.hooks()
        hooks['pre_llm_call'](session_id='sess-3', turn_id='t', user_message='selam',
                              is_first_turn=True, platform='mattermost')
        # How POSIX Python names a non-UTF-8 directory (byte 0xf6 under surrogateescape).
        directory = str(self.vault / 'klas\udcf6r')
        self.assertIsNone(hooks['on_session_finalize'](session_id='sess-3', platform='gateway', cwd=directory))
        end = [p for p in self.received() if p['hook_event_name'] == 'SessionEnd']
        self.assertEqual([p['cwd'] for p in end], [directory])

    def test_undecodable_adapter_output_is_a_logged_transport_failure(self):
        self.use_adapter(BROKEN_OUTPUT)
        hooks = self.hooks()
        with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            result = hooks['pre_llm_call'](session_id='sess-5', turn_id='t', user_message='selam',
                                           is_first_turn=False, platform=self.CHAT)
        self.assertIsNone(result)
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn('transport failed', logs.output[0])
        self.assertNotIn('\\xff', logs.output[0], 'Raw child output must not be logged')


if __name__ == '__main__':
    unittest.main()
