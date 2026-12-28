import json
from v3_devices_test import Base, devices

class DevicesJsonBomTest(Base):
    def test_sync_records_and_obsidian_plugins_accept_bom(self):
        vault, state = self.machine()
        settings = {"schema": 1, "level": "computers", "phone_sync": None}
        (state / devices.SETTINGS_FILE).write_text(json.dumps(settings), encoding="utf-8-sig")
        self.assertEqual(devices.read_settings(state), (settings, True))
        payload = dict(status='synced', at='2026-12-25T07:00:00+00:00', conflicts_count=0, pushed=True, rebased=False)
        (state / devices.LAST_SYNC_FILE).write_text(json.dumps(payload), encoding='utf-8-sig')
        sync = devices._read_last_sync(state)
        self.assertEqual((sync['status'], sync['pushed']), ('synced', True))
        (vault / '.obsidian').mkdir()
        (vault / '.obsidian/core-plugins.json').write_text('{"sync": true}', encoding='utf-8-sig')
        plugins = devices._obsidian(vault)
        self.assertTrue(plugins['vault'] and plugins['sync_plugin'])
