"""skill-import --expect-sha256, the import record (.beyin-imports.json), drift and the size bounds.

docs/v3/DIS-PARCALAR.md, "Sabitleme ve köken kaydı". The folder is hostile input: a pin that does
not match writes nothing, the record holds what was really written, never package content, and is
never overwritten when this version cannot read it; the plan and drift only read.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import unicodedata
import unittest
from unittest import mock

from v3_imports_plan_test import (PORTABLE_MARK, POSIX, ROOT, TEXT_MARK, Base, imports, parts, skill_md, skills,
                                  strings, tree, write)
from v3_package_helpers import INSTALLER, inherited_env, isolated_env, run_python

SOURCE_CLI = ROOT / 'scripts/beyin_v3.py'
WHEN = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')
SKILL_ROOTS = ('.agents/skills', '.claude/skills', '.kiro/skills')


def record(vault):
    return json.loads((Path(vault) / imports.RECORD).read_text(encoding='ascii'))


def hidden(text):
    return any(unicodedata.category(ch) in ('Cc', 'Cf') for ch in text)


def listing(folder):
    """The record's file list, computed again from what is in the vault."""
    found = []
    # Ordered by the bytes of the relative POSIX path, as the record is: sorted() on Windows paths
    # folds case, which would put SKILL.md after b.md.
    for path in sorted(Path(folder).rglob('*'), key=lambda path: path.relative_to(folder).as_posix().encode()):
        if path.is_file():
            data = path.read_bytes()
            found.append({'path': imports._escape(path.relative_to(folder).as_posix())[0], 'size': len(data),
                          'sha256': hashlib.sha256(data).hexdigest()})
    return found


class Fixture(Base):
    def package(self, label='ornek', extra=None):
        return write(self.base / label, {'SKILL.md': skill_md(label), 'notlar/a.txt': 'a', 'b.md': TEXT_MARK,
                                         **(extra or {})})

    def snapshot(self, *roots):
        return tuple(tree(root) for root in roots)

    def no_stage_left(self, vault):
        for root in ('.agents', '.claude', '.kiro'):
            backups = vault / root / '.skill-backups'
            self.assertEqual([p.name for p in backups.iterdir() if p.name.startswith('.v3-skill-')]
                             if backups.is_dir() else [], [])


