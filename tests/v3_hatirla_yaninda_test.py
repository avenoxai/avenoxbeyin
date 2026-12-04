"""Optional Windows side-by-side Hatırla mode behind state/yakala-hatirla.json (#1078)."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))

import beyin_v3_exclusions as exclusions  # noqa: E402
import beyin_v3_hatirla as hatirla  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
from v3_hatirla_test import Scripted  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402


class SideBySideSettingTest(unittest.TestCase):
    """Reading, CLI toggling, isolation and uninstall ownership of state/yakala-hatirla.json."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-yaninda-ayar-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def run_main(self, *args):
        buf = io.StringIO()
        with patch.object(sys, 'stdout', buf):
            code = yakala.main(list(args), vault=self.vault, state=self.state)
        self.assertEqual(code, 0)
        return json.loads(buf.getvalue())

    def test_read_setting_defaults_off_for_missing_broken_or_non_true_values(self):
        path = self.state / 'yakala-hatirla.json'
        self.assertFalse(yakala.read_recall_side(self.state))
        self.assertFalse(yakala.read_recall_side(None))
        for label, raw in (
            ('broken-json', b'{broken'),
            ('non-utf8', b'\xff\xfe{'),
            ('array', b'[]'),
            ('wrong-schema', json.dumps({'schema': 2, 'yaninda': True}).encode('utf-8')),
            ('missing-schema', json.dumps({'yaninda': True}).encode('utf-8')),
            ('false', json.dumps({'schema': 1, 'yaninda': False}).encode('utf-8')),
            ('string-true', json.dumps({'schema': 1, 'yaninda': 'true'}).encode('utf-8')),
            ('int-one', json.dumps({'schema': 1, 'yaninda': 1}).encode('utf-8')),
            ('oversized', (json.dumps({'schema': 1, 'yaninda': True}) + ' ' * 5000).encode('utf-8')),
        ):
            with self.subTest(case=label):
                path.write_bytes(raw)
                self.assertFalse(yakala.read_recall_side(self.state))
        path.unlink()
        path.mkdir()
        self.assertFalse(yakala.read_recall_side(self.state))
        path.rmdir()
        path.write_text(json.dumps({'schema': 1, 'yaninda': True}), encoding='utf-8')
        self.assertTrue(yakala.read_recall_side(self.state))

    def test_cli_toggles_setting_in_json_without_touching_preferences_yakala_json_or_listener(self):
        with patch.object(yakala, 'install', side_effect=AssertionError('must not reinstall listener')):
            initial = self.run_main('hatirla-yaninda')
            self.assertEqual(initial['status'], 'hatirla_yaninda')
            self.assertIs(initial['yaninda'], False)
            self.assertFalse((self.state / 'yakala-hatirla.json').exists())

            enabled = self.run_main('hatirla-yaninda', 'acik')
            self.assertEqual(enabled['status'], 'kaydedildi')
            self.assertIs(enabled['yaninda'], True)
            self.assertEqual(
                json.loads((self.state / 'yakala-hatirla.json').read_text(encoding='utf-8')),
                {'schema': 1, 'yaninda': True},
            )
            self.assertIs(self.run_main('hatirla-yaninda')['yaninda'], True)
            self.assertFalse((self.vault / '.beyin-preferences.json').exists())
            self.assertFalse((self.state / 'yakala.json').exists())

            disabled = self.run_main('hatirla-yaninda', 'kapali')
            self.assertEqual(disabled['status'], 'kaydedildi')
            self.assertIs(disabled['yaninda'], False)
            self.assertEqual(
                json.loads((self.state / 'yakala-hatirla.json').read_text(encoding='utf-8')),
                {'schema': 1, 'yaninda': False},
            )
            self.assertIs(self.run_main('hatirla-yaninda')['yaninda'], False)

    def test_installed_beyin_py_entry_handles_hatirla_yaninda(self):
        install_res = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault), '--state', str(self.state)],
            capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=60,
        )
        self.assertEqual(install_res.returncode, 0, install_res.stdout + install_res.stderr)
        for args, expected_status, expected_on in (
            (['yakala', 'hatirla-yaninda'], 'hatirla_yaninda', False),
            (['yakala', 'hatirla-yaninda', 'acik'], 'kaydedildi', True),
            (['yakala', 'hatirla-yaninda'], 'hatirla_yaninda', True),
            (['yakala', 'hatirla-yaninda', 'kapali'], 'kaydedildi', False),
        ):
            r = subprocess.run(
                [sys.executable, str(self.vault / 'beyin.py'), *args],
                capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            payload = json.loads(r.stdout)
            self.assertEqual((payload['status'], payload['yaninda']), (expected_status, expected_on))

    def test_yakala_kur_rewriting_yakala_json_preserves_side_setting(self):
        self.run_main('hatirla-yaninda', 'acik')
        yakala.install(self.vault, self.state, hotkey=False)
        self.assertTrue(yakala.read_recall_side(self.state))
        yakala_json = json.loads((self.state / 'yakala.json').read_text(encoding='utf-8'))
        self.assertNotIn('yaninda', yakala_json)

    def test_uninstall_removes_setting_when_owned_and_preserves_foreign_owner_state(self):
        self.run_main('hatirla-yaninda', 'acik')
        setting = self.state / 'yakala-hatirla.json'
        self.assertTrue(setting.is_file())
        # Owner matches this vault: uninstall deletes both yakala.json and yakala-hatirla.json.
        (self.state / 'yakala.json').write_text(
            json.dumps({'schema': 1, 'vault': str(self.vault)}), encoding='utf-8')
        with patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            for folder in (self.base / 'p', self.base / 's', self.base / 'u'):
                folder.mkdir(exist_ok=True)
            done = yakala.uninstall(self.vault, self.state)
        self.assertEqual(done['status'], 'kaldirildi')
        self.assertIn('yakala-hatirla.json', done['kaldirilan'])
        self.assertFalse(setting.exists())

        # Windows foreign-owner state folder: uninstall keeps yakala-hatirla.json just like yakala.json.
        other_vault = self.base / 'other-vault'
        other_vault.mkdir()
        self.run_main('hatirla-yaninda', 'acik')
        (self.state / 'yakala.json').write_text(
            json.dumps({'schema': 1, 'vault': str(other_vault)}), encoding='utf-8')
        nt_os = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            partial = yakala.uninstall(self.vault, self.state)
        self.assertEqual(partial['status'], 'kismen_kaldirildi')
        self.assertTrue(setting.is_file())


class SideBySidePopupTest(pano.ScreenshotFiles, unittest.TestCase):
    """Fake-Tk tests for Ctrl+F, second Ctrl+F, Esc scope, focus return and positioning."""

    def setUp(self):
        self.make_store('v3-hatirla-yaninda-ui-')
        self.vault = Path(self.tmp.name) / 'Örnek Beyin'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def run_popup(self, script, *, windows=True, platform=None, geometry=(200, 180, 600, 320), hwnd=555):
        roots = []
        focus_calls = []

        class TrackedEntry(pano.Entry):
            def focus_set(self):
                focus_calls.append('entry')

        class TrackedRoot(pano.Root):
            def winfo_rootx(self):
                return geometry[0]

            def winfo_rooty(self):
                return geometry[1]

            def winfo_width(self):
                return geometry[2]

            def winfo_height(self):
                return geometry[3]

        fake = types.ModuleType('tkinter')
        fake.Tk = lambda: roots.append(TrackedRoot(script)) or roots[-1]
        fake.Canvas, fake.Entry, fake.PhotoImage, fake.TclError = pano.Canvas, TrackedEntry, pano.Photo, RuntimeError
        fake.font = types.ModuleType('tkinter.font')
        fake.font.Font = lambda **_options: types.SimpleNamespace(measure=lambda text: len(text) * 6)
        environment = {k: v for k, v in os.environ.items() if k != 'BEYIN_YAKALA_SNAPSHOT'}
        if not windows and os.name == 'nt' and platform is None:
            environment['BEYIN_YAKALA_SNAPSHOT'] = 'model'
        name = 'posix' if platform in ('darwin', 'linux') else ('nt' if windows else os.name)
        system = types.SimpleNamespace(**{**vars(os), 'name': name})
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(sys, 'platform', platform or sys.platform))
        stack.enter_context(patch.object(yakala, '_style_mac'))
        if platform in ('darwin', 'linux') and os.name == 'nt':
            stack.enter_context(patch.object(yakala, '_WindowsCommitLock', lambda _v: contextlib.nullcontext()))
        with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), \
                patch.dict(os.environ, environment, clear=True), \
                patch.object(yakala, 'os', system), \
                stack, \
                patch.object(yakala, '_clipboard', return_value='panodaki metin'), \
                patch.object(yakala, '_clipboard_payload', return_value=None, create=True), \
                patch.object(yakala, '_windows_clipboard', return_value={'text': 'panodaki metin', 'sequence': 77}), \
                patch.object(yakala, 'clipboard_fresh', return_value=False), \
                patch.object(yakala, 'windows_enrich', side_effect=lambda value, cancel=None: value), \
                patch.object(yakala, 'window_image', return_value=None), \
                patch.object(yakala, '_windows_prepare', side_effect=lambda root, ctx, vault, state, session=None:
                             yakala._collect_windows(ctx, vault, state)), \
                patch.object(yakala, '_font', side_effect=lambda size, weight='normal': ('Segoe UI', size, weight)), \
                patch.object(yakala, '_win_dpi'), patch.object(yakala, '_win_managed_chrome'), \
                patch.object(yakala, '_win_place'), patch.object(yakala, '_win_hwnd', return_value=hwnd), \
                patch.object(yakala, '_win_monitor', return_value=(0, 0, 1920, 1040)), \
                patch.object(yakala, '_win_focus', return_value=True), patch.object(yakala, '_win_escape_guard'), \
                patch.object(yakala.subprocess, 'run'):
            result = yakala.popup(self.vault, None, state=self.state)
        return result, roots[0], focus_calls

    def test_setting_on_windows_keeps_capture_open_and_preserves_draft(self):
        yakala.configure_recall_side(self.state, 'acik')
        with patch.object(yakala, '_focus_existing_recall', return_value=None) as refocus, \
                patch.object(hatirla, 'launch', return_value=True) as launch:
            result, root, _ = self.run_popup([
                ('type', 'taslak not'),
                ('key', '<Control-f>'),
                ('look', None),
                ('key', '<Return>'),
            ], windows=True, geometry=(200, 180, 600, 320), hwnd=555)
        refocus.assert_called_once()
        launch.assert_called_once()
        env = launch.call_args.kwargs['env']
        self.assertEqual(env['BEYIN_HATIRLA_YANINDA'], '200,180,600,320')
        self.assertEqual(env['BEYIN_HATIRLA_YAKALA_HWND'], '555')
        self.assertEqual(root.seen[0][0], 'taslak not')
        self.assertEqual(result['status'], 'yakalandi')
        card = yakala.find_card(self.vault, result['id'])
        self.assertIn('taslak not', card['body'])

    def test_second_ctrl_f_focuses_existing_recall_without_launching_another(self):
        yakala.configure_recall_side(self.state, 'acik')
        with patch.object(yakala, '_focus_existing_recall', side_effect=[None, 888]) as refocus, \
                patch.object(hatirla, 'launch', return_value=True) as launch:
            result, _root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('key', '<Control-f>'),
                ('key', '<Escape>'),
            ], windows=True)
        self.assertEqual(refocus.call_count, 2)
        launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_focus_existing_recall_restores_minimized_and_activates_window(self):
        user = Mock()
        user.FindWindowW.return_value = 888
        user.IsIconic.return_value = 1
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
            self.assertEqual(yakala._focus_existing_recall(), 888)
        user.FindWindowW.assert_called_once_with('TkTopLevel', 'Hatırla')
        user.ShowWindow.assert_called_once_with(888, 9)
        user.SetForegroundWindow.assert_called_once_with(888)

    def test_yakala_escape_closes_only_yakala_and_leaves_hatirla_untouched(self):
        yakala.configure_recall_side(self.state, 'acik')
        with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                patch.object(hatirla, 'launch', return_value=True) as launch, \
                patch.object(yakala, '_win_escape_modified', return_value=False):
            result, root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('key', '<Escape>'),
            ], windows=True)
        launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})
        self.assertFalse(root.alive)
        self.assertNotIn('_recall_side_active', vars(root))

    def test_yakala_activate_returns_keyboard_focus_to_note_entry(self):
        yakala.configure_recall_side(self.state, 'acik')
        with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                patch.object(hatirla, 'launch', return_value=True):
            result, root, focus_calls = self.run_popup([('key', '<Escape>')], windows=True)
        self.assertEqual(result, {'status': 'vazgecildi'})
        before = len(focus_calls)
        root.bound['<Activate>'](types.SimpleNamespace(widget=root))
        self.assertEqual(len(focus_calls), before + 1)
        # Child widget activation must not steal focus.
        root.bound['<Activate>'](types.SimpleNamespace(widget=object()))
        self.assertEqual(len(focus_calls), before + 1)

    def test_non_windows_never_reads_side_setting_and_keeps_closing_capture(self):
        yakala.configure_recall_side(self.state, 'acik')
        for platform in ('darwin', 'linux'):
            with self.subTest(platform=platform), \
                    patch.object(yakala, 'read_recall_side', side_effect=AssertionError('must not read on ' + platform)), \
                    patch.object(hatirla, 'launch', return_value=True) as launch:
                result, _root, _ = self.run_popup([('key', '<Control-f>')], windows=False, platform=platform)
            self.assertEqual(result, {'status': 'hatirla'})
            launch.assert_called_once_with(self.vault, self.state)


