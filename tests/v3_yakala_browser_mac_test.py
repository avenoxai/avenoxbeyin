import copy
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from v3_yakala_window_helpers import dialog_prompt, read_packet, y

FRONT = {'bundle': 'org.mozilla.firefox', 'uygulama': 'Firefox', 'pid': 41,
         'mac_window': 77, 'mac_bounds': [0, 0, 800, 600], 'imlec': [40, 125]}
PAGE = 'https://example.com/page?x=1#part'
LINK = 'https://example.com/link'

class FakeAX:
    def __init__(self):
        self.trusted, self.app, self.closed, self.hit_value = True, 'app', False, 'text'
        self.graph = {
            'app': {'AXFocusedWindow': 'window'},
            'window': {'AXRole': 'AXWindow', 'children': ['toolbar', 'web'], 'bounds': [0, 0, 800, 600], 'pid': 41},
            'toolbar': {'AXRole': 'AXTextField', 'AXValue': 'https://draft.example/', 'children': []},
            'web': {'AXRole': 'AXWebArea', 'AXURL': PAGE, 'AXTitle': 'Page', 'AXParent': 'window',
                    'children': ['link', 'frame'], 'bounds': [0, 100, 800, 500], 'AXLoaded': True},
            'link': {'AXRole': 'AXLink', 'AXURL': LINK, 'AXTitle': 'Read link', 'AXParent': 'web',
                     'children': ['text'], 'bounds': [20, 120, 160, 30]},
            'text': {'AXRole': 'AXStaticText', 'AXParent': 'link'},
            'frame': {'AXRole': 'AXWebArea', 'AXURL': 'https://example.net/frame', 'AXParent': 'web',
                      'bounds': [200, 100, 300, 200]},
        }
        self.sequences = {}

    def value(self, element, name, default=None):
        sequence = self.sequences.get((element, name))
        if sequence:
            return sequence.pop(0) if len(sequence) > 1 else sequence[0]
        return self.graph.get(element, {}).get(name, default)

    text = flag = number = element = value

    def children(self, element):
        return self.value(element, 'children', [])

    def bounds(self, element):
        return self.value(element, 'bounds')

    def pid(self, element):
        return self.value(element, 'pid')

    def equal(self, first, second):
        return bool(first and second and first == second)

    def hit(self, at):
        return self.hit_value

    def has_sheets(self, window):
        return self.value(window, 'sheets', False)

    def close(self):
        self.closed = True

class MacAXProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.ax = FakeAX()
        self.front = copy.deepcopy(FRONT)

    def snapshot(self, fronts=None):
        with patch.object(y, '_MacAX', return_value=self.ax), \
                patch.object(y, 'mac_frontmost', side_effect=fronts, return_value=self.front):
            result = y._mac_ax_snapshot(self.front)
        self.assertTrue(self.ax.closed)
        return result

    def assert_ambiguous(self):
        self.assertEqual(self.snapshot(), {'status': 'ambiguous'})

    def assert_page_only(self, fronts=None):
        result = self.snapshot(fronts)
        self.assertEqual(result['url'], PAGE)
        self.assertNotIn('url_imlec', result)

    def on_second_hit(self, element, changes):
        def hit(_at):
            hits.append(1)
            if len(hits) == 2:
                self.ax.graph[element].update(changes)
            return 'text'
        hits, self.ax.hit = [], hit

    def test_visible_document_and_nested_hover_ignore_toolbar_draft(self):
        for bundle in y.MAC_AX_BROWSERS:
            with self.subTest(bundle=bundle):
                self.front['bundle'] = bundle
                result = self.snapshot()
                self.assertEqual((result['url'], result['url_imlec'], result['url_yontem']), (PAGE, LINK, 'mac-ax'))
        self.ax.graph['link']['AXParent'] = 'frame'
        self.assertEqual(self.snapshot()['url_imlec'], LINK)

    def test_split_view_even_equal_or_missing_urls_is_ambiguous(self):
        for other_url in (PAGE, '', 'about:blank', None, 'https://elsewhere.example/'):
            with self.subTest(other_url=other_url):
                self.ax.graph['web2'] = dict(self.ax.graph['web'], AXURL=other_url)
                self.ax.graph['window']['children'] = ['toolbar', 'web', 'web2']
                self.assert_ambiguous()

    def test_document_or_window_in_doubt_yields_nothing(self):
        cases = [('web', {'AXURL': url}) for url in ('', 'about:blank', 'https://example.com/\n', 'https://u:p@example.com/')]
        cases += [('web', {'AXLoadingProgress': progress})
                  for progress in (0, 0.5, -1, 1.01, float('nan'), float('inf'), float('-inf'), True, '1')]
        cases += [('web', {'AXLoaded': False, 'AXLoadingProgress': progress}) for progress in (None, 1, 1.0)]
        cases += [('web', {'AXRole': role}) for role in (None, '', 'AXUnknown')]  # its frame is not promoted
        cases += [('web', {'bounds': None}), ('toolbar', {'children': ['toolbar']})]
        cases += [('window', change) for change in ({'pid': 88}, {'AXMinimized': True}, {'sheets': True},
                                                    {'bounds': [10, 0, 800, 600]}, {'AXRole': 'AXDialog'})]
        for element, change in cases:
            with self.subTest(element=element, change=change):
                self.ax = FakeAX()
                self.ax.graph[element].update(change)
                self.assert_ambiguous()
        self.ax = FakeAX()
        with patch.object(y, 'MAC_AX_NODES', 1):
            self.assert_ambiguous()

    def test_change_between_the_two_reads_rejects_page_and_hover(self):
        cases = [('web', 'AXLoadingProgress', values) for values in ([1.0, 0.5], [1.0, 0.0], [1.0, None], [None, 1.0])]
        cases += [('web', 'AXURL', [PAGE, 'https://example.com/new']), ('window', 'children', [['web'], ['web2']]),
                  ('app', 'AXFocusedWindow', ['window', 'other-window'])]
        for element, name, values in cases:
            with self.subTest(element=element, name=name, values=values):
                self.ax = FakeAX()
                self.ax.graph['web2'] = dict(self.ax.graph['web'])
                self.ax.sequences[(element, name)] = values
                self.assert_ambiguous()

    def test_foreground_pid_window_or_window_bounds_change(self):
        for key, value in (('pid', 42), ('mac_window', 78), ('mac_bounds', [10, 0, 800, 600]),
                           ('bundle', 'com.apple.finder')):
            changed = dict(self.front, **{key: value})
            self.assertEqual(self.snapshot([self.front, changed]), {'status': 'ambiguous'})

    def test_hover_needs_a_hit_in_the_stable_document(self):
        self.assert_page_only([self.front, dict(self.front, imlec=[41, 125])])
        for hit in ('toolbar', 'frame', 'window', None):
            self.ax.hit_value = hit
            self.assert_page_only()
        for change in ({'AXURL': '/relative'}, {'bounds': [500, 500, 20, 20]}, {'AXParent': 'toolbar'},
                       {'AXHidden': True}, {'AXParent': 'link'}, {'AXRole': 'AXButton'}):
            self.ax = FakeAX()
            self.ax.graph['link'].update(change)
            self.assert_page_only()

    def test_page_or_window_change_during_second_hit_is_rejected(self):
        for element, changes in (('web', {'AXURL': 'https://example.com/navigated'}), ('window', {'sheets': True}),
                                 ('window', {'AXMinimized': True}), ('window', {'bounds': [20, 0, 800, 600]}),
                                 ('window', {'pid': 42}), ('window', {'AXRole': 'AXDialog'})):
            with self.subTest(changes=changes):
                self.ax = FakeAX()
                self.on_second_hit(element, changes)
                self.assert_ambiguous()

    def test_no_permission_returns_unavailable_without_querying_tree(self):
        self.ax.trusted = False
        self.ax.element = Mock(side_effect=AssertionError('AX read without permission'))
        self.assertEqual(self.snapshot(), {'status': 'unavailable'})

