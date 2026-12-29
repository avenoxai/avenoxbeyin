"""Capture, extract, install and uninstall in disposable vaults."""
import ast
import contextlib
import ctypes
import errno
import io
import itertools
import json
import os
from pathlib import Path
import plistlib
import random
import re
import shlex
import shutil
import subprocess
from subprocess import CompletedProcess
import sys
import unicodedata
import unittest
from unittest.mock import MagicMock, Mock, patch

from v3_yakala_pano_gizli_test import linux_clipboard
from v3_package_helpers import ScratchDirectory, clean_environ
from v3_yakala_helpers import (NO_TOOLS, SCRIPTS, InstalledCase, YakalaCase, approved_test_state, fake_dns,
                               offline_completeness, source_text, yakala)

INBOX = '📥 000-Inbox/Yakala'

VIDEO = 'https://www.youtube.com/watch?v=Wqq0mwYmhcQ'
DUBS = ('ar', 'bn', 'de-DE', 'es-US', 'fr-FR', 'hi', 'id', 'it', 'iw', 'ja', 'ko', 'ml', 'nl-NL', 'pa', 'pl', 'pt-BR',
        'ru', 'ta', 'te', 'uk')
ENGLISH = 'So, I gave the same prompt to both models across four different builds and wrote down what every run cost.'
ARABIC = 'لذا، قمتُ بتطبيق نفس التعليمات على النموذجين في أربع تجارب مختلفة، ثم سجّلتُ تكلفة كل تجربة منها بالتفصيل.'
TURKISH = 'Aynı istemi iki modele de verdim; ölçtüğüm maliyeti şöyle yazdım: İstanbul, Iğdır, Çorum, Şırnak, Ödemiş, Ünye.'

def caption(source, target=None):
    """One automatic caption entry as yt-dlp lists it; `tlang` marks a machine translation of `source`."""
    url = 'https://www.youtube.com/api/timedtext?v=Wqq0mwYmhcQ&kind=asr&lang=' + source + ('&tlang=' + target if target else '')
    return [{'ext': ext, 'url': url + '&fmt=' + ext} for ext in ('json3', 'vtt')]

def video(language=None, audio=(), manual=(), recognised=(), translated=()):
    """The part of a `yt-dlp -J` answer the capture reads. `audio` is (language, language_preference) pairs."""
    automatic = {track: caption(track.removesuffix('-orig')) for track in recognised}
    for track in translated:  # the untranslated entry, if any, comes first; yt-dlp takes the last one
        automatic[track] = automatic.get(track, []) + caption('uk', track)
    return {'id': 'Wqq0mwYmhcQ', 'title': 'I Tested Two Models', 'language': language,
            'formats': [{'format_id': '251-' + str(index), 'acodec': 'opus', 'language': code, 'language_preference': mark}
                        for index, (code, mark) in enumerate(audio)],
            'subtitles': {track: [{'ext': 'vtt', 'url': 'https://www.youtube.com/api/timedtext?lang=' + track}] for track in manual},
            'automatic_captions': automatic}

TR_AUDIO = {'video': video('tr', audio=[('tr', -1)]), 'audio': TURKISH}  # no captions: only the sound is left
EN_TRACK = video('en', audio=[('en', -1)], recognised=['en-orig'])
TAGS = '[Music] [Applause] ' * 10
LOOP = 'thank you for watching ' * 30
VOCABULARY = [''.join(letters) for letters in itertools.product('abcdefghij', repeat=3)]

def dubbed():
    """Like the video in #277: spoken English, 20 automatic dubs, one `-orig` track per audio track."""
    return video('en-US', audio=[('en-US', 10)] + [(code, -1) for code in DUBS],
                 recognised=['en', 'en-orig'] + [code + '-orig' for code in DUBS],
                 translated=['en', 'tr'] + [code for code in DUBS])

def defuddle(language, words=None):
    """A `defuddle parse --json` answer; without words the video has no transcript, only its description."""
    body = '## Transcript\n\n### Intro\n\n**0:00** · ' + words if words else 'Video description without a transcript. ' * 4
    return {'title': 'I Tested Two Models', 'author': 'Kanal', 'published': '2026-09-16T05:37:48-07:00', 'site': 'YouTube',
            'language': language, 'content': '![](' + VIDEO + ')\n\n' + body}