class EscapeGuardRecallScopeTest(unittest.TestCase):
    """Global Windows Esc hook treats an open Hatırla window as own so Esc closes only Hatırla."""

    def test_escape_scope_accepts_own_handles(self):
        self.assertIsNone(yakala._escape_scope(777, 42, 99, own={777}))
        self.assertEqual(yakala._escape_scope(42, 42, 99, own={777}), 'consume')
        self.assertEqual(yakala._escape_scope(50, 42, 99, own={777}), 'pass')

    def test_win_escape_guard_ignores_esc_when_hatirla_is_foreground(self):
        user, kernel, dismiss = Mock(), Mock(), Mock()
        root = types.SimpleNamespace(after=Mock(), _recall_side_active=True)
        user.FindWindowW.return_value = 777
        user.GetForegroundWindow.return_value = 777
        user.SetWindowsHookExW.return_value = 100
        user.CallNextHookEx.return_value = 73
        user.GetAsyncKeyState.return_value = 0
        kernel.GetModuleHandleW.return_value = 1
        with patch.object(ctypes, 'WinDLL', side_effect=lambda name, **_kw: user if name == 'user32' else kernel, create=True), \
                patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
            stop = yakala._win_escape_guard(root, 99, 42, dismiss)
            callback = user.SetWindowsHookExW.call_args.args[1]
            esc = (ctypes.c_uint32 * 6)(0x1B, 0, 0, 0, 0, 0)
            # Hatırla is foreground: hook passes Esc through and never dismisses Yakala.
            self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), 73)
            root.after.call_args.args[1]()
            dismiss.assert_not_called()
            # Switching foreground to the source window still dismisses Yakala on Esc.
            user.GetForegroundWindow.return_value = 42
            self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), 1)
            root.after.call_args.args[1]()
            dismiss.assert_called_once()
            stop()


