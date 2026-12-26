"""Writers that meet: compaction against a note edit, and small files another program holds open. Synthetic data."""
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import importlib.util
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_dedupe
import beyin_v3_hygiene
import beyin_v3_notes as notes
import beyin_v3_preferences
import beyin_v3_releases
import beyin_v3_update
import beyin_v3_workspaces
import beyin_v3_yakala
from beyin_v3_sync import SyncEngine

NOW = datetime(2026, 10, 25, tzinfo=timezone.utc)
LIVE = '850-Companion/Last-Session.md'
ARCHIVE = '850-Companion/Arşiv/Last-Session-2026-10.md'
LEDGER = '850-Companion/Kararlar.md'


def paused_compact(vault, state, window, ready, resume, output):
    original_write, original_plan = compact._write, compact.plan

    def pause():
        ready.set()
        if not resume.wait(40):
            raise TimeoutError('test did not release compaction')

    def write(path, text):
        relative = Path(path).relative_to(vault).as_posix()
        if relative == window:
            pause()
        original_write(path, text)

    def plan(*args):
        if window == 'plan':
            pause()
        return original_plan(*args)

    compact._write, compact.plan = write, plan
    output.put(compact.compact(vault, state, now=NOW))


def edit_contender(vault, state, request, output):
    # Bound lock contention, not scheduling: parent keeps compact paused until
    # this child has either committed or returned a visible conflict.
    original = notes.locked

    @contextmanager
    def bounded(engine, timeout=15):
        with original(engine, timeout=0.25) as folder:
            yield folder

    notes.locked = bounded
    engine = SyncEngine(vault, state)
    try:
        output.put(engine.note_edit(request))
    except notes.NoteConflict as exc:
        output.put({'status': 'conflict', 'reason': str(exc)})
    finally:
        engine.store.close()


def hold_notes(vault, ready, resume):
    with notes.vault_locked(vault):
        ready.set()
        resume.wait(40)


class NoteCompactLockTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.write(LIVE, '# Handoff\r\n\r\n## 2026-10-01 09:00\r\nOLD_CARD\r\n'
                   '**Decision:** Synthetic choice.\r\n' + 'old data ' * 130 + '\r\n\r\n'
                   '## 2026-10-25 09:00\r\nCURRENT_CARD\r\n')
        # A private archive as this command writes it; compaction never appends to one that is not.
        self.write(ARCHIVE, '\ufeff---\r\n{"kind":"note","visibility":"private"}\r\n---\r\n'
                   '# Archive\r\nARCHIVE_ANCHOR\r\n')
        self.write(LEDGER, '---\r\n{"kind":"note","remote_allowed":false}\r\n---\r\n'
                   '# Decisions\r\nLEDGER_ANCHOR\r\n')
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, 'Last-Session.md': 1000}), encoding='utf-8')

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def stop(self, child):
        if child.is_alive():
            child.terminate()
        child.join(10)

    def race(self, window, source, anchor):
        ctx = mp.get_context('spawn')
        ready, resume = ctx.Event(), ctx.Event()
        compact_out, edit_out = ctx.Queue(), ctx.Queue()
        raw = (self.vault / source).read_bytes()
        request = {'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                   'edits': [{'old': anchor, 'new': anchor + '\r\nFRESH_UPDATE'}]}
        slow = ctx.Process(target=paused_compact,
                           args=(self.vault, self.state, window, ready, resume, compact_out))
        slow.start()
        self.addCleanup(self.stop, slow)
        try:
            self.assertTrue(ready.wait(20), 'compaction never reached the write window')
            # A separate state proves that only the vault lock coordinates them.
            fast = ctx.Process(target=edit_contender,
                               args=(self.vault, self.root / 'other-state', request, edit_out))
            fast.start()
            self.addCleanup(self.stop, fast)
            fast.join(20)
            self.assertFalse(fast.is_alive(), 'writer hung')
            self.assertEqual(fast.exitcode, 0)
            edited = edit_out.get(timeout=2)
        finally:
            resume.set()
        slow.join(20)
        self.assertFalse(slow.is_alive(), 'compaction hung')
        self.assertEqual(slow.exitcode, 0)
        compacted = compact_out.get(timeout=2)
        self.assertEqual(compacted['status'], 'compacted')
        final = (self.vault / source).read_bytes()
        self.assertFalse(edited['status'] == 'written' and b'FRESH_UPDATE' not in final,
                         'both writers succeeded but compaction lost the update')
        self.assertEqual(edited['status'], 'conflict')
        # A rebuilt targeted edit after compaction succeeds, preserving both changes.
        engine = SyncEngine(self.vault, self.state)
        try:
            request['expected_sha256'] = engine.note_read(source)['sha256']
            self.assertEqual(engine.note_edit(request)['status'], 'written')
        finally:
            engine.store.close()
        self.assertIn(b'FRESH_UPDATE', (self.vault / source).read_bytes())
        self.assertIn(b'OLD_CARD', (self.vault / ARCHIVE).read_bytes())
        self.assertNotIn(b'OLD_CARD', (self.vault / LIVE).read_bytes())
        self.assertIn(b'Synthetic choice.', (self.vault / LEDGER).read_bytes())

    def test_plan_read_is_inside_the_note_lock(self):
        self.race('plan', LIVE, 'CURRENT_CARD')

    def test_late_live_write_cannot_erase_a_successful_note_edit(self):
        self.race(LIVE, LIVE, 'CURRENT_CARD')

    def test_archive_append_shares_the_note_lock(self):
        self.race(ARCHIVE, ARCHIVE, 'ARCHIVE_ANCHOR')

    def test_decision_ledger_append_shares_the_note_lock(self):
        self.race(LEDGER, LEDGER, 'LEDGER_ANCHOR')

    def test_note_lock_blocks_compact_and_bootstrap_and_survives_process_death(self):
        ctx = mp.get_context('spawn')
        ready, resume = ctx.Event(), ctx.Event()
        child = ctx.Process(target=hold_notes, args=(self.vault, ready, resume))
        child.start()
        self.addCleanup(self.stop, child)
        try:
            self.assertTrue(ready.wait(20))
            before = (self.vault / LIVE).read_bytes()
            lock = self.vault / notes.LOCAL_DIRECTORY / 'writer.lock'
            self.assertTrue(lock.exists())
            original = notes.vault_locked
            with patch.object(compact, 'vault_locked', lambda vault: original(vault, timeout=0.1)):
                self.assertEqual(compact.compact(self.vault, self.state)['status'], 'conflict')
            with patch.object(notes, 'vault_locked', lambda vault: original(vault, timeout=0.1)):
                with self.assertRaises(notes.NoteConflict):
                    companion.initialize(self.vault, self.state)
            # DB -> note lock is nonblocking: pending note recovery is deferred.
            engine = SyncEngine(self.vault, self.state)
            try:
                intent = engine.journal / 'synthetic.json'
                intent.write_text(json.dumps({'kind': 'note', 'source': 'notes/pending.md',
                                             'old_hash': None, 'content': 'Recovered note\n'}), encoding='utf-8')
                engine.sync()
                self.assertTrue(intent.exists())
                self.assertFalse((self.vault / 'notes/pending.md').exists())
            finally:
                engine.store.close()
            self.assertEqual((self.vault / LIVE).read_bytes(), before)
        finally:
            child.terminate()
            child.join(10)
        self.assertTrue(lock.exists())  # release never unlinks the persistent file
        engine = SyncEngine(self.vault, self.state)
        try:
            engine.sync()
            self.assertFalse(intent.exists())
            self.assertEqual((self.vault / 'notes/pending.md').read_bytes(), b'Recovered note\n')
        finally:
            engine.store.close()
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')

    def test_bootstrap_cannot_overwrite_a_note_edit_created_starter(self):
        engine = SyncEngine(self.vault, self.state)
        try:
            source = '850-Companion/Core.md'
            engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'Custom identity\r\n'})
            companion.initialize(self.vault, self.state)
            self.assertEqual((self.vault / source).read_bytes(), b'Custom identity\r\n')
        finally:
            engine.store.close()

    def test_common_lock_io_failure_is_visible_and_preserves_notes(self):
        before = (self.vault / LIVE).read_bytes()
        with patch.object(compact, 'vault_locked', side_effect=OSError('synthetic lock failure')):
            result = compact.compact(self.vault, self.state, now=NOW)
        self.assertEqual(result['status'], 'needs_attention')
        self.assertIn('cannot acquire note lock', result['reason'])
        self.assertEqual((self.vault / LIVE).read_bytes(), before)


