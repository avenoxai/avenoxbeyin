"""A field name such as "Özel Eğitim" does not make a folder private (#4322).

"Özel" alone, or before any other word, still keeps a folder out of memory. The names of the
fields pass, unless another word of the same name is sensitive. The core rule and both Yakala
copies must agree.
"""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(name + '_field_name_test', SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FIELDS = ('Özel Eğitim', 'özel-eğitim', 'ÖZEL EĞİTİM', '🎓 120 Özel Eğitim Notları', 'Özel Eğitimde Ölçme',
          'Özel Yetenekliler', 'Özel Yetenek Sınavı', 'Özel Öğrenme Güçlüğü', 'Özel Öğrenme Güçlükleri',
          'Özel Gereksinim', 'Özel Gereksinimli Öğrenciler', unicodedata.normalize('NFD', 'Özel Öğrenme Güçlüğü'))
PRIVATE = ('Özel', 'Özel Notlar', 'Özelim', 'Özel Öğrenme', 'Özel Öğrenme Notları', 'Eğitim Özel', 'Özelim Eğitim',
           'Özel Eğitim Parolaları', 'Özel Eğitim Özel', 'Gizli Özel Eğitim', 'Özel Notlar Eğitim',
           'Özel Eğitim Müşterileri')


class FieldNameFolderTest(unittest.TestCase):
    def test_every_copy_of_the_rule_agrees(self):
        copies = [_load('beyin_v3_yakala'), _load('beyin_v3_yakala_notice')]
        for names, private in ((FIELDS, False), (PRIVATE, True)):
            for name in names:
                with self.subTest(name=name):
                    self.assertIs(beyin_v3.sensitive_excluded(name), private)
                    for copy in copies:
                        self.assertIs(copy._inbox_name(name + ' Inbox'), not private)

    def test_notes_of_the_field_are_found_and_private_ones_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            for folder in ('Notlar/Özel Eğitim', 'Özel Yetenekliler', 'Özel', 'Özel/Özel Eğitim', 'Özel Eğitim Parolaları'):
                note = vault / folder / 'not.md'
                note.parent.mkdir(parents=True, exist_ok=True)
                note.write_text(f'Zirkon ders planı, {folder}.\n', encoding='utf-8')
            engine = SyncEngine(vault, state)
            engine.sync()
            records = engine.store.retrieve('Zirkon', audience='internal', limit=50)['records']
            self.assertEqual({record['source'] for record in records},
                             {'Notlar/Özel Eğitim/not.md', 'Özel Yetenekliler/not.md'})


if __name__ == '__main__':
    unittest.main()
