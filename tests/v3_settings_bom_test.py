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
import beyin_v3_managed
import beyin_v3_mutation
import beyin_v3_parallel
import beyin_v3_triage
import beyin_v3_update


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

    def test_state_and_runtime_json_files_accept_one_utf8_bom(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        vault, state, other_state = root / 'vault', root / 'state', root / 'other-state'
        companion = vault / 'Companion'
        companion.mkdir(parents=True)
        (companion / 'Threads.md').write_text('# Threads\n', encoding='utf-8')
        state.mkdir()
        other_state.mkdir()

        import time
        session_id = 'a' * 64
        turns_raw = json.dumps({'schema': 2, 'sessions': {session_id: {'turns': 3, 'platform': 'cli',
                                                                       'at': time.time()}}}).encode('utf-8')
        turns = state / beyin_v3_hermes.TURNS_FILE
        turns.write_bytes(b'\xef\xbb\xbf' + turns_raw)
        self.assertEqual(beyin_v3_hermes.load_turns(state)[session_id]['turns'], 3)
        turns.write_bytes(b'\xef\xbb\xbf' * 2 + turns_raw)
        with self.assertRaises(ValueError):
            beyin_v3_hermes.load_turns(state)

        marker_raw = json.dumps({'directory': 'Companion'}).encode('utf-8')
        marker = state / 'companion-bootstrap.json'
        marker.write_bytes(b'\xef\xbb\xbf' + marker_raw)
        self.assertEqual(beyin_v3_triage._threads_source(vault, state), (companion / 'Threads.md', None))
        marker.write_bytes(b'\xef\xbb\xbf' * 2 + marker_raw)
        self.assertEqual(beyin_v3_triage._threads_source(vault, state), (None, 'unavailable_source'))

        install_raw = json.dumps({'commands': ['python beyin.py --vault /other/vault']}).encode('utf-8')
        install = state / 'v3-install.json'
        install.write_bytes(b'\xef\xbb\xbf' + install_raw)
        self.assertEqual(beyin_v3_update._names_another_vault(beyin_v3_managed, vault, state), '/other/vault')
        install.write_bytes(b'\xef\xbb\xbf' * 2 + install_raw)
        self.assertIsNone(beyin_v3_update._names_another_vault(beyin_v3_managed, vault, state))

        runtime_raw = json.dumps({'state': str(other_state)}).encode('utf-8')
        runtime = vault / '.beyin-runtime.json'
        runtime.write_bytes(b'\xef\xbb\xbf' + runtime_raw)
        self.assertEqual(beyin_v3_update._rolled_back(vault, state, [], None).get('memory_left_in'), str(state))
        runtime.write_bytes(b'\xef\xbb\xbf' * 2 + runtime_raw)
        self.assertNotIn('memory_left_in', beyin_v3_update._rolled_back(vault, state, [], None))

        plan = {'cutover_at': '2026-12-29T10:00:00Z', 'migration': 'v2'}
        journal = state / 'update-journal.json'
        receipt = state / 'v2-migration.json'
        receipt_raw = json.dumps({'status': 'succeeded', **plan}).encode('utf-8')
        journal.write_text(json.dumps({'schema': 1, 'vault': str(vault), 'operations': [], 'migration_plan': plan}),
                           encoding='utf-8')
        receipt.write_bytes(b'\xef\xbb\xbf' + receipt_raw)
        beyin_v3_update.rollback(vault, state)
        self.assertFalse(receipt.exists())


if __name__ == '__main__':
    unittest.main()
