#!/usr/bin/env python3
import hashlib
from contextlib import closing
import json, os
from pathlib import Path
import sqlite3, subprocess, sys, unicodedata, unittest
from unittest import mock
from v3_package_helpers import ScratchDirectory, ROOT
from v3_entry_test import InstalledCase, load_entry
from v3_in_process import run_here
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_index as index_settings
import beyin_v3_hygiene as hygiene
from beyin_v3_projections import WITHHELD_SUMMARY, latest_receipts, recent_receipts
from beyin_v3_sync import SyncEngine

class EngineFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-exclude-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Synthetic Beyin Çalışma'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
    def note(self, relative, body, metadata=True):
        front = {'id': 'synthetic-' + relative.replace('/', '-').replace('.', '-'),
                 'kind': 'note', 'project': 'nebula', 'revision': 1,
                 'visibility': 'internal', 'facts': {'owner': 'Synthetic Reviewer'}}
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        text = ('---\n' + json.dumps(front, ensure_ascii=False) + '\n---\n' if metadata else '') + body
        path.write_bytes(text.encode())
        return path
    def config(self, value):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        (self.state / 'index.json').write_bytes(data)
    def sources(self):
        with self.engine.store._connect() as db:
            return sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))

class DefaultWalkTest(EngineFixture):
    def test_vendored_looking_names_stay_indexed_without_a_list(self):
        expected = [self.note(relative, 'Nebula calibration note.\n').relative_to(self.vault).as_posix()
                    for relative in ('Vendor/Acme Tedarik.md', 'External/Toplanti.md', 'isler/vendored/karar.md',
                                     'Third_Party/Denetim.md', 'proje/3rdparty/SDL2/README.md', 'notlar/gercek.md')]
        self.note('proje/node_modules/pkg/README.md', 'Nebula calibration node module.\n')
        self.note('proje/__pycache__/x.md', 'Nebula calibration cache.\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.sources(), sorted(expected))
        self.assertNotIn('index_exclusions', result, 'a vault that never set the list keeps its exact sync output')

class UserListTest(EngineFixture):
    def test_listed_name_is_pruned_at_any_depth_and_case_as_a_whole_segment(self):
        self.config({'excluded_dirs': ['3rdParty', 'target']})
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('proje/3RDPARTY/lib/SECURITY.md', 'Nebula calibration vendored security.\n')
        self.note('proje/a/b/c/3rdparty/CONTRIBUTING.md', 'Nebula calibration vendored deep.\n')
        self.note('rust/target/debug/notes.md', 'Nebula calibration cargo tree.\n')
        self.note('proje/3rdparty-notlari/karar.md', 'Nebula calibration own decision.\n')
        self.note('proje/my3rdparty/karar.md', 'Nebula calibration own decision two.\n')
        self.note('notlar/target.md', 'Nebula calibration note named like a directory.\n')
        self.note('Vendor/Acme Tedarik.md', 'Nebula calibration supplier.\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', 'the user chose these names: reported, not degraded')
        self.assertEqual(self.sources(), ['Vendor/Acme Tedarik.md', 'notlar/gercek.md', 'notlar/target.md',
                                          'proje/3rdparty-notlari/karar.md', 'proje/my3rdparty/karar.md'])
        self.assertEqual(result['index_exclusions'], {'excluded_dirs': ['3rdParty', 'target'], 'pruned': 3,
            'pruned_dirs': ['proje/3RDPARTY', 'proje/a/b/c/3rdparty', 'rust/target']})
    def test_unicode_form_and_turkish_case_match_on_both_sides(self):
        nfd = unicodedata.normalize('NFD', 'Önbellek Çıktısı')
        self.assertNotEqual(nfd, unicodedata.normalize('NFC', nfd))
        self.note(nfd + '/a.md', 'Nebula calibration decomposed folder.\n')
        self.note('Işık/b.md', 'Nebula calibration dotless capital.\n')
        self.note('İşler/c.md', 'Nebula calibration dotted capital.\n')
        self.note('Çıktı/d.md', 'Nebula calibration composed folder.\n')
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.config({'excluded_dirs': ['önbellek çıktısı', 'ışık', 'işler', unicodedata.normalize('NFD', 'ÇIKTI')]})
        result = self.engine.sync()
        self.assertEqual((self.sources(), result['index_exclusions']['pruned']), (['notlar/gercek.md'], 4))
        key = index_settings.dir_key
        self.assertEqual({key('Işık'), key('IŞIK'), key('ışık')}, {key('ışık')})
        self.assertEqual({key('İşler'), key('İŞLER'), key('işler'), key('i\u0307şler')}, {key('işler')})
        self.assertNotEqual(key('Şifre'), key('Sifre'), 'only the two i letters fold; no other letter is merged')
    def test_excluded_tree_is_never_listed(self):
        self.config({'excluded_dirs': ['3rdparty']})
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('proje/3rdparty/SDL2/docs/deep/README.md', 'Nebula calibration vendored readme.\n')
        with mock.patch('os.scandir', wraps=os.scandir) as scandir:
            self.engine.sync()
        listed = [os.fspath(call.args[0]) for call in scandir.call_args_list]
        self.assertIn(str(self.vault / 'proje'), listed, 'the recorder sees the walk')
        self.assertEqual([path for path in listed if '3rdparty' in path], [],
                         'pruned from the walk, not filtered after it')

    def test_adding_a_name_removes_its_records_and_removing_it_restores_them(self):
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('proje/3rdparty/SDL2/README.md', 'Zirkonvendored upstream shader readme.\n')
        self.assertEqual(self.engine.sync()['indexed'], 2)
        found = self.engine.store.context_for('claude', 'zirkonvendored upstream shader', strict=True)['records']
        self.assertEqual([record['source'] for record in found], ['proje/3rdparty/SDL2/README.md'])
        self.config({'excluded_dirs': ['3rdparty']})
        result = self.engine.sync()
        self.assertEqual((result['indexed'], result['deleted']), (1, 1))
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        with self.engine.store._connect() as db:
            last = db.execute('SELECT event_type, record_id FROM events ORDER BY rowid DESC LIMIT 1').fetchone()
        self.assertEqual(tuple(last), ('delete', 'synthetic-proje-3rdparty-SDL2-README-md'))
        for strict in (True, False):
            found = self.engine.store.context_for('claude', 'zirkonvendored upstream shader', strict=strict)['records']
            self.assertEqual(found, [], 'gone from the passage path and the note-level path')
        self.config({'excluded_dirs': []})
        result = self.engine.sync()
        self.assertEqual((result['indexed'], result['deleted']), (2, 0))
        self.assertEqual(result['index_exclusions'], {'excluded_dirs': [], 'pruned': 0, 'pruned_dirs': []})
        found = self.engine.store.context_for('claude', 'zirkonvendored upstream shader', strict=True)['records']
        self.assertEqual([record['source'] for record in found], ['proje/3rdparty/SDL2/README.md'])
        (self.state / 'index.json').unlink()
        self.assertNotIn('index_exclusions', self.engine.sync())

    def test_a_new_source_under_a_listed_name_is_refused_before_it_is_written(self):
        self.config({'excluded_dirs': ['Arşiv']})
        self.note('notes/kaynak.md', 'Nebula calibration real note.\n')
        self.engine.sync()
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.note_create('knowledge/arşiv/yeni.md', 'Nebula calibration created note.')
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.task_create('tasks/ARŞİV/gorev.md', 'Nebula calibration task.',
                                    {'id': 'synthetic-task', 'status': 'active', 'owner': 'Synthetic Reviewer'})
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.vault / 'tasks').exists())
        self.assertEqual(self.engine.note_create('knowledge/yeni.md', 'Nebula calibration created note.')['status'], 'succeeded')
    def test_a_listed_built_in_name_prunes_nothing_not_even_its_turkish_spelling(self):
        folder = 'RECE\u0130PTS'
        self.config({'excluded_dirs': ['receipts', '.gizli']})
        self.note(folder + '/fis.md', 'Nebula calibration user folder.\n')
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        result = self.engine.sync()
        self.assertEqual(self.sources(), [folder + '/fis.md', 'notlar/gercek.md'])
        self.assertEqual((result['index_exclusions']['excluded_dirs'], result['index_exclusions']['pruned']),
                         (['receipts', '.gizli'], 0))
        self.assertEqual(self.engine.excluded_dir_keys, frozenset())

    def test_a_listed_built_in_name_keeps_note_edit_and_doctor_aligned_with_sync(self):
        import beyin_v3_index
        import beyin_v3_notes
        folder = 'RECE\u0130PTS'
        self.config({'excluded_dirs': ['receipts']})
        src = folder + '/fis.md'
        self.note(src, '---\nid: r1\n---\nhello\n', metadata=False)
        self.note(folder + '/archive/old.md', 'old archive note\n', metadata=False)
        self.note('notes/other.md', '---\nid: dup-id\n---\nother\n', metadata=False)
        self.engine.sync()
        self.assertFalse(beyin_v3_notes._index_excluded(self.engine, src))
        with self.assertRaises((ValueError, beyin_v3_notes.NoteConflict)):
            self.engine.note_edit({'source': src, 'expected_sha256': self.engine.note_read(src)['sha256'],
                                   'edits': [{'old': 'id: r1', 'new': 'id: dup-id'}]})
        doc = beyin_v3_index.doctor(self.state, self.vault, sources=[folder + '/archive/old.md'])
        self.assertIn('archive_hint', doc)
    def test_built_in_and_hidden_names_are_harmless_and_receipts_keep_working(self):
        self.config({'excluded_dirs': ['node_modules', 'receipts', '.venv', 'target']})
        self.note('notes/kaynak.md', 'Nebula calibration receipt source.\n')
        self.note('proje/.venv/lib/README.md', 'Nebula calibration venv.\n')
        self.note('proje/node_modules/pkg/README.md', 'Nebula calibration node module.\n')
        result = self.engine.sync()
        self.assertNotIn('error', result['index_exclusions'])
        self.assertEqual(result['index_exclusions']['pruned'], 0, 'the walk skipped these before the list was asked')
        receipt = self.engine.receipt('synthetic-event-1', 'Nebula calibration receipt.', ['notes/kaynak.md'], 'codex')
        self.assertEqual(receipt['status'], 'succeeded')
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)
        self.assertEqual(self.sources(), ['notes/kaynak.md'])

