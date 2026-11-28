"""Hatırla: read-only search, one passage, a logged copy. No window opens in these tests.

The search runs against a real synthetic vault indexed by the real sync, so the visibility and
freshness gates under test are the shipped ones. The capture window's Ctrl+F hand-off runs against
the scripted tkinter stand-in of the clipboard tests. The installed entry runs once with a tkinter
that cannot be imported, to show the honest "not available here" answer.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_hatirla as hatirla  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import inherited_env, isolate_user_state  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402  (the scripted tkinter stand-in)

isolate_user_state(yakala)

DECISION = ('Yaka kartına büyük puntoda sadece ad yazılacak. Soyadı kayıt masasında kalacak.\n\n'
            'Gerekçe: misafirler kart üstünde tam adlarını görmek istemedi.')
QUERY = 'kartta soyadı'


def note(path, meta, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\n' + json.dumps(meta, ensure_ascii=False) + '\n---\n' + body + '\n',
                    encoding='utf-8', newline='\n')


def tree(*roots):
    """Every file under the roots with its size and modification time: proof that nothing was written."""
    seen = {}
    for root in roots:
        for path in sorted(Path(root).rglob('*')):
            if path.is_file():
                stat = path.stat()
                seen[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return seen


class IndexedVault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        note(self.vault / '300-Projects/Festival/Kararlar.md',
             {'id': 'festival-karar', 'title': 'Festival yaka kartı', 'kind': 'note', 'visibility': 'internal'},
             '# Festival\n\n' + DECISION)
        note(self.vault / '300-Projects/Festival/Gizli.md',
             {'id': 'gizli-not', 'title': 'Kart soyadı gizli', 'kind': 'note', 'visibility': 'private'},
             'Kartta soyadı konusunda yalnız bana ait bir not.')
        self.sync()

    def sync(self):
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'sync'], capture_output=True, text=True,
                              encoding='utf-8', env=inherited_env(), timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)

    def found(self, query=QUERY):
        answer = hatirla.search(self.vault, self.state, query)
        self.assertEqual(answer['status'], 'tamam')
        return answer['sonuclar']


class SearchTest(IndexedVault):
    def test_finds_the_decision_with_its_source_and_passage(self):
        results = self.found()
        self.assertEqual([r['id'] for r in results], ['festival-karar'])
        result = results[0]
        self.assertEqual(result['kaynak'], '300-Projects/Festival/Kararlar.md')
        self.assertEqual(result['kaynak_satiri'], 'Festival yaka kartı · 300-Projects/Festival/Kararlar.md')
        self.assertIn('Soyadı kayıt masasında kalacak.', result['alinti'])
        self.assertIn('Gerekçe', result['alinti'])
        self.assertRegex(result['surum'], r'^[0-9a-f]{64}$')

    def test_private_records_stay_out_as_they_do_for_agents(self):
        ids = [r['id'] for r in self.found('soyadı gizli not')]
        self.assertNotIn('gizli-not', ids)

    def test_search_writes_nothing_and_does_not_sync(self):
        # A note added after the last sync: a search that synced would find it.
        note(self.vault / 'notes/yeni.md', {'id': 'yeni', 'kind': 'note', 'visibility': 'internal'},
             'Zümrüt kanarya kararı yeni yazıldı.')
        before = tree(self.vault, self.state)
        self.assertEqual(hatirla.search(self.vault, self.state, 'zümrüt kanarya')['sonuclar'], [])
        self.found()
        self.assertEqual(tree(self.vault, self.state), before)

    def test_a_note_changed_since_the_index_is_not_offered(self):
        path = self.vault / '300-Projects/Festival/Kararlar.md'
        path.write_text(path.read_text(encoding='utf-8') + '\nSonradan eklenen satır.\n', encoding='utf-8', newline='\n')
        self.assertEqual(self.found(), [])

    def test_empty_query_and_missing_index(self):
        self.assertEqual(hatirla.search(self.vault, self.state, '   \n '), {'status': 'bos', 'sonuclar': []})
        missing = Path(self.tmp.name) / 'no-state'
        self.assertEqual(hatirla.search(self.vault, missing, QUERY), {'status': 'dizin_yok', 'sonuclar': []})
        self.assertFalse(missing.exists())

    def test_query_is_one_bounded_line(self):
        self.assertEqual(hatirla.clean_query('  kartta\n\tsoyadı  '), 'kartta soyadı')
        self.assertEqual(len(hatirla.clean_query('a' * 1000)), hatirla.QUERY_CHARS)

    def test_passage_is_bounded_and_centred_on_the_words(self):
        engine = hatirla._engine()
        filler = 'Rutin bir paragraf, konuyla ilgisi yok. ' * 80
        record = {'text': filler + DECISION + ' ' + filler, 'source': 'a.md'}
        passage = hatirla.excerpt(engine, record, QUERY)
        self.assertLessEqual(len(passage), hatirla.EXCERPT_CHARS)
        self.assertIn('Soyadı kayıt masasında', passage)


class CopyTest(IndexedVault):
    def setUp(self):
        super().setUp()
        self.result = self.found()[0]
        self.copied = []

    def clipboard(self, text):
        self.copied.append(text)
        return 'test'

    def test_copy_puts_the_passage_on_the_clipboard_and_logs_only_the_release(self):
        done = hatirla.copy(self.vault, self.state, self.result, clipboard=self.clipboard)
        self.assertEqual(done['status'], 'kopyalandi')
        self.assertEqual(self.copied, [self.result['alinti']])
        raw = hatirla.log_path(self.state).read_text(encoding='utf-8')
        entry = json.loads(raw)
        self.assertEqual(set(entry), {'zaman', 'eylem', 'kayit', 'kaynak', 'surum'})
        self.assertEqual((entry['eylem'], entry['kayit'], entry['surum']),
                         ('panoya_kopyalandi', 'festival-karar', self.result['surum']))
        self.assertIsNotNone(datetime.fromisoformat(entry['zaman']).tzinfo)
        # Neither the passage nor the query has a second life in the log.
        for word in ('Soyadı', 'masasında', 'Gerekçe', 'kartta'):
            self.assertNotIn(word, raw)
        self.assertFalse(hatirla.log_path(self.state).is_relative_to(self.vault))

    def test_a_note_changed_after_it_was_found_is_not_copied(self):
        path = self.vault / self.result['kaynak']
        path.write_text(path.read_text(encoding='utf-8').replace('kayıt masasında', 'kartın arkasında'),
                        encoding='utf-8', newline='\n')
        with self.assertRaises(hatirla.Changed):
            hatirla.copy(self.vault, self.state, self.result, clipboard=self.clipboard)
        self.assertEqual(self.copied, [])
        self.assertFalse(hatirla.log_path(self.state).exists())

    def test_a_removed_or_escaping_source_is_not_copied(self):
        (self.vault / self.result['kaynak']).unlink()
        for source in (self.result['kaynak'], '../state/x.md', str(self.vault / 'a.md')):
            with self.assertRaises(hatirla.Changed):
                hatirla.copy(self.vault, self.state, dict(self.result, kaynak=source), clipboard=self.clipboard)
        self.assertEqual(self.copied, [])

    def test_a_log_that_cannot_be_written_is_reported_after_the_copy(self):
        with patch.object(hatirla, 'record_release', side_effect=PermissionError('salt okunur')):
            done = hatirla.copy(self.vault, self.state, self.result, clipboard=self.clipboard)
        self.assertEqual(self.copied, [self.result['alinti']])
        self.assertIn('salt okunur', done['kayit_hatasi'])

    def test_log_retention_keeps_recent_lines_only(self):
        path = hatirla.log_path(self.state)
        path.parent.mkdir(parents=True)
        now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        old = {'zaman': (now - timedelta(days=hatirla.LOG_DAYS + 1)).isoformat(), 'eylem': 'panoya_kopyalandi'}
        fresh = [json.dumps({'zaman': (now - timedelta(minutes=i)).isoformat(), 'eylem': 'panoya_kopyalandi', 'n': i})
                 for i in range(hatirla.LOG_KEEP + 30, 0, -1)]
        path.write_text('\n'.join([json.dumps(old), 'bozuk satır', json.dumps({'zaman': 'dün'})] + fresh) + '\n',
                        encoding='utf-8')
        hatirla.record_release(self.state, self.result, now=now)
        lines = path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), hatirla.LOG_KEEP)
        self.assertEqual(json.loads(lines[-1])['kayit'], 'festival-karar')
        self.assertEqual(json.loads(lines[0])['n'], hatirla.LOG_KEEP - 1)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])  # no temporary file left


class ClipboardTest(unittest.TestCase):
    def test_windows_formats_keep_the_item_out_of_history_and_cloud(self):
        names = []

        def register(name):
            names.append(name)
            return 0xC000 + len(names)
        pairs = dict(hatirla._windows_formats('Satır bir\nŞimdi iki', register))
        self.assertEqual(pairs[13], 'Satır bir\r\nŞimdi iki\0'.encode('utf-16-le'))
        self.assertEqual(names, ['ExcludeClipboardContentFromMonitorProcessing', 'CanIncludeInClipboardHistory',
                                 'CanUploadToCloudClipboard'])
        self.assertEqual((pairs[0xC002], pairs[0xC003]), (b'\0\0\0\0', b'\0\0\0\0'))
        # A format the system refuses to register is left out, the text still goes.
        self.assertEqual(list(dict(hatirla._windows_formats('x', lambda _name: 0))), [13])

    def run_copy(self, platform, environ, tools):
        calls = []

        def run(argv, **options):
            calls.append((argv, options))
            return types.SimpleNamespace(returncode=0)
        system = types.SimpleNamespace(**{**vars(os), 'name': 'posix', 'environ': environ})
        with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', platform), \
                patch.object(hatirla, '_which', side_effect=lambda name: tools.get(name)), \
                patch.object(hatirla.subprocess, 'run', run):
            method = hatirla.set_clipboard('Soyadı kayıt masasında')
        return method, calls

    def test_macos_pbcopy_reads_utf8(self):
        method, calls = self.run_copy('darwin', {'PATH': '/usr/bin'}, {})
        argv, options = calls[0]
        self.assertEqual((method, argv), ('pbcopy', ['pbcopy']))
        self.assertEqual(options['input'], 'Soyadı kayıt masasında'.encode('utf-8'))
        self.assertEqual(options['env']['LC_ALL'], 'en_US.UTF-8')
        self.assertEqual(options['stdout'], subprocess.DEVNULL)

    def test_linux_prefers_the_wayland_tool_then_x11(self):
        tools = {'wl-copy': '/usr/bin/wl-copy', 'xclip': '/usr/bin/xclip'}
        self.assertEqual(self.run_copy('linux', {'WAYLAND_DISPLAY': 'wayland-0'}, tools)[0], 'wl-copy')
        method, calls = self.run_copy('linux', {}, tools)
        self.assertEqual(calls[0][0], ['/usr/bin/xclip', '-selection', 'clipboard'])
        # The serving child must not keep a pipe open: no captured output.
        self.assertEqual((calls[0][1]['stdout'], calls[0][1]['stderr']), (subprocess.DEVNULL, subprocess.DEVNULL))
        with self.assertRaises(OSError) as raised:
            self.run_copy('linux', {}, {})
        self.assertIn('xclip', str(raised.exception))


class LaunchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-launch-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.state.mkdir()
        self.started = []

    def popen(self, argv, **options):
        self.started.append((argv, options))

    def test_starts_the_vault_module_outside_the_vault(self):
        self.assertFalse(hatirla.launch(self.vault, self.state, popen=self.popen))  # no module there yet
        script = self.vault / '.claude/scripts/beyin_v3_yakala.py'
        script.write_text('', encoding='utf-8')
        self.assertTrue(hatirla.launch(self.vault, self.state, popen=self.popen))
        argv, options = self.started[0]
        self.assertEqual(argv[1:], [str(script), 'hatirla', '--vault', str(self.vault)])
        self.assertEqual(Path(options['cwd']), self.state)
        self.assertEqual((options['stdin'], options['stdout'], options['stderr']), (subprocess.DEVNULL,) * 3)

    def test_windows_leaves_the_capture_window_job(self):
        (self.vault / '.claude/scripts/beyin_v3_yakala.py').write_text('', encoding='utf-8')
        system = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', 'win32'):
            self.assertTrue(hatirla.launch(self.vault, self.state, popen=self.popen))
        flags = self.started[0][1]['creationflags']
        self.assertTrue(flags & 0x01000000 and flags & 0x08000000)  # BREAKAWAY_FROM_JOB, NO_WINDOW
        self.assertNotIn('start_new_session', self.started[0][1])


class CaptureWindowKeyTest(pano.ScreenshotFiles, unittest.TestCase):
    """Ctrl+F in the capture window hands over to Hatırla and saves nothing."""

    popup = pano.PopupWiringTest.popup

    def setUp(self):
        self.make_store('v3-hatirla-pencere-')
        self.vault = Path(self.tmp.name) / 'Örnek Beyin'
        self.vault.mkdir()

    def test_ctrl_f_opens_recall_and_closes_capture_without_a_card(self):
        for windows in (False, True):
            with self.subTest(windows=windows), patch.object(hatirla, 'launch', return_value=True) as launch:
                result, root, _ = self.popup('panodaki metin', None, [('look', None), ('key', '<Control-f>')],
                                             windows=windows)
                self.assertEqual(result, {'status': 'hatirla'})
                launch.assert_called_once()
                self.assertIn('Hatırla', root.seen[0][1])
                self.assertFalse((self.vault / pano.INBOX).exists())

    def test_capture_still_saves_and_a_failed_hand_off_says_so(self):
        with patch.object(hatirla, 'launch', return_value=False):
            result, root, _ = self.popup('', None, [('key', '<Control-f>'), ('look', None), ('type', 'not'),
                                                    ('key', '<Return>')])
        self.assertIn('Hatırla açılamadı', root.seen[0][1])
        self.assertEqual(result['status'], 'yakalandi')


class InstalledEntryTest(unittest.TestCase):
    def test_without_tkinter_the_entry_says_so_and_writes_nothing(self):
        with tempfile.TemporaryDirectory(prefix='v3-hatirla-entry-') as tmp:
            root = Path(tmp).resolve()
            vault, state, stub = root / 'Örnek Beyin', root / 'state', root / 'stub'
            vault.mkdir()
            (stub / 'tkinter').mkdir(parents=True)
            (stub / 'tkinter/__init__.py').write_text('raise ImportError("no tk here")\n', encoding='utf-8')
            env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
            installed = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(vault),
                                        '--state', str(state)], capture_output=True, text=True, encoding='utf-8',
                                       env=env, timeout=120)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertTrue((vault / '.claude/scripts/beyin_v3_hatirla.py').is_file())
            before = tree(vault, state)
            done = subprocess.run([sys.executable, str(vault / 'beyin.py'), 'yakala', '--json', 'hatirla'],
                                  capture_output=True, text=True, encoding='utf-8', cwd=root, timeout=60,
                                  env=dict(env, PYTHONPATH=str(stub)))
            self.assertEqual(done.returncode, 0, done.stderr)
            answer = json.loads(done.stdout)
            self.assertEqual(answer['status'], 'kullanilamaz')
            self.assertIn('tkinter', answer['neden'])
            self.assertEqual(tree(vault, state), before)


if __name__ == '__main__':
    unittest.main()
