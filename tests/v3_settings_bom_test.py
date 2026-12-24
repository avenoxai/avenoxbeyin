"""Machine-local settings saved with a UTF-8 BOM (Windows PowerShell 5.1, Notepad) keep the user's choice."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge
import beyin_v3_chat_trace
import beyin_v3_companion
import beyin_v3_devices
import beyin_v3_hermes
import beyin_v3_hygiene
import beyin_v3_jev
import beyin_v3_jev_client
import beyin_v3_mutation
import beyin_v3_parallel


class SettingsBomTest(unittest.TestCase):
    def test_machine_local_settings_accept_one_utf8_bom(self):
        readers = {
            'hygiene.json': (beyin_v3_hygiene.read_settings, {'word_cap_warning': True, 'max_words': 800}),
            'inbox-report.json': (beyin_v3_hygiene.read_inbox_settings, {'enabled': True}),
            'companion-limits.json': (beyin_v3_companion.read_limits, {'Last-Session.md': 9000}),
            'companion-context.json': (beyin_v3_companion.read_context, {'context_chars': 9000}),
            'parallel-sessions.json': (beyin_v3_parallel.read_settings, {'schema': 1, 'enabled': True}),
            'project-context.json': (beyin_v3_bridge.project_context_settings, {'enabled': True}),
            'devices.json': (beyin_v3_devices.read_settings, {'schema': 1, 'level': 'computers'}),
            'hermes-platforms.json': (beyin_v3_hermes.read_platforms, {'attended': ['ornek'], 'unattended': []}),
            'chat-trace.json': (beyin_v3_chat_trace.settings, {'schema': 1, 'enabled': True}),
            'jev.json': (lambda state: beyin_v3_jev_client.inspect_config(state, kill=False)['mode'], {'mode': 'shadow'}),
            'jev-auto-context-audit.json': (beyin_v3_jev.load_audit_config, {'enabled': True}),
            'mutation-queue-settings.json': (beyin_v3_mutation.read_settings, {'schema': 1, 'enabled': True}),
        }
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        for name, (reader, value) in readers.items():
            with self.subTest(name=name):
                path, raw = state / name, json.dumps(value).encode('utf-8')
                missing = reader(state)
                path.write_bytes(raw)
                plain = reader(state)
                self.assertNotEqual(plain, missing)  # the sample really changes the setting
                path.write_bytes(b'\xef\xbb\xbf' + raw)
                self.assertEqual(reader(state), plain)
                path.write_bytes(b'\xef\xbb\xbf' * 2 + raw)  # a second BOM is still damage
                self.assertNotEqual(reader(state), plain)


if __name__ == '__main__':
    unittest.main()
