"""Yakala writes stay in the card folder: a link a synced or cloned vault carries is never followed.

`isle` writes `.ham/<id>.md` and `.ham/.gitignore`, file capture copies into `dosyalar/`, and a
capture writes its card into the inbox. A symlink or junction planted at any of those places
must not send bytes outside the vault. Runs without network or external helpers.
"""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
CARD = ('---\ntur: "yakala"\ndurum: "bekliyor"\nkaynak_turu: "metin"\nbaslik: "Not"\n---\n\n'
        '# Not\n\n## Secim\n\nsatir yakalanan metin\n')


class YakalaWriteConfinementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-confine-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.inbox = self.vault / yakala.DEFAULT_INBOX
        self.inbox.mkdir(parents=True)
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        self.victim = self.outside / 'victim.rc'
        self.victim.write_text('ORIGINAL USER CONTENT\n', encoding='utf-8')

    def link(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks not supported here: ' + str(exc))

    def card(self, card_id='2026-12-10-0900-not', folder=None):
        path = (folder or self.inbox) / (card_id + '.md')
        path.write_text(CARD, encoding='utf-8')
        return card_id

    def isle(self):
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            return yakala.process(self.vault, state=self.state)

    def test_isle_replaces_a_planted_raw_link_instead_of_writing_through_it(self):
        card_id = self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        self.link(ham / (card_id + '.md'), os.path.relpath(self.victim, ham))
        result = self.isle()
        self.assertEqual(self.victim.read_text(encoding='utf-8'), 'ORIGINAL USER CONTENT\n')
        self.assertEqual([row['durum'] for row in result['kartlar']], ['cikarildi'])
        raw = ham / (card_id + '.md')
        self.assertFalse(raw.is_symlink())
        self.assertIn('satir yakalanan metin', raw.read_text(encoding='utf-8'))

    def test_isle_refuses_a_raw_folder_that_links_outside_the_vault(self):
        card_id = self.card()
        self.link(self.inbox / '.ham', self.outside, directory=True)
        result = self.isle()
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ['victim.rc'])
        row = result['kartlar'][0]
        self.assertEqual((row['durum'], 'ham' in row), ('hata', False))
        self.assertEqual((self.inbox / (card_id + '.md')).read_text(encoding='utf-8'), CARD)

    def test_isle_never_creates_a_file_through_a_dangling_gitignore_link(self):
        self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        planted = self.outside / 'created-by-link'
        self.link(ham / '.gitignore', planted)
        result = self.isle()
        self.assertFalse(planted.exists())
        self.assertEqual([row['durum'] for row in result['kartlar']], ['cikarildi'])

    def test_file_capture_refuses_a_files_folder_that_links_outside(self):
        source = self.root / 'sozlesme.pdf'
        source.write_bytes(b'%PDF-1.4 PRIVATE\n')
        self.link(self.inbox / yakala.FILES, self.outside, directory=True)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[source], state=self.state)
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ['victim.rc'])
        self.assertEqual(list(self.inbox.glob('*.md')), [])

    def test_file_capture_never_follows_a_dangling_attachment_link(self):
        source = self.root / 'sozlesme.pdf'
        source.write_bytes(b'%PDF-1.4 PRIVATE\n')
        files = self.inbox / yakala.FILES
        files.mkdir()
        planted = self.outside / 'autostart.plist'
        self.link(files / 'sozlesme.pdf', planted)
        result = yakala.capture(self.vault, files=[source], state=self.state)
        self.assertFalse(planted.exists())
        self.assertEqual(result['status'], 'yakalandi')
        copied = files / 'sozlesme-2.pdf'
        self.assertEqual(copied.read_bytes(), b'%PDF-1.4 PRIVATE\n')
        self.assertIn('/dosyalar/sozlesme-2.pdf]]', (self.vault / result['path']).read_text(encoding='utf-8'))

    def test_a_linked_default_inbox_is_not_guessed_and_never_written(self):
        self.inbox.rmdir()
        self.link(self.inbox, self.outside, directory=True)
        (self.vault / '000-Inbox' / yakala.CARDS).mkdir(parents=True)
        self.assertEqual(yakala.find_inbox(self.vault, self.state), '000-Inbox/' + yakala.CARDS)
        (self.vault / '000-Inbox' / yakala.CARDS).rmdir()
        (self.vault / '000-Inbox').rmdir()
        # No other inbox: the starter path stays the answer, but nothing is written through it.
        source = self.root / 'belge.txt'
        source.write_text('ozel', encoding='utf-8')
        for kwargs in ({'text': 'ozel secim'}, {'files': [source]}):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaises(ValueError):
                yakala.capture(self.vault, state=self.state, **kwargs)
        self.card(folder=self.outside)  # a card that only appears in the vault through the link
        self.isle()
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()),
                         ['2026-12-10-0900-not.md', 'victim.rc'])
        self.assertEqual((self.outside / '2026-12-10-0900-not.md').read_text(encoding='utf-8'), CARD)

    def test_plain_folders_still_capture_and_extract(self):
        source = self.root / 'belge.txt'
        source.write_text('dosya icerigi', encoding='utf-8')
        captured = yakala.capture(self.vault, text='ilk not', files=[source], state=self.state)
        result = self.isle()
        self.assertEqual([row['durum'] for row in result['kartlar']], ['cikarildi'])
        self.assertEqual((self.inbox / yakala.FILES / 'belge.txt').read_text(encoding='utf-8'), 'dosya icerigi')
        self.assertEqual((self.inbox / '.ham' / '.gitignore').read_text(encoding='utf-8'), '*\n')
        self.assertEqual((self.inbox / yakala.FILES / '.gitignore').read_text(encoding='utf-8'), '*\n')
        self.assertTrue((self.inbox / '.ham' / (captured['id'] + '.md')).is_file())

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_windows_junctions_cannot_carry_raw_text_or_files_outside(self):
        import _winapi
        self.card()
        _winapi.CreateJunction(str(self.outside), str(self.inbox / '.ham'))
        self.addCleanup((self.inbox / '.ham').rmdir)
        result = self.isle()
        self.assertEqual(result['kartlar'][0]['durum'], 'hata')
        source = self.root / 'belge.txt'
        source.write_text('ozel', encoding='utf-8')
        _winapi.CreateJunction(str(self.outside), str(self.inbox / yakala.FILES))
        self.addCleanup((self.inbox / yakala.FILES).rmdir)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[source], state=self.state)
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ['victim.rc'])


if __name__ == '__main__':
    unittest.main()
