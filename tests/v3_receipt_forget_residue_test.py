"""receipt-forget leaves no copy of the forgotten receipt in local state, and a removal caused by a
synced deletion marker (not by this device) is reported instead of happening silently."""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from v3_package_helpers import install, isolated_env, run_python


def _state_hits(state, token):
    """Every state file, and every row of every memory.sqlite3 table, that still holds token."""
    hits = sorted(p.relative_to(state).as_posix() for p in state.rglob('*')
                  if p.is_file() and not p.is_symlink() and token.encode() in p.read_bytes())
    database = state / 'memory.sqlite3'
    if database.exists():
        with closing(sqlite3.connect(database)) as db:
            for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for row in db.execute(f'SELECT * FROM "{table}"'):
                    if any(token in str(value) for value in row):
                        hits.append('table:' + table)
                        break
    return hits


class ReceiptForgetResidueTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.env = isolated_env(self.root / 'home')
        self.vault, self.state = self.make_vault('vault')

    def make_vault(self, name):
        vault, state = self.root / name, self.root / (name + '-state')
        vault.mkdir()
        self.assertEqual(install(vault, state, self.env).returncode, 0)
        (vault / 'note.md').write_text('Synthetic note', encoding='utf-8')
        return vault, state

    def command(self, *args, vault=None):
        done = run_python((vault or self.vault) / 'beyin.py', ['--json', *args], vault or self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def view_receipt(self, key, summary, vault=None):
        """A receipt citing a generated receipt view is also tracked in the view quarantine table."""
        vault = vault or self.vault
        self.command('receipt', '--event-id', 'first-SYNTHETIC', '--ref', 'note.md', '--summary', 'first',
                     vault=vault)
        view = sorted((vault / 'daily/v3').glob('*.md'))[0].relative_to(vault).as_posix()
        self.command('receipt', '--event-id', key, '--ref', view, '--summary', summary, vault=vault)
        self.command('sync', vault=vault)
        return vault / 'receipts' / (hashlib.sha256(key.encode()).hexdigest() + '.md')

    def test_apply_clears_every_state_copy_of_the_event_id(self):
        key = 'acquire-SYNTHETICCO-plan-CANARYID7'
        self.view_receipt(key, 'Summary CANARYSUM7')
        self.assertIn('table:receipt_view_receipts', _state_hits(self.state, 'CANARYID7'))
        result = self.command('receipt-forget', '--event-id', key, '--apply')
        self.assertEqual(result['status'], 'forgotten')
        self.assertEqual(_state_hits(self.state, 'CANARYID7'), [])
        self.assertEqual(_state_hits(self.state, 'CANARYSUM7'), [])
        self.assertNotIn('CANARYID7', json.dumps(result))

    def test_synced_marker_clears_view_table_and_is_reported(self):
        key = 'acquire-SYNTHETICCO-plan-CANARYID8'
        source = self.view_receipt(key, 'Summary CANARYSUM8')
        digest = source.stem
        other, other_state = self.make_vault('other')
        (other / 'receipts').mkdir(exist_ok=True)
        shutil.copy2(source, other / 'receipts' / source.name)
        self.command('sync', vault=other)
        self.assertIn('table:receipt_view_receipts', _state_hits(other_state, 'CANARYID8'))

        # The owner forgets the receipt here; this device removes its own row and is not told twice.
        result = self.command('receipt-forget', '--event-id', key, '--apply')
        self.assertEqual(result['status'], 'forgotten')
        self.assertNotIn('receipt_forgotten_by_marker', json.dumps(self.command('sync', '--full')))

        # Only the marker reaches the other device: its removal is reported by hash, never by id.
        marker = source.with_suffix('.forgotten')
        shutil.copy2(marker, other / 'receipts' / marker.name)
        out = self.command('sync', vault=other)
        reported = [w for w in out['warnings'] if w.get('kind') == 'receipt_forgotten_by_marker']
        self.assertEqual([w['source'] for w in reported], ['receipts/' + digest + '.forgotten'], out)
        # Surfaced like other actionable sync warnings (SessionStart count, doctor) for that sync.
        self.assertEqual(out['status'], 'degraded', out)
        self.assertNotIn('CANARYID8', json.dumps(out))
        self.assertEqual(_state_hits(other_state, 'CANARYID8'), [])
        self.assertEqual(self.command('receipt-forget-preview', '--hash', digest, vault=other)['indexed_rows'], 0)
        # Reported once, when the row is removed; later syncs stay quiet.
        later = self.command('sync', '--full', vault=other)
        self.assertNotIn('receipt_forgotten_by_marker', json.dumps(later))
        self.assertEqual(later['status'], 'succeeded', later)

    def test_planted_markers_do_not_remove_receipts_silently(self):
        for index in range(2):
            self.command('receipt', '--event-id', f'work-{index}', '--ref', 'note.md',
                         '--summary', f'Important outcome {index}')
        sources = sorted((self.vault / 'receipts').glob('*.md'))
        for path in sources:
            (path.parent / (path.stem + '.forgotten')).write_bytes(b'')
        out = self.command('sync')
        reported = sorted(w['source'] for w in out['warnings'] if w.get('kind') == 'receipt_forgotten_by_marker')
        self.assertEqual(reported, sorted('receipts/' + p.stem + '.forgotten' for p in sources), out)
        self.assertNotIn('work-', json.dumps(out))

    def test_apply_scrubs_the_mutation_queue(self):
        self.command('mutation-queue', '--enable')
        payload = {'event_id': 'q-ev-CANARYQID', 'summary': 'Queued CANARYQ5150 outcome', 'refs': ['note.md']}
        request = self.root / 'm.json'
        request.write_text(json.dumps({'action': 'receipt', 'source': 'receipts', 'mutation_id': 'client-0001',
                                       'payload': payload}), encoding='utf-8')
        self.command('mutation-queue', '--enqueue', '--file', str(request))
        self.assertEqual(self.command('mutation-queue', '--replay')['applied'], 1)
        # A second, still pending copy of the same receipt (another client, another id).
        pending = self.root / 'p.json'
        pending.write_text(json.dumps({'action': 'receipt', 'source': 'receipts', 'mutation_id': 'client-0002',
                                       'payload': dict(payload, summary='Pending CANARYQ5150')}), encoding='utf-8')
        self.command('mutation-queue', '--enqueue', '--file', str(pending))
        other = self.root / 'o.json'
        other.write_text(json.dumps({'action': 'receipt', 'source': 'receipts', 'payload': {
            'event_id': 'unrelated-1', 'summary': 'Unrelated KEEPME', 'refs': ['note.md']}}), encoding='utf-8')
        self.command('mutation-queue', '--enqueue', '--file', str(other))

        plan = self.command('receipt-forget', '--event-id', 'q-ev-CANARYQID')
        self.assertEqual(plan['mutation_queue_records'], 2)
        self.assertNotIn('CANARYQ', json.dumps(plan))
        result = self.command('receipt-forget', '--event-id', 'q-ev-CANARYQID', '--apply')
        self.assertEqual(result['status'], 'forgotten')
        self.assertEqual(result['queue_records_scrubbed'], 2)
        self.assertNotIn('mutation_queue', result['uninspected'])
        self.assertEqual(_state_hits(self.state, 'CANARYQ'), [])
        listed = json.dumps(self.command('mutation-queue', '--list'))
        self.assertNotIn('CANARYQ', listed)
        self.assertIn('KEEPME', listed)
        # A resend of a scrubbed mutation stays a no-op instead of queueing the text again.
        again = self.command('mutation-queue', '--enqueue', '--file', str(request))
        self.assertTrue(again.get('duplicate'), again)
        self.assertEqual(_state_hits(self.state, 'CANARYQ'), [])

    def test_busy_queue_lock_never_aborts_a_committed_forget(self):
        """The queue scrub runs after the vault transaction committed; a busy queue lock (a long replay)
        must not turn that forget into an error with the generated views left unrefreshed."""
        key = 'ev-LOCKCANARY'
        self.command('receipt', '--event-id', key, '--ref', 'note.md', '--summary', 'Secret LOCKSUM9 outcome')
        self.command('mutation-queue', '--enable')
        request = self.root / 'u.json'
        request.write_text(json.dumps({'action': 'receipt', 'source': 'receipts', 'payload': {
            'event_id': 'unrelated-1', 'summary': 'Unrelated', 'refs': ['note.md']}}), encoding='utf-8')
        self.command('mutation-queue', '--enqueue', '--file', str(request))

        def views():
            return sorted(p.relative_to(self.vault).as_posix() for p in self.vault.rglob('*.md')
                          if not p.relative_to(self.vault).as_posix().startswith('receipts/')
                          and 'LOCKSUM9' in p.read_text(encoding='utf-8', errors='replace'))
        self.assertTrue(views())

        holder = subprocess.Popen(
            [sys.executable, '-c',
             'import sys, time; sys.path.insert(0, sys.argv[1]);'
             'from beyin_v3_mutation import _queue_lock;'
             'lock = _queue_lock(sys.argv[2]); lock.__enter__(); print("held", flush=True); time.sleep(300)',
             str(self.vault / '.claude' / 'scripts'), str(self.state)],
            env=self.env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        try:
            result = self.command('receipt-forget', '--event-id', key, '--apply')
        finally:
            holder.kill()
            holder.stdout.close()
        self.assertEqual(result['status'], 'forgotten', result)
        self.assertEqual(result['view_sync'], 'succeeded', result)
        self.assertIsNone(result['queue_records_scrubbed'], result)
        self.assertIn('mutation_queue', result['uninspected'])
        self.assertEqual(views(), [])
        self.assertNotIn('LOCKSUM9', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
