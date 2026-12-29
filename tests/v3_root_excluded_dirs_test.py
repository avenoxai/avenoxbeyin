"""An exclusion at the vault root still permits nested names (#1367)."""
import hashlib
import json
import os
import sqlite3
import sys
import unicodedata
import unittest
from unittest import mock
from contextlib import closing

from v3_product_test import InstalledVault, VaultCase, load_script
from v3_package_helpers import ROOT, changed_runtime_release

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_audit as audit_mod
import beyin_v3_companion as companion_mod
import beyin_v3_hook as hook_mod
import beyin_v3_hygiene as hygiene_mod
import beyin_v3_index as index_settings
import beyin_v3_lint as lint_mod
import beyin_v3_notes as notes_mod
import beyin_v3_projections as projections
import beyin_v3_recap as recap_mod
import beyin_v3_retention as retention
import beyin_v3_sync as sync_mod
import beyin_v3_triage as triage_mod
import beyin_v3_web_inventory as inventory

from beyin_v3_projections import latest_receipts, recent_receipts

BROKEN = b'{not json'
WITHHELD = {'private': 1, 'missing': 0}

entry = load_script(ROOT / 'scripts/beyin_entry.py')
WITHHELD_SUMMARY = projections.WITHHELD_SUMMARY
READ_BACK = 'read back through the index'