def desktop_exec_argv(text):
    """Read Desktop Entry escapes, Exec quoting, then percent field codes independently."""
    line = next(item[5:] for item in text.split('\n') if item.startswith('Exec='))
    escapes = {'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}
    value = re.sub(r'\\(.)', lambda m: escapes[m[1]], line)
    args, end = [], 0
    for match in re.finditer(r'"((?:\\["`$\\]|[^"`$\\])*)"|([^\s"\'\\><~|&;$*?#()`]+)', value):
        assert not value[end:match.start()].strip()
        end = match.end()
        arg = re.sub(r'\\(.)', r'\1', match[1]) if match[1] is not None else match[2]
        assert '%' not in arg.replace('%%', '')
        args.append(arg.replace('%%', '%'))
    assert not value[end:].strip()
    return args

class YakalaUnitTest(YakalaCase):
    def setUp(self):
        self.make_vault(ScratchDirectory(prefix='v3-yakala-unit-'))
        self.agent = self.root / 'agent.plist'
        self.start(fake_dns())

    def test_addresses_of_one_page_share_a_key_and_no_two_pages_do(self):
        wiki, form, page = 'https://tr.wikipedia.org/wiki/', 'https://kurum.example/duyuru.do', 'https://example.org/yazi'
        video, box = 'https://www.youtube.com/watch?v=abcdEF1234', 'https://mail.google.com/mail/u/0/'
        mail, other_mail = 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtR', 'FMfcgzQXKWdJbXqLrTnPvHsZkCwGmBtS'
        pages = (
            [wiki + 'İstanbul', wiki + '%C4%B0stanbul'], ['https://a.com/%C4%B0'], ['https://a.com/I'],
            ['https://a.com/ara?q=çay#/şeker', 'https://a.com/ara?q=%c3%a7ay#/%c5%9feker'], ['https://a.com/a%2Fb'], ['https://a.com/a/b'],
            [form + '?id=5', form + ';jsessionid=A1B2.node1?id=5', form + ';JSESSIONID=C3D4?id=5'],
            [form + ';id=41', form + ';jsessionid=A1;id=41'], [form + ';id=42'],
            [video, 'https://youtu.be/abcdEF1234?t=40', video + '&list=x', video + '&feature=youtu.be',
             'https://www.youtube.com/shorts/abcdEF1234'], [video.replace('www.', 'not')],
            ['https://twitter.com/a/status/42', 'https://x.com/b/status/42?s=20'],
            ['https://example.org:444/path'], ['https://example.org:445/path'],
            ['https://example.org/x#/one'], ['https://example.org/x#/two'],
            [page, page + '?utm_source=chatgpt.com', page + '?utm_source=a&utm_medium=b', page + '?fbclid=IwAR0', page + '?gclid=x'],
            [page + '?id=5', page + '?id=5&utm_source=a'], [page + '?id=6'], [page + '?utm=5'], [page + '?xutm_source=a'],
            [page + '?q=utm_source'], [page + '?gclid_page=2'], [page + '?utm_zone=35'], [page + '?utm_zone=36'],
            [page + '?utm_source=x;id=5'], [page + '?utm_source=x;id=6'],
            [box + folder + mail for folder in ('#all/', '#inbox/', '#search/fatura+mart/', '#label/%C4%B0%C5%9F/')]
            + [box + '#inbox/' + mail + '?projector=1'],
            [box + '#inbox/' + other_mail], [box, box + '#inbox'], [box.replace('/0/', '/1/') + '#inbox/' + mail])
        keys = [set(map(yakala.canonical, group)) for group in pages]
        self.assertTrue(all(len(group) == 1 for group in keys), keys)
        self.assertEqual(len(set.union(*keys)), len(pages))
        card_id = yakala.capture(self.vault, url=box + '#inbox/' + mail)['id']
        again = yakala.capture(self.vault, url=box + '#inbox/' + other_mail, text='başka mailin metni')
        self.assertEqual(again['status'], 'yakalandi')
        self.assertIsNone(yakala.extract(self.vault, yakala.find_card(self.vault, card_id), {})[0])

    def test_the_answers_hide_the_secrets_of_the_cards_when_the_filter_is_on(self):
        key = 'ghp_' + 'A1b2' * 9
        card = yakala.capture(self.vault, text='Not metni', title='Sunucu ' + key, why='parola: ' + key, state=self.state)
        plain = self.cli('liste')
        self.assertIn(key, json.dumps(plain))
        settings = self.vault / '.beyin-preferences.json'
        settings.write_text(json.dumps({'secret_filter': False}), encoding='utf-8')
        self.assertEqual(self.cli('liste'), plain)
        settings.write_text(json.dumps({'secret_filter': True}), encoding='utf-8')
        listed = self.cli('liste')
        self.assertEqual({**plain['kartlar'][0], 'baslik': 'Sunucu [REDACTED]'}, listed['kartlar'][0])
        self.state.mkdir(exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')
        with self.assertRaises(ValueError):  # said before the work
            self.cli('isle')
        self.assertEqual(yakala.find_card(self.vault, card['id'], self.state)['meta']['durum'], 'bekliyor')
        (self.state / 'secret-patterns.txt').write_text('abcd\n', encoding='utf-8')
        done = self.cli('isle')
        self.assertNotIn(key, json.dumps(done))
        self.assertEqual((done['kartlar'][0]['id'], done['kartlar'][0]['durum']), (card['id'], 'cikarildi'))
        self.assertIn(key, (self.vault / card['path']).read_text(encoding='utf-8'))

    def test_only_session_and_tracking_parameters_can_change_without_splitting_a_card(self):
        base = 'https://example.org/'
        first = base + 'app/urun;id=41'
        second = base + 'app/urun;id=42'
        yakala.capture(self.vault, url=first)
        saved = yakala.capture(self.vault, text=second, why='Mavi model')
        again = yakala.capture(self.vault, url=base + 'app;jsessionid=A/urun;JSESSIONID=B;id=42?utm_source=x', why='Stokta')
        self.assertEqual(again['id'], saved['id'])
        bodies = {card['meta']['url']: card['body'] for card in yakala.cards(self.vault)}
        self.assertNotIn('Mavi model', bodies[first])
        for word in ('Mavi model', 'Stokta'):
            self.assertIn(word, bodies[second])
        for other in (second + '?jsessionid=A', second.replace(';id', ';myjsessionid')):
            self.assertNotEqual(yakala.canonical(second), yakala.canonical(other))
        sources = yakala.windows_sources({'url': first}, second, fresh=True)
        self.assertEqual({s['key']: (s['value'], s['on']) for s in sources}, {'s': (first, True), 'p': (second, False)})

    def test_gmail_search_and_label_pages_do_not_share_a_thread_or_the_inbox(self):
        base = 'https://mail.google.com/mail/u/0/#'
        token = 'A1234567890123456'
        routes = ['inbox', 'search/one', 'search/two', 'label/one', 'inbox/' + token]
        ids = [yakala.capture(self.vault, url=base + route)['id'] for route in routes]
        self.assertEqual(len(set(ids)), len(routes))
        for folder in ('search/one/', 'label/one/'):
            saved = yakala.capture(self.vault, url=base + folder + token)
            self.assertEqual(saved['id'], ids[-1])
        self.assertEqual(yakala.capture(self.vault, url=base + 'search/one')['id'], ids[1])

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

    def test_clipboard_uses_tk_when_wayland_is_missing_or_fails(self):
        root = Mock(**{'clipboard_get.return_value': 'tk panosu: Şifre'})
        self.start(patch.object(sys, 'platform', 'linux'), patch.dict(os.environ, WAYLAND_DISPLAY='wayland-1'),
                   patch.object(yakala, '_which', return_value='/usr/bin/wl-paste'))
        for failure in (CompletedProcess([], 1, b''), CompletedProcess([], 0, b''),
                        subprocess.TimeoutExpired('wl-paste', 2), PermissionError()):
            with self.subTest(failure=failure), patch.object(subprocess, 'run', side_effect=[failure] * 6):
                self.assertEqual(yakala._clipboard(root), 'tk panosu: Şifre')
                self.assertEqual(yakala._clipboard(Mock(**{'clipboard_get.side_effect': RuntimeError()})), '')
        del os.environ['WAYLAND_DISPLAY']
        with patch.object(yakala, '_which', side_effect={'wl-paste': '/usr/bin/wl-paste'}.get), patch.object(subprocess, 'run') as run:
            self.assertEqual(yakala._clipboard(root), 'tk panosu: Şifre')
            run.assert_not_called()

    def test_mail_names_and_article_slugs(self):
        for page in ('https://www.icloud.com/notes/', 'https://www.icloud.com/mailing-list', 'https://yandex.com.tr/mail-nedir',
                     'https://mail.yandex.example.org/', 'https://yahoo.com/news', 'https://notmail.yahoo.com/'):
            self.assertEqual(yakala.kind_of(page), 'makale', page)
        self.assertEqual(yakala.kind_of(None, app='Mail'), 'mail')
        for address, name in (('https://tr.wikipedia.org/wiki/%C4%B0stanbul', 'tr-istanbul'),
                              ('https://site.com/%C3%A7ay-fiyat%C4%B1.html', 'site-cay-fiyati'),
                              ('https://site.com/a%20b%2Fc', 'site-a-b-c'), ('https://site.com/%2E%2E%2Fx', 'site-x'),
                              ('https://site.com/%FF%00', 'site'), ('https://site.com/yazi.html', 'site-yazi')):
            with self.subTest(address=address):
                self.assertEqual(yakala.url_slug(address), name)

    def cli(self, *argv):
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(yakala.main(['--json', *argv], vault=self.vault, state=self.state), 0)
        return json.loads(out.getvalue())

    def test_recapture_keeps_each_card_state_and_says_how_to_reprocess(self):
        for index, before in enumerate(('islendi', 'cikarildi', 'hata', 'bekliyor', 'ajanda', 'onay-bekliyor')):
            with self.subTest(before=before):
                url = 'https://ornek.com/yazi-' + str(index)
                first = yakala.capture(self.vault, url=url, why='ilk neden')
                self.edit(self.vault / first['path'], durum=before)
                again = self.cli('ekle', url, '--neden', 'yeni neden')
                self.assertEqual((again['id'], again['durum']), (first['id'], before))
                body = yakala.find_card(self.vault, first['id'], self.state)['body']
                self.assertIn('ilk neden', body)
                self.assertIn('yeni neden', body.split('## Yeniden yakalandi', 1)[1])
                expected = before in ('islendi', 'cikarildi', 'hata')
                self.assertEqual('ipucu' in again, expected)
                self.assertEqual('yakala isle' in yakala.human(again, 'ekle'), expected)
        # A replay of one delivery is not a new capture either.
        url = 'https://ornek.com/tekrar-gonderim'
        first = yakala.capture(self.vault, url=url, why='ilk', state=self.state, capture_id='a' * 32)
        yakala.finish(self.vault, first['id'], state=self.state)
        replay = yakala.capture(self.vault, url=url, why='ilk', state=self.state, capture_id='a' * 32)
        self.assertEqual(replay['status'], 'ayni_yakalama')
        self.assertEqual(yakala.find_card(self.vault, first['id'], self.state)['meta']['durum'], 'islendi')

    def test_recapture_then_bulk_isle_keeps_the_first_raw_output(self):
        url = 'https://ornek.com/surumlu-yazi'
        first = yakala.capture(self.vault, url=url, why='ilk neden')
        with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract') as extract:
            extract.return_value = ('Ilk surumun metni.', 'metin', None)
            entry, = self.cli('isle')['kartlar']
            raw = self.vault / entry['ham']
            before = raw.read_bytes()
            self.assertIn(b'Ilk surumun metni.', before)
            self.cli('bitti', first['id'])
            self.cli('ekle', url, '--neden', 'yeni neden')
            extract.return_value = ('Degismis sayfa metni.', 'metin', None)
            self.assertFalse(self.cli('isle')['kartlar'])
            self.assertEqual(raw.read_bytes(), before)
            self.cli('isle', first['id'])
            self.assertIn(b'Degismis sayfa metni.', raw.read_bytes())

    def test_empty_capture_is_rejected(self):
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, why='yalniz neden')

    def test_process_surrogate_extraction_and_metadata_do_not_block_queue(self):
        broken = yakala.capture(self.vault, url='https://example.com/broken')['id']
        bad, good = (yakala.capture(self.vault, text=t)['id'] for t in ('bad source', 'second safe card'))
        text = 'Türkçe 😀 𝗲 ' + '\ud835**\uddf2' + ' tail ' + '\ud835\uddf2' + '\ud800'
        def extraction(vault, card, found, allow_audio, info, state=None):
            if card['id'] == broken:
                info.update(title='title\ud800', author='author\udfff', uyari='existing warning')
                return text, 'defuddle', 'extract note'
            if card['id'] == bad:
                raise ValueError('broken\ud800')
            return 'second safe card', 'metin', None
        with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract', side_effect=extraction):
            first, failed, last = yakala.process(self.vault, [broken, bad, good])['kartlar']
        self.assertEqual((first['durum'], failed['durum'], last['durum']), ('cikarildi', 'hata', 'cikarildi'))
        self.assertIn('broken�', failed['not'])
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
        self.assertIn('Unicode', first['not'])
        self.assertIn('extract note', first['not'])
        self.assertFalse(list((self.vault / INBOX).rglob('.yakala-ham-*')))

    def clipped(self, name, url, text, heading='Icerik', **fields):
        path = self.vault / INBOX / (name + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(tur='yakala', durum='bekliyor', kaynak_turu='makale', baslik='Yazı', url=url, arac='web-clipper')
        yakala.write_card(path, {**meta, **fields}, f'# Yazı\n\n## Kaynak\n\n{url}\n\n## {heading}\n\n{text}\n')
        return path

    def test_process_offline_and_finish(self):
        note = yakala.capture(self.vault, text='Bağlam kaybı en pahalı kalem.', why='ders')
        video = yakala.capture(self.vault, url=VIDEO)
        self.assertEqual(self.isle(video['id'])[0]['durum'], 'hata')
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
        article = ('Giriş paragrafı. ' * 15 + '\n\n## Kurulum\n\nİlk adım.\n\n```md\n## kod içinde başlık\n```\n\n'
                   'Setext başlık\n=============\n\n# Tek diyez\n\n## Kaynaklar ve Şifre Arşivi\n\nSon cümle.')
        for name, heading in (('a', 'Icerik'), ('b', 'İçerik')):
            with self.subTest(heading=heading):
                url = 'https://ornek.com/' + name
                path = self.clipped('clip-' + name, url, article, heading, kaynak_turu='')
                yakala.capture(self.vault, url=url, why='fiyat bölümüne tekrar bak', extra_urls=[url + '/ek'])
                entry, raw = self.isle(path.stem)
                self.assertEqual(entry['yontem'], 'web-clipper')
                self.assertEqual(source_text(raw), article)  # the whole page, behind the untrusted boundary
                self.assertIn('visibility: private', raw)
                self.assertNotIn('fiyat bölümüne', raw)
                card = path.read_text(encoding='utf-8')
                self.assertNotIn('Son cümle.', card)
                self.assertIn('fiyat bölümüne tekrar bak', card)
                self.assertIn('## Ek bağlantılar\n\n- ' + url + '/ek', card)
                with patch.object(yakala, 'via_stdlib', side_effect=AssertionError('would replace saved text')), \
                        patch.object(yakala, 'via_defuddle', side_effect=AssertionError('would replace saved text')):
                    self.assertEqual(self.isle(path.stem)[1], raw)

    def test_web_clipper_card_cut_by_an_older_isle_is_rebuilt_not_overwritten(self):
        # Before 3.18.0 only the introduction moved to the raw file.
        intro = 'Giriş paragrafı, Şifre ve Arşiv. ' * 8
        rest = '## Birinci bölüm\n\nGövde metni.\n\n## İkinci bölüm\n\n' + 'Son metin. ' * 10

        def legacy_card(name, kart=None, yontem='web-clipper', with_raw=True):
            ham, url = INBOX + '/.ham/' + name + '.md', 'https://ornek.com/' + name
            path = self.clipped(name, url, 'Tam metin ham dosyaya tasindi: `' + ham + '`\n\n' + rest,
                                durum='cikarildi', yontem='web-clipper', ham=ham)
            if with_raw:
                mark = '<!-- yakala-kaynak:' + 'ab' * 16
                (self.vault / ham).parent.mkdir(exist_ok=True)
                meta = dict(tur='yakala-ham', kart=kart or INBOX + '/' + name + '.md', url=url,
                            yontem=yontem, visibility='private', kaynak_guveni='guvenilmeyen')
                yakala.write_card(self.vault / ham, meta, '## Kaynak içeriği\n\n' + mark + ':baslangic -->\n'
                                  + intro.strip() + '\n' + mark + ':bitis -->\n')
            return path, self.vault / ham

        self.start(patch.object(yakala, 'via_stdlib', return_value=None))
        path, ham = legacy_card('eski')
        entry, raw = self.isle(path.stem)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'web-clipper'))
        self.assertEqual(source_text(raw), intro.strip() + '\n\n' + rest.strip())
        self.assertIn('ham dosyadaki', entry['not'])
        card = path.read_text(encoding='utf-8')
        self.assertNotIn('Gövde metni.', card)
        # Raw file of another card, of another method or missing: nothing is joined or overwritten.
        for name, options in (('baska', {'kart': INBOX + '/diger.md'}), ('defuddle', {'yontem': 'defuddle'}),
                              ('yok', {'with_raw': False})):
            with self.subTest(name=name):
                path, ham = legacy_card(name, **options)
                before = ham.read_bytes() if ham.exists() else None
                body = yakala.read_card(path)[1]
                self.assertEqual(self.isle(path.stem)[0]['durum'], 'hata')
                self.assertEqual(ham.read_bytes() if ham.exists() else None, before)
                self.assertEqual(yakala.read_card(path)[1].strip(), body.strip())

    def test_web_clipper_pointer_on_a_card_turned_youtube_still_reaches_the_transcript_path(self):
        path = self.clipped('clip-video', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                            'Video sayfasinin Web Clipper ile yakalanan aciklama metni. ' * 6)
        first, raw = self.isle(path.stem)
        self.assertEqual((first['durum'], first['yontem']), ('cikarildi', 'web-clipper'))
        self.edit(path, kaynak_turu='youtube')
        with patch.object(yakala, 'via_youtube', return_value=(None, None, 'yt-dlp yok')) as transcript:
            second, _ = self.isle(path.stem)
        transcript.assert_called_once()
        self.assertEqual((second['durum'], second['not']), ('hata', 'yt-dlp yok'))
        self.assertEqual((self.vault / first['ham']).read_text(encoding='utf-8'), raw)

    def test_vtt_text(self):
        raw = ('WEBVTT\nKind: captions\n\n00:00:00.000 --> 00:00:02.000\nmerhaba <c>dunya</c>\n\n'
               '00:00:02.000 --> 00:00:04.000\nmerhaba dunya\nikinci satir\n\n00:00:40.000 --> 00:00:42.000\nyeni paragraf\n'
               '\n01:00:05.000 --> 01:00:06.000\nsaat\n')
        self.assertEqual(yakala.vtt_text(raw).splitlines()[::2],
                         ['**0:00** merhaba dunya ikinci satir', '**0:40** yeni paragraf', '**1:00:05** saat'])

    def test_vtt_text_keeps_spoken_numbers_and_decodes_entities(self):
        raw = ('WEBVTT\nKind: captions\nLanguage: tr\n\nNOTE çevirmen notu\n\n'
               '1\n00:00:01.000 --> 00:00:02.000\n&gt;&gt; Ar&amp;Ge bütçesi&nbsp;ne kadar\n\n'
               '2\n00:00:02.000 --> 00:00:03.000\n \n1500\n\n'
               '3\n00:00:03.000 --> 00:00:04.000\nNOTER onayı <c>da</c> gerekli\n')
        self.assertEqual(yakala.vtt_text(raw), '**0:01** >> Ar&Ge bütçesi ne kadar 1500 NOTER onayı da gerekli')

    def test_vtt_text_drops_cue_numbers_and_timings_without_clean_blank_lines(self):
        cues = ['1\n00:00:01,000 --> 00:00:02,000\nkaç lira\n', '2\n00:00:02,000 --> 00:00:03,000\n1500\n',
                '3\n00:00:03.000-->00:00:04.000\noldu\n']
        for separator in ('', ' \n', '\t\n', '\n'):
            with self.subTest(separator=separator):
                self.assertEqual(yakala.vtt_text(separator.join(cues)), '**0:01** kaç lira 1500 oldu')

    def test_vtt_text_skips_style_region_and_multiline_note_blocks(self):
        raw = ('WEBVTT\n\n'
               'STYLE\n::cue {\n  color: white;\n  background: black;\n}\n\n'
               'REGION\nid:r1\nlines:3\n\n'
               'NOTE\nBu bir çok satırlı yorumdur.\nMetne girmemeli.\n\n'
               '00:00:01.000 --> 00:00:04.000\nSTYLE ve REGION konuşma içinde geçebilir.\n')
        self.assertEqual(yakala.vtt_text(raw), '**0:01** STYLE ve REGION konuşma içinde geçebilir.')
        # What YouTube writes above coloured captions, and a note between two cues.
        raw = ('WEBVTT\nKind: captions\nLanguage: tr\nStyle:\n::cue(c.colorCCCCCC) { color: rgb(204,204,204);\n }\n##\n\n'
               '00:00:01.000 --> 00:00:02.000\n<c.colorCCCCCC>kaç lira</c>\n\nNOTE çeviri\nikinci satır\n\n'
               '00:00:03.000 --> 00:00:04.000\nNOTE dedi\n')
        self.assertEqual(yakala.vtt_text(raw), '**0:01** kaç lira NOTE dedi')

    def test_repair_mojibake(self):
        for word in ('pahalı şey', 'Köln', 'café', 'façade', 'señor', 'São Paulo'):
            for codec in ('cp1252', 'mac_roman'):
                self.assertEqual(yakala.repair_mojibake(word.encode().decode(codec)), word)
        for text in ('Müşteri Şifre Arşiv', 'café', 'plain'):
            self.assertEqual(yakala.repair_mojibake(text), text)

    def test_hotkey_specs(self):
        self.assertEqual(yakala.windows_hotkey('ctrl+alt+b'), ('CTRL+ALT+B', 'Ctrl+Alt+B'))
        hint = yakala.human(dict(status='kisayol', kurulu=True, kisayol='Ctrl+Alt+B'), 'kisayol')
        for parse in (yakala.windows_hotkey, yakala.linux_hotkey, yakala.mac_hotkey):
            parse(hint.split('yakala kisayol ')[1].strip())
        for spec, modifiers, key in [('Option+Command+K', ['alt', 'cmd'], 'K'), ('⌘⇧space', ['shift', 'cmd'], 'space'),
                                     ('cmd++', ['cmd'], '+'), ('cmd+"', ['cmd'], '"'), ('f9', [], 'f9')]:
            self.assertEqual(yakala.parse_hotkey(spec), (modifiers, key))
        for parse, invalid in [(yakala.parse_hotkey, ('', 'b', 'cmd+', 'cmd+pageup')),
                               (yakala.windows_hotkey, ('cmd+b', 'shift+b', 'ctrl+"')),
                               (yakala._windows_hotkey_vk, ('cmd+b', 'ctrl+alt+f25', 'ctrl+alt+#', 'ctrl+ş', 'ctrl+alt+ı', 'ctrl+alt+İ')),
                               (yakala.linux_hotkey, ('shift+b', 'ctrl+f13', 'ctrl+"', 'ctrl+enter', 'f5'))]:
            for spec in invalid:
                with self.assertRaises(ValueError, msg=spec):
                    parse(spec)
        self.assertEqual(yakala._windows_hotkey_vk('alt+shift+f2'), (0x4005, 0x71))
        self.assertEqual(yakala._windows_hotkey_vk('ctrl+alt+1'), (0x4003, ord('1')))
        self.assertEqual(yakala.linux_hotkey('ctrl+shift+f5'), ('Ctrl+Shift+F5', 0x04000000 + 0x02000000 + 0x01000034,
                                                                '<Control><Shift>F5', 'Ctrl+Shift+F5'))
        self.assertEqual(yakala.linux_hotkey('super+space'), ('Meta+Space', 0x10000020, '<Super>space', 'Super+Space'))
        self.assertEqual(yakala._windows_hotkey_vk('ctrl+alt+I'), (0x4003, ord('I')))

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS key codes')
    def test_mac_hotkey_codes(self):
        self.assertEqual(yakala.mac_hotkey('ctrl+alt+b')[:2], (11, 0x1800))
        self.assertEqual(yakala.mac_hotkey('cmd+shift+space'), (49, 0x300, '⇧⌘Space'))
        self.assertEqual(yakala.mac_hotkey('alt+f5')[:2], (96, 0x800))

    def test_bad_hotkey_writes_nothing(self):
        with patch.object(yakala.sys, 'platform', 'darwin'), self.assertRaises(ValueError):
            yakala.install(self.vault, self.state, spec='hyper+b')
        self.assertFalse((self.vault / INBOX).exists())
        self.assertFalse(self.state.exists())

    def test_uninstall_leaves_another_vaults_listener(self):
        self.agent.write_bytes(plistlib.dumps({'ProgramArguments': ['python3', 'x.py', 'dinle', '--vault', '/baska/vault']}))
        with patch.object(yakala, '_launch_agent', return_value=self.agent), patch.object(yakala.sys, 'platform', 'darwin'), \
                patch.object(yakala.subprocess, 'run') as run:
            result = yakala.uninstall(self.vault, self.state)
        run.assert_not_called()
        self.assertTrue(self.agent.exists())
        self.assertNotIn('LaunchAgent', result['kaldirilan'])

    def _linux_env(self, desktop, gnome_list="@as []"):
        home = self.root / 'home'
        calls, self.linux_faults, self.linux_missing, self.gnome_keys = [], {}, set(), {}
        self.kde_key_owner = "([(['beyne-at.desktop', '_launch'], [201326658])],)"

        def fake_run(command, **kwargs):
            command = [str(part) for part in command]
            calls.append(command)
            self.assertTrue(kwargs.get('timeout') and not kwargs.get('shell'))
            fault = self.linux_faults.get(Path(command[0]).name)
            if isinstance(fault, BaseException):
                raise fault
            out, code = '', fault or 0
            if code:
                return CompletedProcess(command, code, b'', b'')
            if command[:3] == ['gsettings', 'get', yakala.GNOME_KEYS]:
                out = self.gnome_list
            elif command[:2] == ['gsettings', 'set']:
                try:
                    value = ast.literal_eval(command[4])
                except (ValueError, SyntaxError):
                    value = None if command[3] == 'custom-keybindings' or command[4][:1] in ('"', "'") else command[4]
                if value is None:
                    code = 1
                elif command[3] == 'custom-keybindings':
                    self.gnome_list = repr(value) if value else '@as []'
                else:
                    self.gnome_keys[command[3]] = value
            elif command[-1] == 'org.kde.kglobalaccel.Component.isActive':
                out = '(true,)'
            elif command[-1] == '201326658':
                out = self.kde_key_owner
            return CompletedProcess(command, code, out.encode(), b'')

        def fake_helper(command, timeout, *_args):
            done = fake_run(command, timeout=timeout)
            return done.returncode, done.stdout, done.stderr
        self.gnome_list = gnome_list
        self.start(patch.object(yakala.sys, 'platform', 'linux'), patch.object(yakala.subprocess, 'run', fake_run),
                   patch.object(yakala, '_run_to_files', fake_helper),
                   patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + name for name in names
                                                                       if name not in self.linux_missing), None)),
                   patch.dict(yakala.os.environ, {'HOME': str(home), 'XDG_DATA_HOME': str(home / 'data'),
                                                  'XDG_CURRENT_DESKTOP': desktop}))
        return home / 'data/applications/beyne-at.desktop', calls

    def _linux_argv(self):
        return [sys.executable, str(self.state.resolve() / 'yakala' / 'beyin_v3_yakala.py'), 'pencere',
                '--vault', str(self.vault.resolve())]

    def test_kde_install_refreshes_old_runner_and_warns_about_missing_clipboard(self):
        entry, calls = self._linux_env('KDE')
        self.linux_missing.add('wl-paste')
        runner = Path(self._linux_argv()[1])
        runner.parent.mkdir(parents=True)
        runner.write_bytes(b'# old copy')
        with patch.dict(os.environ, WAYLAND_DISPLAY='wayland-0'):
            done = self.cli('kur')
            self.assertEqual((done['kisayol'], done['kisayol_calisiyor']), ('Ctrl+Alt+B', True))
            for result in (done, yakala.status(self.vault, self.state)):
                self.assertIn('wl-paste', result['pano_uyarisi'])
            self.assertIn('wl-paste', yakala.human(done, 'kur'))
            self.assertIn('wl-paste', yakala._empty_capture_hint(self.vault, self.state))
            del os.environ['WAYLAND_DISPLAY']
            self.assertIsNone(yakala._clipboard_warning())
        self.assertEqual(runner.read_bytes(), Path(yakala.__file__).read_bytes())
        self.assertEqual(desktop_exec_argv(entry.read_text(encoding='utf-8')), self._linux_argv())
        write = next(c for c in calls if 'kwriteconfig' in c[0])
        for part in ('services', 'beyne-at.desktop', '_launch', 'Ctrl+Alt+B'):
            self.assertIn(part, write)
        keys = next(c for c in calls if 'org.kde.KGlobalAccel.setShortcutKeys' in c)
        self.assertEqual(keys[-2:], ['[([201326658, 0, 0, 0],)]', '6'])
        yakala.uninstall(self.vault, self.state)
        self.assertFalse(entry.exists())
        self.assertTrue(any('--delete' in c for c in calls))
        self.assertTrue(any('org.kde.KGlobalAccel.unregister' in c for c in calls))
        self.assertFalse(runner.exists())

    def test_gnome_reinstall_and_removal_preserve_other_bindings(self):
        entry, calls = self._linux_env('ubuntu:GNOME')
        with patch.object(yakala.sys, 'executable', "/opt/my py's/100% \"python\""):
            for initial in ('@as []', "['/org/other/custom0/']"):
                self.gnome_list = initial
                calls.clear()
                for _ in range(2):
                    self.assertTrue(yakala.install(self.vault, self.state)['kisayol_calisiyor'])
                self.assertEqual(yakala._gnome_list(), ast.literal_eval(initial.removeprefix('@as ')) + [yakala.GNOME_PATH])
                self.assertTrue(yakala.status(self.vault, self.state)['dinleyici_calisiyor'])
                self.assertEqual(self.gnome_keys['binding'], '<Control><Alt>b')
                self.assertEqual(shlex.split(self.gnome_keys['command']), self._linux_argv())
                self.assertEqual(desktop_exec_argv(entry.read_text(encoding='utf-8')), self._linux_argv())
                self.assertEqual(sum(c[:2] == ['gsettings', 'set'] and c[3] == 'custom-keybindings' for c in calls), 1)
                yakala.uninstall(self.vault, self.state)
                self.assertEqual(self.gnome_list, initial)
                self.assertFalse(entry.exists())

    def test_unreadable_gnome_settings_never_trigger_a_write(self):
        _, calls = self._linux_env('GNOME')
        for invalid in ("['/org/other/custom0/', 7]", '[', 'None'):
            self.gnome_list = invalid
            self.linux_faults['gsettings'] = int(invalid == 'None')
            self.assertFalse(yakala.install(self.vault, self.state)['kisayol_calisiyor'])
            self.assertFalse(any(c[:2] == ['gsettings', 'set'] for c in calls))

    def test_linux_context_reads_clipboard(self):
        for clip, kind in (('https://ornek.com/a\n', 'url'), (' https://ornek.com/a?x=1&y=2#z \n', 'url'), ('http://x', 'url'),
                           ('https://ornek.com/a\nikinci', 'metin'), ('https://ornek.com/a b', 'metin'),
                           ('https://a.com\nhttps://b.com', 'metin'), ('bak: https://ornek.com', 'metin'),
                           ('ftp://x/y', 'metin'), ('Şifre: İstanbul ığ', 'metin')):
            with self.subTest(clip=clip):
                self.assertEqual(linux_clipboard(clip)[0], {kind: clip.strip()})
        self.assertEqual(linux_clipboard('  \n')[0], {})

    def test_linux_context_reads_through_one_helper(self):
        text = ['-o', '-selection', 'clipboard']
        wayland = [['/usr/bin/wl-paste', '--list-types'], ['/usr/bin/wl-paste', '--no-newline', '--type', 'text']]
        x11 = [['/usr/bin/xclip'] + text + ['-t', 'TARGETS'], ['/usr/bin/xclip'] + text]
        self.assertEqual(linux_clipboard('duz')[1], wayland)
        self.assertEqual(linux_clipboard(b'\x89PNG\r\n\x1a\n\x00\x00', code=1)[0], {})
        self.assertEqual(linux_clipboard('duz', wayland=False)[1], x11)
        self.assertEqual(linux_clipboard('duz', missing=('wl-paste',))[1], x11)
        self.assertEqual(linux_clipboard('duz', wayland=False, missing=('xclip',))[1], [['/usr/bin/xsel', '-ob']])
        self.assertEqual(linux_clipboard('duz', wayland=False, missing=('xclip', 'xsel')), ({}, []))
        self.assertEqual(linux_clipboard(b'caf\xe9 \xff')[0], {'metin': 'caf\ufffd \ufffd'})
        capped = linux_clipboard(b'a' * (yakala.CLIP_LIMIT + 10))[0]['metin']
        self.assertEqual(capped, 'a' * yakala.CLIP_LIMIT + yakala.CLIP_CUT)

        with patch.object(yakala, 'CLIP_LIMIT', 7):
            self.assertEqual(linux_clipboard('şşşş')[0], {'metin': 'şşş' + yakala.CLIP_CUT})

    @unittest.skipUnless(os.name == 'posix', 'a Linux file manager copies POSIX paths')
    def test_linux_context_copied_files(self):
        def context(clip):  # a file manager offers its copy as a text/uri-list target
            return linux_clipboard(clip, targets='text/plain\nUTF8_STRING\ntext/uri-list')[0]
        folder = self.root.resolve()
        first, second = [self.file(name, 'x').resolve() for name in ('a b.txt', 'Şifre ığ %50#x.pdf')]
        gone = (folder / 'yok.txt').as_uri()
        listing = '# kopyalanan dosyalar\r\n' + '\r\n'.join((first.as_uri(), gone, second.as_uri())) + '\r\n'
        self.assertEqual(context(listing), {'dosyalar': [str(first), str(second)]})
        for empty in (gone, folder.as_uri(), 'file:///tmp/a%00b'):
            self.assertFalse(context(empty))
        self.assertEqual(len(context('\n'.join([first.as_uri()] * 30))['dosyalar']), 20)
        for text in ('file://baska-makine' + first.as_uri()[7:], first.as_uri() + '\nbir not', '# yalniz yorum'):
            self.assertEqual(context(text), {'metin': text})

    def test_fallback_on_other_systems_never_opens_a_linux_dialog(self):
        with patch.object(yakala, '_osascript', return_value='mac nedeni') as mac, \
                patch.object(yakala, 'default_state', return_value=self.state):
            with patch.object(yakala.sys, 'platform', 'darwin'):
                saved = yakala._popup_fallback(self.vault, {'url': 'https://ornek.com/mac', 'baslik': 'Başlık', 'uygulama': 'Safari'})
        mac.assert_called_once()
        card = yakala.find_card(self.vault, saved['id'])
        self.assertEqual((card['meta']['url'], card['meta']['baslik'], card['meta']['uygulama']),
                         ('https://ornek.com/mac', 'Başlık', 'Safari'))
        self.assertIn('mac nedeni', card['body'])

    def test_windows_fallback_never_saves_a_found_source_unasked(self):
        context = {'url': 'https://ornek.com/sayfa', 'baslik': 'Sayfa', 'uygulama': 'opera', 'metin': 'pano'}
        with patch.object(yakala.os, 'name', 'nt'), patch.object(yakala.sys, 'platform', 'win32'):
            self.assertEqual(yakala._popup_fallback(self.vault, context), {'status': 'vazgecildi'})
        self.assertEqual(yakala.cards(self.vault), [])

    def test_desktop_entry_round_trips_any_vault_path(self):
        vaults = ['/home/ayşe/İkinci Beyin', '/home/u/📥 Beyin', '/home/u/100% Beyin %U %%f', '/home/u/$HOME `id` $(id)',
                  '/home/u/"çift" \'tek\' tırnak', '/home/u/ters\\bölü\\', '/home/u/satır\nsonu\tsekme\rdönüş',
                  '/home/u/a\u2028b\x85c', 'C:\\Users\\Ayşe\\İkinci Beyin', '/home/u/sade',
                  '/home/u/Ş ğ ü ç ö ı İ 📥 100% $x "q" \\ `b` ~ * ? # ( ) < > | & ; =']
        entry = self.root / 'beyne-at.desktop'
        for vault in vaults:
            argv = ['/usr/bin/python3', vault + '/durum/beyin_v3_yakala.py', 'pencere', '--vault', vault]
            text = yakala._desktop_entry(argv, vault)
            self.assertEqual(desktop_exec_argv(text), argv, vault)
            self.assertEqual(len(text.split('\n')), 9)  # no injected fields
            entry.write_text(text, encoding='utf-8', newline='\n')
            self.assertEqual(yakala._desktop_owner(entry), vault)

    def test_desktop_entry_ignores_relative_xdg_home_and_foreign_files(self):
        with patch.object(Path, 'home', return_value=self.root), patch.dict(os.environ, XDG_DATA_HOME='relative'):
            self.assertEqual(yakala._desktop_file(), self.root / '.local/share/applications/beyne-at.desktop')
        for data in (b'[Desktop Entry]\nName=caf\xe9\nX-Beyin-Vault=/x\n', b'[Desktop Entry]\nName=Baska\n'):
            self.assertIsNone(yakala._desktop_owner(self.file('beyne-at.desktop', data)))

    def test_linux_desktops_without_a_registered_key_still_offer_a_working_command(self):
        entry, _ = self._linux_env('KDE')
        for name, fault in [('gdbus', FileNotFoundError()), ('gdbus', subprocess.TimeoutExpired([], 5)),
                            ('kwriteconfig6', 1), ('gdbus', 1), ('other-owner', None), ('unknown-desktop', None)]:
            if name == 'other-owner':
                self.kde_key_owner = "([('kwin', 'KWin', 'kwin', 'KWin', 'x', 'X', [201326658], [0])],)"
            if name == 'unknown-desktop':
                os.environ['XDG_CURRENT_DESKTOP'] = 'yakala-test'
            self.linux_faults = {name: fault}
            done = yakala.install(self.vault, self.state)
            if name == 'unknown-desktop':
                self.assertIsNone(done['kisayol'])
            else:
                self.assertFalse(done['kisayol_calisiyor'])
            self.assertIn(done['ipucu'], yakala.human(done, 'kur'))
            self.assertEqual(shlex.split(done['ipucu'].split(': ', 1)[1]), desktop_exec_argv(entry.read_text(encoding='utf-8')))

    def test_linux_entry_of_another_vault_is_left_alone(self):
        entry, calls = self._linux_env('KDE')
        other = '/home/baska/Diğer Beyin'
        entry.parent.mkdir(parents=True)
        entry.write_text(yakala._desktop_entry(['python3', 'x.py', 'pencere', '--vault', other], other), encoding='utf-8', newline='\n')
        before = entry.read_bytes()
        self.assertIsNone(yakala.status(self.vault, self.state)['dinleyici_calisiyor'])
        self.assertNotIn('beyne-at.desktop', yakala.uninstall(self.vault, self.state)['kaldirilan'])
        self.assertEqual((entry.read_bytes(), calls), (before, []))
        done = yakala.install(self.vault, self.state)  # like macOS: the one hotkey moves to this vault and says so
        self.assertEqual(done['onceki_vault'], other)
        self.assertEqual(yakala._desktop_owner(entry), str(self.vault.resolve()))

    def test_linux_install_warns_when_no_window_can_open(self):
        self._linux_env('KDE')
        with patch.dict(sys.modules, {'tkinter': None}):
            for missing in (set(), {'kdialog'}, {'kdialog', 'zenity'}):
                self.linux_missing = missing
                done = yakala.install(self.vault, self.state)
                self.assertEqual('uyari' in done, len(missing) == 2)
                if 'uyari' in done:
                    self.assertIn(done['uyari'], yakala.human(done, 'kur'))

    def test_linux_state_copy_hands_over_to_the_vault_module(self):
        runner = self.state / 'yakala' / 'beyin_v3_yakala.py'
        current = self.vault / '.claude/scripts' / runner.name
        runner.parent.mkdir(parents=True)
        runner.touch()
        argv = ['x', 'pencere', '--vault', str(self.vault)]
        with patch.object(os, 'execv') as execv, patch.object(sys, 'argv', argv), patch.object(yakala, '__file__', str(runner)), \
                patch.object(yakala, '_linux_tk_python', return_value='/usr/bin/python3'):
            yakala._hand_over(self.vault, self.state)
            execv.assert_not_called()
            current.parent.mkdir(parents=True)
            current.touch()
            yakala._hand_over(self.vault, self.state)
            execv.assert_called_once_with('/usr/bin/python3', ['/usr/bin/python3', str(current)] + argv[1:])
            execv.side_effect = OSError('exec')
            yakala._hand_over(self.vault, self.state)  # old copy still works

    def test_linux_tk_runtime_fallback(self):
        with patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(yakala._linux_tk_python(), sys.executable)
        good, bad, stuck = CompletedProcess([], 0), CompletedProcess([], 1), subprocess.TimeoutExpired([], 3)
        python, system = '/conda/bin/python3', '/usr/bin/python3'
        for answers, chosen in [((bad, good), system), ((good,), python), ((stuck, bad), python), ((bad,), python)]:
            with patch.object(yakala.sys, 'platform', 'linux'), patch.object(yakala.sys, 'executable', python), \
                    patch.object(Path, 'is_file', return_value=answers != (bad,)), \
                    patch.object(subprocess, 'run', side_effect=answers) as probe:
                self.assertEqual(yakala._linux_tk_python(), chosen)
                self.assertTrue(all('-I' in call.args[0] for call in probe.call_args_list))

    def test_hand_over_only_for_the_linux_hotkey_process(self):
        with patch.object(yakala, '_hand_over') as hand, patch.object(yakala, 'gather_context', return_value={}), \
                patch.object(yakala, 'popup', return_value={'status': 'vazgecildi'}), patch('sys.stdout', io.StringIO()), \
                patch.object(sys, 'argv', ['x', 'pencere', '--vault', str(self.vault)]), patch.object(sys, 'platform', 'linux'):
            with patch.object(sys, 'platform', 'darwin'):
                yakala.main()
            yakala.main(sys.argv[1:])
            hand.assert_not_called()
            yakala.main()
            hand.assert_called_once()
            self.assertEqual(hand.call_args.args[0], self.vault.resolve())

    @staticmethod
    def running(command, **_options):
        return CompletedProcess(command, 0, b'\tstate = running\n', b'')

    def mac(self, launchctl=None):
        stack = contextlib.ExitStack()
        for item in (patch.object(yakala, '_launch_agent', return_value=self.agent), patch.object(yakala.sys, 'platform', 'darwin'),
                     patch.object(yakala.Path, 'home', return_value=self.root / 'home'),
                     patch.object(yakala.os, 'getuid', return_value=501, create=True), patch('time.sleep'),
                     patch.object(yakala.subprocess, 'run', side_effect=launchctl or self.running)):
            stack.enter_context(item)
        return stack

    def test_listener_leaves_the_dock_before_the_event_loop(self):
        order = []

        def send(target, selector, *rest):
            order.append((target, selector, [value.value for value in rest[1:]]))
            return 'app' if selector == b'sharedApplication' else None
        objc, carbon = MagicMock(), MagicMock()
        objc.objc_getClass.side_effect = lambda name: name
        carbon.InstallEventHandler.return_value = carbon.RegisterEventHotKey.return_value = 0
        carbon.RunApplicationEventLoop.side_effect = lambda: order.append('loop')
        script = SCRIPTS / 'beyin_v3_yakala.py'
        with patch.object(yakala, '_objc', return_value=(objc, send)), patch.object(ctypes, 'CDLL', return_value=carbon):
            yakala.listen_mac(self.vault, script, 103, 0x1A00)
        self.assertEqual(order, [(b'NSApplication', b'sharedApplication', []), ('app', b'setActivationPolicy:', [2]), 'loop'])
        self.assertEqual(carbon.RegisterEventHotKey.call_args.args[:2], (103, 0x1A00))
        # AppKit that cannot be loaded costs the hidden Dock icon, never the hotkey.
        with patch.object(yakala, '_objc', side_effect=OSError('AppKit')), patch.object(ctypes, 'CDLL', return_value=carbon):
            yakala.listen_mac(self.vault, script, 103, 0x1A00)
        self.assertEqual(order[-2:], ['loop', 'loop'])

    def test_mac_install_replace_and_stop_before_removing_files(self):
        script, calls = SCRIPTS / 'beyin_v3_yakala.py', []
        runner = self.state.resolve() / 'yakala' / script.name

        def launchctl(command, **options):
            calls.append((command[1], self.agent.exists(), runner.exists()))
            return self.running(command)

        shim = '/var/folders/zz/tmp_session_shim/bin'
        with patch.dict(os.environ, PATH=shim + ':/usr/bin:/bin'), self.mac(launchctl):
            for reinstall in (False, True):
                calls.clear()
                if reinstall:
                    runner.write_bytes(b'# previous release')
                self.assertTrue(yakala.install(self.vault, self.state)['kisayol_calisiyor'])
                self.assertEqual([(op, exists) for op, exists, _ in calls],
                                 [('bootout', reinstall), ('bootstrap', True), ('print', True)])
                self.assertEqual(runner.read_bytes(), script.read_bytes())
            plist = plistlib.loads(self.agent.read_bytes())
            self.assertEqual(plist['ProgramArguments'][1:5], [str(runner), 'dinle', '--vault', str(self.vault.resolve())])
            self.assertTrue(plist['KeepAlive'])
            self.assertNotIn(shim, plist['EnvironmentVariables']['PATH'])
            self.assertIn('/opt/homebrew/bin', plist['EnvironmentVariables']['PATH'])
            self.assertEqual(Path(plist['StandardErrorPath']), self.root / 'home/Library/Logs/beyin-yakala.log')
            with patch.object(subprocess, 'run', return_value=CompletedProcess([], 0, b'state = not running\n', b'')):
                status = yakala.status(self.vault, self.state)
                self.assertFalse(status['dinleyici_calisiyor'])
                self.assertIn('yakala kur', yakala.human(status, 'durum'))
            calls.clear()
            yakala.uninstall(self.vault, self.state)
            self.assertEqual(calls, [('bootout', True, True)])
            self.assertFalse(self.agent.exists() or runner.exists() or (self.state / 'yakala.json').exists())

    def test_mac_install_retries_only_temporary_bootstrap_failure(self):
        for code in (5, 1):
            attempts = []
            def launch(command, **options):
                if command[1] == 'bootstrap':
                    attempts.append(command)
                    if len(attempts) == 1:
                        return CompletedProcess(command, code, b'', b'failed')
                return self.running(command)
            with self.mac(launch):
                if code == 5:
                    self.assertTrue(yakala.install(self.vault, self.state)['kisayol_calisiyor'])
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        yakala.install(self.vault, self.state)
            self.assertEqual(len(attempts), 2 if code == 5 else 1)

    def test_kaldir_names_the_key_and_the_copy_log_it_leaves(self):
        yakala.install(self.vault, self.state, hotkey=False)
        key = yakala._agent_music_credential_path(self.vault, self.state)
        copies = self.state / 'hatirla' / 'kopyalar.jsonl'
        for path in (key, copies):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}\n', encoding='utf-8')
        removed = yakala.uninstall(self.vault, self.state)
        shown = yakala.human(removed, 'kaldir')
        self.assertIn('beyin.py yakala ajan-muzik kapali', shown)
        self.assertIn(str(copies.resolve()), shown)  # macOS and Windows name the temporary folder through a link or a short name
        self.assertTrue(copies.is_file())
        self.cli('ajan-muzik', 'kapali')  # the named command works after the removal
        self.assertFalse(key.exists())
        self.assertEqual(len(yakala.uninstall(self.vault, self.state)['kalan']), 1)

    def test_user_skill_with_same_name_is_kept(self):
        own = self.vault / '.agents/skills/beyin-yakala/SKILL.md'
        own.parent.mkdir(parents=True)
        own.write_text('kendi skill\'im\n', encoding='utf-8')
        yakala.install(self.vault, self.state, hotkey=False)
        yakala.uninstall(self.vault, self.state)
        self.assertEqual(own.read_text(encoding='utf-8'), 'kendi skill\'im\n')

    def test_an_inbox_that_cannot_be_listed_counts_as_empty(self):
        yakala.capture(self.vault, url='https://example.com/a')
        gone = OSError(errno.EIO, 'the drive is away')
        with patch.object(os, 'listdir', side_effect=gone), patch.object(os, 'scandir', side_effect=gone):
            self.assertEqual(yakala.pending(self.vault), 0)
        self.assertEqual(yakala.pending(self.vault), 1)