class RefusedConfigTest(EngineFixture):

    def setUp(self):
        super().setUp()
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('proje/3rdparty/SDL2/README.md', 'Nebula calibration vendored readme.\n')
        self.everything = ['notlar/gercek.md', 'proje/3rdparty/SDL2/README.md']
    def refused(self, reason, names=(), indexed=None):
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', 'a refused file is reported, not a degraded scan')
        self.assertEqual(self.sources(), self.everything if indexed is None else indexed)
        report = result['index_exclusions']
        self.assertEqual(report['excluded_dirs'], list(names))
        self.assertIn(reason, report['error'])
        return report

    def test_one_bad_entry_leaves_the_others_applied(self):
        for bad in ('../gizli', 'a/b', 'a\\b', '', ' 3rdparty ', '.', '..', 7, None, 'x' * 256, 'satir\nsonu'):
            with self.subTest(entry=bad):
                self.config({'excluded_dirs': ['3rdparty', bad]})
                report = self.refused('excluded_dirs', ['3rdparty'], ['notlar/gercek.md'])
                self.assertEqual(report['pruned_dirs'], ['proje/3rdparty'])
    def test_invalid_config(self):
        for value in (b'{not json', b'\xff\xfe\x00broken', ['3rdparty'],
                      {'excluded_dirs': '3rdparty'}, {'exclude_dirs': ['3rdparty']}):
            self.config(value)
            self.refused('not valid JSON' if isinstance(value, bytes) else 'excluded_dirs')
        self.config({'excluded_dirs': ['3rdparty'], 'schema': 2})
        self.refused('excluded_dirs', ['3rdparty'], ['notlar/gercek.md'])
    def test_entry_count_is_capped(self):
        self.config({'excluded_dirs': ['3rdparty'] + ['d%d' % i for i in range(64)]})
        self.refused('at most 64', ['3rdparty'] + ['d%d' % i for i in range(64)], ['notlar/gercek.md'])
        self.config({'excluded_dirs': ['3rdparty'] + ['d%d' % i for i in range(63)]})
        self.assertEqual(self.engine.sync()['index_exclusions']['pruned_dirs'], ['proje/3rdparty'])
    def test_oversized_file_and_directory(self):
        self.config(json.dumps({'excluded_dirs': ['3rdparty']}).encode() + b' ' * 70000)
        self.refused('larger than')
        (self.state / 'index.json').unlink()
        (self.state / 'index.json').mkdir()
        self.refused('regular file')
    def test_symlinked_config(self):
        outside = self.root / 'outside.json'
        outside.write_bytes(json.dumps({'excluded_dirs': ['3rdparty']}).encode())
        try:
            (self.state / 'index.json').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available here')
        self.refused('regular file')
    def test_bom_written_by_windows_editors_is_read(self):
        self.config(b'\xef\xbb\xbf' + json.dumps({'excluded_dirs': ['3rdparty']}).encode())
        self.assertNotIn('error', self.engine.sync()['index_exclusions'])
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
    def test_folders_read_back_through_the_index_cannot_be_excluded(self):
        self.note('🔮 850-Companion/Core.md', 'Nebula calibration companion.\n', metadata=False)
        for name, kept in (('Knowledge', 2), ('TASKS', 2), ('notes', 2), ('🔮 850-Companion', 1)):
            with self.subTest(name=name):
                self.config({'excluded_dirs': ['3rdparty', name]})
                report = self.refused('read back through the index', ['3rdparty', name],
                                      ['notlar/gercek.md', '🔮 850-Companion/Core.md'][:kept])
        with self.assertRaisesRegex(ValueError, 'excluded from the index'):
            self.engine.note_create('notes/yeni.md', 'Nebula calibration created note.')
        self.assertFalse((self.vault / 'notes/yeni.md').exists())
    def test_a_personalized_companion_folder_is_protected_too(self):
        self.note('Hafıza Echo/Core.md', 'Nebula calibration companion.\n', metadata=False)
        self.config({'excluded_dirs': ['hafıza echo']})
        self.refused('read back through the index', ['hafıza echo'])
        with self.assertRaisesRegex(ValueError, 'read back through the index'):
            index_settings.save(self.state, self.vault, ['vendor'])
        self.note('Vendor/Acme Tedarik.md', 'Nebula calibration supplier.\n')
        self.assertEqual(index_settings.save(self.state, self.vault, ['vendor'], remove=['Hafıza Echo']), ['vendor'])
        report = self.engine.sync()['index_exclusions']
        self.assertEqual((report.get('error'), report['pruned_dirs']), (None, ['Vendor']))

