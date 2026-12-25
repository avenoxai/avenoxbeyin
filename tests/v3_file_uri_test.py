"""A state folder spelled \\\\?\\C:\\... (Python inside the Claude desktop app) must stay readable."""
import importlib.util
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'


def load(name):
    spec = importlib.util.spec_from_file_location('test_' + name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FileUriTest(unittest.TestCase):
    def test_long_path_spelling_gives_the_plain_drive_uri(self):
        file_uri = load('beyin_v3_file_uri').file_uri
        plain = 'C:\\Users\\İnci Şağ\\Packages\\Claude_x\\LocalCache\\Local\\beyin-v3\\a#1%\\memory.sqlite3'
        expected = PureWindowsPath(plain).as_uri()
        self.assertTrue(expected.startswith('file:///C:/'))
        for spelling in (plain, '\\\\?\\' + plain):
            self.assertEqual(file_uri(PureWindowsPath(spelling)), expected)
        here = Path(__file__).resolve()
        self.assertEqual(file_uri(here), here.as_uri())

    def test_the_updater_locks_an_index_under_a_long_path_spelling(self):
        # The updater can run on its own copy, so it carries the rule itself.
        update = load('beyin_v3_update')
        seen = []

        class Windows(PureWindowsPath):
            """What the updater sees: a real folder under its \\\\?\\ spelling."""
            def mkdir(self, **_options):
                pass

            def is_file(self):
                return True

            def resolve(self):
                return self

        with tempfile.TemporaryDirectory() as tmp:
            def connect(target, uri=False, timeout=5, real=sqlite3.connect):
                seen.append(target if uri else None)
                return real(os.path.join(tmp, str(len(seen))), timeout=timeout)
            with patch.object(update.sqlite3, 'connect', connect), patch.object(update, 'Path', Windows):
                with update.locked(None, Windows('\\\\?\\C:\\Durum klasörü')):
                    pass
        self.assertEqual(seen[1], PureWindowsPath('C:\\Durum klasörü\\memory.sqlite3').as_uri() + '?mode=rw')

    def test_every_database_uri_goes_through_the_shared_rule(self):
        for path in [*SCRIPTS.glob('beyin_v3*.py'), ROOT / 'scripts/install_v3.py', ROOT / 'scripts/beyin_v3.py']:
            # The updater and the runtime also work alone, so they carry the rule themselves.
            if path in (SCRIPTS / 'beyin_v3_file_uri.py', SCRIPTS / 'beyin_v3_update.py', SCRIPTS / 'beyin_v3.py'):
                continue
            for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                self.assertFalse(re.search(r'\.as_uri\(\).*mode=', line), f'{path.name}:{number}')


if __name__ == '__main__':
    unittest.main()
