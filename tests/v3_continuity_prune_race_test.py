"""Concurrent topic-refs pruning must not abort remember() or drop the caller's anchor."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_continuity as continuity


class ContinuityPruneRaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='continuity-prune-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.note = self.vault / 'notes' / 'topic.md'
        self.note.parent.mkdir(parents=True)
        self.note.write_text('Alpha architecture decision details.', encoding='utf-8')
        self.record = self.store.ingest({
            'id': 'notes/topic.md',
            'source': 'notes/topic.md',
            'title': 'Alpha',
            'text': 'Alpha architecture decision details.',
            'kind': 'note',
            'status': 'active',
            'updated_at': '2026-10-01T00:00:00Z',
        })

    def test_vanished_peer_file_during_prune_does_not_abort_or_wipe_previous(self):
        delivered = runtime.PackedContext({'records': [self.record]})
        # Establish an initial anchor for this session.
        continuity.remember(self.store, 'claude', 'sess-main', 'alpha architecture', delivered, now=1000.0)
        path = continuity._path(self.store, 'claude', 'sess-main')
        self.assertTrue(path.is_file())

        # Create a peer file that vanishes between glob() and stat() during pruning.
        peer = path.parent / ('0' * 64 + '.json')
        peer.write_text('{}', encoding='utf-8')

        original_stat = Path.stat

        def flaky_stat(self_path, *args, **kwargs):
            if self_path == peer:
                raise FileNotFoundError(str(peer))
            return original_stat(self_path, *args, **kwargs)

        with patch.object(Path, 'stat', flaky_stat):
            continuity.remember(self.store, 'claude', 'sess-main', 'alpha decision', delivered, now=1100.0)

        self.assertTrue(path.is_file(), 'vanished peer file must not delete the caller anchor')
        saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved['at'], 1100.0, 'remember() must persist the updated anchor timestamp')

    def test_vanished_candidate_during_eviction_does_not_abort_write(self):
        delivered = runtime.PackedContext({'records': [self.record]})
        folder = self.state / 'topic-refs'
        folder.mkdir(parents=True, exist_ok=True)
        # Fill above MAX_SESSIONS so eviction runs.
        for i in range(continuity.MAX_SESSIONS + 2):
            peer = folder / (f'{i:064x}.json')
            peer.write_text('{}', encoding='utf-8')
            os.utime(peer, (100 + i, 100 + i))

        original_remove = continuity.remove_file

        def flaky_remove(target):
            if Path(target).name.startswith('0000000000'):
                raise FileNotFoundError(str(target))
            return original_remove(target)

        with patch.object(continuity, 'remove_file', side_effect=flaky_remove):
            continuity.remember(self.store, 'claude', 'sess-new', 'alpha architecture', delivered, now=1200.0)

        path = continuity._path(self.store, 'claude', 'sess-new')
        self.assertTrue(path.is_file(), 'eviction race must not prevent writing the new anchor')


if __name__ == '__main__':
    unittest.main()
