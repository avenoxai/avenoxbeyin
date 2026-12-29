import contextlib
import ctypes
import os
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from v3_yakala_helpers import YakalaCase, yakala
from v3_yakala_pano_test import native_clipboard, read_windows_clipboard
from v3_yakala_window_helpers import window_model
import json
import threading
import time
import types
from v3_yakala_helpers import YakalaCase
from v3_yakala_pano_test import Canvas, Entry, Label, Root, StringVar, yakala
from v3_yakala_window_helpers import seen, window_model
from unittest.mock import patch
from v3_yakala_helpers import YakalaCase, yakala as y
import v3_yakala_pano_test as pano
from v3_yakala_window_helpers import seen
from v3_yakala_helpers import yakala as y
from pathlib import Path
import tempfile
from v3_yakala_helpers import yakala
from v3_yakala_pano_test import make_png, picture

# --- from v3_yakala_pano_gizli_test.py ---
SECRET = 'Pw-7fK2-GIZLI-hunter2-Q9'

TOKEN_URL = 'https://ornek.com/sifre-sifirla?token=URLTOKEN-GIZLI-55aa'

class LinuxDialogArgvTest(YakalaCase):
    def ask(self, context, answer=(1, ''), tool='kdialog'):
        with patch.dict(sys.modules, {'tkinter': None}), patch.object(yakala.sys, 'platform', 'linux'), \
                patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + n for n in names if n == tool), None)), \
                patch.object(yakala, '_try', return_value=answer) as dialog, \
                patch.object(yakala, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
            result = yakala.popup(self.vault, dict(context), self.state)
        self.assertEqual(dialog.call_count, 1)
        return result, dialog.call_args[0][0]

    def assert_hidden(self, command, *values):
        for value in values:
            self.assertNotIn(value, ' '.join(command))

    def test_dialog_summarizes_clipboard_without_exposing_it(self):
        files = [str(self.file(name, 'x')) for name in ('banka-sifreleri.txt', 'kimlik.pdf')]
        hostile = '--password\x00 <b>kalin</b> a_b C:\\new\\tab\n--geticon ' + 'x' * 300
        for context, label, hidden in (
                ({'metin': hostile}, f'{len(hostile)} karakter', ('--password', '<b>', '--geticon', '\x00', 'x' * 20)),
                ({'metin': SECRET}, f'{len(SECRET)} karakter', (SECRET, 'hunter2', 'GIZLI')),
                (dict(url=TOKEN_URL, metin='baska metin', uygulama='Firefox'), 'ornek.com',
                 (TOKEN_URL, 'URLTOKEN', 'sifre-sifirla', 'token=', 'baska metin')),
                ({'dosyalar': files}, '2 dosya', ('banka-sifreleri', 'kimlik'))):
            for tool in ('kdialog', 'zenity'):
                with self.subTest(tool=tool, label=label):
                    result, command = self.ask(context, tool=tool)
                    self.assert_hidden(command, *hidden)
                    self.assertIn(label, ' '.join(command))
                    self.assertEqual(result['status'], 'vazgecildi')
        self.assertEqual(yakala.cards(self.vault), [])

    def test_the_whole_text_is_still_what_gets_saved(self):
        text = '--password\x00 <b>kalin</b>\n--geticon ' + 'x' * 300
        result, command = self.ask({'metin': text}, answer=(0, 'tek satir neden\n'))
        self.assert_hidden(command, '--password', '--geticon')
        body = yakala.find_card(self.vault, result['id'])['body']
        self.assertIn('x' * 300, body)
        self.assertIn('tek satir neden', body)

    def test_dialog_cancels_and_accepts_explicit_input_only(self):
        for answer in ((1, ''), (5, ''), (None, '')):
            self.assertEqual(self.ask({'metin': SECRET}, answer)[0]['status'], 'vazgecildi')
        self.assertEqual(self.ask({}, (0, '\n'))[0]['status'], 'vazgecildi')
        with self.assertRaises(ValueError):
            self.ask({'metin': SECRET}, tool=None)
        self.assertFalse(yakala.cards(self.vault))
        saved, _ = self.ask({}, (0, 'yalnız yazılan not\n'))
        self.assertIn('yalnız yazılan not', yakala.find_card(self.vault, saved['id'])['body'])

def clipboard_root():
    return Mock(**{'clipboard_get.return_value': SECRET})

def linux_clipboard(clip, call=yakala.gather_context, wayland=True, missing=(), targets=None, code=0):
    commands = []

    def run(command, **options):
        commands.append(command)
        listing = '--list-types' in command or command[-1] == 'TARGETS'
        data = targets if listing and targets is not None else clip
        return subprocess.CompletedProcess(command, code, data if isinstance(data, bytes) else data.encode(), b'')

    def which(*names):
        return next(('/usr/bin/' + name for name in names if name not in missing), None)

    with patch.object(sys, 'platform', 'linux'), patch.dict(os.environ, WAYLAND_DISPLAY='wayland-0'), \
            patch.object(yakala, 'linux_browser_context', return_value={}), patch.object(yakala, '_which', which), \
            patch.object(subprocess, 'run', run):
        if not wayland:
            del os.environ['WAYLAND_DISPLAY']
        return call(), commands

class LinuxConcealedClipboardTest(unittest.TestCase):
    def test_marked_text_is_neither_read_nor_offered(self):
        targets = 'text/plain\nUTF8_STRING'
        for wayland in (True, False):
            for call, hidden, visible in ((yakala.gather_context, {}, {'metin': SECRET}),
                                          (lambda: yakala._clipboard(clipboard_root()), '', SECRET)):
                with self.subTest(wayland=wayland, reader=call):
                    result, commands = linux_clipboard(SECRET, call, wayland, targets=targets + '\nx-kde-passwordManagerHint')
                    self.assertEqual(result, hidden)
                    self.assertEqual(len(commands), 1)  # only the list of types
                    self.assertEqual(linux_clipboard(SECRET, call, wayland, targets=targets)[0], visible)

    def test_tk_targets_without_clipboard_helpers(self):
        marked = 'TARGETS MULTIPLE TIMESTAMP text/plain UTF8_STRING STRING x-kde-passwordManagerHint'
        with patch.object(sys, 'platform', 'linux'), patch.object(yakala, '_which', return_value=None):
            for listed in (marked, tuple(marked.split()), 'TARGETS text/plain', ('UTF8_STRING', 'STRING'),
                           '', ValueError('TARGETS not defined')):
                root = Mock()
                root.clipboard_get.side_effect = [listed, SECRET]
                hidden = listed in (marked, tuple(marked.split()))
                self.assertEqual(yakala._clipboard(root), '' if hidden else SECRET, listed)
                calls = root.clipboard_get.call_args_list
                self.assertEqual(calls[0].kwargs['type'], 'TARGETS')
                self.assertEqual(len(calls), 1 if hidden else 2)

class MacConcealedClipboardTest(unittest.TestCase):

    def test_window_reader_skips_concealed_and_transient_types(self):
        for marker in ('org.nspasteboard.ConcealedType', 'org.nspasteboard.TransientType'):
            with patch.object(yakala.sys, 'platform', 'darwin'), \
                    patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text', marker}):
                self.assertEqual(yakala._clipboard(clipboard_root()), '', marker)
        with patch.object(yakala.sys, 'platform', 'darwin'), \
                patch.object(yakala, '_mac_pasteboard_types', return_value={'public.utf8-plain-text'}):
            self.assertEqual(yakala._clipboard(clipboard_root()), SECRET)

    @unittest.skipUnless(sys.platform == 'darwin', 'AppKit pasteboard')
    def test_pasteboard_types_are_read_from_appkit(self):
        objc, send = yakala._objc()

        def string(value):
            return send(objc.objc_getClass(b'NSString'), b'stringWithUTF8String:', ctypes.c_void_p,
                        ctypes.c_char_p(value.encode('utf-8')))
        # A private, uniquely named pasteboard: the user's own clipboard is never touched.
        board = send(objc.objc_getClass(b'NSPasteboard'), b'pasteboardWithUniqueName')
        if not board:
            self.skipTest('pasteboard sunucusuna ulasilamiyor')
        try:
            send(board, b'clearContents', ctypes.c_long)
            for kind in ('public.utf8-plain-text', 'org.nspasteboard.ConcealedType'):
                send(board, b'setString:forType:', ctypes.c_bool, ctypes.c_void_p(string('x')), ctypes.c_void_p(string(kind)))
            types = yakala._mac_pasteboard_types(board)
        finally:
            send(board, b'releaseGlobally', None)
        self.assertIn('org.nspasteboard.ConcealedType', types)
        self.assertIn('public.utf8-plain-text', types)

class WindowsConcealedClipboardTest(YakalaCase):
    def test_reader_never_takes_text_next_to_a_do_not_capture_marker(self):
        text = (SECRET + '\0').encode('utf-16-le')
        for marker in ({0xC010: b'\0'}, {0xC011: b'\0'}, {0xC012: struct.pack('<I', 0)}):
            payload, fake, _ = read_windows_clipboard(self, {13: text, **marker})
            self.assertTrue(payload.get('gizli'), marker)
            self.assertEqual(payload.get('text'), '', marker)
            self.assertNotIn(13, fake.asked, marker)  # the secret never leaves the clipboard owner
            self.assertFalse(payload.get('image'))
        for allowed in ({}, {0xC012: struct.pack('<I', 1)}):
            payload, _, _ = read_windows_clipboard(self, {13: text, **allowed})
            self.assertFalse(payload.get('gizli'), allowed)
            self.assertEqual(payload.get('text'), SECRET, allowed)

    def test_window_offers_nothing_from_a_concealed_clipboard(self):
        for hidden in (True, False):
            with window_model({}, SECRET, dict(gizli=hidden), windows=True, fresh=True):
                prepared = yakala._collect_windows({'uygulama': 'notepad', 'schema': 2}, self.vault, self.state)
            if hidden:
                self.assertEqual((prepared['sources'], prepared['clip']), ([], ''))
            else:
                self.assertEqual([(s['value'], s['on']) for s in prepared['sources']], [(SECRET, True)])

    @unittest.skipUnless(os.name == 'nt' and (os.environ.get('CI') or os.environ.get('BEYIN_TEST_PANO')),
                         'replaces the real Windows clipboard: CI runners, or BEYIN_TEST_PANO=1')
    def test_hatirla_private_copy_is_concealed_for_yakala(self):
        import beyin_v3_hatirla as hatirla
        self.addCleanup(hatirla._windows_set_clipboard, '')
        hatirla._windows_set_clipboard(SECRET)
        payload = native_clipboard()
        self.assertTrue(payload.get('gizli'))
        self.assertEqual(payload.get('text'), '')

# --- from v3_yakala_teardown_test.py ---
class WarmRoot(Root):
    def __init__(self, action, trace, active):
        super().__init__([])
        self.action, self.trace, self.active = action, trace, active
        self.loops, self.dispatching, self.quitting = 0, False, False
        self.protocols = {}

    def protocol(self, event, handler):
        self.protocols[event] = handler

    def quit(self):
        self.quitting = True

    def deiconify(self):
        if self.action == 'early-wm':
            self.protocols['WM_DELETE_WINDOW']()

    def destroy(self):
        self.trace.append(('destroy', self.dispatching))
        super().destroy()
        if self.action == 'destroy-error':
            raise RuntimeError('synthetic Tk teardown failure')

    def mainloop(self):
        self.loops += 1
        self.quitting = False
        if self.loops == 1:
            deadline = time.monotonic() + 2
            while self.alive and not self.quitting and time.monotonic() < deadline:
                handler, args = self.timers.pop(0)
                handler(*args)
                time.sleep(0.001)  # let the actual IPC reader enqueue ACTIVATE
            if not self.quitting:
                raise AssertionError('ACTIVATE was not delivered')
            return
        if not self.active.wait(2):
            raise AssertionError('ACTIVE was not written')
        self.dispatching = True
        try:
            if self.action == 'canvas':
                item, = [ix for ix, row in self.canvas.items.items() if row.get('text') == '×']
                self.canvas.tag_bind(item, '<Button-1>')(None)
            elif self.action in ('wm', 'early-wm', 'destroy-error'):
                self.protocols['WM_DELETE_WINDOW']()
            elif self.action == 'escape':
                self.bound['<Escape>'](types.SimpleNamespace(state=0))
            elif self.action == 'save':
                self.entry.type('synthetic note')
                self.bound['<Return>'](None)
                for _ in range(40):
                    if self.quitting or not self.alive:
                        break
                    handler, args = self.timers.pop(0)
                    handler(*args)
            if not self.quitting and self.alive:
                raise AssertionError('popup event did not exit its Tk loop')
        finally:
            self.dispatching = False
        self.trace.append(('mainloop-return', False))

class WarmPopupTeardownTest(YakalaCase):
    def test_active_dismiss_unwinds_before_single_destroy_and_done(self):
        for action in ('canvas', 'wm', 'escape', 'save', 'prepare-cancel', 'early-wm',
                       'prepare-error', 'destroy-error'):
            with self.subTest(action=action):
                root, trace, messages, capture, result = self.warm_window(action)
                saved = action == 'save'
                status = 'yakalandi' if saved else 'vazgecildi'
                if action == 'prepare-error':
                    self.assertIsInstance(result, RuntimeError)
                    self.assertEqual(str(result), 'synthetic preparation failure')
                else:
                    self.assertEqual(result, {'status': status})
                self.assertEqual(capture.call_count, int(saved))
                ran_active = action not in ('prepare-cancel', 'early-wm', 'prepare-error')
                self.assertEqual(root.loops, 2 if ran_active else 1)
                lifecycle = [event for event in trace if event[0] not in ('READY', 'ACTIVE')]
                expected = [('mainloop-return', False)] if ran_active else []
                self.assertEqual(lifecycle, expected + [('destroy', False), ('DONE', False)])
                self.assertEqual([message['type'] for message in messages], ['READY', 'ACTIVE', 'DONE'])
                self.assertEqual(messages[-1]['capture_id'], 'b' * 32)
                self.assertEqual(messages[-1]['status'], status)

    def warm_window(self, action):
        trace, active, messages = [], threading.Event(), []
        root = WarmRoot(action, trace, active)
        read_fd, write_fd = os.pipe()

        def record(data):
            msg = json.loads(data)
            messages.append(msg)
            trace.append((msg['type'], False))
            if msg['type'] == 'ACTIVE':
                active.set()
            if msg['type'] == 'DONE':
                parent.close()  # release the reader at the end of the conversation
            return len(data)

        tk = dict(Tk=lambda: root, Canvas=Canvas, Entry=Entry, Label=Label, StringVar=StringVar)
        prepared = dict(context={}, clip='', image=None, shot=None, sources=[], sequence=None)
        prepare = Mock(return_value=None if action == 'prepare-cancel' else prepared)
        if action == 'prepare-error':
            prepare.side_effect = RuntimeError('synthetic preparation failure')
        capture = Mock(return_value={'status': 'yakalandi'})
        with os.fdopen(read_fd, 'rb') as incoming, os.fdopen(write_fd, 'wb') as parent, window_model(tk, windows=True), \
                patch.multiple(yakala, _win_hwnd=Mock(return_value=123), _win_monitor=Mock(return_value=None),
                               agent_settings=Mock(return_value={'client': 'kapali'}), _windows_prepare=prepare,
                               capture=capture, sys=seen(sys, stdin=types.SimpleNamespace(buffer=incoming),
                                                        stdout=types.SimpleNamespace(buffer=Mock(write=record)),
                                                        platform='win32')):
            msg = yakala._protocol_message('ACTIVATE', 'a' * 32, capture_id='b' * 32,
                                           context={'schema': 2}, source_hwnd=0)
            parent.write((json.dumps(msg) + '\n').encode('ascii'))
            parent.flush()
            try:
                result = yakala.warm_popup(self.vault, self.state, 'a' * 32)
            except RuntimeError as exc:
                result = exc
            return root, trace, messages, capture, result

# --- from v3_yakala_popup_v2_test.py ---
PAGE = 'https://example.org/page'

HOVER = 'https://example.org/link'

QUOTE = 'https://example.org/quote'

CLIP = 'https://example.org/copied'

class SourcePolicyTest(unittest.TestCase):
    def test_all_urls_are_independent_and_priority_survives_input_order(self):
        sources = y.windows_sources(dict(url=PAGE, url_imlec=HOVER, url_alinti=QUOTE), CLIP, True)
        for key in ('p', 'a', 's'):
            y._source_toggle(sources, next(s for s in sources if s['key'] == key))
        sources.reverse()
        for expected, extras, key in ((HOVER, [PAGE, QUOTE, CLIP], 'i'),
                                      (PAGE, [QUOTE, CLIP], 's'), (QUOTE, [CLIP], 'a'), (CLIP, [], 'p')):
            arguments = y._source_arguments(sources)
            self.assertEqual((arguments['url'], arguments['extra_urls']), (expected, extras))
            y._source_toggle(sources, next(s for s in sources if s['key'] == key))
        self.assertIsNone(y._source_arguments(sources)['url'])

    def test_aliases_collapse_without_changing_default(self):
        for url, alias in ((PAGE, 'http://www.example.org/page/#section'),
                           ('https://youtu.be/abc', 'https://youtube.com/watch?v=abc')):
            for field in ('url', 'url_imlec'):
                source, = y.windows_sources({field: url, 'url_alinti': alias}, alias, True)
                self.assertTrue(source['clipboard'] and source['on'])

    def test_files_do_not_select_the_window_or_create_multidigit_shortcuts(self):
        files = [f'{i}.txt' for i in range(20)]
        sources = y.windows_sources(dict(url=PAGE, dosyalar=files), '', False, shot=dict(path='window.png', width=2, height=2))
        self.assertEqual(y._source_arguments(sources)['files'], files)
        self.assertEqual([s['key'] for s in sources if (s['key'] or '').isdigit()], list('123456789'))

    def test_turkish_i_and_altgr(self):
        for key in ('ı', 'İ', 'Iabovedot', 'idotless'):
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=key, keycode=0)), 'i')
        with patch.object(y, 'os', seen(os, name='nt')):
            event = types.SimpleNamespace(keysym='a', keycode=65, state=0x20004)
            self.assertEqual(y._source_shortcut(event), '')

    def test_tiles_bind_the_note_field_and_the_whole_surface(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        with patch.object(y, 'os', seen(os, name='nt')):
            self.assertEqual(y._check_glyph_font({'Segoe MDL2 Assets'}), 'Segoe MDL2 Assets')
            _, canvas, entry = pano.draw_cards(sources, ('Segoe Fluent Icons',))
        event = types.SimpleNamespace(keysym='a', keycode=0, state=0)
        self.assertEqual(entry.handlers['<Alt-KeyPress>'](event), 'break')
        self.assertTrue(all(s['on'] for s in sources))
        background = next(i for i, item in canvas.items.items() if item.get('fill') == y.PALETTE['selected'])
        canvas.clicks[background, '<Button-1>']()
        self.assertEqual([s['on'] for s in sources], [False, True])
        boxes = [item['text'] for item in canvas.items.values() if item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED)
                 and item.get('state') != 'hidden']
        self.assertCountEqual(boxes, [y.CHECK_BOX, y.CHECK_BOX_CHECKED])

    def test_browser_selection_is_explicit_and_has_no_hidden_default(self):
        context = dict(url=PAGE, url_imlec=HOVER, baslik='Page', baslik_imlec='Link')
        picture = dict(path='/tmp/copied.png', width=2, height=2)
        choices = y._browser_source_choices(context, 'copied text', picture, fresh=True)
        self.assertEqual(y._source_arguments(choices), dict(url=HOVER, title='Link', text=None, files=[], extra_urls=[]))
        y._source_toggle(choices, choices[0])
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text=None, files=[], extra_urls=[]))
        for key in ('m', 'g'):
            y._source_toggle(choices, next(c for c in choices if c['key'] == key))
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text='copied text',
                                                           files=[picture['path']], extra_urls=[]))
        choices = y._browser_source_choices(dict(context, url_alinti=QUOTE), CLIP)
        self.assertEqual([c['value'] for c in choices if not c['on']], [PAGE, QUOTE, CLIP])
        self.assertIsNone(y._browser_source_choices(dict(context, url_imlec=PAGE)))
        choices = y._browser_source_choices(context, 'old text')
        self.assertFalse(any(c['kind'] == 'text' for c in choices))
        self.assertIsNone(y._browser_source_choices(dict(context, dosyalar=['/tmp/file.txt']), CLIP))

    def test_missing_scheme_private_and_unsafe_urls_never_become_choices(self):
        for value in ('example.org/path', 'http://127.0.0.1/', 'javascript:alert(1)',
                      'https://user:pass@example.org/', 'https://example.org/\nlink', None, 5):
            for field in ('url', 'url_imlec'):
                with self.subTest(value=value, field=field):
                    context = dict(url=PAGE, url_imlec=HOVER)
                    context[field] = value
                    self.assertIsNone(y._browser_source_choices(context))

