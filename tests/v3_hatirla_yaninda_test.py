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
from v3_package_helpers import isolated_env  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402

ROLLBACK_BASELINE = 'v3.21.0'


def _fake_pid_setter(mapping):
    """Build a fake GetWindowThreadProcessId(hwnd, byref(c_uint32)) side_effect."""
    def _set_pid(hwnd, out_ptr):
        pid = mapping.get(hwnd, 0)
        ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_uint32))[0] = pid
        return 1 if pid else 0
    return _set_pid


def _fake_class_setter(mapping):
    """Build a fake GetClassNameW(hwnd, buf, size) side_effect."""
    def _set_class(hwnd, buf, _size):
        name = mapping.get(hwnd, '')
        buf.value = name
        return len(name)
    return _set_class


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
            ('schema-bool-true', json.dumps({'schema': True, 'yaninda': True}).encode('utf-8')),
            ('schema-float-one', json.dumps({'schema': 1.0, 'yaninda': True}).encode('utf-8')),
            ('missing-schema', json.dumps({'yaninda': True}).encode('utf-8')),
            ('false', json.dumps({'schema': 1, 'yaninda': False}).encode('utf-8')),
            ('string-true', json.dumps({'schema': 1, 'yaninda': 'true'}).encode('utf-8')),
            ('int-one', json.dumps({'schema': 1, 'yaninda': 1}).encode('utf-8')),
            ('oversized', (json.dumps({'schema': 1, 'yaninda': True}) + ' ' * 5000).encode('utf-8')),
            ('excessive-nesting', b'[' * 1500 + b']' * 1500),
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

    def test_read_setting_rechecks_byte_limit_after_stat(self):
        path = self.state / 'yakala-hatirla.json'
        payload = b'{"schema": 1, "yaninda": true}'
        path.write_bytes(payload)
        before = path.lstat()
        path.write_bytes(payload.ljust(4097, b' '))
        with patch.object(type(path), 'lstat', return_value=before):
            self.assertFalse(yakala.read_recall_side(self.state))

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
        env = isolated_env(self.base / 'home')
        install_res = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault), '--state', str(self.state)],
            capture_output=True, text=True, encoding='utf-8', env=env, timeout=60,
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
                capture_output=True, text=True, encoding='utf-8', env=env, timeout=30,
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

    def test_uninstall_removes_setting_when_owned_and_preserves_foreign_or_unowned_state(self):
        for folder in (self.base / 'p', self.base / 's', self.base / 'u'):
            folder.mkdir(exist_ok=True)
        nt_os = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})

        # 1. Owner matches this vault: uninstall deletes both yakala.json and yakala-hatirla.json.
        self.run_main('hatirla-yaninda', 'acik')
        setting = self.state / 'yakala-hatirla.json'
        self.assertTrue(setting.is_file())
        (self.state / 'yakala.json').write_text(
            json.dumps({'schema': 1, 'vault': str(self.vault)}), encoding='utf-8')
        with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            done = yakala.uninstall(self.vault, self.state)
        self.assertEqual(done['status'], 'kaldirildi')
        self.assertIn('yakala-hatirla.json', done['kaldirilan'])
        self.assertFalse(setting.exists())

        # 2. Windows foreign-owner state folder: uninstall keeps yakala-hatirla.json just like yakala.json.
        other_vault = self.base / 'other-vault'
        other_vault.mkdir()
        self.run_main('hatirla-yaninda', 'acik')
        (self.state / 'yakala.json').write_text(
            json.dumps({'schema': 1, 'vault': str(other_vault)}), encoding='utf-8')
        with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            partial = yakala.uninstall(self.vault, self.state)
        self.assertEqual(partial['status'], 'kismen_kaldirildi')
        self.assertTrue(setting.is_file())

        # 3. Windows custom --state without yakala.json: ownership unverified, so shared-state guard preserves it.
        (self.state / 'yakala.json').unlink()
        with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            unowned = yakala.uninstall(self.vault, self.state)
        self.assertEqual(unowned['status'], 'kismen_kaldirildi')
        self.assertTrue(setting.is_file())

        # 4. Windows default state folder without yakala.json: owned by this vault, so uninstall deletes it.
        with patch.object(yakala, 'os', nt_os), patch.object(yakala.sys, 'platform', 'win32'), \
                patch.object(yakala, 'default_state', return_value=self.state), \
                patch.object(yakala, '_windows_stop_listener'), \
                patch.object(yakala, '_windows_dirs', return_value=(self.base / 'p', self.base / 's', self.base / 'u')):
            default_done = yakala.uninstall(self.vault, self.state)
        self.assertEqual(default_done['status'], 'kaldirildi')
        self.assertIn('yakala-hatirla.json', default_done['kaldirilan'])
        self.assertFalse(setting.exists())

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
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        with patch.object(yakala, '_focus_existing_recall', return_value=None) as refocus, \
                patch.object(hatirla, 'launch', return_value=proc) as launch:
            result, root, _ = self.run_popup([
                ('type', 'taslak not'),
                ('key', '<Control-f>'),
                ('look', None),
                ('key', '<Return>'),
            ], windows=True, geometry=(200, 180, 600, 320), hwnd=555)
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

    def test_second_ctrl_f_focuses_existing_recall_without_launching_another(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        with patch.object(yakala, '_focus_existing_recall', return_value=888) as refocus, \
                patch.object(hatirla, 'launch', return_value=proc) as launch:
            result, _root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('key', '<Control-f>'),
                ('key', '<Escape>'),
            ], windows=True)
        refocus.assert_called_once_with(4321)
        launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_rapid_second_ctrl_f_while_hatirla_is_starting_does_not_spawn_duplicate(self):
        yakala.configure_recall_side(self.state, 'acik')
        first_proc = Mock(pid=4321)
        first_proc.poll.return_value = None  # still starting, Tk window not yet visible
        second_proc = Mock(pid=5432)
        second_proc.poll.return_value = None
        with patch.object(yakala, '_focus_existing_recall', return_value=None) as refocus, \
                patch.object(hatirla, 'launch', side_effect=[first_proc, second_proc]) as launch:
            result, _root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('key', '<Control-f>'),  # window not yet visible, process alive -> must not launch again
                ('call', lambda _r, _f: setattr(first_proc.poll, 'return_value', 0)),  # first exited
                ('key', '<Control-f>'),  # exited -> launches a fresh Hatırla
                ('key', '<Escape>'),
            ], windows=True)
        self.assertEqual(refocus.call_count, 2)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_ctrl_f_after_hatirla_closed_while_its_sync_runs_opens_a_new_window(self):
        yakala.configure_recall_side(self.state, 'acik')
        syncing = Mock(pid=4321)
        syncing.poll.return_value = None  # Esc destroyed the window; the process still finishes its sync
        fresh = Mock(pid=5432)
        fresh.poll.return_value = None

        def window_comes_up(root, _focus):
            while root.timers:
                handler, args = root.timers.pop(0)
                handler(*args)
        with patch.object(yakala, '_focus_existing_recall', return_value=None) as refocus, \
                patch.object(yakala, '_find_recall_window', return_value=888) as find, \
                patch.object(hatirla, 'launch', side_effect=[syncing, fresh]) as launch:
            result, root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('call', window_comes_up),  # the watcher sees the first window
                ('key', '<Control-f>'),     # window gone, process alive: a new Hatırla opens
                ('look', None),
                ('key', '<Control-f>'),     # the new one is still starting: the first one's window does not count
                ('key', '<Escape>'),
            ], windows=True)
        find.assert_called_with(4321)
        self.assertEqual([c.args[0] for c in refocus.call_args_list], [4321, 5432])
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_refused_focus_keeps_the_open_hatirla_instead_of_launching_another(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        user = Mock()
        user.FindWindowExW.side_effect = lambda _parent, prev, _cls, _title: 0 if prev else 888
        user.IsWindowVisible.return_value = 1
        user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({888: 4321})
        user.IsIconic.return_value = 0
        user.SetForegroundWindow.return_value = 0  # Windows refuses the focus change
        kept, focus = [], yakala._focus_existing_recall

        def refused(pid):  # the real function; only its own user32 is replaced
            with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
                return focus(pid)
        with patch.object(yakala, '_focus_existing_recall', side_effect=refused), \
                patch.object(hatirla, 'launch', return_value=proc) as launch:
            result, _root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('call', lambda root, _f: vars(root).update(_recall_seen=True)),  # past the startup grace
                ('key', '<Control-f>'),
                ('call', lambda root, _f: kept.append((vars(root).get('_recall_process'), vars(root).get('_recall_pid')))),
                ('key', '<Escape>'),
            ], windows=True)
        user.SetForegroundWindow.assert_called_once_with(888)
        launch.assert_called_once()
        self.assertEqual(kept, [(proc, 4321)])
        self.assertEqual(result, {'status': 'vazgecildi'})

    def test_watcher_stops_once_the_window_is_seen_or_the_process_ends(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = 0  # exited before showing a window
        checks = []

        def watchers(root):
            return [timer for timer in root.timers if getattr(timer[0], '__name__', '') == 'check']

        def run_once(root, _focus):
            checks.append(len(watchers(root)))
            timer = watchers(root)[0]
            root.timers.remove(timer)
            timer[0](*timer[1])
            checks.append(len(watchers(root)))
        with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                patch.object(yakala, '_find_recall_window', return_value=None), \
                patch.object(hatirla, 'launch', return_value=proc):
            self.run_popup([('key', '<Control-f>'), ('call', run_once), ('key', '<Escape>')], windows=True)
        self.assertEqual(checks, [1, 0])  # no window and no process: nothing is rescheduled

    def test_watcher_gives_up_after_the_grace_and_for_a_replaced_process(self):
        yakala.configure_recall_side(self.state, 'acik')

        def after_first_check(change):
            proc, left = Mock(pid=4321), []
            proc.poll.return_value = None  # alive, its window never comes up

            def run_once(root, _focus):
                timer = next(t for t in root.timers if getattr(t[0], '__name__', '') == 'check')
                root.timers.remove(timer)
                with change(root):
                    timer[0](*timer[1])
                left.extend(t for t in root.timers if getattr(t[0], '__name__', '') == 'check')
            with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                    patch.object(yakala, '_find_recall_window', return_value=None) as find, \
                    patch.object(hatirla, 'launch', return_value=proc):
                self.run_popup([('key', '<Control-f>'), ('call', run_once), ('key', '<Escape>')], windows=True)
            return len(left), find.call_count
        late = yakala.time.monotonic() + yakala.RECALL_STARTUP_GRACE + 1
        self.assertEqual(after_first_check(lambda _root: contextlib.nullcontext()), (1, 1))
        self.assertEqual(after_first_check(lambda _root: patch.object(yakala.time, 'monotonic', return_value=late)), (0, 1))
        self.assertEqual(after_first_check(lambda root: patch.dict(vars(root), {'_recall_process': Mock()})), (0, 0))

    def test_recall_starting_is_bounded_by_the_window_and_the_grace(self):
        alive, ended = Mock(), Mock()
        alive.poll.return_value, ended.poll.return_value = None, 0
        grace = yakala.RECALL_STARTUP_GRACE
        self.assertTrue(yakala._recall_starting({'_recall_process': alive, '_recall_started': 100.0}, now=101.0))
        self.assertFalse(yakala._recall_starting({'_recall_process': alive, '_recall_started': 100.0}, now=100.0 + grace))
        self.assertFalse(yakala._recall_starting(
            {'_recall_process': alive, '_recall_started': 100.0, '_recall_seen': True}, now=101.0))
        self.assertFalse(yakala._recall_starting({'_recall_process': ended, '_recall_started': 100.0}, now=101.0))
        self.assertFalse(yakala._recall_starting({'_recall_process': alive}, now=101.0))

    def test_focus_existing_recall_verifies_pid_visibility_and_restores_minimized(self):
        user = Mock()
        # Z-order has: 700 (foreign PID), 701 (hidden/withdrawn our PID), 888 (visible our PID), then 0.
        user.FindWindowExW.side_effect = [700, 701, 888, 0]
        user.IsWindowVisible.side_effect = lambda h: 0 if h == 701 else 1
        user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({700: 9999, 701: 4321, 888: 4321})
        user.IsIconic.return_value = 1
        user.SetForegroundWindow.return_value = 1
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True):
            self.assertEqual(yakala._focus_existing_recall(4321), 888)
        user.ShowWindow.assert_called_once_with(888, 9)
        user.SetForegroundWindow.assert_called_once_with(888)

        # Foreign-only window or missing PID must never be focused.
        user_foreign = Mock()
        user_foreign.FindWindowExW.side_effect = [700, 0]
        user_foreign.IsWindowVisible.return_value = 1
        user_foreign.GetWindowThreadProcessId.side_effect = _fake_pid_setter({700: 9999})
        with patch.object(ctypes, 'WinDLL', return_value=user_foreign, create=True):
            self.assertIsNone(yakala._focus_existing_recall(4321))
            self.assertIsNone(yakala._focus_existing_recall(None))
        user_foreign.SetForegroundWindow.assert_not_called()

        # Windows may refuse the focus change; the window is still there, so it is still reported.
        user_denied = Mock()
        user_denied.FindWindowExW.side_effect = [888, 0]
        user_denied.IsWindowVisible.return_value = 1
        user_denied.GetWindowThreadProcessId.side_effect = _fake_pid_setter({888: 4321})
        user_denied.IsIconic.return_value = 0
        user_denied.SetForegroundWindow.return_value = 0
        with patch.object(ctypes, 'WinDLL', return_value=user_denied, create=True):
            self.assertEqual(yakala._focus_existing_recall(4321), 888)
        user_denied.SetForegroundWindow.assert_called_once_with(888)
        user_denied.ShowWindow.assert_not_called()  # restored only when minimized

        # The focus call itself failing says nothing about the window either.
        user_denied.FindWindowExW.side_effect = [888, 0]
        user_denied.SetForegroundWindow.side_effect = OSError('focus')
        with patch.object(ctypes, 'WinDLL', return_value=user_denied, create=True):
            self.assertEqual(yakala._focus_existing_recall(4321), 888)

    def test_yakala_escape_closes_only_yakala_and_leaves_hatirla_untouched(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                patch.object(hatirla, 'launch', return_value=proc) as launch, \
                patch.object(yakala, '_win_escape_modified', return_value=False):
            result, root, _ = self.run_popup([
                ('key', '<Control-f>'),
                ('key', '<Escape>'),
            ], windows=True)
        launch.assert_called_once()
        self.assertEqual(result, {'status': 'vazgecildi'})
        self.assertFalse(root.alive)
        self.assertNotIn('_recall_side_active', vars(root))
        self.assertNotIn('_recall_process', vars(root))
        self.assertNotIn('_recall_pid', vars(root))

    def test_yakala_activate_bound_only_in_side_mode_and_refocuses_note_entry(self):
        yakala.configure_recall_side(self.state, 'acik')
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        seen = {}

        def check_before_ctrl_f(root, _focus_calls):
            seen['bound_before'] = '<Activate>' in root.bound

        def fire_activate_while_open(root, focus_calls):
            seen['bound_after'] = '<Activate>' in root.bound
            before = len(focus_calls)
            root.bound['<Activate>'](types.SimpleNamespace(widget=root))
            seen['focused_root'] = len(focus_calls) - before
            # Child widget activation must not steal focus.
            root.bound['<Activate>'](types.SimpleNamespace(widget=object()))
            seen['focused_child'] = len(focus_calls) - before

        with patch.object(yakala, '_focus_existing_recall', return_value=None), \
                patch.object(hatirla, 'launch', return_value=proc):
            result, root, focus_calls = self.run_popup([
                ('call', check_before_ctrl_f),
                ('key', '<Control-f>'),
                ('call', fire_activate_while_open),
                ('key', '<Escape>'),
            ], windows=True)
        self.assertEqual(result, {'status': 'vazgecildi'})
        self.assertFalse(seen['bound_before'])
        self.assertTrue(seen['bound_after'])
        self.assertEqual(seen['focused_root'], 1)
        self.assertEqual(seen['focused_child'], 1)
        # After teardown, _recall_side_active is cleared so a stale Activate event is a no-op.
        after_close = len(focus_calls)
        root.bound['<Activate>'](types.SimpleNamespace(widget=root))
        self.assertEqual(len(focus_calls), after_close)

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
        user = Mock()
        user.FindWindowExW.side_effect = [700, 777, 0]
        user.IsWindowVisible.return_value = 1
        user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({700: 9999, 777: 4321})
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
                user, kernel, dismiss = Mock(), Mock(), Mock()
                root = types.SimpleNamespace(after=Mock(), _recall_side_active=True, _recall_pid=4321)
                user.FindWindowExW.side_effect = lambda _p, prev, _c, _t: {None: 700, 700: 777}.get(prev, 0)
                user.IsWindowVisible.return_value = 1
                user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({700: 9999, 777: 4321})
                user.GetForegroundWindow.return_value = 777
                user.SetWindowsHookExW.return_value = 100
                user.CallNextHookEx.return_value = 73
                user.GetAsyncKeyState.return_value = 0
                kernel.GetModuleHandleW.return_value = 1
                with patch.object(ctypes, 'WinDLL', side_effect=lambda name, **_kw: user if name == 'user32' else kernel, create=True), \
                        patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
                    stop = yakala._win_escape_guard(root, 99, 42, dismiss)
                    callback = user.SetWindowsHookExW.call_args.args[1]
                    # Our verified Hatırla (777, PID 4321) is foreground: hook passes Esc through and never dismisses Yakala.
                    self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), 73)
                    root.after.call_args.args[1]()
                    dismiss.assert_not_called()
                    # Switching foreground to a foreign "Hatırla" (700, PID 9999) or source (42) dismisses Yakala.
                    user.GetForegroundWindow.return_value = other_front
                    self.assertEqual(callback(0, 0x100, ctypes.addressof(esc)), expected_return)
                    root.after.call_args.args[1]()
                    dismiss.assert_called_once()
                    stop()