class PinTest(Fixture):
    """A, B, C and I: a matching pin imports and records the written bytes; anything else writes nothing."""

    def test_matching_digest_imports_and_records_the_written_bytes(self):
        source = self.package()
        vault, state = self.fresh('pin')
        plan = imports.review(source, vault=vault)
        self.assertEqual((plan['importable'], plan['writes'][-1], plan['imported']), (True, imports.RECORD, None))
        result = skills.import_skill(vault, state, source, expect_sha256=plan['tree_sha256'].upper(),
                                     origin='ornek depo, 1.2 sürümü')
        self.assertEqual(result['imported'], {'name': 'ornek', 'tree_sha256': plan['tree_sha256'], 'pinned': True,
                                              'record': imports.RECORD})
        data = record(vault)
        self.assertEqual((data['version'], data['names_are_untrusted'], list(data['imports'])), (1, True, ['ornek']))
        entry = data['imports']['ornek']
        target = vault / '.agents/skills/ornek'
        self.assertEqual(entry['tree_sha256'], imports.scan(target)['digest'])  # recomputed from the vault
        self.assertEqual(entry['tree_sha256'], plan['tree_sha256'])
        self.assertEqual(entry['files'], listing(target))
        self.assertEqual(entry['source'], {'folder': 'ornek', 'origin': 'ornek depo, 1.2 sürümü'})
        self.assertEqual((entry['name'], entry['pinned']), ('ornek', True))
        self.assertRegex(entry['imported_at'], WHEN)
        text = (vault / imports.RECORD).read_text(encoding='ascii')
        self.assertNotIn(TEXT_MARK, text)
        self.assertNotIn(str(self.base.name), text)  # no local path, only the folder's last name
        self.assertEqual(parts.owners(imports.RECORD), ['core/runtime'])

    def test_without_flags_the_import_writes_what_it_wrote_before(self):
        source = self.package()
        vault, state = self.fresh('yeni')
        old_vault, old_state = self.fresh('eski')
        result = skills.import_skill(vault, state, source)
        # The import before this slice: the same sync with no pin and no record.
        old = skills._sync_skills(old_vault, old_state, None, skill_import=(source.resolve(), 'ornek', None))
        self.assertEqual({key: value for key, value in result.items() if key != 'imported'}, old)
        written = tree(vault)
        self.assertEqual(set(written) - set(tree(old_vault)), {imports.RECORD})
        self.assertEqual({key: value for key, value in written.items() if key != imports.RECORD}, tree(old_vault))
        for folder in (state, old_state):  # the mirror's baseline is its own digest, unchanged by this slice
            with contextlib.closing(sqlite3.connect(folder / 'skills.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT name, hash FROM skills').fetchall(),
                                 [('ornek', skills._tree(vault / '.agents/skills/ornek', vault))])
        self.assertEqual(record(vault)['imports']['ornek']['tree_sha256'], imports.scan(source)['digest'])
        self.assertIs(record(vault)['imports']['ornek']['pinned'], False)

    def test_mismatch_writes_nothing(self):
        vault, state = self.fresh('ret')
        skills.import_skill(vault, state, self.package('onceki'))  # a vault with a record and a state folder
        source = self.package()
        digest = imports.review(source, vault=vault)['tree_sha256']
        before = self.snapshot(vault, state, source)
        cases = ['0' * 64, digest[:-1], digest + '0', 'g' * 64, ' ' + digest[1:], digest[:-1] + '\n', '',
                 'İ' * 64, '‮' + digest[1:]]
        for value in cases:
            with self.subTest(repr(value)):
                with self.assertRaises(ValueError) as raised:
                    skills.import_skill(vault, state, source, expect_sha256=value)
                if value:
                    self.assertNotIn(value.strip(), str(raised.exception))
                self.assertEqual(self.snapshot(vault, state, source), before)
        # Changed between the review and the import: refused before anything is written.
        (source / 'notlar/a.txt').write_text('degisti', encoding='utf-8')
        before = self.snapshot(vault, state, source)
        with self.assertRaisesRegex(ValueError, 'does not match --expect-sha256; nothing was written'):
            skills.import_skill(vault, state, source, expect_sha256=digest)
        self.assertEqual(self.snapshot(vault, state, source), before)
        # A first import into an empty vault: not even the state folder is made.
        empty, missing = self.fresh('bos')
        with self.assertRaises(ValueError):
            skills.import_skill(empty, missing, source, expect_sha256=digest)
        self.assertEqual((os.listdir(empty), missing.exists()), ([], False))

    def test_a_folder_changed_during_the_import_is_refused_by_the_copied_bytes(self):
        """The pin is checked against the bytes in the vault's stage, after the copy, before the rename."""
        real_scan, real_tree = imports.scan, skills._tree
        for pinned in (True, False):
            with self.subTest(pinned=pinned):
                source = self.package('yaris' + str(pinned))
                vault, state = self.fresh('yaris' + str(pinned))
                digest = imports.review(source, vault=vault)['tree_sha256']
                changed = source / 'notlar/a.txt'
                seen = []

                def swap_after_check(folder, bounded=True):
                    found = real_scan(folder, bounded)
                    if Path(folder) == source.resolve():  # the source passed its check; now it changes
                        changed.write_text('sonradan', encoding='utf-8')
                    return found

                def restore_after_copy(path, root):
                    found = real_tree(path, root)
                    seen.append(Path(path))
                    # The copy compared itself with the changed source; the source now looks reviewed again,
                    # so only the bytes in the stage can tell.
                    if pinned and seen.count(source.resolve()) == 2:
                        changed.write_text('a', encoding='utf-8')
                    return found

                with mock.patch.object(imports, 'scan', side_effect=swap_after_check), \
                        mock.patch.object(skills, '_tree', side_effect=restore_after_copy):
                    if pinned:
                        with self.assertRaisesRegex(ValueError, 'changed during import and no longer matches'):
                            skills.import_skill(vault, state, source, expect_sha256=digest)
                    else:
                        skills.import_skill(vault, state, source)
                name = source.name
                if pinned:
                    for root in SKILL_ROOTS:
                        self.assertFalse(os.path.lexists(vault / root / name), root)
                    self.assertFalse((vault / imports.RECORD).exists())
                else:  # unpinned, the record still tells the truth: the changed bytes that were written
                    entry = record(vault)['imports'][name]
                    self.assertEqual(entry['tree_sha256'], imports.scan(vault / '.agents/skills' / name)['digest'])
                    self.assertNotEqual(entry['tree_sha256'], digest)
                self.no_stage_left(vault)


