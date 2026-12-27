"""Standalone Yakala (popup, listener, hook notice) resolves the vault's state pin like `beyin.py`.

A vault synced from another account or OS carries that machine's conventional default state pin.
`beyin.py` resolves it to this machine's default (#249, #318); the standalone entry must land in the
same state directory, or settings made through `beyin.py yakala` stay invisible to the popup.
"""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ
from v3_yakala_helpers import ROOT, SCRIPTS, CopiedCliCase


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
        spec.loader.exec_module(module)
    return module


CLI = _load('beyin_v3_cli_state_pin_under_test', ROOT / 'scripts/beyin_v3.py')
YAKALA = _load('beyin_v3_yakala_state_pin_under_test', SCRIPTS / 'beyin_v3_yakala.py')
NOTICE = _load('beyin_v3_yakala_notice_state_pin_under_test', SCRIPTS / 'beyin_v3_yakala_notice.py')
KEY = '0123456789abcdef'


def foreign_default_pin():
    """Another account's conventional default state on this machine's OS layout."""
    if sys.platform == 'win32':
        return 'C:\\Users\\baska-hesap\\AppData\\Local\\beyin-v3\\' + KEY
    if sys.platform == 'darwin':
        return '/Users/baska-hesap/Library/Application Support/beyin-v3/' + KEY
    return '/home/baska-hesap/.local/state/beyin-v3/' + KEY


def entry_state(vault, raw):
    """The state `beyin.py yakala` hands to yakala.main (scripts/beyin_entry.py)."""
    if isinstance(raw, str) and raw and Path(raw).expanduser().is_absolute():
        return CLI.resolve_state(vault, Path(raw))
    return CLI.default_state(vault)


class YakalaStatePinTest(CopiedCliCase):
    def test_standalone_entry_uses_the_local_state_beyin_py_redirects_to(self):
        foreign = foreign_default_pin()
        self.pin(foreign)
        with clean_environ(**self.env):
            local = entry_state(self.vault, foreign)
        self.assertNotEqual(local, Path(foreign), 'the engine must redirect the foreign default pin')
        # `beyin.py yakala kur --klasor` stored a custom inbox in the local state.
        inbox = 'Ozel Kutu'
        (self.vault / inbox).mkdir()
        local.mkdir(parents=True)
        (local / YAKALA.STATE_FILE).write_text(json.dumps({'klasor': inbox}), encoding='utf-8')

        # The way the hotkey popup and listener launch Yakala: the module, the vault, no state.
        captured = self.command('ekle', '--metin', 'Sentetik kaynak metni', '--baslik', 'Pin denemesi')
        self.assertEqual(captured['status'], 'yakalandi')
        self.assertEqual(Path(captured['path']).parts[0], inbox, captured['path'])

    def test_standalone_and_notice_resolve_every_pin_like_beyin_py(self):
        with clean_environ(**self.env):
            local = CLI.default_state(self.vault)
            other_vault = local.parent / 'fedcba9876543210'
            pins = [
                foreign_default_pin(),
                foreign_default_pin() + '/',
                foreign_default_pin().upper(),
                'C:\\Users\\baska-hesap\\AppData\\Local\\beyin-v3\\' + KEY,
                'C:/Users/baska-hesap/AppData/Local/beyin-v3/' + KEY,
                '/Users/baska-hesap/Library/Application Support/beyin-v3/' + KEY,
                '/home/baska-hesap/.local/state/beyin-v3/' + KEY,
                '/root/.local/state/beyin-v3/' + KEY,
                str(local),
                str(local).upper() if sys.platform in ('win32', 'darwin') else str(local),
                str(other_vault),
                str(self.root / 'custom-state'),
                str(self.root / 'Packages' / 'Python' / 'LocalCache' / 'Local' / 'beyin-v3' / KEY),
                'C:\\Users\\baska-hesap\\AppData\\Local\\Packages\\Python\\LocalCache\\Local\\beyin-v3\\' + KEY,
                'relative/state',
                '',
            ]
            for raw in pins:
                with self.subTest(pin=raw):
                    self.pin(raw)
                    expected = entry_state(self.vault, raw).resolve()
                    self.assertEqual(YAKALA.resolve_state(self.vault).resolve(), expected)
                    self.assertEqual(NOTICE.resolve_state(self.vault).resolve(), expected)

    def test_kept_pins_are_returned_unchanged(self):
        # Custom and local pins keep the exact spelling the standalone entry always returned.
        custom = self.root / 'custom-state'
        self.pin(str(custom))
        self.assertEqual(YAKALA.resolve_state(self.vault), custom)
        self.assertEqual(NOTICE.resolve_state(self.vault), custom)


if __name__ == '__main__':
    unittest.main()