class EngineFixture(VaultCase):
    NAME = 'Synthetic Beyin Çalışma'

    def setUp(self):
        super().setUp()
        self.state.mkdir()
        self.engine = self.new_engine()

    def new_engine(self):
        engine = sync_mod.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        return engine

    def note(self, relative, body='Nebula calibration note.\n', **metadata):
        text = ('---\n' + json.dumps(metadata, ensure_ascii=False) + '\n---\n' if metadata else '') + body
        return self.seed(relative, text)

    def config(self, value, name='index.json'):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode('utf-8')
        (self.state / name).write_bytes(data)

    def saved(self, name='index.json'):
        return json.loads((self.state / name).read_text(encoding='utf-8'))

    def save(self, add=(), **changes):
        return index_settings.save(self.state, self.vault, add, **changes)

    def doctor(self, *sources, **options):
        return index_settings.doctor(self.state, self.vault, *sources, **options)

    def sources(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

    def synced(self):
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', 'the user chose these names: reported, not degraded')
        return result.get('index_exclusions')

class RootExclusionTest(EngineFixture):
    ROOT_FILE = 'index-root.json'

    def test_a_root_name_keeps_only_the_top_level_folder_out(self):
        for relative in ('tmp/gorev-kopyasi.md', 'notlar/gercek.md', 'proje/tmp/derin-not.md'):
            self.note(relative)
        self.assertIsNone(self.synced())
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin-not.md', 'tmp/gorev-kopyasi.md'])
        self.save(root_add=('tmp',))
        report = self.synced()
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/tmp/derin-not.md'])
        self.assertEqual((report['root_excluded_dirs'], report['pruned_dirs']), (['tmp'], ['tmp']))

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

    def test_the_two_lists_are_independent_and_stored_in_separate_files(self):
        for relative in ('tmp/kok-kopyasi.md', 'notlar/tmp/derin-kopya.md', 'proje/tmp/derin-not.md'):
            self.note(relative)
        self.save(('notlar',))
        self.assertEqual(self.saved(), {'schema': 1, 'excluded_dirs': ['notlar']})
        self.assertFalse((self.state / self.ROOT_FILE).exists())
        before = (self.state / 'index.json').read_bytes()
        self.save(root_add=('tmp',))
        self.assertEqual(self.saved(self.ROOT_FILE), {'schema': 1, 'root_excluded_dirs': ['tmp']})
        self.synced()
        self.assertEqual(self.sources(), ['proje/tmp/derin-not.md'])
        self.save(root_remove=('TMP',))
        self.assertEqual(self.saved(self.ROOT_FILE), {'schema': 1, 'root_excluded_dirs': []})
        self.assertEqual((self.state / 'index.json').read_bytes(), before)

    def test_unicode_and_turkish_case_match_at_root_only(self):
        nfd = unicodedata.normalize('NFD', 'Çıktı')
        for relative in (nfd + '/a.md', 'Işık/b.md', 'İşler/c.md', 'proje/Işık/derin.md', 'notlar/gercek.md'):
            self.note(relative)
        self.save(root_add=('ÇIKTI', 'ışık', 'işler'))
        self.assertEqual(self.synced()['pruned'], 3)
        self.assertEqual(self.sources(), ['notlar/gercek.md', 'proje/Işık/derin.md'])

    def test_the_root_list_is_capped(self):
        names = [f'd{i}' for i in range(65)]
        self.assertRaisesRegex(ValueError, 'at most 64', self.save, root_add=names)
        self.assertFalse((self.state / self.ROOT_FILE).exists())
        self.save(root_add=names[:64])
        self.assertEqual(len(index_settings.read_root(self.state, self.vault)[0]), 64)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            self.save(root_add=('d64',))

    def test_a_bad_entry_is_refused_and_a_hand_written_one_leaves_the_others_applied(self):
        self.note('Hafıza Echo/Core.md')
        self.note('tmp/kopya.md')
        self.note('notlar/gercek.md')
        spaces, paths = 'without surrounding spaces', 'not paths'
        cases = [(name, spaces) for name in (' tmp ', ' tmp', 'tmp ', '', '   ', '\ttmp', 'tmp\n')]
        cases += [(name, paths) for name in ('tmp/gecici', 'tmp\\gecici', '.', '..')]
        cases += [(name, READ_BACK) for name in ('notes', 'Knowledge', 'TASKS', '🔮 850-Companion', 'hafıza echo')]
        for name, reason in cases:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, reason):
                self.save(root_add=(name,))
        self.assertFalse((self.state / self.ROOT_FILE).exists())
        for names, reason, readable in ((['tmp', ' bad '], spaces, ['tmp']),
                                        (['tmp'] + [f'd{i}' for i in range(64)], 'at most 64', None)):
            with self.subTest(reason=reason):
                self.config({'schema': 1, 'root_excluded_dirs': names}, self.ROOT_FILE)
                report = self.synced()
                self.assertIn(reason, report['root_error'])
                self.assertIn(reason, report['error'])
                self.assertEqual(report['root_excluded_dirs'], readable or names)
                self.assertEqual(self.sources(), ['Hafıza Echo/Core.md', 'notlar/gercek.md'])

    def test_spellings_of_one_name_are_saved_once(self):
        self.save(root_add=('Tmp', 'tmp', 'TMP'))
        self.assertEqual(self.saved(self.ROOT_FILE)['root_excluded_dirs'], ['Tmp'])
        self.save(root_add=('tMp', 'Çıktı', 'ÇIKTI', unicodedata.normalize('NFD', 'çıktı')))
        self.assertEqual(self.saved(self.ROOT_FILE)['root_excluded_dirs'], ['Tmp', 'Çıktı'])

    def test_a_protected_name_written_by_hand_can_be_taken_off_the_root_list(self):
        self.config({'root_excluded_dirs': ['notes', 'tmp']}, self.ROOT_FILE)
        self.assertIn(READ_BACK, index_settings.read_root(self.state, self.vault)[1])
        with self.assertRaisesRegex(ValueError, READ_BACK):
            self.save(root_add=('target',))
        self.save(root_remove=('Notes',))
        self.assertEqual(self.saved(self.ROOT_FILE), {'schema': 1, 'root_excluded_dirs': ['tmp']})

    def test_an_interrupted_root_write_leaves_a_temp_name_the_sweep_removes(self):
        self.save(root_add=('tmp',))
        before = (self.state / 'index-root.json').read_bytes()
        # Killed between the write and the rename: neither the rename nor the cleanup ran.
        with mock.patch.object(os, 'replace', side_effect=OSError('killed')), \
                mock.patch.object(os, 'unlink'), self.assertRaises(OSError):
            self.save(root_add=('target',))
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
        named = r'excluded from the index \(root_excluded_dirs in index-root\.json\)'
        self.save(root_add=('tmp',))
        self.engine.sync()
        self.assertRaisesRegex(ValueError, named, self.engine.note_create, 'tmp/yeni.md', 'Nebula calibration note.')
        with self.assertRaisesRegex(ValueError, named):
            self.engine.note_create('TMP/alt/yeni.md', 'Nebula calibration nested note under root tmp.')
        self.assertFalse((self.vault / 'tmp').exists())

        created = self.engine.note_create('notes/tmp/derin.md', 'Nebula calibration nested note.')
        self.assertEqual(created['status'], 'succeeded')
        task = {'id': 'synthetic-nested-task', 'status': 'active', 'owner': 'Synthetic Reviewer'}
        created = self.engine.task_create('tasks/tmp/gorev.md', 'Nebula calibration nested task.', task)
        self.assertEqual((created['status'], created['source']), ('active', 'tasks/tmp/gorev.md'))
        self.assertEqual(self.sources(), ['notes/tmp/derin.md', 'tasks/tmp/gorev.md'])
        self.config({'schema': 1, 'root_excluded_dirs': ['tasks']}, self.ROOT_FILE)
        with self.assertRaisesRegex(ValueError, named):
            self.engine.task_create('tasks/yeni-gorev.md', 'Nebula calibration task.', dict(task, id='synthetic-root'))
        self.assertFalse((self.vault / 'tasks/yeni-gorev.md').exists())

    def test_note_read_edit_and_replay_work_under_root_excluded_directory(self):
        self.note('tmp/taslak.md', '# Taslak\nDurum: eski.\n')
        self.note('proje/tmp/derin.md', '# Derin\nDurum: eski.\n')
        self.save(root_add=('tmp',))
        self.engine.sync()
        for source, excluded in (('tmp/taslak.md', True), ('TMP/alt/taslak.md', True), ('proje/tmp/derin.md', False),
                                 ('tmp.md', False)):
            self.assertEqual(notes_mod._index_excluded(self.engine, source), excluded, source)

        def edit(source):
            request = {'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
                       'edits': [{'old': 'eski', 'new': 'guncel'}], 'idempotency_key': f'edit-{len(source)}'}
            result = self.engine.note_edit(request)
            self.assertEqual(result['status'], 'written')
            self.assertIn('guncel', (self.vault / source).read_text(encoding='utf-8'))
            replay = self.engine.note_edit(request)
            self.assertTrue(replay.get('idempotent'))
            self.assertEqual(replay['sha256'], result['sha256'])

        # Without a record there is nothing to read back from the index.
        edit('tmp/taslak.md')
        edit('proje/tmp/derin.md')
        self.assertEqual(self.sources(), ['proje/tmp/derin.md'])

