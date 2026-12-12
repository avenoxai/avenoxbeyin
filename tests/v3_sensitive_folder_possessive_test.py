"""Folders named with the possessive of a sensitive word stay out of memory.

The kasa-class folder rule must exclude the singular possessive of a vowel-final
stem (Şifrem, Kasam, Wi-Fi Şifresi, Faturam, Müşterim) as it excludes the plural
(Şifrelerim), in the core predicate and in the hook-side Yakala copy. Ordinary
words that share a prefix (Kasım, Kasaba) and the cash register (Yazar Kasası)
stay indexed.
"""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(name + '_possessive_test', SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PossessiveSensitiveFolderTest(unittest.TestCase):
    POSSESSIVES = ('Şifrem', 'Parolam', 'Kasam', 'Wi-Fi Şifresi', 'Faturam', 'Müşterim',
                   'Vergim', 'Şifren', 'Kasası', 'Elektrik Faturası', 'Şifremiz', 'ŞİFRENİZ',
                   'Müşterilerimiz', 'Kimliğiniz', 'Parolalarınız')

    def test_singular_possessive_folders_stay_out_of_the_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            for index, folder in enumerate(self.POSSESSIVES + ('Notlar',)):
                note = vault / folder / 'not.md'
                note.parent.mkdir()
                note.write_text(f'Zirkon KANARYA{index} hesap bilgisi.\n', encoding='utf-8')
            engine = SyncEngine(vault, state)
            engine.sync()
            records = engine.store.retrieve('Zirkon', audience='internal', limit=50)['records']
            indexed = {record['source'].split('/')[0] for record in records}
            self.assertEqual(indexed, {'Notlar'})

    def test_every_copy_of_the_rule_agrees(self):
        notice = _load('beyin_v3_yakala_notice')
        for name in self.POSSESSIVES:
            with self.subTest(name=name):
                self.assertTrue(beyin_v3.sensitive_excluded(name))
                self.assertFalse(notice._inbox_name(name + ' Inbox'))
        # Ordinary words that share a prefix, and the cash register exemption.
        for name in ('Kasım', 'Kasaba', 'Özellikler', 'Yazar Kasası', 'Yazar Kasam', 'Finansman', 'Notlar'):
            with self.subTest(name=name):
                self.assertFalse(beyin_v3.sensitive_excluded(name))
        self.assertTrue(notice._inbox_name('Yazar Kasası Inbox'))


if __name__ == '__main__':
    unittest.main()
