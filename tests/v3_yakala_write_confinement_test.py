"""Links under the inbox must never carry writes to another note or outside the vault."""
import os
import unittest
from unittest.mock import patch
from v3_yakala_helpers import NO_TOOLS, YakalaCase, yakala

CARD = ('---\ntur: "yakala"\ndurum: "bekliyor"\nkaynak_turu: "metin"\nbaslik: "Not"\n---\n\n'
        '# Not\n\n## Secim\n\nsatir yakalanan metin\n')

class YakalaWriteConfinementTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.inbox = self.vault / yakala.DEFAULT_INBOX
        self.inbox.mkdir(parents=True)
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        self.victim = self.outside / 'victim.rc'
        self.source = self.file('sozlesme.pdf', b'%PDF-1.4 PRIVATE\n')
        self.victim.write_bytes(b'ORIGINAL USER CONTENT\n')

    def card(self, card_id='2026-12-10-0900-not', folder=None):
        path = (folder or self.inbox) / (card_id + '.md')
        path.write_text(CARD, encoding='utf-8')
        return card_id

    def isle(self):
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            return yakala.process(self.vault, state=self.state)['kartlar']

    def test_isle_replaces_a_planted_raw_link_instead_of_writing_through_it(self):
        card_id = self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        self.link(ham / (card_id + '.md'), os.path.relpath(self.victim, ham))
        row, = self.isle()
        self.assertEqual(self.victim.read_bytes(), b'ORIGINAL USER CONTENT\n')
        self.assertEqual(row['durum'], 'cikarildi')
        raw = ham / (card_id + '.md')
        self.assertFalse(raw.is_symlink())
        self.assertIn('satir yakalanan metin', raw.read_text(encoding='utf-8'))

    def test_isle_refuses_a_raw_folder_that_links_outside_the_vault(self):
        card_id = self.card()
        self.link(self.inbox / '.ham', self.outside, folder=True)
        row, = self.isle()
        self.assertEqual(list(self.outside.iterdir()), [self.victim])
        self.assertEqual((row['durum'], 'ham' in row), ('hata', False))
        self.assertEqual((self.inbox / (card_id + '.md')).read_text(encoding='utf-8'), CARD)

    def test_isle_never_creates_a_file_through_a_dangling_gitignore_link(self):
        self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        planted = self.outside / 'created-by-link'
        self.link(ham / '.gitignore', planted)
        row, = self.isle()
        self.assertFalse(planted.exists())
        self.assertEqual(row['durum'], 'cikarildi')

    def test_file_capture_refuses_a_files_folder_that_links_outside(self):
        self.link(self.inbox / yakala.FILES, self.outside, folder=True)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])
        self.assertEqual(list(self.inbox.glob('*.md')), [])

    def test_file_capture_never_follows_a_dangling_attachment_link(self):
        files = self.inbox / yakala.FILES
        files.mkdir()
        planted = self.outside / 'autostart.plist'
        self.link(files / 'sozlesme.pdf', planted)
        result = yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertFalse(planted.exists())
        self.assertEqual(result['status'], 'yakalandi')
        copied = files / 'sozlesme-2.pdf'
        self.assertEqual(copied.read_bytes(), b'%PDF-1.4 PRIVATE\n')
        self.assertIn('/dosyalar/sozlesme-2.pdf]]', (self.vault / result['path']).read_text(encoding='utf-8'))

    def test_a_linked_default_inbox_is_not_guessed_and_never_written(self):
        self.inbox.rmdir()
        self.link(self.inbox, self.outside, folder=True)
        (self.vault / '000-Inbox' / yakala.CARDS).mkdir(parents=True)
        self.assertEqual(yakala.find_inbox(self.vault, self.state), '000-Inbox/' + yakala.CARDS)
        (self.vault / '000-Inbox' / yakala.CARDS).rmdir()
        (self.vault / '000-Inbox').rmdir()
        # No other inbox: the starter path stays the answer, but nothing is written through it.
        for kwargs in ({'text': 'ozel secim'}, {'files': [self.source]}):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaises(ValueError):
                yakala.capture(self.vault, state=self.state, **kwargs)
        self.card(folder=self.outside)  # a card that only appears in the vault through the link
        self.isle()
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()),
                         ['2026-12-10-0900-not.md', 'victim.rc'])
        self.assertEqual((self.outside / '2026-12-10-0900-not.md').read_text(encoding='utf-8'), CARD)

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_windows_junctions_cannot_carry_raw_text_or_files_outside(self):
        import _winapi
        self.card()
        _winapi.CreateJunction(str(self.outside), str(self.inbox / '.ham'))
        self.addCleanup((self.inbox / '.ham').rmdir)
        self.assertEqual(self.isle()[0]['durum'], 'hata')
        _winapi.CreateJunction(str(self.outside), str(self.inbox / yakala.FILES))
        self.addCleanup((self.inbox / yakala.FILES).rmdir)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])

    def _link_dir(self, link, target):
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            self.link(link, target, folder=True)

    def test_capture_never_creates_subfolder_inside_linked_starter_inbox(self):
        self.inbox.rmdir()
        self.inbox.parent.rmdir()
        self._link_dir(self.inbox.parent, self.outside)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, text='ozel secim', state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])

    def test_finish_enqueue_and_release_refuse_linked_inbox(self):
        self.inbox.rmdir()
        self._link_dir(self.inbox, self.outside)
        card_id = self.card(folder=self.outside)
        release_id = '2026-12-10-0901-onay'
        release_text = CARD.replace('durum: "bekliyor"', 'durum: "onay-bekliyor"')
        release_path = self.outside / (release_id + '.md')
        release_path.write_text(release_text, encoding='utf-8')
        card_path = self.outside / (card_id + '.md')
        with self.assertRaises(ValueError):
            yakala.finish(self.vault, card_id, state=self.state)
        self.assertEqual(card_path.read_text(encoding='utf-8'), CARD)
        yakala.configure_agent(self.vault, self.state, 'claude')
        with self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, card_id, 'Özetle.')
        self.assertEqual(card_path.read_text(encoding='utf-8'), CARD)
        self.assertEqual(yakala._agent_jobs(self.vault, self.state), [])
        with self.assertRaises(ValueError):
            yakala.release_agent_card(self.vault, self.state, release_id)
        self.assertEqual(release_path.read_text(encoding='utf-8'), release_text)

if __name__ == '__main__':
    unittest.main()