class TwoListsTest(EngineFixture):
    def setUp(self):
        super().setUp()
        for relative in ('Wallet/hesap.md', 'tmp/kopya.md', 'proje/tmp/derin.md', 'notlar/gercek.md'):
            self.note(relative)

    def test_an_invalid_root_list_never_drops_the_other_one(self):
        self.save(('Wallet',))
        for payload in (b'{not json', b'[]', {'schema': 1, 'root_excluded_dirs': 'tmp'},
                        {'schema': 1, 'root_excluded_dirs': ['tmp', 'a/b']}, {'schema': 2, 'root_excluded_dirs': ['tmp']}):
            with self.subTest(payload=payload):
                self.config(payload, 'index-root.json')
                report = self.synced()
                self.assertNotIn('Wallet/hesap.md', self.sources())
                self.assertEqual(report['excluded_dirs'], ['Wallet'])
                self.assertIn('root_error', report)
                self.assertIn('error', report)

    def test_an_unknown_key_in_index_json_keeps_its_names(self):  # Review #2
        self.config({'excluded_dirs': ['Wallet'], 'root_excluded_dirs': 'tmp'})
        report = self.synced()
        self.assertNotIn('Wallet/hesap.md', self.sources())
        self.assertEqual(report['excluded_dirs'], ['Wallet'])
        self.assertIn('index settings accept only excluded_dirs', report['error'])

    def test_an_invalid_index_json_never_drops_the_root_list(self):
        self.save(root_add=('tmp',))
        self.config(b'{not json')
        report = self.synced()
        self.assertEqual(self.sources(), ['Wallet/hesap.md', 'notlar/gercek.md', 'proje/tmp/derin.md'])
        self.assertEqual((report['root_excluded_dirs'], report['error']), (['tmp'], 'not valid JSON'))

    def test_a_damaged_root_list_keeps_what_the_last_sync_kept_out(self):
        self.save(root_add=('tmp', 'Wallet'))
        self.synced()
        kept = ['notlar/gercek.md', 'proje/tmp/derin.md']
        self.assertEqual(self.sources(), kept)
        self.assertEqual(index_settings._last_applied_rows(self.state)[1], frozenset({'tmp', 'wallet'}))
        for damaged in (b'{not json', b'[]', {'root_excluded_dirs': 'tmp'}, {'root_excluded_dirs': ['tmp/']},
                        {'other_key': ['tmp']}):
            with self.subTest(damaged=damaged):
                self.config(damaged, 'index-root.json')
                report = self.synced()
                self.assertEqual(self.sources(), kept)
                self.assertIn('root_error', report)
                self.assertIn('error', report)
                self.assertEqual(report['root_kept'], ['tmp', 'wallet'])
                self.assertEqual(index_settings.root_keys(report), frozenset({'tmp', 'wallet'}))
                doctor = self.doctor(kept)
                self.assertEqual((doctor['status'], doctor['root_kept']), ('invalid', ['tmp', 'wallet']))
                self.assertNotIn('sensitive_review', doctor, 'Wallet is out of the index: nothing to review')
        # A readable entry counts as itself; only the dropped one comes from the last sync.
        self.config({'schema': 1, 'root_excluded_dirs': ['tmp', 'bad/entry']}, 'index-root.json')
        report = self.synced()
        self.assertEqual(self.sources(), kept)
        self.assertEqual((report['root_excluded_dirs'], report['root_kept']), (['tmp'], ['wallet']))

    def test_a_name_moved_after_the_last_sync_survives_a_damaged_file(self):
        # In both directions and with either file damaged, the top-level folder the last sync kept
        # out stays out; the list the user can still read decides about the nested one.
        self.note('proje/Wallet/derin.md')
        to_root = (dict(add=('Wallet',)), dict(root_add=('Wallet',), remove=('Wallet',)))
        to_depth = (dict(root_add=('Wallet',)), dict(add=('Wallet',), root_remove=('Wallet',)))
        for start, change in (to_root, to_depth):
            for damaged in ('index.json', 'index-root.json'):
                with self.subTest(change=change, damaged=damaged):
                    for name in ('index.json', 'index-root.json'):
                        (self.state / name).unlink(missing_ok=True)
                    self.save(**start)
                    self.engine.sync()
                    self.save(**change)
                    (self.state / damaged).write_bytes(b'{not json')
                    report = self.doctor(['Wallet/hesap.md'])
                    self.assertNotIn('sensitive_review', report)
                    self.synced()
                    self.assertNotIn('Wallet/hesap.md', self.sources())
                    lost = (to_root[1], 'index-root.json'), (to_depth[1], 'index.json')
                    self.assertEqual('proje/Wallet/derin.md' in self.sources(), (change, damaged) in lost)
        # Neither file damaged: a name taken off both lists comes back, whatever the last sync kept out.
        for name in ('index.json', 'index-root.json'):
            (self.state / name).unlink(missing_ok=True)
        self.save(root_add=('tmp',))
        self.synced()
        self.assertIn('Wallet/hesap.md', self.sources())
        self.assertIn('proje/Wallet/derin.md', self.sources())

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
                    self.save(**start)
                    calls = []

                    def rename(source, target):
                        calls.append(target)
                        if len(calls) == failing:
                            raise OSError('synthetic full disk')
                        replace(source, target)

                    with mock.patch.object(index_settings.os, 'replace', rename):
                        try:
                            self.save(**change)
                        except OSError:
                            pass
                    listed = {*index_settings.read(self.state, self.vault)[0],
                              *index_settings.read_root(self.state, self.vault)[0]}
                    self.assertEqual(listed, wanted)
            self.save(**start)
            self.save(**change)
            self.assertEqual(index_settings.read(self.state, self.vault)[0], list(change.get('add', ())))
            self.assertEqual(index_settings.read_root(self.state, self.vault)[0], list(change.get('root_add', ())))

    def test_a_damaged_file_blocks_only_its_own_changes(self):
        root = 'index-root.json'
        for damaged, own, other in (('index.json', {'add': ('target',)}, {'root_add': ('tmp',)}),
                                    (root, {'root_add': ('tmp',)}, {'add': ('Wallet',)})):
            with self.subTest(damaged=damaged):
                self.config(b'{not json', damaged)
                self.assertRaisesRegex(ValueError, 'fix or remove it first', self.save, **own)
                self.assertEqual((self.state / damaged).read_bytes(), b'{not json')
                self.save(**other)
                (self.state / damaged).unlink()
        self.assertEqual(index_settings.read(self.state, self.vault)[0], ['Wallet'])

