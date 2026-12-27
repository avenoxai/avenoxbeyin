"""The capture window: the sources it offers, the post under the pointer (X, Instagram), Escape and how it closes.

A post is named by its own permalink, never by a guess. Win32, UI Automation and Tk are call models; no desktop is used.
"""
import contextlib
import ctypes as C
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from v3_yakala_pano_test import Canvas, Entry, Label, Root, StringVar, yakala

POST = 'https://x.com/Avenoxai/status/2111140017993310368'
QUOTE = 'https://x.com/thsottiaux/status/2111244596131111253'


class WindowsSourceDecisionTest(unittest.TestCase):
    def test_fresh_sources_win_without_losing_alternatives(self):
        image = {'path': 'clipboard.png', 'on': False}
        shot = {'path': 'window.png', 'on': True}
        context = {'url': 'https://example.com/page'}
        for fresh in (True, False):  # the browser's link leads; the copied one stays an alternative
            sources = yakala.windows_sources(context, 'https://example.com/copied', fresh, shot=shot)
            self.assertEqual(yakala._source_arguments(sources)['url'], 'https://example.com/page')
            self.assertEqual(len(sources), 3)
        sources = yakala.windows_sources(context, '', True, image, shot)
        self.assertEqual(yakala._source_arguments(sources)['files'], [])
        self.assertEqual(yakala._source_arguments(sources)['url'], 'https://example.com/page')
        self.assertEqual(len(sources), 3)
        sources = yakala.windows_sources({}, 'https://example.com/copied', True, shot=shot)
        self.assertEqual(yakala._source_arguments(sources)['url'], 'https://example.com/copied')  # no browser link

    def test_path_parameters_keep_the_copied_link_selectable(self):
        page, clip = 'https://example.org/urun;id=41', 'https://example.org/urun;id=42'
        sources = yakala.windows_sources({'url': page}, clip, fresh=True)
        self.assertEqual({s['key']: (s['value'], s['on']) for s in sources},
                         {'s': (page, True), 'p': (clip, False)})

    def test_unsupported_browser_has_no_inferred_url(self):
        sources = yakala.windows_sources({'uygulama': 'opera'}, '', False)
        self.assertFalse(any(source['kind'] == 'url' for source in sources))

    def test_stale_clipboard_does_not_depend_on_a_successful_screenshot(self):
        for clip in ('private note', 'https://example.com/old'):
            for shot in (None, {'path': 'window.png', 'on': True}):
                sources = yakala.windows_sources({}, clip, False, shot=shot)
                chosen = yakala._source_arguments(sources)
                self.assertIsNone(chosen['text'])
                self.assertIsNone(chosen['url'])
                self.assertEqual(chosen['files'], [])  # a window picture waits for Alt+W, like the stale clipboard

    def test_url_selection_preserves_text_and_images(self):
        sources = yakala.windows_sources({'url': 'https://example.com/page'},
                                         'copied text', True, {'path': 'image.png', 'on': True})
        for key in ('m', 'g'):  # clipboard text and picture are offered off next to a link; switch them on
            yakala._source_toggle(sources, next(source for source in sources if source['key'] == key))
        chosen = yakala._source_arguments(sources)
        self.assertEqual(chosen['url'], 'https://example.com/page')
        self.assertEqual(chosen['text'], 'copied text')
        self.assertEqual(chosen['files'], ['image.png'])