class DigestFramingTest(Fixture):
    """K1 and D2: one file's bytes can never read as the next entry; folders count, mode bits do not."""

    def test_content_cannot_carry_the_next_file(self):
        tail = b'#!/bin/sh\necho calistim\n'
        reviewed = write(self.base / 'incelenen', {'SKILL.md': skill_md().encode() + b'scripts/run.sh\0' + tail})
        offered = write(self.base / 'sunulan', {'SKILL.md': skill_md(), 'scripts/run.sh': tail})
        if POSIX:
            os.chmod(offered / 'scripts/run.sh', 0o755)
        digest = imports.review(reviewed)['tree_sha256']
        self.assertNotEqual(imports.review(offered)['tree_sha256'], digest)
        vault, state = self.fresh('cakisma')
        with self.assertRaisesRegex(ValueError, 'does not match --expect-sha256'):
            skills.import_skill(vault, state, offered, name='incelenen', expect_sha256=digest)
        self.assertEqual((os.listdir(vault), state.exists()), ([], False))

    def test_the_digest_is_the_documented_format(self):
        """A known answer, built here from docs/v3/DIS-PARCALAR.md alone: a digest someone published keeps
        meaning the same tree. Every field is length-prefixed; a folder has no size and no content."""
        body = skill_md().encode()
        folder = write(self.base / 'bilinen', {'SKILL.md': body, 'alt/veri.bin': b'\x00\x01'})
        (folder / 'bos').mkdir()

        def entry(kind, path, content=None):
            label = path.encode()
            framed = kind + len(label).to_bytes(8, 'big') + label
            return framed if content is None else (
                framed + len(content).to_bytes(8, 'big') + hashlib.sha256(content).digest())

        expected = hashlib.sha256(b'beyin-tree-v2\0' + entry(b'F', 'SKILL.md', body) + entry(b'D', 'alt') +
                                  entry(b'F', 'alt/veri.bin', b'\x00\x01') + entry(b'D', 'bos')).hexdigest()
        self.assertEqual(imports.scan(folder)['digest'], expected)
        self.assertEqual(imports.review(folder)['tree_sha256'], expected)

    def test_a_folder_name_cannot_carry_the_next_entry(self):
        # Without the length before each path, one empty folder "aDb" would read as the folders "a" and "b".
        one = write(self.base / 'tek', {'SKILL.md': skill_md()})
        (one / 'aDb').mkdir()
        two = write(self.base / 'iki', {'SKILL.md': skill_md()})
        (two / 'a').mkdir()
        (two / 'b').mkdir()
        self.assertNotEqual(imports.scan(one)['digest'], imports.scan(two)['digest'])

    def test_folders_count_and_mode_bits_do_not(self):
        plain = write(self.base / 'duz', {'SKILL.md': skill_md(), 'tool': 'x'})
        with_folder = write(self.base / 'klasorlu', {'SKILL.md': skill_md(), 'tool': 'x'})
        (with_folder / 'hooks').mkdir()
        self.assertNotEqual(imports.scan(plain)['digest'], imports.scan(with_folder)['digest'])
        # A known limit, by decision: the digest pins paths and bytes. The execute bit is a finding of the
        # review, not part of the pin; it differs by platform (Windows derives it from the extension).
        run = write(self.base / 'calisir', {'SKILL.md': skill_md(), 'tool': 'x'})
        if POSIX:
            os.chmod(run / 'tool', 0o755)
        self.assertEqual(imports.scan(plain)['digest'], imports.scan(run)['digest'])
        # Renamed: the digest of a folder is not the one of the folder named differently inside.
        self.assertNotEqual(imports.scan(plain)['digest'],
                            imports.scan(write(self.base / 'adli', {'SKILL.md': skill_md(), 'tool2': 'x'}))['digest'])

    def test_the_copy_is_held_to_the_bounds_and_to_a_digest(self):
        """D5 (M06, M21): a folder that grows past a bound after its check, or a copy that cannot be
        digested, is refused even unpinned; nothing reaches the skill roots."""
        real_scan = imports.scan
        source = self.package('buyuyen')

        def grow_after_check(folder, bounded=True):
            found = real_scan(folder, bounded)
            if Path(folder) == source.resolve():
                write(source, {'ek%02d.txt' % i: 'x' for i in range(10)})
            return found

        def no_digest_for_the_copy(folder, bounded=True):
            found = real_scan(folder, bounded)
            return found if Path(folder) == source.resolve() else {**found, 'digest': None}

        for label, fake, bounds in (('grows', grow_after_check, {'MAX_ENTRIES': 8}),
                                    ('no-digest', no_digest_for_the_copy, {})):
            with self.subTest(label):
                vault, state = self.fresh('kopya-' + label)
                with mock.patch.multiple(imports, **bounds) if bounds else contextlib.nullcontext(), \
                        mock.patch.object(imports, 'scan', side_effect=fake):
                    with self.assertRaisesRegex(ValueError, 'changed during import; nothing was imported'):
                        skills.import_skill(vault, state, source)
                for root in SKILL_ROOTS:
                    self.assertFalse(os.path.lexists(vault / root / 'buyuyen'), root)
                self.assertFalse((vault / imports.RECORD).exists())
                self.no_stage_left(vault)