class RootDoctorTest(EngineFixture):
    def test_doctor_status_is_active_when_only_root_excluded_dirs_is_non_empty(self):
        self.assertEqual(self.doctor()['status'], 'none')
        self.save(root_add=('tmp',))
        report = self.doctor()
        self.assertEqual((report['status'], report['excluded_dirs']), ('active', []))
        self.assertEqual((report['root_excluded_dirs'], report['root_file']), (['tmp'], 'index-root.json'))
        self.save(root_remove=('tmp',))
        cleared = self.doctor()
        self.assertEqual(cleared['status'], 'none')
        self.assertNotIn('root_excluded_dirs', cleared)

    def test_doctor_hints_leave_out_root_excluded_paths_only_at_the_root(self):
        at_root = ['vendor/README.md', 'vendor/code.md', 'archive/eski.md']
        below = ['proje/vendor/README.md', 'proje/vendor/lib.md', 'proje/archive/alt.md', 'notlar/aktif.md']

        def hints(sources):
            records = [{'source': source, 'kind': 'note', 'visibility': 'internal', 'status': 'active'}
                       for source in sources]
            report = self.doctor(sources=sources, records=records)
            return [report.get(name, {}).get('dirs') for name in ('vendored_hint', 'archive_hint')]
        nested = [[{'dir': 'proje/vendor', 'notes': 2}], [{'dir': 'proje/archive', 'notes': 1}]]
        self.assertEqual(hints(at_root + below), [nested[0] + [{'dir': 'vendor', 'notes': 2}],
                                                  [{'dir': 'archive', 'notes': 1}] + nested[1]])
        self.save(root_add=('vendor', 'archive'))
        self.assertEqual(hints(at_root + below), nested)
        self.assertEqual(hints(at_root), [None, None])

    def test_doctor_hints_leave_out_what_a_damaged_file_still_keeps_out(self):
        sources = ['Wallet/icerik.md', 'vendor/README.md', 'vendor/kod.md']
        for source in sources:
            self.note(source)
        for option, name in (('add', 'index.json'), ('root_add', 'index-root.json')):
            with self.subTest(file=name):
                self.save(**{option: ('Wallet', 'vendor')})
                self.engine.sync()
                self.config(b'{not json', name)
                report = self.doctor(sources)
                self.assertEqual(report['status'], 'invalid')
                self.assertNotIn('vendored_hint', report)
                self.assertNotIn('sensitive_review', report)
                (self.state / name).unlink()

    def test_doctor_sensitive_review_omits_root_excluded_folders(self):
        sources = ['Wallet/icerik.md', 'Personal-Finance/icerik.md', 'Projects/icerik.md']
        for source in sources:
            self.note(source)
        finance = {'dir': 'Personal-Finance', 'notes': 1}
        self.assertEqual(self.doctor(sources)['sensitive_review'], {'dirs': [finance, {'dir': 'Wallet', 'notes': 1}]})
        self.save(root_add=('Wallet',))
        self.assertEqual(self.doctor(sources)['sensitive_review'], {'dirs': [finance]})

