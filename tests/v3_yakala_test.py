"""Yakala cards: one card per page, the queue (`isle`, `bitti`), the inbox folder and the installed entry.

Offline: `isle` runs with every helper tool hidden, so nothing reaches the network.
"""
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import struct
import sys
import types
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import ScratchDirectory, inherited_env, isolate_user_state, run_installer, run_python
from v3_yakala_defuddle_consent_test import TerminalInput, approved_test_state

ROOT = Path(__file__).resolve().parents[1]
INBOX = '📥 000-Inbox/Yakala'
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hygiene as hygiene  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

NO_TOOLS = dict.fromkeys(('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg'))
PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]


class CardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-unit-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()
        env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'xdg')})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *argv):
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(yakala.main(['--json', *argv], vault=self.vault, state=self.state), 0)
        return json.loads(out.getvalue())

    def process(self, *ids, **fetchers):
        """The `isle` entries without any helper tool; `fetchers` replaces functions that ask the network."""
        with patch.multiple(yakala, tools=lambda: NO_TOOLS, **fetchers), \
                patch.object(socket, 'getaddrinfo', return_value=PUBLIC_DNS):
            return yakala.process(self.vault, list(ids) or None)['kartlar']

    def clip(self, name, url, body, heading='Icerik', kind='makale', status='bekliyor', extra=''):
        """A Web Clipper card, as the template writes it."""
        path = self.vault / INBOX / (name + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\ntur: yakala\ndurum: {status}\nkaynak_turu: {kind}\nbaslik: "Yazı"\nurl: "{url}"\n'
                        f'arac: web-clipper\nvisibility: internal\n{extra}---\n# Yazı\n\n## Neden\n\n\n\n'
                        f'## Kaynak\n\n{url}\n\n## Secim\n\n\n\n## {heading}\n\n{body}\n',
                        encoding='utf-8', newline='\n')
        return path

    def source(self, ham):
        """The source text a raw file holds behind the untrusted boundary."""
        raw = (self.vault / ham).read_text(encoding='utf-8')
        return raw.split(':baslangic -->\n', 1)[1].rsplit('\n<!-- yakala-kaynak:', 1)[0]