class YakalaInboxTest(YakalaCase):
    cli = YakalaUnitTest.cli

    def top(self):
        return sorted(path.name for path in self.vault.iterdir() if not path.name.startswith('.'))

    def test_inbox_choice(self):
        import beyin_v3_hygiene as hygiene
        for name in ('Gelen Kutusu', 'İNBOX'):
            self.assertTrue(hygiene._inbox_folder(name, None), name)
        for index, (folders, expected) in enumerate([
                (['Yazar Kasa Inbox'], 'Yazar Kasa Inbox/Yakala'), (['Yazar Kasa Şifre Inbox'], INBOX),
                (['00_INBOX', 'Notlar'], '00_INBOX/Yakala'), (['GELEN KUTUSU'], 'GELEN KUTUSU/Yakala'),
                (['İNBOX'], 'İNBOX/Yakala'), (['Gelen Belgeler', 'Inbox Arşivi', '🔐 Kasa Inbox', '.inbox', 'Inboxing'], INBOX),
                (['00_INBOX', 'Gelen Kutusu'], INBOX), (['00_INBOX', 'Gelen Kutusu/Yakala'], 'Gelen Kutusu/Yakala'),
                (['📥 000-Inbox', '00_INBOX/Yakala'], '00_INBOX/Yakala'), ([INBOX, '00_INBOX/Yakala'], INBOX),
                (['00_INBOX/Yakala', 'Gelen Kutusu/Yakala'], INBOX),
                (['00_INBOX', 'Inbox Arşivi/Yakala', 'Notlar/Yakala'], '00_INBOX/Yakala')]):
            vault = self.vault / str(index)
            for folder in folders:
                (vault / folder).mkdir(parents=True)
            self.assertEqual(yakala.find_inbox(vault, self.state), expected, folders)

    def test_linked_folder_is_never_picked_or_followed_out(self):
        outside = self.root / 'Disari'
        (outside / 'Yakala').mkdir(parents=True)  # even a link whose target already holds Yakala/
        self.link(self.vault / 'Inbox', outside, folder=True)
        self.assertEqual(yakala.find_inbox(self.vault, self.state), INBOX)
        (self.vault / '📥 000-Inbox').mkdir()
        self.assertEqual(yakala.find_inbox(self.vault, self.state), INBOX)
        with self.assertRaises(ValueError):
            yakala.install(self.vault, self.state, hotkey=False, folder_spec='Inbox/Yakala')
        self.assertEqual((list((outside / 'Yakala').iterdir()), self.top(), self.state.exists()),
                         ([], ['Inbox', '📥 000-Inbox'], False))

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
        yakala.install(self.vault, self.state, hotkey=False, folder_spec='Notlar/Yakala')
        cli = self.cli
        self.assertEqual(cli('durum')['klasor'], 'Notlar/Yakala')
        self.assertTrue(cli('ekle', '--metin', 'deneme')['path'].startswith('Notlar/Yakala/'))
        self.assertEqual(cli('liste')['bekleyen'], 1)
        self.assertEqual(cli('sablon')['path'], 'Notlar/Yakala')
        # Another state directory knows nothing of that choice; `kur` without --klasor keeps it.
        self.assertEqual(yakala.find_inbox(self.vault, self.root / 'other-state'), INBOX)
        again = yakala.install(self.vault, self.state, hotkey=False)
        self.assertEqual(again['klasor'], 'Notlar/Yakala')
        template = json.loads((self.vault / again['web_clipper_sablonu']).read_text(encoding='utf-8'))
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        self.assertEqual(template['path'], 'Notlar/Yakala')
        self.assertIn('YYYY-MM-DD-HHmm', template['noteNameFormat'])
        self.assertIn('|safe_name|', template['noteNameFormat'])
        status = next(p for p in template['properties'] if p['name'] == 'durum')
        self.assertEqual((status['value'], status['type']), ('bekliyor', 'text'))
        self.assertIn('`Notlar/Yakala/`', skill)
        self.assertNotIn('000-Inbox', skill)

    def test_existing_cards_keep_their_folder_and_are_never_moved(self):
        # A vault as 3.9.0 left it: cards under the starter path, the user's own inbox beside it, no saved folder.
        (self.vault / INBOX).mkdir(parents=True)
        (self.vault / '000-Inbox').mkdir()
        waiting = yakala.capture(self.vault, url='https://ornek.com/eski', state=self.state)
        self.edit(self.vault / yakala.capture(self.vault, text='bitti', state=self.state)['path'], durum='islendi')
        self.state.mkdir()
        (self.state / 'yakala.json').write_text('{"schema": 1, "session_notice": true, "kisayol": null, "tus": "ctrl+alt+b"}\n',
                                                encoding='utf-8')
        same = yakala.install(self.vault, self.state, hotkey=False)
        self.assertEqual((same['klasor'], 'onceki_klasor' in same), (INBOX, False))
        # The user picks the other folder: the queue that stays behind is reported, not moved.
        moved = yakala.install(self.vault, self.state, hotkey=False, folder_spec='000-Inbox/Yakala')
        self.assertEqual((moved['klasor'], moved['onceki_klasor'], moved['onceki_klasorde_kalan']), ('000-Inbox/Yakala', INBOX, 1))
        self.assertIn(INBOX, yakala.human(moved, 'kur'))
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
        folder = self.vault / 'Notlar/Kaynaklar'
        yakala.install(self.vault, self.state, hotkey=False, folder_spec='Notlar/Kaynaklar')
        card = yakala.capture(self.vault, text='ilk not', files=[self.file('not.txt', 'dosyadaki ders')], state=self.state)
        entry, raw = self.isle(card['id'], state=self.state)
        self.assertIn('dosyadaki ders', raw)
        self.assertEqual((folder / 'dosyalar/not.txt').read_bytes(), b'dosyadaki ders')
        self.assertEqual(entry['ham'].rsplit('/', 1)[0], 'Notlar/Kaynaklar/.ham')
        for private in ('.ham', 'dosyalar'):
            self.assertEqual((folder / private / '.gitignore').read_text(encoding='utf-8'), '*\n')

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

class YakalaVideoLanguageTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.start(fake_dns(), clean_environ(), patch.object(yakala, '_run', self.run_helper),
                   patch.object(yakala, '_HelperNetwork', side_effect=lambda **kw: contextlib.nullcontext()))
        self.approved = approved_test_state(self)

    def run_helper(self, command, timeout, cwd=None):
        """Return helper output or write a real track to the requested path. No process per language."""
        self.commands.append(command)
        data = self.scenario
        def option(key):
            return command[command.index(key) + 1] if key in command else None
        if command[0] == 'npx':
            answers = data.get('defuddle', {})
            answer = answers.get(option('--lang'), answers.get(''))
            return (0, json.dumps(answer), '') if answer else (1, '', '')
        if '-J' in command:
            return 0, json.dumps(data.get('video')), ''
        if '--sub-langs' in command:
            if len(self.track_requests()) <= data.get('fail_first', 0):
                return 1, '', 'HTTP 429'
            video = json.loads(Path(option('--load-info-json')).read_text(encoding='utf-8'))
            track, auto = self.track_requests()[-1]
            self.assertIn(track, video['automatic_captions' if auto else 'subtitles'])
            words = data['speech'][('auto:' if auto else 'manual:') + track]
            path = Path(option('-o').replace('%(ext)s', track + '.vtt'))
            path.write_text('WEBVTT\n\n00:00:01.000 --> 00:00:09.000\n' + words, encoding='utf-8')
        elif '-f' in command:
            Path(option('-o').replace('%(ext)s', 'webm')).write_bytes(b'ses')
        else:
            dest = Path(option('--output_dir'), 'ses.txt')
            if data.get('whisper_error') and option('--device') != data['whisper_works_on']:
                if data.get('whisper_empty_output'):
                    dest.write_bytes(b' \n')
                return data.get('whisper_exit', 0), '', 'Detecting language...\n' + data['whisper_error']
            dest.write_text(data['audio'], encoding='utf-8')
        return 0, '', ''

    def isle(self, scenario, npx=True, yt_dlp=True, whisper=None, url=VIDEO):
        self.scenario, self.commands = scenario, []
        found = dict(NO_TOOLS, npx='npx' if npx else None, yt_dlp='yt-dlp' if yt_dlp else None, whisper=whisper)
        card = next((c['id'] for c in yakala.cards(self.vault) if c['meta'].get('url') == url), None)
        card = card or yakala.capture(self.vault, url=url)['id']
        entry, raw = super().isle(card, found, state=self.approved)
        return entry, yakala.find_card(self.vault, card)['meta'], raw

    def tracks(self, data):
        """What `yakala` reads from this `yt-dlp -J` answer."""
        with patch.object(yakala, '_run', return_value=(0, json.dumps(data), '')):
            return yakala.youtube_tracks(VIDEO, {'yt_dlp': 'yt-dlp'}, self.root)

    def calls(self, tool=None):
        return [call for call in self.commands if tool in (None, call[0])]

    def track_requests(self):
        """What each yt-dlp subtitle request asked for: (--sub-langs value, automatic?)."""
        return [(call[call.index('--sub-langs') + 1], '--write-auto-subs' in call) for call in self.calls('yt-dlp')
                if '--sub-langs' in call]

    def transcript(self, scenario, method, language, words, tracks=(), warning=None, **options):
        entry, meta, raw = self.isle(scenario, **options)
        self.assertEqual((entry['durum'], entry['yontem'], meta.get('dil')), ('cikarildi', method, language))
        self.assertEqual(entry.get('dil'), language)
        self.assertIn(words, raw)
        self.assertEqual(self.track_requests(), list(tracks))
        self.assertEqual(entry.get('not'), meta.get('uyari'))
        if warning:
            self.assertIn(warning, meta['uyari'])
        else:
            self.assertNotIn('uyari', meta)
        if method == 'yt-dlp-altyazi':
            name, auto = tracks[-1]
            self.assertEqual(meta['altyazi'], name + (' (otomatik)' if auto else ' (elle)'))
        return raw

    def test_spoken_language_wins_over_dubs(self):
        # #277. One request for the original track, never one per dub.
        answers = {'': defuddle('ar', ARABIC), 'en-US': defuddle('en', ENGLISH)}
        scenario = dict(video=dubbed(), defuddle=answers, speech={'auto:en-orig': ENGLISH})
        raw = self.transcript(scenario, 'defuddle', 'en', ENGLISH)
        self.assertNotIn(ARABIC, raw)
        self.assertEqual(len(self.calls('yt-dlp')), 1)
        del answers['en-US']
        track = [('en-orig', True)]
        self.transcript(dict(scenario, fail_first=9), 'defuddle', 'ar', ARABIC, track,
                        'konusma dilinde olmayabilir: video en-US, transkript ar', whisper='whisper')
        self.assertFalse(any('-f' in call for call in self.calls('yt-dlp')))
        for installed in (True, False):
            raw = self.transcript(scenario, 'yt-dlp-altyazi', 'en', ENGLISH, track, npx=installed)
            self.assertNotIn(ARABIC, raw)
            self.assertEqual(len(self.calls('yt-dlp')), 2)

    def test_article_does_not_request_video_tracks(self):
        page = {'title': 'Yazı', 'language': 'tr', 'content': 'Uzun makale metni. ' * 20}
        with offline_completeness(self, 'https://ornek.com/yazi', page['content']):
            entry, meta, _raw = self.isle({'video': dubbed(), 'defuddle': {'': page}}, url='https://ornek.com/yazi')
        self.assertEqual(entry['yontem'], 'defuddle')
        self.assertEqual(self.calls('yt-dlp'), [])
        self.assertNotIn('--lang', self.calls('npx')[0])
        self.assertFalse({'dil', 'altyazi', 'uyari'} & set(meta))

    def test_the_page_title_replaces_an_address_a_phone_started_with_a_capital(self):
        page = {'title': 'Yazı', 'language': 'tr', 'content': 'Uzun makale metni. ' * 20}
        with offline_completeness(self, 'Https://ornek.com/yazi', page['content']):
            entry, _meta, _raw = self.isle({'defuddle': {'': page}}, url='Https://ornek.com/yazi')
        self.assertEqual(entry['baslik'], 'Yazı')

    def test_turkish_manual_then_recognised_track_even_after_http_429(self):
        auto = [('tr-orig', True)]
        manual = [('tr', False)]
        for available, refused, requests in ((True, 0, manual), (True, 1, manual + auto), (False, 0, auto)):
            data = video('tr', audio=[('tr', -1)], manual=['en', 'tr'] if available else ['en'],
                         recognised=['tr-orig', 'tr'], translated=['en', 'ar'])
            scenario = dict(video=data, fail_first=refused, speech={'manual:tr': TURKISH, 'auto:tr-orig': TURKISH})
            self.transcript(scenario, 'yt-dlp-altyazi', 'tr', TURKISH, requests, npx=False)
        self.transcript(dict(scenario, defuddle={'tr': defuddle('tr', TURKISH)}), 'defuddle', 'tr', TURKISH)

    def test_without_reliable_metadata_warn_only_if_a_dub_is_possible(self):
        for installed in (False, True):
            self.transcript(dict(video=None, defuddle={'': defuddle('ar', ARABIC)}), 'defuddle', 'ar', ARABIC, yt_dlp=installed)
            self.assertEqual(len(self.calls('yt-dlp')), int(installed))
            self.assertNotIn('--lang', self.calls('npx')[0])
        data = video(None, audio=[(None, -1)], manual=['de', 'en'])
        scenario = dict(video=data, defuddle={'': defuddle('en', ENGLISH)}, speech={'manual:en': ENGLISH})
        self.transcript(scenario, 'defuddle', 'en', ENGLISH)
        self.transcript(scenario, 'yt-dlp-altyazi', 'en', ENGLISH, [('en', False)], npx=False)
        two = video('tr', audio=[('tr', 5), ('en', -1)], recognised=['en-orig', 'tr-orig'])
        self.transcript(dict(scenario, video=two), 'defuddle', 'en', ENGLISH, warning='dublajli')
        self.assertNotIn('--lang', self.calls('npx')[0])
        scenario = dict(video=video(None, recognised=['en-orig', 'tr-orig']), speech={'auto:tr-orig': TURKISH})
        self.transcript(scenario, 'yt-dlp-altyazi', 'tr', TURKISH, [('tr-orig', True)],
                        'dublajli gorunuyor ve konusulan dil belirlenemedi; kullanilan altyazi izi: tr-orig (otomatik)', npx=False)
        entry, meta, raw = self.isle({'defuddle': {'': defuddle('en')}}, yt_dlp=False)
        self.assertIn('Altyazi bulunamadi', entry['not'])
        self.assertFalse({'dil', 'altyazi', 'uyari'} & set(meta))

    def test_whisper_language_and_model(self):
        unknown = dict(TR_AUDIO, video=video(None, audio=[('tr', 5), ('en', -1)]))
        for scenario, model, language in ((TR_AUDIO, '', 'tr'), (TR_AUDIO, 'large-v3-turbo', 'tr'), (unknown, '', None)):
            with patch.dict(os.environ, {'BEYIN_WHISPER_MODEL': model}):
                self.transcript(scenario, 'ses-whisper', language, TURKISH, npx=False, whisper='whisper',
                                warning=None if language else 'dublajli')
            args, = self.calls('whisper')
            for key, expected in (('--language', language), ('--model', model or None)):
                self.assertEqual(args[args.index(key) + 1] if key in args else None, expected)

    def test_retry_cuda_failure_on_cpu_and_report_permanent_errors(self):
        cublas = 'RuntimeError: Library cublas64_12.dll is not found or cannot be loaded'
        for empty in (False, True):
            scenario = dict(TR_AUDIO, whisper_error=cublas, whisper_works_on='cpu', whisper_empty_output=empty)
            self.transcript(scenario, 'ses-whisper', 'tr', TURKISH, warning='cublas64_12.dll',
                            npx=False, whisper='whisper-ctranslate2')
            first, retry = self.calls('whisper-ctranslate2')
            self.assertNotIn('--device', first)
            self.assertEqual(retry[retry.index('--device') + 1], 'cpu')
            self.assertIn('--language', retry)
        for tool, error, calls in [('whisper-ctranslate2', 'RuntimeError: CUDA failed', 2), ('whisper', 'Killed', 1)]:
            scenario = dict(TR_AUDIO, whisper_error=error, whisper_works_on='never', whisper_exit=int(calls == 1))
            entry, meta, _ = self.isle(scenario, npx=False, whisper=tool)
            self.assertEqual((entry['durum'], len(self.calls(tool))), ('hata', calls))
            self.assertIn(error, entry.get('not', '') + meta.get('uyari', ''))

    def test_spoken_language_and_track_order_from_metadata(self):
        german = video('de-DE', manual=['de', 'en'], recognised=['de-DE-orig', 'de-DE', 'de-orig'], translated=['de'])
        self.assertEqual(self.tracks(german)['adaylar'], [('de', False), ('de-DE-orig', True), ('de-orig', True)])
        self.assertEqual(self.tracks(video(None, recognised=['ja-orig', 'ja'], translated=['tr']))['dil'], 'ja')
        self.assertFalse(self.tracks(video(None, audio=[('en', -1), ('en-desc', -10)]))['dublaj'])
        self.assertIsNone(self.tracks(video('--evil', recognised=['en-orig', 'tr-orig']))['dil'])
        odd = video('en', manual=['live_chat', 'all', '-en', 'en.*', 'en'], recognised=['en-orig'])
        self.assertEqual(self.tracks(odd)['adaylar'], [('en', False), ('en-orig', True)])
        self.assertEqual(self.tracks({'_type': 'playlist', 'entries': [dubbed(), german]})['dil'], 'en-US')
        self.assertIsNone(self.tracks({'_type': 'playlist', 'entries': []}))

    def test_broken_captions_yield_to_clean_tracks_or_audio_but_are_never_silently_lost(self):
        track = [('en-orig', True)]
        garbled = dict(video=dict(EN_TRACK, duration=600), speech={'auto:en-orig': '[Music] ' * 40}, audio=ENGLISH)
        tags = {'': defuddle('en', TAGS)}
        for answers in ({}, tags):
            raw = self.transcript(dict(garbled, defuddle=answers), 'ses-whisper', 'en', ENGLISH, track,
                                  'Altyazi bozuk', whisper='whisper')
            self.assertNotIn('[Music]', raw)
        self.transcript(dict(video=EN_TRACK, speech={'auto:en-orig': LOOP}), 'yt-dlp-altyazi', 'en',
                        'thank you for watching', track, 'tekrar', npx=False)
        raw = self.transcript(dict(video=EN_TRACK, defuddle=tags, speech={'auto:en-orig': ENGLISH}),
                              'yt-dlp-altyazi', 'en', ENGLISH, track)
        self.assertNotIn('[Applause]', raw)

