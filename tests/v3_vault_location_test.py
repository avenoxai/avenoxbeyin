"""Where a vault can live: in the folder of a sync service, behind ~, moved to another place, and on systems
without hard links or with a Turkish locale."""
import base64
from contextlib import closing, contextmanager
import ctypes
import errno
import hashlib
import importlib
import json
import locale
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cloud_folder import ATTRIBUTE, Info, JUNCTION_TAG, SYMLINK_TAG, cloud_python
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, clean_environ, install, isolated_env, run_python
from v3_releases_test import fixture

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_devices as devices
import beyin_v3_homepages as homepages
import beyin_v3_note_metadata as metadata
import beyin_v3_openbot as openbot
import beyin_v3_preferences as preferences
import beyin_v3_receipt_forget as receipt_forget
import beyin_v3_releases as releases
import beyin_v3_usage as usage
import beyin_v3_user_launcher as launcher
import beyin_v3_writelog as writelog
import beyin_v3_yakala as yakala
from beyin_v3_sync import SyncEngine

SESSION = '1234567890abcdef12345678'
CLAUDE, KIRO, CODEX = '.claude/settings.local.json', '.kiro/hooks/beyin-v3.json', '.codex/hooks.json'


class FolderTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-location-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def file(self, name, data=b''):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def names(self):
        return sorted(path.name for path in self.root.iterdir())