class CardCompatibilityTest(YakalaCase):
    def recall(self, query):
        import beyin_v3_sync as sync
        engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        return engine.store.retrieve(query)['records'], engine.store.retrieve(query, audience='private')['records']

    def test_url_attachments_keep_the_title_type_and_privacy_on_both_platforms(self):
        source = self.file('private.txt', 'private attachment')
        for platform in ('nt', 'posix'):
            url = PAGE + '/' + platform
            with patch.object(y, 'os', seen(os, name=platform)), \
                    patch.object(y, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
                saved = y.capture(self.vault, url=url, files=[source])
                y.capture(self.vault, url=url, files=[source])
            card = y.find_card(self.vault, saved['id'])
            self.assertEqual((card['meta']['baslik'], card['meta']['kaynak_turu']), (url, 'makale'))
            self.assertEqual(card['meta']['visibility'], 'private')
            self.assertEqual(card['body'].count('[['), 2)
            self.assertEqual((card['path'].parent / 'dosyalar/private.txt').read_bytes(), source.read_bytes())
        saved = y.capture(self.vault, url=PAGE)
        y.capture(self.vault, url=PAGE, files=[source])
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'private')

    def test_extra_links_survive_recapture_processing_and_finish(self):
        import beyin_v3_triage as triage
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE, PAGE, QUOTE])
        key = saved['id']
        self.assertEqual(y.capture(self.vault, url=PAGE, extra_urls=[CLIP, QUOTE])['id'], key)
        y.capture(self.vault, url=PAGE, why='only note')
        card = y.find_card(self.vault, key)
        self.assertIn('## Ek bağlantılar\n\n- ' + QUOTE + '\n- ' + CLIP, card['body'])
        for part in ('## Ek bağlantılar', QUOTE, CLIP):
            self.assertEqual(card['body'].count(part), 1)
        self.assertEqual((y.pending(self.vault), y.listing(self.vault)['kartlar'][0]['url']), (1, PAGE))
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 1)
        with patch.object(y, 'extract', return_value=('captured text', 'test', None)):
            result, _ = self.isle(key)
        self.assertEqual((result['url'], result['ek_urller']), (PAGE, [QUOTE, CLIP]))
        y.finish(self.vault, key, summary='ok')
        self.assertEqual(y.find_card(self.vault, key)['meta']['ek_urller'], [QUOTE, CLIP])
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 0)

    def test_extra_url_security_checks_happen_before_any_card_or_file_is_written(self):
        # A local address is kept as a never-fetched reference (#486); these are refused outright.
        for unsafe in ('http://0x7f.1/private', 'file:///secret', 'https://user:pass@example.org/', '-option'):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                y.capture(self.vault, url=PAGE, extra_urls=[unsafe])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_secondary_mail_url_keeps_the_whole_card_private(self):
        import beyin_v3_triage as triage
        mailbox = 'https://mail.google.com/mail/u/0/#inbox/synthetic-thread'
        sources = y.windows_sources({'url_imlec': PAGE, 'url': mailbox}, '', False)
        y._source_toggle(sources, next(source for source in sources if source['key'] == 's'))
        saved = y.capture(self.vault, why='Synthetic secondary mail privacy canary',
                          **y._source_arguments(sources))
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['url'], PAGE)
        self.assertEqual(card['meta']['kaynak_turu'], 'makale')
        self.assertEqual(card['meta']['ek_urller'], [mailbox])
        self.assertEqual(card['meta']['visibility'], 'private')
        front = triage._front_values(card['path'].read_text(encoding='utf-8'), ('visibility',))
        self.assertEqual(front['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))
        ordinary, private = self.recall('secondary mail privacy canary')
        self.assertEqual((ordinary, len(private)), ([], 1))

    def test_mail_at_other_providers_is_private_and_never_fetched(self):
        addresses = ('https://outlook.office365.com/mail/inbox/id/A', 'https://outlook.cloud.microsoft/mail/inbox/id/A',
                     'https://mail.yahoo.com/d/folders/1/messages/2', 'https://mail.yandex.com.tr/?uid=1#message/3',
                     'https://www.icloud.com/mail/', 'https://www.icloud.com/mail', 'https://mail.yandex.ru/#inbox')
        for address in addresses:
            with self.subTest(address=address):
                saved = y.capture(self.vault, url=address, title='Sentetik biyopsi konusu')
                card = y.find_card(self.vault, saved['id'])
                self.assertEqual((card['meta']['kaynak_turu'], card['meta']['visibility']), ('mail', 'private'))
                with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
                    text, method, note = y.extract(self.vault, card, {})
                self.assertEqual((text, method), (None, None))
                self.assertIn('Mail', note)
        ordinary, private = self.recall('sentetik biyopsi konusu')
        self.assertEqual(ordinary, [])
        self.assertTrue(private)

    def test_a_trailing_dot_in_the_host_does_not_make_mail_an_ordinary_page(self):
        for host in ('mail.google.com.', 'OUTLOOK.office365.com.', 'mail.yandex.com.tr.'):
            self.assertEqual(y.kind_of('https://' + host + '/mail/#inbox/A'), 'mail', host)
        self.assertEqual(y.kind_of('https://mail.google.com.example.org/'), 'makale')

    def test_a_mail_card_from_an_older_release_turns_private_when_captured_again(self):
        address = 'https://outlook.office365.com/mail/inbox/id/A'
        with patch.object(y, 'kind_of', return_value='makale'):  # an older release did not know the host
            saved = y.capture(self.vault, url=address)
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'internal')
        with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
            text, _, note = y.extract(self.vault, y.find_card(self.vault, saved['id']), {})
        self.assertIsNone(text)
        self.assertIn('Mail', note)
        self.assertEqual(y.capture(self.vault, url=address, why='Yine')['id'], saved['id'])
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'private')

    def test_adding_a_mail_url_to_an_existing_card_upgrades_privacy(self):
        import beyin_v3_triage as triage
        saved = y.capture(self.vault, url=PAGE)
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'internal')
        mailbox = 'https://outlook.office.com/mail/inbox/id/synthetic-thread'
        again = y.capture(self.vault, url=PAGE, extra_urls=[mailbox])
        self.assertEqual(again['id'], saved['id'])
        # Later recaptures must never downgrade the existing private card.
        y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        with patch.object(y, 'tools', return_value={}), \
                patch.object(y, 'extract', return_value=('Synthetic public page', 'test', None)):
            y.process(self.vault, [saved['id']])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['ek_urller'], [mailbox, QUOTE])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))