class WarmSyncRootExclusionTest(EngineFixture):
    def settle(self):
        self.engine.sync()
        later = sync_mod.time.time_ns() + 5_000_000_000
        with mock.patch.object(sync_mod.time, 'time_ns', return_value=later):
            self.engine.sync()

    def scanned(self, engine):
        """The report of a sync and the sources it could not take over without a look."""
        with mock.patch.object(engine, '_settled_id', wraps=engine._settled_id) as checked:
            result = engine.sync()
        return result['index_exclusions'], [call.args[1] for call in checked.call_args_list]

    def test_fast_walk_matches_full_scan_and_bails_when_a_list_changes(self):
        self.note('notlar/gercek.md', id='real')
        self.note('tmp/kopya.md', id='copy')
        self.note('proje/tmp/derin.md', id='nested')
        self.note('bos/arac.py', 'print(1)\n')
        self.save(root_add=('tmp',))
        self.settle()
        fast, full = self.new_engine(), self.new_engine()
        report, checked = self.scanned(fast)
        self.assertEqual((report['pruned_dirs'], checked), (['tmp'], []))
        with mock.patch.object(full, '_fast_unchanged_scan', return_value=None):
            self.assertEqual(full.sync()['index_exclusions'], report)
        self.assertEqual(fast.source_ids, {'notlar/gercek.md': 'real', 'proje/tmp/derin.md': 'nested'})
        self.assertEqual(fast.source_ids, full.source_ids)

        # `bos` holds no Markdown, so the number of known sources stays the same.
        self.save(root_add=('bos',))
        report, checked = self.scanned(self.new_engine())
        self.assertIn('notlar/gercek.md', checked)
        self.assertEqual(report['pruned_dirs'], ['bos', 'tmp'])
        self.assertEqual(index_settings._last_applied_rows(self.state)[1], frozenset({'bos', 'tmp'}))

        self.save(('bos',), root_remove=('bos',))
        self.engine.sync()
        self.save(remove=('bos',))
        self.assertIn('notlar/gercek.md', self.scanned(self.engine)[1])
        self.assertEqual(index_settings._last_applied_rows(self.state)[0], frozenset())

    def test_an_abandoned_fast_walk_does_not_count_the_root_folder_twice(self):
        self.note('a-notlar/gercek.md', id='real')
        self.note('tmp/kopya.md', id='copy')
        self.save(root_add=('tmp',))
        self.settle()
        self.note('a-notlar/yeni.md', id='new')
        report = self.synced()
        self.assertEqual((report['pruned'], report['pruned_dirs']), (1, ['tmp']))