class SyncServiceTest(FolderTest):
    """On Windows the one difference between a link and a file of OneDrive, Dropbox or Google Drive is the tag."""

    def test_only_a_link_counts_as_a_link(self):
        def details(mode, tag=0):
            return SimpleNamespace(st_mode=mode, st_file_attributes=ATTRIBUTE, st_reparse_tag=tag, st_nlink=1,
                                   st_size=1)

        for module, name in (('beyin_v3_hook_main', '_is_link_or_reparse'), ('beyin_v3_recap', '_is_link_or_reparse'),
                             ('beyin_v3_yakala', '_is_link')):
            is_link = getattr(importlib.import_module(module), name)
            with self.subTest(module=module):
                self.assertFalse(is_link(details(stat.S_IFREG | 0o644)))
                self.assertFalse(is_link(details(stat.S_IFDIR | 0o755)))
                self.assertTrue(is_link(details(stat.S_IFDIR | 0o755, tag=JUNCTION_TAG)))
                self.assertTrue(is_link(details(stat.S_IFLNK | 0o777, tag=SYMLINK_TAG)))

    @unittest.skipIf(os.name == 'nt', 'attributes are simulated; see the next test')
    def test_a_note_kept_on_this_device_is_replaced(self):
        # note-edit writes a new file, which has none of the attributes that the service gave the note.
        def replace(attributes):
            note = self.file('not.md', b'eski')
            real = os.stat

            def shown(path, **options):
                extra = attributes if os.fspath(path) == str(note) else 0
                return Info(real(path, **options), st_reparse_tag=0,
                            st_file_attributes=stat.FILE_ATTRIBUTE_ARCHIVE | extra)

            with (patch.object(os, 'name', 'nt'), patch.object(os, 'stat', shown),
                  patch.object(Path, 'lstat', lambda path: shown(path, follow_symlinks=False)),
                  patch.object(bridge, '_copy_windows_security_metadata'),
                  patch.object(bridge, '_check_windows_replacement_metadata')):
                with metadata.staged_note(note, b'yeni') as publish:
                    publish()
            return note.read_bytes()

        for attributes in (0x80000, 0x100000, 0x400000 | 0x1000 | 0x200 | ATTRIBUTE):
            with self.subTest(attributes=hex(attributes)):
                self.assertEqual(replace(attributes), b'yeni')
        for attributes in (stat.FILE_ATTRIBUTE_HIDDEN, stat.FILE_ATTRIBUTE_ENCRYPTED, stat.FILE_ATTRIBUTE_READONLY):
            with self.subTest(attributes=hex(attributes)), self.assertRaises(OSError):
                replace(attributes)

    @unittest.skipUnless(os.name == 'nt', 'Windows attribute and stream')
    def test_a_note_with_the_marks_of_onedrive_and_dropbox_is_replaced_on_windows(self):
        note = self.file('not.md', b'eski')
        subprocess.run(['attrib', '+P', str(note)], capture_output=True, timeout=60, check=True)
        self.assertTrue(os.stat(note).st_file_attributes & 0x80000)
        Path(str(note) + ':com.dropbox.attributes').write_bytes(b'x')
        metadata.atomic_note(note, 'yeni')
        self.assertEqual(note.read_bytes(), b'yeni')

    def test_only_dropbox_own_stream_does_not_stop_a_replacement(self):
        def check(*names):
            left = list(names)

            def following(_, info):
                if left:
                    info._obj.name = left.pop(0)
                    return 1
                return 0

            def first(path, level, info, flags):
                return following(None, info)

            kernel = SimpleNamespace(FindFirstStreamW=first, FindNextStreamW=following, FindClose=lambda handle: 1)
            with (patch.object(bridge, '_windows_security_descriptor', return_value=b''),
                  patch.object(ctypes, 'WinDLL', create=True, return_value=kernel),
                  patch.object(ctypes, 'get_last_error', create=True, return_value=38)):  # ERROR_HANDLE_EOF
                bridge._check_windows_replacement_metadata('note', 'staged')

        check('::$DATA')
        check('::$DATA', ':com.dropbox.attributes:$DATA')
        check(':com.dropbox.attrs:$DATA', '::$DATA')
        for name in (':benim:$DATA', ':com.dropbox.ignored:$DATA'):
            with self.subTest(name=name), self.assertRaisesRegex(OSError, 'alternate data streams'):
                check('::$DATA', ':com.dropbox.attrs:$DATA', name)

    def test_the_service_of_a_folder(self):
        # Windows and macOS ignore the case of a path; Linux does not.
        home = 'C:\\Users\\user\\'
        for platform, name, path_class, rows in (
                ('win32', 'nt', PureWindowsPath, (
                    (home + 'onedrive\\vault', 'onedrive'), (home + 'dropbox\\vault', 'dropbox'),
                    (home + 'google drive\\vault', 'google-drive'), (home + 'iclouddrive\\vault', 'icloud'),
                    (home + 'onedrive - acme\\vault', 'onedrive'))),
                ('darwin', 'posix', PurePosixPath, (
                    ('/Users/user/library/cloudstorage/onedrive-personal/vault', 'onedrive'),
                    ('/Users/user/dropbox/vault', 'dropbox'), ('/Users/user/google drive/vault', 'google-drive'),
                    ('/Users/user/iclouddrive/vault', 'icloud'),
                    ('/Users/user/library/mobile documents/icloud~md~obsidian/vault', 'icloud'))),
                ('linux', 'posix', PurePosixPath, (
                    ('/home/user/onedrive/vault', None), ('/home/user/OneDrive/vault', 'onedrive')))):
            # Python 3.11 and 3.12 refuse Path() while os.name names another system, so use the pure class.
            with (patch.object(devices.os, 'name', name), patch.object(devices.sys, 'platform', platform),
                  patch.object(devices, 'Path', path_class)):
                for path, service in rows:
                    with self.subTest(platform=platform, path=path):
                        self.assertEqual(devices.sync_location(path),
                                         {'service': service, 'obsidian_ios_folder': 'obsidian' in path})


