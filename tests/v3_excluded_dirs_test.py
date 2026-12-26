#!/usr/bin/env python3
"""Directory names the user keeps out of the index, synthetic local fixtures only.

Nothing is pruned by name unless the user lists it: "Vendor" or "External" is a vendored code
tree in one vault and a notes folder in another. A name in state/index.json counts at every depth,
a name in state/index-root.json (#1367) only for the folder directly below the vault. Two files, so
that a rollback leaves an index.json which the older release can read.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import unicodedata
import unittest
from unittest import mock

from v3_package_helpers import ROOT, ScratchDirectory

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_audit as audit_mod  # noqa: E402
import beyin_v3_companion as companion_mod  # noqa: E402
import beyin_v3_hook as hook_mod  # noqa: E402
import beyin_v3_hygiene as hygiene_mod  # noqa: E402
import beyin_v3_index as index_settings  # noqa: E402
import beyin_v3_lint as lint_mod  # noqa: E402
import beyin_v3_notes as notes_mod  # noqa: E402
import beyin_v3_projections as projections  # noqa: E402
import beyin_v3_recap as recap_mod  # noqa: E402
import beyin_v3_retention as retention  # noqa: E402
import beyin_v3_sync as sync_mod  # noqa: E402
import beyin_v3_triage as triage_mod  # noqa: E402
import beyin_v3_web_inventory as inventory  # noqa: E402

SPEC = importlib.util.spec_from_file_location('excluded_dirs_entry', ROOT / 'scripts/beyin_entry.py')
entry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(entry)

WITHHELD_SUMMARY = projections.WITHHELD_SUMMARY
READ_BACK = 'read back through the index'
REFUSED = 'excluded from the index'


class EngineFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='beyin-exclude-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state = self.root / 'Synthetic Beyin Çalışma', self.root / 'runtime'
        self.vault.mkdir()
        self.state.mkdir()
        self.engine = self.new_engine()

    def new_engine(self):
        engine = sync_mod.SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(engine.store, 'close', lambda: None)())
        return engine

    def note(self, relative, body='Nebula calibration note.\n', **metadata):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        text = ('---\n' + json.dumps(metadata, ensure_ascii=False) + '\n---\n' if metadata else '') + body
        path.write_bytes(text.encode('utf-8'))
        return path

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
        """Sync, check that it succeeded, and return its report about the lists."""
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', 'the user chose these names: reported, not degraded')
        return result.get('index_exclusions')


class UserListTest(EngineFixture):
    def test_vendored_looking_names_stay_indexed_without_a_list(self):
        # A business vault keeps supplier notes under Vendor/ and meeting notes under External/.
        expected = ['Vendor/Acme Tedarik.md', 'External/Toplanti.md', 'isler/vendored/karar.md',
                    'Third_Party/Denetim.md', 'proje/3rdparty/SDL2/README.md', 'notlar/gercek.md']
        for relative in (*expected, 'proje/node_modules/pkg/README.md', 'proje/__pycache__/x.md'):
            self.note(relative)
        self.assertNotIn('index_exclusions', self.engine.sync(), 'without a list the sync output says nothing about it')
        self.assertEqual(self.sources(), sorted(expected))

    def test_listed_name_is_pruned_at_any_depth_and_case_as_a_whole_segment(self):
        self.config({'excluded_dirs': ['3rdParty', 'target']})
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        self.note('proje/3RDPARTY/lib/SECURITY.md', 'Nebula calibration vendored security.\n')
        self.note('proje/a/b/c/3rdparty/CONTRIBUTING.md', 'Nebula calibration vendored deep.\n')
        self.note('rust/target/debug/notes.md', 'Nebula calibration cargo tree.\n')
        # Only a whole path segment matches: a longer name or a file is not the listed directory.
        self.note('proje/3rdparty-notlari/karar.md', 'Nebula calibration own decision.\n')
        self.note('proje/my3rdparty/karar.md', 'Nebula calibration own decision two.\n')
        self.note('notlar/target.md', 'Nebula calibration note named like a directory.\n')
        # A vendored-looking name the user did not list stays indexed.
        self.note('Vendor/Acme Tedarik.md', 'Nebula calibration supplier.\n')
        report = self.synced()
        self.assertEqual(self.sources(), ['Vendor/Acme Tedarik.md', 'notlar/gercek.md', 'notlar/target.md',
                                          'proje/3rdparty-notlari/karar.md', 'proje/my3rdparty/karar.md'])
        self.assertEqual(report, {
            'excluded_dirs': ['3rdParty', 'target'], 'pruned': 3,
            'pruned_dirs': ['proje/3RDPARTY', 'proje/a/b/c/3rdparty', 'rust/target']})

    def test_unicode_form_and_turkish_case_match_on_both_sides(self):
        nfd = unicodedata.normalize('NFD', 'Önbellek Çıktısı')
        self.assertNotEqual(nfd, unicodedata.normalize('NFC', nfd))
        self.note(nfd + '/a.md', 'Nebula calibration decomposed folder.\n')
        self.note('Işık/b.md', 'Nebula calibration dotless capital.\n')
        self.note('İşler/c.md', 'Nebula calibration dotted capital.\n')
        self.note('Çıktı/d.md', 'Nebula calibration composed folder.\n')
        self.note('notlar/gercek.md', 'Nebula calibration real note.\n')
        # Typed in another case and, for the last one, decomposed.
        self.config({'excluded_dirs': ['önbellek çıktısı', 'ışık', 'işler', unicodedata.normalize('NFD', 'ÇIKTI')]})
        result = self.engine.sync()
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        self.assertEqual(result['index_exclusions']['pruned'], 4)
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
        def found(strict=True):
            context = self.engine.store.context_for('claude', 'zirkonvendored upstream shader', strict=strict)
            return [record['source'] for record in context['records']]

        self.note('notlar/gercek.md')
        self.note('proje/3rdparty/SDL2/README.md', 'Zirkonvendored upstream shader readme.\n', id='synthetic-readme')
        self.assertEqual(self.engine.sync()['indexed'], 2)
        self.assertEqual(found(), ['proje/3rdparty/SDL2/README.md'])
        self.config({'excluded_dirs': ['3rdparty']})
        result = self.engine.sync()
        self.assertEqual((result['indexed'], result['deleted']), (1, 1))
        self.assertEqual(self.sources(), ['notlar/gercek.md'])
        with self.engine.store._connect() as db:
            last = db.execute('SELECT event_type, record_id FROM events ORDER BY rowid DESC LIMIT 1').fetchone()
        self.assertEqual(tuple(last), ('delete', 'synthetic-readme'))
        self.assertEqual((found(), found(strict=False)), ([], []), 'gone from the passage path and the note-level path')
        self.config({'excluded_dirs': []})
        result = self.engine.sync()
        self.assertEqual((result['indexed'], result['deleted']), (2, 0))
        self.assertEqual(result['index_exclusions'], {'excluded_dirs': [], 'pruned': 0, 'pruned_dirs': []})
        self.assertEqual(found(), ['proje/3rdparty/SDL2/README.md'])
        (self.state / 'index.json').unlink()
        self.assertNotIn('index_exclusions', self.engine.sync())

    def test_a_new_source_under_a_listed_name_is_refused_before_it_is_written(self):
        # Without the refusal the file is written, never indexed, and the read-back reports a
        # projection conflict that does not name the cause.
        self.config({'excluded_dirs': ['Arşiv']})
        self.engine.sync()
        with self.assertRaisesRegex(ValueError, REFUSED):
            self.engine.note_create('knowledge/arşiv/yeni.md', 'Nebula calibration created note.')
        with self.assertRaisesRegex(ValueError, REFUSED):
            self.engine.task_create('tasks/ARŞİV/gorev.md', 'Nebula calibration task.',
                                    {'id': 'synthetic-task', 'status': 'active', 'owner': 'Synthetic Reviewer'})
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.vault / 'tasks').exists())
        created = self.engine.note_create('knowledge/yeni.md', 'Nebula calibration note.')
        self.assertEqual(created['status'], 'succeeded')

    def test_a_listed_built_in_name_prunes_nothing_and_receipts_keep_working(self):
        # The walk's own rule does not take RECE\u0130PTS for receipts; the list's Turkish folding would.
        # What the list prunes and what the receipt readers withhold must be one set, and receipts
        # cannot be in it, so a listed built-in name does nothing.
        turkish = 'RECE\u0130PTS/fis.md'
        listed = ['node_modules', 'receipts', '.venv', 'target']
        self.config({'excluded_dirs': listed})
        for relative in (turkish, 'notes/kaynak.md', 'proje/.venv/lib/README.md', 'proje/node_modules/pkg/README.md'):
            self.note(relative)
        self.assertEqual(self.synced(), {'excluded_dirs': listed, 'pruned': 0, 'pruned_dirs': []})
        self.assertEqual(self.engine.excluded_dir_keys, frozenset({'target'}))
        receipt = self.engine.receipt('synthetic-event-1', 'Nebula calibration receipt.', ['notes/kaynak.md'], 'codex')
        self.assertEqual(receipt['status'], 'succeeded')
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)
        self.assertEqual(self.sources(), [turkish, 'notes/kaynak.md'])


class RefusedConfigTest(EngineFixture):
    """A file that is not fully valid never breaks the sync and never widens it: every bare name it
    still lists is applied, and the reason is shown."""

    def setUp(self):
        super().setUp()
        self.note('notlar/gercek.md')
        self.note('proje/3rdparty/SDL2/README.md')

    def refused(self, reason, names=(), indexed=('notlar/gercek.md',)):
        report = self.synced()
        self.assertEqual(self.sources(), list(indexed))
        self.assertEqual(report['excluded_dirs'], list(names))
        self.assertIn(reason, report['error'])
        return report

    def test_a_file_that_names_nothing_readable_leaves_the_index_as_it_was(self):
        everything = ['notlar/gercek.md', 'proje/3rdparty/SDL2/README.md']
        oversized = json.dumps({'excluded_dirs': ['3rdparty']}).encode() + b' ' * 70000
        for value, reason in ((b'{not json', 'not valid JSON'), (b'\xff\xfe\x00broken', 'not valid JSON'),
                              (['3rdparty'], 'excluded_dirs'), ({'excluded_dirs': '3rdparty'}, 'excluded_dirs'),
                              ({'exclude_dirs': ['3rdparty']}, 'excluded_dirs'), (oversized, 'larger than')):
            with self.subTest(value=value[:40] if isinstance(value, bytes) else value):
                self.config(value)
                self.refused(reason, indexed=everything)
        (self.state / 'index.json').unlink()
        (self.state / 'index.json').mkdir()
        self.refused('regular file', indexed=everything)

    def test_one_bad_entry_leaves_the_others_applied(self):
        # 3rdparty is a valid entry and a real directory: the bad entry beside it must not put it back.
        for bad in ('../gizli', 'a/b', 'a\\b', '', ' 3rdparty ', '.', '..', 7, None, 'x' * 256, 'satir\nsonu'):
            with self.subTest(entry=bad):
                self.config({'excluded_dirs': ['3rdparty', bad]})
                self.assertEqual(self.refused('excluded_dirs', ['3rdparty'])['pruned_dirs'], ['proje/3rdparty'])
        # A newer schema still names directories: they stay out.
        self.config({'excluded_dirs': ['3rdparty'], 'schema': 2})
        self.refused('excluded_dirs', ['3rdparty'])

    def test_entry_count_is_capped(self):
        names = ['3rdparty'] + ['d%d' % i for i in range(64)]
        self.config({'excluded_dirs': names})
        self.refused('at most 64', names)
        self.config({'excluded_dirs': names[:64]})
        report = self.synced()
        self.assertEqual((report.get('error'), report['pruned_dirs']), (None, ['proje/3rdparty']))

    def test_symlinked_config(self):
        outside = self.root / 'outside.json'
        outside.write_bytes(json.dumps({'excluded_dirs': ['3rdparty']}).encode())
        try:
            (self.state / 'index.json').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available here')
        self.refused('regular file', indexed=['notlar/gercek.md', 'proje/3rdparty/SDL2/README.md'])

    def test_bom_written_by_windows_editors_is_read(self):
        self.config(b'\xef\xbb\xbf' + json.dumps({'excluded_dirs': ['3rdparty']}).encode())
        self.assertNotIn('error', self.synced())
        self.assertEqual(self.sources(), ['notlar/gercek.md'])

    def test_folders_read_back_through_the_index_cannot_be_excluded(self):
        # The command refuses them (SettingsFileTest); a hand-written file that lists one is reported
        # and still applied as written: the folder stays out until the user takes it off the list.
        self.note('🔮 850-Companion/Core.md')
        # The companion goes last: while a file is not valid, what an earlier sync kept out stays out.
        for name, kept in (('Knowledge', 2), ('TASKS', 2), ('notes', 2), ('🔮 850-Companion', 1)):
            with self.subTest(name=name):
                self.config({'excluded_dirs': ['3rdparty', name]})
                self.refused(READ_BACK, ['3rdparty', name], ['notlar/gercek.md', '🔮 850-Companion/Core.md'][:kept])
        with self.assertRaisesRegex(ValueError, REFUSED):
            self.engine.note_create('notes/yeni.md', 'Nebula calibration created note.')
        self.assertFalse((self.vault / 'notes/yeni.md').exists())

    def test_a_personalized_companion_folder_is_protected_too(self):
        self.note('Hafıza Echo/Core.md')
        self.config({'excluded_dirs': ['hafıza echo']})
        self.refused(READ_BACK, ['hafıza echo'], ['notlar/gercek.md', 'proje/3rdparty/SDL2/README.md'])
        with self.assertRaisesRegex(ValueError, READ_BACK):
            self.save(['vendor'])
        # Another top-level folder beside the companion is the user's to exclude.
        self.note('Vendor/Acme Tedarik.md')
        self.assertEqual(self.save(['vendor'], remove=['Hafıza Echo']), ['vendor'])
        report = self.synced()
        self.assertEqual((report.get('error'), report['pruned_dirs']), (None, ['Vendor']))


class ScopeNeverWidensTest(EngineFixture):
    """A list that stops being fully valid keeps out what it still names and what the last sync kept out."""

    def setUp(self):
        super().setUp()
        for relative in ('notlar/gercek.md', 'Hafıza Echo/Core.md', 'Muhasebe/hesap.md'):
            self.note(relative)

    def companion(self, state):
        parts = {'version': 1, 'parts': {'seed/companion': state}}
        (self.vault / '.beyin-parts.json').write_bytes(json.dumps(parts).encode())

    def test_switching_the_companion_back_on_keeps_the_other_exclusions(self):
        for name in ('off', 'broken parts file'):
            with self.subTest(name):
                self.companion('off')
                if name != 'off':  # cannot be read: the companion counts as off
                    broken = b'{"version": 1, "parts": {"seed/companion": "off",}}\n'
                    (self.vault / '.beyin-parts.json').write_bytes(broken)
                self.config({'excluded_dirs': ['Hafıza Echo', 'Muhasebe']})
                self.assertNotIn('error', self.synced(), 'while the companion is off both names are the user\'s')
                self.assertEqual(self.sources(), ['notlar/gercek.md'])
                self.companion('on')
                self.assertIn(READ_BACK, self.synced()['error'])
                self.assertEqual(self.sources(), ['notlar/gercek.md'], 'neither folder enters the index on its own')
                # The other readers see the same scope as the walk.
                keys = index_settings.exclusions(self.state, self.vault)[0]
                self.assertTrue({index_settings.dir_key('Muhasebe'), index_settings.dir_key('Hafıza Echo')} <= keys)
                (self.state / 'index.json').unlink()
                self.engine.sync()

    def test_the_companion_name_can_be_taken_off_the_list_again(self):
        self.companion('off')
        self.save(['Hafıza Echo', 'Muhasebe'])
        self.companion('on')
        with self.assertRaisesRegex(ValueError, READ_BACK):
            self.save(['target'])
        self.assertEqual(self.save(remove=['hafıza echo']), ['Muhasebe'])
        self.engine.sync()
        self.assertEqual(self.sources(), ['Hafıza Echo/Core.md', 'notlar/gercek.md'])

    def test_a_damaged_file_keeps_what_the_last_sync_kept_out(self):
        self.config({'excluded_dirs': ['Muhasebe']})
        self.engine.sync()
        key = index_settings.dir_key('Muhasebe')
        for damaged in (b'{not json', b'[]', {'excluded_dirs': ['Muhasebe/']}, {'exclude_dirs': ['Muhasebe']}):
            with self.subTest(damaged=damaged):
                self.config(damaged)
                report = self.synced()
                self.assertIn('error', report)
                self.assertEqual(report['kept'], [key])
                self.assertEqual(self.sources(), ['Hafıza Echo/Core.md', 'notlar/gercek.md'])
                self.assertIn(key, index_settings.exclusions(self.state, self.vault)[0])


class SettingsFileTest(EngineFixture):
    def test_save_adds_removes_and_keeps_the_first_spelling(self):
        self.assertEqual(index_settings.read(self.state, self.vault), ([], None, False))
        self.assertEqual(self.save(['3rdparty', 'Target']), ['3rdparty', 'Target'])
        self.assertEqual(self.save(['TARGET', unicodedata.normalize('NFD', 'Önbellek')]),
                         ['3rdparty', 'Target', 'Önbellek'])
        self.assertEqual(self.saved(), {'schema': 1, 'excluded_dirs': ['3rdparty', 'Target', 'Önbellek']})
        self.assertEqual(self.save(remove=['3RDPARTY', 'absent']), ['Target', 'Önbellek'])
        self.assertEqual(index_settings.read(self.state, self.vault), (['Target', 'Önbellek'], None, True))

    def test_a_refused_change_writes_nothing(self):
        self.save(['3rdparty'])
        before = (self.state / 'index.json').read_bytes(), sorted(path.name for path in self.state.iterdir())
        for names in (['notes'], ['knowledge'], ['tasks'], ['🔮 850-Companion'], ['a/b'], ['..'], [''],
                      ['d%d' % i for i in range(64)]):
            with self.subTest(names=names[:2]), self.assertRaises(ValueError):
                self.save(names)
        after = (self.state / 'index.json').read_bytes(), sorted(path.name for path in self.state.iterdir())
        self.assertEqual(after, before, 'no temporary file is left')

    def test_a_first_change_creates_the_state_folder(self):
        self.state = self.root / 'new-state'
        self.assertEqual(self.save(['3rdparty']), ['3rdparty'])
        self.assertEqual([path.name for path in self.state.iterdir()], ['index.json'])
        self.config(b'[]')  # and no sync yet whose names could be kept
        report = self.doctor()
        self.assertEqual((report['status'], report['excluded_dirs']), ('invalid', []))
        self.assertNotIn('kept', report)


class HintTest(EngineFixture):
    """What doctor points at: trees that look vendored, and archive folders with notes that still count as active."""

    def test_only_trees_with_upstream_documents_are_pointed_at(self):
        sources = ['Vendor/Acme Tedarik.md', 'Vendor/Sozlesmeler/2026.md', 'External/Toplanti.md',  # notes folders
                   'proje/3rdparty/SDL2/README.md', 'proje/3rdparty/SDL2/SECURITY.md', 'proje/3rdparty/SDL2/docs/x.md',
                   'go/Vendor/pkg/CHANGELOG.md', 'notlar/vendor.md', 'notlar/gercek.md']
        self.assertEqual(index_settings.vendored_hint(sources), {
            'notes': 4, 'dirs': [{'dir': 'proje/3rdparty', 'notes': 3}, {'dir': 'go/Vendor', 'notes': 1}],
            'names': ['3rdparty', 'Vendor'], 'truncated': False})
        self.assertIsNone(index_settings.vendored_hint(sources[:3] + sources[-2:]))

    def test_doctor_leaves_out_vendored_trees_the_list_already_covers(self):
        sources = ['proje/3rdparty/SDL2/README.md', 'go/vendor/pkg/README.md']
        self.assertEqual(self.doctor(sources)['vendored_hint']['names'], ['3rdparty', 'vendor'])
        self.config({'excluded_dirs': ['3RDPARTY']})
        report = self.doctor(sources)
        self.assertEqual((report['status'], report['excluded_dirs']), ('active', ['3RDPARTY']))
        self.assertEqual(report['vendored_hint']['names'], ['vendor'])
        self.config({'excluded_dirs': ['3rdparty', 'vendor']})
        self.assertNotIn('vendored_hint', self.doctor(sources))
        self.config(b'[]')
        report = self.doctor(sources)
        self.assertEqual((report['status'], report['excluded_dirs']), ('invalid', []))
        self.assertIn('error', report)

    def test_unretired_notes_under_archive_directories_are_pointed_at(self):
        retired = [
            {'source': '📦 900-Archive/arsivlenmis.md', 'status': 'archived'},
            {'source': '📦 900-Archive/emekli.md', 'status': 'retired'},
            {'source': '📦 900-Archive/iki.md', 'status': 'superseded'},
            {'source': 'arsiv/gecmis.md', 'status': 'eski'},
            {'source': 'knowledge/canli.md', 'status': 'active'},  # not in an archive folder
        ]
        self.assertEqual(index_settings.archive_hint(retired + [
            {'source': '📦 900-Archive/eski-arac.md'},  # no status -> active
            {'source': '📦 900-Archive/tamamlanan.md', 'status': 'completed'},
            {'source': '📦 900-Archive/terk-edilen.md', 'status': 'abandoned'},
            {'source': '📦 900-Archive/sub/derin.md', 'status': 'active'},
            {'source': 'archive/legacy.md', 'status': 'waiting'},
        ]), {
            'notes': 5,
            'dirs': [{'dir': '📦 900-Archive', 'notes': 4}, {'dir': 'archive', 'notes': 1}],
            'names': ['archive', '📦 900-Archive'],
            'truncated': False,
        })
        self.assertIsNone(index_settings.archive_hint(retired))
        self.assertIsNone(index_settings.archive_hint([]))

    def test_private_notes_under_archive_directories_are_not_pointed_at(self):
        # Private notes never reach automatic context, so there is nothing to retire or exclude. Rows
        # written before #963 can hold `visibility: internal` next to a privacy flag, tag or other key.
        folder = '📦 900-Archive/'
        private = [
            # What companion-compact writes for its monthly archives.
            {'source': '🔮 850-Companion/Arşiv/Threads-2026-11.md', 'kind': 'note', 'visibility': 'private',
             'title': 'Threads.md arşivi 2026-11'},
            {'source': folder + 'gizli.md', 'visibility': 'private', 'status': 'active'},
            {'source': folder + 'guncel.md', 'visibility': 'private'},
            {'source': folder + 'bayrak.md', 'visibility': 'internal', 'private': True},
            {'source': folder + 'evet.md', 'visibility': 'internal', 'gizli': 'evet'},
            {'source': folder + 'etiket.md', 'visibility': 'internal', 'tags': ['private']},
            {'source': folder + 'anahtar.md', 'visibility': 'internal', 'Visibility': 'Private'},
            {'source': folder + 'emekli.md', 'visibility': 'internal', 'status': 'archived'},
            {'source': folder + 'eski.md', 'visibility': 'public', 'status': 'superseded'},
        ]
        shown = [
            {'source': folder + 'acik.md', 'visibility': 'internal'},
            {'source': folder + 'varsayilan.md'},
            {'source': folder + 'hayir.md', 'visibility': 'internal', 'private': 'hayır'},  # explicit no
            {'source': 'archive/kamu.md', 'visibility': 'public'},
        ]
        self.assertIsNone(index_settings.archive_hint(private))
        self.assertNotIn('archive_hint', self.doctor(records=private))
        dirs = [{'dir': '📦 900-Archive', 'notes': 3}, {'dir': 'archive', 'notes': 1}]
        self.assertEqual(index_settings.archive_hint(private + shown)['dirs'], dirs)
        self.assertEqual(self.doctor(records=private + shown)['archive_hint']['dirs'], dirs)

    def test_paths_without_records_count_unless_they_say_retired(self):
        self.assertEqual(index_settings.archive_hint(['📦 900-Archive/a.md', 'notes/b.md'])['notes'], 1)
        pairs = [('📦 900-Archive/a.md', True), ('📦 900-Archive/b.md', False), ('archive/c.md',)]
        self.assertEqual(index_settings.archive_hint(pairs)['notes'], 2)
        self.assertEqual(self.doctor(['📦 900-Archive/a.md', 'archive/b.md'])['archive_hint']['notes'], 2)

    def test_doctor_leaves_out_archives_the_list_already_covers(self):
        forms = {'records': [{'source': '📦 900-Archive/not1.md'}, {'source': 'archive/not2.md'}, {'source': None}],
                 'pairs': [('📦 900-Archive/not1.md', False), ['archive/not2.md', False],
                           ('archive/retired.md', True), ()]}
        for listed, names in (([], ['archive', '📦 900-Archive']), (['📦 900-Archive'], ['archive']),
                              (['📦 900-Archive', 'archive'], None)):
            self.config({'excluded_dirs': listed})
            for form, records in forms.items():
                with self.subTest(form=form, listed=listed):
                    hint = self.doctor(records=records).get('archive_hint')
                    self.assertEqual(hint and (hint['names'], hint['notes']), names and (names, len(names)))

    def test_doctor_tells_the_user_what_to_do_about_an_archive(self):
        hint = {'notes': 4, 'dirs': [{'dir': '📦 900-Archive', 'notes': 4}], 'names': ['📦 900-Archive'],
                'truncated': False}
        human = entry.human_result({'status': 'observed_metadata', 'index_exclusions': {
            'file': 'index.json', 'excluded_dirs': [], 'status': 'none', 'archive_hint': hint}}, 'doctor')
        self.assertIn('4 not indeksli (📦 900-Archive: 4).', human)
        self.assertIn("'--index-exclude-dir=📦 900-Archive'", human)
        self.assertIn('status: archived', human)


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
        # Callers of exclusions() read two values; the root names come from the report.
        keys, report = index_settings.exclusions(self.state, self.vault)
        self.assertEqual((keys, report['excluded_dirs'], report['root_excluded_dirs']), (frozenset(), [], ['tmp']))
        self.assertEqual(index_settings.root_keys(report), frozenset({'tmp'}))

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
        self.assertEqual(len(index_settings.check_root({'root_excluded_dirs': names[:64]}, self.vault)), 64)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            index_settings.check_root({'root_excluded_dirs': names}, self.vault)
        with self.assertRaisesRegex(ValueError, 'at most 64'):
            self.save(root_add=names)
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
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, reason):
                    index_settings.check_root({'root_excluded_dirs': [name]}, self.vault)
                with self.assertRaisesRegex(ValueError, reason):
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
        with self.assertRaisesRegex(ValueError, named):
            self.engine.note_create('tmp/yeni.md', 'Nebula calibration note.')
        with self.assertRaisesRegex(ValueError, named):
            self.engine.note_create('TMP/alt/yeni.md', 'Nebula calibration nested note under root tmp.')
        self.assertFalse((self.vault / 'tmp').exists())

        # A nested directory with the same name is not excluded.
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
    """A damaged file never drops the other list, and what the last sync kept out stays out."""

    def setUp(self):
        super().setUp()
        for relative in ('Wallet/hesap.md', 'tmp/kopya.md', 'proje/tmp/derin.md', 'notlar/gercek.md'):
            self.note(relative)

    def test_an_invalid_root_list_never_drops_the_other_one(self):
        self.save(('Wallet',))
        for payload in (b'{not json', b'[]', {'schema': 1, 'root_excluded_dirs': 'tmp'},
                        {'schema': 1, 'root_excluded_dirs': ['tmp', 'a/b']},
                        {'schema': 2, 'root_excluded_dirs': ['tmp']}):
            with self.subTest(payload=payload):
                self.config(payload, 'index-root.json')
                report = self.synced()
                self.assertNotIn('Wallet/hesap.md', self.sources())
                self.assertEqual(report['excluded_dirs'], ['Wallet'])
                self.assertIn('root_error', report)
                self.assertIn('error', report)

    def test_an_unknown_key_in_index_json_keeps_its_names(self):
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
                    # Indexed only when nothing readable or applied names Wallet at every depth.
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
            # Without a failure each name ends on its new list only.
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
                with self.assertRaisesRegex(ValueError, 'fix or remove it first'):
                    self.save(**own)
                self.assertEqual((self.state / damaged).read_bytes(), b'{not json')
                self.save(**other)
                (self.state / damaged).unlink()
        self.assertEqual(index_settings.read(self.state, self.vault)[0], ['Wallet'])


class RootDoctorTest(EngineFixture):
    def test_doctor_status_is_active_when_only_root_excluded_dirs_is_non_empty(self):
        self.assertEqual(self.doctor()['status'], 'none')
        self.save(root_add=('tmp',))
        self.assertFalse((self.state / 'index.json').exists())

        report = self.doctor()
        self.assertEqual(report['status'], 'active')
        self.assertEqual(report['excluded_dirs'], [])
        self.assertEqual(report['root_excluded_dirs'], ['tmp'])
        self.assertEqual(report['root_file'], 'index-root.json')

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
    """The fast walk over an unchanged vault gives what a full scan gives, and stops when a list changed."""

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

        # A change to the depth list alone is noticed the same way.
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
        # The root level is pruned before the changed note below it sends the walk back to a full scan.
        self.note('a-notlar/yeni.md', id='new')
        report = self.synced()
        self.assertEqual((report['pruned'], report['pruned_dirs']), (1, ['tmp']))


class OtherReadersTest(EngineFixture):
    """Every scanner that honours excluded_dirs also honours the root list, and only at the root."""

    def exclude(self, *names):
        self.save(root_add=names)

    def test_human_lines_name_each_file_and_count_skipped_folders_once(self):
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
    """What a root exclusion that no sync has applied yet, or no longer applies, means for receipts."""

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

    def test_every_file_type_and_spelling_under_an_excluded_folder_is_hidden(self):
        # Nothing indexed says whether a file there is private: a script can describe the same work as a note.
        # Outside the tree, or a file merely named like the folder, is not below it.
        alias = unicodedata.normalize('NFD', 'ARÇLAR-i-ı')
        for name, below, beside in (
                ('araclar',
                 ['araclar/arac.py', 'araclar/not.md', 'araclar/NOT.MD', 'araclar/veri.json', 'ARACLAR/alt/arac.sh'],
                 ['notlar/arac.py', 'notlar/not.md', 'araclar.md', 'notlar/araclar']),
                ('Arçlar-İ-I', [alias + '/NOT.MD', alias + '/ARAC.PY', alias + '\\veri.json'], [])):
            with self.subTest(name=name):
                db = sqlite3.connect(':memory:')
                self.addCleanup(db.close)
                db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)')
                if beside:  # without them it is a database that holds receipts only
                    db.execute('CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
                    db.execute('CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL)')
                row = projections.EXCLUDED_DIRS_ROW, json.dumps([index_settings.dir_key(name)])
                db.execute('INSERT INTO metadata VALUES (?,?)', row)
                self.assertEqual(projections._hidden_ref_sources(db, below + beside), set(below))


if __name__ == '__main__':
    unittest.main()