class ScopeNeverWidensTest(EngineFixture):

    def setUp(self):
        super().setUp()
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('Hafıza Echo/Core.md', 'Nebula calibration companion.\n', metadata=False)
        self.note('Muhasebe/hesap.md', 'Nebula calibration ledger.\n')
        self.parts = self.vault / '.beyin-parts.json'
    def companion(self, state):
        self.parts.write_bytes(json.dumps({'version': 1, 'parts': {'seed/companion': state}}).encode())

    def test_switching_the_companion_back_on_keeps_the_other_exclusions(self):
        self.companion('off')
        self.config({'excluded_dirs': ['Hafıza Echo', 'Muhasebe']})
        result = self.engine.sync()
        self.assertNotIn('error', result['index_exclusions'], 'while the companion is off both names are the user\'s')
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        self.companion('on')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertIn('read back through the index', result['index_exclusions']['error'])
        self.assertEqual(self.sources(), ['notlar/gercek.md'], 'neither folder enters the index on its own')
        keys = index_settings.exclusions(self.state, self.vault)[0]
        self.assertTrue({index_settings.dir_key('Muhasebe'), index_settings.dir_key('Hafıza Echo')} <= keys)
    def test_a_repaired_parts_file_keeps_the_other_exclusions(self):
        self.parts.write_bytes(b'{"version": 1, "parts": {"seed/companion": "off",}}\n')  # broken: companion off
        self.config({'excluded_dirs': ['Hafıza Echo', 'Muhasebe']})
        self.engine.sync()
        self.companion('on')
        self.engine.sync()
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
    def test_the_companion_name_can_be_taken_off_the_list_again(self):
        self.companion('off')
        index_settings.save(self.state, self.vault, ['Hafıza Echo', 'Muhasebe'])
        self.companion('on')
        with self.assertRaisesRegex(ValueError, 'read back through the index'):
            index_settings.save(self.state, self.vault, ['target'])
        self.assertEqual(index_settings.save(self.state, self.vault, remove=['hafıza echo']), ['Muhasebe'])
        self.engine.sync()
        self.assertEqual(self.sources(), ['Hafıza Echo/Core.md', 'notlar/gercek.md'])
    def test_a_damaged_file_keeps_what_the_last_sync_kept_out(self):
        self.config({'excluded_dirs': ['Muhasebe']})
        self.engine.sync()
        for damaged in (b'{not json', b'[]', json.dumps({'excluded_dirs': ['Muhasebe/']}).encode(),
                        json.dumps({'exclude_dirs': ['Muhasebe']}).encode()):
            with self.subTest(damaged=damaged):
                self.config(damaged)
                result = self.engine.sync()
                self.assertEqual(result['status'], 'succeeded')
                report = result['index_exclusions']
                self.assertIn('error', report)
                self.assertEqual(report['kept'], [index_settings.dir_key('Muhasebe')])
                self.assertEqual(self.sources(), sorted(['notlar/gercek.md', 'Hafıza Echo/Core.md']))
                self.assertIn(index_settings.dir_key('Muhasebe'), index_settings.exclusions(self.state, self.vault)[0])

class SettingsFileTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='beyin-index-settings-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()

    def test_save_adds_removes_and_keeps_the_first_spelling(self):
        self.assertEqual(index_settings.read(self.state, self.vault), ([], None, False))
        self.assertEqual(index_settings.save(self.state, self.vault, ['3rdparty', 'Target']), ['3rdparty', 'Target'])
        self.assertEqual(index_settings.save(self.state, self.vault, ['TARGET', unicodedata.normalize('NFD', 'Önbellek')]),
                         ['3rdparty', 'Target', 'Önbellek'])
        self.assertEqual(json.loads((self.state / 'index.json').read_bytes().decode()),
                         {'schema': 1, 'excluded_dirs': ['3rdparty', 'Target', 'Önbellek']})
        self.assertEqual(index_settings.save(self.state, self.vault, remove=['3RDPARTY', 'absent']), ['Target', 'Önbellek'])
        self.assertEqual(index_settings.read(self.state, self.vault), (['Target', 'Önbellek'], None, True))
    def test_a_refused_change_writes_nothing(self):
        index_settings.save(self.state, self.vault, ['3rdparty'])
        before = (self.state / 'index.json').read_bytes()
        for name in ('notes', 'knowledge', 'tasks', '🔮 850-Companion', 'a/b', '..', ''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                index_settings.save(self.state, self.vault, [name])
        with self.assertRaises(ValueError):
            index_settings.save(self.state, self.vault, ['d%d' % i for i in range(64)])
        self.assertEqual((self.state / 'index.json').read_bytes(), before)
        self.assertEqual([entry.name for entry in self.state.iterdir()], ['index.json'], 'no temporary file is left')

class VendoredHintTest(unittest.TestCase):
    def test_only_trees_with_upstream_documents_are_pointed_at(self):
        sources = ['Vendor/Acme Tedarik.md', 'Vendor/Sozlesmeler/2026.md', 'External/Toplanti.md',  # notes folders
                   'proje/3rdparty/SDL2/README.md', 'proje/3rdparty/SDL2/SECURITY.md', 'proje/3rdparty/SDL2/docs/x.md',
                   'go/Vendor/pkg/CHANGELOG.md', 'notlar/vendor.md', 'notlar/gercek.md']
        self.assertEqual(index_settings.vendored_hint(sources), {
            'notes': 4, 'dirs': [{'dir': 'proje/3rdparty', 'notes': 3}, {'dir': 'go/Vendor', 'notes': 1}],
            'names': ['3rdparty', 'Vendor'], 'truncated': False})
        self.assertIsNone(index_settings.vendored_hint(sources[:3] + sources[-2:]))

class ArchiveHintTest(unittest.TestCase):
    def test_archive_status_and_doctor_advice(self):
        records = [dict(source='📦 900-Archive/' + status + '.md', status=status)
                   for status in ('completed', 'abandoned', 'active', 'archived', 'retired', 'eski', 'superseded')]
        records.extend([{'source': '📦 900-Archive/sub/derin.md'}, {'source': 'knowledge/canli.md'}])
        hint = index_settings.archive_hint(records)
        self.assertEqual(hint['dirs'], [{'dir': '📦 900-Archive', 'notes': 4}])
        self.assertIsNone(index_settings.archive_hint(records[3:7]))
        report = dict(status='observed_metadata', index_exclusions=dict(status='none', archive_hint=hint))
        human = load_entry().human_result(report, 'doctor')
        self.assertIn("'--index-exclude-dir=📦 900-Archive'", human)
        self.assertIn('status: archived', human)
    def test_private_notes_under_archive_directories_are_not_pointed_at(self):
        records = [{'source': '🔮 850-Companion/Arşiv/Last-Session-2026-12.md', 'kind': 'note', 'visibility': 'private',
             'title': 'Last-Session.md arşivi 2026-12'},
            {'source': '🔮 850-Companion/Arşiv/Threads-2026-11.md', 'kind': 'note', 'visibility': 'private',
             'title': 'Threads.md arşivi 2026-11'},
            {'source': '📦 900-Archive/gizli.md', 'visibility': 'private', 'status': 'active'}]
        self.assertIsNone(index_settings.archive_hint(records))
        records.append({'source': '📦 900-Archive/acik.md', 'visibility': 'internal'})
        records.append({'source': 'archive/kamu.md', 'visibility': 'public'})
        hint = index_settings.archive_hint(records)
        self.assertEqual(hint['notes'], 2)
        self.assertEqual(hint['dirs'], [{'dir': 'archive', 'notes': 1}, {'dir': '📦 900-Archive', 'notes': 1}])
        with ScratchDirectory(prefix='beyin-index-archive-private-') as tmp:
            self.assertNotIn('archive_hint', index_settings.doctor(Path(tmp), None, records=records[:3]))
    def test_visibility_uses_the_engine_classifier_for_current_and_older_rows(self):
        # Pre #963 rows may use nonstandard visibility metadata.
        private_rows = [{'source': '📦 900-Archive/guncel.md', 'visibility': 'private'},
            {'source': '📦 900-Archive/bayrak.md', 'visibility': 'internal', 'private': True},
            {'source': '📦 900-Archive/gizli.md', 'visibility': 'internal', 'gizli': 'evet'},
            {'source': '📦 900-Archive/etiket.md', 'visibility': 'internal', 'tags': ['private']},
            {'source': '📦 900-Archive/anahtar.md', 'visibility': 'internal', 'Visibility': 'Private'}]
        open_rows = [{'source': '📦 900-Archive/acik.md', 'visibility': 'internal'},
            {'source': '📦 900-Archive/kamu.md', 'visibility': 'public'},
            {'source': '📦 900-Archive/varsayilan.md'},  # no visibility -> internal
            {'source': '📦 900-Archive/hayir.md', 'visibility': 'internal', 'private': 'hayır'},  # explicit no
]
        retired_rows = [{'source': '📦 900-Archive/emekli.md', 'visibility': 'internal', 'status': 'archived'},
            {'source': '📦 900-Archive/eski.md', 'visibility': 'public', 'status': 'superseded'}]
        rows = [json.loads(json.dumps(row)) for row in private_rows + open_rows + retired_rows]
        self.assertEqual(index_settings.archive_hint(rows)['notes'], len(open_rows))
        self.assertIsNone(index_settings.archive_hint(private_rows + retired_rows))
        with ScratchDirectory(prefix='beyin-index-archive-legacy-') as tmp:
            report = index_settings.doctor(Path(tmp), None, records=rows)
            self.assertEqual(report['archive_hint']['dirs'], [{'dir': '📦 900-Archive', 'notes': len(open_rows)}])
    def test_doctor_omits_excluded_trees_from_both_hints(self):
        state = Path(self.enterContext(ScratchDirectory()))
        sources = ['proje/3rdparty/SDL2/README.md', 'go/vendor/pkg/README.md']
        records = [{'source': '📦 900-Archive/a.md'}, {'source': 'archive/b.md'},
                   {'source': 'archive/old.md', 'status': 'archived'}, {}]
        for excluded, vendors, archives in [([], ['3rdparty', 'vendor'], ['archive', '📦 900-Archive']),
            (['3RDPARTY', '📦 900-Archive'], ['vendor'], ['archive']),
            (['3rdparty', 'vendor', '📦 900-Archive', 'archive'], [], [])]:
            (state / 'index.json').write_bytes(json.dumps({'excluded_dirs': excluded}).encode())
            report = index_settings.doctor(state, None, sources, records=records)
            for kind, names in [('vendored_hint', vendors), ('archive_hint', archives)]:
                if names:
                    self.assertEqual(report[kind]['names'], names)
                    self.assertEqual(report[kind]['notes'], len(names))
                else:
                    self.assertNotIn(kind, report)
        (state / 'index.json').write_bytes(b'[]')
        self.assertEqual(index_settings.doctor(state, None, sources)['status'], 'invalid')

class WordCapTest(unittest.TestCase):
    def test_word_cap_leaves_an_excluded_tree_alone(self):
        with ScratchDirectory(prefix='beyin-index-cap-') as tmp:
            root = Path(tmp).resolve()
            vault, state = root / 'vault', root / 'state'
            for relative in ('Makaleler/uzun.md', 'proje/3rdparty/SDL2/uzun.md'):
                path = vault / relative
                path.parent.mkdir(parents=True)
                path.write_bytes(('kelime ' * 600).encode())
            state.mkdir()
            vendored = vault / 'proje/3rdparty/SDL2/uzun.md'
            self.assertEqual([entry['file'] for entry in hygiene.cap_scan(vault, state=state)['over']],
                             ['Makaleler/uzun.md', 'proje/3rdparty/SDL2/uzun.md'])
            self.assertEqual(hygiene.file_over_cap(vault, vendored, state=state), (600, True))
            (state / 'index.json').write_bytes(b'{"excluded_dirs": ["3rdParty"]}')
            self.assertEqual([entry['file'] for entry in hygiene.cap_scan(vault, state=state)['over']], ['Makaleler/uzun.md'])
            self.assertIsNone(hygiene.file_over_cap(vault, vendored, state=state))
            self.assertEqual(hygiene.file_over_cap(vault, vault / 'Makaleler/uzun.md', state=state), (600, True))

class InstalledCliTest(InstalledCase):
    def setUp(self):
        super().setUp()
        for relative in ('notlar/gercek.md', 'Vendor/Acme Tedarik.md', 'proje/3rdparty/SDL2/README.md',
                         'proje/3rdparty/SDL2/SECURITY.md', 'proje/3rdparty/SPIRV/docs/guide.md'):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('Nebula calibration ' + relative + '\n').encode())
    def beyin(self, *arguments, human=False):
        args = [*arguments, '--human' if human else '--json']
        done = run_here(self.vault / 'beyin.py', args, self.vault, self.env)
        text = (done.stdout if not done.returncode else done.stderr).decode()
        return done.returncode, text if human else json.loads(text)
    def indexed(self):
        from contextlib import closing
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            return {row[0] for row in db.execute('SELECT source FROM markdown_sources')}

    def test_hint_then_list_then_agreement_between_doctor_and_index(self):
        path = self.state / 'index.json'
        self.assertNotIn('index_exclusions', self.beyin('sync')[1])
        self.assertNotIn('index_exclusions', self.beyin('preferences')[1])
        before = self.indexed()
        vendored = {name for name in before if name.startswith('proje/3rdparty/')}
        self.assertEqual(len(vendored), 3)
        report = self.beyin('doctor')[1]['index_exclusions']
        self.assertEqual(report['vendored_hint']['names'], ['3rdparty'])
        human = self.beyin('doctor', human=True)[1]
        self.assertIn('preferences --index-exclude-dir=3rdparty', human)
        self.assertNotIn('Vendor', human)
        self.assertFalse(path.exists())
        flag = '--index-exclude-dir'
        self.assertEqual(self.beyin('preferences', flag, '3rdparty', flag, 'notes')[0], 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.beyin('preferences', flag, '3rdparty')[0], 0)
        synced = self.beyin('sync')[1]
        self.assertEqual((synced['deleted'], synced['index_exclusions']['pruned_dirs']), (3, ['proje/3rdparty']))
        self.assertEqual(self.indexed(), before - vendored)
        human = self.beyin('sync', human=True)[1]
        self.assertIn('Eşitleme bitti: ', human)
        self.assertIn('3rdparty (bu taramada 1 klasör atlandı)', human)
        self.assertNotIn('vendored_hint', self.beyin('doctor')[1]['index_exclusions'])
        path.write_bytes(b'{not json')
        for cmd in ('sync', 'doctor', 'preferences'):
            self.assertEqual(self.beyin(cmd)[1]['index_exclusions']['kept'], ['3rdparty'])
            self.assertIn('index.json', self.beyin(cmd, human=True)[1])
        self.assertEqual(self.indexed(), before - vendored)
        code, error = self.beyin('preferences', flag, 'target')
        self.assertEqual((code, path.read_bytes()), (1, b'{not json'))
        self.assertIn('fix or remove it first', error['message'])
        path.unlink()
        self.assertEqual(self.beyin('preferences', flag, '3rdparty', flag, 'target')[0], 0)
        saved = self.beyin('preferences', '--index-include-dir', '3RDPARTY')[1]
        self.assertEqual(saved['index_exclusions'], {'excluded_dirs': ['target']})