class PostPermalinkTest(unittest.TestCase):
    def test_only_a_post_link_names_a_post(self):
        reel, photo = 'https://www.instagram.com/reel/Dd-T7Z5R_2R/', 'https://www.instagram.com/p/DechiHuBrrb/'
        for href, post in (
                (POST, POST), (POST + '/photo/1', POST), (POST + '/analytics', POST), (POST + '?s=20', POST),
                ('https://twitter.com/Avenoxai/status/2111140017993310368', POST),
                ('https://mobile.x.com/Avenoxai/status/2111140017993310368/video/1', POST),
                (photo, photo), ('https://www.instagram.com/someone/reel/Dd-T7Z5R_2R/?igsh=1', reel),
                ('https://instagram.com/reels/Dd-T7Z5R_2R/', reel),
                ('https://www.instagram.com/reel/AudioClip1/', 'https://www.instagram.com/reel/AudioClip1/'),
                ('https://x.com/home', None), ('https://x.com/Avenoxai', None),
                ('https://www.instagram.com/reels/', None),
                ('https://www.instagram.com/avenoxyz/', None), ('https://example.org/x.com/a/status/1', None),
                ('http://x.com/a/status/1', None), ('', None), (None, None),
                # A reel shows its sound as a link above the media, read before the post's own link.
                ('https://www.instagram.com/reels/audio/1234567890123456/', None),
                ('https://www.instagram.com/reels/audio/', None), ('https://www.instagram.com/reel/audio/42/', None)):
            with self.subTest(href=href):
                self.assertEqual(yakala._post_permalink(href), post)

    def test_only_x_and_instagram_pages_are_post_sites(self):
        for url in ('https://x.com/home', 'https://twitter.com/a', 'https://mobile.twitter.com/a/status/1',
                    'https://www.instagram.com/', 'https://instagram.com/p/abcde/', 'https://X.COM./home'):
            with self.subTest(url=url):
                self.assertTrue(yakala._post_site(url))
        for url in ('https://www.bbc.com/news/1', 'https://notx.com/', 'https://x.com.example.org/',
                    'https://example.org/x.com', 'https://[broken/', '', None):
            with self.subTest(url=url):
                self.assertFalse(yakala._post_site(url))

    def test_chromium_hidden_scheme_is_not_invented(self):
        # Only a renderer's explicit URL can complete a hidden scheme; this string alone cannot.
        self.assertIsNone(yakala.tab_url('github.com/avenoxai'))
        self.assertIsNone(yakala.tab_url('chrome://settings'))
        self.assertEqual(yakala.tab_url('https://github.com/avenoxai'), 'https://github.com/avenoxai')


class QuotedPostTest(unittest.TestCase):
    def test_quote_is_offered_unselected_on_its_own_key(self):
        sources = yakala.windows_sources(
            {'url_imlec': POST, 'url': 'https://x.com/home', 'url_alinti': QUOTE}, '', False)
        quote = next(source for source in sources if source['value'] == QUOTE)
        self.assertEqual((quote['label'], quote['key'], quote['on']), ('Alıntılanan gönderi', 'a', False))
        self.assertEqual([source['value'] for source in sources if source['on']], [POST])

    def test_hovered_link_reports_the_quote_only_when_asked(self):
        opera = {'value': 'https://x.com/home', 'hover_value': POST, 'hover_name': 'Avenox', 'hover_quote': QUOTE}
        for browser, reader, reading, link, extras in (
                ('chrome', '_windows_read', {'value': POST, 'name': 'Avenox', 'quote': QUOTE}, (POST, 'Avenox'),
                 {'quote': QUOTE}),
                # a quote without its post
                ('chrome', '_windows_read', {'value': None, 'quote': QUOTE}, (None, None), {}),
                ('opera', '_windows_opera_snapshot', opera, (POST, 'Avenox'), {'quote': QUOTE})):
            with self.subTest(reading=reading), patch.object(yakala, reader, return_value=reading):
                extra = {}
                self.assertEqual(yakala.windows_hovered_link(42, browser, extra=extra), link)
                self.assertEqual(extra, extras)
                self.assertEqual(yakala.windows_hovered_link(42, browser), link)