class PageIdentityTest(CardCase):
    def test_other_spellings_of_one_page_are_one_page(self):
        page, box = 'https://example.org/yazi', 'https://mail.google.com/mail/u/0/'
        thread = 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtR'
        for one, two in (
                ('https://tr.wikipedia.org/wiki/İstanbul', 'https://tr.wikipedia.org/wiki/%C4%B0stanbul'),
                ('https://a.com/ara?q=çay#/şeker', 'https://a.com/ara?q=%c3%a7ay#/%c5%9feker'),
                ('https://youtu.be/abc123?t=40', 'https://www.youtube.com/watch?v=abc123&list=x'),
                ('https://youtu.be/abcdEF1234?t=30', 'https://www.youtube.com/watch?v=abcdEF1234&feature=youtu.be'),
                ('https://www.youtube.com/shorts/abcdEF1234', 'https://www.youtube.com/watch?v=abcdEF1234'),
                ('https://twitter.com/a/status/42', 'https://x.com/b/status/42?s=20'),
                (page + '?utm_source=chatgpt.com', page), (page + '?utm_source=a&utm_medium=b', page),
                (page + '?fbclid=IwAR0', page), (page + '?gclid=x', page),
                (page + '?id=5&utm_source=a', page + '?id=5'),
                (box + '#inbox/' + thread, box + '#all/' + thread),
                (box + '#search/fatura+mart/' + thread, box + '#all/' + thread),
                (box + '#label/%C4%B0%C5%9F/' + thread, box + '#all/' + thread),
                (box + '#inbox/' + thread + '?projector=1', box + '#all/' + thread),
                (box + '#inbox', box)):  # a folder view
            with self.subTest(one=one):
                self.assertEqual(yakala.canonical(one), yakala.canonical(two))

    def test_different_pages_stay_apart(self):
        page, box = 'https://example.org/yazi', 'https://mail.google.com/mail/u/0/'
        thread, servlet = 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtR', 'https://example.org/app/urun;id=42?q=1'
        for one, two in (
                ('https://a.com/a%2Fb', 'https://a.com/a/b'), ('https://a.com/%C4%B0', 'https://a.com/I'),
                ('https://a.com/x', 'https://a.com/y'),
                ('https://notyoutube.com/watch?v=abcdEF1234', 'https://youtube.com/watch?v=abcdEF1234'),
                ('https://example.org:444/path', 'https://example.org:445/path'),
                ('https://example.org/x#/one', 'https://example.org/x#/two'),
                (page + '?id=5', page), (page + '?utm=5', page), (page + '?xutm_source=a', page),
                (page + '?q=utm_source', page), (page + '?gclid_page=2', page),
                (page + '?id=5&utm_source=a', page + '?id=6'),
                # Parameters that only look like trackers still choose the page.
                (page + '?utm_zone=35', page + '?utm_zone=36'),
                (page + '?utm_source=x;id=5', page + '?utm_source=x;id=6'),
                (servlet, servlet.replace('42', '41')), (servlet, servlet + '&jsessionid=A'),
                (servlet, servlet.replace(';id', ';myjsessionid')),
                (box + '#inbox/' + thread[:-1] + 'S', box + '#inbox/' + thread),
                (box + '#inbox', box + '#inbox/' + thread),
                (box, box + '#inbox/' + thread),
                ('https://mail.google.com/mail/u/1/#inbox/' + thread, box + '#inbox/' + thread)):
            with self.subTest(one=one, two=two):
                self.assertNotEqual(yakala.canonical(one), yakala.canonical(two))

    def test_documented_trackers_are_the_ignored_ones(self):
        text = (Path(__file__).resolve().parents[1] / 'docs/v3/YAKALA.md').read_text(encoding='utf-8')
        named = re.search(r'izleme parametreleri \(([^)]*)\)', text)
        self.assertIsNotNone(named)
        page = 'https://example.org/yazi?id=5'
        for name in re.findall(r'`(\w+)`', named.group(1)):
            self.assertEqual(yakala.canonical(page + '&' + name + '=x'), yakala.canonical(page), name)

    def test_path_parameters_keep_notes_on_their_own_cards(self):
        first, second = 'https://example.org/urun;id=41', 'https://example.org/urun;id=42'
        yakala.capture(self.vault, url=first)
        saved = yakala.capture(self.vault, text=second, why='Mavi model')
        self.assertEqual(saved['status'], 'yakalandi')
        again = yakala.capture(self.vault, url=second + '?utm_source=bulten', why='Stokta')
        self.assertEqual(again['id'], saved['id'])
        bodies = {card['meta']['url']: card['body'] for card in yakala.cards(self.vault)}
        self.assertNotIn('Mavi model', bodies[first])
        self.assertIn('Mavi model', bodies[second])
        self.assertIn('Stokta', bodies[second])

    def test_capture_adds_another_spelling_of_the_page_to_its_card(self):
        url = 'https://example.org/app/urun;id=42?q=1'
        wiki = 'https://tr.wikipedia.org/wiki/'
        for first, *others in ((wiki + 'İstanbul', wiki + '%C4%B0stanbul'),
                               (url, url.replace('app', 'app;jsessionid=AAA'), url.replace('?', ';JSESSIONID=BBB?'),
                                'https://example.org/app;jsessionid=CCC/urun;jsessionid=DDD;id=42?q=1')):
            self.assertEqual(yakala.capture(self.vault, url=first)['status'], 'yakalandi')
            for other in others:
                self.assertEqual(yakala.capture(self.vault, url=other)['status'], 'mevcut_karta_eklendi', other)

    def test_the_card_with_this_very_address_gets_the_new_note(self):
        page = 'https://example.org/yazi'
        tracked = yakala.capture(self.vault, url=page + '?utm_source=x')
        box = (self.vault / tracked['path']).parent
        for name, url, status in (('a', page + '?utm_source=x', 'islendi'), ('b', page, 'bekliyor')):
            yakala.write_card(box / (name + '.md'), {'tur': 'yakala', 'durum': status, 'url': url}, '# kart')
        (self.vault / tracked['path']).unlink()
        again = yakala.capture(self.vault, url=page, why='not')
        self.assertEqual((again['id'], again['durum']), ('b', 'bekliyor'))

    def test_two_gmail_threads_never_share_a_card(self):
        box = 'https://mail.google.com/mail/u/0/#inbox/'
        card_id = yakala.capture(self.vault, url=box + 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtR')['id']
        again = yakala.capture(self.vault, url=box + 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtS', text='başka mailin metni')
        self.assertEqual(again['status'], 'yakalandi')
        self.assertIsNone(yakala.extract(self.vault, yakala.find_card(self.vault, card_id), {})[0])

    def test_mail_selection_from_a_later_capture_is_extracted(self):
        url = 'https://mail.google.com/mail/u/0/#inbox/FMfcgz'
        card_id = yakala.capture(self.vault, url=url, why='bak')['id']
        read = lambda: yakala.extract(self.vault, yakala.find_card(self.vault, card_id), {})
        self.assertIsNone(read()[0])
        yakala.capture(self.vault, url=url, why='yalnız not')
        self.assertIsNone(read()[0])
        yakala.capture(self.vault, url=url, text='Toplantı 14:00\nbütçe 1500 TL', why='seçtim')
        self.assertEqual(read()[:2], ('> Toplantı 14:00\n> bütçe 1500 TL', 'secim'))
        yakala.capture(self.vault, url=url, text='ikinci seçim')
        self.assertEqual(read()[0], '> Toplantı 14:00\n> bütçe 1500 TL\n\n> ikinci seçim')

    def test_later_mail_selection_is_not_repeated_and_names_the_doubt(self):
        for url, doubt in (('https://mail.google.com/mail/u/0/#inbox', True),
                           ('https://outlook.live.com/mail/0/inbox/id/AQ1', False)):
            card_id = yakala.capture(self.vault, url=url, text='ilk')['id']
            read = lambda: yakala.extract(self.vault, yakala.find_card(self.vault, card_id), {})
            self.assertNotIn('baska bir maile', read()[2])
            yakala.capture(self.vault, url=url, text='ilk')
            text, _, note = read()
            self.assertEqual(text, '> ilk')
            self.assertEqual('baska bir maile' in note, doubt, url)

    def test_kind_and_slug(self):
        self.assertEqual(yakala.kind_of('https://m.youtube.com/watch?v=1'), 'youtube')
        self.assertEqual(yakala.kind_of('https://x.com/a/status/1'), 'x')
        self.assertEqual(yakala.kind_of('https://mail.google.com/mail/u/0/#inbox/1'), 'mail')
        for mail in ('https://outlook.live.com/mail/0/inbox/id/A', 'https://outlook.office365.com/mail/inbox/id/A',
                     'https://outlook.cloud.microsoft/mail/inbox/id/A', 'https://mail.yahoo.com/d/folders/1/messages/2',
                     'https://mail.yandex.com.tr/?uid=1#message/3', 'https://mail.yandex.ru/#inbox',
                     'https://www.icloud.com/mail/', 'https://www.icloud.com/mail'):
            self.assertEqual(yakala.kind_of(mail), 'mail', mail)
        for page in ('https://www.icloud.com/notes/', 'https://www.icloud.com/mailing-list', 'https://yandex.com.tr/mail-nedir',
                     'https://mail.yandex.example.org/', 'https://yahoo.com/news', 'https://notmail.yahoo.com/'):
            self.assertEqual(yakala.kind_of(page), 'makale', page)
        self.assertEqual(yakala.kind_of(None, app='Mail'), 'mail')
        self.assertEqual(yakala.kind_of(None), 'metin')
        self.assertEqual(yakala.slug('Kısa tut, İyi düşün: ağ'), 'kisa-tut-iyi-dusun-ag')
        self.assertEqual(yakala.url_slug('https://www.youtube.com/watch?v=AbC'), 'youtube-abc')
        self.assertEqual(yakala.url_slug('https://x.com/karpathy/status/99'), 'x-karpathy-99')
        # A copied address is percent-encoded; the name must read like the address bar shows it.
        for address, name in (('https://tr.wikipedia.org/wiki/%C4%B0stanbul', 'tr-istanbul'),
                              ('https://tr.wikipedia.org/wiki/İstanbul', 'tr-istanbul'),
                              ('https://site.com/%C3%A7ay-saati.html', 'site-cay-saati'),
                              ('https://site.com/a%20b%2Fc', 'site-a-b-c'), ('https://site.com/%2E%2E%2Fx', 'site-x'),
                              ('https://site.com/%FF%00', 'site'), ('https://site.com/yazi.html', 'site-yazi')):
            with self.subTest(address=address):
                self.assertEqual(yakala.url_slug(address), name)


class CaptureTest(CardCase):
    def test_capture_writes_one_card_and_dedupes(self):
        first = yakala.capture(self.vault, url='https://www.youtube.com/watch?v=abc', why='limit gözlemi')
        again = yakala.capture(self.vault, url='https://youtu.be/abc', why='ikinci bakış')
        self.assertEqual(first['status'], 'yakalandi')
        self.assertEqual(again['status'], 'mevcut_karta_eklendi')
        self.assertEqual(again['id'], first['id'])
        cards = yakala.cards(self.vault)
        self.assertEqual(len(cards), 1)
        meta, body = cards[0]['meta'], cards[0]['body']
        self.assertEqual((meta['durum'], meta['kaynak_turu'], meta['visibility']), ('bekliyor', 'youtube', 'internal'))
        self.assertIn('limit gözlemi', body)
        self.assertIn('ikinci bakış', body)
        self.assertEqual(yakala.pending(self.vault), 1)

    def test_recapture_keeps_each_card_state_and_says_how_to_reprocess(self):
        for index, before in enumerate(('islendi', 'cikarildi', 'hata', 'bekliyor', 'ajanda', 'onay-bekliyor')):
            with self.subTest(before=before):
                url = 'https://ornek.com/yazi-' + str(index)
                first = self.cli('ekle', url, '--neden', 'ilk neden')
                card = yakala.find_card(self.vault, first['id'], self.state)
                card['meta']['durum'] = before
                yakala.write_card(card['path'], card['meta'], card['body'])
                again = self.cli('ekle', url, '--neden', 'yeni neden')
                self.assertEqual((again['status'], again['id'], again['durum']), ('mevcut_karta_eklendi', first['id'], before))
                self.assertEqual({row['id']: row['durum'] for row in self.cli('liste')['kartlar']}[first['id']], before)
                body = yakala.find_card(self.vault, first['id'], self.state)['body']
                self.assertEqual(yakala._section(body, 'Neden').strip(), 'ilk neden')  # the first reason is not replaced
                self.assertIn('yeni neden', body.split('## Yeniden yakalandi', 1)[1])
                if before in ('islendi', 'cikarildi', 'hata'):
                    self.assertIn('yakala isle ' + first['id'], again['ipucu'])
                    self.assertIn('yakala isle ' + first['id'], yakala.human(again, 'ekle'))
                else:
                    self.assertNotIn('ipucu', again)
        # A replay of one delivery is not a new capture either.
        url = 'https://ornek.com/tekrar-gonderim'
        first = yakala.capture(self.vault, url=url, why='ilk', state=self.state, capture_id='a' * 32)
        yakala.finish(self.vault, first['id'], state=self.state)
        replay = yakala.capture(self.vault, url=url, why='ilk', state=self.state, capture_id='a' * 32)
        self.assertEqual(replay['status'], 'ayni_yakalama')
        self.assertEqual(yakala.find_card(self.vault, first['id'], self.state)['meta']['durum'], 'islendi')

    def test_reprocess_hint_renders_an_apostrophe_and_a_space_for_each_shell(self):
        url = 'https://ornek.com/obrien-notlari'
        name = "O'Brien Notlari"
        first = yakala.capture(self.vault, url=url, why='ilk', state=self.state)
        yakala.finish(self.vault, first['id'], state=self.state)
        card = yakala.find_card(self.vault, first['id'], self.state)
        card['path'].rename(card['path'].with_name(name + '.md'))
        again = yakala.capture(self.vault, url=url, why='yeni', state=self.state)
        self.assertEqual(again['id'], name)
        command = again['ipucu'].split('Yeniden islemek icin: ', 1)[1]
        # The hint on this machine: PowerShell on Windows, POSIX sh elsewhere; it names the card's file.
        if os.name == 'nt':
            self.assertEqual(command, "yakala isle 'O''Brien Notlari.md'")
        else:
            self.assertEqual(shlex.split(command), ['yakala', 'isle', name + '.md'])
        # Both renderings on this machine: only the platform switch changes.
        for system in ('posix', 'nt'):
            with self.subTest(system=system):
                with patch.object(yakala, 'os', types.SimpleNamespace(**{**vars(os), 'name': system})):
                    command = 'yakala isle ' + yakala._shell_arg(name)
                    alone = yakala._shell_arg("O'Brien")  # no space: Windows argv quoting left it bare
                if system == 'posix':
                    self.assertEqual(shlex.split(command), ['yakala', 'isle', name])
                    self.assertEqual(shlex.split('yakala isle ' + alone), ['yakala', 'isle', "O'Brien"])
                else:
                    self.assertEqual(command, "yakala isle 'O''Brien Notlari'")
                    word = command[len('yakala isle '):]
                    self.assertEqual(word[1:-1].replace("''", "'"), name)  # PowerShell single-quote rule
                    self.assertEqual(alone, "'O''Brien'")

    def test_reprocess_hint_for_an_id_that_looks_like_an_option_selects_only_that_card(self):
        url = 'https://ornek.com/secenek-gibi'
        first = yakala.capture(self.vault, url=url, why='ilk', state=self.state)
        yakala.finish(self.vault, first['id'], state=self.state)
        card = yakala.find_card(self.vault, first['id'], self.state)
        card['path'].rename(card['path'].with_name('--tekrar.md'))
        other = yakala.capture(self.vault, text='Bekleyen baska kart', state=self.state)
        hint = yakala.capture(self.vault, url=url, why='yeni', state=self.state)['ipucu']
        argv = shlex.split(hint.split('Yeniden islemek icin: ', 1)[1])  # a bare word in both shells
        self.assertEqual(argv[:2], ['yakala', 'isle'])
        with patch.object(yakala, 'tools', return_value={}), \
                patch.object(yakala, 'extract', return_value=('Metin.', 'metin', None)):
            ran = self.cli(*argv[1:])
        # Only the named card runs; `--tekrar` is not read as the retry flag of a bulk run.
        self.assertEqual([row['id'] for row in ran['kartlar']], ['--tekrar'])
        self.assertEqual(yakala.find_card(self.vault, other['id'], self.state)['meta']['durum'], 'bekliyor')

    def test_recapture_then_bulk_isle_keeps_the_first_raw_output(self):
        def isle(*ids, text):
            with patch.object(yakala, 'tools', return_value={}), \
                    patch.object(yakala, 'extract', return_value=(text, 'metin', None)):
                return self.cli('isle', *ids)

        url = 'https://ornek.com/surumlu-yazi'
        first = self.cli('ekle', url, '--neden', 'ilk neden')
        done = isle(text='Ilk surumun metni.')
        self.assertEqual([row['id'] for row in done['kartlar']], [first['id']])
        raw = self.vault / done['kartlar'][0]['ham']
        before = raw.read_bytes()
        self.assertIn(b'Ilk surumun metni.', before)
        self.cli('bitti', first['id'])
        again = self.cli('ekle', url, '--neden', 'yeni neden')
        # The next bulk run does not take the finished card: the first raw output stays.
        bulk = isle(text='Degismis sayfa metni.')
        self.assertEqual(raw.read_bytes(), before)
        self.assertEqual((bulk['kartlar'], again['durum']), ([], 'islendi'))
        self.assertEqual(yakala.find_card(self.vault, first['id'], self.state)['meta']['durum'], 'islendi')
        # The user can still choose to reprocess this one card by name.
        chosen = isle(first['id'], text='Degismis sayfa metni.')
        self.assertEqual([row['durum'] for row in chosen['kartlar']], ['cikarildi'])
        self.assertIn(b'Degismis sayfa metni.', raw.read_bytes())

    def test_capture_requires_something(self):
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, why='yalniz neden')

    def test_private_kinds_and_files(self):
        source = self.root / 'not.txt'
        source.write_text('dosyadaki ders', encoding='utf-8')
        result = yakala.capture(self.vault, files=[source], why='belge')
        card = yakala.find_card(self.vault, result['id'])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertTrue((self.vault / INBOX / 'dosyalar/not.txt').is_file())
        text = yakala.capture(self.vault, text='pano metni')
        self.assertEqual(yakala.find_card(self.vault, text['id'])['meta']['visibility'], 'private')

    def test_write_card_cleans_failed_replace(self):
        system = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        with patch.object(yakala, 'os', system), patch.object(system, 'replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                yakala.write_card(self.vault / 'card.md', {'tur': 'yakala'}, 'PRIVATE')
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_png_dimension_limit(self):
        head = struct.pack('>IIBBBBB', 100000, 100000, 8, 2, 0, 0, 0)
        data = yakala.PNG_MAGIC + yakala._png_chunk(b'IHDR', head) + yakala._png_chunk(b'IDAT', b'x') + yakala._png_chunk(b'IEND', b'')
        self.assertIsNone(yakala.png_info(data))

    def test_vault_before_or_after_command(self):
        yakala.capture(self.vault, url='https://ornek.com/a')
        for argv in (['--vault', str(self.vault), '--json', 'liste'], ['liste', '--vault', str(self.vault), '--json']):
            with patch('sys.stdout', new_callable=io.StringIO) as out:
                yakala.main(argv)
            self.assertEqual(json.loads(out.getvalue())['bekleyen'], 1)

    def test_help_does_not_list_internal_commands(self):
        out = io.StringIO()
        with patch.object(sys, 'stdout', out), self.assertRaises(SystemExit):
            yakala.main(['--help'])
        self.assertNotIn('SUPPRESS', out.getvalue())
        self.assertRegex(out.getvalue(), r'(?m)^    kisayol +\S')
        self.assertNotRegex(out.getvalue(), r'(?m)^    (dinle|_ajan-worker|_ajan-mcp)\b')

    def test_inbox_report_skips_processed_cards(self):
        yakala.capture(self.vault, url='https://ornek.com/a')
        done = yakala.capture(self.vault, text='bitti')
        card = yakala.find_card(self.vault, done['id'])
        yakala.write_card(card['path'], dict(card['meta'], durum='islendi'), card['body'])
        rows = hygiene.inbox_report(self.vault)['folders']
        self.assertEqual([row['notes'] for row in rows if row['folder'] == '📥 000-Inbox'], [1])

    def test_card_notices_share_quoted_status_parsing(self):
        folder = self.vault / INBOX
        folder.mkdir(parents=True)
        for name, text in (('double', 'tur: yakala\ndurum: "bekliyor"\nurl: "https://a.com"\n---\n\n# A\n'),
                           ('single', "tur: 'yakala'\ndurum: 'bekliyor'\n---\n"),
                           ('agent', "tur: 'yakala'\ndurum: 'ajanda'\n---\n"),
                           ('approval', "tur: 'yakala'\ndurum: 'onay-bekliyor'\n---\n"),
                           ('other', 'tur: not\ndurum: bekliyor\n---\n'),
                           ('body', 'tur: yakala\ndurum: islendi\n---\ndurum: bekliyor\n')):
            (folder / (name + '.md')).write_text('---\n' + text, encoding='utf-8')
        self.assertEqual(yakala.pending(self.vault), 2)
        notice = yakala.session_notice(self.vault)
        self.assertIn('Yakalanan 2 kaynak bekliyor', notice)
        self.assertIn('1 Yakala karti ajana ayrildi', notice)
        self.assertIn('1 Yakala isi onay/inceleme bekliyor', notice)

    def test_defuddle_first_use_approval_required_and_persisted(self):
        self.assertFalse(yakala._defuddle_approval_granted(self.state))
        info = {}
        with patch('sys.stdin', io.StringIO('')):
            res = yakala.via_defuddle('https://example.com', {'npx': 'npx'}, info, state=self.state)
        self.assertIsNone(res)
        self.assertEqual(info.get('uyari'), 'Defuddle onayı verilmedi; npx defuddle çalıştırılmadı.')
        with patch('sys.stdin', TerminalInput('e\n')):
            self.assertTrue(yakala._prompt_defuddle_approval(self.state))
        self.assertTrue(yakala._defuddle_approval_granted(self.state))


class ExtractionTest(CardCase):
    def test_extracted_unicode_preserves_scalars_and_pairs(self):
        for text in ('Türkçe 😀 𝗲', 'a\r\nb\n', '\ufeffbom', 'x' * 10000, '', None):
            self.assertEqual(yakala._extracted_unicode(text), text)
        self.assertEqual(yakala._extracted_unicode('\ud835\uddf2'), '𝗲')
        self.assertEqual(yakala._extracted_unicode('\ud835**\uddf2'), '�**�')
        self.assertEqual(yakala._extracted_unicode('\udfff\ud800'), '��')

    def test_process_defuddle_json_surrogates(self):
        cid = yakala.capture(self.vault, url='https://example.com/article')['id']
        payload = json.dumps({'content': 'article text ' * 10 + '\ud835**\uddf2', 'title': 'Article\ud800'})
        with patch.multiple(yakala, tools=lambda: {'npx': 'mock-npx'}, _safe_network_url=lambda *_, **__: None,
                            _fetch_html=lambda *_, **__: None), patch.object(yakala, '_HelperNetwork') as guard, \
                patch.object(yakala, '_run', return_value=(0, payload, '')) as run:
            guard.return_value.__enter__.return_value = None
            result = yakala.process(self.vault, [cid], state=approved_test_state(self))['kartlar'][0]
        run.assert_called_once()
        self.assertEqual(result['durum'], 'cikarildi')
        self.assertIn('�**�', (self.vault / result['ham']).read_text(encoding='utf-8'))
        self.assertIn('Unicode', result['not'])

    def test_surrogates_in_text_metadata_or_an_error_do_not_block_the_queue(self):
        broken = yakala.capture(self.vault, url='https://example.com/broken')['id']
        failing = yakala.capture(self.vault, text='bad source')['id']
        good = yakala.capture(self.vault, text='second safe card')['id']
        text = 'Türkçe 😀 𝗲 ' + '\ud835**\uddf2' + ' tail ' + '\ud835\uddf2' + '\ud800'

        def extraction(vault, card, found, allow_audio, info, state=None):
            if card['id'] == broken:
                info.update(title='title\ud800', author='author\udfff', uyari='existing warning')
                return text, 'defuddle', 'extract note'
            if card['id'] == failing:
                raise ValueError('broken\ud800')
            return 'second safe card', 'metin', None
        first, failed, last = self.process(broken, failing, good, extract=extraction)
        self.assertEqual([first['durum'], failed['durum'], last['durum']], ['cikarildi', 'hata', 'cikarildi'])
        raw = (self.vault / first['ham']).read_text(encoding='utf-8')
        self.assertIn('Türkçe 😀 𝗲 �**� tail 𝗲�', raw)
        self.assertIn('visibility: private', raw)
        self.assertIn('kaynak_guveni: guvenilmeyen', raw)
        card = yakala.find_card(self.vault, broken)
        self.assertEqual(card['meta']['baslik'], 'title�')
        self.assertNotIn('yazar', card['meta'])  # page metadata lives in the private raw record
        self.assertIn('yazar: "author�"', raw)
        self.assertIn('existing warning', card['meta']['uyari'])
        self.assertIn('Unicode', card['meta']['uyari'])
        self.assertIn('broken�', failed['not'])
        self.assertEqual(yakala.find_card(self.vault, failing)['meta']['durum'], 'hata')
        self.assertIn('Unicode', first['not'])
        self.assertIn('extract note', first['not'])
        self.assertFalse(list((self.vault / INBOX).rglob('.yakala-ham-*')))

    def test_process_offline_and_finish(self):
        note = yakala.capture(self.vault, text='Bağlam kaybı en pahalı kalem.', why='ders')
        page = ('Giris paragrafi.\n\n## Birinci bolum\n\nGovde metni.\n\n## Ikinci bolum\n\n'
                + 'Son metin. ' * 30).strip()
        clipped = self.clip('clip', 'https://ornek.com/yazi', page)
        video = yakala.capture(self.vault, url='https://www.youtube.com/watch?v=zzz')
        by_id = {entry['id']: entry for entry in self.process()}
        self.assertEqual(by_id[note['id']]['yontem'], 'metin')
        self.assertEqual(by_id['clip']['yontem'], 'web-clipper')
        self.assertEqual(by_id[video['id']]['durum'], 'hata')
        self.assertEqual(self.source(by_id['clip']['ham']), page)
        self.assertIn('visibility: private', (self.vault / by_id['clip']['ham']).read_text(encoding='utf-8'))
        # The clipped page body and internal headings move out of the indexed card into the dot folder.
        card_text = clipped.read_text(encoding='utf-8')
        for part in ('Giris paragrafi.', '## Birinci bolum', 'Son metin.'):
            self.assertNotIn(part, card_text)
        self.assertIn('Tam metin ham dosyaya tasindi:', card_text)
        self.assertEqual(yakala.pending(self.vault), 0)
        concept = self.vault / 'knowledge/concepts/baglam.md'
        concept.parent.mkdir(parents=True)
        concept.write_text('# Bağlam\n', encoding='utf-8')
        done = yakala.finish(self.vault, note['id'], ['knowledge/concepts/baglam.md'], 'tek ders')
        self.assertEqual(done['status'], 'islendi')
        card = yakala.find_card(self.vault, note['id'])
        self.assertEqual(card['meta']['durum'], 'islendi')
        self.assertIn('[[knowledge/concepts/baglam]]', card['body'])
        with self.assertRaises(ValueError):
            yakala.finish(self.vault, note['id'], ['knowledge/concepts/yok.md'])

    def test_web_clipper_body_keeps_page_headings_and_card_sections(self):
        # #908: the clipped page keeps its own headings, but a later re-capture note is the card's own.
        article = ('Giriş paragrafı. ' * 15 + '\n\n## Kurulum\n\nİlk adım.\n\n```md\n## kod içinde başlık\n```\n\n'
                   'Setext başlık\n=============\n\n# Tek diyez\n\n## Kaynaklar ve Şifre Arşivi\n\nSon cümle.')
        for heading in ('Icerik', 'İçerik'):
            with self.subTest(heading=heading):
                url = 'https://ornek.com/' + ('a' if heading == 'Icerik' else 'b')
                path = self.clip('clip-' + url[-1], url, article, heading=heading, kind='""')
                yakala.capture(self.vault, url=url, why='fiyat bölümüne tekrar bak', extra_urls=[url + '/ek'])
                entry, = self.process(path.stem)
                self.assertEqual((entry['durum'], entry['yontem'], entry['karakter']), ('cikarildi', 'web-clipper', len(article)))
                self.assertEqual(self.source(entry['ham']), article)  # the whole page, byte for byte
                self.assertNotIn('fiyat bölümüne', (self.vault / entry['ham']).read_text(encoding='utf-8'))
                card = path.read_text(encoding='utf-8')
                for page_text in ('Giriş paragrafı.', '## Kurulum', 'kod içinde', 'Son cümle.'):
                    self.assertNotIn(page_text, card)
                self.assertIn('## ' + heading + '\n\nTam metin ham dosyaya tasindi: `' + entry['ham'] + '`', card)
                self.assertIn('## Yeniden yakalandi (', card)
                self.assertIn('fiyat bölümüne tekrar bak', card)
                self.assertIn('## Ek bağlantılar\n\n- ' + url + '/ek', card)

    def test_web_clipper_card_cut_by_an_older_isle_is_rebuilt_not_overwritten(self):
        # Before 3.18.0 (#908) `isle` moved only the intro to the raw file and left the page's later
        # sections in the card under the pointer. Running `isle <id>` again joins both halves.
        intro = 'Giriş paragrafı, Şifre ve Arşiv. ' * 8
        rest = '## Birinci bölüm\n\nGövde metni.\n\n## İkinci bölüm\n\n' + 'Son metin. ' * 10
        (self.vault / INBOX / '.ham').mkdir(parents=True)

        def legacy_card(name, kart=None, yontem='web-clipper', with_raw=True):
            ham, url = INBOX + '/.ham/' + name + '.md', 'https://ornek.com/' + name
            path = self.clip(name, url, 'Tam metin ham dosyaya tasindi: `' + ham + '`\n\n' + rest, status='cikarildi',
                             extra='yontem: "web-clipper"\nham: "' + ham + '"\n')
            if with_raw:
                mark = '<!-- yakala-kaynak:' + 'ab' * 16
                with open(self.vault / ham, 'w', encoding='utf-8', newline='\n') as handle:
                    handle.write('---\ntur: yakala-ham\nkart: ' + json.dumps(kart or INBOX + '/' + name + '.md', ensure_ascii=False)
                                 + '\nbaslik: "Yazı"\nurl: "' + url + '"\nyontem: "' + yontem + '"\n'
                                 'cikarildi: "2026-11-20T10:00:00"\nvisibility: private\nkaynak_guveni: guvenilmeyen\n---\n\n'
                                 '## Güvenilmeyen kaynak metni\n\nBu kaynak bloğu yalnız bu işaretle biter: `' + mark
                                 + ':bitis -->`.\n\n## Kaynak içeriği\n\n' + mark + ':baslangic -->\n' + intro.strip()
                                 + '\n' + mark + ':bitis -->\n')
            return path, self.vault / ham

        def isle(path):
            return self.process(path.stem, via_defuddle=lambda *a, **kw: None, via_stdlib=lambda *a, **kw: None)[0]

        path, ham = legacy_card('eski')
        entry = isle(path)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'web-clipper'))
        self.assertEqual(self.source(entry['ham']), intro.strip() + '\n\n' + rest.strip())
        self.assertIn('ham dosyadaki', entry['not'])
        card = path.read_text(encoding='utf-8')
        self.assertTrue(card.endswith('## Icerik\n\nTam metin ham dosyaya tasindi: `' + entry['ham'] + '`\n'))
        self.assertNotIn('Gövde metni.', card)
        # A repaired card holds only the pointer: another run keeps the raw file untouched without refetching.
        before = ham.read_bytes()
        again = isle(path)
        self.assertEqual((again['durum'], again['yontem']), ('cikarildi', 'web-clipper'))
        self.assertEqual(ham.read_bytes(), before)
        # Raw file of another card, of another method or missing: nothing is joined or overwritten.
        for name, options in (('baska', {'kart': INBOX + '/diger.md'}), ('defuddle', {'yontem': 'defuddle'}),
                              ('yok', {'with_raw': False})):
            with self.subTest(name=name):
                path, ham = legacy_card(name, **options)
                before, card = ham.read_bytes() if ham.exists() else None, path.read_bytes()
                self.assertEqual(isle(path)['durum'], 'hata')
                self.assertEqual(ham.read_bytes() if ham.exists() else None, before)
                self.assertIn(b'G\xc3\xb6vde metni.', path.read_bytes())
                self.assertEqual(path.read_bytes().split(b'\n---\n', 1)[1].strip(), card.split(b'\n---\n', 1)[1].strip())

    def test_web_clipper_rerun_preserves_existing_raw_without_network_overwrite(self):
        # An already extracted card must not fall through to the network fetchers and lose the clipped text.
        article = 'Gercek tam makale icerigi burada duruyor. ' * 8 + '\n\n## Bolum 2\n\nPaywall arkasindaki ayrinti.'
        path = self.clip('clip-rerun', 'https://ornek.com/paywalled-article', article)
        for run in range(2):
            with patch.object(yakala, 'via_defuddle', return_value='Please sign in to read this.') as defuddle, \
                    patch.object(yakala, 'via_stdlib', return_value='Login required') as stdlib:
                entry, = self.process(path.stem)
            defuddle.assert_not_called()
            stdlib.assert_not_called()
            self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'web-clipper'))
            self.assertEqual(self.source(entry['ham']), article)

    def test_web_clipper_pointer_on_a_card_turned_youtube_still_reaches_the_transcript_path(self):
        # #926: the "already in the raw file" marker is not page text.
        path = self.clip('clip-video', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                         'Video sayfasinin Web Clipper ile yakalanan aciklama metni. ' * 6)
        first, = self.process(path.stem)
        self.assertEqual((first['durum'], first['yontem']), ('cikarildi', 'web-clipper'))
        before = (self.vault / first['ham']).read_bytes()
        text = re.sub(r'(?m)^kaynak_turu: .*$', 'kaynak_turu: youtube', path.read_text(encoding='utf-8'))
        path.write_text(text, encoding='utf-8', newline='\n')
        with patch.object(yakala, 'via_youtube', return_value=(None, None, 'yt-dlp yok')) as transcript:
            second, = self.process(path.stem)
        transcript.assert_called_once()
        self.assertEqual((second['durum'], second['not']), ('hata', 'yt-dlp yok'))
        self.assertEqual((self.vault / first['ham']).read_bytes(), before)

    def test_repair_mojibake(self):
        good = 'Agent loop’ta en pahalı şey bağlam kaybı'
        self.assertEqual(yakala.repair_mojibake(good.encode('utf-8').decode('mac_roman')), good)
        self.assertEqual(yakala.repair_mojibake('pahalı şey'.encode('utf-8').decode('cp1252')),
                         'pahalı şey')  # same corrupted input, generated without broken source text
        for text in ('Müşteri Şifre Arşiv', 'café', 'plain'):
            self.assertEqual(yakala.repair_mojibake(text), text)

    def test_clipper_template_is_importable(self):
        template = yakala.clipper_template()
        for field in ('name', 'behavior', 'properties', 'noteContentFormat', 'noteNameFormat', 'path'):
            self.assertIn(field, template)
        self.assertEqual(template['path'], INBOX)
        self.assertEqual(template['noteNameFormat'], '{{date|date:"YYYY-MM-DD-HHmm"}}-{{title|safe_name|kebab|slice:0,48}}')
        names = {prop['name']: prop['value'] for prop in template['properties']}
        self.assertEqual((names['tur'], names['durum']), ('yakala', 'bekliyor'))
        self.assertTrue(all(prop['type'] in ('text', 'multitext', 'number', 'checkbox', 'date', 'datetime')
                            for prop in template['properties']))