class YakalaBrokenSubtitleTest(unittest.TestCase):
    @staticmethod
    def transcript(lines, step=30):
        return '\n\n'.join('**%d:%02d** %s' % (divmod(index * step, 60) + (line,)) for index, line in enumerate(lines))

    def test_transcript_quality(self):
        chooser = random.Random(1219)
        hour = [' '.join(chooser.choice(VOCABULARY) for _ in range(75)) for _ in range(120)]
        shuffled = ' '.join(chooser.choice(('alpha', 'beta', 'gamma', 'delta', 'omega')) for _ in range(300))
        phrase = ' '.join('come back next week ' + ' '.join(VOCABULARY[4 * index:4 * index + 4]) for index in range(30))
        for text, duration in [(ENGLISH, None), ('Gol! ' * 20, None), ('Evet [Alkış] tamam.', None),
                               (self.transcript([ENGLISH]), 120), (self.transcript(['♪ ' + TURKISH + ' ♪'] * 6), 180),
                               (self.transcript(['今日は二つのモデルに同じ指示を与えて、四つの異なる構築で費用を比較しました。'] * 6), 180),
                               (self.transcript([*hour, 'thank you for watching ' * 125]), 3600)]:
            self.assertIsNone(yakala.bozuk_altyazi(text, duration), text[:40])
        for text in (LOOP, shuffled, phrase, '[Music] ♪♪', TAGS, 'ab ' + '#%&*@!?+=~ ' * 10):
            self.assertTrue(yakala.bozuk_altyazi(text), text[:40])
        self.assertTrue(yakala.bozuk_altyazi(self.transcript([ENGLISH]), 1200))
        self.assertTrue(yakala.bozuk_altyazi(self.transcript([ENGLISH, TURKISH] * 3, step=20), 600))

