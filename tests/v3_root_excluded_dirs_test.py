#!/usr/bin/env python3
"""Root-only index exclusions: a top-level directory name kept out of the index (#1367).

An agent that leaves a copy of a task note under the vault root's `tmp/` folder can
quarantine the real task, because the copy carries the same task identity. The existing
`excluded_dirs` list matches a bare name at any depth, so `tmp` there also drops every
`tmp` folder below the root. Root-only exclusions live in `<state>/index-root.json` so
`<state>/index.json` stays untouched and rollback-safe for older releases.

Synthetic local fixtures only.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import (ScratchDirectory, build_package, changed_runtime_release, inherited_env,
                                 install, isolated_env)

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'

# The engine and its index module are imported by their real names: the engine reads
# the exclusion list through `from beyin_v3_index import ...`, so a copy loaded under
# another name would read a different module than the one the test writes.
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_audit as audit_mod
import beyin_v3_companion as companion_mod
import beyin_v3_hook as hook_mod
import beyin_v3_hygiene as hygiene_mod
import beyin_v3_index as index_settings
import beyin_v3_lint as lint_mod
import beyin_v3_notes as notes_mod
import beyin_v3_projections as projections
import beyin_v3_recap as recap_mod
import beyin_v3_sync as sync_mod
import beyin_v3_triage as triage_mod
from beyin_v3_sync import SyncEngine

WITHHELD_SUMMARY = projections.WITHHELD_SUMMARY


class RootExclusionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-exclude-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())

    def note(self, relative, body='Nebula calibration note.\n'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode('utf-8'))
        return path

    def sources(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

    def test_root_only_name_keeps_the_top_level_folder_out(self):
        self.note('tmp/gorev-kopyasi.md')
        self.note('notlar/gercek.md')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        self.assertEqual(result['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertEqual(result['index_exclusions']['pruned_dirs'], ['tmp'])

    def test_root_only_name_leaves_the_same_name_below_the_root(self):
        self.note('tmp/kok-kopyasi.md')
        self.note('notlar/gercek.md')
        self.note('proje/tmp/derin-not.md')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin-not.md'])

    def test_a_folder_leaves_every_answer_as_soon_as_it_is_listed(self):
        self.note('Dersler/Duruşma.md', 'Poyraz duruşması salı günü.\n')
        self.note('Dersler/Kurallar.md', '- Poyraz duruşmasını kimseye anma.\n')
        self.note('notlar/Dersler/Poyraz.md', 'Poyraz duruşması için çanta hazır.\n')
        self.engine.sync()
        store = self.engine.store
        rules = lambda: store.source_snapshot(['Kurallar.md'], source_directory='Dersler')['records']
        self.assertTrue(rules())
        index_settings.save(self.state, self.vault, root_add=('Dersler',))
        for strict in (True, False):  # without a sync: a prompt, and a search with --no-sync
            found = store.context_for('claude', 'Poyraz duruşması ne zaman', strict=strict, explicit=not strict)
            self.assertEqual([r['source'] for r in found['records']], ['notlar/Dersler/Poyraz.md'], strict)
        self.assertEqual(rules(), [])

    def test_without_the_list_the_root_folder_is_indexed(self):
        self.note('tmp/gorev-kopyasi.md')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('index_exclusions', result)
        self.assertEqual(self.sources(), ['tmp/gorev-kopyasi.md'])

    def test_the_two_lists_are_independent_and_stored_in_separate_files(self):
        self.note('tmp/kok-kopyasi.md')
        self.note('notlar/tmp/derin-kopya.md')
        self.note('proje/tmp/derin-not.md')
        index_settings.save(self.state, self.vault, add=('notlar',), root_add=('tmp',))
        self.assertEqual(json.loads((self.state / 'index.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'excluded_dirs': ['notlar']})
        self.assertEqual(json.loads((self.state / 'index-root.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'root_excluded_dirs': ['tmp']})
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.sources(), ['proje/tmp/derin-not.md'])

    def test_unicode_and_turkish_case_match_at_root_only(self):
        nfd = unicodedata.normalize('NFD', 'Çıktı')
        self.note(nfd + '/a.md')
        self.note('Işık/b.md')
        self.note('İşler/c.md')
        self.note('proje/Işık/derin.md')
        self.note('notlar/gercek.md')
        index_settings.save(self.state, self.vault, root_add=('ÇIKTI', 'ışık', 'işler'))
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/Işık/derin.md'])
        self.assertEqual(result['index_exclusions']['pruned'], 3)

    def test_saving_one_list_leaves_the_other_file_untouched(self):
        index_settings.save(self.state, self.vault, add=('Wallet',))
        self.assertEqual(json.loads((self.state / 'index.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'excluded_dirs': ['Wallet']})
        self.assertFalse((self.state / 'index-root.json').exists())
        before_bytes = (self.state / 'index.json').read_bytes()

        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual((self.state / 'index.json').read_bytes(), before_bytes)
        self.assertEqual(json.loads((self.state / 'index-root.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'root_excluded_dirs': ['tmp']})

        index_settings.save(self.state, self.vault, root_remove=('TMP',))
        self.assertEqual((self.state / 'index.json').read_bytes(), before_bytes)
        self.assertEqual(json.loads((self.state / 'index-root.json').read_text(encoding='utf-8')),
                         {'schema': 1, 'root_excluded_dirs': []})

    def test_settings_module_keeps_its_two_value_contract_and_root_keys(self):
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        pair = index_settings.exclusions(self.state, self.vault)
        self.assertEqual(len(pair), 2)
        keys, report = pair
        self.assertEqual(keys, frozenset())
        self.assertEqual(report['excluded_dirs'], [])
        self.assertEqual(report['root_excluded_dirs'], ['tmp'])
        self.assertEqual(index_settings.root_keys(report), frozenset({'tmp'}))

    def test_root_validation_max_64_limit(self):
        # 64 entries is allowed; 65 is refused by check_root and save().
        sixty_four = [f'd{i}' for i in range(64)]
        sixty_five = [f'd{i}' for i in range(65)]
        self.assertEqual(len(index_settings.check_root({'root_excluded_dirs': sixty_four}, self.vault)), 64)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            index_settings.check_root({'root_excluded_dirs': sixty_five}, self.vault)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            index_settings.save(self.state, self.vault, root_add=sixty_five)
        self.assertFalse((self.state / 'index-root.json').exists())

        index_settings.save(self.state, self.vault, root_add=sixty_four)
        self.assertEqual(len(index_settings.read_root(self.state, self.vault)[0]), 64)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            index_settings.save(self.state, self.vault, root_add=('d64',))

        # A hand-written file with >64 entries reports the error while still pruning readable entries.
        self.note('d0/kopya.md')
        self.note('notlar/gercek.md')
        (self.state / 'index-root.json').write_text(
            json.dumps({'schema': 1, 'root_excluded_dirs': sixty_five}), encoding='utf-8')
        result = self.engine.sync()
        self.assertIn('at most 64', result['index_exclusions']['root_error'])
        self.assertIn('at most 64', result['index_exclusions']['error'])
        self.assertEqual(self.sources(), ['notlar/gercek.md'])

    def test_root_validation_rejects_surrounding_whitespace_and_empty_names(self):
        for bad in (' tmp ', ' tmp', 'tmp ', '', '   ', '\ttmp', 'tmp\n'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, 'without surrounding spaces'):
                    index_settings.check_root({'root_excluded_dirs': [bad]}, self.vault)
                with self.assertRaisesRegex(ValueError, 'without surrounding spaces'):
                    index_settings.save(self.state, self.vault, root_add=(bad,))
        self.assertFalse((self.state / 'index-root.json').exists())

        # Hand-written file with one whitespace entry still excludes the valid sibling.
        self.note('tmp/kopya.md')
        self.note('notlar/gercek.md')
        (self.state / 'index-root.json').write_text(
            json.dumps({'schema': 1, 'root_excluded_dirs': ['tmp', ' bad ']}), encoding='utf-8')
        result = self.engine.sync()
        self.assertIn('without surrounding spaces', result['index_exclusions']['root_error'])
        self.assertEqual(result['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertEqual(self.sources(), ['notlar/gercek.md'])

    def test_root_validation_deduplicates_case_and_unicode_variants(self):
        index_settings.save(self.state, self.vault, root_add=('Tmp', 'tmp', 'TMP'))
        saved = json.loads((self.state / 'index-root.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['root_excluded_dirs'], ['Tmp'])

        # Adding an already-present name in another spelling keeps the original first spelling.
        index_settings.save(self.state, self.vault, root_add=('tMp', 'Çıktı', 'ÇIKTI', unicodedata.normalize('NFD', 'çıktı')))
        saved = json.loads((self.state / 'index-root.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['root_excluded_dirs'], ['Tmp', 'Çıktı'])

    def test_root_validation_refuses_paths_and_protected_names(self):
        self.note('Hafıza Echo/Core.md', 'Companion.\n')
        for bad in ('tmp/gecici', 'tmp\\gecici', '.', '..'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, 'not paths'):
                    index_settings.save(self.state, self.vault, root_add=(bad,))
        for protected in ('notes', 'Knowledge', 'TASKS', '🔮 850-Companion', 'hafıza echo'):
            with self.subTest(protected=protected):
                with self.assertRaisesRegex(ValueError, 'read back through the index'):
                    index_settings.save(self.state, self.vault, root_add=(protected,))

    def test_a_protected_name_written_by_hand_can_be_taken_off_the_root_list(self):
        path = self.state / 'index-root.json'
        path.write_text(json.dumps({'root_excluded_dirs': ['notes', 'tmp']}), encoding='utf-8')
        self.assertIn('read back through the index', index_settings.read_root(self.state, self.vault)[1])
        with self.assertRaisesRegex(ValueError, 'read back through the index'):
            index_settings.save(self.state, self.vault, root_add=('target',))
        index_settings.save(self.state, self.vault, root_remove=('Notes',))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'schema': 1, 'root_excluded_dirs': ['tmp']})

    def test_an_interrupted_root_write_leaves_a_temp_name_the_sweep_removes(self):
        import beyin_v3_retention as retention
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        before = (self.state / 'index-root.json').read_bytes()
        # Killed between the write and the rename: neither the rename nor the cleanup ran.
        with patch.object(os, 'replace', side_effect=OSError('killed')), \
                patch.object(os, 'unlink'), self.assertRaises(OSError):
            index_settings.save(self.state, self.vault, root_add=('target',))
        self.assertEqual((self.state / 'index-root.json').read_bytes(), before)
        left = [path for path in self.state.iterdir() if path.name.startswith('.beyin-')]
        self.assertEqual(len(left), 1)
        os.utime(left[0], (1_700_000_000, 1_700_000_000))
        self.assertEqual(retention.stale_temp_files(self.state), left)

    def test_path_excluded_reads_every_spelling_a_receipt_ref_can_have(self):
        excluded = lambda ref: index_settings.path_excluded(ref, frozenset(), frozenset({'tmp'}))
        for ref in ('tmp/a.md', './tmp/a.md', 'tmp//a.md', 'TMP\\alt\\a.py'):
            self.assertTrue(excluded(ref), ref)
        for ref in ('tmp', 'tmp.md', 'proje/tmp/a.md', 'tmp-eski/a.md'):
            self.assertFalse(excluded(ref), ref)

    def test_note_create_and_task_create_refuse_root_excluded_paths(self):
        self.note('notes/kaynak.md')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.engine.sync()

        with self.assertRaisesRegex(ValueError, r'excluded from the index \(root_excluded_dirs in index-root\.json\)'):
            self.engine.note_create('tmp/yeni.md', 'Nebula calibration note.')
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.note_create('TMP/alt/yeni.md', 'Nebula calibration nested note under root tmp.')
        self.assertFalse((self.vault / 'tmp').exists())

        # Nested directory with the same name is NOT excluded and MUST succeed for both commands.
        created_note = self.engine.note_create('notes/tmp/derin.md', 'Nebula calibration nested note.')
        self.assertEqual(created_note['status'], 'succeeded')
        created_task = self.engine.task_create('tasks/tmp/gorev.md', 'Nebula calibration nested task.',
                                               {'id': 'synthetic-nested-task', 'status': 'active', 'owner': 'Synthetic Reviewer'})
        self.assertEqual(created_task['status'], 'active')
        self.assertEqual(created_task['source'], 'tasks/tmp/gorev.md')
        self.assertIn('notes/tmp/derin.md', self.sources())
        self.assertIn('tasks/tmp/gorev.md', self.sources())

        # Hand-written index-root.json listing `tasks` still refuses task-create before writing.
        (self.state / 'index-root.json').write_text(
            json.dumps({'schema': 1, 'root_excluded_dirs': ['tasks']}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, r'excluded from the index \(root_excluded_dirs in index-root\.json\)'):
            self.engine.task_create('tasks/yeni-gorev.md', 'Nebula calibration task.',
                                    {'id': 'synthetic-root-task', 'status': 'active', 'owner': 'Synthetic Reviewer'})
        self.assertFalse((self.vault / 'tasks/yeni-gorev.md').exists())

    def test_note_read_edit_and_replay_work_under_root_excluded_directory(self):
        # Pins beyin_v3_notes._index_excluded root branch: without it, note-edit fails index readback.
        self.note('tmp/taslak.md', '# Taslak\nDurum: eski.\n')
        self.note('proje/tmp/derin.md', '# Derin\nDurum: eski.\n')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.engine.sync()

        self.assertTrue(notes_mod._index_excluded(self.engine, 'tmp/taslak.md'))
        self.assertTrue(notes_mod._index_excluded(self.engine, 'TMP/alt/taslak.md'))
        self.assertFalse(notes_mod._index_excluded(self.engine, 'proje/tmp/derin.md'))
        self.assertFalse(notes_mod._index_excluded(self.engine, 'tmp.md'))

        read_res = self.engine.note_read('tmp/taslak.md')
        req = {
            'source': 'tmp/taslak.md',
            'expected_sha256': read_res['sha256'],
            'edits': [{'old': 'eski', 'new': 'guncel'}],
            'idempotency_key': 'root-excluded-edit-1',
        }
        edit_res = self.engine.note_edit(req)
        self.assertEqual(edit_res['status'], 'written')
        self.assertIn('guncel', (self.vault / 'tmp/taslak.md').read_text(encoding='utf-8'))
        self.assertNotIn('tmp/taslak.md', self.sources())

        # Replaying the same idempotency key hits _index_excluded in the idempotency branch too.
        replay_res = self.engine.note_edit(req)
        self.assertTrue(replay_res.get('idempotent'))
        self.assertEqual(replay_res['sha256'], edit_res['sha256'])

        # Editing the nested proje/tmp/derin.md still performs normal index readback.
        nested_read = self.engine.note_read('proje/tmp/derin.md')
        nested_edit = self.engine.note_edit({
            'source': 'proje/tmp/derin.md',
            'expected_sha256': nested_read['sha256'],
            'edits': [{'old': 'eski', 'new': 'guncel'}],
        })
        self.assertEqual(nested_edit['status'], 'written')
        self.assertIn('proje/tmp/derin.md', self.sources())


class ResilienceAndFallbackTest(unittest.TestCase):
    """Invalid root config never drops excluded_dirs, and the last applied root names preserve root scope."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-resilience-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        for relative in ('Wallet/hesap.md', 'tmp/kopya.md', 'proje/tmp/derin.md', 'notlar/gercek.md'):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('Nebula ' + relative + '\n').encode('utf-8'))

    def sources(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

    def test_invalid_index_root_json_never_drops_wallet_from_index_json(self):
        index_settings.save(self.state, self.vault, add=('Wallet',))
        cases = (
            b'{not json',
            b'[]',
            json.dumps({'schema': 1, 'root_excluded_dirs': 'tmp'}).encode('utf-8'),
            json.dumps({'schema': 1, 'root_excluded_dirs': ['tmp', 'a/b']}).encode('utf-8'),
            json.dumps({'schema': 2, 'root_excluded_dirs': ['tmp']}).encode('utf-8'),
        )
        for payload in cases:
            with self.subTest(payload=payload):
                (self.state / 'index-root.json').write_bytes(payload)
                result = self.engine.sync()
                self.assertEqual(result['status'], 'succeeded')
                self.assertNotIn('Wallet/hesap.md', self.sources(), 'Wallet must stay excluded')
                report = result['index_exclusions']
                self.assertEqual(report['excluded_dirs'], ['Wallet'])
                self.assertIn('root_error', report)
                self.assertIn('error', report)

    def test_index_json_containing_invalid_root_excluded_dirs_key_still_preserves_wallet(self):
        # Exact regression from review point #2: unknown key in index.json reports error but keeps Wallet.
        (self.state / 'index.json').write_text(
            json.dumps({'excluded_dirs': ['Wallet'], 'root_excluded_dirs': 'tmp'}),
            encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('Wallet/hesap.md', self.sources())
        self.assertEqual(result['index_exclusions']['excluded_dirs'], ['Wallet'])
        self.assertIn('index settings accept only excluded_dirs', result['index_exclusions']['error'])

    def test_invalid_index_json_never_drops_root_excluded_dirs(self):
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        (self.state / 'index.json').write_bytes(b'{not json')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('tmp/kopya.md', self.sources())
        self.assertIn('proje/tmp/derin.md', self.sources())
        self.assertEqual(result['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertEqual(result['index_exclusions']['error'], 'not valid JSON')

    def test_last_applied_root_fallback_when_index_root_json_is_damaged_after_sync(self):
        index_settings.save(self.state, self.vault, root_add=('tmp', 'Wallet'))
        first = self.engine.sync()
        self.assertEqual(first['status'], 'succeeded')
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin.md'])
        self.assertEqual(index_settings._last_applied_rows(self.state)[1], frozenset({'tmp', 'wallet'}))

        for damaged in (
            b'{not json',
            b'[]',
            json.dumps({'root_excluded_dirs': 'tmp'}).encode('utf-8'),
            json.dumps({'root_excluded_dirs': ['tmp/']}).encode('utf-8'),
            json.dumps({'other_key': ['tmp']}).encode('utf-8'),
        ):
            with self.subTest(damaged=damaged):
                (self.state / 'index-root.json').write_bytes(damaged)
                result = self.engine.sync()
                self.assertEqual(result['status'], 'succeeded')
                self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin.md'])
                report = result['index_exclusions']
                self.assertIn('root_error', report)
                self.assertIn('error', report)
                self.assertEqual(report['root_kept'], ['tmp', 'wallet'])
                self.assertEqual(index_settings.root_keys(report), frozenset({'tmp', 'wallet'}))

                doc = index_settings.doctor(self.state, self.vault, self.sources())
                self.assertEqual(doc['status'], 'invalid')
                self.assertEqual(doc['root_kept'], ['tmp', 'wallet'])
                self.assertNotIn('sensitive_review', doc, 'Wallet in root_kept must stay omitted from sensitive_review')

        # Partially valid file keeps readable entry AND falls back to the last applied root names for dropped entry.
        (self.state / 'index-root.json').write_text(
            json.dumps({'schema': 1, 'root_excluded_dirs': ['tmp', 'bad/entry']}), encoding='utf-8')
        partial = self.engine.sync()
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin.md'])
        self.assertEqual(partial['index_exclusions']['root_excluded_dirs'], ['tmp'])
        self.assertEqual(partial['index_exclusions']['root_kept'], ['wallet'])

    def test_a_name_moved_after_the_last_sync_survives_a_damaged_file(self):
        # In both directions and with either file damaged, the top-level folder the last sync kept
        # out stays out; the list the user can still read decides about the nested one.
        nested = self.vault / 'proje/Wallet/derin.md'
        nested.parent.mkdir(parents=True)
        nested.write_text('Nebula derin.\n', encoding='utf-8')
        to_root = (dict(add=('Wallet',)), dict(root_add=('Wallet',), remove=('Wallet',)))
        to_depth = (dict(root_add=('Wallet',)), dict(add=('Wallet',), root_remove=('Wallet',)))
        for start, change in (to_root, to_depth):
            for damaged in ('index.json', 'index-root.json'):
                with self.subTest(change=change, damaged=damaged):
                    for name in ('index.json', 'index-root.json'):
                        (self.state / name).unlink(missing_ok=True)
                    index_settings.save(self.state, self.vault, **start)
                    self.engine.sync()
                    index_settings.save(self.state, self.vault, **change)
                    (self.state / damaged).write_bytes(b'{not json')
                    report = index_settings.doctor(self.state, self.vault, ['Wallet/hesap.md'])
                    self.assertNotIn('sensitive_review', report)
                    self.assertNotIn('Wallet/hesap.md', self.synced())
                    # Indexed only when nothing readable or applied names Wallet at every depth.
                    self.assertEqual('proje/Wallet/derin.md' in self.sources(),
                                     (change, damaged) in ((to_root[1], 'index-root.json'), (to_depth[1], 'index.json')))
        # Neither file damaged: a name taken off both lists comes back, whatever the last sync kept out.
        for name in ('index.json', 'index-root.json'):
            (self.state / name).unlink(missing_ok=True)
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertIn('Wallet/hesap.md', self.synced())
        self.assertIn('proje/Wallet/derin.md', self.sources())

    def synced(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        return self.sources()

    def test_a_failed_write_never_leaves_a_moved_name_on_neither_list(self):
        moves = (  # (starting lists, change)
            (dict(add=('Wallet',)), dict(root_add=('Wallet',), remove=('Wallet',))),
            (dict(root_add=('Wallet',)), dict(add=('Wallet',), root_remove=('Wallet',))),
            (dict(add=('Wallet',), root_add=('tmp',)),
             dict(add=('tmp',), remove=('Wallet',), root_add=('Wallet',), root_remove=('tmp',))),
        )
        replace = os.replace
        for start, change in moves:
            wanted = {name for names in start.values() for name in names}
            for failing in (1, 2, 3):
                with self.subTest(change=change, failing=failing):
                    for name in ('index.json', 'index-root.json'):
                        (self.state / name).unlink(missing_ok=True)
                    index_settings.save(self.state, self.vault, **start)
                    calls = []

                    def rename(source, target):
                        calls.append(target)
                        if len(calls) == failing:
                            raise OSError('synthetic full disk')
                        replace(source, target)

                    with patch.object(index_settings.os, 'replace', rename):
                        try:
                            index_settings.save(self.state, self.vault, **change)
                        except OSError:
                            pass
                    listed = {*index_settings.read(self.state, self.vault)[0],
                              *index_settings.read_root(self.state, self.vault)[0]}
                    self.assertEqual(listed, wanted)
            # Without a failure each name ends on its new list only.
            index_settings.save(self.state, self.vault, **start)
            index_settings.save(self.state, self.vault, **change)
            self.assertEqual(index_settings.read(self.state, self.vault)[0], list(change.get('add', ())))
            self.assertEqual(index_settings.read_root(self.state, self.vault)[0], list(change.get('root_add', ())))

    def test_damaged_file_blocks_only_its_own_edits_not_the_other_file(self):
        (self.state / 'index-root.json').write_bytes(b'{not json')
        with self.assertRaisesRegex(ValueError, 'fix or remove it first'):
            index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(index_settings.save(self.state, self.vault, add=('Wallet',)), ['Wallet'])

        (self.state / 'index-root.json').unlink()
        (self.state / 'index.json').write_bytes(b'{not json')
        with self.assertRaisesRegex(ValueError, 'fix or remove it first'):
            index_settings.save(self.state, self.vault, add=('target',))
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(index_settings.read_root(self.state, self.vault)[0], ['tmp'])


class DoctorRootExclusionTest(unittest.TestCase):
    """Pins doctor status=='active', active_sources root filtering, and sensitive_review."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-doctor-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.state.mkdir()

    def test_doctor_status_is_active_when_only_root_excluded_dirs_is_non_empty(self):
        self.assertEqual(index_settings.doctor(self.state, self.vault)['status'], 'none')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertFalse((self.state / 'index.json').exists())

        report = index_settings.doctor(self.state, self.vault)
        self.assertEqual(report['status'], 'active')
        self.assertEqual(report['excluded_dirs'], [])
        self.assertEqual(report['root_excluded_dirs'], ['tmp'])
        self.assertEqual(report['root_file'], 'index-root.json')

        index_settings.save(self.state, self.vault, root_remove=('tmp',))
        cleared = index_settings.doctor(self.state, self.vault)
        self.assertEqual(cleared['status'], 'none')
        self.assertNotIn('root_excluded_dirs', cleared)

    def test_doctor_active_sources_filters_root_excluded_paths_only_at_root(self):
        sources = [
            'vendor/README.md',
            'vendor/code.md',
            'proje/vendor/README.md',
            'proje/vendor/lib.md',
            'archive/eski.md',
            'proje/archive/alt.md',
            'notlar/aktif.md',
        ]
        records = [{'source': s, 'kind': 'note', 'visibility': 'internal', 'status': 'active'} for s in sources]

        before = index_settings.doctor(self.state, self.vault, sources=sources, records=records)
        self.assertEqual([d['dir'] for d in before['vendored_hint']['dirs']], ['proje/vendor', 'vendor'])
        self.assertEqual([d['dir'] for d in before['archive_hint']['dirs']], ['archive', 'proje/archive'])

        index_settings.save(self.state, self.vault, root_add=('vendor', 'archive'))
        after = index_settings.doctor(self.state, self.vault, sources=sources, records=records)
        self.assertEqual(after['vendored_hint']['dirs'], [{'dir': 'proje/vendor', 'notes': 2}])
        self.assertEqual(after['archive_hint']['dirs'], [{'dir': 'proje/archive', 'notes': 1}])

        # When only root-level vendored/archive sources exist, both hints disappear completely.
        root_only_sources = ['vendor/README.md', 'vendor/code.md', 'archive/eski.md']
        root_only_records = [{'source': s, 'kind': 'note', 'visibility': 'internal', 'status': 'active'}
                             for s in root_only_sources]
        clean = index_settings.doctor(self.state, self.vault, sources=root_only_sources, records=root_only_records)
        self.assertNotIn('vendored_hint', clean)
        self.assertNotIn('archive_hint', clean)

    def test_doctor_hints_leave_out_what_a_damaged_file_still_keeps_out(self):
        (self.vault / 'Wallet').mkdir()
        (self.vault / 'vendor').mkdir()
        sources = ['Wallet/icerik.md', 'vendor/README.md', 'vendor/kod.md']
        for name in sources:
            (self.vault / name).write_text('Not.\n', encoding='utf-8')
        for option, filename in (('add', 'index.json'), ('root_add', 'index-root.json')):
            with self.subTest(file=filename):
                index_settings.save(self.state, self.vault, **{option: ('Wallet', 'vendor')})
                engine = SyncEngine(self.vault, self.state)
                engine.sync()
                getattr(engine.store, 'close', lambda: None)()
                (self.state / filename).write_bytes(b'{not json')
                report = index_settings.doctor(self.state, self.vault, sources=sources)
                self.assertEqual(report['status'], 'invalid')
                self.assertNotIn('vendored_hint', report)
                self.assertNotIn('sensitive_review', report)
                (self.state / filename).unlink()

    def test_doctor_sensitive_review_omits_root_excluded_folders(self):
        for folder in ('Wallet', 'Personal-Finance', 'Projects'):
            (self.vault / folder).mkdir()
            (self.vault / folder / 'icerik.md').write_text('Not.\n', encoding='utf-8')
        sources = ['Wallet/icerik.md', 'Personal-Finance/icerik.md', 'Projects/icerik.md']

        before = index_settings.doctor(self.state, self.vault, sources=sources)
        self.assertEqual([d['dir'] for d in before['sensitive_review']['dirs']], ['Personal-Finance', 'Wallet'])

        index_settings.save(self.state, self.vault, root_add=('Wallet',))
        after = index_settings.doctor(self.state, self.vault, sources=sources)
        self.assertEqual(after['sensitive_review'], {'dirs': [{'dir': 'Personal-Finance', 'notes': 1}]})


class WarmSyncRootExclusionTest(unittest.TestCase):
    """Verifies _fast_unchanged_scan parity and bail-out on root exclusion transitions."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-warm-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()

    def write_note(self, relative, ident):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sync_mod.render({'id': ident, 'kind': 'note', 'revision': 1}, 'Body.\n'), encoding='utf-8')

    def test_fast_walk_matches_full_scan_and_bails_when_root_config_changes(self):
        self.write_note('notlar/gercek.md', 'real')
        self.write_note('tmp/kopya.md', 'copy')
        self.write_note('proje/tmp/derin.md', 'nested')
        (self.vault / 'bos').mkdir()
        (self.vault / 'bos/arac.py').write_text('print(1)\n', encoding='utf-8')

        index_settings.save(self.state, self.vault, root_add=('tmp',))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(engine.store, 'close', lambda: None)())
        engine.sync()
        with patch.object(sync_mod.time, 'time_ns', return_value=sync_mod.time.time_ns() + 5_000_000_000):
            engine.sync()

        fast_engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(fast_engine.store, 'close', lambda: None)())
        with patch.object(fast_engine, '_settled_id', wraps=fast_engine._settled_id) as checked:
            fast = fast_engine.sync()
            checked.assert_not_called()

        full_engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(full_engine.store, 'close', lambda: None)())
        with patch.object(full_engine, '_fast_unchanged_scan', return_value=None):
            full = full_engine.sync()

        self.assertEqual(fast['index_exclusions'], full['index_exclusions'])
        self.assertEqual(fast['index_exclusions']['pruned_dirs'], ['tmp'])
        self.assertEqual(fast_engine.source_ids, {'notlar/gercek.md': 'real', 'proje/tmp/derin.md': 'nested'})
        self.assertEqual(fast_engine.source_ids, full_engine.source_ids)

        # Adding a non-Markdown root folder (`bos`) leaves cache.sources count identical,
        # yet _fast_unchanged_scan MUST bail out because stored index_root_excluded_dirs changed.
        index_settings.save(self.state, self.vault, root_add=('bos',))
        transition_engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(transition_engine.store, 'close', lambda: None)())
        with patch.object(transition_engine, '_settled_id', wraps=transition_engine._settled_id) as checked:
            transition = transition_engine.sync()
            self.assertIn('notlar/gercek.md', [call.args[1] for call in checked.call_args_list])
        self.assertEqual(transition['index_exclusions']['pruned_dirs'], ['bos', 'tmp'])
        self.assertEqual(index_settings._last_applied_rows(self.state)[1], frozenset({'bos', 'tmp'}))

        # A change to the depth list alone is noticed the same way.
        index_settings.save(self.state, self.vault, add=('bos',), root_remove=('bos',))
        engine.sync()
        index_settings.save(self.state, self.vault, remove=('bos',))
        with patch.object(engine, '_settled_id', wraps=engine._settled_id) as checked:
            engine.sync()
            self.assertIn('notlar/gercek.md', [call.args[1] for call in checked.call_args_list])
        self.assertEqual(index_settings._last_applied_rows(self.state)[0], frozenset())

    def test_an_abandoned_fast_walk_does_not_count_the_root_folder_twice(self):
        self.write_note('a-notlar/gercek.md', 'real')
        self.write_note('tmp/kopya.md', 'copy')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(engine.store, 'close', lambda: None)())
        engine.sync()
        with patch.object(sync_mod.time, 'time_ns', return_value=sync_mod.time.time_ns() + 5_000_000_000):
            engine.sync()
        # The root level is pruned before the changed note below it sends the walk back to a full scan.
        self.write_note('a-notlar/yeni.md', 'new')
        report = engine.sync()['index_exclusions']
        self.assertEqual((report['pruned'], report['pruned_dirs']), (1, ['tmp']))