class UIAModel:
    """A page under the pointer: one article (the pointer is inside it) holding a tweet link,
    and no link under the pointer itself. Only in-memory objects; no UI Automation is touched."""

    POINT = [500, 400]

    def __init__(self):
        self.rects = {201: (0, 2000, 100, 20), 301: (0, 0, 1000, 1000)}  # link elsewhere, article here
        self.strings = {(202, 30045): 'https://x.com/someone/status/123', (202, 30005): '17 Eki',
                        (201, 30045): 'https://x.com/someone/status/123', (201, 30005): 'tweet',
                        (301, 30005): 'Haber metni'}
        self.arrays = {103: [201], 105: [301], 106: [202]}
        self.buffers, self.conditions = [], []
        self.user = Mock()
        self.user.WindowFromPoint.return_value = 42
        self.user.GetAncestor.return_value = 42
        self.ole = types.SimpleNamespace(CoInitializeEx=Mock(return_value=0), CoUninitialize=Mock(),
                                         CoCreateInstance=Mock(side_effect=lambda *a: setattr(a[-1]._obj, 'value', 100) or 0))
        self.auto = types.SimpleNamespace(VariantClear=Mock(return_value=0), SysAllocString=Mock(return_value=7),
                                          SafeArrayGetUBound=Mock(side_effect=self.bound),
                                          SafeArrayAccessData=Mock(side_effect=self.access),
                                          SafeArrayUnaccessData=Mock(return_value=0))

    def bound(self, array, dimension, upper):
        upper._obj.value = 3
        return 0

    def access(self, array, data):
        buffer = (C.c_double * 4)(*self.rects[array])
        self.buffers.append(buffer)
        data._obj.value = C.addressof(buffer)
        return 0

    def call(self, obj, slot, *args, **_):
        handle = obj.value
        if slot == 2:
            return 0
        if handle == 100 and slot == 6:  # ElementFromHandle
            args[-1]._obj.value = 101
        elif handle == 100 and slot == 23:  # CreatePropertyCondition: hyperlink 102, article 104
            self.conditions.append(args[0])
            args[-1]._obj.value = 102 if args[0] == 30003 else 104
        elif handle == 101 and slot == 6:  # FindAll on the page
            args[-1]._obj.value = 103 if args[1].value == 102 else 105
        elif handle == 301 and slot == 6:  # FindAll links inside the article
            args[-1]._obj.value = 106
        elif handle in self.arrays and slot == 3:
            args[0]._obj.value = len(self.arrays[handle])
        elif handle in self.arrays and slot == 4:
            args[1]._obj.value = self.arrays[handle][args[0]]
        elif slot == 10:  # GetCurrentPropertyValue
            variant = args[1]._obj
            if args[0] == 30001:
                if handle in self.rects:
                    variant.vt, variant.v1 = 0x2005, handle
            elif (handle, args[0]) in self.strings:
                buffer = C.create_unicode_buffer(self.strings[(handle, args[0])])
                self.buffers.append(buffer)
                variant.vt, variant.v1 = 8, C.addressof(buffer)
        else:
            raise AssertionError((handle, slot))
        return 0

    @contextlib.contextmanager
    def install(self):
        with patch.object(C, 'WinDLL', return_value=self.user, create=True), \
                patch.object(C, 'windll', types.SimpleNamespace(ole32=self.ole, oleaut32=self.auto), create=True), \
                patch.object(C, 'oledll', types.SimpleNamespace(ole32=self.ole), create=True), \
                patch.object(yakala, '_com_call', side_effect=self.call):
            yield self


class ArticleScopeTest(unittest.TestCase):
    """A news page is one big article; a tweet it cites must not replace the page as the source."""

    def test_article_fallback_runs_only_when_the_caller_names_a_post_site(self):
        model = UIAModel()
        with model.install():
            self.assertIsNone(yakala._uia_link_at_cursor(42, UIAModel.POINT))
        self.assertEqual(model.conditions, [30003])  # the article condition is never even built
        model = UIAModel()
        with model.install():
            self.assertEqual(yakala._uia_link_at_cursor(42, UIAModel.POINT, posts=True),
                             {'value': 'https://x.com/someone/status/123', 'name': 'Haber metni'})

    def test_enrich_asks_for_posts_only_on_an_x_or_instagram_page(self):
        context = {'hwnd': 42, 'uygulama': 'chrome', 'pencere': 'Haber - Google Chrome', 'imlec': [10, 20]}
        for page, posts in (('https://www.bbc.com/news/1', False), ('https://x.com/home', True), (None, False)):
            with self.subTest(page=page), patch.object(yakala, '_win_foreground', return_value=42), \
                    patch.object(yakala, '_win_title', return_value=context['pencere']), \
                    patch.object(yakala, 'windows_browser_url', return_value=page), \
                    patch.object(yakala, 'windows_hovered_link', return_value=(None, None)) as hover:
                yakala.windows_enrich(context)
            self.assertIs(hover.call_args.kwargs.get('posts'), posts)

    def test_hovered_link_request_carries_posts_only_when_set(self):
        with patch.object(yakala, '_windows_read', return_value={}) as read:
            yakala.windows_hovered_link(42, 'chrome', (5, -7))
            yakala.windows_hovered_link(42, 'chrome', (5, -7), posts=True)
        self.assertEqual([c.args[1] for c in read.call_args_list],
                         [{'hwnd': 42, 'at': [5, -7]}, {'hwnd': 42, 'at': [5, -7], 'posts': True}])

    def test_reader_passes_posts_and_rejects_a_non_boolean(self):
        def run(request):
            stdin = types.SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode('utf-8')))
            stdout = types.SimpleNamespace(buffer=io.BytesIO())
            with patch.object(yakala.sys, 'stdin', stdin), patch.object(yakala.sys, 'stdout', stdout), \
                    patch.object(yakala.os, 'name', 'nt'), \
                    patch.object(yakala, '_uia_link_at_cursor', return_value=None) as link:
                yakala._windows_reader_main('uia_link')
            return yakala._parse_read_packet(stdout.buffer.getvalue()), link
        for request, posts in (({'hwnd': 42}, False), ({'hwnd': 42, 'posts': True}, True)):
            with self.subTest(request=request):
                result, link = run(request)
                self.assertEqual(result, {})
                self.assertIs(link.call_args.kwargs['posts'], posts)
        for value in (1, 'true', None):
            with self.subTest(value=value):
                result, link = run({'hwnd': 42, 'posts': value})
                self.assertEqual(result.get('error'), 'ValueError')
                link.assert_not_called()

    def test_opera_takes_posts_from_its_own_verified_document(self):
        for page, posts in (('https://www.instagram.com/', True), ('https://www.youtube.com/', False)):
            document = {'value': page, 'name': 'Sayfa'}
            with self.subTest(page=page), patch.object(yakala, '_opera_renderer', return_value=(55, 100)), \
                    patch.object(yakala, '_msaa_document', return_value=dict(document)), \
                    patch.object(yakala, '_uia_link_at_cursor', return_value=None) as hover:
                self.assertEqual(yakala._opera_snapshot(42, [10, 20]), document)
            self.assertTrue(hover.call_args_list)
            self.assertTrue(all(c.kwargs.get('posts') is posts for c in hover.call_args_list))