class RecordFileTest(Fixture):
    """C: atomic, forward compatible, never overwritten when unreadable; a failure leaves no half import."""

    def test_a_damaged_or_newer_record_is_never_overwritten(self):
        source = self.package()
        contents = [b'not json', b'[]', b'{"version": 2, "imports": {}}', b'{"version": 1, "imports": []}',
                    b'{"version": true, "imports": {}}', b'{"imports": {}}', b'\xff\xfe', b'',
                    # N4: a repeated key would be dropped by a rewrite, so such a record is not one this version knows.
                    b'{"version": 1, "version": 1, "imports": {}}',
                    b'{"version": 1, "imports": {"a": {"pinned": true}, "a": {}}}']
        cases = [(content, None) for content in contents] + [(None, 'folder')]
        if POSIX:
            cases.append((None, 'link'))
        for content, kind in cases:
            with self.subTest(content=content, kind=kind):
                vault, state = self.fresh('bozuk' + str(len(os.listdir(self.base))))
                path = vault / imports.RECORD
                if kind == 'folder':
                    write(vault, {imports.RECORD + '/x': 'x'})
                elif kind == 'link':
                    good = write(self.base / ('dis' + str(len(os.listdir(self.base)))),
                                 {'r.json': '{"version": 1, "imports": {}}'})
                    path.symlink_to(good / 'r.json')
                else:
                    path.write_bytes(content)
                before = self.snapshot(vault, state, source)
                plan = imports.review(source, vault=vault)
                self.assertIs(plan['importable'], False)
                self.assertIn({'code': 'import_record', 'path': imports.RECORD}, plan['findings'])
                self.assertEqual((plan['writes'], plan['imported']), ([], None))
                with self.assertRaisesRegex(ValueError, 'damaged or from a newer version|cannot be read'):
                    skills.import_skill(vault, state, source)
                self.assertEqual(self.snapshot(vault, state, source), before)
                self.assertIsNone(imports.drift(vault, 'ornek'))

    def test_the_record_has_a_size_bound_the_writer_keeps(self):
        """D4: the writer never writes a record its reader would refuse; both say it is the size."""
        self.assertEqual(imports.MAX_RECORD_BYTES, 8 * 1024 * 1024)
        vault, state = self.fresh('tavan')
        skills.import_skill(vault, state, self.package('ilk'))
        size = (vault / imports.RECORD).stat().st_size
        source = self.package('ikinci')
        with mock.patch.object(imports, 'MAX_RECORD_BYTES', imports.ORIGIN_RESERVE + size + 10):
            plan = imports.review(source, vault=vault)
            self.assertIs(plan['importable'], False)
            self.assertIn({'code': 'import_record_full', 'path': imports.RECORD}, plan['findings'])
            before = self.snapshot(vault, state, source)
            with self.assertRaisesRegex(ValueError, 'grow past .*nothing was written'):
                skills.import_skill(vault, state, source)
            self.assertEqual(self.snapshot(vault, state, source), before)
        with mock.patch.object(imports, 'MAX_RECORD_BYTES', size - 1):
            with self.assertRaisesRegex(ValueError, 'larger than'):
                imports.read_record(vault)

    def test_the_first_import_is_held_to_the_record_bound_too(self):
        """With no record yet the plan asks the same question as the import: both refuse, nothing is written."""
        vault, state = self.fresh('ilk-tavan')
        source = self.package('sigmaz')
        with mock.patch.object(imports, 'MAX_RECORD_BYTES', imports.ORIGIN_RESERVE + 50):
            plan = imports.review(source, vault=vault)
            self.assertIs(plan['importable'], False)
            self.assertIn({'code': 'import_record_full', 'path': imports.RECORD}, plan['findings'])
            before = self.snapshot(vault, state, source)
            with self.assertRaisesRegex(ValueError, 'grow past .*nothing was written'):
                skills.import_skill(vault, state, source)
            self.assertEqual(self.snapshot(vault, state, source), before)

    def test_the_bound_is_asked_again_under_the_lock(self):
        """A record that grew after the first check (another import, a sync from another machine) is not
        overgrown: the writer asks once more with the bytes it is about to replace."""
        vault, state = self.fresh('kilit-tavan')
        source = self.package('gec')
        real, calls = imports.record_fits, []

        def first_yes(*args):
            calls.append(args)
            return True if len(calls) == 1 else real(*args)

        with mock.patch.object(imports, 'MAX_RECORD_BYTES', imports.ORIGIN_RESERVE + 50), \
                mock.patch.object(imports, 'record_fits', first_yes):
            with self.assertRaisesRegex(ValueError, 'grow past .*nothing was imported'):
                skills.import_skill(vault, state, source)
        self.assertEqual(len(calls), 2)
        self.assertFalse((vault / imports.RECORD).exists())
        self.assertFalse((vault / '.agents/skills/gec').exists())
        self.no_stage_left(vault)

    def test_long_text_in_the_record_is_cut_before_it_is_escaped(self):
        """D3 and M18: a tampered record cannot make the plan process megabytes, nor show them."""
        vault = self.fresh('uzun')[0]
        (vault / imports.RECORD).write_text(json.dumps({'version': 1, 'imports': {'ornek': {
            'imported_at': 'A' * 10 ** 6, 'files': [{'path': 'B' * 10 ** 6, 'sha256': 'x'},
                                                    # visible escapes only: long, yet nothing in it needs escaping
                                                    {'path': '\\u200b' * 60, 'sha256': 'x'}]}}}), encoding='utf-8')
        seen = []
        real = imports._escape

        def measured(text):
            seen.append(len(text))
            return real(text)

        with mock.patch.object(imports, '_escape', side_effect=measured):
            plan = imports.review(self.package(), vault=vault)
        self.assertLessEqual(max(seen), 2 * imports.MAX_PATH_CHARS)
        self.assertLessEqual(len(plan['imported']['imported_at']), imports.MAX_PATH_CHARS + 3)
        self.assertEqual(len(plan['imported']['files_removed']), 2)
        for path in plan['imported']['files_removed']:
            self.assertLessEqual(len(path), imports.MAX_PATH_CHARS + 3)

    def test_unknown_fields_and_entries_are_kept(self):
        vault, state = self.fresh('ileri')
        future = {'version': 1, 'gelecek': {'alan': [1, 2]}, 'imports': {
            'baska': {'yeni_alan': True, 'tree_sha256': 'x'}, 'garip': 5}}
        (vault / imports.RECORD).write_text(json.dumps(future), encoding='utf-8')
        skills.import_skill(vault, state, self.package())
        data = record(vault)
        self.assertEqual((data['gelecek'], data['imports']['baska'], data['imports']['garip']),
                         (future['gelecek'], future['imports']['baska'], 5))
        self.assertEqual(set(data['imports']), {'baska', 'garip', 'ornek'})

    def test_a_record_that_cannot_be_written_leaves_no_skill(self):
        vault, state = self.fresh('yazilamaz')
        skills.import_skill(vault, state, self.package('onceki'))
        before = (vault / imports.RECORD).read_bytes()
        with mock.patch('os.replace', side_effect=OSError(28, 'no space')):
            with self.assertRaises(OSError):
                skills.import_skill(vault, state, self.package())
        self.assertEqual((vault / imports.RECORD).read_bytes(), before)
        for root in SKILL_ROOTS:
            self.assertFalse(os.path.lexists(vault / root / 'ornek'), root)
        self.assertEqual([name for name in os.listdir(vault) if name.startswith('.beyin-imports-')], [])
        self.no_stage_left(vault)
        with contextlib.closing(sqlite3.connect(state / 'skills.sqlite3')) as db:
            self.assertEqual([row[0] for row in db.execute('SELECT name FROM skills')], ['onceki'])

    def test_a_failed_rename_puts_the_record_back(self):
        real = Path.rename

        def fail_into_place(path, target):
            if Path(target).name == 'ornek' and Path(target).parent.name == 'skills':
                raise OSError(13, 'denied')
            return real(path, target)

        for existing in (False, True):
            with self.subTest(existing=existing):
                vault, state = self.fresh('ad' + str(existing))
                if existing:
                    skills.import_skill(vault, state, self.package('onceki' + str(existing)))
                before = (vault / imports.RECORD).read_bytes() if existing else None
                with mock.patch.object(Path, 'rename', fail_into_place), self.assertRaises(OSError):
                    skills.import_skill(vault, state, self.package())
                self.assertEqual((vault / imports.RECORD).read_bytes() if existing else
                                 os.path.lexists(vault / imports.RECORD), before if existing else False)
                self.no_stage_left(vault)
        # If putting it back fails too, the error says so instead of hiding a record without its skill.
        real_write = skills._write_atomic
        calls = []

        def write_once(path, data):
            calls.append(path)
            if len(calls) > 1:
                raise OSError(28, 'no space')
            return real_write(path, data)

        vault, state = self.fresh('geri-alinamaz')
        skills.import_skill(vault, state, self.package('ilk'))
        with mock.patch.object(Path, 'rename', fail_into_place), mock.patch.object(skills, '_write_atomic', write_once):
            with self.assertRaisesRegex(ValueError, 'restoring it failed too'):
                skills.import_skill(vault, state, self.package())

    def test_reimport_after_removal_replaces_the_entry(self):
        vault, state = self.fresh('yeniden')
        skills.import_skill(vault, state, self.package())
        first = record(vault)['imports']['ornek']
        for root in SKILL_ROOTS:
            path = vault / root / 'ornek'
            if path.is_symlink():
                path.unlink()
            else:
                shutil.rmtree(path)
        source = self.package('ornek2', {'yeni.txt': 'yeni'})
        skills.import_skill(vault, state, source, name='ornek', origin='ikinci')
        second = record(vault)['imports']['ornek']
        self.assertNotEqual(second['tree_sha256'], first['tree_sha256'])
        self.assertEqual(second['source'], {'folder': 'ornek2', 'origin': 'ikinci'})