class MacScriptAndDeadlineTest(unittest.TestCase):
    def setUp(self):
        self.front = dict(FRONT, bundle='com.apple.Safari')
        self.output = '0,0,800,600\n' + PAGE + '\n' + PAGE + '\nA title\n'

    def context(self, packet=None, fronts=None, script=None):
        with patch.object(y, 'mac_frontmost', side_effect=fronts, return_value=self.front), \
                patch.object(y, '_process_packet', return_value=packet or {'status': 'unavailable'}) as child, \
                patch.object(y, '_osascript', return_value=self.output if script is None else script) as runner:
            result = y.mac_context(self.front)
        return result, child, runner

    def test_native_permission_timeout_and_ambiguity(self):
        result, child, runner = self.context({'status': 'ok', 'url': PAGE, 'url_imlec': LINK, 'baslik': 'Page'})
        self.assertEqual(result['url_imlec'], LINK)
        command, request, timeout = child.call_args.args
        self.assertEqual((command[-2:], request['front']['pid']), (['_mac-read', 'browser'], 41))
        self.assertLessEqual(timeout, y.MAC_AX_TIMEOUT)
        runner.assert_not_called()
        for packet in (None, {'error': 'timeout'}):
            result, _, runner = self.context(packet)
            self.assertEqual((result['url'], result['url_yontem']), (PAGE, 'mac-applescript'))
            self.assertTrue(runner.call_args.kwargs['exact'])
            self.assertLessEqual(runner.call_args.kwargs['timeout'], y.MAC_BROWSER_TIMEOUT)

    def test_ambiguity_and_unsupported_browsers_block_automation(self):
        for bundle in ('com.apple.Safari', 'unknown.browser', 'company.thebrowser.Browser', 'org.mozilla.firefox', 'app.zen-browser.zen'):
            self.front['bundle'] = bundle
            result, _, runner = self.context({'status': 'ambiguous'} if bundle == 'com.apple.Safari' else None)
            self.assertNotIn('url', result)
            runner.assert_not_called()

    def test_missing_identity_does_not_start_readers(self):
        for key in ('pid', 'mac_window'):
            original = self.front.pop(key)
            result, child, runner = self.context()
            self.assertNotIn('url', result)
            child.assert_not_called()
            runner.assert_not_called()
            self.front[key] = original

    def test_changed_foreground_discards_both_page_and_hover(self):
        changed = dict(self.front, mac_window=999)
        result, _, _ = self.context({'status': 'ok', 'url': PAGE, 'url_imlec': LINK}, [self.front, changed])
        self.assertNotIn('url', result)
        self.assertNotIn('url_imlec', result)

    def test_script_rejects_changed_url_or_window(self):
        for line in ('1,2,801,602', '0,0,80,60', 'nan,0,800,600', '0,0,inf,600', '0,0,800'):
            self.assertNotIn('url', self.context(script=self.output.replace('0,0,800,600', line))[0])
        self.assertNotIn('url', self.context(script=self.output.replace(PAGE, PAGE.upper(), 1))[0])

    def test_full_exact_urls_only_and_no_credential_or_private_urls(self):
        for good in ('https://example.com/', 'HTTP://EXAMPLE.COM/a?q=x%20y#here', PAGE):
            self.assertEqual(y._mac_url(good), good)
        for bad in ('example.com', '//example.com', '/foo', 'https://example.com/ ', 'https://example.com/\n',
                    'https://u:p@example.com/', 'file:///private/tmp/x', 'http://127.0.0.1/',
                    'http://localhost/', 'https://example.com:99999/', 'https://example.com/\\evil', None):
            self.assertIsNone(y._mac_url(bad), repr(bad))
        self.assertEqual(y._mac_script_result('0,0,800,600\n' + PAGE + ' \n' + PAGE + ' \nTitle', self.front), {})

