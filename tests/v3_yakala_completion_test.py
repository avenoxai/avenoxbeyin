import os
import struct
import sys
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
from v3_yakala_helpers import YakalaCase, yakala as y
import base64
from pathlib import Path
import tempfile
import zlib
import v3_yakala_pano_test as pano
from v3_yakala_window_helpers import fake_tkinter, seen, y

# --- from v3_yakala_completion_test.py ---
png = lambda *a, **kw: png_bytes(*a, **kw)

def windows_os():
    return types.SimpleNamespace(**{**vars(os), 'name': 'nt'})

class WindowsPolicyTest(YakalaCase):
    def collect(self, context, clipboard=None, fresh=False, picture=None, enriched=None, shot=None):
        """_collect_windows over fixed readers; self.image is the window picture reader."""
        def enrich(ctx, cancel=None):
            if isinstance(enriched, Exception):
                raise enriched
            return ctx if enriched is None else enriched
        with patch.object(y, '_windows_clipboard', return_value=clipboard or {}), \
                patch.object(y, 'clipboard_fresh', return_value=fresh), \
                patch.object(y, 'clipboard_image', return_value=picture), \
                patch.object(y, 'windows_enrich', side_effect=enrich), \
                patch.object(y, 'window_image', return_value=shot) as self.image:
            return y._collect_windows(context, '/unused', '/unused')

    def test_fragments_and_ports_that_name_different_sources(self):
        for page in ('https://mail.google.com/mail/u/0/#inbox/FMfcgzQXKWdJbXqL',
                     'https://web.telegram.org/a/#-',
                     'https://web.telegram.org/k/#@'):
            self.assertNotEqual(y.canonical(page + '1001'), y.canonical(page + '1002'))
        video = 'https://youtube.com/watch?v=abcdefghijk'
        pages = (video, video + '&v=lmnopqrstuv', video.replace('youtube', 'notyoutube'),
                 video.replace('.com', '.com:8443'), video.replace('.com', '.com.evil.org'),
                 'https://[2001:4860:4860::8888]:8443/x', 'https://[2001:4860:4860::8888:8443]/x')
        self.assertEqual(len(set(map(y.canonical, pages))), len(pages))

    def test_windows_link_with_an_attached_picture_stays_private(self):
        with patch.object(y, 'os', windows_os()):
            saved = y.capture(self.vault, url='https://youtu.be/abcdefghijk', files=[self.file('shot.png', png(2, 2))])
        meta = y.find_card(self.vault, saved['id'])['meta']
        self.assertEqual((meta['kaynak_turu'], meta['visibility']), ('youtube', 'private'))

    def test_only_changes_since_launch_or_save_are_fresh(self):
        def fresh(n):
            return y.clipboard_fresh(self.vault, n, self.state, 10, 'first')
        self.assertEqual([fresh(10), fresh(11)], [False, True])
        y._clipboard_saved(self.vault, 11, self.state, 'first')
        self.assertEqual([fresh(11), fresh(12), fresh(0)], [False, True, False])
        self.assertFalse(y.clipboard_fresh(self.vault, 5, self.state, 5, 'after-restart'))

    def test_source_change_after_hotkey_never_selects_new_clipboard(self):
        got = self.collect({'pano_sira': 11}, {'text': 'later', 'sequence': 12}, fresh=True)
        self.assertFalse(any(s['on'] for s in got['sources']))

    def test_verified_page_or_link_also_offers_an_unselected_screenshot(self):
        shot = dict(path='window.png', width=2, height=2)
        for key in ('url', 'url_imlec'):
            url = 'https://example.org/page'
            result = self.collect({}, enriched={key: url}, shot=shot)
            self.image.assert_called_once_with({key: url}, cancel=None)
            self.assertIs(result['shot'], shot)
            self.assertFalse(next(s for s in result['sources'] if s['key'] == 'w')['on'])
            self.assertEqual(y._source_arguments(result['sources'])['url'], url)

    def test_page_can_be_selected_instead_of_hovered_link(self):
        page = 'https://example.org/page'
        sources = y.windows_sources(dict(url=page, url_imlec=page + '/link'), page, True)
        _, tab = sources
        self.assertEqual(y._source_arguments(sources)['url'], page + '/link')
        self.assertTrue(tab['clipboard'])
        for source in sources:
            y._source_toggle(sources, source)
        self.assertEqual(y._source_arguments(sources)['url'], page)

    def test_switch_after_reading_chrome_drops_the_hovered_link(self):
        with patch.object(y, '_win_foreground', side_effect=[42, 0]), \
                patch.object(y, 'windows_browser_url', return_value=None), \
                patch.object(y, 'windows_hovered_link', return_value=('https://example.org/link', 'Link')) as hover:
            result = y.windows_enrich(dict(hwnd=42, uygulama='chrome', imlec=[10, 20]))
        self.assertEqual(hover.call_args.args[2], [10, 20])
        self.assertFalse(result.get('url_imlec') or result.get('baslik_imlec'))

    def test_failed_source_acquisition_removes_owned_image(self):
        image = {'folder': 'private'}
        with patch.object(y, '_image_done') as done, self.assertRaises(OSError):
            self.collect({}, picture=image, enriched=OSError())
        self.assertIn(((image,), {}), [(c.args, c.kwargs) for c in done.call_args_list])

    def test_copied_files_lead_only_without_a_browser_page(self):
        files, page = ['C:/test/sample.pdf'], 'https://example.org/page'
        for enriched, kinds in ((None, ['file']), ({'url': page}, ['url'])):
            with self.subTest(selected=kinds):
                result = self.collect({'pano_sira': 12}, {'dosyalar': files, 'sequence': 12},
                                      fresh=True, enriched=enriched)
                self.assertEqual(result['context'].get('dosyalar'), files)
                self.assertTrue(result['context'].get('dosyalar_pano'))
                self.assertEqual([s['kind'] for s in result['sources'] if s['on']], kinds)
                self.assertTrue(next(s for s in result['sources'] if s['kind'] == 'file')['clipboard'])
                arguments = y._source_arguments(result['sources'])
                self.assertEqual(arguments['files'], [] if enriched else files)
                self.assertEqual(arguments['url'], page if enriched else None)

class CommitAndFilesTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.start(patch.object(y, 'os', windows_os()))

    def test_replay_cannot_append_a_note_link_or_file_even_after_recapture(self):
        source = self.file('source.txt', 'private')
        page, extra = 'https://example.org/x', 'https://example.org/quote'
        def send(why, key, link):
            return y.capture(self.vault, url=page, files=[source], why=why, state=self.state,
                             extra_urls=[link], capture_id=key * 32)

        saved = send('one', 'a', extra)
        for round_number in (1, 2):
            card, = y.cards(self.vault, self.state)
            before = card['path'].read_bytes()
            replay = send('OLD REPLAY', 'a', 'https://example.org/other')
            self.assertEqual((replay['id'], replay['status']), (saved['id'], 'ayni_yakalama'))
            self.assertEqual((card['path'].read_bytes(), card['meta']['ek_urller']), (before, [extra]))
            copies = [p for p in (card['path'].parent / 'dosyalar').iterdir() if not p.name.startswith('.')]
            self.assertEqual(len(copies), round_number)
            if round_number == 1:
                self.assertEqual(y._capture_ids(card['meta']), ['a' * 32])
                send('new capture', 'e', extra)

    def test_two_threads_with_one_id_commit_once(self):
        from concurrent.futures import ThreadPoolExecutor
        barrier = threading.Barrier(2)
        def work():
            barrier.wait(timeout=30)
            return y.capture(self.vault, text='one', state=self.state, capture_id='b' * 32)['status']
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(work) for _ in range(2)]
            self.assertCountEqual([f.result(timeout=30) for f in futures], ['yakalandi', 'ayni_yakalama'])
        self.assertEqual(len(y.cards(self.vault, self.state)), 1)

    def test_failed_replacements_preserve_old_bytes_and_leave_no_staging(self):
        target = self.vault / 'card.md'
        target.write_bytes(b'original')
        with patch.object(y.os, 'replace', side_effect=PermissionError):
            self.assertRaises(PermissionError, y.write_card, target, {'private': True}, 'SECRET')
            self.assertRaises(PermissionError, y._write_raw, self.vault / 'raw.md', 'SECRET')
            y._clipboard_saved(self.vault, 12, self.state, 'session')
        self.assertEqual(target.read_bytes(), b'original')
        self.assertEqual(list(self.vault.iterdir()), [target])
        self.assertEqual(list((self.state / 'yakala').iterdir()), [])

    def test_failed_stream_open_closes_the_staging_descriptor(self):
        with patch.object(y.os, 'fdopen', side_effect=OSError) as opened, \
                patch.object(y.os, 'close', wraps=os.close) as close:
            self.assertRaises(OSError, y.write_card, self.vault / 'card.md', {}, 'Taslak')
        close.assert_any_call(opened.call_args.args[0])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_failure_during_copy_or_card_commit_keeps_only_the_original(self):
        source = self.file('a.txt', 'private')
        for files, error in (([source, self.root / 'missing'], ValueError), ([source], PermissionError)):
            with self.subTest(files=files), patch.object(y, 'write_card', side_effect=PermissionError):
                self.assertRaises(error, y.capture, self.vault, files=files, state=self.state, capture_id='c' * 32)
                self.assertEqual(source.read_text(), 'private')
                self.assertEqual(list(y.inbox(self.vault, self.state).rglob('a.txt')), [])