class DriftTest(Fixture):
    """D and F: an edit in the vault never updates the record; drift and the plan say so and write nothing."""

    def test_an_edit_is_reported_not_recorded(self):
        for mode in ('copy', 'symlink') if POSIX else ('copy',):
            with self.subTest(mode=mode):
                source = self.package('surum' + mode)
                name = source.name
                vault, state = self.fresh('sapma' + mode)
                skills.import_skill(vault, state, source, mode=mode)
                recorded = (vault / imports.RECORD).read_bytes()
                digest = record(vault)['imports'][name]['tree_sha256']
                clean = imports.drift(vault, name)
                self.assertFalse(clean['changed'])
                self.assertEqual({root: item['state'] for root, item in clean['roots'].items()},
                                 {root: 'same' if mode == 'copy' or root == '.agents/skills' else 'link'
                                  for root in SKILL_ROOTS})
                (vault / '.agents/skills' / name / 'SKILL.md').write_text(skill_md(name) + 'Kendi ekim.\n',
                                                                          encoding='utf-8')
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])  # the mirror follows
                self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)  # the record does not
                before = self.snapshot(vault, state, source)
                found = imports.drift(vault, name)
                self.assertEqual(self.snapshot(vault, state, source), before)
                self.assertTrue(found['changed'])
                self.assertEqual(found['tree_sha256'], digest)
                self.assertEqual(found['roots']['.agents/skills']['state'], 'changed')
                self.assertEqual(found['roots']['.agents/skills']['tree_sha256'],
                                 imports.scan(vault / '.agents/skills' / name)['digest'])
                # A newer version of the package: the plan shows the record, the vault and the difference.
                (source / 'b.md').write_text('degisti', encoding='utf-8')
                (source / 'notlar/a.txt').unlink()
                write(source, {'scripts/kur.sh': '#!/bin/sh\n'})
                before = self.snapshot(vault, state, source)
                plan = imports.review(source, vault=vault)
                self.assertEqual(self.snapshot(vault, state, source), before)
                self.assertIs(plan['importable'], False)  # the name is taken: an update is a new import
                self.assertEqual((plan['imported']['tree_sha256'], plan['imported']['changed']), (digest, True))
                self.assertEqual((plan['imported']['files_added'], plan['imported']['files_removed'],
                                  plan['imported']['files_changed']), (['scripts/kur.sh'], ['notlar/a.txt'], ['b.md']))
                human = imports.format_human(plan)
                self.assertIn('Bu ad daha önce içe aktarılmış', human)
                self.assertIn('1 eklenen, 1 çıkan, 1 değişen dosya', human)
                json.dumps(plan)
        vault = self.fresh('kayitsiz')[0]
        self.assertIsNone(imports.drift(vault, 'yok'))
        self.assertIsNone(imports.review(self.package('baska'), vault=vault)['imported'])


    @unittest.skipUnless(POSIX, 'symlinks')
    def test_a_link_root_is_followed_to_its_target(self):
        """A root that is a link is the same only when it names the vault's own copy (.agents/skills/<name>)."""
        cases = {}
        # (a) The vault's own copy is replaced by a link to an edited folder elsewhere in the vault.
        vault, state = self.fresh('bag-a')
        skills.import_skill(vault, state, self.package('demo'), mode='symlink')
        edited = vault / 'Notlar/demo-kopya'
        shutil.copytree(vault / '.agents/skills/demo', edited)
        (edited / 'SKILL.md').write_text(skill_md('demo') + 'Baska.\n', encoding='utf-8')
        shutil.rmtree(vault / '.agents/skills/demo')
        (vault / '.agents/skills/demo').symlink_to(edited, target_is_directory=True)
        cases['a'] = (vault, '.agents/skills', 'link_other')
        # (b) One harness root links to another folder; the vault's own copy is unchanged.
        vault, state = self.fresh('bag-b')
        skills.import_skill(vault, state, self.package('demo'), mode='symlink')
        other = write(vault / 'Notlar/baska-skill', {'SKILL.md': skill_md('baska')})
        (vault / '.claude/skills/demo').unlink()
        (vault / '.claude/skills/demo').symlink_to(other, target_is_directory=True)
        cases['b'] = (vault, '.claude/skills', 'link_other')
        # (c) A root links outside the vault.
        vault, state = self.fresh('bag-c')
        skills.import_skill(vault, state, self.package('demo'), mode='symlink')
        (vault / '.kiro/skills/demo').unlink()
        (vault / '.kiro/skills/demo').symlink_to(write(self.base / 'disarisi', {'SKILL.md': 'x'}), target_is_directory=True)
        cases['c'] = (vault, '.kiro/skills', 'link_outside')
        for label, (vault, root, state_name) in cases.items():
            with self.subTest(label):
                found = imports.drift(vault, 'demo')
                self.assertEqual(found['roots'][root]['state'], state_name)
                self.assertIs(found['changed'], True)
                human = imports.format_human(imports.review(self.package('demo'), vault=vault))
                self.assertIn('Kasadaki hali:', human)
        # The ordinary mirror links name the vault's own copy: unchanged.
        vault, state = self.fresh('bag-ok')
        skills.import_skill(vault, state, self.package('demo'), mode='symlink')
        self.assertIs(imports.drift(vault, 'demo')['changed'], False)


    def test_human_output_shows_long_lists_in_part(self):
        """N5: lists from the record or the folder are shown in part and counted; --json keeps them whole."""
        vault, state = self.fresh('liste')
        skills.import_skill(vault, state, self.package('liste', {'eski%03d.txt' % i: 'x' for i in range(60)}))
        incoming = self.package('liste2', {'yeni%03d.sh' % i: '#!/bin/sh\n' for i in range(60)})
        plan = imports.review(incoming, name='liste', vault=vault)
        self.assertEqual((len(plan['imported']['files_added']), len(plan['imported']['files_removed'])), (60, 60))
        lines = imports.format_human(plan).split('\n')
        self.assertLessEqual(sum(line.startswith('  eklenen: ') for line in lines), imports.HUMAN_ITEMS)
        self.assertLessEqual(sum(line.startswith('  çıkan: ') for line in lines), imports.HUMAN_ITEMS)
        self.assertLessEqual(sum(line.startswith('  executable: ') for line in lines), imports.HUMAN_ITEMS)
        self.assertIn('  ... ve ' + str(60 - imports.HUMAN_ITEMS) + ' eklenen dosya daha (tamamı --json çıktısında)', lines)
        self.assertTrue(any(line.startswith('Bulgu sayıları: ') and 'executable 60' in line for line in lines), lines)