class YakalaInstalledTest(InstalledCase):
    def test_reprocess_hint_runs_only_the_named_card(self):
        with patch.object(yakala, 'os') as windows:
            windows.name = 'nt'
            self.assertEqual(yakala._shell_arg("O'Brien"), "'O''Brien'")
        other = yakala.capture(self.vault, text='Bekleyen baska kart')
        for i, name in enumerate(('--json', '--human', '--tekrar', "O'Brien Notlari")):
            with self.subTest(name=name):
                url = 'https://mail.google.com/mail/u/0/#inbox/' + 'a' * 15 + str(i)
                first = yakala.capture(self.vault, url=url, text='ilk')
                yakala.finish(self.vault, first['id'])
                path = self.vault / first['path']
                path.rename(path.with_name(name + '.md'))
                hint = yakala.capture(self.vault, url=url, why='yeni')['ipucu']
                command = hint[hint.index('yakala isle '):]
                if os.name == 'nt' and "'" in name:
                    self.assertEqual(command, "yakala isle 'O''Brien Notlari.md'")
                else:
                    self.assertEqual([r['id'] for r in self.entry(*shlex.split(command)[1:])['kartlar']], [name])
                self.assertEqual(yakala.find_card(self.vault, other['id'])['meta']['durum'], 'bekliyor')

    def test_session_notice_is_opt_in(self):
        yakala.capture(self.vault, url='https://x.com/a/status/7', why='okunacak')
        relative = '.agents/skills-local/beyin-yakala.md'
        local = self.vault / relative
        local.parent.mkdir(parents=True, exist_ok=True)
        original = 'İlk kart bitmeden diğerine geçme.\n'.encode('utf-8')
        local.write_bytes(original)
        self.assertNotIn('Yakalanan', self.session_start())
        installed = self.entry('kur', '--kisayol-yok')
        self.assertIsNone(installed['kisayol'])
        self.assertTrue((self.state / 'yakala.json').is_file())
        skills = [self.vault / root / 'skills/beyin-yakala/SKILL.md' for root in ('.agents', '.claude')]
        for path in skills:
            text = path.read_text(encoding='utf-8')
            foreground = text.split('## Akış', 1)[1].split('## Kurallar', 1)[0]
            self.assertLess(foreground.index(relative), foreground.index('yakala isle'))
        self.assertTrue((self.vault / installed['web_clipper_sablonu']).is_file())
        self.assertIn('Yakalanan 1 kaynak bekliyor', self.session_start())
        removed = self.entry('kaldir')
        self.assertTrue(removed['notlar_korundu'])
        self.assertFalse(any(p.exists() for p in skills))
        self.assertFalse((self.state / 'yakala.json').exists())
        self.assertEqual(len(list((self.vault / INBOX).glob('*.md'))), 1)
        self.assertNotIn('Yakalanan', self.session_start())
        self.assertEqual(local.read_bytes(), original)