@unittest.skipUnless(sys.platform == 'linux', 'the simulation reads /proc and needs symlinks')
class CloudVaultTest(FolderTest):
    def cloud(self, mode):
        self.vault = self.root / 'OneDrive - Örnek Şirketi/Belgeler/Beyin'
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.note = self.file(self.vault / 'knowledge/bahçe.md', '# Bahçe\n\nSardunya güneş ister.\n'.encode())
        self.python = cloud_python(self.root / 'python', self.vault.parents[1], mode)
        self.run_script(INSTALLER, '--vault', self.vault, '--state', self.state)

    def run_script(self, *args, payload=None, code=0):
        done = subprocess.run([self.python, '-I', *map(str, args)], cwd=self.vault, env=self.env,
                              input=json.dumps(payload or {}).encode(), capture_output=True, timeout=300)
        self.assertEqual(done.returncode, code, (args, done.stdout.decode(), done.stderr.decode()))
        return done.stdout.decode() + done.stderr.decode()

    def beyin(self, *args, **options):
        return self.run_script(self.vault / 'beyin.py', *args, **options)

    def note_edit(self, name, old, new, sha256=None, **options):
        sha256 = sha256 or json.loads(self.beyin('note-read', name))['sha256']
        return self.beyin('note-edit', '--file', '-', **options,
                          payload={'source': name, 'expected_sha256': sha256, 'edits': [{'old': old, 'new': new}]})

    def in_vault_module(self, code):
        """What `code` prints with Beyin's modules on the path, under the simulated service."""
        start = f'import sys; sys.path.insert(0, {str(self.vault / ".claude/scripts")!r}); from pathlib import Path; '
        start += f'vault, state = Path({str(self.vault)!r}), Path({str(self.state)!r}); '
        return self.run_script('-c', start + code)

    def test_an_ordinary_day(self):
        for mode in ('onedrive', 'drive'):
            with self.subTest(mode):
                self.setUp()
                self.cloud(mode)
                self.note_edit('knowledge/bahçe.md', 'güneş', 'bol güneş')
                self.assertIn('bol güneş', self.note.read_text(encoding='utf-8'))
                for body, step in (('Sardunya konuşuldu.', 'saksı al'), ('Toprak seçildi.', 'toprak al')):
                    saved = self.beyin('checkpoint', '--session', SESSION, '--file', '-', payload={
                        'card': {'label': 'oturum', 'body': body},
                        'threads': [{'heading': 'Bahçe', 'next_step': step}]})
                    self.assertEqual(json.loads(saved)['status'], 'succeeded')
                companion = next(self.vault.glob('*850-Companion'))
                self.assertIn('Toprak seçildi.', (companion / 'Last-Session.md').read_text(encoding='utf-8'))
                self.assertIn('toprak al', (companion / 'Threads.md').read_text(encoding='utf-8'))
                self.assertNotIn('kontrol edilemedi', self.beyin('recap', '--human'))
                self.assertIn('"active_threads": 1', self.beyin('triage'))
                self.assertIn('Core.md', self.in_vault_module(
                    'import json, beyin_v3_web as w; print(json.dumps(w.Core(vault, state).inventory()))'))

    def test_a_link_in_onedrive_stays_refused(self):
        self.cloud('onedrive')
        secret = self.file('dışarı/gizli.md', b'gizli\n')
        os.symlink(secret.parent, self.vault / 'junction-dış')
        os.symlink(self.note, self.vault / 'knowledge/bağ.md')
        sha256 = json.loads(self.beyin('note-read', 'knowledge/bahçe.md'))['sha256']
        for name, old, reason in (('junction-dış/gizli.md', 'gizli', 'symlink or junction path rejected'),
                                  ('knowledge/bağ.md', 'güneş', 'symlink source rejected')):
            with self.subTest(name=name):
                self.assertIn(reason, self.note_edit(name, old, 'açık', sha256=sha256, code=1))
        self.assertEqual(secret.read_bytes(), b'gizli\n')
        companion = next(self.vault.glob('*850-Companion')).rename(secret.with_name('companion'))
        os.symlink(companion, self.vault / 'junction-850-Companion')
        checks = self.in_vault_module(
            'import beyin_v3_update as u, beyin_v3_recap as r, beyin_v3_yakala as y, beyin_v3_checkpoint as c\n'
            'linked = vault / "junction-850-Companion"\n'
            'plain = vault / "knowledge/bahçe.md"\n'
            'print(u._is_link(linked), y._agent_reparse(linked),'
            ' r._safe_regular_file(linked / "Core.md", vault))\n'
            'print(u._is_link(plain), y._agent_reparse(plain), r._safe_regular_file(plain, vault))\n'
            'try: c._read_plain_note(linked / "Core.md", vault)\n'
            'except ValueError as exc: print(exc)\n')
        self.assertEqual(checks.splitlines(), ['True True False', 'False False True',
                                               'reparse point in companion path'])