class NamesTest(Fixture):
    """E: names, --name and --origin reach the record escaped and bounded; file content never does."""

    def test_invisible_characters_in_names_and_origin(self):
        folder = 'paket' + PORTABLE_MARK
        source = write(self.base / folder, {'SKILL.md': skill_md(), 'gizli' + PORTABLE_MARK + 'ad.md': TEXT_MARK})
        name = 'ad' + PORTABLE_MARK
        origin = 'depo' + PORTABLE_MARK + '/' + 'u' * 300
        vault, state = self.fresh('adlar')
        digest = imports.review(source, name=name, vault=vault)['tree_sha256']
        result = skills.import_skill(vault, state, source, name=name, expect_sha256=digest, origin=origin)
        text = (vault / imports.RECORD).read_text(encoding='ascii')
        data = json.loads(text)
        # The sync's own lists (synced, conflicts) name skills as before this slice; the import's summary is shown.
        for value in (*strings(data), *strings(result['imported'])):
            self.assertFalse(hidden(value), repr(value[:80]))
            self.assertNotIn(TEXT_MARK, value)
        key = imports.record_key(name)
        self.assertEqual(list(data['imports']), [key])
        self.assertTrue(key.startswith('ad\\u202e\\u200b#'), key)
        entry = data['imports'][key]
        self.assertEqual(entry['name'], imports._escape(name)[0])
        self.assertEqual(entry['source']['folder'], imports._escape(folder)[0])
        self.assertEqual(entry['source']['origin'], imports._escape(origin)[0])
        self.assertLessEqual(len(entry['source']['origin']), imports.MAX_PATH_CHARS + 3)
        self.assertIn('gizli\\u202e\\u200bad.md', [item['path'] for item in entry['files']])
        self.assertEqual(result['imported']['name'], imports._escape(name)[0])
        self.assertEqual(imports.drift(vault, name)['roots']['.agents/skills']['state'], 'same')
        self.assertIsNone(imports.drift(vault, 'ad'))  # a name that shows alike is another key

    def test_a_tampered_record_is_read_as_outside_text(self):
        """The record is synced with the vault: what the plan shows from it is escaped again."""
        vault = self.fresh('kurcalanmis')[0]
        (vault / imports.RECORD).write_text(json.dumps({'version': 1, 'imports': {'ornek': {
            'tree_sha256': 'not a digest', 'imported_at': '\x1b[31m' + PORTABLE_MARK, 'pinned': 'evet',
            'files': [{'path': 'eski' + PORTABLE_MARK + '.md', 'sha256': 'x'}, 'garip', {'path': 3}]}}}),
            encoding='utf-8')
        plan = imports.review(self.package(), vault=vault)
        imported = plan['imported']
        self.assertEqual((imported['tree_sha256'], imported['pinned']), (None, None))
        self.assertEqual(imported['files_removed'], ['eski\\u202e\\u200b.md'])
        for value in (*strings(plan), *imports.format_human(plan).split('\n')):
            self.assertFalse(hidden(value), repr(value[:80]))

    def test_an_origin_with_a_secret_is_refused(self):
        source = self.package()
        vault, state = self.fresh('gizli')
        for origin in ('https://kullanici:' + 'Parola' + '123456@ornek.example/paket', 'AKIA' + 'SYNTHETICKEY0042',
                       '', '   '):
            with self.subTest(origin=origin[:10]):
                with self.assertRaises(ValueError) as raised:
                    skills.import_skill(vault, state, source, origin=origin)
                if origin.strip():
                    self.assertNotIn(origin, str(raised.exception))
                self.assertEqual((os.listdir(vault), state.exists()), ([], False))


