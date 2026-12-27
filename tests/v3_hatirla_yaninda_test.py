"""Optional Windows side-by-side Hatırla mode behind state/yakala-hatirla.json (#1078)."""
import contextlib
import ctypes
import io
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
import beyin_v3_exclusions as exclusions  # noqa: E402
import beyin_v3_hatirla as hatirla  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
from v3_hatirla_test import Scripted  # noqa: E402
from v3_in_process import as_text, beyin_here  # noqa: E402
from v3_package_helpers import ScratchDirectory, isolated_env, run_installer  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402

ROLLBACK_BASELINE = 'v3.21.0'
SETTING = 'yakala-hatirla.json'
PLACE = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'}
BESIDE_YAKALA = {**PLACE, 'BEYIN_HATIRLA_YAKALA_PID': '1234'}


def process(pid=4321, poll=None):
    """A started Hatırla; poll is None while it runs."""
    return Mock(pid=pid, poll=Mock(return_value=poll))


def user32(windows, *, hidden=(), cls='TkTopLevel', **answers):
    """A fake user32 with these top-level windows titled Hatırla, {handle: process id} in z-order."""
    handles, user = list(windows), Mock()

    def find(_parent, previous, _cls, _title):
        rest = handles[handles.index(previous) + 1:] if previous else handles
        return rest[0] if rest else 0

    def set_pid(hwnd, out_ptr):
        ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_uint32))[0] = windows.get(hwnd, 0)
        return 1 if windows.get(hwnd) else 0

    def set_class(_hwnd, buf, _size):
        buf.value = cls
        return len(cls)
    user.FindWindowExW.side_effect = find
    user.GetWindowThreadProcessId.side_effect = set_pid
    user.GetClassNameW.side_effect = set_class
    user.IsWindowVisible.side_effect = lambda hwnd: 0 if hwnd in hidden else 1
    for name, value in {'IsWindow': 1, 'IsIconic': 0, 'SetForegroundWindow': 1, **answers}.items():
        getattr(user, name).return_value = value
    return user


def with_user32(user):
    return patch.object(ctypes, 'WinDLL', return_value=user, create=True)


