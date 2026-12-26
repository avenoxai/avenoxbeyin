"""session-undo recovery: the documented rerun after an interrupted apply commits the reviewed plan,
restore journals are read without blocking, and a journal this index cannot rerun does not block it."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine
from v3_package_helpers import inherited_env


def session_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


# Runs a reviewed plan and dies like a killed process after the given number of restore writes.
CRASH = """
import os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
import beyin_v3_writelog as log
engine = SyncEngine(sys.argv[2], sys.argv[3])
original, after, calls = log._rewrite, int(sys.argv[6]), []
def crash(*args):
    original(*args)
    calls.append(1)
    if len(calls) == after:
        os._exit(71)
log._rewrite = crash
log.apply_restore(engine, log.session_key(sys.argv[5]), 'claude', 'internal', None, sys.argv[4])
"""


class SessionUndoRecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(temp.name) / 'state'
        SyncEngine(self.vault, self.state).store.close()

    def cli(self, *args, request=None, session=None, state=None, timeout=60):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'BEYIN_V3_NO_RECEIPT_REMINDER'):
            env.pop(name, None)
        if session:
            env['CLAUDE_CODE_SESSION_ID'] = session
        try:
            done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                   '--state', str(state or self.state), *args],
                                  input=None if request is None else json.dumps(request), text=True, encoding='utf-8',
                                  capture_output=True, timeout=timeout, env=env, cwd=str(self.vault))
        except subprocess.TimeoutExpired:
            self.fail('beyin ' + ' '.join(args) + ' did not return within %d s' % timeout)
        return done.returncode, json.loads(done.stdout or done.stderr or '{}')

    def ok(self, *args, **kwargs):
        code, result = self.cli(*args, **kwargs)
        self.assertEqual(code, 0, result)
        return result

    def create(self, source, text, session, state=None):
        self.ok('note-create', '--file', '-', request={'source': source, 'text': text}, session=session, state=state)

    def edit(self, source, old, new, session, state=None):
        raw = (self.vault / source).read_bytes()
        self.ok('note-edit', '--file', '-', session=session, state=state,
                request={'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                         'edits': [{'old': old, 'new': new}]})

    def crash(self, token, session, after, state=None):
        done = subprocess.run([sys.executable, '-c', CRASH, str(ROOT / 'template/.claude/scripts'), str(self.vault),
                               str(state or self.state), token, session, str(after)],
                              cwd=self.vault, env=inherited_env(), capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 71, done.stderr)

    def interrupted_archive(self, *, linked=False):
        """Stop after the undo journal is durable. Each test leaves the move at a different step."""
        import beyin_v3_writelog as log
        self.create('notes/new.md', 'günlük', 'cut')
        token = self.ok('session-undo', '--session', 'cut')['plan_id']
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)

        def apply():
            return log.apply_restore(engine, session_key('cut'), 'claude', 'internal', None, token)

        with patch.object(log, '_move_without_replace', side_effect=KeyboardInterrupt) as move:
            with self.assertRaises(KeyboardInterrupt):
                apply()
        path, archive, _ = move.call_args.args
        if linked:
            try:
                os.link(path, archive)
            except (AttributeError, OSError) as exc:
                self.skipTest(f'hard links unavailable on this volume: {exc}')
        return path, archive, engine, apply

    def test_archive_recovery_before_move_keeps_a_later_edit_pending(self):
        path, archive, _, retry = self.interrupted_archive()
        path.write_bytes(b'later edit')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertEqual(path.read_bytes(), b'later edit')
        self.assertFalse(archive.exists())

    def test_archive_recovery_between_link_and_unlink_checks_both_names(self):
        path, archive, _, retry = self.interrupted_archive(linked=True)
        original = path.read_bytes()
        path.write_bytes(b'later edit')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertEqual(path.read_bytes(), b'later edit')
        self.assertTrue(path.samefile(archive))
        path.write_bytes(original)
        self.assertEqual(retry()['status'], 'rolled_back')
        self.assertFalse(archive.exists())
        self.assertEqual(path.read_bytes(), original)

    def test_archive_recovery_after_move_publishes_only_verified_bytes_and_reindexes(self):
        path, archive, engine, retry = self.interrupted_archive(linked=True)
        original = path.read_bytes()
        path.unlink()
        engine.sync()
        archive.write_bytes(b'changed archive')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertFalse(path.exists())
        self.assertEqual(archive.read_bytes(), b'changed archive')
        archive.write_bytes(original)
        self.assertEqual(retry()['status'], 'rolled_back')
        self.assertFalse(archive.exists())
        self.assertEqual(path.read_bytes(), original)
        with engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT source FROM markdown_sources').fetchall(), [('notes/new.md',)])

    def test_the_documented_rerun_after_an_interrupted_apply_commits_the_reviewed_plan(self):
        notes = [f'notes/n{index}.md' for index in range(4)]
        for source in notes:
            self.create(source, 'original body', 'seed')
            self.edit(source, 'original body', 'session body', 'cut')
        session = {source: (self.vault / source).read_bytes() for source in notes}
        token = self.ok('session-undo', '--session', 'cut')['plan_id']
        self.crash(token, 'cut', after=len(notes))
        self.assertTrue(all((self.vault / s).read_bytes() != session[s] for s in notes))
        # First rerun: the pending transaction is rolled back. Its compensating writes leave new backups
        # of the same bytes; give them names that sort first, as a random name often does.
        import beyin_v3_notes
        import beyin_v3_writelog as log
        names = iter(range(1, 1000))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        with patch.object(beyin_v3_notes.uuid, 'uuid4', side_effect=lambda: uuid.UUID(int=next(names))):
            first = log.apply_restore(engine, session_key('cut'), 'claude', 'internal', None, token)
        self.assertEqual(first['status'], 'rolled_back')
        self.assertEqual({s: (self.vault / s).read_bytes() for s in notes}, session)
        # Second rerun with the same reviewed code applies the plan, as the documentation says.
        second = self.ok('session-undo', '--session', 'cut', '--apply', token)
        self.assertEqual((second['status'], sorted(second['restored'])), ('committed', notes))
        self.assertTrue(all((self.vault / s).read_bytes().rstrip().endswith(b'original body') for s in notes))

    def test_an_empty_plan_id_is_refused_instead_of_previewing(self):
        self.create('notes/a.md', 'original', 'seed')
        self.edit('notes/a.md', 'original', 'changed', 'blank')
        code, refused = self.cli('session-undo', '--session', 'blank', '--apply', '')
        self.assertEqual(code, 1, refused)
        self.assertIn('--apply cannot be empty', refused['message'])
        self.assertTrue((self.vault / 'notes/a.md').read_bytes().rstrip().endswith(b'changed'))
        self.assertFalse(self.ok('session-undo', '--session', 'blank')['applied'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes need POSIX')
    def test_a_named_pipe_journal_blocks_without_hanging_plan_or_apply(self):
        self.create('notes/a.md', 'original', 'seed')
        self.edit('notes/a.md', 'original', 'changed', 'pipe')
        token = self.ok('session-undo', '--session', 'pipe')['plan_id']
        planted = self.vault / '.beyin-note-write/session-undo' / ('f' * 64)
        planted.mkdir(parents=True)
        os.mkfifo(planted / 'transaction.json')
        plan = self.ok('session-undo', '--session', 'pipe', timeout=60)
        self.assertEqual(plan['pending_transactions'], ['f' * 64])
        code, refused = self.cli('session-undo', '--session', 'pipe', '--apply', token, timeout=60)
        self.assertEqual(code, 1, refused)
        self.assertIn('interrupted plan', refused['message'])
        # A pipe in place of the plan's own journal is refused too, and the writer lock is free again.
        own = self.vault / '.beyin-note-write/session-undo' / token
        own.mkdir()
        os.mkfifo(own / 'transaction.json')
        code, refused = self.cli('session-undo', '--session', 'pipe', '--apply', token, timeout=60)
        self.assertEqual(code, 1, refused)
        self.edit('notes/a.md', 'changed', 'later', 'other')

    def test_a_journal_of_another_index_does_not_block_and_is_reported(self):
        self.create('notes/a.md', 'original\n', 'seed')
        self.edit('notes/a.md', 'original', 'device A session', 'SA')
        token_a = self.ok('session-undo', '--session', 'SA')['plan_id']
        self.crash(token_a, 'SA', after=1)
        # Device B shares the vault, hidden folders included, with its own state and index.
        other = self.state.parent / 'state-b'
        device_b = SyncEngine(self.vault, other)
        device_b.sync()
        device_b.store.close()
        self.edit('notes/a.md', 'original', 'device B session', 'SB', state=other)
        plan = self.ok('session-undo', '--session', 'SB', state=other)
        self.assertNotIn('pending_transactions', plan)
        self.assertEqual(plan['foreign_pending_transactions'], [token_a])
        applied = self.ok('session-undo', '--session', 'SB', '--apply', plan['plan_id'], state=other)
        self.assertEqual(applied['status'], 'committed')
        self.assertEqual((self.vault / 'notes/a.md').read_text(encoding='utf-8').strip().splitlines()[-1], 'original')
        # On device A the journal is its own: it still blocks, and the message names how to rerun it.
        self.edit('notes/a.md', 'original', 'device A again', 'SA2')
        again = self.ok('session-undo', '--session', 'SA2')
        self.assertEqual(again['pending_transactions'], [token_a])
        code, refused = self.cli('session-undo', '--session', 'SA2', '--apply', again['plan_id'])
        self.assertEqual(code, 1, refused)
        self.assertIn(token_a, refused['message'])
        self.assertIn('--session-key ' + session_key('SA'), refused['message'])
        self.assertIn('--client claude', refused['message'])


if __name__ == '__main__':
    unittest.main()
