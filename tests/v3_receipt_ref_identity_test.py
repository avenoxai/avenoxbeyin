"""Only the original note may make its previously private receipt visible again."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, inherited_env, install
from v3_sync_test import load_module


REF = 'notes/kaynak.md'
OTHER = 'notes/other.md'
SUMMARY = 'SYNTHETIC_HIDDEN_CLAIM'
CONTROL = 'SYNTHETIC_VISIBLE_CONTROL'
LINK = 'https://example.test/private-outcome'
IDENT = 'hidden-receipt'
DIGEST = hashlib.sha256(IDENT.encode()).hexdigest()


class ReceiptIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='receipt-identity-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.note = self.vault / REF
        self.note.parent.mkdir(parents=True)
        (self.vault / OTHER).write_text('Public control.', encoding='utf-8')
        self.subject = load_module()
        scripts = str(Path(self.subject.__file__).parent)
        sys.path.insert(0, scripts)
        self.addCleanup(sys.path.remove, scripts)
        self.engine = self.subject.SyncEngine(self.vault, self.state)

    def write(self, visibility='private', identity=None, body='Original text.', **extra):
        metadata = dict(visibility=visibility, **extra)
        if identity:
            metadata['id'] = identity
        self.note.write_text(self.subject.render(metadata, body), encoding='utf-8')

    def submit(self):
        return self.engine.receipt(IDENT, SUMMARY, [OTHER, REF], 'codex', session='synthetic', links=[LINK])

    def settle_receipts(self):
        # Move beyond the two-second window so the next sync can reuse the directory scan.
        os.utime(self.vault / 'receipts', (1_600_000_000,) * 2)

    def views(self):
        paths = [*self.vault.glob('daily/v3/*.md'), self.vault / 'knowledge/v3/outcomes.md']
        self.assertGreater(len(paths), 1)
        return '\n'.join(path.read_text(encoding='utf-8') for path in paths)

    def assert_hidden(self, engine=None, *, visible_refs=(OTHER,)):
        from beyin_v3_projections import latest_receipts, recent_receipts
        engine = engine or self.engine
        with engine.store._connect() as db:
            latest = list(latest_receipts(db, self.vault, {'synthetic'}))
            items = recent_receipts(db, vault=self.vault)['items']
        self.assertNotIn(SUMMARY, json.dumps(latest))
        self.assertNotIn(SUMMARY, json.dumps(items))
        self.assertNotIn(LINK, json.dumps(items))
        item = next(row for row in items if DIGEST in row['source'])
        self.assertTrue(item['summary_withheld'])
        self.assertEqual(item['refs'], list(visible_refs))
        self.assertEqual(item['refs_withheld'], {'private': 1, 'missing': 0})
        for marker in (SUMMARY, IDENT):
            self.assertNotIn(marker, self.views())

    def test_same_path_does_not_release_old_claims_or_hide_new_ones(self):
        self.write()
        source = self.vault / self.submit()['source']
        original = source.read_bytes()
        self.note.rename(self.note.with_name('moved.md'))
        self.engine.sync()
        self.write('public', body='Different work.')
        self.engine.sync()
        self.assert_hidden()
        self.engine.receipt('new', CONTROL, [REF], 'claude')
        self.assertIn(CONTROL, self.views())
        self.assert_hidden()
        self.submit()  # Idempotent replay must not adopt the new note as evidence.
        self.assertEqual(source.read_bytes(), original)
        rebuilt = self.subject.SyncEngine(self.vault, self.state.with_name('rebuilt'))
        self.assertEqual(rebuilt.sync(full=True)['status'], 'succeeded')
        self.assert_hidden(rebuilt)
        self.assertIn(CONTROL, self.views())

    def test_explicit_publication_requires_the_same_id_and_contents(self):
        self.write(identity='stable')
        self.submit()
        for identity, body in (('other', 'Original text.'), ('stable', 'Other text.')):
            self.write('public', identity, body)
            self.engine.sync()
            self.assert_hidden()
        self.write('public', 'stable')
        self.engine.sync()
        self.assertIn(SUMMARY, self.views())
        self.write('public', 'stable', 'Different work.')
        self.engine.sync()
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
        from beyin_v3_projections import render_receipt
        self.write()
        self.engine.sync()
        event = dict(event_id=IDENT, refs=[OTHER, REF], summary=SUMMARY, harness='codex',
                     session='synthetic', created_at=datetime.now(timezone.utc).isoformat())
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_private_refs')
            db.execute('INSERT INTO receipts VALUES (?,?)', (IDENT, json.dumps(event)))
        source = self.vault / 'receipts' / (DIGEST + '.md')
        source.parent.mkdir(exist_ok=True)
        source.write_text(render_receipt(event), encoding='utf-8')
        self.write('public', body='New owner.')
        self.engine.sync()
        self.assert_hidden()

    def test_interrupted_submission_keeps_proof_even_before_first_sync(self):
        self.write()
        with patch.object(self.engine, 'sync', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.submit()
        self.write('public', body='Reused during recovery.')
        self.engine.sync()
        self.assert_hidden()

    def test_recovery_after_a_move_keeps_the_claim_hidden_when_the_path_is_reused(self):
        self.write()
        with patch.object(self.engine, 'sync', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.submit()
        self.assertTrue(list(self.engine.journal.glob('*.json')))
        self.note.rename(self.note.with_name('moved.md'))
        reports = [self.engine.sync(), self.engine.sync()]
        self.assertEqual([report['status'] for report in reports], ['succeeded', 'succeeded'],
                         [report['conflicts'] for report in reports])
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.write('public', body='Unrelated public note at the old path.')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assert_hidden()

    def test_legacy_move_already_synced_keeps_the_last_private_deletion(self):
        self.write()
        self.submit()
        self.note.rename(self.note.with_name('moved.md'))
        self.engine.sync()
        # A released index retains a deleted note's last snapshot, but has
        # neither a per-ref table nor a sidecar for its old receipt.
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')
        marker, = (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json')
        marker.unlink()
        self.write('public', body='New owner.')
        self.engine.sync()
        self.assert_hidden()

    def test_failed_marker_write_does_not_publish_or_queue_a_claim(self):
        self.write()
        with patch.object(self.subject, 'atomic', side_effect=OSError('no space')) as writer:
            with self.assertRaises(OSError):
                self.submit()
        self.assertIn('.md.private-', writer.call_args.args[0].name)
        self.assertFalse((self.vault / 'receipts' / (DIGEST + '.md')).exists())
        self.assertFalse(list(self.engine.journal.glob('*.json')))
        self.write('public', body='Reused.')
        self.engine.sync()
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM receipts WHERE id=?', (IDENT,)).fetchone())

    def test_receipt_waits_for_the_marker_and_its_directory_to_be_durable(self):
        import beyin_v3_notes as notes
        self.write()
        receipts = self.vault / 'receipts'
        for directory in (receipts, self.vault):
            def full(path):
                if path.parent == directory:
                    raise OSError('directory full')

            with self.subTest(directory=directory), patch.object(notes, '_fsync_parent', side_effect=full):
                with self.assertRaisesRegex(OSError, 'directory full'):
                    self.submit()
                self.assertFalse((receipts / (DIGEST + '.md')).exists())
                self.assertFalse(list(self.engine.journal.glob('*.json')))
                marker, = receipts.glob(DIGEST + '.md.private-*.json')
                marker.unlink()

    def test_damaged_marker_blocks_only_its_receipt_on_a_new_device(self):
        self.write(identity='stable')
        self.submit()
        marker, = (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json')
        for text in (REF, SUMMARY, IDENT, 'Original text.', 'stable'):
            self.assertNotIn(text, marker.read_text(encoding='utf-8'))
        marker.write_text('[' * 1200, encoding='utf-8')
        self.write('public', 'stable')
        self.engine.receipt('control', CONTROL, [OTHER], 'claude')
        other = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
        result = other.sync(full=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(any('private receipt provenance' in warning['reason'] for warning in result['warnings']))
        self.assert_hidden(other)
        self.assertIn(CONTROL, self.views())
        self.assertEqual(marker.read_text(encoding='utf-8'), '[' * 1200)

    def test_first_receipt_in_second_query_batch_still_hides_its_claim(self):
        from beyin_v3_projections import _receipt_view_contents
        self.write()
        self.submit()
        self.write('public', body='New owner.')
        self.engine.sync()
        with self.engine.store._connect() as db:
            # The renderer orders by id. Put exactly 500 ordinary claims before the protected one.
            for index in range(500):
                ident = f'earlier-{index}'
                ordinary = dict(event_id=ident, refs=[OTHER], summary=CONTROL, harness='manual',
                                created_at='2025-01-01T00:00:00+00:00')
                db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps(ordinary)))
            text = '\n'.join(_receipt_view_contents(self.engine, db).values())
        self.assertIn(CONTROL, text)
        self.assertIn(DIGEST, text)
        self.assertNotIn(SUMMARY, text)

    def test_conflicting_device_marker_cannot_publish_a_different_private_version(self):
        self.write(identity='stable')
        self.submit()
        # The second device receives the receipt before its marker and sees a different note.
        marker, = (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json')
        original = marker.read_bytes()
        marker.unlink()
        self.write(identity='stable', body='Other version.')
        other = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
        self.addCleanup(other.store.close)
        other.sync(full=True)
        self.assertNotEqual(marker.read_bytes(), original)
        self.write('public', 'stable', 'Other version.')
        self.engine.sync(full=True)
        self.assert_hidden()

    def test_receipt_indexed_during_rollback_still_needs_its_private_marker(self):
        self.write(identity='original')
        self.submit()
        self.write('public', identity='replacement')
        self.settle_receipts()
        other = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
        self.addCleanup(other.store.close)
        other.sync(full=True)
        # A prior release indexed the receipt and directory signature without its marker.
        with other.store._connect() as db:
            db.execute('DELETE FROM receipt_private_refs')
            db.execute('DELETE FROM receipt_ref_origins')
        other.sync()
        self.assert_hidden(other)

    def test_shorter_receipt_from_another_device_cannot_escape_a_private_marker(self):
        self.write()
        source = self.vault / self.submit()['source']
        # A sync conflict kept only the first ref, but the second ref's marker survived.
        header, body = self.subject.parse(source.read_text(encoding='utf-8'))
        source.write_text(self.subject.render(dict(header, refs=[OTHER]), body), encoding='utf-8')
        other = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
        self.addCleanup(other.store.close)
        other.sync(full=True)
        self.assert_hidden(other, visible_refs=())

    def test_oversize_note_cannot_authorize_a_receipt_after_path_reuse(self):
        self.write('public', body='x' * 4097)
        with patch.object(self.subject, 'SOURCE_MAX_BYTES', 4096):
            self.submit()
        self.write('public', body='New owner.')
        self.engine.sync()
        self.assert_hidden()

    def test_ordinary_edit_does_not_pin_or_suppress_a_public_claim(self):
        self.write('internal')
        self.submit()
        self.write('public', body='Ordinary edited note.')
        self.engine.sync()
        self.assertIn(SUMMARY, self.views())
        self.assertFalse(list((self.vault / 'receipts').glob('*.private-*.json')))
        from beyin_v3_projections import latest_receipts, recent_receipts, receipt_view_plan
        with self.engine.store._connect() as db:
            self.assertEqual(next(latest_receipts(db, self.vault))[1]['summary'], SUMMARY)
            self.assertEqual(recent_receipts(db, vault=self.vault)['items'][0]['links'], [LINK])
            with patch('beyin_v3_projections._hidden_ref_sources', side_effect=AssertionError):
                plan = receipt_view_plan(self.engine, db, [])
            self.assertGreater(len(plan), 1)
            self.assertNotIn(SUMMARY, str(plan))

    def test_missing_marker_inventory_during_rebuild_fails_closed_and_recovers(self):
        from beyin_v3_projections import latest_receipts, recent_receipts
        self.write()
        self.submit()
        self.engine.receipt('control', CONTROL, [OTHER], 'claude')
        self.write('public', body='Replacement.')
        rebuilt = self.subject.SyncEngine(self.vault, self.state.with_name('rebuild'))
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
            self.assertFalse(list(latest_receipts(db, self.vault)))
            self.assertNotIn(SUMMARY, json.dumps(recent_receipts(db, vault=self.vault)))
        self.assertEqual(rebuilt.sync()['status'], 'succeeded')
        self.assert_hidden(rebuilt)
        self.assertIn(CONTROL, self.views())

    def test_index_only_observation_does_not_write_the_vault(self):
        self.write('public')
        self.submit()
        self.settle_receipts()
        self.write('private')
        before = {file: file.read_bytes() for file in self.vault.rglob('*') if file.is_file()}
        self.engine.sync(index_only=True)
        self.assertEqual(before, {file: file.read_bytes() for file in self.vault.rglob('*') if file.is_file()})
        self.write('public', body='Other work.')
        self.engine.sync()
        self.assert_hidden()
        self.assertTrue(list((self.vault / 'receipts').glob('*.private-*.json')))
        other = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
        self.addCleanup(other.store.close)
        other.sync()
        self.assert_hidden(other)

    def drop_provenance(self):
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_private_refs')
            db.execute('DROP TABLE IF EXISTS receipt_ref_origins')
        for marker in (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json'):
            marker.unlink()

    def test_pre_upgrade_explicit_move_keeps_the_original_untrusted_snapshot(self):
        self.write('internal', identity='stable', trust='untrusted')
        self.submit()
        self.note.rename(self.note.with_name('moved.md'))
        self.engine.sync()
        self.drop_provenance()
        self.write('public', identity='replacement')
        self.engine.sync()
        self.assert_hidden()

    def test_legacy_explicit_delete_and_rollback_writes_are_checked(self):
        self.write(identity='stable')
        self.submit()
        self.note.unlink()
        self.engine.sync()
        self.drop_provenance()
        # 3.25.2 may have written the receipt after a previous upgrade. The
        # existence of a protection table does not date every receipt in it.
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE receipt_private_refs(digest TEXT, position INTEGER, proof TEXT NOT NULL, '
                       'PRIMARY KEY(digest,position))')
        self.write('public', identity='replacement')
        self.engine.sync()
        self.assert_hidden()
        self.engine.receipt('new-owner', CONTROL, [REF], 'codex')
        self.assertIn(CONTROL, self.views())
        self.assert_hidden()

    def test_public_identity_returns_after_a_different_private_note(self):
        self.write('public', identity='initial')
        self.submit()
        self.write('private', identity='other')
        self.engine.sync()
        self.assert_hidden()
        # The durable receipt identity also wins over the new owner on a
        # second device that first indexes the vault during the transition.
        rebuilt = self.subject.SyncEngine(self.vault, self.state.with_name('other'))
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
        path.parent.mkdir()
        path.write_text(self.subject.render({'id': 'blocked', 'visibility': 'private'}, 'Body.'), encoding='utf-8')
        config = self.state / 'index.json'
        config.write_text(json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}), encoding='utf-8')
        original = Path.open

        def protected_open(file, *args, **kwargs):
            if file == path:
                self.fail('No contents from an excluded source may be read to prove its visibility.')
            return original(file, *args, **kwargs)

        with patch.object(Path, 'open', protected_open):
            self.engine.receipt(IDENT, SUMMARY, [OTHER, ref], 'codex', session='synthetic')
        path.write_text('Different, public note.', encoding='utf-8')
        config.unlink()
        self.engine.sync()
        self.assert_hidden()
        self.engine.receipt('new-visible', CONTROL, [ref], 'codex')
        self.assertIn(CONTROL, self.views())

    def test_upgrade_remembers_exclusions_in_the_last_legacy_snapshot(self):
        ref = 'vendor/old.md'
        path = self.vault / ref
        path.parent.mkdir()
        path.write_text(self.subject.render({'visibility': 'private'}, 'Old.'), encoding='utf-8')
        config = self.state / 'index.json'
        config.write_text('{"excluded_dirs":["vendor"]}', encoding='utf-8')
        self.engine.receipt(IDENT, SUMMARY, [OTHER, ref], 'codex', session='synthetic')
        self.drop_provenance()
        config.unlink()
        path.write_text('A replacement.', encoding='utf-8')
        self.engine.sync()
        self.assert_hidden()

    def test_transient_marker_error_blocks_but_does_not_erase_existing_proof(self):
        self.write(identity='stable')
        self.submit()
        self.write('public', identity='stable')
        marker, = (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json')
        data = marker.read_bytes()
        original = Path.open

        def denied(file, *args, **kwargs):
            if file == marker:
                raise PermissionError('unavailable marker')
            return original(file, *args, **kwargs)

        self.settle_receipts()
        with patch.object(Path, 'open', denied):
            self.assertEqual(self.engine.sync(full=True)['status'], 'degraded')
            self.assert_hidden()
            self.assertEqual(self.engine.sync()['status'], 'degraded')
            self.assert_hidden()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        self.assertIn(SUMMARY, self.views())
        self.assertEqual(marker.read_bytes(), data)

    def test_readers_respect_existing_markers_before_a_first_sync(self):
        from beyin_v3_projections import latest_receipts, recent_receipts
        self.write(identity='stable')
        self.submit()
        self.write('public', identity='unrelated')
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')
            db.execute('DROP TABLE IF EXISTS receipt_ref_origins')
            self.assertNotIn(SUMMARY, json.dumps(list(latest_receipts(db, self.vault))))
            self.assertNotIn(SUMMARY, json.dumps(recent_receipts(db, vault=self.vault)))
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='receipt_private_refs'").fetchone())

    def test_current_ref_filter_runs_before_the_publication_exception(self):
        from beyin_v3_projections import recent_receipts
        self.write(identity='stable')
        self.submit()
        self.write('public', identity='stable')
        self.engine.sync()
        with self.engine.store._connect() as db, patch('beyin_v3_projections._published_identity') as verify:
            data = recent_receipts(db, vault=self.vault, source_allowed=lambda path, **kw: path != REF)
            self.assertNotIn(SUMMARY, json.dumps(data))
            verify.assert_not_called()

    def test_missing_origin_after_rollback_precedes_sync(self):
        from beyin_v3_projections import latest_receipts, recent_receipts
        self.write('private', identity='retired')
        self.submit()
        self.write('public', identity='different')
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute('DELETE FROM receipt_private_refs')
            db.execute('DELETE FROM receipt_ref_origins')
        for marker in (self.vault / 'receipts').glob(DIGEST + '.md.private-*.json'):
            marker.unlink()
        with self.engine.store._connect() as db:
            self.assertNotIn(SUMMARY, json.dumps(list(latest_receipts(db, self.vault))))
            self.assertNotIn(SUMMARY, json.dumps(recent_receipts(db, vault=self.vault)))
            self.assertIsNone(db.execute('SELECT 1 FROM receipt_ref_origins').fetchone())
        self.engine.sync()
        self.assert_hidden()

    def test_opening_and_project_check_live_privacy_without_sync(self):
        from beyin_v3_hook import receipt_context
        from beyin_v3_bridge import project_context

        def clients():
            return (receipt_context(self.vault, self.state),
                    project_context(self.vault, self.state, 'project', 'display', tasks=False))

        self.write('public', identity='live')
        self.engine.receipt('fallback', CONTROL, [OTHER], 'codex', session='synthetic')
        self.submit()
        with self.engine.store._connect() as db:
            db.execute("INSERT INTO receipt_checkpoints(harness,session,project_id,at) VALUES ('codex','synthetic','project',1)")
        for text in clients():
            self.assertIn(SUMMARY, text)
        self.write('private', identity='live')
        for text in clients():
            self.assertNotIn(SUMMARY, text)
            self.assertIn(CONTROL, text)
        self.write('public', identity='live', trusted=False)
        for text in clients():
            self.assertNotIn(SUMMARY, text)
            self.assertIn(CONTROL, text)
        self.note.unlink()
        for text in clients():
            self.assertNotIn(SUMMARY, text)
            self.assertIn(CONTROL, text)

    def test_openings_recheck_the_receipt_itself_before_showing_the_indexed_summary(self):
        from beyin_v3_bridge import project_context
        from beyin_v3_hook import receipt_context
        self.write('public', identity='live')
        self.engine.receipt('fallback', CONTROL, [OTHER], 'codex', session='synthetic')
        with self.engine.store._connect() as db:
            db.execute("INSERT INTO receipt_checkpoints(harness,session,project_id,at) VALUES ('codex','synthetic','project',1)")

        def both(visible):
            for output in (receipt_context(self.vault, self.state),
                           project_context(self.vault, self.state, 'project', 'display', tasks=False)):
                self.assertIn(SUMMARY if visible else CONTROL, output)
                self.assertNotIn(CONTROL if visible else SUMMARY, output)

        for style in ('regular', 'external'):
            result = (self.submit() if style == 'regular' else
                      self.engine.receipt('external', SUMMARY, [], 'codex', session='synthetic',
                                          evidence='none', reason='Synthetic external task.'))
            path = self.vault / result['source']
            original = path.read_text(encoding='utf-8')
            both(True)
            path.write_bytes(original.replace('\n', '\r\n').encode())
            both(True)
            path.write_bytes(b'A historical plain-text receipt.')
            both(True)
            for metadata in ('"visibility": "private"', '"trust": "untrusted"', '"trusted": false'):
                with self.subTest(style=style, metadata=metadata):
                    path.write_bytes(original.replace('{', '{\n' + metadata + ',', 1).encode())
                    both(False)
            path.write_bytes(b'---\nvisibility: private\n---\nReplacement.')
            self.engine.sync(full=True)
            both(False)

    def test_opening_does_not_treat_a_partial_header_as_plain_text(self):
        from beyin_v3_projections import current_receipt
        paths = [self.vault / self.engine.receipt(f'claim-{i}', SUMMARY, [OTHER], 'codex')['source']
                 for i in range(5)]
        private = b'---\nvisibility: private\n---\n'
        with self.engine.store._connect() as db:
            for remaining in (1, 2, 5):
                for i, path in enumerate(paths):
                    path.write_bytes(private.ljust(16384 - (remaining if i == 1 else 0), b'x'))
                paths[0].write_bytes((b'\xef\xbb\xbf' if remaining == 5 else b'') + private)
                self.assertIsNone(current_receipt(db, self.vault, self.state))
            paths[-1].write_bytes(b' ' * 16384 + private)
            self.assertIsNone(current_receipt(db, self.vault, self.state))

    def test_opening_never_reads_a_newly_excluded_or_oversize_ref(self):
        from beyin_v3_hook import receipt_context
        ref = 'vendor/evidence.md'
        path = self.vault / ref
        path.parent.mkdir()
        path.write_text(self.subject.render({'id': 'evidence', 'visibility': 'private'}, 'Body.'), encoding='utf-8')
        receipt = self.vault / self.engine.receipt(IDENT, SUMMARY, [ref], 'codex')['source']
        path.write_text(self.subject.render({'id': 'evidence', 'visibility': 'public'}, 'Body.'), encoding='utf-8')
        self.engine.sync()
        self.assertIn(SUMMARY, receipt_context(self.vault, self.state))
        config = self.state / 'index.json'
        config.write_text('{"excluded_dirs": ["vendor"]}', encoding='utf-8')
        real_path_open, real_open = Path.open, open

        def checked(function):
            def read(file, *args, **kwargs):
                if Path(file) in (path, receipt):
                    self.fail('Do not open the receipt or an excluded or oversized source.')
                return function(file, *args, **kwargs)
            return read

        with patch.object(Path, 'open', checked(real_path_open)), patch('builtins.open', checked(real_open)):
            self.assertNotIn(SUMMARY, receipt_context(self.vault, self.state))
        config.unlink()
        path.write_bytes(b'A' * (2 * 1024 * 1024))
        with patch.object(Path, 'open', checked(real_path_open)), patch('builtins.open', checked(real_open)):
            self.assertNotIn(SUMMARY, receipt_context(self.vault, self.state))

    def test_unindexed_markdown_cannot_publish_its_claim_without_evidence(self):
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        for index, ref in enumerate(('.hidden/note.md', 'notes/config.md')):
            path = self.vault / ref
            path.parent.mkdir(exist_ok=True)
            path.write_text(self.subject.render({'visibility': 'private'}, 'Original.'), encoding='utf-8')
            self.engine.receipt(f'skipped-{index}', SUMMARY, [ref], 'codex')
            path.write_text('New owner.', encoding='utf-8')
        self.engine.receipt('outside', CONTROL, [], 'codex', evidence='none', reason='Used an external document.')
        self.engine.sync(full=True)
        with self.engine.store._connect() as db:
            data = recent_receipts(db, vault=self.vault, source_allowed=source_filter(self.vault, self.state))
        for text in (json.dumps(data), self.views()):
            self.assertNotIn(SUMMARY, text)
            self.assertIn(CONTROL, text)
        self.assertEqual(len(list((self.vault / 'receipts').glob('*.md.private-*.json'))), 2)

    def test_installed_clients_and_forget(self):
        home = self.state.with_name('home')
        home.mkdir()
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                            LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        done = install(self.vault, self.state, env)
        self.assertEqual(done.returncode, 0, done.stderr)

        def run(*arguments, client=None):
            script = self.vault / ('beyin.py' if not client else '.claude/scripts/beyin_v3_hook.py')
            data = None
            if client:
                arguments = ('--vault', str(self.vault), '--state', str(self.state), '--harness', client)
                data = json.dumps({'hook_event_name': 'SessionStart', 'session_id': 'check-' + client}).encode()
            result = subprocess.run([sys.executable, str(script), *arguments], cwd=self.vault, env=env,
                                    capture_output=True, timeout=120, input=data)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.decode('utf-8')

        self.write()
        run('receipt', '--event-id', 'control', '--ref', OTHER, '--summary', CONTROL)
        run('receipt', '--event-id', IDENT, '--ref', REF, '--summary', SUMMARY, '--link', LINK)
        source = self.vault / 'receipts' / (DIGEST + '.md')
        original = source.read_bytes()
        self.note.rename(self.note.with_name('moved.md'))
        run('sync')
        self.write('public', body='Different work.')
        run('sync')
        for output in (run(client='claude'), run(client='codex'), run('recap', '--json'), self.views()):
            self.assertIn(CONTROL, output)
            self.assertNotIn(SUMMARY, output)
            self.assertNotIn(LINK, output)
        self.assertEqual(source.read_bytes(), original)
        run('receipt-forget', '--hash', DIGEST, '--apply')
        self.assertFalse(source.exists())
        source.write_bytes(original)
        run('sync', '--full')
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM receipt_private_refs WHERE digest=?', (DIGEST,)).fetchone())
            self.assertIsNone(db.execute('SELECT 1 FROM receipt_ref_origins WHERE digest=?', (DIGEST,)).fetchone())
        self.assertNotIn(DIGEST, run('recap', '--json'))
        self.assertNotIn(SUMMARY, self.views())


if __name__ == '__main__':
    unittest.main()
