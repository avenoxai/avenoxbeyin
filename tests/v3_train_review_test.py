"""Failing tests of the review of maint/train-20261224f at d5aedfa4 (REVIEW.md). Synthetic data only."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import unicodedata
import zipfile

from v3_package_helpers import build_package, isolated_env, rewrite_zip, run_python

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3 as engine
import beyin_v3_companion as companion
import beyin_v3_compact as compact
import beyin_v3_sync as sync

SCRIPTS = '.claude/scripts/'
GONE = SCRIPTS + 'beyin_v3_eski.py'
SOURCE = b'"""A module an older release shipped."""\n'


@unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
class WithdrawnModuleLinkTest(unittest.TestCase):
    """52c1f7c4: a module the user replaced with a link."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='v3-withdrawn-link-')
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.env = isolated_env(self.base / 'home')
        self.vault, self.state = self.base / 'Kasa', self.base / 'state'
        self.vault.mkdir()

        def add_module(files):
            files['template/' + GONE] = SOURCE
            manifest = json.loads(files['manifest.json'])
            manifest['files']['template/' + GONE] = hashlib.sha256(SOURCE).hexdigest()
            files['manifest.json'] = json.dumps(manifest).encode()
        old = build_package(self.base / 'old.zip', '3.0.0', self.env)
        with zipfile.ZipFile(rewrite_zip(old, self.base / 'older.zip', add_module)) as archive:
            archive.extractall(self.base / 'older')
        self.new = build_package(self.base / 'new.zip', '3.0.1', self.env)
        self.run_cli(self.base / 'older/scripts/install_v3.py', '--vault', self.vault, '--state', self.state)

    def run_cli(self, script, *args):
        result = run_python(script, args, self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def link(self, name, folder):
        target = folder / Path(name).name
        target.parent.mkdir()
        path = self.vault / name
        path.rename(target)
        path.symlink_to(target)
        return path, target

    def test_a_link_out_of_the_vault_does_not_leave_a_half_applied_update(self):
        path, target = self.link(GONE, self.base / 'elsewhere')
        self.run_cli(self.vault / 'beyin.py', 'update', '--package', self.new)
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertTrue(path.is_symlink())
        self.assertEqual(target.read_bytes(), SOURCE)

    def test_a_link_inside_the_vault_is_the_users(self):
        path, target = self.link(GONE, self.vault / 'ortak')
        self.run_cli(self.vault / 'beyin.py', 'update', '--package', self.new)
        self.assertTrue(path.is_symlink())
        self.assertEqual(target.read_bytes(), SOURCE)

    def test_a_linked_module_the_release_still_ships_stays(self):
        path, _ = self.link(SCRIPTS + 'beyin_v3_exclusions.py', self.vault / 'ortak')
        self.run_cli(self.vault / 'beyin.py', 'update', '--package', self.new)
        self.assertTrue(path.exists(), 'the update deleted a module the engine imports')
        self.run_cli(self.vault / 'beyin.py', 'rollback')


class SecondStemInTheOpeningTest(unittest.TestCase):
    """86bbb66c: the two counts take the second stem without the checks the search has."""

    def ask(self, parked, question, notes=(), large=False):
        with tempfile.TemporaryDirectory(prefix='v3-second-stem-') as folder:
            vault, state = Path(folder).resolve() / 'vault', Path(folder).resolve() / 'state'
            files = {f'notes/n{number}.md': f'Bahçe sulama notu {number}.\n' for number in range(40)}
            files['Companion/Core.md'] = '# Kimlik\nKısa.\n'
            files['Companion/Threads.md'] = '# Threads\n\n## Aktif\n### Liman\nölçüm\n\n## Beklemede\n' + parked
            for name, text in dict(files, **dict(notes)).items():
                (vault / name).parent.mkdir(parents=True, exist_ok=True)
                (vault / name).write_text(text, encoding='utf-8')
            self.assertEqual(sync.SyncEngine(vault, state).sync()['status'], 'succeeded')
            with patch.object(companion, 'RELATED_WHOLE_NOTES', -1 if large else companion.RELATED_WHOLE_NOTES):
                return companion.context(engine.MemoryStore(state, vault, read_only=True), 8000, '0' * 24, 'claude',
                                         query='nerede kalmıştık, ' + question)

    def test_another_word_with_the_same_stem_does_not_end_the_search(self):
        # kulübe and kulüp share a stem: the quick answer "Kulüp" is not the note the question names.
        notes = {'notes/Kulüp.md': '---\ntitle: Kulüp\n---\nKulüp vernik astar günü yapıldı.\n',
                 'notes/kopek.md': '---\ntitle: Köpek evi\n---\nKulübesini marangoz ölçtü, rengi yeşil olacak.\n'}
        self.assertIn('marangoz', self.ask('', 'kulübesini vernik astar', notes, large=True))

    def test_a_word_every_question_has_is_no_match(self):
        parked = '### Boya\nhangi renk olacağı belirsiz, salon duvarı.\n\n### Perde\nsalon için kumaş seçilecek\n\n'
        text = self.ask(parked, 'salon için kumaş hangisini aldık')
        self.assertIn('kumaş seçilecek', text)
        self.assertNotIn('hangi renk', text)

    def test_one_word_of_a_topic_counts_once(self):
        parked = '### Web\nsite bekliyor\n\n### Depo\nkira bütçe sözleşme\n\n'
        text = self.ask(parked, 'site ve sitesini, depo kira')
        self.assertIn('kira bütçe', text)
        self.assertNotIn('site bekliyor', text)


class ArchiveSpellingTest(unittest.TestCase):
    """bcadb052: `Arşiv` itself is still found by its exact bytes only."""

    def test_the_turkish_name_is_found_in_any_case_and_unicode_form(self):
        for name in (unicodedata.normalize('NFD', 'Arşiv'), 'arşiv', 'ARŞİV'):
            with self.subTest(ascii(name)), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / name).mkdir()
                (Path(folder) / 'Archive').mkdir()
                chosen = Path(folder) / compact.archive_directory(Path(folder))
                self.assertTrue(chosen.exists() and chosen.samefile(Path(folder) / name), ascii(chosen.name))


if __name__ == '__main__':
    unittest.main()
