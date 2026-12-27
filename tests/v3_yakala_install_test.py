"""`yakala kur`, `yakala kaldir` and the output of the yakala commands in an installed vault.

The console tests set the stream's encoding with PYTHONIOENCODING and run on every OS. In the hotkey
tests every OS registration is replaced by a recorder; nothing reaches launchd, a desktop or Explorer.
"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from v3_in_process import beyin_here
from v3_package_helpers import ScratchDirectory, inherited_env, install, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_skills as skills_module  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402

INBOX = '📥 000-Inbox/Yakala'
UTF8 = ('utf-8', 'utf8', 'UTF8', 'cp65001')  # one encoding under the names a stream may report


class InstalledYakalaTest(unittest.TestCase):
    """The commands of an installed vault. A piped Windows console is cp1254 or cp1252; neither can encode the
    inbox emoji. A UTF-8 stream (macOS, Linux, PYTHONUTF8) keeps the characters as they are."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-out-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.vault / INBOX).parent.mkdir(exist_ok=True)  # the starter inbox: an emoji in every path printed

    def entry(self, encoding, *args):
        """The command's answer; a code page is a real process, UTF-8 runs here."""
        if encoding == 'utf-8':
            result = beyin_here(self.vault, self.env, 'yakala', *args)
        else:
            result = run_python(self.vault / 'beyin.py', ('yakala', *args), self.vault,
                                dict(self.env, PYTHONIOENCODING=encoding))
        self.assertEqual(result.returncode, 0, (encoding, args, result.stderr))
        self.raw = result.stdout
        if encoding == 'utf-8':
            # Literal characters: nobody reads a card title as a row of \\u escapes.
            self.assertIsNone(re.search(rb'(?<!\\)\\u[0-9a-fA-F]{4}', result.stdout), (encoding, args))
        else:
            # ASCII bytes mean the same under every decoder a caller may use for the pipe.
            self.assertTrue(result.stdout.isascii(), (encoding, args, result.stdout[:200]))
        return json.loads(result.stdout.decode('utf-8'))

    def carries(self, encoding, text):
        """`text` as the last output must hold it: itself on UTF-8, its JSON escapes on a code page."""
        self.assertIn(text.encode('utf-8') if encoding == 'utf-8' else json.dumps(text)[1:-1].encode('ascii'), self.raw)

    def test_json_is_readable_on_utf8_and_ascii_on_legacy_code_pages(self):
        for encoding in ('utf-8', 'cp1252'):
            with self.subTest(encoding=encoding):
                text = 'Şifre ve Müşteri Arşiv notu, Iğdır ' + encoding
                installed = self.entry(encoding, 'kur', '--kisayol-yok')
                self.carries(encoding, INBOX)
                self.assertEqual(installed['klasor'], INBOX)
                self.assertTrue((self.vault / installed['web_clipper_sablonu']).is_file())
                added = self.entry(encoding, 'ekle', '--metin', text)
                self.assertTrue(added['path'].startswith(INBOX + '/'), added['path'])
                self.assertTrue((self.vault / added['path']).is_file())
                listed = self.entry(encoding, 'liste')
                self.carries(encoding, text)
                # A command that failed after writing its card left a second card on the retry.
                self.assertEqual(listed['bekleyen'], 1)
                self.assertIn(text, [card['baslik'] for card in listed['kartlar']])
                processed = self.entry(encoding, 'isle', '--ses-yok')  # a typed note: nothing is fetched
                self.assertEqual([(card['id'], card['durum']) for card in processed['kartlar']], [(added['id'], 'cikarildi')])
                self.assertTrue(processed['kartlar'][0]['ham'].startswith(INBOX + '/.ham/'), processed['kartlar'][0])
        # Whatever the stream, the same values; and reading writes nothing.
        before = (snapshot(self.vault), snapshot(self.state))
        for command in (['liste'], ['liste', '--durum', 'cikarildi'], ['durum'], ['sablon']):
            first, *others = [self.entry(encoding, *command) for encoding in ('utf-8', 'cp1252', 'cp1254')]
            self.assertEqual(others, [first, first], command)
            if command[0] == 'durum':
                self.assertEqual(first['klasor'], INBOX)
            elif command[0] == 'sablon':
                self.assertEqual(first['path'], INBOX)
            else:
                self.assertEqual(len(first['kartlar']), 2)
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    @unittest.skipIf(os.name == 'nt', 'needs a POSIX pseudo terminal')
    def test_human_text_survives_a_legacy_terminal(self):
        """The module run on its own (the listener and Send To do that) prints text for a person."""
        import pty
        import select
        master, slave = pty.openpty()
        process = subprocess.Popen([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_yakala.py'), '--vault',
                                    str(self.vault), 'ekle', '--metin', 'Müşteri notu'], stdin=subprocess.DEVNULL,
                                   stdout=slave, stderr=subprocess.PIPE, env=dict(self.env, PYTHONIOENCODING='cp1254'),
                                   cwd=self.vault)
        os.close(slave)
        shown = b''
        try:
            while select.select([master], [], [], 60)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:  # Linux reports the closed terminal as EIO
                    break
                if not chunk:
                    break
                shown += chunk
        finally:
            os.close(master)
            error = process.stderr.read()
            process.stderr.close()
            process.wait(60)
        self.assertEqual(process.returncode, 0, error)
        self.assertIn(b'Beyne atildi: ? 000-Inbox/Yakala/', shown)
        self.assertEqual(len(list((self.vault / INBOX).glob('*.md'))), 1)

    def test_yakala_uninstall_cleans_kiro_mirror_without_skill_conflict(self):
        self.entry('utf-8', 'kur', '--kisayol-yok')
        synced = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(synced['conflicts'], [], synced)
        self.assertIn('beyin-yakala', synced['synced'])
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        self.assertTrue(kiro_skill.is_file())

        removed = self.entry('cp1254', 'kaldir')
        self.assertIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertFalse(kiro_skill.exists())

        after = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(after['conflicts'], [], after)
        self.assertNotIn('beyin-yakala', after['synced'])

    def test_yakala_uninstall_preserves_user_owned_kiro_skill_without_marker(self):
        self.entry('utf-8', 'kur', '--kisayol-yok')
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        kiro_skill.parent.mkdir(parents=True, exist_ok=True)
        custom = '---\nname: beyin-yakala\n---\nUser customized skill\n'
        kiro_skill.write_text(custom, encoding='utf-8')

        removed = self.entry('utf-8', 'kaldir')
        self.assertNotIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertEqual(kiro_skill.read_text(encoding='utf-8'), custom)


