"""Optional Windows side-by-side Hatırla mode behind state/yakala-hatirla.json (#1078)."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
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
from v3_package_helpers import ScratchDirectory, isolated_env, run_installer  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402
from v3_yakala_window_helpers import escape_guard, seen, window_model  # noqa: E402
from v3_in_process import beyin_here

ROLLBACK_BASELINE = 'v3.21.0'
FIND, ESC = ('key', '<Control-f>'), ('key', '<Escape>')
SCREEN = (0, 0, 1920, 1040)
SIDE = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320',
        'BEYIN_HATIRLA_YAKALA_HWND': '555', 'BEYIN_HATIRLA_YAKALA_PID': '1234'}


def _fake_pid_setter(mapping):
    def _set_pid(hwnd, out_ptr):
        pid = mapping.get(hwnd, 0)
        ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_uint32))[0] = pid
        return 1 if pid else 0
    return _set_pid


def _recall_windows(owners, hidden=(), focus=1):
    """user32 whose windows titled Hatırla are `owners` (handle -> process id), in Z order.

    A lookup after the last window (0) is an error: Windows would start over."""
    user, order = Mock(), [None, *owners, 0]
    user.FindWindowExW.side_effect = lambda _parent, previous, _class, _title: order[order.index(previous) + 1]
    user.IsWindowVisible.side_effect = lambda hwnd: int(hwnd not in hidden)
    user.GetWindowThreadProcessId.side_effect = _fake_pid_setter(owners)
    user.IsIconic.return_value = 0
    user.SetForegroundWindow.return_value = focus
    return user


class SideBySideSettingTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.setting = self.state / 'yakala-hatirla.json'

    def test_read_setting_defaults_off_for_missing_broken_or_non_true_values(self):
        path = self.setting
        self.assertFalse(yakala.read_recall_side(self.state))
        self.assertFalse(yakala.read_recall_side(None))
        for raw in (b'{broken', b'\xff\xfe{', b'[]', b'{"yaninda":true}', b'[' * 1500 + b']' * 1500,
                    b'{"schema":1,"yaninda":true}'.ljust(4097)):
            path.write_bytes(raw)
            self.assertFalse(yakala.read_recall_side(self.state))
        for version, value in ((2, True), (True, True), (1.0, True), (1, False), (1, 'true'), (1, 1)):
            with self.subTest(schema=version, value=value):
                path.write_text(json.dumps({'schema': version, 'yaninda': value}), encoding='utf-8')
                self.assertFalse(yakala.read_recall_side(self.state))
    @unittest.skipIf(os.name == 'nt', 'symlinks need a privilege on Windows')
    def test_linked_setting_is_not_followed_and_uninstall_removes_only_the_link(self):
        target = self.base / 'elsewhere.json'
        target.write_text(json.dumps({'schema': 1, 'yaninda': True}), encoding='utf-8')
        link = self.setting
        link.symlink_to(target)
        self.assertFalse(yakala.read_recall_side(self.state))
        target.unlink()  # dangling: neither a file nor existing, still ours to remove
        with patch.object(yakala.sys, 'platform', 'other'):
            result = yakala.uninstall(self.vault, self.state)
        self.assertIn('yakala-hatirla.json', result['kaldirilan'])
        self.assertFalse(link.is_symlink())

    def test_installed_toggle_does_not_reconfigure_the_vault_or_listener(self):
        env = isolated_env(self.base / 'home')
        run_installer(self.vault, self.state, env).check_returncode()
        files = [self.vault / '.beyin-preferences.json', self.state / 'yakala.json']
        def snapshot():
            return [p.read_bytes() if p.exists() else None for p in files]
        before = snapshot()
        for args, expected in (([], False), (['acik'], True), ([], True), (['kapali'], False), ([], False)):
            existed = self.setting.exists()
            result = beyin_here(self.vault, env, 'yakala', 'hatirla-yaninda', *args)
            result.check_returncode()
            payload = json.loads(result.stdout)
            self.assertIs(payload['yaninda'], expected)
            self.assertEqual(payload['status'], 'kaydedildi' if args else 'hatirla_yaninda')
            if args:
                self.assertEqual(json.loads(self.setting.read_bytes()), {'schema': 1, 'yaninda': expected})
            else:
                self.assertEqual(self.setting.exists(), existed)
            self.assertEqual(snapshot(), before)

    def test_uninstall_removes_setting_when_owned_and_preserves_foreign_or_unowned_state(self):
        folders, other = [self.base / name for name in 'psu'], self.base / 'other-vault'
        for folder in (*folders, other):
            folder.mkdir()
        record = self.state / 'yakala.json'
        for case, owner, state, removed in (
                ('this vault owns the state folder', self.vault, self.base / 'elsewhere', True),
                ('another vault owns it', other, self.base / 'elsewhere', False),
                ('custom --state without yakala.json: not verified', None, self.base / 'elsewhere', False),
                ('the default folder without yakala.json', None, self.state, True)):
            yakala.configure_recall_side(self.state, 'acik')
            record.write_text(json.dumps({'schema': 1, 'vault': str(owner)}), encoding='utf-8')
            if owner is None:
                record.unlink()
            with self.subTest(case), patch.object(yakala, 'os', seen(os, name='nt')), \
                    patch.object(yakala.sys, 'platform', 'win32'), patch.object(yakala, 'default_state', return_value=state), \
                    patch.object(yakala, '_windows_stop_listener'), patch.object(yakala, '_windows_dirs', return_value=folders):
                done = yakala.uninstall(self.vault, self.state)
                self.assertEqual(done['status'], 'kaldirildi' if removed else 'kismen_kaldirildi')
                self.assertEqual('yakala-hatirla.json' in done['kaldirilan'], removed)
            self.assertEqual(self.setting.is_file(), not removed)

    def test_uninstall_leaves_directory_at_recall_setting_path(self):
        self.setting.mkdir()
        self.assertFalse(yakala.read_recall_side(self.state))
        with patch.object(yakala.sys, 'platform', 'other'), \
                patch.object(yakala, 'os', seen(os, name='posix')):
            result = yakala.uninstall(self.vault, self.state)
        self.assertEqual(result['status'], 'kaldirildi')
        self.assertTrue(self.setting.is_dir())


    def test_setting_never_touches_vault_preferences_or_exclusions_or_yakala_schema(self):
        yakala.configure_recall_side(self.state, 'acik')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(preferences.read(self.vault), preferences.validate({}))
        self.assertEqual(exclusions.read_exclusions(self.vault), [])
        self.assertEqual(yakala.status(self.vault, self.state)['status'], 'tamam')
        yakala.install(self.vault, self.state, hotkey=False)
        self.assertTrue(yakala.read_recall_side(self.state))
        saved = json.loads((self.state / 'yakala.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['schema'], 1)
        self.assertNotIn('yaninda', saved)
        self.assertEqual(yakala.status(self.vault, self.state)['status'], 'tamam')

    def test_v3_21_0_ignores_yakala_hatirla_json_and_keeps_legacy_ctrl_f_behavior(self):
        env = {**isolated_env(self.base / 'home'), 'GIT_OPTIONAL_LOCKS': '0'}
        env['PATH'] = os.environ.get('PATH', env['PATH'])  # Git for Windows need not be on the system PATH.
        self.enterContext(patch.dict(os.environ, env, clear=True))
        ref = subprocess.run(['git', 'rev-parse', '--verify', '-q', ROLLBACK_BASELINE + '^{commit}'], cwd=ROOT,
                             capture_output=True, text=True)
        if ref.returncode != 0:
            self.skipTest(ROLLBACK_BASELINE + ' ref is not available in this checkout')
        old = self.base / 'baseline_scripts'
        old.mkdir()
        for name in ('beyin_v3_yakala.py', 'beyin_v3_hatirla.py', 'beyin_v3_preferences.py', 'beyin_v3_exclusions.py'):
            raw = subprocess.run(['git', 'show', ROLLBACK_BASELINE + ':template/.claude/scripts/' + name], cwd=ROOT,
                                 capture_output=True, check=True).stdout
            (old / name).write_bytes(raw)
        yakala.configure_recall_side(self.state, 'acik')
        self.assertTrue((self.state / 'yakala-hatirla.json').is_file())
        probe = '''
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y, beyin_v3_hatirla as h, beyin_v3_preferences as p, beyin_v3_exclusions as e
import v3_yakala_pano_test as pano
from v3_yakala_window_helpers import window_model
vault, state = map(Path, sys.argv[2:])
assert Path(y.__file__).parent == Path(sys.argv[1])
assert p.read(vault) == p.validate({}) and not e.read_exclusions(vault)
assert y.status(vault, state)["status"] == "tamam"
tk = dict(Tk=lambda: pano.Root([("key", "<Control-f>")]), Entry=pano.Entry, Canvas=pano.Canvas,
          StringVar=pano.StringVar, Label=pano.Label, PhotoImage=pano.Photo)
with window_model(tk, "x", windows=True), patch.object(h, "launch", return_value=True) as launch:
    assert y.popup(vault, None, state=state) == {"status": "hatirla"}
    launch.assert_called_once()
'''
        result = subprocess.run([sys.executable, '-c', probe, old, self.vault, self.state], cwd=ROOT / 'tests',
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class SideBySidePopupTest(pano.ScreenshotFiles, unittest.TestCase):
    """Fake-Tk tests for Ctrl+F, second Ctrl+F, Esc scope, focus return and positioning."""

    def setUp(self):
        self.make_store('v3-hatirla-yaninda-ui-')
        self.vault = Path(self.tmp.name) / 'Örnek Beyin'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def run_popup(self, script, *, windows=True, platform=None):
        roots = []
        focus_calls = []

        class TrackedEntry(pano.Entry):
            def focus_set(self):
                focus_calls.append('entry')

        class TrackedRoot(pano.Root):
            def mainloop(self):
                def adapt(callback):
                    return 'edit', lambda _: callback(self, focus_calls)
                self.script = [adapt(value) if action == 'call' else (action, value) for action, value in self.script]
                super().mainloop()
        for name, value in zip(('rootx', 'rooty', 'width', 'height'), (200, 180, 600, 320)):
            setattr(TrackedRoot, 'winfo_' + name, lambda self, v=value: v)

        tkinter = dict(Tk=lambda: roots.append(TrackedRoot(script)) or roots[-1], Canvas=pano.Canvas, Entry=TrackedEntry,
                       PhotoImage=pano.Photo, Label=pano.Label, StringVar=pano.StringVar)
        with window_model(tkinter, 'panodaki metin', windows=windows, platform=platform), \
                patch.object(yakala, '_win_hwnd', return_value=555), \
                patch.object(yakala, '_win_monitor', return_value=(0, 0, 1920, 1040)):
            result = yakala.popup(self.vault, None, state=self.state)
        return result, roots[0], focus_calls

    @staticmethod
    def running(pid=4321):
        return Mock(**{'pid': pid, 'poll.return_value': None})

    def test_legacy_shortcut_closes_capture_when_off_or_not_on_windows(self):
        for platform, value in (('win32', None), ('win32', 'kapali'), ('darwin', 'acik'), ('linux', 'acik')):
            if value:
                yakala.configure_recall_side(self.state, value)
            with self.subTest(platform, value=value), patch.object(hatirla, 'launch', return_value=True) as launch:
                result, root, _ = self.run_popup([FIND], windows=platform == 'win32', platform=platform)
                self.assertEqual(result, {'status': 'hatirla'})
                launch.assert_called_once_with(self.vault, self.state)
                self.assertNotIn('<Activate>', root.bound)

    def test_setting_on_windows_keeps_capture_open_and_preserves_draft(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = self.running()
        with patch.object(yakala, '_focus_existing_recall', return_value=None) as refocus, \
                patch.object(hatirla, 'launch', return_value=proc) as launch:
            result, root, _ = self.run_popup([('type', 'taslak not'), FIND, ('look', None), ('key', '<Return>')])
        refocus.assert_not_called()
        launch.assert_called_once()
        self.assertTrue(launch.call_args.kwargs['return_process'])
        env = launch.call_args.kwargs['env']
        self.assertEqual(env['BEYIN_HATIRLA_YANINDA'], '200,180,600,320')
        self.assertEqual(env['BEYIN_HATIRLA_YAKALA_HWND'], '555')
        self.assertEqual(env['BEYIN_HATIRLA_YAKALA_PID'], str(os.getpid()))
        self.assertEqual(root.seen[0][0], 'taslak not')
        self.assertEqual(result['status'], 'yakalandi')
        card = yakala.find_card(self.vault, result['id'])
        self.assertIn('taslak not', card['body'])

    def test_shortcut_reuses_open_or_starting_window_and_reopens_after_exit_or_close(self):
        yakala.configure_recall_side(self.state, 'acik')

        def appeared(root, _focus):
            while root.timers:
                handler, args = root.timers.pop(0)
                handler(*args)

        for case in ('visible', 'starting', 'exited', 'closed during sync'):
            first, second = self.running(), self.running(5432)
            script, pids, launches = [FIND, FIND], [4321], 1
            if case == 'exited':
                script += [('call', lambda *_: setattr(first.poll, 'return_value', 0)), FIND]
                pids, launches = [4321, 4321], 2
            if case == 'closed during sync':
                script = [FIND, ('call', appeared), FIND, ('look', None), FIND]
                pids, launches = [4321, 5432], 2
            with self.subTest(case), patch.object(hatirla, 'launch', side_effect=[first, second]) as launch, \
                    patch.object(yakala, '_find_recall_window', return_value=888) as find, \
                    patch.object(yakala, '_focus_existing_recall', return_value=888 if case == 'visible' else None) as focus:
                result, root, _ = self.run_popup([*script, ESC])
                if case == 'closed during sync':
                    find.assert_called_with(4321)
                self.assertEqual([c.args[0] for c in focus.call_args_list], pids)
                self.assertEqual(launch.call_count, launches)
                self.assertEqual(result, {'status': 'vazgecildi'})
                self.assertFalse(root.alive)
                first.terminate.assert_not_called()
                first.kill.assert_not_called()

    def test_startup_watcher_stops_on_exit_replacement_or_timeout(self):
        yakala.configure_recall_side(self.state, 'acik')

        def tick(root, _focus):
            if case == 'timeout':
                clock.return_value += yakala.RECALL_STARTUP_GRACE
            elif case == 'exit':
                first.poll.return_value = 0
            else:
                root._recall_process = self.running(5432)
            for _ in range(2):  # a stale watcher must not schedule another poll
                due, root.timers = root.timers, []
                for handler, args in due:
                    handler(*args)

        for case in ('timeout', 'exit', 'replaced'):
            first = self.running()
            with self.subTest(case), patch.object(yakala.time, 'monotonic', return_value=100) as clock, \
                    patch.object(yakala, '_find_recall_window', return_value=None) as find, \
                    patch.object(yakala, '_focus_existing_recall', return_value=None), \
                    patch.object(hatirla, 'launch', side_effect=[first, self.running(5432)]) as launch:
                self.run_popup([FIND, ('call', tick), FIND, ESC])
                self.assertEqual(find.call_count, 0 if case == 'replaced' else 1)
                self.assertEqual(launch.call_count, 1 if case == 'replaced' else 2)

    def test_refused_focus_keeps_the_open_hatirla_instead_of_launching_another(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = self.running()
        user = _recall_windows({888: 4321}, focus=0)  # Windows refuses the focus change
        focus = yakala._focus_existing_recall

        def refused(pid):  # the real function; only its own user32 is replaced
            with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
                return focus(pid)
        with patch.object(yakala, '_focus_existing_recall', side_effect=refused), \
                patch.object(hatirla, 'launch', return_value=proc) as launch:
            self.run_popup([FIND, ('call', lambda root, _: vars(root).update(_recall_seen=True)), FIND, ESC])
        user.SetForegroundWindow.assert_called_once_with(888)
        launch.assert_called_once()

    def test_focus_existing_recall_verifies_pid_visibility_and_restores_minimized(self):
        def focus(user, pid=4321):
            with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
                return yakala._focus_existing_recall(pid)
        # In Z order: another process's window, our hidden one, our visible one.
        user = _recall_windows({700: 9999, 701: 4321, 888: 4321}, hidden={701})
        user.IsIconic.return_value = 1
        self.assertEqual(focus(user), 888)
        user.ShowWindow.assert_called_once_with(888, 9)
        user.SetForegroundWindow.assert_called_once_with(888)

        foreign = _recall_windows({700: 9999})
        self.assertIsNone(focus(foreign))
        foreign.SetForegroundWindow.assert_not_called()
        foreign.FindWindowExW.reset_mock()
        self.assertIsNone(focus(foreign, None))
        foreign.FindWindowExW.assert_not_called()  # without a process id no window is even looked up

        denied = _recall_windows({888: 4321}, focus=0)
        denied.SetForegroundWindow.side_effect = OSError('focus')
        self.assertEqual(focus(denied), 888)

    def test_activation_refocuses_only_the_open_capture_window(self):
        yakala.configure_recall_side(self.state, 'acik')

        def before(root, _):
            self.assertNotIn('<Activate>', root.bound)

        def opened(root, calls):
            old = len(calls)
            for widget in (root, object()):
                root.bound['<Activate>'](types.SimpleNamespace(widget=widget))
                self.assertEqual(len(calls), old + 1)

        with patch.object(hatirla, 'launch', return_value=self.running()):
            result, root, focus_calls = self.run_popup([('call', before), FIND, ('call', opened), ESC])
        self.assertEqual(result, {'status': 'vazgecildi'})
        after_close = len(focus_calls)
        root.bound['<Activate>'](types.SimpleNamespace(widget=root))
        self.assertEqual(len(focus_calls), after_close)


class EscapeGuardRecallScopeTest(unittest.TestCase):
    def test_win_escape_guard_ignores_esc_only_for_our_verified_hatirla(self):
        for case, other_front, expected_return in (('another "Hatırla" passes it on and dismisses', 700, 73),
                                                   ('the source window consumes it and dismisses', 42, 1)):
            with self.subTest(case), escape_guard(_recall_side_active=True, _recall_pid=4321) as (key, root, dismiss, user):
                windows = _recall_windows({700: 9999, 777: 4321})
                for name in ('FindWindowExW', 'IsWindowVisible', 'GetWindowThreadProcessId'):
                    setattr(user, name, getattr(windows, name))
                user.GetForegroundWindow.return_value = 777  # ours: Esc is left to it, Yakala stays open
                self.assertEqual(key(0x1B), 73)
                root.after.call_args.args[1]()
                dismiss.assert_not_called()
                user.GetForegroundWindow.return_value = other_front
                self.assertEqual(key(0x1B), expected_return)
                root.after.call_args.args[1]()
                dismiss.assert_called_once()


class HatirlaWindowSideBySideTest(unittest.TestCase):

    def setUp(self):
        self.vault = self.state = Path(self.enterContext(ScratchDirectory()))

    def run_hatirla(self, script, *, env=None, windows=True, work=SCREEN):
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
                return work[2] - work[0] if isinstance(work, tuple) else 1920

            def winfo_screenheight(self):
                return work[3] - work[1] if isinstance(work, tuple) else 1040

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
                patch.object(yakala, '_win_managed_chrome') as self.chrome, \
                patch.object(yakala, '_win_hwnd', return_value=777), \
                patch.object(yakala, '_win_monitor', return_value=work), \
                patch.object(yakala, '_win_place') as win_place:
            answer = hatirla.window(self.vault, self.state, yakala)
        self.assertEqual(answer['status'], 'kapandi')
        return scripted, geometries, focus_calls, win_place

    def test_placement_and_title_bar(self):
        # Tk interprets a negative position as a distance from the opposite edge.
        cases = ((200, 180, SCREEN, (816, 180)), (1200, 180, SCREEN, (584, 180)),
                 (150, 180, (0, 0, 900, 800), (150, 176)), (-1700, 180, (-1920, 0, 0, 1040), (-1084, 180)),
                 (200, 760, SCREEN, (816, 580)), (200, -40, SCREEN, (816, 0)),
                 (1200, 10, (0, 40, 1920, 1080), (584, 40)), (200, 120, (0, 0, 1920, 400), (816, 0)),
                 (200, -200, (0, -1080, 1920, -40), (816, -500)), (200, 180, Mock(), (816, 180)))

        def check_title(w):
            self.assertIs(w.label('✻  Hatırla').master, w.label('×').master)
            w.root.destroy()

        for x, y, work, expected in cases:
            with self.subTest(x=x, y=y, work=work):
                env = dict(SIDE, BEYIN_HATIRLA_YANINDA=f'{x},{y},600,320')
                scripted, geo, _, place = self.run_hatirla(check_title, env=env, work=work)
                self.chrome.assert_called_once_with(scripted.root)
                if min(expected) < 0:
                    place.assert_called_once()
                    self.assertEqual(place.call_args.args[1:], expected)
                    self.assertEqual(geo, ['+0+0'])
                else:
                    self.assertEqual(geo[-1], '+%d+%d' % expected)
        _, geo, _, _ = self.run_hatirla(lambda w: w.root.destroy(), env=SIDE, windows=False)
        self.assertEqual(geo[-1], '+660+228')

    def test_return_focus_on_close_only_to_the_original_visible_capture(self):
        def make_user(*, is_window=1, visible=1, iconic=0, pid=1234, cls='TkTopLevel'):
            user = _recall_windows({555: pid})
            user.IsWindow.return_value = is_window
            user.IsWindowVisible.side_effect = lambda hwnd: visible
            user.IsIconic.return_value = iconic
            def class_name(hwnd, buf, size):
                buf.value = cls
                return len(cls)
            user.GetClassNameW.side_effect = class_name
            return user

        found = {'id': 'a', 'kaynak': 'a.md', 'surum': 'h' * 64, 'revizyon': 1, 'ozel': False,
                 'baslik': 'a', 'kaynak_satiri': 'a', 'ozet': 'a', 'alinti': 'metin a'}

        def copy_then_close(w):
            w.type('karar')
            w.key('<Return>')
            self.assertTrue(w.idle(lambda: w.widget(w.Listbox).chosen == (0,)))
            w.key('<Return>')  # Kopyala
            self.assertTrue(w.idle(lambda: not w.alive))
        ways = {'Escape': lambda w: w.key('<Escape>'), 'copy': copy_then_close,
                'close button': lambda w: w.label('×').handlers['<Button-1>'](None),
                'Alt+F4': lambda w: w.root.protocols['WM_DELETE_WINDOW']()}
        for name, close in ways.items():
            for env in (SIDE, {}):
                with self.subTest(name=name, side=bool(env)), \
                        patch.object(ctypes, 'WinDLL', return_value=make_user(), create=True), \
                        patch.object(yakala, '_win_focus', return_value=True) as focus, \
                        patch.object(hatirla, 'search', return_value={'status': 'tamam', 'sonuclar': [found]}), \
                        patch.object(hatirla, 'copy', return_value={'status': 'kopyalandi'}) as copy:
                    scripted, _, _, _ = self.run_hatirla(close, env=env)
                    self.assertFalse(scripted.alive)
                    self.assertEqual([c.args[0] for c in focus.call_args_list], [555] if env else [])
                    self.assertEqual(copy.call_count, int(name == 'copy'))
        for label, user, env in (
            ('hidden', make_user(visible=0), SIDE),
            ('minimized', make_user(iconic=1), SIDE),
            ('recycled-pid', make_user(pid=9999), SIDE),
            ('wrong-class', make_user(cls='Notepad'), SIDE),
            ('missing-pid-env', make_user(), {'BEYIN_HATIRLA_YANINDA': '200,180,600,320',
                                              'BEYIN_HATIRLA_YAKALA_HWND': '555'}),
        ):
            with self.subTest(case=label), \
                    patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                    patch.object(yakala, '_win_focus', return_value=True) as focus:
                self.run_hatirla(lambda w: w.key('<Escape>'), env=env)
            focus.assert_not_called()

    def test_only_side_window_refocuses_on_activation(self):
        for env in ({}, SIDE):
            def check(w):
                self.assertEqual('<Activate>' in w.root.handlers, bool(env))
                if env:
                    for widget in (w.root, object()):
                        w.root.handlers['<Activate>'](types.SimpleNamespace(widget=widget))
                self.assertFalse(SIDE.keys() & os.environ.keys())  # no inheritance by children
                w.root.destroy()

            _, _, calls, _ = self.run_hatirla(check, env=env)
            self.assertEqual(len(calls), 2 if env else 1)

    def test_launch_passes_extra_env_and_optional_return_process(self):
        popen = Mock()
        (self.vault / 'beyin.py').touch()
        self.assertIs(hatirla.launch(self.vault, self.state, popen=popen), True)
        self.assertNotIn('env', popen.call_args.kwargs)
        process = hatirla.launch(self.vault, self.state, popen=popen, env=SIDE, return_process=True)
        self.assertIs(process, popen.return_value)
        for key, value in SIDE.items():
            self.assertEqual(popen.call_args.kwargs['env'][key], value)


if __name__ == '__main__':
    unittest.main()
