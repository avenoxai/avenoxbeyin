"""A receipt that refers to a private source keeps its summary to itself: only the original note may
make it visible again, whatever later stands at the same path."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, run_python
from v3_product_test import VaultCase

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_migrate as migrate
import beyin_v3_projections as projections
import beyin_v3_sync as sync

REF = 'notes/kaynak.md'
OTHER = 'notes/other.md'
SUMMARY = 'SYNTHETIC_HIDDEN_CLAIM'
CONTROL = 'SYNTHETIC_VISIBLE_CONTROL'
LINK = 'https://example.test/private-outcome'
IDENT = 'hidden-receipt'
DIGEST = hashlib.sha256(IDENT.encode()).hexdigest()
WITHHELD_SUMMARY = '[summary withheld: the receipt refers to a private or untrusted source]'

class ReceiptIdentityFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.open_vault(self.root)

    def open_vault(self, root):
        self.vault, self.state = root / 'vault', root / 'state'
        self.note = self.vault / REF
        self.note.parent.mkdir(parents=True)
        (self.vault / OTHER).write_text('Public control.', encoding='utf-8')
        self.source = self.vault / 'receipts' / (DIGEST + '.md')
        self.config = self.state / 'index.json'
        self.engine = self.device('state')

    def device(self, name):
        engine = sync.SyncEngine(self.vault, self.state.with_name(name))
        self.addCleanup(engine.store.close)
        return engine

    def write(self, visibility='private', identity=None, body='Original text.', *, path=None, **extra):
        metadata = dict(visibility=visibility, **extra)
        if identity:
            metadata['id'] = identity
        path = path or self.note
        path.parent.mkdir(exist_ok=True)
        path.write_text(sync.render(metadata, body), encoding='utf-8')

    def submit(self):
        return self.engine.receipt(IDENT, SUMMARY, [OTHER, REF], 'codex', session='synthetic', links=[LINK])

    def private_receipt(self, identity=None):
        self.write(identity=identity)
        self.submit()

    def sync_hidden(self):
        self.engine.sync()
        self.assert_hidden()

    def interrupted_submit(self):
        with patch.object(self.engine, 'sync', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.submit()

    def move_note(self):
        self.note.rename(self.note.with_name('moved.md'))
        self.engine.sync()

    def markers(self):
        return list((self.vault / 'receipts').glob(DIGEST + '.md.private-*.json'))

    def settle_receipts(self):
        os.utime(self.vault / 'receipts', (1_600_000_000,) * 2)

    def forget_provenance(self, *, drop=True):
        """The state of an index from before these tables, without the sidecar files."""
        with self.engine.store._connect() as db:
            for table in ('receipt_private_refs', 'receipt_ref_origins'):
                db.execute(('DROP TABLE IF EXISTS ' if drop else 'DELETE FROM ') + table)
        for marker in self.markers():
            marker.unlink()

    def views(self):
        paths = [*self.vault.glob('daily/v3/*.md'), self.vault / 'knowledge/v3/outcomes.md']
        self.assertGreater(len(paths), 1)
        return '\n'.join(path.read_text(encoding='utf-8') for path in paths)

    def read(self, engine=None, **options):
        """What the two readers give: the latest receipts of the session and the recap items, as text."""
        with (engine or self.engine).store._connect() as db:
            return (json.dumps(list(projections.latest_receipts(db, self.vault, {'synthetic'}))),
                    json.dumps(projections.recent_receipts(db, vault=self.vault, **options)['items']))

    def assert_hidden(self, engine=None, *, visible_refs=(OTHER,)):
        latest, recent = self.read(engine)
        self.assertNotIn(SUMMARY, latest + recent)
        self.assertNotIn(LINK, recent)
        item = next(row for row in json.loads(recent) if DIGEST in row['source'])
        self.assertTrue(item['summary_withheld'])
        self.assertEqual(item['refs'], list(visible_refs))
        self.assertEqual(item['refs_withheld'], {'private': 1, 'missing': 0})
        self.assertNotRegex(self.views(), f'{SUMMARY}|{IDENT}')

class ReceiptIdentityTest(ReceiptIdentityFixture):
    def test_same_path_does_not_release_old_claims_or_hide_new_ones(self):
        self.private_receipt()
        original = self.source.read_bytes()
        self.move_note()
        self.write('public', body='Different work.')
        self.sync_hidden()
        self.engine.receipt('new', CONTROL, [REF], 'claude')
        self.assertIn(CONTROL, self.views())
        self.assert_hidden()
        self.submit()  # Idempotent replay must not adopt the new note as evidence.
        self.assertEqual(self.source.read_bytes(), original)
        rebuilt = self.device('rebuilt')
        self.assertEqual(rebuilt.sync(full=True)['status'], 'succeeded')
        self.assert_hidden(rebuilt)
        self.assertIn(CONTROL, self.views())

    def test_explicit_publication_requires_the_same_id_and_contents(self):
        self.private_receipt('stable')
        for identity, body, visible in (('other', 'Original text.', False), ('stable', 'Other text.', False),
                                        ('stable', 'Original text.', True), ('stable', 'Different work.', False)):
            self.write('public', identity, body)
            self.engine.sync()
            if visible:
                self.assertIn(SUMMARY, self.views())
            else:
                self.assert_hidden()

    def test_untrusted_and_later_private_claims_survive_direct_replacement(self):
        for mode in ('untrusted', 'later-private'):
            with self.subTest(mode=mode):
                self.write('internal', trust='untrusted' if mode == 'untrusted' else 'trusted')
                self.engine.receipt(mode, SUMMARY, [REF], 'codex')
                if mode == 'later-private':
                    self.write()
                    self.engine.sync()
                self.write('public', body='Replacement.')
                self.engine.sync()
                self.assertNotIn(SUMMARY, self.views())

    def test_legacy_index_is_checked_before_its_private_source_is_replaced(self):
        self.write()
        self.engine.sync()
        event = dict(event_id=IDENT, refs=[OTHER, REF], summary=SUMMARY, harness='codex',
                     session='synthetic', created_at=datetime.now(timezone.utc).isoformat())
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_private_refs')
            db.execute('INSERT INTO receipts VALUES (?,?)', (IDENT, json.dumps(event)))
        self.source.parent.mkdir(exist_ok=True)
        self.source.write_text(projections.render_receipt(event), encoding='utf-8')
        self.write('public', body='New owner.')
        self.sync_hidden()

    def test_interrupted_submission_keeps_proof_even_before_first_sync(self):
        self.write()
        self.interrupted_submit()
        self.write('public', body='Reused during recovery.')
        self.sync_hidden()

    def test_recovery_after_a_move_keeps_the_claim_hidden_when_the_path_is_reused(self):
        self.write()
        self.interrupted_submit()
        self.assertTrue(list(self.engine.journal.glob('*.json')))
        self.note.rename(self.note.with_name('moved.md'))
        for _ in range(2):
            report = self.engine.sync()
            self.assertEqual(report['status'], 'succeeded', report['conflicts'])
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.write('public', body='Unrelated public note at the old path.')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assert_hidden()

    def test_legacy_move_already_synced_keeps_the_last_private_deletion(self):
        self.private_receipt()
        self.move_note()
        # A released index retains a deleted note's last snapshot, but has
        # neither a per-ref table nor a sidecar for its old receipt.
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')
        marker, = self.markers()
        marker.unlink()
        self.write('public', body='New owner.')
        self.sync_hidden()

    def test_failed_marker_write_does_not_publish_or_queue_a_claim(self):
        self.write()
        with patch.object(sync, 'atomic', side_effect=OSError('no space')) as writer:
            self.assertRaises(OSError, self.submit)
        self.assertIn('.md.private-', writer.call_args.args[0].name)
        self.assertFalse(self.source.exists())
        self.assertFalse(list(self.engine.journal.glob('*.json')))
        self.write('public', body='Reused.')
        self.engine.sync()
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM receipts WHERE id=?', (IDENT,)).fetchone())

    def test_receipt_waits_for_the_marker_and_its_directory_to_be_durable(self):
        import beyin_v3_notes as notes
        self.write()
        for directory in (self.source.parent, self.vault):
            def full(path):
                if path.parent == directory:
                    raise OSError('directory full')
            with self.subTest(directory=directory), patch.object(notes, '_fsync_parent', side_effect=full):
                self.assertRaisesRegex(OSError, 'directory full', self.submit)
                self.assertFalse(self.source.exists())
                self.assertFalse(list(self.engine.journal.glob('*.json')))
                marker, = self.markers()
                marker.unlink()

    def test_damaged_marker_blocks_only_its_receipt_on_a_new_device(self):
        self.private_receipt('stable')
        marker, = self.markers()
        for text in (REF, SUMMARY, IDENT, 'Original text.', 'stable'):
            self.assertNotIn(text, marker.read_text(encoding='utf-8'))
        marker.write_text('[' * 1200, encoding='utf-8')
        self.write('public', 'stable')
        self.engine.receipt('control', CONTROL, [OTHER], 'claude')
        other = self.device('other')
        result = other.sync(full=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(any('private receipt provenance' in warning['reason'] for warning in result['warnings']))
        self.assert_hidden(other)
        self.assertIn(CONTROL, self.views())
        self.assertEqual(marker.read_text(encoding='utf-8'), '[' * 1200)

    def test_first_receipt_in_second_query_batch_still_hides_its_claim(self):
        self.private_receipt()
        self.write('public', body='New owner.')
        self.engine.sync()
        with self.engine.store._connect() as db:
            # The renderer orders by id. Put exactly 500 ordinary claims before the protected one.
            for index in range(500):
                ident = f'earlier-{index}'
                ordinary = dict(event_id=ident, refs=[OTHER], summary=CONTROL, harness='manual',
                                created_at='2025-01-01T00:00:00+00:00')
                db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps(ordinary)))
            text = '\n'.join(projections._receipt_view_contents(self.engine, db).values())
        self.assertIn(CONTROL, text)
        self.assertIn(DIGEST, text)
        self.assertNotIn(SUMMARY, text)

    def test_conflicting_device_marker_cannot_publish_a_different_private_version(self):
        self.private_receipt('stable')
        # The second device receives the receipt before its marker and sees a different note.
        marker, = self.markers()
        original = marker.read_bytes()
        marker.unlink()
        self.write(identity='stable', body='Other version.')
        self.device('other').sync(full=True)
        self.assertNotEqual(marker.read_bytes(), original)
        self.write('public', 'stable', 'Other version.')
        self.engine.sync(full=True)
        self.assert_hidden()

    def test_receipt_indexed_during_rollback_still_needs_its_private_marker(self):
        self.write(identity='original')
        self.submit()
        self.write('public', identity='replacement')
        self.settle_receipts()
        other = self.device('other')
        other.sync(full=True)
        # A prior release indexed the receipt and directory signature without its marker.
        with other.store._connect() as db:
            db.execute('DELETE FROM receipt_private_refs')
            db.execute('DELETE FROM receipt_ref_origins')
        other.sync()
        self.assert_hidden(other)

    def test_shorter_receipt_from_another_device_cannot_escape_a_private_marker(self):
        self.private_receipt()
        # A sync conflict kept only the first ref, but the second ref's marker survived.
        header, body = sync.parse(self.source.read_text(encoding='utf-8'))
        self.source.write_text(sync.render(dict(header, refs=[OTHER]), body), encoding='utf-8')
        other = self.device('other')
        other.sync(full=True)
        self.assert_hidden(other, visible_refs=())

    def test_oversize_note_cannot_authorize_a_receipt_after_path_reuse(self):
        self.write('public', body='x' * 4097)
        with patch.object(sync, 'SOURCE_MAX_BYTES', 4096):
            self.submit()
        self.write('public', body='New owner.')
        self.sync_hidden()

    def test_ordinary_edit_does_not_pin_or_suppress_a_public_claim(self):
        self.write('internal')
        self.submit()
        self.write('public', body='Ordinary edited note.')
        self.engine.sync()
        self.assertIn(SUMMARY, self.views())
        self.assertEqual(self.markers(), [])
        latest, recent = self.read()
        self.assertEqual(json.loads(latest)[0][1]['summary'], SUMMARY)
        self.assertEqual(json.loads(recent)[0]['links'], [LINK])
        with self.engine.store._connect() as db:
            with patch('beyin_v3_projections._hidden_ref_sources', side_effect=AssertionError):
                plan = projections.receipt_view_plan(self.engine, db, [])
        self.assertGreater(len(plan), 1)
        self.assertNotIn(SUMMARY, str(plan))

    def test_missing_marker_inventory_during_rebuild_fails_closed_and_recovers(self):
        self.private_receipt()
        self.engine.receipt('control', CONTROL, [OTHER], 'claude')
        self.write('public', body='Replacement.')
        rebuilt = self.device('rebuild')
        original, calls = os.listdir, []

        def deny_after_import(path):
            if path == self.vault / 'receipts':
                calls.append(path)
                if len(calls) > 1:
                    raise PermissionError('transient failure')
            return original(path)

        with patch.object(os, 'listdir', side_effect=deny_after_import):
            result = rebuilt.sync()
        self.assertEqual(result['status'], 'degraded')
        with rebuilt.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 2)
            self.assertFalse(list(projections.latest_receipts(db, self.vault)))
        self.assertNotIn(SUMMARY, self.read(rebuilt)[1])
        self.assertEqual(rebuilt.sync()['status'], 'succeeded')
        self.assert_hidden(rebuilt)
        self.assertIn(CONTROL, self.views())

    def test_index_only_observation_does_not_write_the_vault(self):
        def contents():
            return {file: file.read_bytes() for file in self.vault.rglob('*') if file.is_file()}
        self.write('public')
        self.submit()
        self.settle_receipts()
        self.write('private')
        before = contents()
        self.engine.sync(index_only=True)
        self.assertEqual(before, contents())
        self.write('public', body='Other work.')
        self.sync_hidden()
        self.assertTrue(self.markers())
        other = self.device('other')
        other.sync()
        self.assert_hidden(other)

    def test_pre_upgrade_explicit_move_keeps_the_original_untrusted_snapshot(self):
        self.write('internal', identity='stable', trust='untrusted')
        self.submit()
        self.move_note()
        self.forget_provenance()
        self.write('public', identity='replacement')
        self.sync_hidden()

    def test_legacy_explicit_delete_and_rollback_writes_are_checked(self):
        self.private_receipt('stable')
        self.note.unlink()
        self.engine.sync()
        self.forget_provenance()
        # 3.25.2 may have written the receipt after a previous upgrade. The
        # existence of a protection table does not date every receipt in it.
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE receipt_private_refs(digest TEXT, position INTEGER, proof TEXT NOT NULL, '
                       'PRIMARY KEY(digest,position))')
        self.write('public', identity='replacement')
        self.sync_hidden()
        self.engine.receipt('new-owner', CONTROL, [REF], 'codex')
        self.assertIn(CONTROL, self.views())
        self.assert_hidden()

    def test_public_identity_returns_after_a_different_private_note(self):
        self.write('public', identity='initial')
        self.submit()
        self.write('private', identity='other')
        self.sync_hidden()
        # The durable receipt identity also wins over the new owner on a
        # second device that first indexes the vault during the transition.
        rebuilt = self.device('other')
        rebuilt.sync()
        self.assert_hidden(rebuilt)
        self.write('public', identity='other')
        for engine in (self.engine, rebuilt):
            engine.sync()
            self.assert_hidden(engine)
        self.write('public', identity='initial')
        for engine in (self.engine, rebuilt):
            engine.sync()
            self.assertIn(SUMMARY, self.views())

    def test_excluded_at_submission_stays_hidden_after_path_reuse(self):
        ref = 'vendor/source.md'
        path = self.vault / ref
        self.write(identity='blocked', path=path)
        self.config.write_text(json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}), encoding='utf-8')
        original = Path.open

        def protected_open(file, *args, **kwargs):
            if file == path:
                self.fail('No contents from an excluded source may be read to prove its visibility.')
            return original(file, *args, **kwargs)
        with patch.object(Path, 'open', protected_open):
            self.engine.receipt(IDENT, SUMMARY, [OTHER, ref], 'codex', session='synthetic')
        path.write_text('Different, public note.', encoding='utf-8')
        self.config.unlink()
        self.sync_hidden()
        self.engine.receipt('new-visible', CONTROL, [ref], 'codex')
        self.assertIn(CONTROL, self.views())

    def test_upgrade_remembers_exclusions_in_the_last_legacy_snapshot(self):
        ref = 'vendor/old.md'
        self.write(path=self.vault / ref)
        self.config.write_text('{"excluded_dirs":["vendor"]}', encoding='utf-8')
        self.engine.receipt(IDENT, SUMMARY, [OTHER, ref], 'codex', session='synthetic')
        self.forget_provenance()
        self.config.unlink()
        (self.vault / ref).write_text('A replacement.', encoding='utf-8')
        self.sync_hidden()

    def test_transient_marker_error_blocks_but_does_not_erase_existing_proof(self):
        self.private_receipt('stable')
        self.write('public', identity='stable')
        marker, = self.markers()
        data = marker.read_bytes()
        original = Path.open

        def denied(file, *args, **kwargs):
            if file == marker:
                raise PermissionError('unavailable marker')
            return original(file, *args, **kwargs)
        self.settle_receipts()
        with patch.object(Path, 'open', denied):
            for full in (True, False):
                self.assertEqual(self.engine.sync(full=full)['status'], 'degraded')
                self.assert_hidden()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        self.assertIn(SUMMARY, self.views())
        self.assertEqual(marker.read_bytes(), data)

    def assert_readers_withhold(self):
        for text in self.read():
            self.assertNotIn(SUMMARY, text)

    def test_readers_respect_existing_markers_before_a_first_sync(self):
        self.private_receipt('stable')
        self.write('public', identity='unrelated')
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')
            db.execute('DROP TABLE IF EXISTS receipt_ref_origins')
        self.assert_readers_withhold()
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='receipt_private_refs'").fetchone())

    def test_missing_origin_after_rollback_precedes_sync(self):
        self.write('private', identity='retired')
        self.submit()
        self.write('public', identity='different')
        self.engine.sync()
        self.forget_provenance(drop=False)
        self.assert_readers_withhold()
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM receipt_ref_origins').fetchone())
        self.sync_hidden()

    def test_current_ref_filter_runs_before_the_publication_exception(self):
        self.private_receipt('stable')
        self.write('public', identity='stable')
        self.engine.sync()
        with patch('beyin_v3_projections._published_identity') as verify, self.engine.store._connect() as db:
            data = projections.recent_receipts(db, vault=self.vault, source_allowed=lambda path, **kw: path != REF)
            self.assertNotIn(SUMMARY, json.dumps(data))
            verify.assert_not_called()

    def test_unindexed_markdown_cannot_publish_its_claim_without_evidence(self):
        from beyin_v3_recap import source_filter
        for index, ref in enumerate(('.hidden/note.md', 'notes/config.md')):
            self.write(path=self.vault / ref)
            self.engine.receipt(f'skipped-{index}', SUMMARY, [ref], 'codex')
            (self.vault / ref).write_text('New owner.', encoding='utf-8')
        self.engine.receipt('outside', CONTROL, [], 'codex', evidence='none', reason='Used an external document.')
        self.engine.sync(full=True)
        recent = self.read(source_allowed=source_filter(self.vault, self.state))[1]
        for text in (recent, self.views()):
            self.assertNotIn(SUMMARY, text)
            self.assertIn(CONTROL, text)
        self.assertEqual(len(list((self.vault / 'receipts').glob('*.md.private-*.json'))), 2)

    def test_installed_clients_and_forget(self):
        env = dict(isolated_env(self.state.with_name('home')), BEYIN_UPDATES_OFF='1')
        done = install_here(self.vault, self.state, env, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)

        def run(*arguments, client=None, process=True):
            script, data = 'beyin.py', None
            if client:
                script = '.claude/scripts/beyin_v3_hook.py'
                arguments = ('--vault', self.vault, '--state', self.state, '--harness', client)
                data = {'hook_event_name': 'SessionStart', 'session_id': 'check-' + client}
            result = (run_python if process else run_here)(self.vault / script, arguments, self.vault, env, data)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.decode('utf-8')

        self.write()
        run('receipt', '--event-id', 'control', '--ref', OTHER, '--summary', CONTROL, process=False)
        run('receipt', '--event-id', IDENT, '--ref', REF, '--summary', SUMMARY, '--link', LINK, process=False)
        original = self.source.read_bytes()
        self.note.rename(self.note.with_name('moved.md'))
        run('sync', process=False)
        self.write('public', body='Different work.')
        run('sync', process=False)
        recap = run('recap', '--json')
        self.assertIn(WITHHELD_SUMMARY, recap)
        for output in (run(client='claude'), run(client='codex'), recap, self.views()):
            self.assertIn(CONTROL, output)
            self.assertNotIn(SUMMARY, output)
            self.assertNotIn(LINK, output)
        self.assertEqual(self.source.read_bytes(), original)
        run('receipt-forget', '--hash', DIGEST, '--apply', process=False)
        self.assertFalse(self.source.exists())
        self.source.write_bytes(original)
        run('sync', '--full', process=False)
        with self.engine.store._connect() as db:
            for table in ('receipt_private_refs', 'receipt_ref_origins'):
                self.assertIsNone(db.execute(f'SELECT 1 FROM {table} WHERE digest=?', (DIGEST,)).fetchone())
        self.assertNotIn(DIGEST, run('recap', '--json', process=False))
        self.assertNotIn(SUMMARY, self.views())

class ReceiptOpeningTest(ReceiptIdentityFixture):
    def openings(self):
        from beyin_v3_bridge import project_context
        from beyin_v3_hook import receipt_context
        return (receipt_context(self.vault, self.state),
                project_context(self.vault, self.state, 'project', 'display', tasks=False))

    def assert_openings(self, visible):
        for text in self.openings():
            self.assertIn(SUMMARY if visible else CONTROL, text)
            self.assertNotIn(CONTROL if visible else SUMMARY, text)

    def add_fallback(self):
        self.engine.receipt('fallback', CONTROL, [OTHER], 'codex', session='synthetic')
        with self.engine.store._connect() as db:
            db.execute('INSERT INTO receipt_checkpoints(harness,session,project_id,at) '
                       "VALUES ('codex','synthetic','project',1)")

    def test_opening_and_project_check_live_privacy_without_sync(self):
        self.write('public', identity='live')
        self.add_fallback()
        self.submit()
        self.assert_openings(visible=True)
        self.write('private', identity='live')
        self.assert_openings(visible=False)
        self.write('public', identity='live', trusted=False)
        self.assert_openings(visible=False)
        self.note.unlink()
        self.assert_openings(visible=False)

    def test_an_opening_goes_on_without_a_receipt_while_the_index_cannot_be_asked(self):
        from beyin_v3_hook import receipt_context
        self.write('public', identity='live')
        self.submit()
        self.assertIn(SUMMARY, receipt_context(self.vault, self.state))
        with patch.object(projections, '_rows_in', side_effect=sqlite3.OperationalError('database is locked')) as asked:
            self.assertEqual(receipt_context(self.vault, self.state, own='synthetic'), '')
        asked.assert_called_once()

    def test_openings_recheck_the_receipt_itself_before_showing_the_indexed_summary(self):
        self.write('public', identity='live')
        self.add_fallback()
        for style in ('regular', 'external'):
            result = (self.submit() if style == 'regular' else
                      self.engine.receipt('external', SUMMARY, [], 'codex', session='synthetic',
                                          evidence='none', reason='Synthetic external task.'))
            path = self.vault / result['source']
            original = path.read_text(encoding='utf-8')
            self.assert_openings(visible=True)
            for raw in (original.replace('\n', '\r\n').encode(), b'A historical plain-text receipt.'):
                path.write_bytes(raw)
                self.assert_openings(visible=True)
            for metadata in ('"visibility": "private"', '"trust": "untrusted"', '"trusted": false'):
                with self.subTest(style=style, metadata=metadata):
                    path.write_bytes(original.replace('{', '{\n' + metadata + ',', 1).encode())
                    self.assert_openings(visible=False)
            path.write_bytes(b'---\nvisibility: private\n---\nReplacement.')
            self.engine.sync(full=True)
            self.assert_openings(visible=False)

    def test_opening_does_not_treat_a_partial_header_as_plain_text(self):
        paths = [self.vault / self.engine.receipt(f'claim-{i}', SUMMARY, [OTHER], 'codex')['source'] for i in range(5)]
        private = b'---\nvisibility: private\n---\n'
        with self.engine.store._connect() as db:
            for remaining in (1, 2, 5):
                for i, path in enumerate(paths):
                    path.write_bytes(private.ljust(16384 - (remaining if i == 1 else 0), b'x'))
                paths[0].write_bytes((b'\xef\xbb\xbf' if remaining == 5 else b'') + private)
                self.assertIsNone(projections.current_receipt(db, self.vault, self.state))
            paths[-1].write_bytes(b' ' * 16384 + private)
            self.assertIsNone(projections.current_receipt(db, self.vault, self.state))

    def test_opening_never_reads_a_newly_excluded_or_oversize_ref(self):
        ref = 'vendor/evidence.md'
        path = self.vault / ref
        self.write(identity='evidence', path=path)
        receipt = self.vault / self.engine.receipt(IDENT, SUMMARY, [ref], 'codex')['source']
        self.write('public', identity='evidence', path=path)
        self.engine.sync()
        self.assertIn(SUMMARY, self.openings()[0])
        real_path_open, real_open = Path.open, open

        def checked(function):
            def read(file, *args, **kwargs):
                if Path(file) in (path, receipt):
                    self.fail('Do not open the receipt or an excluded or oversized source.')
                return function(file, *args, **kwargs)
            return read

        def assert_closed():
            with patch.object(Path, 'open', checked(real_path_open)), patch('builtins.open', checked(real_open)):
                self.assertNotIn(SUMMARY, self.openings()[0])

        self.config.write_text('{"excluded_dirs": ["vendor"]}', encoding='utf-8')
        assert_closed()
        self.config.unlink()
        path.write_bytes(b'A' * (2 * 1024 * 1024))
        assert_closed()

class ReceiptViewSummaryTest(ReceiptIdentityFixture):
    def test_private_ref_withholds_summary_and_event_id_in_recap_and_views(self):
        later = 'SYNTHETIC_LATER_CLAIM'
        self.private_receipt()
        self.engine.receipt('synthetic-general', CONTROL, [OTHER], 'codex', session='synthetic')
        path = self.vault / 'notes/sonra.md'
        path.write_text('Public for now.\n', encoding='utf-8')
        self.engine.receipt('synthetic-later', later, ['notes/sonra.md'], 'codex', session='synthetic')
        self.sync_hidden()
        for text in (self.read()[1], self.views()):
            self.assertIn(CONTROL, text)
            self.assertIn(later, text)
            self.assertIn(WITHHELD_SUMMARY, text)
        # The link alias shows the event id (#514), which names the same work as the summary:
        # a withheld receipt keeps the bare hash link, like recap, which shows no event id.
        self.assertIn('.md|synthetic-general]]', self.views())
        self.assertIn('.md|synthetic-later]]', self.views())

        self.write(path=path)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for text in (*self.read(), self.views()):
            self.assertIn(CONTROL, text)
            self.assertNotIn(later, text)
        self.assertNotIn('synthetic-later', self.views())
        self.assertIn('.md|synthetic-general]]', self.views())
        self.assert_hidden()

    def test_view_privacy_uses_current_unreadable_and_exclusion_snapshot(self):
        broken = '---\nvisibility: private\ninvalid: [\n---\nSynthetic source.\n'

        def become(kind):
            if kind == 'unreadable':
                source.write_text(broken, encoding='utf-8')
            elif kind != 'excluded':
                self.write(kind, 'note', 'Synthetic source.', path=source)
            if kind == 'excluded' or self.config.exists():
                self.config.write_text(json.dumps(
                    {'schema': 1, 'excluded_dirs': ['vendor'] if kind == 'excluded' else []}), encoding='utf-8')

        for transition in ('public-private', 'private-public', 'private-unreadable', 'public-excluded',
                           'private-excluded', 'unreadable-public', 'excluded-public'):
            with self.subTest(transition=transition):
                self.open_vault(self.root / transition)
                source = self.vault / 'vendor/note.md'
                initial, target = transition.split('-')
                become('public' if initial == 'public' else 'private')
                self.engine.sync()
                self.engine.receipt(IDENT, SUMMARY, ['vendor/note.md'], 'codex')
                self.engine.receipt('public-control', CONTROL, [OTHER], 'codex')
                self.engine.sync()
                if initial in ('unreadable', 'excluded'):
                    become(initial)
                    self.engine.sync()
                    self.engine.sync()
                become(target)
                originals = {path: path.read_bytes() for path in
                             (source, self.vault / OTHER, *(self.vault / 'receipts').glob('*.md'))}
                result = self.engine.sync()  # Exactly one scan must apply this transition.
                self.assertEqual(result['status'], 'degraded' if target == 'unreadable' else 'succeeded')
                for output in (self.views(), self.read()[1]):
                    self.assertIn(CONTROL, output)
                    self.assertEqual(SUMMARY in output, target == 'public')
                for path, content in originals.items():
                    self.assertEqual(path.read_bytes(), content)

class SecondMachineReceiptTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.seed('notes/kirpi.md', '# Kirpi\n')
        first = sync.SyncEngine(self.vault, self.root / 'first')
        first.sync()
        first.receipt('is-1', 'Kirpi notu yazıldı', ['notes/kirpi.md'], 'codex')
        first.receipt('is-2', 'Randevu alındı', [], 'codex', evidence='none', reason='Belediyede iş')

    def install(self):
        state = self.root / 'second'
        state.mkdir()
        with migrate.migration_guard(self.vault, state) as plan:
            migrate.finalize_migration(self.vault, state, plan)
        return sync.SyncEngine(self.vault, state)

    def daily(self):
        return ''.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily/v3').glob('*.md'))

    def test_daily_page_keeps_growing_on_the_second_machine(self):
        second = self.install()
        result = second.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        second.receipt('is-3', 'İkinci makinede çalışıldı', ['notes/kirpi.md'], 'codex')
        self.assertEqual(second.sync()['status'], 'succeeded')
        page = self.daily()
        for text in ('Kirpi notu yazıldı', 'Randevu alındı', 'İkinci makinede çalışıldı'):
            self.assertIn(text, page)

    def test_crlf_checkout_keeps_work_outside_the_vault_visible(self):
        for path in (self.vault / 'receipts').glob('*.md'):
            path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        for path in (self.vault / 'daily/v3').glob('*.md'):
            path.unlink()  # a repository that shares receipts/ only
        self.install().sync()
        self.assertEqual(sorted((self.vault / 'receipts').glob('*.private-*')), [])
        self.assertIn('Randevu alındı', self.daily())

    def restrict(self, event, old=b'"internal"', new=b'"private"'):
        receipt = self.vault / 'receipts' / (hashlib.sha256(event).hexdigest() + '.md')
        receipt.write_bytes(receipt.read_bytes().replace(old, new))
        return receipt, receipt.read_bytes()

    def shown(self, engine):
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        with engine.store._connect() as db:
            recap = json.dumps(projections.recent_receipts(db, vault=self.vault), ensure_ascii=False)
        return self.daily(), outcomes.read_text(encoding='utf-8') if outcomes.exists() else '', recap

    def test_a_private_receipt_stays_out_of_views_and_recap_on_the_second_machine(self):
        for path in [*(self.vault / 'daily/v3').glob('*.md'), self.vault / 'knowledge/v3/outcomes.md']:
            path.unlink()  # the notes and receipts travel, the views are made here
        second = self.install()
        for old, new in ((b'"internal"', b'"private"'), (b'"private"', b'"internal", "trust": "untrusted"')):
            receipt, kept = self.restrict(b'is-1', old, new)
            self.assertEqual(second.sync(full=True)['status'], 'succeeded')
            for text in self.shown(second):
                self.assertIn('Randevu alındı', text)
                self.assertNotIn('Kirpi notu yazıldı', text)
                self.assertNotIn('is-1', text)
            self.assertEqual(receipt.read_bytes(), kept)

    def test_a_receipt_made_private_leaves_the_views_with_the_next_scan_of_the_folder(self):
        first = sync.SyncEngine(self.vault, self.root / 'first')
        self.restrict(b'is-1')
        first.receipt('is-3', 'Yeni iş', ['notes/kirpi.md'], 'codex')  # a new file, so the folder is read
        for text in self.shown(first):
            self.assertIn('Yeni iş', text)
            self.assertNotIn('Kirpi notu yazıldı', text)
        for event in (b'is-2', b'is-3'):
            self.restrict(event)
        self.assertEqual(first.sync(full=True)['status'], 'succeeded')
        for text in self.shown(first):
            self.assertNotRegex(text, 'Kirpi notu|Randevu|Yeni iş')
        self.restrict(b'is-2', b'"private"', b'"internal"')  # opened again
        first.sync(full=True)
        for text in self.shown(first):
            self.assertIn('Randevu alındı', text)

    def test_a_receipt_edited_in_place_is_shown_only_as_its_file_now_reads(self):
        folder, internal = self.vault / 'receipts', b'"internal"'
        engine = sync.SyncEngine(self.vault, self.root / 'first')
        path = folder / (hashlib.sha256(b'is-1').hexdigest() + '.md')
        original = path.read_bytes()
        for label, status, *change in (
                ('private', 'succeeded', internal, b'"private"'), ('broken header', 'degraded', internal, b'"private",'),
                ('other id', 'degraded', b'"is-1"', b'"is-9"'), ('words taken out', 'conflict', b'Kirpi notu ', b'')):
            with self.subTest(label):
                path.write_bytes(original)
                os.utime(folder, (1_600_000_000,) * 2)
                self.assertEqual(engine.sync(full=True)['status'], 'succeeded')
                self.assertTrue(all('Kirpi notu yazıldı' in text for text in self.shown(engine)))
                before = folder.stat().st_mtime_ns
                _, kept = self.restrict(b'is-1', *change)
                self.assertEqual(folder.stat().st_mtime_ns, before, 'an editor saves in place')
                for full in (False, False, True):
                    self.assertEqual(engine.sync(full=full)['status'], status)
                    for text in self.shown(engine):
                        self.assertIn('Randevu alındı', text)
                        self.assertNotIn('Kirpi notu', text)
                        self.assertNotIn('is-1', text)
                self.assertEqual(path.read_bytes(), kept)


class ReceiptRefFoldersTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = self.base / 'vault'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE metadata(key,value); CREATE TABLE markdown_sources(id,source);'
                              'CREATE TABLE records(id,payload)')

    def note(self, relative, visibility='internal'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('not\n', encoding='utf-8')
        self.db.execute('INSERT INTO markdown_sources VALUES (?,?)', (relative, relative))
        self.db.execute('INSERT INTO records VALUES (?,?)', (relative, json.dumps(
            {'id': relative, 'source': relative, 'text': 'not', 'visibility': visibility})))
        return relative

    def hidden(self, refs):
        return projections._hidden_ref_sources(self.db, refs, self.vault)

    def test_many_notes_of_one_folder_are_one_resolve(self):
        refs = [self.note(f'notlar/ev/{number}.md', 'private' if number == 7 else 'internal') for number in range(60)]
        with mock.patch.object(os.path, 'realpath', side_effect=os.path.realpath) as realpath:
            self.assertEqual(self.hidden(refs), {'notlar/ev/7.md'})
        self.assertLess(realpath.call_count, 10)

    def test_paths_that_leave_the_vault_stay_hidden_beside_plain_notes(self):
        plain = [self.note('kök.md'), self.note('notlar/a.md'), self.note('notlar/b.md')]
        checkout = self.note('repo/src/c.md')
        (self.vault / 'repo/.git').write_text('gitdir: x\n', encoding='utf-8')
        (self.base / 'dış').mkdir()
        (self.base / 'dış/a.md').write_text('dışarıda\n', encoding='utf-8')
        refs = plain + ['/kök.md', '../dış/a.md', 'notlar/../../dış/a.md', 'notlar/', 'notlar/yok.md', checkout]
        try:
            os.symlink(self.base / 'dış', self.vault / 'bağ', target_is_directory=True)
            os.symlink(self.base / 'dış/a.md', self.vault / 'notlar/bağ.md')
            refs += ['bağ/a.md', 'notlar/bağ.md']
        except OSError:
            pass
        for order in (refs, refs[::-1]):
            self.assertEqual(self.hidden(order), set(refs) - set(plain))

    def test_any_failed_look_at_the_index_stops_the_reader(self):
        self.note('Notlar/Gizli.md', 'private')
        real = self.db.execute
        for refs, looks in (['notlar/gizli.md'], 3), ([*(f'a/{n}.md' for n in range(500)), 'notlar/gizli.md'], 4):
            for failing in range(1, looks + 2):
                asked = []

                def execute(sql, *values):
                    if 'FROM markdown_sources' in sql:
                        asked.append(sql)
                        if len(asked) == failing:
                            raise sqlite3.OperationalError('database is locked')
                    return real(sql, *values)
                with self.subTest(refs=len(refs), failing=failing):
                    if failing > looks:
                        self.assertEqual(projections._hidden_ref_sources(mock.Mock(execute=execute), refs), {'notlar/gizli.md'})
                    else:
                        with self.assertRaises(sqlite3.OperationalError):
                            projections._hidden_ref_sources(mock.Mock(execute=execute), refs)

    def test_a_database_without_a_source_index_is_read(self):
        bare = sqlite3.connect(':memory:')
        self.addCleanup(bare.close)
        self.assertEqual(projections._hidden_ref_sources(bare, ['notlar/a.md']), set())


if __name__ == '__main__':
    unittest.main()