class MacNativeFallbackTest(unittest.TestCase):
    def invoke(self, context, answer=b'\n', code=0, error=None):
        result = subprocess.CompletedProcess([], code, answer, b'')
        with patch.object(y.sys, 'platform', 'darwin'), \
                patch.object(y.subprocess, 'run', return_value=result, side_effect=error) as run, \
                patch.object(y, 'capture', return_value={'status': 'yakalandi'}) as save:
            done = y._popup_fallback(Path('/tmp/mac-native-fallback-unused'), context)
        return done, run, save

    def dialog(self, run):
        self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-'])
        prompt, rest = dialog_prompt(run.call_args.kwargs['input'].decode('utf-8'))
        self.assertEqual(rest, '"}\n' + y._MAC_FALLBACK_SCRIPT)
        return prompt

    def test_cancel_timeout_and_dialog_error_never_capture(self):
        context = {'url': PAGE, 'url_imlec': LINK, 'baslik': 'Page'}
        for code, error in ((1, None), (5, None),
                            (0, subprocess.TimeoutExpired(['/usr/bin/osascript'], 300)),
                            (0, PermissionError('denied')), (0, FileNotFoundError('missing'))):
            with self.subTest(code=code, error=type(error).__name__):
                done, run, save = self.invoke(context, code=code, error=error)
                self.assertEqual((done, run.call_args.kwargs['timeout']), ({'status': 'vazgecildi'}, 300))
                save.assert_not_called()

    def test_empty_confirmation_saves_the_displayed_page_not_the_hover(self):
        done, run, save = self.invoke({'url': PAGE, 'url_imlec': LINK, 'baslik': 'Page', 'baslik_imlec': 'Hover'})
        self.assertEqual(done, {'status': 'yakalandi'})
        prompt = self.dialog(run)
        displayed = prompt.splitlines()[1]
        self.assertEqual((displayed, save.call_args.kwargs['url']), (PAGE, displayed))
        self.assertEqual((save.call_args.kwargs['title'], save.call_args.kwargs['why']), ('Page', ''))
        self.assertNotIn(LINK, prompt)
        self.assertFalse(run.call_args.kwargs.get('shell', False))

    def test_script_and_argument_boundaries_are_fixed_for_hostile_data(self):
        quoted_url = 'https://example.com/";error-128?a=$(id)&b=`id`'
        hostile = '--help\x00"\nend run\ndo shell script "id"\n--url'
        for context in ({'url': quoted_url}, {'metin': hostile}):
            with self.subTest(context=context):
                done, run, save = self.invoke(context, answer=b'bir neden\n')
                prompt = self.dialog(run)
                self.assertNotIn('do shell script', y._MAC_FALLBACK_SCRIPT)
                self.assertNotIn('\x00', prompt)
                self.assertNotIn('stdin', run.call_args.kwargs)
                self.assertEqual((done, save.call_args.kwargs['why']), ({'status': 'yakalandi'}, 'bir neden'))
                if 'url' in context:
                    self.assertEqual(prompt.splitlines()[1], save.call_args.kwargs['url'])
                else:
                    self.assertIn('--help " end run do shell script "id" --url', prompt)
                    self.assertEqual(save.call_args.kwargs['text'], hostile)

    def test_unsafe_or_changed_display_url_is_never_confirmed(self):
        for url in (' https://example.com/page', 'https://example.com/page\n', 'example.com',
                    'https://example.com/\x00', 'file:///private/tmp/x', 'http://localhost/', 12):
            with self.subTest(url=url):
                done, run, save = self.invoke({'url': url})
                self.assertEqual(done, {'status': 'vazgecildi'})
                run.assert_not_called()
                save.assert_not_called()

    def test_script_argv_data_is_not_parsed_as_options(self):
        result = subprocess.CompletedProcess([], 0, b'\n', b'')
        with patch.object(y.subprocess, 'run', return_value=result) as run:
            self.assertEqual(y._osascript('fixed', args=('--help', '-e', 'end run', 'a"}\\')), '')
            # Data is never on argv (ps shows it to every local account): it is a string literal on stdin.
            self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-'])
            self.assertEqual(run.call_args.kwargs['input'].decode('utf-8'),
                             'set argv to {"--help", "-e", "end run", "a\\"}\\\\"}\nfixed')
        for args in ('split string', [None], ['nul\x00text'], ['lone \ud800 surrogate']):
            with self.subTest(args=args), patch.object(y.subprocess, 'run') as run:
                self.assertIsNone(y._osascript('fixed', args=args))
                run.assert_not_called()