class ExcludedRefTest(InstalledCase):
    GENERAL, OPEN, PRIVATE = 'Zirkongenel karar kaydi.', 'Zirkonacik ozet kaydi.', 'Zirkongizli ayrinti kaydi.'
    def setUp(self):
        super().setUp()
        for relative, text in (('notlar/genel.md', 'Genel not.\n'), ('Çalışma/acik.md', 'Acik not.\n'),
                               ('Çalışma/gizli.md', '---\nvisibility: private\n---\nGizli not.\n')):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
    def beyin(self, *args):
        return json.loads(super().beyin(*args, '--json'))
    def rows(self, query):
        db = sqlite3.connect(str(self.state / 'memory.sqlite3'))
        try:
            return [row[0] for row in db.execute(query)]
        finally:
            db.close()
    EVENTS = {'synthetic-general': GENERAL, 'synthetic-open': OPEN, 'synthetic-private': PRIVATE}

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
        uri = (self.state / 'memory.sqlite3').resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            latest = next((event['summary'] for _, event in latest_receipts(db, self.vault)), None)
            recap = {item['source']: [item['summary'], item['refs'], item.get('refs_withheld')]
                     for item in recent_receipts(db, vault=self.vault)['items']}
        return dict(latest=latest, recap=recap)
    def session_start(self):
        done = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', 'claude'], cwd=self.vault, env=self.env,
                              input=json.dumps({'hook_event_name': 'SessionStart', 'session_id': 'synthetic-refs',
                                                'prompt': 'Zirkon kayitlari'}).encode(),
                              capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode()

    def test_a_ref_under_an_excluded_directory_stays_withheld(self):
        self.beyin('sync')
        for event, summary, refs in (('synthetic-general', self.GENERAL, ['notlar/genel.md']),
                                     ('synthetic-open', self.OPEN, ['Çalışma/acik.md']),
                                     ('synthetic-private', self.PRIVATE, ['Çalışma/gizli.md', 'notlar/genel.md'])):
            self.beyin('receipt', '--event-id', event, '--summary', summary, *[part for ref in refs for part in ('--ref', ref)])
        withheld = {'private': 1, 'missing': 0}
        # Indexed: the private record itself withholds its ref, and its receipt never opens a session.
        self.assertEqual(sorted(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'Çalışma/%'")),
                         ['Çalışma/acik.md', 'Çalışma/gizli.md'])
        recap = self.recap()
        self.assertEqual(recap[self.PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(recap[self.OPEN], (['Çalışma/acik.md'], None))
        self.assertEqual(self.unsynced()['latest'], self.OPEN)
        opening = self.session_start()
        self.assertIn(self.OPEN, opening)
        self.assertNotIn(self.PRIVATE, opening)
        self.beyin('preferences', '--index-exclude-dir', 'ÇALIŞMA')  # typed in capitals
        self.assertEqual(self.beyin('sync')['index_exclusions']['pruned_dirs'], ['Çalışma'])
        self.assertEqual(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'Çalışma/%'"), [])
        recap = self.recap()
        self.assertEqual(recap[self.PRIVATE], (['notlar/genel.md'], withheld), 'the private path must not start to show')
        self.assertEqual(recap[self.OPEN], ([], withheld), 'visibility is unknown without a record: withheld')
        self.assertEqual(recap[self.GENERAL], (['notlar/genel.md'], None))
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_excluded_dirs'"),
                         [json.dumps([index_settings.dir_key('Çalışma')], ensure_ascii=False)])
        self.assertEqual(self.unsynced()['latest'], self.GENERAL)
        opening = self.session_start()
        self.assertIn(self.GENERAL, opening)
        self.assertNotIn(self.PRIVATE, opening, 'the receipt about a private note must not open a session')
        self.assertNotIn('gizli.md', opening)
        self.beyin('preferences', '--index-include-dir', 'çalışma')
        self.assertEqual(json.loads((self.state / 'index.json').read_bytes().decode())['excluded_dirs'], [])
        self.assertEqual(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'Çalışma/%'"), [])
        unsynced = self.unsynced()
        self.assertEqual(self.by_summary(unsynced['recap'])[self.PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(unsynced['latest'], self.GENERAL)
        self.beyin('sync')
        self.assertEqual(sorted(self.rows("SELECT source FROM markdown_sources WHERE source LIKE 'Çalışma/%'")),
                         ['Çalışma/acik.md', 'Çalışma/gizli.md'])
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_excluded_dirs'"), [])
        recap = self.recap()
        self.assertEqual(recap[self.PRIVATE], (['notlar/genel.md'], withheld))
        self.assertEqual(recap[self.OPEN], (['Çalışma/acik.md'], None))
        self.assertEqual(self.unsynced()['latest'], self.OPEN)
        self.beyin('preferences', '--index-exclude-dir', 'receipts', '--index-exclude-dir', '.claude')
        self.beyin('sync')
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_excluded_dirs'"), [])
        self.assertEqual(self.unsynced()['latest'], self.OPEN)
        self.assertEqual(self.recap()[self.PRIVATE], (['notlar/genel.md'], withheld))
        self.beyin('preferences', '--index-exclude-dir', 'Çalışma')
        self.beyin('sync')
        self.beyin('preferences', '--index-include-dir', 'Çalışma', '--index-exclude-dir', 'notlar')
        self.beyin('sync')
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_excluded_dirs'"), ['["notlar"]'])
        recap = self.recap()
        self.assertEqual((recap[self.OPEN], recap[self.GENERAL], recap[self.PRIVATE]),
                         ((['Çalışma/acik.md'], None), ([], withheld), ([], {'private': 2, 'missing': 0})))