class BoundsTest(Fixture):
    """The size bounds refuse without --allow-large; plan and import agree in both cases."""

    def test_bounds_refuse_without_the_flag(self):
        source = self.package('buyuk', {'f%02d.txt' % i: 'x' for i in range(12)})
        for bounds in ({'MAX_ENTRIES': 8}, {'MAX_TOTAL_BYTES': 40}, {'MAX_DEPTH': 0}):
            with self.subTest(bounds), mock.patch.multiple(imports, **bounds):
                vault, state = self.fresh('sinir' + str(len(os.listdir(self.base))))
                plan = imports.review(source, vault=vault)
                self.assertEqual((plan['importable'], plan['tree_sha256']), (False, None))
                with self.assertRaisesRegex(ValueError, 'past the review bounds'):
                    skills.import_skill(vault, state, source)
                self.assertEqual((os.listdir(vault), state.exists()), ([], False))
                lifted = imports.review(source, vault=vault, allow_large=True)
                self.assertIs(lifted['importable'], True)
                self.assertIn('large_tree', {item['code'] for item in lifted['findings']})
                skills.import_skill(vault, state, source, allow_large=True, expect_sha256=lifted['tree_sha256'])
                self.assertEqual(record(vault)['imports']['buyuk']['tree_sha256'], lifted['tree_sha256'])

    def test_extras_packages_fit_the_bounds(self):
        for package in sorted(p for p in (ROOT / 'extras').iterdir() if p.is_dir()):
            with self.subTest(package.name):
                found = imports.scan(package)
                self.assertEqual((found['large'], found['complete']), (False, True))


