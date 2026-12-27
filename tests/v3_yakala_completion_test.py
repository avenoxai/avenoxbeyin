"""From the shortcut to a saved card: chosen sources, the window readers, popup pipe, Escape, `yakala ekle`.

Real files and subprocess pipes; the clipboard, Win32, COM and the GPU are small models.
"""
import contextlib
import ctypes as C
import io
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
import uuid
import zlib

from v3_yakala_ajan_test import simulated, yakala as y


def png(width=2, height=2):
    head = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    body = zlib.compress((b'\0' + b'\x11\x22\x33' * width) * height)
    return y.PNG_MAGIC + y._png_chunk(b'IHDR', head) + y._png_chunk(b'IDAT', body) + y._png_chunk(b'IEND', b'')


def wait_for(check, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return bool(check())


def chosen_keys(sources):
    return [source['key'] for source in sources if source['on']]


def source(sources, key):
    return next(item for item in sources if item['key'] == key)


class WindowsPolicyTest(unittest.TestCase):
    SHOT = dict(path='window.png', width=2, height=2, method='WGC')

    def collect(self, context=None, clip=None, fresh=False, enriched=None, shot=None):
        """One reading of the window and clipboard; `enriched` is what the window reader found."""
        with patch.object(y, '_windows_clipboard', return_value=clip or {}), \
                patch.object(y, 'clipboard_fresh', return_value=fresh), \
                patch.object(y, 'clipboard_image', return_value=None), \
                patch.object(y, 'windows_enrich', side_effect=lambda ctx, cancel=None: enriched or ctx), \
                patch.object(y, 'window_image', return_value=shot) as image:
            result = y._collect_windows(context or {}, '/unused', '/unused')
        image.assert_called_once_with(result['context'] if enriched is None else enriched, cancel=None)
        return result

    def test_screenshot_only_does_not_consume_copied_files(self):
        sources = y.windows_sources({'url': 'https://example.org/', 'dosyalar': ['copied.txt'],
                                     'dosyalar_pano': True}, '', True, shot={'path': 'window.png'})
        for item in sources:
            item['on'] = item['key'] == 'w'
        self.assertFalse(source(sources, 'w')['clipboard'])
        self.assertTrue(source(sources, '1')['clipboard'])
        self.assertEqual(y._source_arguments(sources)['files'], ['window.png'])

    def test_hovered_link_is_the_default_and_the_page_stays_selectable(self):
        context = {'url': 'https://www.youtube.com/', 'baslik': 'YouTube',
                   'url_imlec': 'https://www.youtube.com/watch?v=RgvsbigEylQ', 'baslik_imlec': 'Fragman'}
        sources = y.windows_sources(context, '', False)
        chosen = y._source_arguments(sources)
        self.assertEqual((chosen['url'], chosen['title']), ('https://www.youtube.com/watch?v=RgvsbigEylQ', 'Fragman'))
        y._source_toggle(sources, source(sources, 's'))
        self.assertEqual(y._source_arguments(sources)['extra_urls'], ['https://www.youtube.com/'])
        y._source_toggle(sources, sources[0])
        self.assertEqual(y._source_arguments(sources)['url'], 'https://www.youtube.com/')

    def test_copied_page_link_marks_the_page_source_and_the_hovered_link_stays_default(self):
        context = {'url': 'https://example.org/page', 'url_imlec': 'https://example.org/hover'}
        sources = y.windows_sources(context, 'https://example.org/page', True)
        self.assertEqual([item['kind'] for item in sources].count('url'), 2)  # no duplicate row
        self.assertEqual(chosen_keys(sources), ['i'])
        self.assertFalse(source(sources, 'i')['clipboard'])
        self.assertTrue(source(sources, 's')['clipboard'])  # only choosing the page consumes the clipboard

    def test_a_window_picture_is_offered_but_never_selected_unasked(self):
        hover, page = {'url_imlec': 'https://example.org/hover'}, {'url': 'https://example.org/page'}
        for found, keys in ((hover, ['i']), (page, ['s'])):
            with self.subTest(found=found):
                result = self.collect(enriched=found, shot=self.SHOT)
                self.assertIs(result['shot'], self.SHOT)
                self.assertEqual(chosen_keys(result['sources']), keys)
                self.assertFalse(source(result['sources'], 'w')['on'])
        self.assertEqual(y._source_arguments(result['sources'])['url'], 'https://example.org/page')
        image = dict(path='clip.png', width=2, height=2, on=True)
        sources = y.windows_sources({}, 'old text', False, image, self.SHOT)
        self.assertEqual(chosen_keys(sources), [])
        y._source_toggle(sources, source(sources, 'w'))
        self.assertEqual(y._source_arguments(sources)['files'], ['window.png'])

    def test_a_window_switch_drops_the_page_and_the_hovered_link(self):
        context = {'hwnd': 42, 'uygulama': 'chrome', 'pencere': 'Old - Google Chrome', 'imlec': [10, 20]}
        with patch.object(y, '_win_foreground', side_effect=[42, 0]), \
                patch.object(y, 'windows_browser_url', return_value='https://example.org/wrong'), \
                patch.object(y, 'windows_hovered_link', return_value=('https://example.org/hover', 'Video')) as hover:
            result = y.windows_enrich(context)
        for field in ('url', 'baslik', 'url_imlec', 'baslik_imlec'):
            self.assertNotIn(field, result)
        self.assertEqual(hover.call_args.args[2], [10, 20])  # the key press position, not the pointer now

    def test_hovered_link_reader_needs_a_chromium_window_and_a_web_link(self):
        for returned, expected in (({'value': 'https://example.org/a', 'name': ' Bir\nvideo '},
                                    ('https://example.org/a', 'Bir video')),
                                   ({'value': 'javascript:void(0)'}, (None, None)), ({}, (None, None))):
            with patch.object(y, '_windows_read', return_value=returned):
                self.assertEqual(y.windows_hovered_link(42, 'chrome'), expected)
        with patch.object(y, '_windows_read', return_value={}) as read:
            y.windows_hovered_link(42, 'chrome', (5, -7))
        self.assertEqual(read.call_args.args[1], {'hwnd': 42, 'at': [5, -7]})
        with patch.object(y, '_windows_read') as read:
            self.assertEqual(y.windows_hovered_link(42, 'notepad'), (None, None))
        read.assert_not_called()  # the isolated reader is never started outside a Chromium browser

    def test_one_address_has_one_name_and_different_pages_stay_distinct(self):
        video, mail = 'https://youtube.com/watch?v=abcdefghijk', 'https://mail.google.com/mail/u/0/'
        telegram = 'https://web.telegram.org/'
        for pages in (
                (video, 'https://notyoutube.com/watch?v=abcdefghijk',
                 'https://youtube.com.evil.org/watch?v=abcdefghijk', 'https://youtube.com:8443/watch?v=abcdefghijk',
                 video + '&v=lmnopqrstuv'),  # two videos named: neither is the page
                ('https://example.org/x', 'https://example.org:444/x', 'https://example.org/x#/a',
                 'https://example.org/x#/b', 'https://example.org/y', 'https://example.org/x?q=1'),
                # Webmail and Telegram name the open item in the fragment.
                (mail, mail + '#inbox/FMfcgzQXKWdJbXqLA', mail + '#inbox/FMfcgzQXKWdJbXqLB'),
                (telegram + 'a/', telegram + 'a/#-1001', telegram + 'a/#-1002'),
                (telegram + 'k/', telegram + 'k/#@bir', telegram + 'k/#@iki'),
                ('https://[2001:4860:4860::8888]:8443/x', 'https://[2001:4860:4860::8888:8443]/x')):
            with self.subTest(distinct=pages):
                self.assertEqual(len(set(map(y.canonical, pages))), len(pages))
        for pages in (
                (video, 'https://music.youtube.com/watch?v=abcdefghijk'),
                ('http://example.org/x', 'https://www.example.org/x/', 'https://example.org/x#section'),
                *((page, page.replace('https:', 'http:')) for page in (
                    mail + '#inbox/FMfcgzQXKWdJbXqLA', telegram + 'a/#-1001', telegram + 'k/#@bir'))):
            with self.subTest(same=pages):
                self.assertEqual(len(set(map(y.canonical, pages))), 1)
        for system in ('nt', 'posix'):
            with self.subTest(system=system), simulated(system):
                self.assertEqual(y.canonical('https://www.example.org/x/'), 'example.org/x')
                self.assertEqual(y.canonical('https://x.com/b/status/42?s=20'), 'x:42')

    def test_windows_link_with_an_attached_picture_stays_a_private_link_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, picture = Path(tmp) / 'vault', Path(tmp) / 'shot.png'
            vault.mkdir()
            picture.write_bytes(png())
            with simulated('nt'):
                saved = y.capture(vault, url='https://www.youtube.com/watch?v=abcdefghijk', files=[picture])
            card = y.find_card(vault, saved['id'])
            self.assertEqual((card['meta']['kaynak_turu'], card['meta']['visibility']), ('youtube', 'private'))

    def test_browser_link_wins_over_a_fresh_clipboard_which_stays_one_key_away(self):
        sources = y.windows_sources({'url': 'https://example.org/page'}, 'https://example.org/copy', True)
        self.assertEqual(chosen_keys(sources), ['s'])
        self.assertFalse(source(sources, 's')['clipboard'])
        y._source_toggle(sources, source(sources, 'p'))
        self.assertEqual(chosen_keys(sources), ['s', 'p'])
        self.assertTrue(source(sources, 'p')['clipboard'])
        without_link = y.windows_sources({}, 'https://example.org/copy', True)
        self.assertEqual(chosen_keys(without_link), ['p'])  # no browser link: fresh clipboard leads

    def test_same_page_and_copied_link_have_one_selected_source(self):
        sources = y.windows_sources({'url': 'https://example.org/'}, 'https://example.org/', True)
        self.assertEqual(len(sources), 1)
        self.assertTrue(sources[0]['on'] and sources[0]['clipboard'])

    def test_generation_restart_cancel_and_consumption(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            self.assertFalse(y.clipboard_fresh(tmp, 10, state, 10, 'first'))
            self.assertTrue(y.clipboard_fresh(tmp, 11, state, 10, 'first'))
            self.assertTrue(y.clipboard_fresh(tmp, 11, state, 10, 'first'))  # opening/cancel is read-only
            self.assertFalse(state.exists())
            y._clipboard_saved(tmp, 11, state, 'first')
            self.assertFalse(y.clipboard_fresh(tmp, 11, state, 10, 'first'))
            self.assertTrue(y.clipboard_fresh(tmp, 12, state, 10, 'first'))
            self.assertFalse(y.clipboard_fresh(tmp, 5, state, 5, 'new-session'))
            self.assertFalse(y.clipboard_fresh(tmp, 0, state, 10, 'first'))

    def test_source_change_after_hotkey_never_selects_new_clipboard(self):
        got = self.collect({'pano_sira': 11}, {'text': 'later', 'sequence': 12}, fresh=True)
        self.assertEqual(chosen_keys(got['sources']), [])

    def test_failed_source_acquisition_removes_owned_image(self):
        image = {'folder': 'private'}
        with patch.object(y, '_windows_clipboard', return_value={}), \
                patch.object(y, 'clipboard_fresh', return_value=False), \
                patch.object(y, 'clipboard_image', return_value=image), \
                patch.object(y, 'windows_enrich', side_effect=OSError), patch.object(y, '_image_done') as done:
            with self.assertRaises(OSError):
                y._collect_windows({}, '/unused', '/unused')
        self.assertIn(((image,), {}), [(c.args, c.kwargs) for c in done.call_args_list])

    def test_copied_files_lead_only_without_a_browser_page(self):
        clip = {'dosyalar': ['C:/test/sample.pdf'], 'sequence': 12}
        page = {'url': 'https://example.org/page'}
        for enriched, url, files in ((None, None, ['C:/test/sample.pdf']), (page, page['url'], [])):
            with self.subTest(page=url):
                result = self.collect({'pano_sira': 12}, clip, fresh=True, enriched=enriched)
                self.assertEqual(result['context'].get('dosyalar'), ['C:/test/sample.pdf'])
                self.assertTrue(result['context'].get('dosyalar_pano'))
                copied = next(item for item in result['sources'] if item['kind'] == 'file')
                self.assertEqual((copied['on'], copied['clipboard']), (not url, True))
                chosen = y._source_arguments(result['sources'])
                self.assertEqual((chosen.get('url'), chosen['files']), (url, files))


class CommitAndFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()
        self.source = self.root / 'a.txt'
        self.source.write_text('private', encoding='utf-8')
        self.enterContext(simulated('nt'))

    def capture(self, letter, **options):
        return y.capture(self.vault, state=self.state, capture_id=letter * 32, **options)

    def test_extra_urls_survive_the_commit_lock_and_a_replay_is_still_idempotent(self):
        saved = self.capture('a', url='https://example.org/page', extra_urls=['https://example.org/quote'])
        replay = self.capture('a', url='https://example.org/page', extra_urls=['https://example.org/other'])
        self.assertEqual(replay['status'], 'ayni_yakalama')
        self.assertEqual(y.find_card(self.vault, saved['id'], self.state)['meta']['ek_urller'],
                         ['https://example.org/quote'])

    def test_same_id_after_a_success_never_appends_or_copies_twice(self):
        page = 'https://example.org/x'
        first = self.capture('a', url=page, files=[self.source], why='one')
        second = self.capture('a', url=page, files=[self.source], why='two')
        self.assertEqual(first['id'], second['id'])
        cards = y.cards(self.vault, self.state)
        self.assertEqual(len(cards), 1)
        self.assertNotIn('two', cards[0]['body'])
        self.assertNotIn('Yeniden yakalandi', cards[0]['body'])
        self.assertEqual(y._capture_ids(cards[0]['meta']), ['a' * 32])
        attached = [p for p in (cards[0]['path'].parent / 'dosyalar').iterdir() if not p.name.startswith('.')]
        self.assertEqual(len(attached), 1)
        self.capture('e', url=page, why='new capture')
        self.assertEqual(self.capture('a', url=page, why='OLD REPLAY')['status'], 'ayni_yakalama')
        self.assertNotIn('OLD REPLAY', y.cards(self.vault, self.state)[0]['body'])

    def test_two_threads_with_one_id_commit_once(self):
        barrier, results, errors = threading.Barrier(2), [], []

        def work():
            try:
                barrier.wait()
                results.append(self.capture('b', text='one'))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
            self.assertFalse(t.is_alive(), 'a capture is still running')
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(y.cards(self.vault, self.state)), 1)

    def test_a_failed_replace_keeps_the_old_file_and_removes_staging(self):
        target = self.vault / 'card.md'
        target.write_text('original', encoding='utf-8')
        with patch.object(y.os, 'replace', side_effect=PermissionError('locked')):
            for write in (y.write_card, y._write_raw):
                arguments = ({'private': True}, 'SECRET') if write is y.write_card else ('SECRET',)
                with self.subTest(write=write.__name__), self.assertRaises(PermissionError):
                    write(target, *arguments)
                self.assertEqual(target.read_text(), 'original')
                self.assertEqual([path.name for path in self.vault.iterdir()], ['card.md'])
            y._clipboard_saved(self.vault, 12, self.state, 'session')
        self.assertEqual(list((self.state / 'yakala').iterdir()), [])

    def test_failed_fdopen_closes_descriptor_and_staging(self):
        real, descriptors = os.open, []

        def created(*args, **kw):
            descriptors.append(real(*args, **kw))
            return descriptors[-1]

        with patch.object(y.os, 'open', side_effect=created), \
                patch.object(y.os, 'fdopen', side_effect=OSError('fdopen failed')):
            with self.assertRaises(OSError):
                y.write_card(self.vault / 'a.md', {}, 'SECRET')
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_failed_commit_or_copy_removes_new_attachments_but_not_the_original(self):
        with patch.object(y, 'write_card', side_effect=PermissionError), self.assertRaises(PermissionError):
            self.capture('c', files=[self.source])
        with self.assertRaises(ValueError):
            self.capture('d', files=[self.source, self.vault / 'missing'])
        self.assertEqual(self.source.read_text(), 'private')
        self.assertEqual(list(y.inbox(self.vault, self.state).rglob('a.txt')), [])


class ReaderProcessTest(unittest.TestCase):
    ANSWER = ('import sys,struct,json;sys.stdin.buffer.read();'
              "h=json.dumps({'value':{'text':'ok'},'blobs':[]}).encode();"
              "sys.stdout.buffer.write(struct.pack('<I',len(h))+h)")

    def read(self, body, *limits):
        return y._process_packet([sys.executable, '-c', body], {}, *limits)

    def test_timeout_kills_reader_and_next_read_succeeds(self):
        owners = []
        original = y._OwnedProcess

        def start(*a, **k):
            item = original(*a, **k)
            owners.append(item)
            return item

        with patch.object(y, '_OwnedProcess', side_effect=start):
            before = time.monotonic()
            result = self.read('import time;time.sleep(30)', 0.3)
            self.assertEqual(result.get('error'), 'timeout')
            self.assertLess(time.monotonic() - before, 3)
            self.assertIsNotNone(owners[0].process.poll())
            self.assertEqual(self.read(self.ANSWER, 3), {'text': 'ok'})
        self.assertEqual(len(owners), 2)

    def test_cancel_kills_reader(self):
        event = threading.Event()
        timer = threading.Timer(0.2, event.set)
        timer.start()
        try:
            result = self.read('import time;time.sleep(30)', 10, event)
        finally:
            timer.join()
        self.assertEqual(result.get('error'), 'cancelled')

    def test_no_launch_for_already_cancelled_request(self):
        event = threading.Event()
        event.set()
        with patch.object(y, '_OwnedProcess') as spawn:
            self.read(self.ANSWER, 3, event)
        spawn.assert_not_called()

    def test_malformed_child_reply_and_child_crash_are_not_content(self):
        self.assertEqual(self.read("print('not a packet')", 3), {})
        self.assertEqual(self.read('raise SystemExit(4)', 3)['error'], 'reader-exit')

    def test_packet_roundtrip_and_boundaries(self):
        value = dict(text='Türkçe', png=b'PNG', dib=b'DIB')
        self.assertEqual(y._parse_read_packet(y._read_packet(value)), value)
        for raw in (b'', b'abcd', struct.pack('<I', 1000000), y._read_packet(value)[:-1], y._read_packet(value) + b'x'):
            self.assertEqual(y._parse_read_packet(raw), {})
        with patch.object(y, 'WIN_MESSAGE_LIMIT', 5):
            with self.assertRaises(ValueError):
                y._read_packet({'text': 'long'})

    def test_large_unicode_text_uses_bounded_binary_transport(self):
        value = {'text': 'Türkçe 🧠 ' * 20000, 'sequence': 100}
        packet = y._read_packet(value)
        self.assertLess(struct.unpack_from('<I', packet)[0], 1024)
        self.assertEqual(y._parse_read_packet(packet), value)
        with patch.object(y, 'WIN_TEXT_LIMIT', 10):
            with self.assertRaises(ValueError):
                y._read_packet(value)
            self.assertEqual(y._parse_read_packet(packet), {})

    def test_private_endpoint_never_needs_a_vault(self):
        # The real reader process. Linux rejects native requests, but still answers in the private protocol.
        answer = y._windows_read('wgc', {'hwnd': 0} if os.name == 'nt' else {}, 5)
        self.assertEqual(answer.get('error'), 'ValueError')


class ImageBackendTest(unittest.TestCase):
    def image(self, *answers, foreground=(42, 42, 42, 42)):
        """The window picture after these reader answers, and the readers that were asked."""
        with patch.object(y, '_win_foreground', side_effect=foreground), \
                patch.object(y, '_windows_read', side_effect=answers) as read:
            image = y.window_image({'schema': 2, 'hwnd': 42})
        if image:
            self.addCleanup(y._image_done, image)
        return image, [call.args[0] for call in read.call_args_list]

    def test_wgc_leads_printwindow_is_the_only_fallback_and_a_switched_window_gives_nothing(self):
        valid = dict(png=png(), width=2, height=2)
        both = ['wgc', 'printwindow']
        for answers, method, asked in (
                ([valid], 'WGC', ['wgc']),
                ([{}, valid], 'PrintWindow', both),
                ([{'error': 'timeout'}, valid], 'PrintWindow', both),
                ([{'png': b'broken', 'width': 2, 'height': 2}, valid], 'PrintWindow', both),
                ([{}, {}], None, both)):  # never a picture of the whole desktop
            with self.subTest(answers=answers):
                image, readers = self.image(*answers)
                self.assertEqual((image and image['method'], readers), (method, asked))
        with patch.object(y.tempfile, 'mkdtemp') as folder:
            self.assertIsNone(self.image(valid, foreground=(42, 42, 0))[0])
        folder.assert_not_called()

    def test_duplicate_png_header_and_excess_pixels_are_rejected(self):
        first = png()
        duplicate = first[:33] + first[8:33] + first[33:]
        self.assertIsNone(y.png_info(duplicate))
        with patch.object(y, 'IMAGE_PIXEL_LIMIT', 3):
            self.assertIsNone(y.png_info(first))
            dib = struct.pack('<IiiHHIIiiII', 40, 2, 2, 1, 32, 0, 16, 0, 0, 0, 0) + b'\0' * 16
            self.assertIsNone(y.dib_to_png(dib))

    def test_thumbnail_opens_only_a_validated_picture_of_the_stated_size(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'image.png'
        photo = Mock()
        photo.width.return_value, photo.height.return_value = 2, 2
        fake = types.SimpleNamespace(PhotoImage=Mock(return_value=photo), TclError=RuntimeError)
        header = struct.pack('>IIBBBBB', 100000, 100000, 8, 2, 0, 0, 0)
        huge = y.PNG_MAGIC + y._png_chunk(b'IHDR', header) + y._png_chunk(b'IDAT', b'x') + y._png_chunk(b'IEND', b'')
        with patch.dict(sys.modules, tkinter=fake), simulated('nt'):
            path.write_bytes(huge)
            self.assertIsNone(y._image_thumb(None, dict(path=path, width=100000, height=100000)))
            path.write_bytes(png())
            self.assertIsNone(y._image_thumb(None, dict(path=path, width=3, height=2)))
            fake.PhotoImage.assert_not_called()
            self.assertIs(y._image_thumb(None, dict(path=path, width=2, height=2)), photo)
            self.assertEqual(fake.PhotoImage.call_args.kwargs['file'], path)


class ProtocolClientTest(unittest.TestCase):
    def make(self, packets):
        pipe = Mock()
        pipe.failed = threading.Event()
        pipe.receive.side_effect = list(packets) + [None] * 20
        pipe.send.return_value = True
        return y._WindowSession(Mock(), 'a' * 32, pipe), pipe

    def activate(self, **changes):
        value = dict(capture_id='b' * 32, context={'schema': 2, 'hwnd': 42}, source_hwnd=42)
        value.update(changes)
        return y._protocol_message('ACTIVATE', 'a' * 32, **value)

    def test_ready_has_instance_schema_version_native_hwnd_and_pid(self):
        session, pipe = self.make([])
        with patch.object(y, '_win_hwnd', return_value=123):
            session.ready()
        message = pipe.send.call_args.args[0]
        self.assertTrue(y._protocol_valid(message, 'a' * 32, ('READY',)))
        self.assertEqual((message['hwnd'], message['pid']), (123, os.getpid()))

    def test_activate_once_then_focus_keeps_original_context(self):
        focus = y._protocol_message('FOCUS', 'a' * 32, capture_id='b' * 32, source_hwnd=77)
        session, pipe = self.make([self.activate(), focus])
        session.focus = Mock()
        session.poll()
        self.assertEqual(session.context, {'schema': 2, 'hwnd': 42})
        self.assertEqual(session.source, 77)
        self.assertEqual(pipe.send.call_args.args[0]['type'], 'ACTIVE')
        session.focus.assert_called_once_with(77)

    def test_old_schema_version_instance_and_wrong_capture_are_rejected(self):
        for field, value in (('schema', 2), ('version', 'old'), ('instance', 'c' * 32)):
            message = self.activate()
            message[field] = value
            session, _ = self.make([message])
            session.poll()
            self.assertTrue(session.cancel.is_set(), field)
            self.assertIsNone(session.context)
        message = y._protocol_message('FOCUS', 'a' * 32, capture_id='c' * 32, source_hwnd=77)
        session, _ = self.make([self.activate(), message])
        session.poll()
        self.assertTrue(session.cancel.is_set())

    def test_replayed_activate_is_not_a_second_capture(self):
        session, _ = self.make([self.activate(), self.activate()])
        session.poll()
        self.assertTrue(session.cancel.is_set())
        self.assertEqual(session.capture_id, 'b' * 32)

    def test_parent_eof_and_stop_cancel_the_owned_popup(self):
        for packet in (None, y._protocol_message('STOP', 'a' * 32)):
            session, pipe = self.make([packet] if packet else [])
            if not packet:
                pipe.failed.set()
            session.dismiss = Mock()
            session.poll()
            self.assertTrue(session.cancel.is_set())
            session.dismiss.assert_called_once()


FAKE_POPUP = r'''
import json, os, sys, time
instance, path, mode, version, schema = sys.argv[1:]
schema = int(schema)
capture = None
def record(message):
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(dict(pid=os.getpid(), **message))+'\n')
def send(kind, **fields):
    print(json.dumps(dict(type=kind, instance=instance, schema=schema, version=version, **fields)), flush=True)
record(dict(event='spawn'))
send('READY', hwnd=111, pid=os.getpid())
if mode == 'unread':
    time.sleep(30)
else:
    for line in sys.stdin.buffer:
        message=json.loads(line)
        record(message)
        if message['type']=='ACTIVATE':
            capture=message['capture_id']
            send('ACTIVE', capture_id=capture)
        elif message['type']=='STOP':
            if capture:
                send('DONE', capture_id=capture, status='vazgecildi')
            break
'''


class BrokerPipeTest(unittest.TestCase):
    def start(self, mode='normal', schema=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        script, log = root / 'popup.py', root / 'packets.jsonl'
        script.write_text(FAKE_POPUP, encoding='utf-8')
        grants, problems = [], []

        def command(*args):
            instance = args[args.index('--instance') + 1]
            return [sys.executable, str(script), instance, str(log), mode, y.WIN_CAPTURE_VERSION,
                    str(y.WIN_CAPTURE_SCHEMA if schema is None else schema)]

        with patch.object(y, '_clipboard_sequence', return_value=10):
            broker = y._WindowsPopupBroker(command, lambda pid: grants.append(pid) or True, problems.append,
                                            validate_window=lambda hwnd, pid: hwnd == 111 and pid > 0)
        self.addCleanup(broker.close)

        def records():
            try:
                return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines() if line.strip()]
            except (OSError, ValueError):
                return []

        return broker, records, grants, problems

    def test_real_pipe_one_popup_repeated_keys_and_cooperative_shutdown(self):
        broker, records, grants, problems = self.start()
        context = dict(schema=2, hwnd=42, pencere='original')
        self.assertTrue(broker.press(context))
        self.assertTrue(wait_for(lambda: any(r.get('type') == 'ACTIVATE' for r in records())))
        self.assertTrue(wait_for(lambda: broker.pipe is not None and not broker.pipe.incoming.qsize()))
        for _ in range(10):
            self.assertTrue(broker.press(dict(schema=2, hwnd=99, pencere='other window')))
        self.assertTrue(wait_for(lambda: any(r.get('type') == 'FOCUS' for r in records())))
        sent = records()
        self.assertEqual(sum(r.get('event') == 'spawn' for r in sent), 1)
        activations = [r for r in sent if r.get('type') == 'ACTIVATE']
        self.assertEqual(len(activations), 1)
        self.assertEqual(activations[0]['context']['pencere'], 'original')
        self.assertTrue(all(r['capture_id'] == activations[0]['capture_id'] for r in sent if r.get('type') == 'FOCUS'))
        self.assertTrue(grants)
        broker.close()
        self.assertFalse(broker.thread.is_alive())
        self.assertTrue(any(r.get('type') == 'STOP' for r in records()))
        self.assertEqual(problems, [])

    def test_old_ready_schema_is_rejected_without_activation(self):
        broker, records, _, problems = self.start(schema=2)
        broker.press(dict(schema=2, hwnd=42))
        self.assertTrue(wait_for(lambda: broker.error is not None))
        broker.close()
        self.assertFalse(any(r.get('type') == 'ACTIVATE' for r in records()))
        self.assertTrue(problems)

    def test_unread_pipe_never_blocks_the_hotkey_caller(self):
        broker, records, _, problems = self.start(mode='unread')
        context = dict(schema=2, hwnd=42, pencere='x' * 24000)
        before = time.monotonic()
        for _ in range(40):
            self.assertTrue(broker.press(context))
        self.assertLess(time.monotonic() - before, 0.6)
        self.assertTrue(wait_for(lambda: bool(records())))
        before = time.monotonic()
        broker.close()
        self.assertLess(time.monotonic() - before, 4)
        self.assertFalse(broker.thread.is_alive())
        self.assertEqual(sum(r.get('event') == 'spawn' for r in records()), 1)


class AbiBasicsTest(unittest.TestCase):
    def test_windows_struct_sizes_are_not_host_c_long_sizes(self):
        t = y._win_abi_types()
        self.assertEqual(C.sizeof(t.GUID), 16)
        self.assertEqual(C.sizeof(t.SIZE), 8)
        self.assertEqual(C.sizeof(t.TEXTURE), 44)
        self.assertEqual(t.MAPPED.RowPitch.offset, C.sizeof(C.c_void_p))
        self.assertEqual(C.sizeof(t.MAPPED), 16 if C.sizeof(C.c_void_p) == 8 else 12)

    def test_guid_bytes_follow_windows_little_endian_layout(self):
        for value in y.WGC_IIDS.values():
            self.assertEqual(bytes(y._abi_guid(value)), uuid.UUID(value).bytes_le)

    def test_slots_against_sdk_inherited_method_order(self):
        expected = dict(QueryInterface=0, Release=2, Close=6, CreateForWindow=3, ItemSize=7,
                        IsSupported=6, CreateFreeThreaded=6, TryGetNextFrame=7, CreateCaptureSession=10,
                        StartCapture=6, Surface=6, ContentSize=8, GetInterface=3, CreateTexture2D=5,
                        GetDesc=10, CopyResource=47, Map=14, Unmap=15)
        self.assertEqual(y.WGC_SLOTS, expected)

    def test_raw_vtable_call_uses_signed_hresult_and_exact_slot(self):
        called = []
        callback_type = C.CFUNCTYPE(C.c_int32, C.c_void_p, C.c_int32)
        good = callback_type(lambda obj, n: called.append(n) or 0)
        bad = callback_type(lambda obj, n: -2147467259)
        table = (C.c_void_p * 2)(C.cast(good, C.c_void_p), C.cast(bad, C.c_void_p))
        instance = (C.c_void_p * 1)(C.cast(table, C.c_void_p))
        with patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True):
            self.assertEqual(y._abi_call(C.cast(instance, C.c_void_p), 0, (C.c_int32,), (17,)), 0)
            with self.assertRaisesRegex(OSError, '80004005'):
                y._abi_call(C.cast(instance, C.c_void_p), 1, (C.c_int32,), (17,))
        self.assertEqual(called, [17])

    def test_row_pitch_padding_is_not_saved_as_pixels(self):
        buffer = C.create_string_buffer(b'abcdefghPAD!ijklmnopPAD!')
        self.assertEqual(y._mapped_rows(C.addressof(buffer), 12, 2, 2, 2, 2), b'abcdefghijklmnop')
        for args in ((7, 2, 2, 2, 2), (12, 3, 2, 2, 2), (12, 2, 3, 2, 2)):
            with self.assertRaises(ValueError):
                y._mapped_rows(C.addressof(buffer), *args)


class EscapeGuardTest(unittest.TestCase):
    @contextlib.contextmanager
    def guard(self, held=(), foreground=42):
        user, kernel, root, dismiss = Mock(), Mock(), Mock(), Mock()
        user.GetForegroundWindow.return_value = foreground
        user.GetAsyncKeyState.side_effect = lambda key: -32768 if key in held else 0
        user.SetWindowsHookExW.return_value = 100
        user.CallNextHookEx.return_value = 73
        kernel.GetModuleHandleW.return_value = 1
        with patch.object(C, 'WinDLL', side_effect=lambda name, **_kw: user if name == 'user32' else kernel, create=True), \
                patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True):
            stop = y._win_escape_guard(root, 99, 42, dismiss)
            callback = user.SetWindowsHookExW.call_args.args[1]

            def key(vk, message=0x100, flags=0, code=0):
                data = (C.c_uint32 * 6)(vk, 0, flags, 0, 0, 0)
                return callback(code, message, C.addressof(data))

            try:
                yield key, root, dismiss, user
            finally:
                stop()

    def test_modified_escape_passes_without_dismissing(self):
        combos = [(0x11, 0x10), (0x11,), (0x12,), (0xA2,), (0xA3,), (0xA0,), (0xA1,), (0x5B,), (0x5C,)]
        for keys in combos:
            with self.subTest(keys=keys), self.guard() as (key, root, dismiss, user):
                for vk in keys:
                    self.assertEqual(key(vk, 0x104 if vk == 0x12 else 0x100), 73)
                self.assertEqual(key(0x1B), 73)
                root.after.call_args.args[1]()
                dismiss.assert_not_called()
                self.assertEqual(user.GetAsyncKeyState.call_count, 8, 'no asynchronous polling in the callback')

    def test_releasing_one_of_two_control_keys_keeps_escape_modified(self):
        with self.guard() as (key, root, dismiss, _user):
            key(0xA2)
            key(0xA3)
            key(0xA2, 0x101)
            self.assertEqual(key(0x1B), 73)
            key(0xA3, 0x101)
            self.assertEqual(key(0x1B), 1)
            root.after.call_args.args[1]()
            dismiss.assert_called_once()

    def test_modifier_held_before_hook_is_respected_until_release(self):
        for vk in (0xA0, 0xA2, 0xA3, 0xA4, 0x5B):
            with self.subTest(vk=vk), self.guard(held=(vk,)) as (key, root, dismiss, _user):
                self.assertEqual(key(0x1B), 73)
                key(vk, 0x105 if vk == 0xA4 else 0x101)
                self.assertEqual(key(0x1B), 1)
                root.after.call_args.args[1]()
                dismiss.assert_called_once()

    def test_alt_context_and_key_up_are_passed(self):
        with self.guard() as (key, root, dismiss, _user):
            self.assertEqual(key(0x1B, 0x104, flags=0x20), 73)
            self.assertEqual(key(0x1B, 0x101, flags=0x80), 73)
            self.assertEqual(key(0x1B, code=-1), 73)
            root.after.call_args.args[1]()
            dismiss.assert_not_called()

    def test_plain_escape_in_another_window_passes_and_dismisses(self):
        with self.guard(foreground=777) as (key, root, dismiss, _user):
            self.assertEqual(key(0x1B), 73)
            root.after.call_args.args[1]()
            dismiss.assert_called_once()


class AddItemsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-ekle-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.source = self.root / 'fiş 1.txt'
        self.source.write_text('Kira 45.000 TL', encoding='utf-8')

    def add(self, *items):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(y.main(['ekle', *map(str, items)], vault=self.vault, state=self.state), 0)
        return y.find_card(self.vault, json.loads(out.getvalue())['id'])

    def refuse(self, message, *items):
        with self.assertRaisesRegex(ValueError, message):
            self.add(*items)
        self.assertEqual(y.cards(self.vault), [])  # nothing is reported as captured

    def test_further_links_join_the_card_as_links(self):
        first, second, third = ('https://youtu.be/aaaaaaaaaaa', 'https://youtu.be/bbbbbbbbbbb', 'https://example.org/yazi')
        card = self.add(first, second, 'Karşılaştır', third, second)
        self.assertEqual((card['meta']['url'], card['meta']['ek_urller']), (first, [second, third]))
        self.assertEqual(y._section(card['body'], 'Secim'), '> Karşılaştır')
        self.assertEqual(len(y.cards(self.vault)), 1)

    def test_another_address_of_the_same_page_stays_on_the_card(self):
        """One page is one source, but its `#` part or a video's `t=` is what the user meant to keep."""
        video, sheet = 'https://youtu.be/aaaaaaaaaaa', 'https://docs.google.com/spreadsheets/d/x/edit'
        for items in ((video + '?t=60', video + '?t=900'), ('https://example.org/belge#kira', 'https://example.org/belge#depozito'),
                      (sheet + '#gid=0', sheet + '#gid=77', 'iki sekmeyi karsilastir'),
                      ('https://example.org/yazi', 'http://10.0.0.1/x#bir', 'http://10.0.0.1/x#iki')):
            with self.subTest(items=items):
                body = self.add(*items)['body']
                for item in items:
                    self.assertEqual(len(re.findall(r'(?m)^(?:- |> )?' + re.escape(item) + '$', body)), 1, body)

    def test_another_address_added_to_an_existing_card_stays_too(self):
        page, video = 'https://example.org/yazi', 'https://youtu.be/aaaaaaaaaaa'
        first = self.add(video)
        for items in ((video, video + '?t=1500'), (video + '?t=1600', video), (video + '?t=1700',)):
            with self.subTest(items=items):
                again = self.add(*items)
                self.assertEqual(again['id'], first['id'])
                for item in items:
                    self.assertIn(item + '\n', again['body'] + '\n')
        self.add(page, video + '?t=1')
        card = self.add(page, video + '?t=2')
        self.assertEqual(card['meta']['ek_urller'], [video + '?t=1'])
        self.assertIn('- ' + video + '?t=2', card['body'])
        card = self.add(page, video + '?t=1')  # nothing new to say about addresses
        self.assertEqual(card['body'].count(video + '?t=1'), 1)

    def test_a_later_link_does_not_erase_the_noted_address(self):
        page, video = 'https://example.org/yazi', 'https://youtu.be/aaaaaaaaaaa'
        self.add(page)
        self.add(page, video + '?t=1', video + '?t=2')
        card = self.add(page, 'https://example.org/ucuncu')
        self.assertEqual(card['meta']['ek_urller'], [video + '?t=1', 'https://example.org/ucuncu'])
        self.assertIn('- ' + video + '?t=2\n', card['body'])

    def test_an_item_next_to_metin_is_not_dropped(self):
        self.assertEqual(y._section(self.add('birinci', '--metin', 'ikinci')['body'], 'Secim'), '> ikinci\n> birinci')

    def test_a_folder_is_refused_not_stored_as_its_path(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        self.refuse('Klasor yakalanmaz.*Tez', folder)
        self.refuse('Klasor yakalanmaz.*Tez', self.source, folder)

    def test_a_missing_file_path_is_refused_not_stored_as_text(self):
        self.refuse('bulunamadi.*yok.pdf', self.root / 'Belgelerim' / 'yok.pdf')
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            self.refuse('bulunamadi.*yok.pdf', '~/yok.pdf')

    def test_a_missing_folder_is_refused_too(self):
        self.refuse('Dosya ya da klasor bulunamadi.*Tezz', self.root / 'Tezz')  # no extension to go by, but its place is there
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root)}):
            self.refuse('Dosya ya da klasor bulunamadi.*Tezz', '~/Tezz')

    def test_a_file_address_names_the_file(self):
        card = self.add(self.source.as_uri())
        self.assertEqual((self.vault / card['meta']['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_a_missing_file_address_is_refused(self):
        self.refuse('bulunamadi.*yok.pdf', (self.root / 'yok.pdf').as_uri())
        self.refuse('Klasor yakalanmaz', self.root.as_uri())

    def test_a_file_is_still_copied(self):
        card = self.add(self.source)
        self.assertEqual(card['meta']['kaynak_turu'], 'dosya')
        self.assertEqual((self.vault / card['meta']['ekli_dosyalar'][0]).read_text(encoding='utf-8'), 'Kira 45.000 TL')

    def test_text_stays_text_whatever_it_looks_like(self):
        for text in ('kelime ' * 200, '~50 kişi geldi', '~yok-boyle-biri/not', '/compact komutunu dene', 'rapor.pdf geldi mi',
                     '/model v1.5', 've/veya', 'http hatası', '/plan yap/boz', 'file:// adresi nedir',
                     '~/ klasörünü temizle', 'https adresi değil', '/clear ile başla\nsonra README.md', 'bugün/yarın'):
            with self.subTest(text=text[:30]):
                card = self.add(text)
                self.assertEqual(card['meta']['kaynak_turu'], 'metin')
                self.assertEqual(y._section(card['body'], 'Secim'), y._quote(text))
        note = str(self.root) + '/notlar klasörünü temizle'  # a sentence that starts with a real place
        self.assertEqual(y._section(self.add(note)['body'], 'Secim'), '> ' + note)
        with self.assertRaisesRegex(ValueError, 'Yakalanacak bir sey yok'):
            self.add('')

    def test_send_to_shows_the_refusal_because_pythonw_has_no_console(self):
        folder = self.root / 'Tez'
        folder.mkdir()
        box = Mock()
        with simulated('nt'), \
                patch.object(C, 'windll', Mock(user32=Mock(MessageBoxW=box)), create=True):
            self.refuse('Klasor yakalanmaz', '--arac', 'gonder-menusu', folder)
            self.assertIn('Tez', box.call_args.args[1])
            box.reset_mock()
            with patch.object(y, 'capture', side_effect=PermissionError('dosya kilitli')), \
                    self.assertRaises(PermissionError):
                self.add('--arac', 'gonder-menusu', self.source)
            self.assertIn('dosya kilitli', box.call_args.args[1])
            box.reset_mock()
            self.refuse('Klasor yakalanmaz', folder)  # an agent or a terminal reads the error itself
            box.assert_not_called()


if __name__ == '__main__':
    unittest.main()
