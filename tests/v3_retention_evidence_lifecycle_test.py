"""Lifecycle parity for writes.sqlite3 receipt context and evidence snapshots.

`beyin_v3_writelog.remember_receipt` stores two paired tables keyed by the receipt
payload fingerprint: `receipt_write_context` and `receipt_evidence_snapshot`.
Retention (`state-compact`) and explicit forgetting (local apply and synced
`.forgotten` markers) must keep both tables bounded and free of forgotten/orphaned rows.
"""
from contextlib import closing
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import install, isolated_env


class RetentionEvidenceLifecycleTest(unittest.TestCase):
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
        return vault, state

    def command(self, *args, vault=None, session=None, request=None, env=None):
        vault = vault or self.vault
        run_env = dict(self.env if env is None else env)
        if session:
            run_env['CLAUDE_CODE_SESSION_ID'] = session
        done = subprocess.run(
            [sys.executable, str(vault / 'beyin.py'), '--json', *args],
            cwd=str(vault),
            env=run_env,
            input=None if request is None else json.dumps(request),
            text=True,
            encoding='utf-8',
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def create_verified_receipt(self, event_id, note, session, vault=None):
        vault = vault or self.vault
        self.command('note-create', '--file', '-',
                     request={'source': note, 'text': 'Synthetic body for ' + event_id},
                     vault=vault, session=session)
        return self.command('receipt', '--event-id', event_id, '--ref', note,
                            '--summary', 'Verified summary ' + event_id,
                            '--harness', 'claude', '--session', session, vault=vault)

    def table_counts(self, state):
        db_path = state / 'writes.sqlite3'
        if not db_path.exists():
            return {}
        with closing(sqlite3.connect(db_path)) as db:
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return {
                name: db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                for name in ('receipt_write_context', 'receipt_evidence_snapshot')
                if name in tables
            }

    def test_state_compact_prunes_expired_evidence_snapshots(self):
        self.create_verified_receipt('ev-age-1', 'notes/a1.md', 'sess-age-1')
        self.create_verified_receipt('ev-age-2', 'notes/a2.md', 'sess-age-2')
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 2,
            'receipt_evidence_snapshot': 2,
        })
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db, db:
            db.execute('UPDATE receipt_write_context SET cutoff=cutoff-31*86400')
            db.execute('UPDATE receipt_evidence_snapshot SET cutoff=cutoff-31*86400')

        plan = self.command('state-compact', '--dry-run')
        self.assertEqual(plan['write_log_prunable'], 4, plan)
        result = self.command('state-compact')
        self.assertEqual(result['write_log_removed'], 4, result)
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 0,
            'receipt_evidence_snapshot': 0,
        })

    def test_state_compact_removes_orphaned_evidence_snapshots(self):
        self.create_verified_receipt('ev-orphan-1', 'notes/o1.md', 'sess-orphan-1')
        self.create_verified_receipt('ev-keep-1', 'notes/o2.md', 'sess-keep-1')
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db, db:
            # Simulate a context row already pruned by an older version or clock skew.
            db.execute('DELETE FROM receipt_write_context WHERE rowid = (SELECT MIN(rowid) FROM receipt_write_context)')
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 1,
            'receipt_evidence_snapshot': 2,
        })

        self.command('state-compact')
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 1,
            'receipt_evidence_snapshot': 1,
        })

    def test_receipt_forget_apply_clears_write_context_and_evidence_snapshot(self):
        first = self.create_verified_receipt('ev-forget-1', 'notes/f1.md', 'sess-forget-1')
        self.create_verified_receipt('ev-keep-2', 'notes/f2.md', 'sess-keep-2')
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 2,
            'receipt_evidence_snapshot': 2,
        })

        out = self.command('receipt-forget', '--event-id', first['event_id'], '--apply')
        self.assertEqual(out['status'], 'forgotten', out)
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 1,
            'receipt_evidence_snapshot': 1,
        })

    def test_synced_forgotten_marker_clears_write_context_and_evidence_snapshot(self):
        target = self.create_verified_receipt('ev-sync-forget', 'notes/sf1.md', 'sess-sf-1')
        self.create_verified_receipt('ev-sync-keep', 'notes/sf2.md', 'sess-sf-2')
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 2,
            'receipt_evidence_snapshot': 2,
        })

        other, _ = self.make_vault('other')
        (other / 'notes').mkdir(exist_ok=True)
        (other / 'receipts').mkdir(exist_ok=True)
        shutil.copy2(self.vault / 'notes/sf1.md', other / 'notes/sf1.md')
        source = self.vault / target['source']
        shutil.copy2(source, other / target['source'])
        self.command('sync', vault=other)
        self.command('receipt-forget', '--event-id', target['event_id'], '--apply', vault=other)

        marker = other / source.relative_to(self.vault).with_suffix('.forgotten')
        shutil.copy2(marker, self.vault / marker.relative_to(other))
        out = self.command('sync')
        self.assertEqual(out['status'], 'degraded', out)
        self.assertEqual(self.table_counts(self.state), {
            'receipt_write_context': 1,
            'receipt_evidence_snapshot': 1,
        })


if __name__ == '__main__':
    unittest.main()