class SideBySideSettingTest(unittest.TestCase):
    """Reading, CLI toggling, isolation and uninstall ownership of state/yakala-hatirla.json."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hatirla-yaninda-ayar-')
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

    def saved(self, name=SETTING):
        return json.loads((self.state / name).read_text(encoding='utf-8'))

    def test_read_setting_defaults_off_for_missing_broken_or_non_true_values(self):
        path = self.state / SETTING
        self.assertFalse(yakala.read_recall_side(self.state))
        self.assertFalse(yakala.read_recall_side(None))
        on = b'{"schema": 1, "yaninda": true}'
        for raw in (b'{broken', b'\xff\xfe{', b'[]', b'{"schema": 2, "yaninda": true}',
                    b'{"schema": true, "yaninda": true}', b'{"schema": 1.0, "yaninda": true}', b'{"yaninda": true}',
                    b'{"schema": 1, "yaninda": false}', b'{"schema": 1, "yaninda": "true"}',
                    b'{"schema": 1, "yaninda": 1}', on + b' ' * 5000, b'[' * 1500 + b']' * 1500):
            with self.subTest(raw=raw[:40]):
                path.write_bytes(raw)
                self.assertFalse(yakala.read_recall_side(self.state))
        # The size is checked again on the bytes read: the file can grow after the first look.
        path.write_bytes(on)
        before = path.lstat()
        path.write_bytes(on.ljust(4097))
        with patch.object(type(path), 'lstat', return_value=before):
            self.assertFalse(yakala.read_recall_side(self.state))
        path.unlink()
        path.mkdir()
        self.assertFalse(yakala.read_recall_side(self.state))
        path.rmdir()
        path.write_bytes(on)
        self.assertTrue(yakala.read_recall_side(self.state))

    @unittest.skipIf(os.name == 'nt', 'symlinks need a privilege on Windows')
    def test_linked_setting_is_not_followed_and_uninstall_removes_only_the_link(self):
        target = self.base / 'elsewhere.json'
        target.write_text(json.dumps({'schema': 1, 'yaninda': True}), encoding='utf-8')
        link = self.state / 'yakala-hatirla.json'
        link.symlink_to(target)
        self.assertFalse(yakala.read_recall_side(self.state))
        target.unlink()  # dangling: neither a file nor existing, still ours to remove
        with patch.object(yakala.sys, 'platform', 'other'):
            result = yakala.uninstall(self.vault, self.state)
        self.assertIn('yakala-hatirla.json', result['kaldirilan'])
        self.assertFalse(link.is_symlink())

    def test_cli_toggles_setting_in_json_without_touching_preferences_yakala_json_or_listener(self):
        with patch.object(yakala, 'install', side_effect=AssertionError('must not reinstall listener')):
            shown = self.run_main('hatirla-yaninda')
            self.assertEqual((shown['status'], shown['yaninda']), ('hatirla_yaninda', False))
            self.assertFalse((self.state / SETTING).exists())
            for word, on in (('acik', True), ('kapali', False)):
                done = self.run_main('hatirla-yaninda', word)
                self.assertEqual((done['status'], done['yaninda']), ('kaydedildi', on))
                self.assertEqual(self.saved(), {'schema': 1, 'yaninda': on})
                self.assertIs(self.run_main('hatirla-yaninda')['yaninda'], on)
            self.assertFalse((self.vault / '.beyin-preferences.json').exists())
            self.assertFalse((self.state / 'yakala.json').exists())

    def test_installed_beyin_py_entry_handles_hatirla_yaninda(self):
        env = isolated_env(self.base / 'home')
        install_res = run_installer(self.vault, self.state, env, timeout=60, text=True)
        self.assertEqual(install_res.returncode, 0, install_res.stdout + install_res.stderr)
        on = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'yakala', 'hatirla-yaninda', 'acik'],
                            capture_output=True, text=True, encoding='utf-8', env=env, timeout=30)
        shown = as_text(beyin_here(self.vault, env, 'yakala', 'hatirla-yaninda'))
        for answer, status in ((on, 'kaydedildi'), (shown, 'hatirla_yaninda')):
            self.assertEqual(answer.returncode, 0, answer.stdout + answer.stderr)
            payload = json.loads(answer.stdout)
            self.assertEqual((payload['status'], payload['yaninda']), (status, True))

    def test_yakala_kur_rewriting_yakala_json_preserves_side_setting(self):
        self.run_main('hatirla-yaninda', 'acik')
        yakala.install(self.vault, self.state, hotkey=False)
        self.assertTrue(yakala.read_recall_side(self.state))
        self.assertNotIn('yaninda', self.saved('yakala.json'))

    def test_uninstall_removes_setting_when_owned_and_preserves_foreign_or_unowned_state(self):
        folders = tuple(self.base / name for name in 'psu')
        for folder in (*folders, self.base / 'other-vault'):
            folder.mkdir()
        nt_os = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        # yakala.json names the owner. Without it a folder given with --state is nobody's; the vault's own is ours.
        for case, owner, default, removed in (('owned', self.vault, False, True),
                                              ('foreign owner', self.base / 'other-vault', False, False),
                                              ('unknown owner', None, False, False),
                                              ('default folder', None, True, True)):
            with self.subTest(case=case):
                self.run_main('hatirla-yaninda', 'acik')
                (self.state / 'yakala.json').unlink(missing_ok=True)
                if owner:
                    (self.state / 'yakala.json').write_text(json.dumps({'schema': 1, 'vault': str(owner)}),
                                                            encoding='utf-8')
                with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                        patch.object(yakala, '_windows_stop_listener'), \
                        patch.object(yakala, '_windows_dirs', return_value=folders), \
                        patch.object(yakala, 'default_state', return_value=self.state) if default else \
                        contextlib.nullcontext():
                    done = yakala.uninstall(self.vault, self.state)
                self.assertEqual(done['status'], 'kaldirildi' if removed else 'kismen_kaldirildi')
                self.assertEqual(SETTING in done['kaldirilan'], removed)
                self.assertEqual((self.state / SETTING).is_file(), not removed)

    def test_uninstall_leaves_directory_at_recall_setting_path(self):
        setting = self.state / 'yakala-hatirla.json'
        setting.mkdir()
        with patch.object(yakala.sys, 'platform', 'other'), \
                patch.object(yakala, 'os', types.SimpleNamespace(**{**vars(os), 'name': 'posix'})):
            result = yakala.uninstall(self.vault, self.state)
        self.assertEqual(result['status'], 'kaldirildi')
        self.assertTrue(setting.is_dir())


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

            def mainloop(self):
                for action, value in self.script:
                    if not self.alive:
                        break
                    if action == 'call':
                        value(self, focus_calls)
                    elif action == 'type':
                        self.entry.type(value)
                    elif action == 'key':
                        self.bound[value](types.SimpleNamespace(widget=self))
                    else:
                        self.seen.append((self.entry.get(), self.canvas.texts()))
                for _ in range(400):
                    if not (self.alive and self.timers):
                        break
                    handler, args = self.timers.pop(0)
                    handler(*args)

        fake = types.ModuleType('tkinter')
        fake.Tk = lambda: roots.append(TrackedRoot(script)) or roots[-1]
        fake.Canvas, fake.Entry, fake.PhotoImage, fake.TclError = pano.Canvas, TrackedEntry, pano.Photo, RuntimeError
        fake.Label, fake.StringVar = pano.Label, pano.StringVar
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

    def side_popup(self, script, launched, *, existing=None, found=None, **options):
        """run_popup with the setting on; `launched` are the processes Ctrl+F starts, `existing` the window a
        second Ctrl+F finds and focuses, `found` the one the watcher sees."""
        yakala.configure_recall_side(self.state, 'acik')
        with patch.object(yakala, '_focus_existing_recall', return_value=existing) as self.refocus, \
                patch.object(yakala, '_find_recall_window', return_value=found) as self.find, \
                patch.object(hatirla, 'launch', side_effect=launched) as self.launch:
            return self.run_popup(script, **options)

    def test_setting_off_on_windows_keeps_legacy_ctrl_f_and_no_activate_binding(self):
        for case, setup in (('missing-file', lambda: None),
                            ('explicit-kapali', lambda: yakala.configure_recall_side(self.state, 'kapali'))):
            with self.subTest(case=case):
                setup()
                with patch.object(yakala, '_focus_existing_recall',
                                  side_effect=AssertionError('must not refocus when off')), \
                        patch.object(hatirla, 'launch', return_value=True) as launch:
                    result, root, _ = self.run_popup([('key', '<Control-f>')], windows=True)
                self.assertEqual(result, {'status': 'hatirla'})
                launch.assert_called_once_with(self.vault, self.state)
                self.assertNotIn('<Activate>', root.bound)

    def test_setting_on_windows_keeps_capture_open_and_preserves_draft(self):
        result, root, _ = self.side_popup([('type', 'taslak not'), ('key', '<Control-f>'), ('look', None),
                                           ('key', '<Return>')], [process()])
        self.refocus.assert_not_called()
        self.launch.assert_called_once()
        self.assertTrue(self.launch.call_args.kwargs['return_process'])
        env = self.launch.call_args.kwargs['env']
        self.assertEqual({name: env[name] for name in BESIDE_YAKALA},
                         {**PLACE, 'BEYIN_HATIRLA_YAKALA_PID': str(os.getpid())})
        self.assertEqual(root.seen[0][0], 'taslak not')
        self.assertEqual(result['status'], 'yakalandi')
        self.assertIn('taslak not', yakala.find_card(self.vault, result['id'])['body'])

    def test_second_ctrl_f_focuses_existing_recall_without_launching_another(self):
        result, _root, _ = self.side_popup([('key', '<Control-f>'), ('key', '<Control-f>'), ('key', '<Escape>')],
                                           [process()], existing=888)
        self.refocus.assert_called_once_with(4321)
        self.launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_rapid_second_ctrl_f_while_hatirla_is_starting_does_not_spawn_duplicate(self):
        first = process()  # still starting, its window not yet visible
        result, _root, _ = self.side_popup([
            ('key', '<Control-f>'),
            ('key', '<Control-f>'),  # window not yet visible, process alive: must not launch again
            ('call', lambda _r, _f: self.assertEqual(self.launch.call_count, 1)),
            ('call', lambda _r, _f: setattr(first.poll, 'return_value', 0)),
            ('key', '<Control-f>'),  # exited: launches a fresh Hatırla
            ('key', '<Escape>'),
        ], [first, process(5432)])
        self.assertEqual((self.refocus.call_count, self.launch.call_count), (2, 2))
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_ctrl_f_after_hatirla_closed_while_its_sync_runs_opens_a_new_window(self):
        def window_comes_up(root, _focus):
            while root.timers:
                handler, args = root.timers.pop(0)
                handler(*args)
        result, _root, _ = self.side_popup([
            ('key', '<Control-f>'),
            ('call', window_comes_up),  # the watcher sees the first window
            ('key', '<Control-f>'),     # window gone, process still ends its sync: a new Hatırla opens
            ('key', '<Control-f>'),     # the new one is still starting: the first one's window does not count
            ('key', '<Escape>'),
        ], [process(), process(5432)], found=888)
        self.find.assert_called_with(4321)
        self.assertEqual([c.args[0] for c in self.refocus.call_args_list], [4321, 5432])
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_refused_focus_keeps_the_open_hatirla_instead_of_launching_another(self):
        user = user32({888: 4321}, SetForegroundWindow=0)  # Windows refuses the focus change
        proc, kept = process(), []
        focus, find = yakala._focus_existing_recall, yakala._find_recall_window

        def second_ctrl_f(root, _focus):
            vars(root).update(_recall_seen=True)  # past the startup grace
            self.refocus.side_effect = refused
            root.bound['<Control-f>'](types.SimpleNamespace(widget=root))
            kept.append((vars(root).get('_recall_process'), vars(root).get('_recall_pid')))

        def refused(pid):  # the real function; only its own user32 is replaced
            with with_user32(user), patch.object(yakala, '_find_recall_window', find):
                return focus(pid)
        result, _root, _ = self.side_popup([('key', '<Control-f>'), ('call', second_ctrl_f), ('key', '<Escape>')],
                                           [proc])
        user.SetForegroundWindow.assert_called_once_with(888)
        self.launch.assert_called_once()
        self.assertEqual(kept, [(proc, 4321)])
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_watcher_stops_with_the_process_after_the_grace_or_for_a_replaced_one(self):
        def checks(root):
            return [timer for timer in root.timers if getattr(timer[0], '__name__', '') == 'check']

        late = yakala.time.monotonic() + yakala.RECALL_STARTUP_GRACE + 1
        for case, poll, change, left, looked in (
                ('starting', None, lambda _root: contextlib.nullcontext(), 1, 1),
                ('exited', 0, lambda _root: contextlib.nullcontext(), 0, None),
                ('late', None, lambda _root: patch.object(yakala.time, 'monotonic', return_value=late), 0, 1),
                ('replaced', None, lambda root: patch.dict(vars(root), {'_recall_process': Mock()}), 0, 0)):
            seen = []

            def run_once(root, _focus):
                timer, = checks(root)
                root.timers.remove(timer)
                with change(root):
                    timer[0](*timer[1])
                seen.append(len(checks(root)))
            with self.subTest(case=case):
                self.side_popup([('key', '<Control-f>'), ('call', run_once), ('key', '<Escape>')], [process(poll=poll)])
                self.assertEqual(seen, [left])
                if looked is not None:
                    self.assertEqual(self.find.call_count, looked)

    def test_recall_starting_is_bounded_by_the_window_and_the_grace(self):
        started = {'_recall_process': process(), '_recall_started': 100.0}
        for state, now, starting in ((started, 101.0, True), (started, 100.0 + yakala.RECALL_STARTUP_GRACE, False),
                                     ({**started, '_recall_seen': True}, 101.0, False),
                                     ({**started, '_recall_process': process(poll=0)}, 101.0, False),
                                     ({'_recall_process': process()}, 101.0, False)):
            with self.subTest(state=state, now=now):
                self.assertIs(bool(yakala._recall_starting(state, now=now)), starting)

    def test_focus_existing_recall_verifies_pid_visibility_and_restores_minimized(self):
        # A window of another process, a hidden one of ours, then ours.
        user = user32({700: 9999, 701: 4321, 888: 4321}, hidden={701}, IsIconic=1)
        with with_user32(user):
            self.assertEqual(yakala._focus_existing_recall(4321), 888)
        user.ShowWindow.assert_called_once_with(888, 9)
        user.SetForegroundWindow.assert_called_once_with(888)

        # Foreign-only window or missing PID must never be focused.
        user = user32({700: 9999})
        with with_user32(user):
            self.assertIsNone(yakala._focus_existing_recall(4321))
            self.assertIsNone(yakala._focus_existing_recall(None))
        user.SetForegroundWindow.assert_not_called()

        # Windows may refuse the focus change; the window is still there, so it is still reported.
        user = user32({888: 4321}, SetForegroundWindow=0)
        with with_user32(user):
            self.assertEqual(yakala._focus_existing_recall(4321), 888)
            user.SetForegroundWindow.assert_called_once_with(888)
            user.ShowWindow.assert_not_called()  # restored only when minimized
            # The focus call itself failing says nothing about the window either.
            user.SetForegroundWindow.side_effect = OSError('focus')
            self.assertEqual(yakala._focus_existing_recall(4321), 888)
            user.FindWindowExW.side_effect = OSError('desktop')
            self.assertIsNone(yakala._focus_existing_recall(4321))

    def test_yakala_escape_closes_only_yakala_and_leaves_hatirla_untouched(self):
        with patch.object(yakala, '_win_escape_modified', return_value=False):
            result, root, _ = self.side_popup([('key', '<Control-f>'), ('key', '<Escape>')], [process()])
        self.launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})
        self.assertFalse(root.alive)
        self.assertFalse({'_recall_side_active', '_recall_process', '_recall_pid'} & set(vars(root)))

    def test_yakala_activate_bound_only_in_side_mode_and_refocuses_note_entry(self):
        focused = []

        def activate(root, focus_calls):
            for widget in (root, object()):  # a child widget's activation must not steal the focus
                before = len(focus_calls)
                root.bound['<Activate>'](types.SimpleNamespace(widget=widget))
                focused.append(len(focus_calls) - before)
        result, root, focus_calls = self.side_popup([
            ('call', lambda root, _f: self.assertNotIn('<Activate>', root.bound)),
            ('key', '<Control-f>'), ('call', activate), ('key', '<Escape>')], [process()])
        self.assertEqual(result, {'status': 'vazgecildi'})
        # After teardown a stale Activate event is a no-op.
        activate(root, focus_calls)
        self.assertEqual(focused, [1, 0, 0, 0])

    def test_non_windows_never_reads_side_setting_and_keeps_closing_capture(self):
        yakala.configure_recall_side(self.state, 'acik')
        for platform in ('darwin', 'linux'):
            with self.subTest(platform=platform), \
                    patch.object(yakala, 'read_recall_side', side_effect=AssertionError('must not read on ' + platform)), \
                    patch.object(hatirla, 'launch', return_value=True) as launch:
                result, root, _ = self.run_popup([('key', '<Control-f>')], windows=False, platform=platform)
            self.assertEqual(result, {'status': 'hatirla'})
            launch.assert_called_once_with(self.vault, self.state)
            self.assertNotIn('<Activate>', root.bound)


class EscapeGuardRecallScopeTest(unittest.TestCase):
    """Global Windows Esc hook treats only our verified Hatırla window as own."""

    def test_escape_scope_accepts_own_handles(self):
        self.assertIsNone(yakala._escape_scope(777, 42, 99, own={777}))
        self.assertEqual(yakala._escape_scope(42, 42, 99, own={777}), 'consume')
        self.assertEqual(yakala._escape_scope(50, 42, 99, own={777}), 'pass')

    def test_escape_own_windows_handles_none_preview_and_verifies_recall_pid(self):
        root = types.SimpleNamespace(_preview_windows=None, _recall_side_active=True, _recall_pid=4321)
        user = user32({700: 9999, 777: 4321})
        self.assertEqual(yakala._escape_own_windows(root, user), {777})
        user.reset_mock()
        off = types.SimpleNamespace(_preview_windows={5}, _recall_pid=4321)  # the setting is off: previews only
        self.assertEqual(yakala._escape_own_windows(off, user), {5})
        user.FindWindowExW.assert_not_called()

    def test_win_escape_guard_ignores_esc_only_for_our_verified_hatirla(self):
        esc = (ctypes.c_uint32 * 6)(0x1B, 0, 0, 0, 0, 0)
        for case, other_front, expected_return in (
            ('foreign-hatirla-passes-and-dismisses', 700, 73),
            ('source-window-consumes-and-dismisses', 42, 1),
        ):
            with self.subTest(case=case):
                user = user32({700: 9999, 777: 4321}, GetForegroundWindow=777, SetWindowsHookExW=100,
                              CallNextHookEx=73, GetAsyncKeyState=0)
                kernel, dismiss = Mock(**{'GetModuleHandleW.return_value': 1}), Mock()
                root = types.SimpleNamespace(after=Mock(), _recall_side_active=True, _recall_pid=4321)
                libraries = {'user32': user}
                with patch.object(ctypes, 'WinDLL', side_effect=lambda name, **_kw: libraries.get(name, kernel),
                                  create=True), \
                        patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
                    stop = yakala._win_escape_guard(root, 99, 42, dismiss)
                    callback = user.SetWindowsHookExW.call_args.args[1]
                    # Our verified Hatırla is in front: the hook passes Esc through and never dismisses Yakala.
                    self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), 73)
                    root.after.call_args.args[1]()
                    dismiss.assert_not_called()
                    # Another window titled Hatırla, or the source, dismisses Yakala.
                    user.GetForegroundWindow.return_value = other_front
                    self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), expected_return)
                    root.after.call_args.args[1]()
                    dismiss.assert_called_once()
                    stop()


class HatirlaWindowSideBySideTest(unittest.TestCase):
    """Hatırla side placement, vertical clamping, search refocus on Activate, and focus return on Esc."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hatirla-yaninda-win-')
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

    def place(self, anchor, work=(0, 0, 1920, 1040)):
        """Where Hatırla opens beside a 600-pixel wide Yakala at this x, y."""
        env = {**PLACE, 'BEYIN_HATIRLA_YANINDA': anchor + ',600,320'}
        _, geometries, _, win_place = self.run_hatirla(lambda w: w.root.destroy(), env=env, work=work)
        return geometries, [call.args[1:] for call in win_place.call_args_list]

    def test_places_right_then_left_then_default_and_handles_negative_monitor(self):
        screen, narrow = (0, 0, 1920, 1040), (0, 0, 900, 800)
        default = '+%d+%d' % yakala._popup_position(narrow, 600, 460)
        for case, anchor, work, expected in (('right', '200,180', screen, '+816+180'),
                                             ('left', '1200,180', screen, '+584+180'),
                                             ('neither', '150,180', narrow, default),
                                             ('bottom overflow', '200,760', screen, '+816+580'),
                                             # A truthy answer that is no tuple: the screen bounds are used.
                                             ('no monitor', '200,180', Mock(), '+816+180')):
            with self.subTest(case=case):
                self.assertEqual(self.place(anchor, work)[0][-1], expected)
        # Tk would read '-1084' as a distance from the right edge: signed coordinates go through _win_place.
        self.assertEqual(self.place('-1700,180', (-1920, 0, 0, 1040)), (['+0+0'], [(-1084, 180)]))

    def test_side_position_clamps_vertical_coordinates_to_work_area(self):
        # Bottom overflow: ay=760 on 1040px work area clamps to bottom - 460 = 580.
        self.assertEqual(hatirla._side_position((200, 760, 600, 320), (0, 0, 1920, 1040), 600), (816, 580))
        # Top underflow (dragged above top edge or top taskbar): clamps to work.top.
        self.assertEqual(hatirla._side_position((200, -40, 600, 320), (0, 0, 1920, 1040), 600), (816, 0))
        self.assertEqual(hatirla._side_position((1200, 10, 600, 320), (0, 40, 1920, 1080), 600), (584, 40))
        # Short monitor (height < 460): pins to work.top so title bar stays visible.
        self.assertEqual(hatirla._side_position((200, 120, 600, 200), (0, 0, 1920, 400), 600), (816, 0))
        # Stacked top monitor with negative Y coordinates.
        self.assertEqual(hatirla._side_position((200, -200, 600, 320), (0, -1080, 1920, -40), 600), (816, -500))

    def test_non_windows_ignores_side_env_vars(self):
        _, geo, _, _ = self.run_hatirla(lambda w: w.root.destroy(), env=BESIDE_YAKALA, windows=False)
        self.assertEqual(geo[-1], '+%d+%d' % yakala._popup_position((0, 0, 1920, 1040), 600, 460))

    def closed(self, close, env, user=None):
        """Close the window this way: the windows that got the focus back."""
        with with_user32(user or user32({555: 1234})), \
                patch.object(yakala, '_win_focus', return_value=True) as focus:
            scripted, _, _, _ = self.run_hatirla(close, env=env)
        self.assertFalse(scripted.alive)
        return [call.args[0] for call in focus.call_args_list]

    def test_every_way_out_returns_focus_to_yakala_only_beside_it(self):
        found = {'id': 'a', 'kaynak': 'a.md', 'surum': 'h' * 64, 'revizyon': 1, 'ozel': False,
                 'baslik': 'a', 'kaynak_satiri': 'a', 'ozet': 'a', 'alinti': 'metin a'}

        def copy_then_close(w):
            w.type('karar')
            w.key('<Return>')
            self.assertTrue(w.idle(lambda: w.widget(w.Listbox).chosen == (0,)))
            w.key('<Return>')  # Kopyala
            self.assertTrue(w.idle(lambda: not w.alive))
        ways = {'Esc': lambda w: w.key('<Escape>'), 'Kopyala': copy_then_close,
                'close button': lambda w: w.label('×').handlers['<Button-1>'](None),
                'Alt+F4': lambda w: w.root.protocols['WM_DELETE_WINDOW']()}
        for way, close in ways.items():
            for env, expected in ((BESIDE_YAKALA, [555]), ({}, [])):
                with self.subTest(way=way, env=env), \
                        patch.object(hatirla, 'search', return_value={'status': 'tamam', 'sonuclar': [found]}), \
                        patch.object(hatirla, 'copy', return_value={'status': 'kopyalandi'}) as copy:
                    self.assertEqual(self.closed(close, env), expected)
                    self.assertEqual(copy.call_count, 1 if way == 'Kopyala' else 0)

    def test_hatirla_escape_returns_focus_only_for_verified_visible_yakala_window(self):
        for case, user, env in (('hidden', user32({555: 1234}, hidden={555}), BESIDE_YAKALA),
                                ('minimized', user32({555: 1234}, IsIconic=1), BESIDE_YAKALA),
                                ('recycled handle', user32({555: 9999}), BESIDE_YAKALA),
                                ('wrong class', user32({555: 1234}, cls='Notepad'), BESIDE_YAKALA),
                                ('no process id', user32({555: 1234}), PLACE)):
            with self.subTest(case=case):
                self.assertEqual(self.closed(lambda w: w.key('<Escape>'), env, user), [])

    def test_side_window_keeps_the_custom_title_row_and_frame_on_every_monitor(self):
        for anchor, work in (('200,180,600,320', (0, 0, 1920, 1040)), ('-1700,180,600,320', (-1920, 0, 0, 1040))):
            seen = {}

            def look(w):
                seen['title'] = w.label('✻  Hatırla').master
                seen['close'] = w.label('×').master
                w.root.destroy()
            with self.subTest(anchor=anchor):
                scripted, _, _, _ = self.run_hatirla(look, env={**PLACE, 'BEYIN_HATIRLA_YANINDA': anchor}, work=work)
                self.assertIs(seen['title'], seen['close'])

    def test_hatirla_activate_bound_only_in_side_mode(self):
        def standalone(w):  # the list keeps its focus
            self.assertNotIn('<Activate>', w.root.handlers)
            w.root.destroy()
        self.run_hatirla(standalone)

        def beside(w):
            activate = w.root.handlers['<Activate>']
            activate(types.SimpleNamespace(widget=w.root))
            activate(types.SimpleNamespace(widget=object()))  # a child's event does not take the list's focus
            # Read once; a child process never inherits the place.
            self.assertEqual([name for name in os.environ if name.startswith('BEYIN_HATIRLA_YA')], [])
            w.root.destroy()
        focus_calls = self.run_hatirla(beside, env=PLACE)[2]
        self.assertEqual(len(focus_calls), 2)  # opening, then the one <Activate> of the window itself

    def test_launch_passes_extra_env_and_optional_return_process(self):
        (self.vault / 'beyin.py').write_text('', encoding='utf-8')
        popen = Mock(return_value=process())
        self.assertIs(hatirla.launch(self.vault, self.state, popen=popen), True)
        self.assertNotIn('env', popen.call_args.kwargs)
        self.assertIs(hatirla.launch(self.vault, self.state, popen=popen, env=PLACE, return_process=True),
                      popen.return_value)
        self.assertLessEqual(PLACE.items(), popen.call_args.kwargs['env'].items())