class JsonTextTest(unittest.TestCase):
    def test_encoding_names_and_fallbacks(self):
        value = {'klasor': INBOX, 'baslik': 'Şifre ve Iğdır'}
        readable = json.dumps(value, ensure_ascii=False, indent=2)
        escaped = json.dumps(value, ensure_ascii=True, indent=2)
        self.assertNotEqual(readable, escaped)
        for name in UTF8 + ('UTF-8', 'utf_8'):
            self.assertEqual(yakala._json_text(value, Mock(encoding=name, closed=False)), readable, name)
        for name in ('cp1254', 'cp1252', 'cp857', 'ascii', 'latin-1', 'utf-16', 'utf-8-sig', 'no-such-codec', '', None):
            self.assertEqual(yakala._json_text(value, Mock(encoding=name, closed=False)), escaped, name)
        self.assertEqual(yakala._json_text(value, object()), escaped)  # a replaced stdout without the attributes
        self.assertEqual(yakala._json_text(value, io.StringIO()), escaped)
        for name in ('cp1254', 'cp1252', 'cp857', 'ascii', 'latin-1') + UTF8:  # real streams, as Python opens them
            stream = io.TextIOWrapper(io.BytesIO(), encoding=name)
            self.assertEqual(yakala._json_text(value, stream), readable if name in UTF8 else escaped, name)
        stream.detach()  # still reports 'utf-8', but nothing can be written to it
        self.assertEqual(yakala._json_text(value, stream), escaped)
        self.assertEqual(yakala._json_text(value, Mock(encoding='utf-8', closed=True)), escaped)
        # A lone surrogate (a file name the system could not decode) cannot be written as UTF-8.
        self.assertEqual(yakala._json_text({'ad': 'x\udcff'}, Mock(encoding='utf-8', closed=False)),
                         '{\n  "ad": "x\\udcff"\n}')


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
    """After `--kisayol-yok` a plain `kur` (the after-update step) refreshes the template and skill without
    registering the OS hotkey. A key named with `--tus`, a fresh install and an existing listener register it."""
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
