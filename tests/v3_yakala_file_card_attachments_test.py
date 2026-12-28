import os
import re
import time

from v3_yakala_helpers import NO_TOOLS, YakalaCase, yakala

class FileCardAttachmentsTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.downloads = self.root / 'Indirilenler'
        self.downloads.mkdir()

    def source(self, name, text):
        return self.file('Indirilenler/' + name, text)

    def card(self, result):
        return yakala.find_card(self.vault, result['id'])

    def test_a_file_name_cannot_point_isle_at_another_cards_attachment(self):
        first = yakala.capture(self.vault, files=[self.source('bordro.txt', 'MAAS-BORDROSU-GIZLI')])
        crafted = self.source('bordro.txt]].txt', 'Toplanti notlari.')
        second = yakala.capture(self.vault, files=[crafted])
        card = self.card(second)
        text, method, _note = yakala.extract(self.vault, card, NO_TOOLS)
        self.assertEqual(method, 'dosya')
        self.assertIn('Toplanti notlari.', text)
        self.assertNotIn('MAAS-BORDROSU-GIZLI', text)
        entry, raw = self.isle(second['id'])
        self.assertEqual(entry['durum'], 'cikarildi', entry)
        self.assertIn('Toplanti notlari.', raw)
        self.assertNotIn('MAAS-BORDROSU-GIZLI', raw)
        lines = [line for line in card['body'].splitlines() if line.startswith('- [[')]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r'^- \[\[[^\[\]|#^\\\r\n]+\]\]$')
        self.assertEqual(card['meta'][yakala.ATTACHED_FILES], [lines[0][4:-2]])
        self.assertIn('MAAS-BORDROSU-GIZLI', yakala.extract(self.vault, self.card(first), NO_TOOLS)[0])

    def test_link_syntax_in_a_name_is_replaced_and_the_copy_stays_readable(self):
        names = ['rapor #3.txt', 'foto[1].txt', 'a|b.txt', 'not^blok.txt', 'x]]y.txt', 'sat\u2028ir.txt',
                 'son nokta.txt.', 'con.txt']
        if os.name != 'nt':  # names Windows cannot hold at all
            names += ['a\\b.txt', 'iki:nokta.txt', 'satir\nkirik.txt', 'x]]\n- [[sahte\\yol.txt']
        for index, name in enumerate(names):
            marker = 'ICERIK-%d' % index
            with self.subTest(name=name):
                try:
                    source = self.source(name, marker)
                except OSError as exc:
                    self.skipTest('this file system cannot hold %r: %s' % (name, exc))
                result = yakala.capture(self.vault, files=[source])
                card = self.card(result)
                [link] = card['meta'][yakala.ATTACHED_FILES]
                stored = link.rsplit('/', 1)[1]
                self.assertIsNone(re.search(r'[\[\]|#^\\:\x00-\x1f\x7f\x85\u2028\u2029]', stored), stored)
                self.assertFalse(stored.endswith((' ', '.')), stored)
                self.assertFalse(yakala._windows_reserved_name(stored), stored)
                self.assertIn('- [[' + link + ']]', card['body'].split('\n'))
                text, method, _ = yakala.extract(self.vault, card, NO_TOOLS)
                self.assertEqual(method, 'dosya')
                self.assertIn(marker, text)

    def test_a_card_from_an_older_release_is_read_by_whole_lines_only(self):
        yakala.capture(self.vault, files=[self.source('bordro.txt', 'MAAS-BORDROSU-GIZLI')])
        own = yakala.capture(self.vault, files=[self.source('kendi.txt', 'KENDI-ICERIGI')])
        card = self.card(own)
        meta = dict(card['meta'])
        meta.pop(yakala.ATTACHED_FILES)
        store = yakala.inbox(self.vault).relative_to(self.vault).as_posix() + '/' + yakala.FILES
        [own_link] = card['meta'][yakala.ATTACHED_FILES]
        forged = ['- [[' + store + '/bordro.txt]].txt]]', '[[' + store + '/bordro.txt]] ve [[x]]']
        for line in forged:
            with self.subTest(line=line):
                yakala.write_card(card['path'], meta, '## Dosyalar\n\n- [[' + own_link + ']]\n' + line + '\n')
                text, method, _ = yakala.extract(self.vault, self.card(own), NO_TOOLS)
                self.assertEqual(method, 'dosya')
                self.assertIn('KENDI-ICERIGI', text)
                self.assertNotIn('MAAS-BORDROSU-GIZLI', text)
        if os.name != 'nt':  # a backslash is a separator only on Windows
            yakala.write_card(card['path'], meta, '## Dosyalar\n\n- [[' + store.replace('/', '\\') + '\\bordro.txt]]\n')
            self.assertRaises(ValueError, yakala.extract, self.vault, self.card(own), NO_TOOLS)
            entry, raw = self.isle(own['id'])
            self.assertEqual(entry['durum'], 'hata')
            self.assertNotIn('MAAS-BORDROSU-GIZLI', raw)
        for body in ('## Dosyalar\n\n- [[' + own_link + ']]\n', '## Dosyalar\n\n[[' + own_link + ']]\n'):
            yakala.write_card(card['path'], meta, body)
            self.assertIn('KENDI-ICERIGI', yakala.extract(self.vault, self.card(own), NO_TOOLS)[0])

    def test_long_bracket_run_in_the_files_section_is_read_in_linear_time(self):
        own = yakala.capture(self.vault, files=[self.source('kendi.txt', 'KENDI-ICERIGI')])
        card = self.card(own)
        run = 160 * 1024
        for meta in (dict(card['meta']), {k: v for k, v in card['meta'].items() if k != yakala.ATTACHED_FILES}):
            for section in ('[' * run, '- [[' + '[' * run, '- [[' + 'a' * run + ']'):
                with self.subTest(list=yakala.ATTACHED_FILES in meta, start=section[:5]):
                    hostile = dict(card, meta=meta, body=card['body'] + '\n' + section + '\n')
                    started = time.monotonic()
                    try:
                        yakala.extract(self.vault, hostile, NO_TOOLS)
                    except ValueError:
                        pass
                    self.assertLess(time.monotonic() - started, 10.0)

    def test_a_selected_symlink_is_refused_and_nothing_is_copied(self):
        secret = self.root / 'gizli' / 'id_ed25519'
        secret.parent.mkdir()
        secret.write_text('OZEL-ANAHTAR-ICERIGI', encoding='utf-8')
        link = self.downloads / 'notlar.txt'
        self.link(link, os.path.relpath(secret, link.parent))
        plain = self.source('duz.txt', 'DUZ-DOSYA')
        for files in ([link], [plain, link]):
            with self.subTest(files=[f.name for f in files]):
                self.assertRaisesRegex(ValueError, 'kisayol', yakala.capture, self.vault, files=files)
                self.assertEqual([c['id'] for c in yakala.cards(self.vault)], [])
        for path in self.vault.rglob('*'):
            if path.is_file() and not path.is_symlink():
                self.assertNotIn('OZEL-ANAHTAR-ICERIGI', path.read_text(encoding='utf-8', errors='replace'), path)
        folder = self.root / 'bagli-klasor'
        self.link(folder, self.downloads, folder=True)
        result = yakala.capture(self.vault, files=[folder / 'duz.txt'])
        self.assertIn('DUZ-DOSYA', yakala.extract(self.vault, self.card(result), NO_TOOLS)[0])