class SideBySideRollbackTest(unittest.TestCase):
    """Rollback safety: fixed baseline tag and strict readers work unchanged with yakala-hatirla.json present."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hatirla-yaninda-rollback-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        env = {**isolated_env(self.base / 'home'), 'GIT_OPTIONAL_LOCKS': '0'}
        env['PATH'] = os.environ.get('PATH', env['PATH'])  # Git for Windows need not be on the system PATH.
        guard = patch.dict(os.environ, env, clear=True)
        guard.start()
        self.addCleanup(guard.stop)

    def test_setting_never_touches_vault_preferences_or_exclusions_or_yakala_schema(self):
        yakala.configure_recall_side(self.state, 'acik')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(preferences.read(self.vault), preferences.validate({}))
        self.assertEqual(exclusions.read_exclusions(self.vault), [])
        self.assertEqual(yakala.status(self.vault, self.state)['status'], 'tamam')
        yakala.install(self.vault, self.state, hotkey=False)
        saved = json.loads((self.state / 'yakala.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['schema'], 1)
        self.assertNotIn('yaninda', saved)
        self.assertEqual(yakala.status(self.vault, self.state)['status'], 'tamam')

    def test_v3_21_0_ignores_yakala_hatirla_json_and_keeps_legacy_ctrl_f_behavior(self):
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
            '     patch.object(y, "_style_mac"), \\',
            '     patch.object(y, "_win_dpi"), patch.object(y, "_win_managed_chrome"), patch.object(y, "_win_place"), \\',
            '     patch.object(y, "_win_hwnd", return_value=11), patch.object(y, "_win_monitor", return_value=(0,0,1920,1040)), \\',
            '     patch.object(y, "_win_focus", return_value=True), patch.object(y, "_win_escape_guard"), \\',
            '     patch.object(h, "launch", return_value=True) as launch:',
            '    res = y.popup(vault, None, state=state)',
            'assert res == {"status": "hatirla"}, res',
            'assert launch.call_count == 1',
        ])
        result = subprocess.run([sys.executable, '-c', probe, str(old), str(self.vault), str(self.state)],
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