class MacReaderPacketTest(unittest.TestCase):
    def invoke(self, request, platform='darwin', kind='browser'):
        with patch.object(y, '_mac_ax_snapshot', return_value={'status': 'ok'}) as read:
            return read_packet(y._mac_reader_main, kind, request, 'posix', platform), read

    def test_bad_platform_kind_request_or_identity_never_reaches_native_provider(self):
        valid = {'front': FRONT}
        cases = [(valid, 'linux', 'browser'), (valid, 'darwin', 'other')]
        cases += [(raw, 'darwin', 'browser') for raw in (b'null', b'[]', b'{', b'x' * (y.WIN_MESSAGE_LIMIT + 1))]
        cases += [({'front': dict(FRONT, **changes)}, 'darwin', 'browser') for changes in (
            {'pid': True}, {'pid': 0}, {'mac_window': False}, {'bundle': 'com.apple.finder'},
            {'imlec': [float('nan'), 1]}, {'imlec': [1, float('inf')]}, {'imlec': [True, 2]},
            {'mac_bounds': [0, 0, 0, 400]}, {'mac_bounds': [0, 0, 800, float('nan')]})]
        for request, platform, kind in cases:
            with self.subTest(request=str(request)[:200], platform=platform, kind=kind):
                result, read = self.invoke(request, platform, kind)
                self.assertEqual(result, {'error': 'request-invalid'})
                read.assert_not_called()

class NativeAXTest(unittest.TestCase):
    def test_typed_document_and_ownership(self):
        import ctypes as C
        native, cf = Mock(), Mock()
        native.AXUIElementCreateApplication.return_value = 41
        native.AXUIElementCreateSystemWide.return_value = 42
        with patch.object(C, 'CDLL', side_effect=[native, cf]):
            ax = y._MacAX(41)

        # A page URL owns its string, and the copied array owns its child.
        def output(value):
            def copy(*args):
                args[-1]._obj.value = value
                return 0
            return copy

        cf.CFGetTypeID.side_effect = {1: 11, 2: 12, 3: 13, 4: 14, 5: 15}.__getitem__
        cf.CFURLGetTypeID.return_value, cf.CFStringGetTypeID.return_value = 11, 12
        cf.CFURLGetString.return_value, cf.CFStringGetLength.return_value = 2, len(PAGE)
        cf.CFStringGetCString.side_effect = lambda _, buf, *_args: setattr(buf, 'value', PAGE.encode()) or True
        native.AXUIElementCopyAttributeValue.side_effect = output(1)
        self.assertEqual(ax.text(41, 'AXURL'), PAGE)
        self.assertIsNone(ax.element(41, 'AXURL'))
        self.assertIsNone(ax.flag(41, 'AXURL'))
        cf.CFNumberGetTypeID.return_value = 13
        native.AXUIElementCopyAttributeValue.side_effect = output(3)
        cf.CFNumberGetValue.side_effect = lambda _, kind, out: setattr(out._obj, 'value', 0.5) or True
        self.assertEqual(ax.number(41, 'AXLoadingProgress'), 0.5)
        self.assertEqual(cf.CFNumberGetValue.call_args.args[1], 13)  # kCFNumberDoubleType
        cf.CFArrayGetTypeID.return_value, native.AXUIElementGetTypeID.return_value = 14, 15
        native.AXUIElementGetAttributeValueCount.side_effect = output(1)
        native.AXUIElementCopyAttributeValues.side_effect = output(4)
        cf.CFArrayGetCount.return_value, cf.CFArrayGetValueAtIndex.return_value = 1, 5
        self.assertEqual(ax.children(41), [5])
        native.AXUIElementCopyAttributeValue.side_effect = output(1)
        self.assertIsNone(ax.bounds(41))
        ax.close()
        released = [call.args[0] for call in cf.CFRelease.call_args_list]
        self.assertIn(1, released)
        self.assertIn(4, released)
        self.assertNotIn(2, released)
        self.assertNotIn(5, released)