# The URL would create MARKER.txt if a Windows helper passed the arguments to cmd.exe.
META_URL = 'https://example.test/watch?v=1&break>MARKER.txt&a|b(c)^d%TEMP%'
MARKER = 'MARKER.txt'

class YakalaWindowsCommandUnitTest(YakalaCase):
    def test_executable_or_plain_arguments_are_left_untouched(self):
        for command in (['C:/Tools/yt-dlp.exe', '-x', META_URL, '--no-playlist'],
                        ['C:/tools/tool.bat', 'parse', 'https://example.test/plain-path']):
            self.assertEqual(yakala._windows_safe_command(command), command)

    def test_npm_shim_is_rewritten_to_direct_node_call(self):
        node, script, npx = (self.root / name for name in ('node.exe', 'node_modules/npm/bin/npx-cli.js', 'npx.cmd'))
        script.parent.mkdir(parents=True)
        for path in (node, script, npx):
            path.write_text('', encoding='utf-8')
        arguments = ['-y', yakala.DEFUDDLE, 'parse', META_URL, '--json', '--markdown']
        self.assertEqual(yakala._windows_safe_command([str(npx), *arguments]), [str(node), str(script), *arguments])

    def test_batch_helper_with_a_metacharacter_is_declined(self):
        npx = self.file('npx.cmd')  # without node.exe and npx-cli.js next to it
        for command in ([str(npx), '-y', yakala.DEFUDDLE, 'parse', META_URL], *(['C:/tools/tool.bat', argument] for argument in (
                META_URL, 'https://e.test/%41', 'a&b', 'a|b', 'a>b', 'a"b', 'a(b)', 'a^b', 'line\nbreak'))):
            with self.subTest(command=command), self.assertRaises(yakala._UnsafeBatchArgument):
                yakala._windows_safe_command(command)

    def test_via_defuddle_falls_back_when_run_declines(self):
        self.start(fake_dns())
        state = approved_test_state(self)
        with patch.object(yakala, '_run', side_effect=yakala._UnsafeBatchArgument('npx.cmd')) as run:
            result = yakala.via_defuddle('https://example.test/x?a=1&b=2', {'npx': 'npx.cmd'}, state=state)
        run.assert_called_once()
        self.assertIsNone(result)