RECEIPT_READER = '''import json, sqlite3, sys
from pathlib import Path
vault, state = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(vault / '.claude/scripts'))
from beyin_v3_projections import latest_receipts, recent_receipts
db = sqlite3.connect((state / 'memory.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)
try:
    latest = next((event['summary'] for _, event in latest_receipts(db, vault)), None)
    recap = {item['source']: [item['summary'], item['refs'], item.get('refs_withheld')]
             for item in recent_receipts(db, vault=vault)['items']}
finally:
    db.close()
print(json.dumps({'latest': latest, 'recap': recap}))
'''


class RootExcludedReceiptProjectionTest(unittest.TestCase):
    """Review #1: receipt readers, SessionStart, daily views, and outcomes.md withhold root-excluded refs."""

    GENERAL = 'Kuvars genel karar kaydi.'
    ROOT_OPEN = 'Kuvars kok acik not kaydi.'
    ROOT_PRIVATE = 'Kuvars kok gizli not kaydi.'
    ROOT_SCRIPT = 'Kuvars kok betik kaydi.'
    NESTED_TMP = 'Kuvars derin tmp not kaydi.'

    EVENTS = {
        'syn-general': GENERAL,
        'syn-root-open': ROOT_OPEN,
        'syn-root-private': ROOT_PRIVATE,
        'syn-root-script': ROOT_SCRIPT,
        'syn-nested-tmp': NESTED_TMP,
    }

    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory(prefix='beyin-root-receipts-')
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, home = root / 'vault', root / 'state', root / 'home'
        cls.vault.mkdir()
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        files = {
            'notlar/genel.md': 'Genel not.\n',
            'tmp/note.md': 'Kok acik not.\n',
            'tmp/gizli.md': '---\nvisibility: private\n---\nKok gizli not.\n',
            'tmp/arac.py': 'print(1)\n',
            'proje/tmp/derin.md': 'Derin tmp not.\n',
        }
        for relative, text in files.items():
            path = cls.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode('utf-8'))
        installed = install(cls.vault, cls.state, cls.env)
        assert installed.returncode == 0, installed.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def beyin(self, *arguments):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments, '--json'],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def rows(self, query):
        db = sqlite3.connect(str(self.state / 'memory.sqlite3'))
        try:
            return [row[0] for row in db.execute(query)]
        finally:
            db.close()

    def by_summary(self, rows):
        named = {'receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md': summary
                 for ident, summary in self.EVENTS.items()}
        keyed = {}
        for source, (summary, refs, withheld) in rows.items():
            written = named[source]
            self.assertEqual(summary, WITHHELD_SUMMARY if withheld and withheld['private'] else written)
            keyed[written] = (refs, withheld)
        return keyed

    def recap(self):
        return self.by_summary({item['source']: (item['summary'], item['refs'], item.get('refs_withheld'))
                                for item in self.beyin('recap')['items']})

    def unsynced(self):
        done = subprocess.run([sys.executable, '-c', RECEIPT_READER, str(self.vault), str(self.state)],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def session_start(self):
        done = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'),
                               '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude'],
                              cwd=self.vault, env=self.env,
                              input=json.dumps({'hook_event_name': 'SessionStart', 'session_id': 'syn-root-refs',
                                                'prompt': 'Kuvars kayitlari'}).encode('utf-8'),
                              capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def daily_views_text(self):
        texts = []
        for path in sorted((self.vault / 'daily').rglob('*.md')):
            texts.append(path.read_text(encoding='utf-8'))
        return '\n'.join(texts)

    def test_root_excluded_refs_stay_withheld_across_all_receipt_readers_and_views(self):
        self.beyin('sync')
        # Submit general & nested first, then root-tmp receipts last so a leak would surface as latest.
        submissions = (
            ('syn-general', self.GENERAL, ['notlar/genel.md']),
            ('syn-nested-tmp', self.NESTED_TMP, ['proje/tmp/derin.md']),
            ('syn-root-script', self.ROOT_SCRIPT, ['tmp/arac.py']),
            ('syn-root-private', self.ROOT_PRIVATE, ['tmp/gizli.md', 'notlar/genel.md']),
            ('syn-root-open', self.ROOT_OPEN, ['tmp/note.md']),
        )
        for event_id, summary, refs in submissions:
            self.beyin('receipt', '--event-id', event_id, '--summary', summary,
                       *[part for ref in refs for part in ('--ref', ref)])
        self.beyin('sync')
        withheld = {'private': 1, 'missing': 0}

        # Before exclusion: tmp/note.md and proje/tmp/derin.md are shown; tmp/gizli.md is withheld.
        recap = self.recap()
        self.assertEqual(recap[self.ROOT_OPEN], (['tmp/note.md'], None))
        self.assertEqual(recap[self.ROOT_SCRIPT], (['tmp/arac.py'], None))
        self.assertEqual(recap[self.ROOT_PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(recap[self.NESTED_TMP], (['proje/tmp/derin.md'], None))
        self.assertEqual(self.unsynced()['latest'], self.ROOT_OPEN)

        # Exclude top-level `tmp` and sync: every tmp/* ref must be withheld, proje/tmp/* stays visible.
        self.beyin('preferences', '--index-exclude-root-dir', 'TMP')
        synced = self.beyin('sync')
        self.assertEqual(synced['index_exclusions']['pruned_dirs'], ['tmp'])
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_root_excluded_dirs'"), ['["tmp"]'])
        self.assertEqual(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'tmp/%'"), [])
        self.assertEqual(self.rows("SELECT source FROM markdown_sources WHERE source = 'proje/tmp/derin.md'"),
                         ['proje/tmp/derin.md'])

        recap = self.recap()
        self.assertEqual(recap[self.ROOT_OPEN], ([], withheld))
        self.assertEqual(recap[self.ROOT_SCRIPT], ([], withheld))
        self.assertEqual(recap[self.ROOT_PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(recap[self.NESTED_TMP], (['proje/tmp/derin.md'], None))
        self.assertEqual(recap[self.GENERAL], (['notlar/genel.md'], None))

        # SessionStart opening skips root-excluded receipts and lands on the nested tmp receipt.
        self.assertEqual(self.unsynced()['latest'], self.NESTED_TMP)
        opening = self.session_start()
        self.assertIn(self.NESTED_TMP, opening)
        for hidden_text in (self.ROOT_OPEN, self.ROOT_PRIVATE, self.ROOT_SCRIPT, 'tmp/note.md', 'tmp/gizli.md', 'tmp/arac.py'):
            self.assertNotIn(hidden_text, opening)

        # Generated knowledge/v3/outcomes.md and daily view withhold tmp/* and keep proje/tmp/derin.md.
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        daily = self.daily_views_text()
        self.assertTrue(daily, 'daily receipt view must be generated')
        for view_name, view_text in (('knowledge/v3/outcomes.md', outcomes), ('daily', daily)):
            with self.subTest(view=view_name):
                self.assertIn(self.NESTED_TMP, view_text)
                self.assertIn(self.GENERAL, view_text)
                for hidden_text in (self.ROOT_OPEN, self.ROOT_PRIVATE, self.ROOT_SCRIPT, 'tmp/note.md', 'tmp/gizli.md'):
                    self.assertNotIn(hidden_text, view_text)

        # Include tmp back WITHOUT syncing yet: records are still absent, so committed metadata row
        # must keep withholding tmp/* until the next sync commits their records back.
        self.beyin('preferences', '--index-include-root-dir', 'tmp')
        self.assertEqual(json.loads((self.state / 'index-root.json').read_text(encoding='utf-8'))['root_excluded_dirs'], [])
        self.assertEqual(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'tmp/%'"), [])
        unsynced = self.unsynced()
        unsynced_recap = self.by_summary(unsynced['recap'])
        self.assertEqual(unsynced_recap[self.ROOT_OPEN], ([], withheld))
        self.assertEqual(unsynced_recap[self.ROOT_PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(unsynced_recap[self.ROOT_SCRIPT], ([], withheld))
        self.assertEqual(unsynced['latest'], self.NESTED_TMP)

        # Sync again: tmp records return, metadata row clears, open tmp refs show, private stays private.
        self.beyin('sync')
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_root_excluded_dirs'"), [])
        recap = self.recap()
        self.assertEqual(recap[self.ROOT_OPEN], (['tmp/note.md'], None))
        self.assertEqual(recap[self.ROOT_SCRIPT], (['tmp/arac.py'], None))
        self.assertEqual(recap[self.ROOT_PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(self.unsynced()['latest'], self.ROOT_OPEN)

        # Built-in walk skip names in root_excluded_dirs store no row and never hide receipts.
        self.beyin('preferences', '--index-exclude-root-dir', 'receipts', '--index-exclude-root-dir', '.claude')
        self.beyin('sync')
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_root_excluded_dirs'"), [])
        self.assertEqual(self.unsynced()['latest'], self.ROOT_OPEN)


class RollbackCompatibilityTest(unittest.TestCase):
    """Review #4: update 3.0.0 -> 3.0.1, set root exclusion, rollback to 3.0.0 cleanly."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-rollback-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        for relative in ('tmp/kopya.md', 'notlar/gercek.md', 'Wallet/hesap.md'):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('Nebula ' + relative + '\n').encode('utf-8'))
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(self.version(), '3.0.0')
        self.package = self.base / 'candidate-3.0.1.zip'
        self.package.write_bytes(changed_runtime_release())

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def beyin(self, *arguments):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments, '--json'],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        text = (done.stdout if done.returncode == 0 else done.stderr).decode('utf-8', errors='replace')
        return done.returncode, json.loads(text)

    def test_update_root_exclude_and_rollback_leaves_index_json_valid_on_3_0_0(self):
        # Update 3.0.0 -> 3.0.1 candidate package.
        code, updated = self.beyin('update', '--package', str(self.package))
        self.assertEqual((code, updated['status'], self.version()), (0, 'updated', '3.0.1'))

        # Set root exclusion on 3.0.1: must write index-root.json and never touch index.json.
        code, saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual((code, saved['status']), (0, 'saved'))
        self.assertTrue((self.state / 'index-root.json').is_file())
        self.assertFalse((self.state / 'index.json').exists())
        code, synced = self.beyin('sync')
        self.assertEqual((code, synced['status']), (0, 'succeeded'))
        self.assertEqual(synced['index_exclusions']['pruned_dirs'], ['tmp'])

        # Rollback to 3.0.0.
        code, rolled = self.beyin('rollback')
        self.assertEqual((code, rolled['status'], self.version()), (0, 'rolled_back', '3.0.0'))

        # On 3.0.0: doctor must NOT report index_exclusions invalid; preferences --index-exclude-dir foo succeeds.
        code, doc = self.beyin('doctor')
        self.assertEqual(code, 0, doc)
        self.assertNotEqual(doc['index_exclusions']['status'], 'invalid')
        self.assertNotIn('error', doc['index_exclusions'])

        code, pref = self.beyin('preferences', '--index-exclude-dir', 'foo')
        self.assertEqual((code, pref['status']), (0, 'saved'))
        document = json.loads((self.state / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(document, {'schema': 1, 'excluded_dirs': ['foo']})
        # Strict 3.0.0 index.json schema check: zero unknown keys.
        self.assertEqual(index_settings._parse(document, self.vault), (['foo'], []))

    def test_update_and_rollback_preserves_existing_index_json_bytes_unchanged(self):
        # Start on 3.0.0 with an existing index.json.
        code, initial = self.beyin('preferences', '--index-exclude-dir', 'Wallet')
        self.assertEqual((code, initial['status']), (0, 'saved'))
        original_bytes = (self.state / 'index.json').read_bytes()

        code, updated = self.beyin('update', '--package', str(self.package))
        self.assertEqual((code, updated['status'], self.version()), (0, 'updated', '3.0.1'))

        code, saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual((code, saved['status']), (0, 'saved'))
        self.assertEqual((self.state / 'index.json').read_bytes(), original_bytes,
                         'root exclusion must leave index.json byte-for-byte untouched')

        code, rolled = self.beyin('rollback')
        self.assertEqual((code, rolled['status'], self.version()), (0, 'rolled_back', '3.0.0'))
        self.assertEqual((self.state / 'index.json').read_bytes(), original_bytes)

        code, doc = self.beyin('doctor')
        self.assertEqual(code, 0, doc)
        self.assertNotEqual(doc['index_exclusions']['status'], 'invalid')
        self.assertNotIn('error', doc['index_exclusions'])

        code, pref = self.beyin('preferences', '--index-exclude-dir', 'foo')
        self.assertEqual((code, pref['status']), (0, 'saved'))
        document = json.loads((self.state / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(document, {'schema': 1, 'excluded_dirs': ['Wallet', 'foo']})
        self.assertEqual(index_settings._parse(document, self.vault), (['Wallet', 'foo'], []))


class InstalledCliAndCallersTest(unittest.TestCase):
    """CLI human/JSON surfaces and auxiliary module callers respect root exclusions."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory(prefix='beyin-root-cli-')
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, home = root / 'vault', root / 'state', root / 'home'
        cls.vault.mkdir()
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for relative, body in (
            ('tmp/gorev-kopyasi.md', 'Nebula ' + ('kelime ' * 600) + '\n'),
            ('notlar/gercek.md', 'Nebula gercek not.\n'),
            ('proje/tmp/derin-not.md', 'Nebula ' + ('kelime ' * 600) + '\n'),
        ):
            path = cls.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body.encode('utf-8'))
        installed = install(cls.vault, cls.state, cls.env)
        assert installed.returncode == 0, installed.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def beyin(self, *arguments, human=False):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments,
                               '--human' if human else '--json'],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        text = (done.stdout if done.returncode == 0 else done.stderr).decode('utf-8', errors='replace')
        return done.returncode, text if human else json.loads(text)

    def test_cli_preferences_sync_doctor_human_and_damaged_root_reporting(self):
        code, saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual((code, saved['status'], saved['index_exclusions']),
                         (0, 'saved', {'excluded_dirs': [], 'root_excluded_dirs': ['tmp']}))
        self.assertIn('İndeks dışı kök klasör adları (yalnız vault kökünde): tmp.',
                      self.beyin('preferences', human=True)[1])

        code, synced = self.beyin('sync')
        self.assertEqual((code, synced['status']), (0, 'succeeded'))
        self.assertEqual(synced['index_exclusions']['pruned_dirs'], ['tmp'])
        self.assertIn('İndeks dışı kök klasör adları (yalnız vault kökünde): tmp (bu taramada 1 klasör atlandı).',
                      self.beyin('sync', human=True)[1])

        code, doc = self.beyin('doctor')
        self.assertEqual((code, doc['index_exclusions']['status']), (0, 'active'))
        self.assertIn('İndeks dışı kök klasör adları (yalnız vault kökünde): tmp.',
                      self.beyin('doctor', human=True)[1])

        # Auxiliary callers respect root-only exclusion without dropping nested proje/tmp/.
        audit_sources = {row['path'] for row in audit_mod.scan_audit_candidates(self.vault, self.state)}
        self.assertNotIn('tmp/gorev-kopyasi.md', audit_sources)
        self.assertIn('proje/tmp/derin-not.md', audit_sources)

        cap = hygiene_mod.cap_scan(self.vault, cap=100, state=self.state)
        cap_paths = {row['file'] for row in cap['over']}
        self.assertNotIn('tmp/gorev-kopyasi.md', cap_paths)
        self.assertIn('proje/tmp/derin-not.md', cap_paths)

        allowed = recap_mod.source_filter(self.vault, self.state)
        self.assertFalse(allowed('tmp/gorev-kopyasi.md'))
        self.assertTrue(allowed('proje/tmp/derin-not.md'))

        # Damaged index-root.json shows index-root.json message and root_kept in doctor & preferences.
        (self.state / 'index-root.json').write_bytes(b'{not json')
        code, doc_bad = self.beyin('doctor')
        self.assertEqual((code, doc_bad['index_exclusions']['status'], doc_bad['index_exclusions']['root_kept']),
                         (0, 'invalid', ['tmp']))
        human_doc = self.beyin('doctor', human=True)[1]
        self.assertIn('index-root.json geçersiz (not valid JSON)', human_doc)
        self.assertIn('(tmp)', human_doc)

        code, pref_bad = self.beyin('preferences')
        self.assertEqual((code, pref_bad['index_exclusions']['root_kept']), (0, ['tmp']))
        self.assertIn('index-root.json geçersiz', self.beyin('preferences', human=True)[1])

        # Restore cleanly and include tmp back.
        (self.state / 'index-root.json').unlink()
        code, saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual(code, 0, saved)
        code, removed = self.beyin('preferences', '--index-include-root-dir', 'tmp')
        self.assertEqual((code, removed['index_exclusions']), (0, {'excluded_dirs': []}))


    def test_saving_one_list_still_reports_the_other_damaged_file(self):
        self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.beyin('sync')
        (self.state / 'index-root.json').write_bytes(b'{not json')
        code, saved = self.beyin('preferences', '--index-exclude-dir', 'foo')
        self.assertEqual((code, saved['index_exclusions']),
                         (0, {'excluded_dirs': ['foo'], 'root_error': 'not valid JSON', 'root_kept': ['tmp'],
                              'error': 'index-root.json: not valid JSON'}))
        (self.state / 'index-root.json').unlink()
        self.beyin('preferences', '--index-include-dir', 'foo')

    def test_human_lines_name_each_file_and_count_skipped_folders_once(self):
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location('beyin_entry_root_probe', ROOT / 'scripts/beyin_entry.py')
        entry = module_from_spec(spec)
        spec.loader.exec_module(entry)
        lines = entry.index_exclusion_lines(
            {'excluded_dirs': ['target'], 'root_excluded_dirs': ['tmp'], 'pruned': 3}, pruned=True)
        self.assertEqual(len(lines), 2)
        self.assertEqual(''.join(lines).count('3 klasör atlandı'), 1)
        root_only = entry.index_exclusion_lines(
            {'excluded_dirs': [], 'root_error': 'not valid JSON', 'error': 'index-root.json: not valid JSON'})
        self.assertEqual([line.split(' geçersiz')[0] for line in root_only], ['index-root.json'])
        both = entry.index_exclusion_lines(
            {'excluded_dirs': [], 'root_error': 'not valid JSON', 'error': 'not valid JSON', 'root_kept': ['tmp']})
        self.assertEqual([line.split(' geçersiz')[0] for line in both], ['index.json', 'index-root.json'])
        self.assertEqual(['tmp' in line for line in both], [False, True])
        # A root folder kept because index.json is the damaged file is named on that file's line.
        moved = entry.index_exclusion_lines(
            {'excluded_dirs': [], 'error': 'not valid JSON', 'kept': ['target'], 'root_kept': ['tmp']})
        self.assertEqual(len(moved), 1)
        self.assertIn('(target, tmp)', moved[0])


class RootExclusionReadersTest(unittest.TestCase):
    """Every scanner that honours excluded_dirs also honours the root list, and only at the root."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-readers-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def note(self, relative, text='Nebula.\n'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def exclude(self, *names):
        index_settings.save(self.state, self.vault, root_add=names)

    def test_triage_task_and_knowledge_scans(self):
        task = '---\nkind: task\nstatus: active\n---\n# Gorev\n'
        for relative in ('Görevler/a.md', 'Projeler Task/Görevler/b.md'):
            self.note(relative, task)
        for relative in ('Bilgiler/a.md', 'Kararlar/Bilgiler/b.md'):
            self.note(relative, '# Bilgi\n')
        now = 1_800_000_000

        def found():
            tasks = triage_mod.scan_stale_tasks(self.vault, now, state=self.state)
            digest = triage_mod.scan_knowledge_digest(self.vault, now, digest_days=100_000, state=self.state)
            return json.dumps(tasks, ensure_ascii=False), {row['path'] for row in digest['items']}

        tasks, digest = found()
        self.assertIn('Görevler/a.md', tasks)
        self.assertEqual(digest, {'Bilgiler/a.md', 'Kararlar/Bilgiler/b.md'})
        self.exclude('görevler', 'BİLGİLER')
        tasks, digest = found()
        self.assertNotIn('"Görevler/a.md', tasks)
        self.assertIn('Projeler Task/Görevler/b.md', tasks)
        self.assertEqual(digest, {'Kararlar/Bilgiler/b.md'})

    def test_thread_readers(self):
        self.note('Companion/Threads.md', '# Threads\n\n## Active Threads\n### Zirkon plan\n**Status:** Aktif\n'
                                          '**Next:** THREAD_CANARY step 2026-11-01\n')

        def found():
            nexts, _ = recap_mod._collect_thread_nexts(self.vault, self.state)
            return len(nexts), triage_mod.scan_stale_threads(self.vault, 1.8e9, state=self.state)['open_count']

        self.assertEqual(found(), (1, 1))
        # The command refuses the companion folder; a hand-written list still keeps it out.
        (self.state / 'index-root.json').write_text('{"root_excluded_dirs": ["companion"]}', encoding='utf-8')
        self.assertEqual(found(), (0, 0))

    def test_recap_filter_keeps_the_walk_skip_exemption(self):
        # The web view passes the names the index walk skips anyway; listing one changes nothing there.
        self.note('node_modules/a.md')
        self.note('tmp/a.md')
        self.exclude('node_modules', 'tmp')
        allowed = recap_mod.source_filter(self.vault, self.state, index_walk_skips=sync_mod.EXCLUDED_DIRS)
        self.assertTrue(allowed('node_modules/a.md'))
        self.assertFalse(allowed('tmp/a.md'))

    def test_companion_project_readers(self):
        self.note('Projects/nova/Threads.md', '# Threads\n')
        self.note('Projects/nova/Kurallar.md', '# Kurallar\n')

        def found():
            return ([path.name for path in companion_mod._project_companion_dirs(self.vault, self.state)],
                    [row[1] for row in companion_mod._project_rule_candidates(self.vault, self.state)])

        self.assertEqual(found(), (['nova'], ['Projects/nova']))
        self.exclude('nova')  # the project's own name, but not a top-level folder
        self.assertEqual(found(), (['nova'], ['Projects/nova']))
        self.exclude('projects')
        self.assertEqual(found(), ([], []))

    def test_editor_write_facts(self):
        paths = [self.note('tmp/a.md'), self.note('proje/tmp/a.md')]
        facts = lambda: [row['source'] for path in paths for row in hook_mod._editor_writes(
            self.vault, self.state, {'tool_input': {'file_path': str(path)}})]
        self.assertEqual(len(facts()), 2)
        self.exclude('tmp')
        self.assertEqual(facts(), [hashlib.sha256(b'proje/tmp/a.md').hexdigest()[:24]])

    def test_word_cap_for_one_file(self):
        paths = [self.note(name, 'kelime ' * 50) for name in ('tmp/a.md', 'proje/tmp/a.md')]
        over = lambda: [bool(hygiene_mod.file_over_cap(self.vault, path, cap=10, state=self.state)) for path in paths]
        self.assertEqual(over(), [True, True])
        self.exclude('tmp')
        self.assertEqual(over(), [False, True])

    def test_lint_orphans(self):
        self.note('tmp/a.md', '# A\n')
        self.note('proje/tmp/b.md', '# B\n')
        orphans = lambda: lint_mod.lint_vault(self.vault, state=self.state)['orphans']
        self.assertEqual(orphans(), ['proje/tmp/b.md', 'tmp/a.md'])
        self.exclude('tmp')
        self.assertEqual(orphans(), ['proje/tmp/b.md'])

    def test_web_inventory_applies_the_list_to_the_vault_not_to_the_client_folder(self):
        import beyin_v3_web_inventory as inventory
        client = self.root / 'client'
        for folder, name in ((client / 'commands', 'istemci.md'), (self.vault / '.claude/commands', 'kasa.md')):
            folder.mkdir(parents=True)
            (folder / name).write_text('# Komut\n', encoding='utf-8')

        def found():
            with patch.object(inventory, 'client_root', return_value=client):
                return {row[3] for row in inventory.markdown_items(self.vault, self.state)}

        self.assertEqual(found(), {'istemci.md', 'kasa.md'})
        self.exclude('.claude', 'commands')
        self.assertEqual(found(), {'istemci.md'})


class RootExcludedReceiptSubmissionTest(unittest.TestCase):
    """What a root exclusion that no sync has applied yet, or no longer applies, means for receipts."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-root-submit-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        for relative in ('tmp/not.md', 'tmp/arac.py', 'proje/tmp/not.md', 'node_modules/arac.js'):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Nebula.\n', encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.engine.sync()

    def latest(self):
        with self.engine.store._connect() as db:
            found = projections.current_receipt(db, self.vault, self.state)
        return found[1]['summary'] if found else None

    def test_opening_checks_the_root_list_before_the_next_sync(self):
        self.engine.receipt('derin', 'Kuvars derin kaydi.', ['proje/tmp/not.md'], 'codex')
        self.engine.receipt('kok', 'Kuvars kok kaydi.', ['tmp/arac.py'], 'codex')
        self.engine.sync()
        self.assertEqual(self.latest(), 'Kuvars kok kaydi.')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.assertEqual(self.latest(), 'Kuvars derin kaydi.')

    def test_a_receipt_submitted_under_the_exclusion_stays_withheld_after_it_ends(self):
        # `node_modules` is skipped by the walk anyway, so listing it withholds nothing.
        index_settings.save(self.state, self.vault, root_add=('tmp', 'node_modules'))
        self.engine.receipt('kok', 'Kuvars kok kaydi.', ['tmp/arac.py'], 'codex')
        self.engine.receipt('derin', 'Kuvars derin kaydi.', ['proje/tmp/not.md'], 'codex')
        self.engine.receipt('paket', 'Kuvars paket kaydi.', ['node_modules/arac.js'], 'codex')
        index_settings.save(self.state, self.vault, root_remove=('tmp', 'node_modules'))
        self.engine.sync()
        with self.engine.store._connect() as db:
            summaries = {row['summary'] for row in projections.recent_receipts(db, vault=self.vault)['items']}
        self.assertEqual(summaries, {WITHHELD_SUMMARY, 'Kuvars derin kaydi.', 'Kuvars paket kaydi.'})

    def test_an_upgrade_binds_old_receipts_under_the_root_list_as_private(self):
        self.engine.receipt('kok', 'Kuvars kok kaydi.', ['tmp/arac.py'], 'codex')
        self.engine.receipt('derin', 'Kuvars derin kaydi.', ['proje/tmp/not.md'], 'codex')
        index_settings.save(self.state, self.vault, root_add=('tmp',))
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')  # as a release before that table left it
            projections.prepare_receipt_privacy(db)
            bound = [row[0] for row in db.execute('SELECT digest FROM receipt_private_refs')]
        self.assertEqual(bound, [hashlib.sha256(b'kok').hexdigest()])


if __name__ == '__main__':
    unittest.main()