class ReaderProcessTest(unittest.TestCase):
    def test_private_readers_answer_without_a_vault(self):
        for flag, kind, error in (('_win-read', 'wgc', 'ValueError'), ('_mac-read', 'browser', 'ValueError')):
            with self.subTest(flag=flag):
                result = y._process_packet([sys.executable, y.__file__, flag, kind], {}, 10)
                self.assertEqual(result, {'error': error})

    def test_reader_failures_and_next_read(self):
        def read(script, timeout=5, cancel=None):
            return y._process_packet([sys.executable, '-c', script], {}, timeout, cancel)

        slow = 'import time; time.sleep(30)'
        cancel = threading.Event()
        timer = threading.Timer(0.2, cancel.set)
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual(read(slow, cancel=cancel)['error'], 'cancelled')
        self.assertEqual((read(slow, timeout=0.3)['error'], read("print('not a packet')")), ('timeout', {}))
        self.assertEqual(read('raise SystemExit(4)')['error'], 'reader-exit')
        reply = y._read_packet({'text': 'ok'})
        self.assertEqual(read(f'import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write({reply!r})'),
                         {'text': 'ok'})

    def test_packet_roundtrip_and_boundaries(self):
        value = dict(text='Türkçe 🧠 ' * 20000, sequence=100, png=b'PNG', dib=b'DIB')
        packet = y._read_packet(value)
        self.assertEqual(y._parse_read_packet(packet), value)
        self.assertLess(struct.unpack_from('<I', packet)[0], 1024)
        for raw in (b'', b'abcd', struct.pack('<I', 1000000), packet[:-1], packet + b'x'):
            self.assertEqual(y._parse_read_packet(raw), {})
        with patch.object(y, 'WIN_MESSAGE_LIMIT', 5):
            self.assertRaises(ValueError, y._read_packet, {'text': 'long'})
        with patch.object(y, 'WIN_TEXT_LIMIT', 10):
            self.assertRaises(ValueError, y._read_packet, value)
            self.assertEqual(y._parse_read_packet(packet), {})

class ImageBackendTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.context = {'schema': 2, 'hwnd': 42}
        self.valid = dict(png=png(2, 2), width=2, height=2)

    def test_row_padding_stays_out_of_the_picture(self):
        import ctypes as C
        pixels = C.create_string_buffer(b'abcdPAD!efghPAD!')
        self.assertEqual(y._mapped_rows(C.addressof(pixels), 8, 1, 2, 1, 2), b'abcdefgh')

    def test_window_image_never_falls_back_to_the_desktop(self):
        broken = dict(self.valid, png=b'broken')
        cases = [([self.valid], 'WGC'), ([{}, {}], None)]
        cases += [([bad, self.valid], 'PrintWindow') for bad in ({}, {'error': 'timeout'}, broken)]
        for responses, method in cases:
            with self.subTest(responses=responses), patch.object(y, '_win_foreground', return_value=42), \
                    patch.object(y, '_windows_read', side_effect=responses) as read:
                image = y.window_image(self.context)
                if image:
                    self.addCleanup(y._image_done, image)
                self.assertEqual(image and image['method'], method)
                self.assertEqual([c.args[0] for c in read.call_args_list], ['wgc', 'printwindow'][:len(responses)])

    def test_switch_after_frame_discards_it(self):
        with patch.object(y, '_win_foreground', side_effect=[42, 42, 0]), \
                patch.object(y, '_windows_read', return_value=self.valid), patch.object(y.tempfile, 'mkdtemp') as folder:
            self.assertIsNone(y.window_image(self.context))
        folder.assert_not_called()

    def test_duplicate_png_header_and_excess_pixels_are_rejected(self):
        first = png(2, 2)
        duplicate = first[:33] + first[8:33] + first[33:]
        self.assertIsNone(y.png_info(duplicate))
        with patch.object(y, 'IMAGE_PIXEL_LIMIT', 3):
            self.assertIsNone(y.png_info(first))
            dib = struct.pack('<IiiHHIIiiII', 40, 2, 2, 1, 32, 0, 16, 0, 0, 0, 0) + b'\0' * 16
            self.assertIsNone(y.dib_to_png(dib))

    def test_thumbnail_opens_only_a_validated_picture(self):
        photo = Mock(width=lambda: 2, height=lambda: 2)
        fake = types.SimpleNamespace(PhotoImage=Mock(return_value=photo), TclError=RuntimeError)
        path = self.file('image.png', png(2, 2))
        with patch.dict(sys.modules, tkinter=fake), patch.object(y, 'os', windows_os()):
            self.assertIs(y._image_thumb(None, dict(path=path, width=2, height=2)), photo)
            fake.PhotoImage.reset_mock()
            self.assertIsNone(y._image_thumb(None, dict(path=path, width=3, height=2)))
            header = struct.pack('>IIBBBBB', 100000, 100000, 8, 2, 0, 0, 0)
            path.write_bytes(y.PNG_MAGIC + y._png_chunk(b'IHDR', header) + png(2, 2)[33:])
            self.assertIsNone(y._image_thumb(None, dict(path=path, width=100000, height=100000)))
            fake.PhotoImage.assert_not_called()

class ProtocolClientTest(unittest.TestCase):
    def test_popup_announces_its_window_and_process(self):
        pipe = Mock()
        with patch.object(y, '_win_hwnd', return_value=123):
            y._WindowSession(Mock(), 'a' * 32, pipe).ready()
        message = pipe.send.call_args.args[0]
        self.assertTrue(y._protocol_valid(message, 'a' * 32, ('READY',)))
        self.assertEqual((message['hwnd'], message['pid']), (123, os.getpid()))

    def test_only_matching_focus_preserves_the_initial_context(self):
        def packet(kind, capture='b', **data):
            return y._protocol_message(kind, 'a' * 32, capture_id=capture * 32, source_hwnd=77, **data)

        context = {'schema': 2, 'hwnd': 42}
        activate = packet('ACTIVATE', context=context)
        activate['source_hwnd'] = 42
        focus = packet('FOCUS')
        for messages in ([dict(activate, schema=2)], [dict(activate, version='old')], [dict(activate, instance='z')],
                         [activate, packet('FOCUS', 'c')], [activate, activate], [packet('STOP')], [], [activate, focus]):
            with self.subTest(messages=messages):
                pipe = Mock(failed=threading.Event())
                pipe.receive.side_effect = messages + [None] * 20
                if not messages:
                    pipe.failed.set()
                session = y._WindowSession(Mock(), 'a' * 32, pipe)
                session.focus = Mock()
                session.poll()
                self.assertEqual(session.cancel.is_set(), messages != [activate, focus])
                if messages == [activate, focus]:
                    self.assertEqual((session.context, session.source), (context, 77))
                    session.focus.assert_called_once_with(77)
                    self.assertEqual(pipe.send.call_args.args[0]['type'], 'ACTIVE')

class BrokerPipeTest(unittest.TestCase):
    def test_unread_pipe_never_blocks_the_hotkey_caller(self):
        def command(*args):
            instance = args[args.index('--instance') + 1]
            msg = y._protocol_message('READY', instance, hwnd=111)
            code = "import json, os, time; print(json.dumps(dict(%r, pid=os.getpid())), flush=True); time.sleep(30)"
            return [sys.executable, '-c', code % msg]

        ready, granted = threading.Event(), threading.Event()
        with patch.object(y, '_clipboard_sequence', return_value=10):
            broker = y._WindowsPopupBroker(command, lambda pid: granted.set() or True, Mock(),
                                            validate_window=lambda *a: True, on_ready=ready.set)
        self.addCleanup(broker.close)
        self.assertTrue(ready.wait(10))
        context = dict(schema=2, hwnd=42, pencere='x' * 24000)
        before = time.monotonic()
        for _ in range(40):
            self.assertTrue(broker.press(context))
        self.assertLess(time.monotonic() - before, 0.6)
        self.assertTrue(granted.wait(5))
        before = time.monotonic()
        broker.close()
        self.assertLess(time.monotonic() - before, 4)
        self.assertFalse(broker.thread.is_alive())