# --- from v3_yakala_smooth_shapes_test.py ---
BG, FILL, LINE = '#262624', '#2e2d2b', '#d97757'

class SmoothRoundRectTest(unittest.TestCase):
    def test_symmetric_antialiased_corners(self):
        for w, h, r in ((544, 56, 14), (91, 37, 10), (20, 10, 8), (7, 5, 3), (120, 300, 12)):
            with self.subTest(size=(w, h)):
                rows = y._aa_round_rect_rows(w, h, r, FILL, LINE, 1.5, BG)
                self.assertEqual([len(row) for row in rows], [w] * h)
                self.assertEqual(rows, rows[::-1])
                self.assertTrue(all(row == row[::-1] for row in rows))
                if r * 2 <= min(w, h):
                    self.assertEqual((rows[0][0], rows[0][w//2], rows[h//2][w//2]), (BG, LINE, FILL))
                    self.assertTrue(any(c not in (BG, LINE, FILL) for c in rows[1][:r]))

# --- from v3_yakala_linux_image_test.py ---
@unittest.skipUnless(sys.platform.startswith('linux'), 'Wayland subprocess fixtures require Linux')
class WaylandImageTest(unittest.TestCase):
    def reader(self, folder, body):
        """A wl-paste stand-in that runs `body`."""
        executable = Path(folder) / 'fake-wl-paste'
        executable.write_text('#!' + sys.executable + '\nimport sys, time\n' + body)
        executable.chmod(0o700)
        return str(executable)

    def picture_reader(self, folder, data, code=0):
        return self.reader(folder, 'assert sys.argv[1:] == ["--no-newline", "--type", "image/png"]\n'
                                   'sys.stdout.buffer.write(' + repr(data) + ')\nsys.exit(' + str(code) + ')\n')

    def read(self, executable, wayland=True, **options):
        with patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'} if wayland else {}, clear=True), \
                patch.object(yakala, '_which', return_value=executable):
            return yakala._linux_image_payload(**options)

    def test_image_only_is_offered_and_temp_copy_is_cleaned(self):
        png = make_png(picture(3, 2))
        with tempfile.TemporaryDirectory(prefix='yakala-fake-') as folder:
            with patch.object(yakala.sys, 'platform', 'linux'), \
                    patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'}), \
                    patch.object(yakala, '_which', return_value=self.picture_reader(folder, png)):
                image = yakala.clipboard_image('', {})
        self.assertIsNotNone(image)
        try:
            self.assertEqual((image['width'], image['height']), (3, 2))
            self.assertEqual(Path(image['path']).read_bytes(), png)
        finally:
            yakala._image_done(image)
        self.assertFalse(Path(image['path']).exists())

    def test_wayland_reader_rejects_bad_png_and_oversize_and_missing_helper(self):
        png = make_png(picture(2, 2))

        with tempfile.TemporaryDirectory(prefix='yakala-fake-') as folder:
            good = self.picture_reader(folder, png)
            self.assertEqual(self.read(good, limit=len(png))['png'], png)
            self.assertIsNone(self.read(good, wayland=False))
            self.assertIsNone(self.read(None))
            for data, code, options in ((png, 1, {}), (png[:-4], 0, {}), (png + b'x', 0, {'limit': len(png)})):
                with self.subTest(size=len(data), code=code):
                    self.assertIsNone(self.read(self.picture_reader(folder, data, code), **options))

    def test_oversized_stream_is_stopped_before_producer_finishes(self):
        with tempfile.TemporaryDirectory(prefix='yakala-overflow-') as folder:
            marker = Path(folder) / 'finished'
            producer = self.reader(folder, 'sys.stdout.buffer.write(b"x" * (8 * 1024 * 1024))\n'
                                           'open(' + repr(str(marker)) + ', "w").close()\n')
            self.assertIsNone(self.read(producer, limit=128))
            self.assertFalse(marker.exists(), 'oversized clipboard producer was allowed to finish')

    def test_stalled_producer_is_killed_on_timeout(self):
        with tempfile.TemporaryDirectory(prefix='yakala-stall-') as folder:
            started = time.monotonic()
            with patch.object(yakala, 'CLIP_TIMEOUT', 0.1):
                self.assertIsNone(self.read(self.reader(folder, 'time.sleep(10)\n')))
            self.assertLess(time.monotonic() - started, 9)

if __name__ == '__main__':
    unittest.main()