class OtherReadersTest(EngineFixture):
    def exclude(self, *names):
        self.save(root_add=names)

    def test_damaged_lists_name_the_correct_retained_folders(self):
        report = dict(excluded_dirs=[], error='not valid JSON', root_kept=['tmp'])
        both = entry._human_texts().index_exclusion_lines(dict(report, root_error='not valid JSON'))
        self.assertEqual(['tmp' in line for line in both], [False, True])
        moved, = entry._human_texts().index_exclusion_lines(dict(report, kept=['target']))
        self.assertIn('(target, tmp)', moved)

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
        (self.state / 'index-root.json').write_text('{"root_excluded_dirs": ["companion"]}', encoding='utf-8')
        self.assertEqual(found(), (0, 0))

    def test_recap_filter(self):
        for relative in ('tmp/a.md', 'proje/tmp/a.md', 'notlar/a.md', 'node_modules/a.md'):
            self.note(relative)
        self.exclude('node_modules', 'tmp')
        allowed = recap_mod.source_filter(self.vault, self.state)
        self.assertEqual([allowed(name) for name in ('tmp/a.md', 'proje/tmp/a.md')], [False, True])
        # The web view passes the names the index walk skips anyway; listing one changes nothing there.
        allowed = recap_mod.source_filter(self.vault, self.state, index_walk_skips=sync_mod.EXCLUDED_DIRS)
        self.assertEqual([allowed(name) for name in ('tmp/a.md', 'node_modules/a.md')], [False, True])
        self.save(('TMP',))
        allowed = recap_mod.source_filter(self.vault, self.state)
        self.assertEqual([allowed(name) for name in ('proje/tmp/a.md', 'notlar/a.md')], [False, True])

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

    def test_word_cap_and_audit(self):
        names = ['proje/tmp/a.md', 'tmp/a.md']
        paths = [self.note(name, 'kelime ' * 600) for name in names]

        def over():
            scanned = [row['file'] for row in hygiene_mod.cap_scan(self.vault, state=self.state)['over']]
            single = [hygiene_mod.file_over_cap(self.vault, path, state=self.state) for path in paths]
            self.assertEqual(single, [(600, True) if name in scanned else None for name in names])
            audited = {row['path'] for row in audit_mod.scan_audit_candidates(self.vault, self.state)}
            self.assertEqual(audited, set(scanned))
            return scanned
        self.assertEqual(over(), names)
        self.exclude('tmp')
        self.assertEqual(over(), names[:1])
        self.save(('TMP',))
        self.assertEqual(over(), [])

    def test_lint_orphans(self):
        self.note('tmp/a.md', '# A\n')
        self.note('proje/tmp/b.md', '# B\n')
        orphans = lambda: lint_mod.lint_vault(self.vault, state=self.state)['orphans']
        self.assertEqual(orphans(), ['proje/tmp/b.md', 'tmp/a.md'])
        self.exclude('tmp')
        self.assertEqual(orphans(), ['proje/tmp/b.md'])

    def test_web_inventory_applies_the_list_to_the_vault_not_to_the_client_folder(self):
        client = self.root / 'client'
        for folder, name in ((client / 'commands', 'istemci.md'), (self.vault / '.claude/commands', 'kasa.md')):
            folder.mkdir(parents=True)
            (folder / name).write_text('# Komut\n', encoding='utf-8')

        def found():
            with mock.patch.object(inventory, 'client_root', return_value=client):
                return {row[3] for row in inventory.markdown_items(self.vault, self.state)}
        self.assertEqual(found(), {'istemci.md', 'kasa.md'})
        self.exclude('.claude', 'commands')
        self.assertEqual(found(), {'istemci.md'})

class ReceiptsUnderRootExclusionTest(EngineFixture):
    def setUp(self):
        super().setUp()
        for relative in ('tmp/not.md', 'tmp/arac.py', 'proje/tmp/not.md', 'node_modules/arac.js'):
            self.note(relative)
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
        self.save(root_add=('tmp',))
        self.assertEqual(self.latest(), 'Kuvars derin kaydi.')

    def test_a_receipt_submitted_under_the_exclusion_stays_withheld_after_it_ends(self):
        # `node_modules` is skipped by the walk anyway, so listing it withholds nothing.
        self.save(root_add=('tmp', 'node_modules'))
        self.engine.receipt('kok', 'Kuvars kok kaydi.', ['tmp/arac.py'], 'codex')
        self.engine.receipt('derin', 'Kuvars derin kaydi.', ['proje/tmp/not.md'], 'codex')
        self.engine.receipt('paket', 'Kuvars paket kaydi.', ['node_modules/arac.js'], 'codex')
        self.save(root_remove=('tmp', 'node_modules'))
        self.engine.sync()
        with self.engine.store._connect() as db:
            summaries = {row['summary'] for row in projections.recent_receipts(db, vault=self.vault)['items']}
        self.assertEqual(summaries, {WITHHELD_SUMMARY, 'Kuvars derin kaydi.', 'Kuvars paket kaydi.'})

    def test_an_upgrade_binds_old_receipts_under_the_root_list_as_private(self):
        self.engine.receipt('kok', 'Kuvars kok kaydi.', ['tmp/arac.py'], 'codex')
        self.engine.receipt('derin', 'Kuvars derin kaydi.', ['proje/tmp/not.md'], 'codex')
        self.save(root_add=('tmp',))
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_private_refs')  # as a release before that table left it
            projections.prepare_receipt_privacy(db)
            bound = [row[0] for row in db.execute('SELECT digest FROM receipt_private_refs')]
        self.assertEqual(bound, [hashlib.sha256(b'kok').hexdigest()])