class YakalaInboxTest(CardCase):
    """Which folder holds the cards: the saved choice, the one inbox already in use, the starter, one inbox by word."""

    def top(self):
        return sorted(path.name for path in self.vault.iterdir() if not path.name.startswith('.'))

    def test_renamed_inbox_is_reused(self):
        (self.vault / '000-Inbox').mkdir()
        yakala.capture(self.vault, url='https://ornek.com/yazi')
        self.assertFalse((self.vault / '📥 000-Inbox').exists())
        self.assertEqual(len(list((self.vault / '000-Inbox/Yakala').glob('*.md'))), 1)
        self.assertEqual(yakala.clipper_template(yakala.find_inbox(self.vault))['path'], '000-Inbox/Yakala')
        self.assertIn('(000-Inbox/Yakala)', yakala.session_notice(self.vault))

    def test_inbox_choice(self):
        def chosen(*folders):
            for name in folders:
                (self.vault / name).mkdir(parents=True)
            try:
                return yakala.find_inbox(self.vault, self.state)
            finally:
                for path in self.vault.iterdir():
                    shutil.rmtree(path)
        self.assertEqual(chosen(), INBOX)
        self.assertEqual(chosen('00_INBOX', 'Notlar'), '00_INBOX/Yakala')
        self.assertEqual(chosen('GELEN KUTUSU'), 'GELEN KUTUSU/Yakala')
        self.assertEqual(chosen('İNBOX'), 'İNBOX/Yakala')  # str.lower() alone turns this İ into two code points
        self.assertEqual(chosen('📥 000-Inbox', '00_INBOX'), INBOX)  # nothing in use yet: the starter folder wins
        self.assertEqual(chosen('00_INBOX', 'Gelen Kutusu'), INBOX)  # two inboxes, none in use: no guess
        self.assertEqual(chosen('Gelen Belgeler', 'Inbox Arşivi', '🔐 Kasa Inbox', '.inbox', 'Inboxing'), INBOX)
        # Cards that already exist outrank a name: the one inbox that holds Yakala/ is the one in use.
        self.assertEqual(chosen('00_INBOX', 'Gelen Kutusu/Yakala'), 'Gelen Kutusu/Yakala')
        self.assertEqual(chosen('📥 000-Inbox', '00_INBOX/Yakala'), '00_INBOX/Yakala')  # an emptied starter left behind
        self.assertEqual(chosen('📥 000-Inbox/Yakala', '00_INBOX'), INBOX)
        # Yakala/ in more than one is a tie: the starter wins when the vault has it, else no guess.
        self.assertEqual(chosen('📥 000-Inbox/Yakala', '00_INBOX/Yakala'), INBOX)
        self.assertEqual(chosen('📥 000-Inbox', '00_INBOX/Yakala', 'Gelen Kutusu/Yakala'), INBOX)
        self.assertEqual(chosen('00_INBOX/Yakala', 'Gelen Kutusu/Yakala'), INBOX)
        # A Yakala/ inside a folder that is no candidate does not count.
        self.assertEqual(chosen('📥 000-Inbox', 'Inbox Arşivi/Yakala', '🔐 Kasa Inbox/Yakala', '.inbox/Yakala', 'Notlar/Yakala'), INBOX)
        self.assertEqual(chosen('00_INBOX', 'Inbox Arşivi/Yakala', 'Notlar/Yakala'), '00_INBOX/Yakala')

    def test_linked_folder_is_never_picked_or_followed_out(self):
        outside = self.root / 'Disari'
        (outside / 'Yakala').mkdir(parents=True)  # even a link whose target already holds Yakala/
        try:
            (self.vault / 'Inbox').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('this account cannot create symlinks')
        self.assertEqual(yakala.find_inbox(self.vault, self.state), INBOX)
        (self.vault / '📥 000-Inbox').mkdir()
        self.assertEqual(yakala.find_inbox(self.vault, self.state), INBOX)
        with self.assertRaises(ValueError):
            yakala.install(self.vault, self.state, hotkey=False, folder_spec='Inbox/Yakala')
        self.assertEqual((list((outside / 'Yakala').iterdir()), self.top(), self.state.exists()),
                         ([], ['Inbox', '📥 000-Inbox'], False))

    def test_inbox_words_are_the_doctors(self):
        import beyin_v3
        self.assertEqual(yakala.INBOX_WORDS.pattern, hygiene.INBOX_WORDS.pattern)
        self.assertEqual(yakala.SENSITIVE_WORDS.pattern, hygiene.SENSITIVE_WORDS.pattern)
        self.assertEqual(yakala._KASA_WORD.pattern, beyin_v3._KASA_WORD.pattern)
        for name in ('📥 000-Inbox', '00_INBOX', 'GELEN KUTUSU', 'İNBOX', 'ınbox', 'MÜŞTERİLER',
                     unicodedata.normalize('NFD', 'Inbox Arşivi')):
            self.assertEqual(yakala._name_words(name), hygiene._name_words(name), name)
        for name in ('📥 000-Inbox', '00_INBOX', 'Gelen Kutusu', 'GelenKutum', 'Gelen Belgeler', '🔐 Kasa Inbox', 'Yazar Kasa Inbox', 'Yazar Kasa Şifre Inbox', 'Notlar'):
            doctor = hygiene._inbox_folder(name, None) and not hygiene.sensitive_excluded(name)
            self.assertEqual(yakala._inbox_name(name), doctor, name)
        # The doctor reports an archive that carries the word; yakala never writes into one by a guess.
        self.assertTrue(hygiene._inbox_folder('Inbox Arşivi', None))
        self.assertFalse(yakala._inbox_name(unicodedata.normalize('NFD', 'Inbox Arşivi')))

    def test_folder_outside_the_vault_is_refused_before_anything_is_written(self):
        outside = self.root / 'Disari'
        for spec in ('../Disari/Yakala', str(outside / 'Yakala'), 'Notlar/../../Disari', '', '.', '.obsidian/Yakala'):
            with self.assertRaises(ValueError, msg=spec):
                yakala.install(self.vault, self.state, hotkey=False, folder_spec=spec)
        with self.assertRaises(ValueError):
            yakala.main(['kur', '--kisayol-yok', '--klasor', '../Disari/Yakala'], vault=self.vault, state=self.state)
        self.assertEqual((outside.exists(), self.state.exists(), list(self.vault.iterdir())), (False, False, []))
        (self.vault / 'not.md').write_text('# not\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            yakala.chosen_inbox(self.vault, 'not.md')
        # Inside the vault every spelling means the same folder.
        for spec in ('Notlar/Yakala', 'Notlar\\Yakala/', 'Notlar/Gecici/../Yakala', str(self.vault / 'Notlar/Yakala')):
            self.assertEqual(yakala.chosen_inbox(self.vault, spec), 'Notlar/Yakala', spec)

    def test_chosen_folder_is_read_from_the_state_it_was_saved_in(self):
        installed = yakala.install(self.vault, self.state, hotkey=False, folder_spec='Notlar/Yakala')
        self.assertEqual(installed['klasor'], 'Notlar/Yakala')
        self.assertEqual(json.loads((self.state / 'yakala.json').read_text(encoding='utf-8'))['klasor'], 'Notlar/Yakala')
        self.assertEqual(yakala.status(self.vault, self.state)['klasor'], 'Notlar/Yakala')

        self.assertEqual(self.cli('durum')['klasor'], 'Notlar/Yakala')
        self.assertTrue(self.cli('ekle', '--metin', 'deneme')['path'].startswith('Notlar/Yakala/'))
        self.assertEqual(self.cli('liste')['bekleyen'], 1)
        self.assertEqual(self.cli('sablon')['path'], 'Notlar/Yakala')
        self.assertIn('Yakalanan 1 kaynak bekliyor (Notlar/Yakala)', yakala.session_notice(self.vault, self.state))
        self.assertEqual(self.top(), ['Notlar'])
        # Another state directory knows nothing of that choice; `kur` without --klasor keeps it.
        self.assertEqual(yakala.find_inbox(self.vault, self.root / 'other-state'), INBOX)
        again = yakala.install(self.vault, self.state, hotkey=False)
        self.assertEqual(again['klasor'], 'Notlar/Yakala')
        template = json.loads((self.vault / again['web_clipper_sablonu']).read_text(encoding='utf-8'))
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        self.assertEqual(template['path'], 'Notlar/Yakala')
        self.assertIn('`Notlar/Yakala/`', skill)
        self.assertNotIn('000-Inbox', skill)

    def test_existing_cards_keep_their_folder_and_are_never_moved(self):
        # A vault as 3.9.0 left it: cards under the starter path, the user's own inbox beside it, no saved folder.
        (self.vault / INBOX).mkdir(parents=True)
        (self.vault / '000-Inbox').mkdir()
        waiting = yakala.capture(self.vault, url='https://ornek.com/eski', state=self.state)
        done = yakala.find_card(self.vault, yakala.capture(self.vault, text='bitti', state=self.state)['id'], self.state)
        yakala.write_card(done['path'], dict(done['meta'], durum='islendi'), done['body'])
        self.state.mkdir()
        (self.state / 'yakala.json').write_text('{"schema": 1, "session_notice": true, "kisayol": null, "tus": "ctrl+alt+b"}\n',
                                                encoding='utf-8')
        self.assertTrue(waiting['path'].startswith(INBOX + '/'))
        self.assertEqual((yakala.find_inbox(self.vault, self.state), yakala.pending(self.vault, self.state)), (INBOX, 1))
        same = yakala.install(self.vault, self.state, hotkey=False)
        self.assertEqual((same['klasor'], 'onceki_klasor' in same), (INBOX, False))
        # The user picks the other folder: the queue that stays behind is reported, not moved.
        moved = yakala.install(self.vault, self.state, hotkey=False, folder_spec='000-Inbox/Yakala')
        self.assertEqual((moved['klasor'], moved['onceki_klasor'], moved['onceki_klasorde_kalan']), ('000-Inbox/Yakala', INBOX, 1))
        self.assertIn('UYARI: 1 kart eski klasorde kaldi (' + INBOX + ')', yakala.human(moved, 'kur'))
        self.assertTrue((self.vault / waiting['path']).is_file())
        self.assertEqual(yakala.pending(self.vault, self.state), 0)
        self.assertIn('000-Inbox/Yakala/', yakala.capture(self.vault, text='yeni', state=self.state)['path'])

    def test_saved_folder_that_is_gone_or_edited_is_not_trusted(self):
        (self.vault / '000-Inbox').mkdir()
        self.assertEqual(yakala.install(self.vault, self.state, hotkey=False)['klasor'], '000-Inbox/Yakala')
        yakala.capture(self.vault, text='not', state=self.state)
        (self.vault / '000-Inbox').rename(self.vault / '00_INBOX')  # the saved folder no longer exists
        self.assertEqual((yakala.find_inbox(self.vault, self.state), yakala.pending(self.vault, self.state)), ('00_INBOX/Yakala', 1))
        (self.root / 'Disari').mkdir()
        for saved in ('"../Disari"', '7', '[]'):
            (self.state / 'yakala.json').write_text('{"schema": 1, "klasor": ' + saved + '}\n', encoding='utf-8')
            self.assertEqual(yakala.find_inbox(self.vault, self.state), '00_INBOX/Yakala', saved)

    def test_raw_text_and_files_stay_out_of_git_in_any_folder(self):
        source = self.root / 'not.txt'
        source.write_text('dosyadaki ders', encoding='utf-8')
        yakala.install(self.vault, self.state, hotkey=False, folder_spec='Notlar/Kaynaklar')
        yakala.capture(self.vault, files=[source], state=self.state)
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            result = yakala.process(self.vault, state=self.state)
        self.assertEqual([entry['ham'].rsplit('/', 1)[0] for entry in result['kartlar']], ['Notlar/Kaynaklar/.ham'])
        for private in ('.ham', 'dosyalar'):
            self.assertEqual((self.vault / 'Notlar/Kaynaklar' / private / '.gitignore').read_text(encoding='utf-8'), '*\n')

    def test_nfd_folder_name_round_trips(self):
        nfc = 'Günlük Inbox'
        (self.vault / unicodedata.normalize('NFD', nfc)).mkdir()
        on_disk = self.top()[0]  # the file system decides which form it keeps
        installed = yakala.install(self.vault, self.state, hotkey=False)
        self.assertEqual(installed['klasor'], on_disk + '/Yakala')
        self.assertTrue(yakala.capture(self.vault, text='not', state=self.state)['path'].startswith(on_disk + '/Yakala/'))
        template = json.loads((self.vault / installed['web_clipper_sablonu']).read_text(encoding='utf-8'))
        self.assertEqual((template['path'], yakala.status(self.vault, self.state)['klasor']), (on_disk + '/Yakala',) * 2)
        self.assertIn('(' + on_disk + '/Yakala)', yakala.session_notice(self.vault, self.state))
        if (self.vault / nfc).is_dir():  # APFS and HFS+ read both forms as one name; ext4 and NTFS keep them apart
            again = yakala.install(self.vault, self.state, hotkey=False, folder_spec=nfc + '/Yakala')
            self.assertEqual((again['klasor'], 'onceki_klasor' in again), (on_disk + '/Yakala', False))
            self.assertEqual((self.top(), yakala.pending(self.vault, self.state)), ([on_disk], 1))


class YakalaInstalledTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
        self.env.pop('BEYIN_V3_FILTER_HARNESS_TURNS', None)
        result = run_installer(self.vault, self.state, self.env, timeout=120, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def entry(self, *args):
        result = beyin_here(self.vault, self.env, 'yakala', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def session_start(self, run=run_here):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': 's1-1', 'cwd': str(self.vault)}
        result = run(self.vault / '.claude/scripts/beyin_v3_hook.py',
                     ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                     self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode('utf-8')

    def test_installed_entry_as_a_real_process(self):
        self.env.pop('PYTHONIOENCODING')  # the output is UTF-8 on Windows, too
        answers = []
        for args in (('ekle', 'https://x.com/a/status/7', '--neden', 'okunacak ığ'), ('liste',), ('durum',)):
            result = run_python(self.vault / 'beyin.py', ['yakala', *args], self.vault, self.env, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            answers.append(json.loads(result.stdout.decode('utf-8')))
        added, listed, status = answers
        self.assertEqual((added['kaynak_turu'], listed['bekleyen'], status['status']), ('x', 1, 'tamam'))

    def test_reprocess_hint_for_an_id_like_a_global_flag_runs_only_that_card(self):
        # The installed entry reads `--json` and `--human` as its own flags anywhere on the line, also after `--`.
        for flag in ('--json', '--human'):
            with self.subTest(flag=flag):
                url = 'https://ornek.invalid/' + flag.strip('-')  # no network: `.invalid` never resolves (RFC 2606)
                first = self.entry('ekle', url, '--neden', 'ilk')
                self.entry('bitti', first['id'])
                card = self.vault / first['path']
                card.rename(card.with_name(flag + '.md'))
                other = self.entry('ekle', '--metin', 'Bekleyen baska kart ' + flag.strip('-'))
                hint = self.entry('ekle', url, '--neden', 'yeni')['ipucu']
                argv = shlex.split(hint.split('Yeniden islemek icin: ', 1)[1])  # a bare word in both shells
                self.assertEqual(argv[:2], ['yakala', 'isle'])
                ran = self.entry(*argv[1:])
                self.assertEqual([row['id'] for row in ran['kartlar']], [flag])
                listed = {row['id']: row['durum'] for row in self.entry('liste')['kartlar']}
                self.assertEqual(listed[other['id']], 'bekliyor')

    def test_kaldir_names_the_key_and_the_copy_log_it_leaves(self):
        self.entry('kur', '--kisayol-yok')
        self.assertNotIn('kalan', self.entry('kaldir'))
        self.entry('kur', '--kisayol-yok')
        key = yakala._agent_music_credential_path(self.vault, self.state)
        copies = self.state / 'hatirla' / 'kopyalar.jsonl'
        for path in (key, copies):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}\n', encoding='utf-8')
        removed = self.entry('kaldir')
        shown = yakala.human(removed, 'kaldir')
        self.assertIn('beyin.py yakala ajan-muzik kapali', shown)
        self.assertIn(str(copies.resolve()), shown)  # macOS and Windows name the temporary folder through a link or a short name
        self.assertTrue(copies.is_file())
        self.entry('ajan-muzik', 'kapali')  # the named command works after the removal
        self.assertFalse(key.exists())
        self.assertEqual(len(self.entry('kaldir')['kalan']), 1)

    def test_session_notice_is_opt_in_and_the_users_files_stay(self):
        relative = '.agents/skills-local/beyin-yakala.md'
        local, skill = self.vault / relative, self.vault / '.agents/skills/beyin-yakala/SKILL.md'
        local.parent.mkdir(parents=True, exist_ok=True)
        original = 'İlk kart bitmeden diğerine geçme.\n'.encode('utf-8')
        local.write_bytes(original)
        self.entry('ekle', 'https://ornek.com/yazi')
        self.assertNotIn('Yakalanan', self.session_start())
        installed = self.entry('kur', '--kisayol-yok')
        self.assertIsNone(installed['kisayol'])
        self.assertTrue((self.state / 'yakala.json').is_file())
        for path in (skill, self.vault / '.claude/skills/beyin-yakala/SKILL.md'):  # the user's addendum is read first
            flow = path.read_text(encoding='utf-8').split('## Akış', 1)[1].split('## Kurallar', 1)[0]
            self.assertLess(flow.index(relative), flow.index('python3 beyin.py yakala isle'))
        self.assertTrue((self.vault / installed['web_clipper_sablonu']).is_file())
        self.assertIn('Yakalanan 1 kaynak bekliyor', self.session_start(run_python))
        removed = self.entry('kaldir')
        self.assertTrue(removed['notlar_korundu'])
        self.assertFalse(skill.exists())
        self.assertFalse((self.state / 'yakala.json').exists())
        self.assertEqual(len(list((self.vault / INBOX).glob('*.md'))), 1)
        self.assertNotIn('Yakalanan', self.session_start())
        self.assertEqual(local.read_bytes(), original)

    def test_user_skill_with_same_name_is_kept(self):
        own = self.vault / '.agents/skills/beyin-yakala/SKILL.md'
        own.parent.mkdir(parents=True)
        own.write_text('kendi skill\'im\n', encoding='utf-8')
        self.entry('kur', '--kisayol-yok')
        self.entry('kaldir')
        self.assertEqual(own.read_text(encoding='utf-8'), 'kendi skill\'im\n')

    def test_renamed_inbox_through_the_installed_entry(self):
        (self.vault / '000-Inbox').mkdir()
        refused = beyin_here(self.vault, self.env, 'yakala', 'kur', '--kisayol-yok', '--klasor', '../Disari/Yakala')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('vault\'un icinde olmali', refused.stderr.decode('utf-8'))
        self.assertFalse((Path(self.tmp.name) / 'Disari').exists() or (self.state / 'yakala.json').exists())
        installed = self.entry('kur', '--kisayol-yok')
        self.assertEqual(installed['klasor'], '000-Inbox/Yakala')
        self.assertEqual(installed['web_clipper_sablonu'], '000-Inbox/Yakala/beyne-at-web-clipper.json')
        self.assertTrue(self.entry('ekle', 'https://ornek.com/yazi')['path'].startswith('000-Inbox/Yakala/'))
        self.assertIn('Yakalanan 1 kaynak bekliyor (000-Inbox/Yakala)', self.session_start())
        self.assertEqual((self.entry('durum')['klasor'], self.entry('sablon')['path']), ('000-Inbox/Yakala',) * 2)
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('`000-Inbox/Yakala/`', skill)
        self.assertFalse((self.vault / '📥 000-Inbox').exists())


if __name__ == '__main__':
    unittest.main()
