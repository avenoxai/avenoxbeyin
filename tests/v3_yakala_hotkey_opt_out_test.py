"""`yakala kur` keeps a saved `--kisayol-yok` choice.

The after-update step runs the plain `beyin.py yakala kur`. For a user who installed with
`--kisayol-yok` it must refresh the template and skill without registering the OS hotkey
(LaunchAgent, Linux launcher and desktop shortcut, Windows startup listener). A key named with
`--tus` stays an explicit request; a fresh install and an existing listener keep the old behavior.
Every OS registration is replaced by a recorder; nothing reaches launchd, a desktop or Explorer.
"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402


class _Done:
    def __init__(self, args):
        self.args, self.returncode, self.stdout, self.stderr = args, 0, b'state = running', b''


class _Popen:
    def __init__(self, calls, args):
        calls.append(['Popen'] + [str(part) for part in args])
        self.pid = 1

    def poll(self):
        return None


class HotkeyOptOutTest(unittest.TestCase):
    platform = None

    def setUp(self):
        if self.platform is None:
            self.skipTest('shared scenarios; they run once per platform branch below')
        tmp = tempfile.TemporaryDirectory(prefix='yakala-optout-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.home = self.root / 'home'
        self.home.mkdir()
        self.calls = []
        calls = self.calls
        environ = {'HOME': str(self.home), 'USERPROFILE': str(self.home), 'APPDATA': str(self.home / 'AppData'),
                   'XDG_DATA_HOME': str(self.home / 'data'), 'XDG_CURRENT_DESKTOP': 'KDE'}
        patches = [patch.dict(yakala.os.environ, environ),
                   patch.object(yakala.subprocess, 'run', lambda args, *a, **k: (calls.append(['run'] + [str(x) for x in args]),
                                                                                 _Done(args))[1]),
                   patch.object(yakala.subprocess, 'Popen', lambda args, *a, **k: _Popen(calls, args)),
                   patch.object(yakala, '_launch_agent', lambda: self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist')),
                   patch.object(yakala, '_launch_log', lambda: self.home / 'Logs/beyin-yakala.log'),
                   patch.object(yakala, '_bootstrap_with_retry', lambda domain, agent, *a, **k: calls.append(['bootstrap', str(agent)])),
                   patch.object(yakala, '_listener_ok', lambda *a, **k: True),
                   patch.object(yakala, 'mac_hotkey', lambda spec: (11, 0x1800, 'Ctrl+Alt+B')),
                   patch.object(yakala, '_linux_hotkey_install', self._linux_hotkey),
                   patch.object(yakala, '_linux_window', lambda: 'tkinter'),
                   patch.object(yakala, '_windows_stop_listener', lambda *a, **k: None),
                   patch.object(yakala, '_windows_listener_ok', lambda *a, **k: True),
                   patch.object(yakala, '_windows_shortcut', self._windows_shortcut)]
        patches.append(patch.object(yakala.sys, 'platform', self.platform))
        if self.platform == 'darwin' and not hasattr(os, 'getuid'):
            patches.append(patch.object(yakala.os, 'getuid', lambda: 501, create=True))
        self.linux_bound = True
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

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

    def saved(self):
        return json.loads((self.state / 'yakala.json').read_text(encoding='utf-8'))

    def registered(self):
        """OS registrations made since the last call."""
        made, self.calls[:] = list(self.calls), []
        return made

    def listener_files(self):
        found = []
        for path in (self.home / 'LaunchAgents' / (yakala.LAUNCH_LABEL + '.plist'), yakala._desktop_file()):
            if path.exists():
                found.append(path.name)
        startup = self.home / 'AppData/Microsoft/Windows/Start Menu/Programs/Startup'
        return found + sorted(p.name for p in startup.glob('*.lnk')) if startup.is_dir() else found

    def test_plain_kur_after_opt_out_registers_nothing(self):
        optout = self.kur('--kisayol-yok')
        self.assertIsNone(optout['kisayol'])
        self.assertEqual(self.registered(), [])
        # The literal after-update command, and the other flags that go through the same call.
        for flags in ((), ('--klasor', 'Notlar/Yakala'), ()):
            again = self.kur(*flags)
            self.assertEqual(self.registered(), [], flags)
            self.assertIsNone(again['kisayol'])
            self.assertIsNone(self.saved()['kisayol'])
            self.assertIn('--kisayol-yok', again.get('ipucu', ''))
            self.assertIn('Yakala kuruldu.', yakala.human(again, 'kur'))
        self.assertEqual(self.listener_files(), [])
        # The refresh still does its job: template and skill are rewritten.
        self.assertTrue((self.vault / again['web_clipper_sablonu']).is_file())
        self.assertTrue((self.vault / '.agents/skills/beyin-yakala/SKILL.md').is_file())

    def test_named_key_turns_the_hotkey_on_after_opt_out(self):
        self.kur('--kisayol-yok')
        self.registered()
        on = self.kur('--tus', 'ctrl+alt+b')
        self.assertTrue(self.registered())
        self.assertTrue(on['kisayol'])
        self.assertTrue(self.saved()['kisayol'])
        # From now on the plain refresh keeps the listener current.
        self.kur()
        self.assertTrue(self.registered())
        self.assertTrue(self.saved()['kisayol'])
        self.assertNotIn('--kisayol-yok', on.get('ipucu', ''))

    def test_fresh_plain_kur_still_installs_the_hotkey(self):
        done = self.kur()
        self.assertTrue(self.registered())
        self.assertTrue(done['kisayol'])
        self.assertNotIn('--kisayol-yok', done.get('ipucu', ''))


@unittest.skipIf(os.name == 'nt', 'the macOS branch builds a POSIX launchd domain')
class MacHotkeyOptOutTest(HotkeyOptOutTest):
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


class LinuxHotkeyOptOutTest(HotkeyOptOutTest):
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
class WindowsHotkeyOptOutTest(HotkeyOptOutTest):
    platform = 'win32'


if __name__ == '__main__':
    unittest.main()