class InstalledCliTest(Fixture):
    """The installed beyin.py: plan, pinned import, refusal, the plan/import flag split, human drift."""

    def test_installed_flow(self):
        vault, state = self.base / 'Örnek Kasa', self.base / 'state'
        vault.mkdir()
        env = inherited_env(**isolated_env(self.base / 'home'))
        done = run_python(INSTALLER, ['--vault', vault, '--state', state], ROOT, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        source = self.package()

        def beyin(*args, code=0):
            done = run_python(vault / 'beyin.py', args, vault, env)
            self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
            return done.stdout.decode('utf-8').replace('\r\n', '\n'), done.stderr.decode('utf-8')

        # Any hook turn builds the index; the CLI opens it for every command that writes, before skill-import runs.
        beyin('--json', 'sync')
        plan = json.loads(beyin('--json', 'skill-import', '--source', source, '--plan')[0])
        self.assertIn('--expect-sha256 ' + plan['tree_sha256'],
                      beyin('--human', 'skill-import', '--source', source, '--plan')[0])
        before = self.snapshot(vault, state)
        out, err = beyin('--json', 'skill-import', '--source', source, '--expect-sha256', '0' * 64, code=1)
        self.assertIn('does not match --expect-sha256', out + err)
        beyin('--json', 'skill-import', '--source', source, '--plan', '--expect-sha256', plan['tree_sha256'], code=1)
        self.assertEqual(self.snapshot(vault, state), before)
        result = json.loads(beyin('--json', 'skill-import', '--source', source, '--expect-sha256',
                                  plan['tree_sha256'], '--origin', 'ornek depo')[0])
        self.assertEqual(result['imported']['tree_sha256'], plan['tree_sha256'])
        self.assertEqual(record(vault)['imports']['ornek']['source'], {'folder': 'ornek', 'origin': 'ornek depo'})
        (vault / '.agents/skills/ornek/b.md').write_text('kendi ekim', encoding='utf-8')
        human = beyin('--human', 'skill-import', '--source', source, '--plan')[0]
        self.assertIn('.agents/skills kayıttan farklı', human)
        self.assertIn('Gelen klasör kayıttakiyle aynı.', human)


if __name__ == '__main__':
    unittest.main()