class HatirlaWindowSideBySideTest(unittest.TestCase):
    """Hatırla side placement, vertical clamping, search refocus on Activate, and focus return on Esc."""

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
        self.assertEqual(_geo_neg, ['+0+0'])  # Tk would read '-1084' as a distance from the right edge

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
        # End-to-end window placement clamps bottom overflow.
        _, geo, _, _ = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '200,760,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=(0, 0, 1920, 1040),
        )
        self.assertEqual(geo[-1], '+816+580')

    def test_non_tuple_win_monitor_falls_back_to_screen_bounds(self):
        _, geo, _, _ = self.run_hatirla(
            lambda w: w.root.destroy(),
            env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            work=Mock(),  # truthy non-tuple must not crash _popup_bounds
        )
        self.assertEqual(geo[-1], '+816+180')

    def test_non_windows_ignores_side_env_vars(self):
        env = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555',
               'BEYIN_HATIRLA_YAKALA_PID': '1234'}
        _, geo, _, _ = self.run_hatirla(lambda w: w.root.destroy(), env=env, windows=False, work=(0, 0, 1920, 1040))
        expected_x, expected_top = yakala._popup_position((0, 0, 1920, 1040), 600, 460)
        self.assertEqual(geo[-1], '+%d+%d' % (expected_x, expected_top))

    def test_hatirla_escape_returns_focus_only_for_verified_visible_yakala_window(self):
        base_env = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555',
                    'BEYIN_HATIRLA_YAKALA_PID': '1234'}

        def make_user(*, is_window=1, visible=1, iconic=0, pid=1234, cls='TkTopLevel'):
            user = Mock()
            user.IsWindow.return_value = is_window
            user.IsWindowVisible.return_value = visible
            user.IsIconic.return_value = iconic
            user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({555: pid})
            user.GetClassNameW.side_effect = _fake_class_setter({555: cls})
            return user

        # Matching visible non-minimized TkTopLevel owned by Yakala PID -> focus returns.
        with patch.object(ctypes, 'WinDLL', return_value=make_user(), create=True), \
                patch.object(yakala, '_win_focus', return_value=True) as focus:
            scripted, _, _, _ = self.run_hatirla(lambda w: w.key('<Escape>'), env=base_env)
        self.assertFalse(scripted.alive)
        focus.assert_called_once_with(555)

        # Hidden, minimized, wrong PID (recycled HWND), wrong class, or missing PID -> must NOT focus.
        for label, user, env in (
            ('hidden', make_user(visible=0), base_env),
            ('minimized', make_user(iconic=1), base_env),
            ('recycled-pid', make_user(pid=9999), base_env),
            ('wrong-class', make_user(cls='Notepad'), base_env),
            ('missing-pid-env', make_user(), {'BEYIN_HATIRLA_YANINDA': '200,180,600,320',
                                              'BEYIN_HATIRLA_YAKALA_HWND': '555'}),
        ):
            with self.subTest(case=label), \
                    patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                    patch.object(yakala, '_win_focus', return_value=True) as focus:
                self.run_hatirla(lambda w: w.key('<Escape>'), env=env)
            focus.assert_not_called()

    def test_drawn_close_button_and_alt_f4_return_focus_to_yakala_like_esc(self):
        side_env = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555',
                    'BEYIN_HATIRLA_YAKALA_PID': '1234'}
        user = Mock()
        user.IsWindow.return_value, user.IsWindowVisible.return_value, user.IsIconic.return_value = 1, 1, 0
        user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({555: 1234})
        user.GetClassNameW.side_effect = _fake_class_setter({555: 'TkTopLevel'})
        ways = {'close button': lambda w: w.label('×').handlers['<Button-1>'](None),
                'Alt+F4': lambda w: w.root.protocols['WM_DELETE_WINDOW']()}
        for way, close in ways.items():
            for mode, env, expected in (('beside Yakala', side_env, [555]), ('standalone', {}, [])):
                with self.subTest(way=way, mode=mode), \
                        patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                        patch.object(yakala, '_win_focus', return_value=True) as focus:
                    scripted, _, _, _ = self.run_hatirla(close, env=env)
                self.assertFalse(scripted.alive)
                self.assertEqual([c.args[0] for c in focus.call_args_list], expected)

    def test_side_window_keeps_the_custom_title_row_and_frame_on_every_monitor(self):
        for anchor, work in (('200,180,600,320', (0, 0, 1920, 1040)), ('-1700,180,600,320', (-1920, 0, 0, 1040))):
            seen = {}

            def look(w):
                seen['title'] = w.label('✻  Hatırla').master
                seen['close'] = w.label('×').master
                w.root.destroy()
            with self.subTest(anchor=anchor):
                scripted, _, _, _ = self.run_hatirla(
                    look, env={'BEYIN_HATIRLA_YANINDA': anchor, 'BEYIN_HATIRLA_YAKALA_HWND': '555'}, work=work)
                self.chrome.assert_called_once_with(scripted.root)
                self.assertIs(seen['title'], seen['close'])

    def test_copy_returns_focus_to_yakala_like_esc(self):
        side_env = {'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555',
                    'BEYIN_HATIRLA_YAKALA_PID': '1234'}
        found = {'id': 'a', 'kaynak': 'a.md', 'surum': 'h' * 64, 'revizyon': 1, 'ozel': False,
                 'baslik': 'a', 'kaynak_satiri': 'a', 'ozet': 'a', 'alinti': 'metin a'}
        user = Mock()
        user.IsWindow.return_value, user.IsWindowVisible.return_value, user.IsIconic.return_value = 1, 1, 0
        user.GetWindowThreadProcessId.side_effect = _fake_pid_setter({555: 1234})
        user.GetClassNameW.side_effect = _fake_class_setter({555: 'TkTopLevel'})

        def copy_then_close(w):
            w.type('karar')
            w.key('<Return>')
            self.assertTrue(w.idle(lambda: w.widget(w.Listbox).chosen == (0,)))
            w.key('<Return>')  # Kopyala
            self.assertTrue(w.idle(lambda: not w.alive))
        for label, env, expected in (('beside Yakala', side_env, [555]), ('standalone', {}, [])):
            with self.subTest(case=label), \
                    patch.object(hatirla, 'search', return_value={'status': 'tamam', 'sonuclar': [found]}), \
                    patch.object(hatirla, 'copy', return_value={'status': 'kopyalandi'}) as copy, \
                    patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                    patch.object(yakala, '_win_focus', return_value=True) as focus:
                self.run_hatirla(copy_then_close, env=env)
            copy.assert_called_once()
            self.assertEqual([c.args[0] for c in focus.call_args_list], expected)

    def test_hatirla_activate_bound_only_in_side_mode(self):
        # Default / standalone launch on Windows must NOT bind <Activate> (keeps Listbox focus intact).
        standalone_seen = {}

        def check_standalone(w):
            standalone_seen['has_activate'] = '<Activate>' in w.root.handlers
            w.root.destroy()

        self.run_hatirla(check_standalone, windows=True)
        self.assertFalse(standalone_seen['has_activate'])

        # Side-by-side launch binds <Activate> and returns focus to the search entry.
        side_seen = {}

        def check_side(w):
            side_seen['has_activate'] = '<Activate>' in w.root.handlers
            activate = w.root.handlers['<Activate>']
            activate(types.SimpleNamespace(widget=w.root))
            activate(types.SimpleNamespace(widget=object()))  # a child's event does not take the list's focus
            side_seen['environment'] = [name for name in os.environ if name.startswith('BEYIN_HATIRLA_YA')]
            w.root.destroy()

        _, _, focus_calls, _ = self.run_hatirla(
            check_side,
            env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            windows=True,
        )
        self.assertTrue(side_seen['has_activate'])
        self.assertEqual(side_seen['environment'], [])  # read once; a child process never inherits the place
        self.assertEqual(len(focus_calls), 2)  # opening, then the one <Activate> of the window itself

    def test_launch_passes_extra_env_and_optional_return_process(self):
        started = []
        fake_proc = Mock(pid=7777)
        (self.vault / 'beyin.py').write_text('', encoding='utf-8')
        # Backwards-compatible default returns bool True.
        res_default = hatirla.launch(self.vault, self.state, popen=lambda argv, **opt: (started.append((argv, opt)), fake_proc)[1])
        self.assertIs(res_default, True)
        self.assertNotIn('env', started[-1][1])
        # return_process=True returns the started process object and forwards env.
        res_proc = hatirla.launch(
            self.vault, self.state,
            popen=lambda argv, **opt: (started.append((argv, opt)), fake_proc)[1],
            env={'BEYIN_HATIRLA_YANINDA': '200,180,600,320', 'BEYIN_HATIRLA_YAKALA_HWND': '555'},
            return_process=True,
        )
        self.assertIs(res_proc, fake_proc)
        self.assertEqual(started[-1][1]['env']['BEYIN_HATIRLA_YANINDA'], '200,180,600,320')
        self.assertEqual(started[-1][1]['env']['BEYIN_HATIRLA_YAKALA_HWND'], '555')


class SideBySideRollbackTest(unittest.TestCase):
    """Rollback safety: fixed baseline tag and strict readers work unchanged with yakala-hatirla.json present."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-yaninda-rollback-')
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