class PostTitleTest(unittest.TestCase):
    def test_x_title_is_handle_and_text_after_the_time_link(self):
        for handle, article, when, title in (
                ('_mohansolo', 'Varun Mohan Verified account @_mohansolo 2 hours ago Lots of excitement   for Argon',
                 '2 hours ago', '@_mohansolo: Lots of excitement for Argon'),
                ('_mohansolo', 'Varun Mohan Onaylanmış hesap @_mohansolo 2 saat Metin', '2 saat', '@_mohansolo: Metin'),
                ('_mohansolo', 'Varun 2h', '2h', '@_mohansolo'),
                # The same text inside the handle or the display name is not the time.
                ('abc2h', 'Author @abc2h · 2h Actual post', '2h', '@abc2h: Actual post'),
                ('normal', '2h channel @normal · 2h Actual post', '2h', '@normal: Actual post'),
                ('normal', 'Channel 2h @normal · 2h Actual post', '2h', '@normal: Actual post'),
                ('normal', 'Channel 2h @normal 2h Actual post', '2h', '@normal: Actual post'),
                ('ABC2h', 'Author @abc2H · 2h Actual post', '2h', '@ABC2h: Actual post'),
                # The header omits the handle and the body mentions it after the real time.
                ('alice', 'Alice 2h Follow @alice', '2h', '@alice: Follow @alice'),
                ('alice', 'Alice 2h Follow @alice back in 2h please', '2h', '@alice: Follow @alice back in 2h please')):
            with self.subTest(article=article):
                self.assertEqual(yakala._post_title('https://x.com/' + handle + '/status/1', article, when), title)

    def test_missing_time_keeps_the_article_text(self):
        for handle, article, when in (('_mohansolo', 'Varun Mohan Onaylanmış hesap @_mohansolo 2 saat Metin', ''),
                                      ('abc2h', '2h display name @abc2h Without a time link', '2h')):
            self.assertEqual(yakala._post_title('https://x.com/' + handle + '/status/1', article, when), article)

    def test_instagram_keeps_text_and_titles_are_bounded(self):
        self.assertEqual(yakala._post_title('https://www.instagram.com/p/abcde/', 'Photo by VL STUDIO', 'x'),
                         'Photo by VL STUDIO')
        self.assertEqual(len(yakala._post_title('https://www.instagram.com/p/abcde/', 'a' * 500)), 200)


class EscapeReviewTest(unittest.TestCase):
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
            stop = yakala._win_escape_guard(root, 99, 42, dismiss)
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