class IndexedVault(InstalledVault):
    def doctor(self, **options):
        return self.beyin('doctor', **options)['index_exclusions']

    def sql(self, query, parameters=()):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            return db.execute(query, parameters).fetchall()

    def indexed(self, prefix=''):
        rows = self.sql('SELECT source FROM markdown_sources')
        return sorted(source for source, in rows if source.startswith(prefix))

    def read_only_receipts(self):
        uri = (self.state / 'memory.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            latest = next((event['summary'] for _, event in latest_receipts(db, self.vault)), None)
            return latest, recent_receipts(db, vault=self.vault)['items']

class CommandsTest(IndexedVault):
    FILES = {relative: 'Nebula calibration ' + relative + '\n' for relative in (
        'notlar/gercek.md', 'Vendor/Acme Tedarik.md', 'tmp/kopya.md', 'proje/tmp/derin.md',
        'proje/3rdparty/SDL2/README.md', 'proje/3rdparty/SDL2/SECURITY.md', 'proje/3rdparty/SPIRV/docs/guide.md')}

    def test_a_list_for_the_top_level(self):
        settings = self.state / 'index-root.json'
        saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual((saved['status'], saved['index_exclusions']),
                         ('saved', {'excluded_dirs': [], 'root_excluded_dirs': ['tmp']}))
        self.assertEqual(self.beyin('sync')['index_exclusions']['pruned_dirs'], ['tmp'])
        self.assertEqual(self.doctor()['status'], 'active')
        for command in ('preferences', 'sync', 'doctor'):
            self.assertIn('yalnız vault kökünde): tmp', self.human(command))
        settings.write_bytes(BROKEN)
        report = self.doctor()
        self.assertEqual((report['status'], report['root_kept']), ('invalid', ['tmp']))
        human = self.human('doctor')
        self.assertIn('index-root.json geçersiz (not valid JSON)', human)
        self.assertIn('(tmp)', human)
        self.assertEqual(self.beyin('preferences')['index_exclusions']['root_kept'], ['tmp'])
        self.assertIn('index-root.json geçersiz', self.human('preferences'))
        saved = self.beyin('preferences', '--index-exclude-dir', 'foo')
        self.assertEqual(saved['index_exclusions'], {
            'excluded_dirs': ['foo'], 'root_error': 'not valid JSON', 'root_kept': ['tmp'],
            'error': 'index-root.json: not valid JSON'})

        settings.unlink()
        self.beyin('preferences', '--index-include-dir', 'foo')
        self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        removed = self.beyin('preferences', '--index-include-root-dir', 'tmp')
        self.assertEqual(removed['index_exclusions'], {'excluded_dirs': []})

class InstalledExcludedTreeTest(IndexedVault):
    FILES = {'araclar/arac.py': 'pass', 'araclar/not.md': 'Note', 'notlar/arac.py': 'pass'}

    def test_every_file_under_the_exclusion_stays_out_of_recap_and_opening(self):
        self.beyin('preferences', '--index-exclude-dir', 'araclar')
        self.beyin('sync')
        for name in self.FILES:
            self.beyin('receipt', '--event-id', name.replace('/', '-'), '--summary', 'Zirkon ' + name, '--ref', name)
        self.beyin('sync')
        shown = [(i['summary'], i['refs'], i.get('refs_withheld')) for i in self.beyin('recap')['items']]
        self.assertCountEqual(shown, [('Zirkon notlar/arac.py', ['notlar/arac.py'], None),
                                     (WITHHELD_SUMMARY, [], WITHHELD), (WITHHELD_SUMMARY, [], WITHHELD)])
        opening = self.session_start()
        self.assertIn('Zirkon notlar/arac.py', opening)
        self.assertNotIn('araclar/', opening)

class ReceiptRefTest(IndexedVault):  # Review #1
    FILES = {'notlar/genel.md': 'Genel not.\n', 'notlar/arac.py': 'print(2)\n', 'Çalışma/acik.md': 'Acik not.\n',
             'Çalışma/gizli.md': '---\nvisibility: private\n---\nGizli not.\n', 'Çalışma/arac.py': 'print(1)\n',
             'proje/Çalışma/derin.md': 'Derin not.\n'}
    # In the order of submission: a receipt that leaks would be the latest one.
    RECEIPTS = {'Kuvars genel karar kaydi.': ['notlar/genel.md'], 'Kuvars dis betik kaydi.': ['notlar/arac.py'],
                'Kuvars derin not kaydi.': ['proje/Çalışma/derin.md'], 'Kuvars betik kaydi.': ['Çalışma/arac.py'],
                'Kuvars gizli not kaydi.': ['Çalışma/gizli.md', 'notlar/genel.md'],
                'Kuvars acik not kaydi.': ['Çalışma/acik.md']}
    GENERAL, OUTSIDE, NESTED, SCRIPT, PRIVATE, OPEN = RECEIPTS

    def by_summary(self, items):
        """What a reader shows of each receipt, by the summary the receipt was written with."""
        written = {'receipts/' + hashlib.sha256(f'event-{number}'.encode()).hexdigest() + '.md': summary
                   for number, summary in enumerate(self.RECEIPTS)}
        shown = {}
        for item in items:
            summary, withheld = written[item['source']], item.get('refs_withheld')
            self.assertEqual(item['summary'], WITHHELD_SUMMARY if withheld and withheld['private'] else summary)
            shown[summary] = item['refs'], withheld
        return shown

    def recap(self, **options):
        return self.by_summary(self.beyin('recap', **options)['items'])

    def unsynced(self):
        latest, items = self.read_only_receipts()
        return latest, self.by_summary(items)

    def assertShows(self, text, shown, hidden):
        for summary in shown:
            self.assertIn(summary, text)
        for summary in hidden:
            self.assertNotIn(summary, text)
            for ref in self.RECEIPTS[summary]:
                if ref != 'notlar/genel.md':
                    self.assertNotIn(ref, text)

    def test_root_exclusion_across_recap_session_and_views(self):
        row = "SELECT value FROM metadata WHERE key='index_root_excluded_dirs'"
        self.beyin('sync')
        for number, (summary, refs) in enumerate(self.RECEIPTS.items()):
            self.beyin('receipt', '--event-id', f'event-{number}', '--summary', summary,
                       *[part for ref in refs for part in ('--ref', ref)], process=not number)
        self.beyin('sync')
        open_scope = {summary: (refs, None) for summary, refs in self.RECEIPTS.items()}
        open_scope[self.PRIVATE] = ['notlar/genel.md'], WITHHELD
        excluded = open_scope | {self.SCRIPT: ([], WITHHELD), self.OPEN: ([], WITHHELD)}
        hidden = [summary for summary, (_refs, withheld) in excluded.items() if withheld]
        shown = [summary for summary in self.RECEIPTS if summary not in hidden]

        self.assertEqual(self.recap(process=True), open_scope)
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))
        opening = self.session_start(process=True)
        self.assertIn(self.OPEN, opening)
        self.assertNotIn(self.PRIVATE, opening)

        self.beyin('preferences', '--index-exclude-root-dir', 'ÇALIŞMA')  # typed in capitals
        self.assertIn('Çalışma', self.beyin('sync')['index_exclusions']['pruned_dirs'])
        self.assertEqual(self.indexed('Çalışma/'), [])
        self.assertEqual(self.indexed('proje/'), self.RECEIPTS[self.NESTED])
        folded = json.dumps([index_settings.dir_key('Çalışma')], ensure_ascii=False)
        self.assertEqual(self.sql(row), [(folded,)])
        self.assertEqual(self.recap(), excluded)
        self.assertEqual(self.unsynced(), (self.NESTED, excluded))
        self.assertShows(self.session_start(), [self.NESTED], hidden)
        daily = '\n'.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily').rglob('*.md'))
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        for view in (daily, outcomes):
            self.assertShows(view, shown, hidden)

        # The name leaves the settings but no sync has run: the records are still missing, so the
        # stored list must keep withholding. The settings file alone would not.
        self.beyin('preferences', '--index-include-root-dir', 'çalışma')
        settings = json.loads((self.state / 'index-root.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['root_excluded_dirs'], [])
        self.assertEqual(self.indexed('Çalışma/'), [])
        self.assertEqual(self.unsynced(), (self.NESTED, excluded))

        self.beyin('sync')
        self.assertEqual(self.indexed('Çalışma/'), ['Çalışma/acik.md', 'Çalışma/gizli.md'])
        self.assertEqual(self.sql(row), [])
        self.assertEqual(self.recap(), open_scope)
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))

        # Names the walk skips anyway do nothing here too: listing receipts must not hide every receipt.
        self.beyin('preferences', '--index-exclude-root-dir', 'receipts', '--index-exclude-root-dir', '.claude')
        self.beyin('sync')
        self.assertEqual(self.sql(row), [])
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))