class BrieflyLockedTargetTest(unittest.TestCase):
    """Cards, settings and the installer wait out a short Windows lock like sync and update do."""

    def writers(self, root):
        state = root / 'state'
        state.mkdir()
        return {
            'card': (root / 'card.md', lambda: beyin_v3_yakala._atomic_text(root / 'card.md', 'x')),
            'yakala bytes': (root / 'a.bin', lambda: beyin_v3_yakala.write_file(root / 'a.bin', b'x')),
            # What the installer uses.
            'install': (root / 'b.bin', lambda: beyin_v3_update.atomic(root / 'b.bin', b'x')),
            'preferences': (beyin_v3_preferences.preferences_path(root),
                            lambda: beyin_v3_preferences.save(root, {}, 'normal')),
            'daily layout': (beyin_v3_preferences._daily_layout_path(root),
                             lambda: beyin_v3_preferences.save_daily_layout(root, 'v3')),
            'hygiene': (state / 'hygiene.json', lambda: beyin_v3_hygiene.save_settings(state, {})),
            'inbox': (state / 'inbox-report.json', lambda: beyin_v3_hygiene.save_inbox_settings(state, {})),
            'dedupe': (state / 'context-dedupe.json', lambda: beyin_v3_dedupe.save_settings(state, True)),
            'release state': (state / 'r.json', lambda: beyin_v3_releases.atomic_json(state / 'r.json', {})),
            'workspaces': (root / beyin_v3_workspaces.WORKSPACES_FILE,
                           lambda: beyin_v3_workspaces._save_registry(root, {'schema_version': 1})),
        }

    @unittest.skipUnless(os.name == 'nt', 'Windows sharing semantics')
    def test_write_waits_for_a_target_held_open_briefly(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    write()
                    # GENERIC_READ, shared for reading and writing but not for deletion: how an editor opens it.
                    handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0, None)
                    self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
                    timer = threading.Timer(0.05, kernel.CloseHandle, (handle,))
                    timer.start()
                    try:
                        write()
                    finally:
                        timer.join()

    def test_the_hotkey_copy_keeps_the_original_refusal(self):
        """`yakala kur` copies beyin_v3_yakala.py alone; that copy has no beyin_v3_sync to wait with (#501)."""
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / 'beyin_v3_yakala.py'
            copy.write_bytes(Path(beyin_v3_yakala.__file__).read_bytes())
            lone = importlib.util.spec_from_file_location('v3_brief_lock_copy', copy)
            alone = importlib.util.module_from_spec(lone)
            lone.loader.exec_module(alone)
            refused = PermissionError(errno.EACCES, 'denied')
            refused.winerror = 5
            with patch.dict(sys.modules, {'beyin_v3_sync': None}), \
                    patch.object(os, 'replace', side_effect=refused), self.assertRaises(PermissionError) as caught:
                alone._atomic_text(Path(temporary) / 'card.md', 'x')
            self.assertIs(caught.exception, refused)
            self.assertEqual([entry.name for entry in Path(temporary).iterdir() if entry.is_file()], [copy.name])

    def test_posix_refusal_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    with patch.object(os, 'replace', side_effect=PermissionError(errno.EACCES, 'denied')) as replace, \
                            patch.object(time, 'sleep') as sleep, self.assertRaises(PermissionError):
                        write()
                    sleep.assert_not_called()
                    self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
