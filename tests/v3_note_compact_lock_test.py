"""Synthetic, deterministic cross-process races at compaction's late write windows."""
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_notes as notes
from beyin_v3_sync import SyncEngine

NOW = datetime(2026, 10, 25, tzinfo=timezone.utc)
LIVE = '850-Companion/Last-Session.md'
ARCHIVE = '850-Companion/Arşiv/Last-Session-2026-10.md'
LEDGER = '850-Companion/Kararlar.md'


def paused_compact(vault, state, window, ready, resume, output):
    method = 'plan' if window == 'plan' else '_write'
    original = getattr(compact, method)

    def pause(*args):
        if window == 'plan' or Path(args[0]).relative_to(vault).as_posix() == window:
            ready.set()
            if not resume.wait(40):
                raise TimeoutError('test did not release compaction')
        return original(*args)

    with patch.object(compact, method, pause):
        output.put(compact.compact(vault, state, now=NOW)['status'])


def hold_notes(vault, ready, resume, output):
    with notes.vault_locked(vault):
        ready.set()
        resume.wait(40)


class NoteCompactLockTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

    def start(self, target, *args):
        ctx = mp.get_context('spawn')
        ready, resume, output = ctx.Event(), ctx.Event(), ctx.Queue()
        child = ctx.Process(target=target, args=(self.vault, *args, ready, resume, output))
        child.start()
        self.addCleanup(self.stop, child)
        self.assertTrue(ready.wait(20), 'writer never reached the lock window')
        return child, resume, output

    def stop(self, child):
        if child.is_alive():
            child.terminate()
        child.join(10)

    def engine(self, state):
        engine = SyncEngine(self.vault, state)
        self.addCleanup(engine.store.close)
        return engine

    def race(self, window, source, anchor):
        raw = (self.vault / source).read_bytes()
        request = {'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                   'edits': [{'old': anchor, 'new': anchor + '\r\nFRESH_UPDATE'}]}
        slow, resume, output = self.start(paused_compact, self.state, window)
        try:
            # Different state, same vault. The parent is the competing writer.
            engine = self.engine(self.root / 'other-state')
            original = notes.locked
            with patch.object(notes, 'locked', lambda engine: original(engine, timeout=0.25)):
                with self.assertRaises(notes.NoteConflict):
                    engine.note_edit(request)
        finally:
            resume.set()
        slow.join(20)
        self.assertEqual(slow.exitcode, 0)
        self.assertEqual(output.get(timeout=2), 'compacted')
        engine = self.engine(self.state)
        request['expected_sha256'] = engine.note_read(source)['sha256']
        self.assertEqual(engine.note_edit(request)['status'], 'written')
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
        child, _, _ = self.start(hold_notes)
        before = (self.vault / LIVE).read_bytes()
        lock = self.vault / notes.LOCAL_DIRECTORY / 'writer.lock'
        self.assertTrue(lock.exists())
        original = notes.vault_locked

        def bounded(vault):
            return original(vault, timeout=0.1)

        with patch.object(compact, 'vault_locked', bounded), patch.object(notes, 'vault_locked', bounded):
            self.assertEqual(compact.compact(self.vault, self.state)['status'], 'conflict')
            with self.assertRaises(notes.NoteConflict):
                companion.initialize(self.vault, self.state)
        # DB -> note lock is nonblocking: pending note recovery is deferred.
        engine = self.engine(self.state)
        intent = engine.journal / 'synthetic.json'
        intent.write_text(json.dumps({'kind': 'note', 'source': 'notes/pending.md',
                                     'old_hash': None, 'content': 'Recovered note\n'}), encoding='utf-8')
        engine.sync()
        self.assertTrue(intent.exists())
        self.assertFalse((self.vault / 'notes/pending.md').exists())
        self.assertEqual((self.vault / LIVE).read_bytes(), before)
        self.stop(child)
        self.assertTrue(lock.exists())  # release never unlinks the persistent file
        engine.sync()
        self.assertFalse(intent.exists())
        self.assertEqual((self.vault / 'notes/pending.md').read_bytes(), b'Recovered note\n')
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')

    def test_bootstrap_cannot_overwrite_a_note_edit_created_starter(self):
        engine = self.engine(self.state)
        source = '850-Companion/Core.md'
        engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'Custom identity\r\n'})
        companion.initialize(self.vault, self.state)
        self.assertEqual((self.vault / source).read_bytes(), b'Custom identity\r\n')

    def test_common_lock_io_failure_is_visible_and_preserves_notes(self):
        before = (self.vault / LIVE).read_bytes()
        with patch.object(compact, 'vault_locked', side_effect=OSError('synthetic lock failure')):
            result = compact.compact(self.vault, self.state, now=NOW)
        self.assertEqual(result['status'], 'needs_attention')
        self.assertIn('cannot acquire note lock', result['reason'])
        self.assertEqual((self.vault / LIVE).read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