class RollbackTest(IndexedVault):  # Review #4
    FILES = {'tmp/kopya.md': 'Nebula kopya.\n', 'notlar/gercek.md': 'Nebula gercek.\n'}

    def test_a_rollback_finds_an_index_json_it_can_read(self):
        package, settings = self.root / 'candidate-3.0.1.zip', self.state / 'index.json'
        package.write_bytes(changed_runtime_release())

        def content():
            return settings.read_bytes() if settings.exists() else None

        def version():
            return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

        self.assertEqual(version(), '3.0.0')
        for name, listed in (('foo', ['foo']), ('Wallet', ['foo', 'Wallet'])):
            with self.subTest(before=content()):
                before = content()
                self.assertEqual(self.beyin('update', '--package', str(package))['status'], 'updated')
                self.assertEqual(version(), '3.0.1')
                self.assertEqual(self.beyin('preferences', '--index-exclude-root-dir', 'tmp')['status'], 'saved')
                self.assertTrue((self.state / 'index-root.json').is_file())
                self.assertEqual(self.beyin('sync')['index_exclusions']['pruned_dirs'], ['tmp'])
                self.assertEqual(content(), before)

                rolled = self.beyin('rollback', process=before is None)
                self.assertEqual((rolled['status'], version(), content()), ('rolled_back', '3.0.0', before))
                report = self.doctor()
                self.assertNotEqual(report['status'], 'invalid')
                self.assertNotIn('error', report)
                self.assertEqual(self.beyin('preferences', '--index-exclude-dir', name)['status'], 'saved')
                document = json.loads(settings.read_text(encoding='utf-8'))
                self.assertEqual(document, {'schema': 1, 'excluded_dirs': listed})
                self.assertEqual(index_settings._parse(document, self.vault), (listed, []))

if __name__ == '__main__':
    unittest.main()