class TildeTest(FolderTest):
    """A client that starts no shell hands over ~ as it is written in its settings."""

    def setUp(self):
        super().setUp()
        self.vault, self.state = self.root / 'kasa-Şule', self.root / 'state'
        self.vault.mkdir()

    def hook(self, *args, payload):
        cwd = self.root / 'cwd'
        cwd.mkdir()
        done = run_python(SCRIPTS / 'beyin_v3_hook.py', ['--vault', '~/kasa-Şule', *args], cwd,
                          isolated_env(self.root), payload)
        self.assertFalse((cwd / '~').exists())
        return done

    def test_state_inside_tilde_vault_is_refused(self):
        done = self.hook('--state', '~/kasa-Şule/state', '--harness', 'claude', '--event', 'SessionStart', payload={})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b'Runtime state must be outside vault', done.stderr)

    def test_hermes_receipt_gate_expands_tilde_vault(self):
        self.file(self.vault / '.beyin-preferences.json', b'{"receipt_gate": true}')
        done = self.hook('--state', '~/state', '--harness', 'hermes', '--event', 'Stop', '--hermes-receipt-gate',
                         payload={'session_id': 'test-session-1'})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout).get('receipt_gate'))

    def test_openbot_bridge_expands_tilde_vault_state_and_project(self):
        project = self.root / 'proje-1'
        project.mkdir()
        with patch.dict(os.environ, {'HOME': str(self.root), 'USERPROFILE': str(self.root),
                                     'APPDATA': str(self.root / 'appdata')}):
            planned = openbot.plan_openbot_bridge('~/kasa-Şule', ['~/proje-1'])
            self.assertEqual(planned['project_roots'], [str(project)])
            installed = openbot.install_openbot_bridge('~/kasa-Şule', '~/state', ['~/proje-1'])
            self.assertEqual(installed['status'], 'installed')
            self.assertTrue((project / 'AGENTS.md').is_file())
            removed = openbot.uninstall_openbot_bridge(['~/proje-1'], vault='~/kasa-Şule')
        self.assertEqual(removed['status'], 'uninstalled')
        self.assertGreater(removed['removed_count'], 0)
        with self.assertRaisesRegex(ValueError, 'requires a vault'):
            openbot.uninstall_openbot_bridge(['proje-1'], vault=None)