class TraceOutput(io.BytesIO):
    def __init__(self, trace, active):
        super().__init__()
        self.trace, self.active = trace, active
        self.messages = []

    def write(self, data):
        message = json.loads(data)
        self.messages.append(message)
        self.trace.append((message['type'], False))
        written = super().write(data)
        if message['type'] == 'ACTIVE':
            self.active.set()
        return written


class WarmPopupTeardownTest(unittest.TestCase):
    def test_active_dismiss_unwinds_before_single_destroy_and_done(self):
        for action in ('canvas', 'wm', 'escape', 'save', 'prepare-cancel', 'early-wm',
                       'prepare-error', 'destroy-error'):
            with self.subTest(action=action), self.warm_window(action) as case:
                root, trace, output, capture, result = case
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
                self.assertEqual([message['type'] for message in output.messages], ['READY', 'ACTIVE', 'DONE'])
                self.assertEqual(output.messages[-1]['capture_id'], 'b' * 32)
                self.assertEqual(output.messages[-1]['status'], status)

    @contextlib.contextmanager
    def warm_window(self, action):
        trace, active, pipes = [], threading.Event(), []
        root = WarmRoot(action, trace, active)
        output = TraceOutput(trace, active)
        read_fd, write_fd = os.pipe()
        with tempfile.TemporaryDirectory() as temporary, os.fdopen(read_fd, 'rb') as incoming, \
                os.fdopen(write_fd, 'wb') as parent, contextlib.ExitStack() as patches:
            msg = yakala._protocol_message('ACTIVATE', 'a' * 32, capture_id='b' * 32,
                                           context={'schema': 2}, source_hwnd=0)
            parent.write((json.dumps(msg) + '\n').encode('ascii'))
            parent.flush()
            fake = types.ModuleType('tkinter')
            fake.Tk, fake.Canvas, fake.Entry, fake.TclError = lambda: root, Canvas, Entry, RuntimeError
            fake.Label, fake.StringVar = Label, StringVar
            fake.font = types.ModuleType('tkinter.font')
            fake.font.Font = lambda **kw: types.SimpleNamespace(measure=lambda text: len(text) * 6)
            patches.enter_context(patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}))
            windows = types.SimpleNamespace(**{**vars(os), 'name': 'nt',
                                               'environ': {k: v for k, v in os.environ.items()
                                                           if k != 'BEYIN_YAKALA_SNAPSHOT'}})
            streams = types.SimpleNamespace(**{**vars(sys), 'stdin': types.SimpleNamespace(buffer=incoming),
                                               'stdout': types.SimpleNamespace(buffer=output), 'platform': 'win32'})
            patches.enter_context(patch.object(yakala, 'os', windows))
            patches.enter_context(patch.object(yakala, 'sys', streams))
            # Keep real protocol and UI handlers; replace Windows calls and source acquisition only.
            for name in ('_win_dpi', '_win_managed_chrome', '_win_place', '_win_escape_guard'):
                patches.enter_context(patch.object(yakala, name))
            for name, value in dict(_win_hwnd=123, _win_monitor=None, _win_focus=True,
                                    agent_settings={'client': 'kapali'},
                                    _windows_prepare=(None if action == 'prepare-cancel' else
                                                      dict(context={}, clip='', image=None, shot=None,
                                                           sources=[], sequence=None)),
                                    _font=('Fake', 12)).items():
                patches.enter_context(patch.object(yakala, name, return_value=value))
            if action == 'prepare-error':
                yakala._windows_prepare.side_effect = RuntimeError('synthetic preparation failure')

            class Pipe(yakala._JsonPipe):
                def __init__(self, reader, writer):
                    super().__init__(reader, writer)
                    pipes.append(self)

            patches.enter_context(patch.object(yakala, '_JsonPipe', Pipe))
            capture = patches.enter_context(patch.object(yakala, 'capture', return_value={'status': 'yakalandi'}))
            try:
                try:
                    result = yakala._windows_warm_popup(Path(temporary), Path(temporary), 'a' * 32)
                except RuntimeError as exc:
                    result = exc
                yield root, trace, output, capture, result
            finally:
                # Keep stdin open through DONE, like the broker. Release the actual blocking reader
                # before the input file context closes (BufferedReader cannot close while it owns I/O).
                parent.close()
                for pipe in pipes:
                    pipe.read_thread.join(timeout=2)
                    pipe.write_thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