# --- from v3_yakala_image_preview_test.py ---
PAGE = 'https://example.org/page'

class PreviewFitTest(unittest.TestCase):
    def test_fits_both_axes_and_enlarges_small_pictures(self):
        self.assertEqual(y._preview_fit(800, 400, 800, 100), 0.25)
        self.assertEqual(y._preview_fit(80, 40, 800, 100), 2)

class EscapeScopeTest(unittest.TestCase):
    def test_esc_in_a_preview_window_is_left_to_the_preview(self):
        self.assertIsNone(y._escape_scope(77, 42, 99, own={77}))
        self.assertEqual(y._escape_scope(50, 42, 99, own={77}), 'pass')
        self.assertEqual(y._escape_scope(42, 42, 99, own={77}), 'consume')

def png_bytes(width, height, rows=None):
    """A small valid opaque PNG, built without Tk; with other `rows` only its header declares width x height."""
    rows = b''.join(b'\x00' + b'\x23\x55\xaa' * width for _ in range(height)) if rows is None else rows
    return (y.PNG_MAGIC + y._png_chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            y._png_chunk(b'IDAT', zlib.compress(rows)) + y._png_chunk(b'IEND', b''))

def visible_desktop():
    """Whether this process's window station is one a user can see (WSF_VISIBLE)."""
    import ctypes
    from ctypes import wintypes

    class Flags(ctypes.Structure):
        _fields_ = [('inherit', wintypes.BOOL), ('reserved', wintypes.BOOL), ('flags', wintypes.DWORD)]

    user = ctypes.WinDLL('user32')
    user.GetProcessWindowStation.restype = wintypes.HANDLE
    user.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p]
    flags = Flags()
    read = user.GetUserObjectInformationW(user.GetProcessWindowStation(), 1, ctypes.byref(flags),
                                          ctypes.sizeof(flags), None)
    return not read or bool(flags.flags & 1)

