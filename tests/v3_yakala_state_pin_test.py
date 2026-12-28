"""#249, #318. Sync from a different machine must not hide local settings from the popup."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ
from v3_yakala_helpers import ROOT, CopiedCliCase, yakala
import beyin_v3_yakala_notice as NOTICE

with patch.object(sys, 'path', [str(ROOT), *sys.path]):
    from scripts import beyin_v3 as CLI

KEY = '0123456789abcdef'

WINDOWS = r'C:\\Users\\baska-hesap\\AppData\\Local\\beyin-v3' + '\\\\' + KEY
MAC = '/Users/baska-hesap/Library/Application Support/beyin-v3/' + KEY
LINUX = '/home/baska-hesap/.local/state/beyin-v3/' + KEY
FOREIGN = {'win32': WINDOWS, 'darwin': MAC}.get(sys.platform, LINUX)

class YakalaStatePinTest(CopiedCliCase):
    def test_standalone_entry_uses_the_local_state_beyin_py_redirects_to(self):
        self.pin(FOREIGN)
        with clean_environ(**self.env):
            local = CLI.resolve_state(self.vault, Path(FOREIGN))
        self.assertNotEqual(local, Path(FOREIGN))
        inbox = 'Ozel Kutu'
        (self.vault / inbox).mkdir()
        local.mkdir(parents=True)
        (local / yakala.STATE_FILE).write_text(json.dumps({'klasor': inbox}), encoding='utf-8')
        # The way the hotkey popup and listener launch Yakala: the module, the vault, no state.
        captured = self.command('ekle', '--metin', 'Sentetik kaynak metni', '--baslik', 'Pin denemesi')
        self.assertEqual(captured['status'], 'yakalandi')
        self.assertEqual(Path(captured['path']).parts[0], inbox, captured['path'])

    def test_standalone_and_notice_resolve_every_pin_like_beyin_py(self):
        with clean_environ(**self.env):
            local = CLI.default_state(self.vault)
            pins = [FOREIGN + '/', FOREIGN.upper(), WINDOWS, WINDOWS.replace('\\', '/'), MAC, LINUX,
                    '/root/.local/state/beyin-v3/' + KEY, str(local), str(local).upper(), str(self.state),
                    str(local.parent / 'fedcba9876543210'), 'relative/state', '',
                    str(self.root / 'Packages/Python/LocalCache/Local/beyin-v3' / KEY),
                    WINDOWS.replace('Local', 'Local\\Packages\\Python\\LocalCache\\Local')]
            for raw in pins:
                with self.subTest(pin=raw):
                    self.pin(raw)
                    expected = CLI.resolve_state(self.vault, Path(raw)) if Path(raw).is_absolute() else local
                    for module in (yakala, NOTICE):
                        actual = module.resolve_state(self.vault)
                        self.assertEqual(actual.resolve(), expected.resolve())
                        if raw == str(self.state):
                            self.assertEqual(actual, self.state)

if __name__ == '__main__':
    unittest.main()