class MovedVaultHooksTest(FolderTest):
    """Claude Code and Kiro read exit code 2 as "block this prompt", and Python exits 2 when the hook script
    named by the old path is gone."""

    def setUp(self):
        super().setUp()
        self.vault, self.env = self.root / "Defne'nin Beyni ş", isolated_env(self.root / 'home')

    def install(self):
        self.vault.mkdir()
        install(self.vault, self.root / 'state', self.env).check_returncode()

    def settings(self, name, vault=None):
        return json.loads(((vault or self.vault) / name).read_text(encoding='utf-8'))

    def run_command(self, command, event, vault):
        payload = {'hook_event_name': event, 'session_id': 'moved', 'cwd': str(vault), 'prompt': 'Merhaba'}
        return subprocess.run(command, shell=True, input=json.dumps(payload).encode(), capture_output=True, cwd=vault,
                              env=self.env, timeout=120)

    def test_the_installed_commands_run_in_place_and_block_nothing_after_a_move(self):
        self.install()
        commands = {('claude', event): groups[0]['hooks'][0]['command']
                    for event, groups in self.settings(CLAUDE)['hooks'].items()}
        commands.update({('kiro', hook['trigger']): hook['action']['command'] for hook in self.settings(KIRO)['hooks']})
        self.assertEqual(len(commands), 10)
        opened = self.run_command(commands['claude', 'SessionStart'], 'SessionStart', self.vault)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn('hookSpecificOutput', json.loads(opened.stdout))
        moved = self.vault.rename(self.root / 'taşındı')
        for (client, event), command in commands.items():
            with self.subTest(client=client, event=event):
                done = self.run_command(command, event, moved)
                self.assertEqual((done.returncode, done.stdout), (0, b''), done.stderr)

    def test_both_powershell_guards_are_read_back(self):
        # The bridge asks Test-Path, the hooks of the vault ask .NET: doctor and rollback know both as Beyin's own.
        path = "C:/Defne''nin Beyni/.claude/scripts/beyin_v3_hook.py"
        for guard in (f"if (-not (Test-Path -LiteralPath '{path}' -PathType Leaf)) {{ exit 0 }}; ",
                      f"if (-not [IO.File]::Exists('{path}')) {{ exit 0 }}; ", ''):
            script = guard + f"& 'python.exe' '{path}' '--harness' 'claude'; exit $LASTEXITCODE"
            command = 'powershell.exe -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()
            with self.subTest(guard=guard[:24]):
                self.assertEqual(bridge.hook_arguments(command),
                                 ['python.exe', path.replace("''", "'"), '--harness', 'claude'])

    def test_repair_writes_the_same_commands_as_install(self):
        # Codex keeps its command: a change there asks the user for a new review.
        self.install()
        before = {name: self.settings(name) for name in (CLAUDE, KIRO, CODEX)}
        codex = before[CODEX]['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertFalse(codex.startswith('test -f'), codex)
        run_python(self.vault / 'beyin.py', ['hook-reconcile', '--force'], self.vault, self.env).check_returncode()
        self.assertEqual({name: self.settings(name) for name in before}, before)


@contextmanager
def without_os_link():
    """A Python built without os.link (Termux on Android)."""
    saved = os.__dict__.pop('link', None)
    try:
        yield
    finally:
        if saved is not None:
            os.link = saved


class NoHardLinksTest(FolderTest):
    """A missing os.link counts like a volume without hard links, never as an AttributeError."""

    def engine(self):
        (self.root / 'vault').mkdir()
        engine = SyncEngine(self.root / 'vault', self.root / 'state')
        self.addCleanup(engine.store.close)
        return engine

    def test_note_edit_on_a_fresh_state_finishes_and_adopts_homepages(self):
        engine, note = self.engine(), self.file('vault/Threads.md', b'alpha\nbeta\n')
        with without_os_link():
            engine.note_edit({'source': 'Threads.md', 'expected_sha256': engine.note_read('Threads.md')['sha256'],
                              'edits': [{'old': 'alpha', 'new': 'ALPHA'}]})
        self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
        json.loads((engine.state / homepages.SELECTIONS).read_text(encoding='utf-8'))
        self.assertEqual([path.name for path in engine.state.iterdir() if path.name.startswith('.beyin-')], [])

    def test_preferences_keep_an_exclusive_copy_beside_the_file(self):
        path = self.file('preferences.json', b'{"bad": ')
        with without_os_link():
            kept = preferences._keep_beside(path)
        self.assertEqual((kept.read_bytes(), path.read_bytes()), (b'{"bad": ', b'{"bad": '))

    @unittest.skipUnless(hasattr(os, 'link'), 'this Python has no os.link')
    def test_a_platform_with_hard_links_still_creates_the_file_through_one(self):
        # The fallback writes under the final name; only the link shows a complete file at once.
        engine, path = self.engine(), self.file('preferences.json', b'{"bad": ')
        with patch.object(os, 'link', wraps=os.link) as link:
            self.assertIsNone(homepages.adopt_existing(engine))
            kept = preferences._keep_beside(path)
        self.assertEqual([Path(call.args[1]) for call in link.call_args_list],
                         [engine.state / homepages.SELECTIONS, kept])

    def test_write_log_move_refuses_and_keeps_the_source(self):
        source, archive = self.file('source.md', b'kept\n'), self.root / 'arşiv.md'
        digest = hashlib.sha256(b'kept\n').hexdigest()
        with without_os_link(), self.assertRaises(OSError) as raised:
            writelog._move_without_replace(source, archive, digest)
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        with patch.object(os, 'link', side_effect=OSError(22, 'Incorrect function'), create=True):
            if os.name != 'nt':
                with self.assertRaises(OSError):
                    writelog._move_without_replace(source, archive, digest)
            self.assertEqual((source.read_bytes(), archive.exists()), (b'kept\n', False))
            with patch.object(os, 'name', 'nt'):  # a rename on Windows never replaces a file
                writelog._move_without_replace(source, archive, digest)
        self.assertEqual((archive.read_bytes(), source.exists()), (b'kept\n', False))

    def remove_a_changed_receipt(self):
        path, pending = self.file('receipt.md', b'changed since the preview\n'), self.root / 'pending'
        with self.assertRaisesRegex(receipt_forget.PreviewError, 'inspect the pending receipt'):
            receipt_forget._remove_checked(path, hashlib.sha256(b'previewed\n').digest(), pending)

    def test_receipt_forget_leaves_a_changed_receipt_for_the_owner(self):
        with without_os_link():
            self.remove_a_changed_receipt()
        self.assertEqual((self.root / 'pending/source').read_bytes(), b'changed since the preview\n')

    @unittest.skipUnless(hasattr(os, 'link'), 'this Python has no os.link')
    def test_receipt_forget_puts_a_changed_receipt_back_where_links_exist(self):
        self.remove_a_changed_receipt()
        self.assertEqual(self.names(), ['receipt.md'])
        self.assertEqual((self.root / 'receipt.md').read_bytes(), b'changed since the preview\n')

    def test_yakala_publishes_with_the_exclusive_rename_and_never_replaces(self):
        target, taken = self.root / 'result.json', self.file('taken.json', b'owner')
        with without_os_link():
            yakala._agent_create_bytes(target, b'complete')
            with self.assertRaises(FileExistsError):
                yakala._agent_create_bytes(taken, b'complete')
        self.assertEqual((target.read_bytes(), taken.read_bytes()), (b'complete', b'owner'))
        self.assertEqual(self.names(), ['result.json', 'taken.json'])

    def test_user_launcher_create_refuses_and_leaves_no_file(self):
        with without_os_link(), self.assertRaises(OSError) as raised:
            launcher.write_file(self.root / 'beyin', b'#!/bin/sh\n', create=True)
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(self.names(), [])


class TurkishLocaleTest(FolderTest):
    """Python 3.12's sqlite3 folds "I" with the C locale: under tr_TR "INSERT" is not taken as DML, and an
    ignored insert reports rowcount -1, which reads as true."""

    def setUp(self):
        previous = locale.setlocale(locale.LC_CTYPE)
        try:
            locale.setlocale(locale.LC_CTYPE, 'tr_TR.UTF-8')
        except locale.Error:
            self.skipTest('tr_TR.UTF-8 locale is not installed')
        self.addCleanup(locale.setlocale, locale.LC_CTYPE, previous)
        super().setUp()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()

    def test_reopening_the_index_keeps_the_write_log_in_place(self):
        SyncEngine(self.vault, self.state).store.close()
        (self.state / 'writes.sqlite3').touch()  # the log exists once a CLI write ran
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertIsNone(engine.store.write_log_generation)

    def test_a_repeated_turn_counts_one_injection(self):
        self.state.mkdir()
        records = [{'id': 'note1', 'source': 'knowledge/note1.md', 'visibility': 'public'}]
        for _ in range(2):
            usage.record_injected(self.state, records, session='session', turn='one')
        with closing(sqlite3.connect(self.state / usage.DATABASE)) as db:
            self.assertEqual(db.execute("SELECT injected FROM notes WHERE id='note1'").fetchone(), (1,))

    def test_a_release_is_announced_once(self):
        (self.vault / '.beyin-version').write_text('3.0.2')
        found = releases.release_metadata(fixture('3.1.0')), '"synthetic-etag"'
        with clean_environ(BEYIN_V3_NO_SPAWN='1'), patch.object(releases, 'fetch_metadata', return_value=found):
            releases.refresh(self.state, now=1000)
            self.assertIn('3.1.0', releases.notification(self.vault, self.state, now=1001))
            self.assertEqual(releases.notification(self.vault, self.state, now=1001), '')


if __name__ == '__main__':
    unittest.main()