class FakePhoto:
    calls = []

    def __init__(self, size=None, steps=(), **options):
        self.steps = steps  # how it was made from the decoded one
        if size is None:
            FakePhoto.calls.append(options)
            size = struct.unpack('>II', base64.b64decode(options['data'])[16:24])
        self.size = size

    def width(self):
        return self.size[0]

    def height(self):
        return self.size[1]

    def zoom(self, factor):
        return FakePhoto((self.size[0] * factor, self.size[1] * factor), (*self.steps, ('zoom', factor)))

    def subsample(self, factor):
        return FakePhoto((-(-self.size[0] // factor), -(-self.size[1] // factor)), (*self.steps, ('subsample', factor)))

class PreviewPhotoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.temp_root = self.dir / 'temp-root'  # the OS temp root a second user might write in
        self.temp_root.mkdir()

    def picture(self, data, width, height, name='shot.png'):
        path = self.dir / name
        path.write_bytes(data)
        return {'path': str(path), 'width': width, 'height': height}

    def preview(self, picture, scale, gdi=None):
        FakePhoto.calls = []
        with fake_tkinter(PhotoImage=FakePhoto, TclError=type('TclError', (Exception,), {})), \
                patch.object(y, 'os', seen(os, name='nt' if gdi else 'posix')), \
                patch.object(tempfile, 'tempdir', str(self.temp_root)), patch.object(y, '_win_resize_png', gdi):
            image = y._preview_photo(None, picture, scale)
        self.assertEqual([sorted(set(call) & {'file', 'data'}) for call in FakePhoto.calls],
                         [['data']] * len(FakePhoto.calls))  # never a file
        self.assertEqual(list(self.temp_root.iterdir()), [])  # and nothing staged in the temp root
        return image, [base64.b64decode(call['data']) for call in FakePhoto.calls]

    def test_narrow_image_respects_the_height_limit_without_gdi(self):
        image, _decoded = self.preview(self.picture(png_bytes(1, 2000), 1, 2000), 0.2)
        self.assertEqual((image.width(), image.height()), (1, 400))
        self.assertEqual(image.steps, (('subsample', 5),))  # an exact ratio needs no zoom first

    def test_the_decoder_gets_the_checked_bytes_not_the_path(self):
        data = png_bytes(4, 3)
        image, decoded = self.preview(self.picture(data + b'trailing', 4, 3), 1.0)
        self.assertEqual(decoded, [data])  # only the PNG itself, not what follows it
        self.assertEqual(image.steps, ())  # shown at its own size as it is

    def test_nothing_reaches_the_decoder_outside_the_capture_limits(self):
        cases = {
            'changed after capture': self.picture(png_bytes(5, 3), 4, 3, 'changed.png'),  # 15 pixels: under the limit
            'not a png': self.picture(b'GIF89a' + b'\x00' * 64, 4, 3, 'fake.png'),
            'broken crc': self.picture(png_bytes(4, 3)[:-1] + b'\x00', 4, 3, 'crc.png'),
            'missing': {'path': str(self.dir / 'yok.png'), 'width': 4, 'height': 3},
            'too many pixels': self.picture(png_bytes(20, 10), 20, 10, 'pixels.png'),  # 200 > the patched 100
        }
        for label, picture in cases.items():
            with self.subTest(label), patch.object(y, 'IMAGE_PIXEL_LIMIT', 100):
                self.assertEqual(self.preview(picture, 0.5), (None, []))

    def test_a_file_over_the_byte_limit_is_not_read_whole(self):
        picture = self.picture(png_bytes(4, 3) + b'\x00' * 64, 4, 3)
        reads = []
        real_open = open
        def spy(path, mode='r', *args, **kw):
            handle = real_open(path, mode, *args, **kw)
            original = handle.read
            handle.read = lambda n=-1: reads.append(n) or original(n)
            return handle
        with patch.object(y, 'IMAGE_LIMIT', 32), patch('builtins.open', spy):
            self.assertEqual(self.preview(picture, 1.0), (None, []))
        self.assertEqual(reads, [33])

    def test_tk_decodes_the_gdi_bytes_from_memory(self):
        checked, small = png_bytes(400, 300), png_bytes(200, 150)
        for result in (small, small + b'trailing'):
            gdi = Mock(return_value=result)
            image, decoded = self.preview(self.picture(checked, 400, 300), 0.5, gdi)
            gdi.assert_called_once_with(checked, 200, 150)
            self.assertEqual(decoded, [small])
            self.assertEqual((image.width(), image.height()), (200, 150))

    def test_gdi_output_that_is_no_png_of_the_target_size_falls_back_to_the_checked_bytes(self):
        checked = png_bytes(400, 300)
        for label, result in {'garbage': b'not a png', 'truncated': png_bytes(200, 150)[:-6], 'nothing': None,
                              'other size': png_bytes(201, 150),
                              'bomb: 400 M pixels in a few hundred bytes': png_bytes(20000, 20000, rows=b'\x00' * 64)}.items():
            with self.subTest(label):
                image, decoded = self.preview(self.picture(checked, 400, 300), 0.5, Mock(return_value=result))
                self.assertEqual(decoded, [checked])
                self.assertLessEqual(image.width(), 200)
                self.assertLessEqual(image.height(), 150)

@unittest.skipUnless(os.name == 'nt', 'the preview is wired on Windows only')
class ThumbnailClickTest(unittest.TestCase):
    def test_thumbnail_click_opens_the_preview_and_keeps_the_selection(self):
        shot = {'path': 'C:/tmp/shot.png', 'width': 1920, 'height': 1080, 'method': 'WGC'}
        sources = y.windows_sources({'url': PAGE}, '', False, shot=shot)
        picture = next(source for source in sources if source.get('image'))
        before = [source['on'] for source in sources]
        thumb = types.SimpleNamespace(width=lambda: 56, height=lambda: 32)
        with patch.object(y, '_image_thumb', return_value=thumb):
            root, canvas, entry = pano.draw_cards(sources)
        item = next(i for i, data in canvas.items.items() if data.get('image') is thumb)
        with patch.object(y, '_image_preview') as preview:
            self.assertEqual(canvas.clicks[item, '<Button-1>'](), 'break')
        preview.assert_called_once_with(root, picture['image'], entry)
        self.assertEqual([source['on'] for source in sources], before)
        name = next(i for i, data in canvas.items.items() if data.get('text') == picture['label'])
        canvas.clicks[name, '<Button-1>']()
        self.assertTrue(picture['on'])

class PreviewWindowTest(unittest.TestCase):
    def setUp(self):
        # The preview is wired on Windows only. Elsewhere these tests would put a real, topmost,
        # screen-sized window on the developer's desktop, so they need the same opt-in as the other
        # real-window tests.
        if os.name != 'nt' and os.environ.get('BEYIN_TEST_PENCERE') != '1':
            self.skipTest('opens a real window: set BEYIN_TEST_PENCERE=1 on a machine with a display')
        try:
            import tkinter as tk
            self.root = tk.Tk()
        except Exception as exc:
            self.skipTest('tkinter penceresi acilamadi: ' + type(exc).__name__)
        self.addCleanup(self.root.destroy)
        self.tk = tk
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'shot.png'
        image = tk.PhotoImage(master=self.root, width=320, height=180)
        image.put('#2355aa', to=(0, 0, 320, 180))
        image.write(str(self.path), format='png')

    def toplevels(self):
        return [w for w in self.root.winfo_children() if isinstance(w, self.tk.Toplevel)]

    def focus(self, entry):
        """Focus the draft, or skip where Windows gives no window the focus: a service or SSH
        session has no visible desktop."""
        entry.focus_set()
        self.root.update()
        if os.name != 'nt':
            return
        entry.focus_force()
        self.root.update()
        if self.root.focus_get() is not entry and not visible_desktop():
            self.skipTest('bu oturumun görünür masaüstü yok; Windows odak vermiyor')

    def test_close_returns_to_the_selected_draft(self):
        entry = self.tk.Entry(self.root)
        entry.pack()
        entry.insert(0, 'taslak not')
        for reason in ('Escape', 'WM_CLOSE'):
            entry.select_range(0, 6)
            self.focus(entry)
            picture = dict(path=str(self.path), width=320, height=180)
            self.assertIsNotNone(y._image_preview(self.root, picture, entry))
            self.root.update()
            dim, view = self.toplevels()
            if os.name == 'nt':
                self.assertEqual(len(self.root._preview_windows), 2)
            if reason == 'Escape':
                if self.root.focus_get() is not view:
                    view.focus_force()
                    self.root.update()
                view.event_generate('<Escape>')
            elif os.name == 'nt':
                import ctypes
                ctypes.windll.user32.PostMessageW(y._win_hwnd(view), 0x0010, 0, 0)
            else:
                view.tk.call(view.protocol('WM_DELETE_WINDOW'))
            for _ in range(5):
                self.root.update()
            self.assertEqual(self.toplevels(), [])
            self.assertFalse(getattr(self.root, '_preview_windows', set()))
            self.assertEqual(entry.get(), 'taslak not')
            self.assertEqual((entry.index('sel.first'), entry.index('sel.last')), (0, 6))
            self.assertIs(self.root.focus_lastfor(), entry)

    def test_image_done_drops_the_cached_preview_with_the_thumbnail(self):
        folder = Path(tempfile.mkdtemp())
        picture = {'path': str(self.path), 'width': 320, 'height': 180, 'folder': str(folder)}
        self.assertIsNotNone(y._preview_photo(self.root, picture, 1.0))
        y._image_done(picture)
        self.assertNotIn('preview', picture)
        self.assertFalse(folder.exists())

    def test_unreadable_image_opens_nothing(self):
        self.assertIsNone(y._image_preview(self.root, {'path': str(self.path) + '.yok', 'width': 1, 'height': 1}))
        self.assertEqual(self.toplevels(), [])

@unittest.skipUnless(os.name == 'nt', 'GDI+ yalniz Windows ta var')
class RealGdiInMemoryTest(unittest.TestCase):
    def test_gdi_returns_a_png_of_the_target_size(self):
        # Parallel test workers create their own beyin-* directories in the OS
        # temp root. Check only this call's workspace, regardless of filename.
        with tempfile.TemporaryDirectory() as scratch, patch.object(tempfile, 'tempdir', scratch), \
                patch.dict(os.environ, TMPDIR=scratch, TEMP=scratch, TMP=scratch):
            out = y._win_resize_png(png_bytes(640, 360), 198, 111)
            self.assertIsInstance(out, bytes)
            self.assertEqual(y.png_info(out)[:2], (198, 111))
            self.assertEqual(os.listdir(scratch), [])

    def test_gdi_returns_nothing_for_bytes_that_are_not_an_image(self):
        self.assertIsNone(y._win_resize_png(b'not an image at all', 10, 10))

if __name__ == '__main__':
    unittest.main()
