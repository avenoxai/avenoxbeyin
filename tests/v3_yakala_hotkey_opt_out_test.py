from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from types import SimpleNamespace

from v3_yakala_helpers import YakalaCase, yakala

class HotkeyOptOut:
    def setUp(self):
        super().setUp()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.calls = []
        def record(name, args):
            self.calls.append([name, *map(str, args)])
            return SimpleNamespace(args=args, pid=1, poll=lambda: None, returncode=0, stdout=b'state = running', stderr=b'')
        self.start(
            patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), APPDATA=str(self.home / 'AppData'),
                       XDG_DATA_HOME=str(self.home / 'data'), XDG_CURRENT_DESKTOP='KDE'),
            patch.object(sys, 'platform', self.platform),
            patch.multiple(yakala.subprocess, run=lambda args, **kw: record('run', args),
                           Popen=lambda args, **kw: record('Popen', args)),
            patch.multiple(yakala,
                           _launch_agent=lambda: self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist'),
                           _launch_log=lambda: self.home / 'Logs/beyin-yakala.log',
                           _bootstrap_with_retry=lambda *args, **kw: record('bootstrap', args),
                           _listener_ok=lambda *a, **kw: True, mac_hotkey=lambda spec: (11, 0x1800, 'Ctrl+Alt+B'),
                           _linux_hotkey_install=self._linux_hotkey, _linux_window=lambda: 'tkinter',
                           _windows_stop_listener=lambda *a, **kw: None, _windows_listener_ok=lambda *a, **kw: True,
                           _windows_shortcut=self._windows_shortcut))
        self.linux_bound = True

    def _linux_hotkey(self, *args):
        self.calls.append(['linux-hotkey'] + [str(x) for x in args])
        return True if self.linux_bound else None  # None: a desktop the code cannot bind

    def _windows_shortcut(self, link, *args, **kwargs):
        self.calls.append(['shortcut', str(link)])
        Path(link).parent.mkdir(parents=True, exist_ok=True)
        Path(link).write_bytes(b'lnk')

    def kur(self, *flags):
        out = io.StringIO()
        with redirect_stdout(out):
            code = yakala.main(['kur', '--json', *flags], vault=str(self.vault), state=str(self.state))
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def registered(self):
        made, self.calls = self.calls, []
        return made

    def listener_files(self):
        found = []
        for path in (self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist'), yakala._desktop_file()):
            if path.exists():
                found.append(path.name)
        startup = self.home / 'AppData/Microsoft/Windows/Start Menu/Programs/Startup'
        return found + sorted(p.name for p in startup.glob('*.lnk')) if startup.is_dir() else found

    def test_refresh_respects_opt_out_until_an_explicit_key(self):
        for flags in (('--kisayol-yok',), (), ('--klasor', 'Notlar/Yakala'), ()):
            result = self.kur(*flags)
            self.assertFalse(self.registered(), flags)
            self.assertIsNone(result['kisayol'])
            if not flags:
                self.assertIn('--kisayol-yok', result.get('ipucu', ''))
        self.assertFalse(self.listener_files())
        self.assertTrue((self.vault / result['web_clipper_sablonu']).is_file())
        self.assertTrue((self.vault / '.agents/skills/beyin-yakala/SKILL.md').is_file())
        for flags in (('--tus', 'ctrl+alt+b'), ()):
            self.assertTrue(self.kur(*flags)['kisayol'])
            self.assertTrue(self.registered())

    def test_fresh_install_registers_a_key(self):
        self.assertTrue(self.kur()['kisayol'])
        self.assertTrue(self.registered())

@unittest.skipIf(os.name == 'nt', 'the macOS branch builds a POSIX launchd domain')
class MacHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'darwin'

    def test_listener_left_by_an_earlier_opt_out_is_refreshed(self):
        # Before this fix `kur --kisayol-yok` left a running listener in place. The refresh keeps
        # updating what is installed instead of leaving an old copy running.
        self.kur()
        self.kur('--kisayol-yok')
        self.assertEqual(self.listener_files(), [yakala.LAUNCH_LABEL + '.plist'])
        self.registered()
        self.kur()
        self.assertTrue(self.registered())

    def test_another_vaults_listener_is_not_taken_over(self):
        other = self.root / 'other'
        other.mkdir()
        self.kur('--kisayol-yok')
        with redirect_stdout(io.StringIO()):
            yakala.main(['kur', '--json'], vault=str(other), state=str(self.root / 'other-state'))
        self.registered()
        self.kur()
        self.assertEqual(self.registered(), [])
        self.assertEqual(yakala._agent_vault(), str(other.resolve()))

class LinuxHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'linux'

    def test_desktop_that_could_not_be_bound_keeps_its_launcher_fresh(self):
        # On a desktop the code cannot bind, a hotkey install saves no key but writes this vault's
        # launcher entry; the refresh must keep rewriting it.
        self.linux_bound = False
        first = self.kur()
        self.assertIsNone(first['kisayol'])
        self.assertTrue(yakala._desktop_file().is_file())
        self.registered()
        again = self.kur()
        self.assertTrue(self.registered())
        self.assertNotIn('--kisayol-yok', again.get('ipucu', ''))

@unittest.skipUnless(sys.platform == 'win32', 'the Windows branch runs only with the Windows path flavour')
class WindowsHotkeyOptOutTest(HotkeyOptOut, YakalaCase):
    platform = 'win32'