@unittest.skipUnless(os.name == 'nt', 'Windows cmd.exe argument handling')
class YakalaWindowsRunTest(YakalaCase):
    """Real child processes on Windows: cmd.exe is never reached, so the marker command cannot run."""

    def setUp(self):
        self.make_vault(ScratchDirectory(prefix='v3-winrun-'))  # its cleanup waits for a file an ended process still holds
        self.start(fake_dns())
        self.work = self.root
        self.marker = self.work / MARKER
        old = os.getcwd()
        os.chdir(self.work)  # so a relative MARKER.txt can only land inside the temp folder
        self.addCleanup(os.chdir, old)

    def _batch(self, name):
        path = self.work / name
        path.write_text('@echo off\r\nexit /b 0\r\n', encoding='ascii')
        return path

    def _node_layout(self):
        real = shutil.which('node')
        if not real:
            self.skipTest('node.exe not on PATH')
        node = self.work / 'node.exe'
        shutil.copy(real, node)
        recorder = self.work / 'node_modules' / 'npm' / 'bin' / 'npx-cli.js'
        recorder.parent.mkdir(parents=True)
        recorder.write_text("const fs=require('fs'),path=require('path');\n"
                            "fs.writeFileSync(path.join(__dirname,'received.json'),"
                            "JSON.stringify(process.argv.slice(2)));\n"
                            "process.stdout.write(JSON.stringify({content:'x'.repeat(120)}));\n",
                            encoding='ascii')
        self._batch('npx.cmd')  # what 3.9.0 would run instead
        return self.work / 'npx.cmd', recorder

    def test_npm_shim_runs_through_node_with_url_intact(self):
        npx, recorder = self._node_layout()
        command = [str(npx), '-y', 'parse', META_URL, '--json', '--markdown']
        yakala._run(command, timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())  # cmd.exe never executed the injected tail
        received = json.loads((recorder.parent / 'received.json').read_text(encoding='utf-8'))
        self.assertEqual(received, ['-y', 'parse', META_URL, '--json', '--markdown'])

    def test_via_defuddle_bypasses_cmd(self):
        npx, _ = self._node_layout()
        result = yakala.via_defuddle(META_URL, {'npx': str(npx)}, state=approved_test_state(self))
        self.assertFalse(self.marker.exists())
        self.assertEqual(result, 'x' * 120)

    def test_npx_without_node_layout_is_declined(self):
        npx = self._batch('npx.cmd')  # no sibling node.exe / npx-cli.js
        with self.assertRaises(OSError):
            yakala._run([str(npx), '-y', 'parse', META_URL, '--json'], timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())

    def test_other_batch_helper_is_declined(self):
        tool = self._batch('tool.bat')
        with self.assertRaises(OSError):
            yakala._run([str(tool), META_URL], timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())

class YakalaListingHeadFilterTest(YakalaCase):
    def test_listing_with_status_skips_full_body_parse_for_other_cards(self):
        waiting = yakala.capture(self.vault, text='bekleyen kart', state=self.state)
        done = yakala.capture(self.vault, text='islenmis kart', state=self.state)
        self.edit(self.vault / done['path'], durum='islendi')
        (self.vault / INBOX / 'plain.md').write_text('---\ntitle: Sade not\n---\nGövde.\n', encoding='utf-8')
        long_pad = 'x' * 620
        (self.vault / INBOX / 'long-waiting.md').write_text(
            f'---\ntur: yakala\naciklama: "{long_pad}"\ndurum: bekliyor\nbaslik: Uzun\n---\n\nGövde.\n',
            encoding='utf-8')
        with patch.object(yakala, 'read_card', wraps=yakala.read_card) as reader:
            filtered = yakala.listing(self.vault, status='bekliyor', state=self.state)
        self.assertEqual(sorted(c['id'] for c in filtered['kartlar']), sorted([waiting['id'], 'long-waiting']))
        self.assertEqual(filtered['bekleyen'], 2)
        read_names = {call.args[0].name for call in reader.call_args_list}
        self.assertEqual(read_names, {Path(waiting['path']).name, 'long-waiting.md'})
        self.assertEqual(len(yakala.listing(self.vault, state=self.state)['kartlar']), 3)


if __name__ == '__main__':
    unittest.main()