class HatirlaWindowSideBySideTest(unittest.TestCase):
    """Hatırla side placement, search refocus on Activate, and focus return on Esc."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-yaninda-win-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = self.state = Path(self.tmp.name)

    def run_hatirla(self, script, *, env=None, windows=True, work=(0, 0, 1920, 1040)):
        geometries = []
        focus_calls = []
        scripted = Scripted(script)
        real_tk = scripted.module.Tk
        real_entry = scripted.Entry

        class TrackedEntry(real_entry):
            def focus_set(self):
                focus_calls.append('entry')

        class TrackedTk(real_tk):
            def winfo_screenwidth(self):
                return work[2] - work[0]

            def winfo_screenheight(self):
                return work[3] - work[1]

            def geometry(self, value):
                geometries.append(value)

        scripted.module.Tk = TrackedTk
        scripted.module.Entry = scripted.Entry = TrackedEntry
        os_name = 'nt' if windows else 'posix'
        system = types.SimpleNamespace(**{**vars(os), 'name': os_name, 'environ': os.environ})
        with patch.dict(sys.modules, {'tkinter': scripted.module}), \
                patch.dict(os.environ, env or {}, clear=False), \
                patch.object(hatirla, 'os', system), \
                patch.object(hatirla, 'refresh', return_value={'status': 'guncel'}), \
                patch.object(yakala, '_style_mac'), \
                patch.object(yakala, '_win_dpi'), \
                patch.object(yakala, '_win_dwm'), \
                patch.object(yakala, '_win_hwnd', return_value=777), \
                patch.object(yakala, '_win_monitor', return_value=work), \
                patch.object(yakala, '_win_place') as win_place:
            answer = hatirla.window(self.vault, self.state, yakala)
        self.assertEqual(answer['status'], 'kapandi')
        return scripted, geometries, focus_calls, win_place

    def test_places_right_then_left_then_default_and_handles_negative_monitor(self):
        # Right fits: Yakala at x=200, w=600 -> Hatırla at 200+600+16 = 816, y=180.
        _, geo_r, _, _ = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=(0, 0, 1920, 1040),
        )
        self.assertEqual(geo_r[-1], '+816+180')

        # Right does not fit, left fits: Yakala at x=1200, w=600 -> 1200-16-600 = 584, y=180.
        _, geo_l, _, _ = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '1200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=(0, 0, 1920, 1040),
        )
        self.assertEqual(geo_l[-1], '+584+180')

        # Neither right nor left fits on a narrow 900px screen -> default _popup_position.
        _, geo_d, _, _ = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '150,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=(0, 0, 900, 800),
        )
        expected_x, expected_top = yakala._popup_position((0, 0, 900, 800), 600, 460)
        self.assertEqual(geo_d[-1], '+%d+%d' % (expected_x, expected_top))

        # Negative left monitor work area uses _win_place for signed coordinates.
        _, _geo_neg, _, win_place = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '-1700,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=(-1920, 0, 0, 1040),
        )
        win_place.assert_called_once()
        self.assertEqual(win_place.call_args.args[1:], (-1084, 180))

    def test_non_windows_ignores_side_env_vars(self):
        env = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'}
        _, geo, _, _ = self.run_hatirla(lambda w: w.root.destroy(), env=env, windows=False, work=(0, 0, 1920, 1040))
        expected_x, expected_top = yakala._popup_position((0, 0, 1920, 1040), 600, 460)
        self.assertEqual(geo[-1], '+%d+%d' % (expected_x, expected_top))

    def test_hatirla_escape_returns_focus_only_when_yakala_is_still_visible(self):
        user = Mock()
        user.IsWindow.return_value = 1
        user.IsWindowVisible.return_value = 1
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                patch.object(yakala, '_win_focus', return_value=True) as focus:
            scripted, _, _, _ = self.run_hatirla(
                lambda w: w.key('<Escape>'),
                env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            )
        self.assertFalse(scripted.alive)
        focus.assert_called_once_with(555)

        # Hidden (warm-withdrawn) Yakala window must not be focused when Hatırla closes.
        user.IsWindowVisible.return_value = 0
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                patch.object(yakala, '_win_focus', return_value=True) as focus:
            self.run_hatirla(
                lambda w: w.key('<Escape>'),
                env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            )
        focus.assert_not_called()

    def test_hatirla_activate_focuses_search_entry(self):
        seen = {}

        def script(w):
            seen['before'] = True
            w.root.handlers['<Activate>'](types.SimpleNamespace(widget=w.root))
            w.root.destroy()

        _, _, focus_calls, _ = self.run_hatirla(script, windows=True)
        self.assertTrue(seen.get('before'))
        # Once on initial open, once on <Activate>.
        self.assertGreaterEqual(len(focus_calls), 2)

    def test_launch_passes_extra_env_only_when_provided(self):
        started = []
        (self.vault / 'beyin.py').write_text('', encoding='utf-8')
        self.assertTrue(hatirla.launch(self.vault, self.state, popen=lambda argv, **opt: started.append((argv, opt))))
        self.assertNotIn('env', started[-1][1])
        self.assertTrue(hatirla.launch(
            self.vault, self.state,
            popen=lambda argv, **opt: started.append((argv, opt)),
            env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
        ))
        self.assertEqual(started[-1][1]['env']['BEYIN_HATIRLA_YANINDA'], '200,180,600,320')
        self.assertEqual(started[-1][1]['env']['BEYIN_HATIRLA_YAKALA_HWND'], '555')


class SideBySideRollbackTest(unittest.TestCase):
    """Rollback safety: origin/main and strict readers work unchanged with yakala-hatirla.json present."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-yaninda-rollback-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def test_setting_never_touches_vault_preferences_or_exclusions(self):
        yakala.configure_recall_side(self.state, 'acik')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(preferences.read(self.vault), preferences.validate({}))
        self.assertEqual(exclusions.read_exclusions(self.vault), [])
        self.assertEqual(yakala.status(self.vault, self.state)['status'], 'tamam')

    def test_origin_main_ignores_yakala_hatirla_json_and_keeps_legacy_ctrl_f_behavior(self):
        ref = subprocess.run(['git', 'rev-parse', '--verify', '-q', 'origin/main^{commit}'], cwd=ROOT,
                             capture_output=True, text=True)
        if ref.returncode != 0:
            self.skipTest('origin/main ref is not available in this checkout')
        old = self.base / 'origin_main_scripts'
        old.mkdir()
        for name in ('beyin_v3_yakala.py', 'beyin_v3_hatirla.py', 'beyin_v3_preferences.py', 'beyin_v3_exclusions.py'):
            raw = subprocess.run(['git', 'show', 'origin/main:template/.claude/scripts/' + name], cwd=ROOT,
                                 capture_output=True, check=True).stdout
            (old / name).write_bytes(raw)
        yakala.configure_recall_side(self.state, 'acik')
        self.assertTrue((self.state / 'yakala-hatirla.json').is_file())
        probe = '\n'.join([
            'import contextlib, json, os, pathlib, sys, types',
            'from unittest.mock import patch',
            'sys.path.insert(0, sys.argv[1])',
            'import beyin_v3_yakala as y, beyin_v3_hatirla as h, beyin_v3_preferences as p, beyin_v3_exclusions as e',
            'vault, state = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])',
            'assert p.read(vault) == p.validate({})',
            'assert e.read_exclusions(vault) == []',
            'assert y.status(vault, state)["status"] == "tamam"',
            'class W:',
            '    def __init__(self, *a, **k): pass',
            '    def __getattr__(self, n):',
            '        if n.startswith("__"): raise AttributeError(n)',
            '        return lambda *a, **k: None',
            'class R(W):',
            '    def __init__(self, *a, **k): self.b, self.alive = {}, True',
            '    def bind(self, s, fn, add=None): self.b[s] = fn',
            '    def after(self, *_a): pass',
            '    def winfo_screenwidth(self): return 1440',
            '    def winfo_screenheight(self): return 900',
            '    def destroy(self): self.alive = False',
            '    def mainloop(self): self.b["<Control-f>"](None)',
            'class E(W):',
            '    def get(self): return ""',
            'class C(W):',
            '    def create_text(self, *a, **k): return 1',
            '    create_polygon = create_oval = create_line = create_window = create_image = create_text',
            'fk = types.ModuleType("tkinter")',
            'fk.Tk, fk.Entry, fk.Canvas, fk.TclError = R, E, C, RuntimeError',
            'fk.font = types.ModuleType("tkinter.font")',
            'fk.font.Font = lambda **k: types.SimpleNamespace(measure=lambda t: len(t)*6)',
            'sys_os = types.SimpleNamespace(**{**vars(os), "name": "nt"})',
            'with patch.dict(sys.modules, {"tkinter": fk, "tkinter.font": fk.font}), \\',
            '     patch.object(y, "os", sys_os), \\',
            '     patch.object(y, "_windows_clipboard", return_value={"text": "x", "sequence": 1}), \\',
            '     patch.object(y, "clipboard_fresh", return_value=False), \\',
            '     patch.object(y, "windows_enrich", side_effect=lambda v, cancel=None: v), \\',
            '     patch.object(y, "window_image", return_value=None), \\',
            '     patch.object(y, "_windows_prepare", side_effect=lambda r, c, v, s, session=None: y._collect_windows(c, v, s)), \\',
            '     patch.object(y, "_font", side_effect=lambda s, w="normal": ("Segoe UI", s, w)), \\',
            '     patch.object(y, "_win_dpi"), patch.object(y, "_win_managed_chrome"), patch.object(y, "_win_place"), \\',
            '     patch.object(y, "_win_hwnd", return_value=11), patch.object(y, "_win_monitor", return_value=(0,0,1920,1040)), \\',
            '     patch.object(y, "_win_focus", return_value=True), patch.object(y, "_win_escape_guard"), \\',
            '     patch.object(h, "launch", return_value=True) as launch:',
            '    res = y.popup(vault, None, state=state)',
            'assert res == {"status": "hatirla"}, res',
            'assert launch.call_count == 1',
        ])
        result = subprocess.run([sys.executable, '-c', probe, str(old), str(self.vault), str(self.state)],
                                capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
