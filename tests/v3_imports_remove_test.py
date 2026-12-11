"""Outside skills as parts: `beyin.py parts` lists them, `skill-remove` takes them out again.

docs/v3/DIS-PARCALAR.md, "Listeleme ve kaldırma". The record and the vault are untrusted: the
listing reads cheaply and escapes, the plan writes nothing, the apply deletes only files whose
bytes still equal the record, moves everything else aside instead of leaving half a skill in a
root, and puts every step back when one of them fails.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap
import unicodedata
import unittest
from unittest import mock

from v3_imports_plan_test import POSIX, ROOT, ROOTED, Base, imports, parts, skill_md, skills, strings, tree, write
from v3_package_helpers import INSTALLER, inherited_env, isolated_env, run_python

SKILL_ROOTS = ('.agents/skills', '.claude/skills', '.kiro/skills')
SOURCE_CLI = ROOT / 'scripts/beyin_v3.py'
MODES = ('copy', 'symlink') if POSIX else ('copy',)


def record(vault):
    return json.loads((Path(vault) / imports.RECORD).read_text(encoding='ascii'))


def baseline(state):
    path = Path(state) / 'skills.sqlite3'
    if not path.exists():
        return None
    with contextlib.closing(sqlite3.connect(path)) as db:
        return sorted(db.execute('SELECT name, hash FROM skills').fetchall())


def files_under(folder):
    """Relative POSIX path -> bytes for regular files, 'link' for links; nothing is followed."""
    found = {}
    for here, dirs, names in os.walk(folder):
        for name in dirs + names:
            path = Path(here) / name
            mode = path.lstat().st_mode
            rel = path.relative_to(folder).as_posix()
            if stat.S_ISLNK(mode):
                found[rel] = 'link'
            elif stat.S_ISREG(mode):
                found[rel] = path.read_bytes()
    return found


class Fixture(Base):
    def package(self, label='ornek', extra=None):
        return write(self.base / ('paket-' + label) / label,
                     {'SKILL.md': skill_md(label), 'notlar/a.txt': 'a', 'b.md': 'b', **(extra or {})})

    def imported(self, label='ornek', mode='copy', extra=None, tag=''):
        source = self.package(label, extra)
        vault, state = self.fresh(label + '-' + mode + tag)
        skills.import_skill(vault, state, source, mode=mode)
        return vault, state, source

    def everything(self, vault, state, *more):
        return (tree(vault), tree(state) if Path(state).exists() else None, baseline(state),
                *(tree(path) for path in more))

    def apply(self, vault, state, name='ornek'):
        plan = skills.removal_plan(vault, name)
        return plan, skills.remove_skill(vault, state, name, plan['plan_sha256'])

    def assert_gone(self, vault, name='ornek'):
        for root in SKILL_ROOTS:
            self.assertFalse(os.path.lexists(vault / root / name), root)
        self.assertNotIn(imports.record_key(name), record(vault)['imports'])


class ListingTest(Fixture):
    """Decision 1 and invariant A: external/<key> parts from the record, read cheaply and escaped."""

    def test_no_record_lists_exactly_what_it_listed_before(self):
        plain = self.fresh('kayitsiz')[0]
        empty = write(self.fresh('bos-kayit')[0], {imports.RECORD: '{"version": 1, "imports": {}}'})
        before = parts.status(plain)
        self.assertEqual(set(before), {'parts', 'groups'})
        self.assertEqual([part['id'] for part in before['parts']], [part['id'] for part in parts.PARTS])
        self.assertEqual(parts.status(empty), before)
        self.assertEqual(parts.format_human(parts.status(empty)), parts.format_human(before))
        self.assertNotIn('external', {part['kind'] for part in before['parts']})
        self.assertIn('external', parts.KINDS)

    def test_imported_skills_are_parts(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                source = self.package('liste' + mode)
                vault, state = self.fresh('liste-' + mode)
                plan = imports.review(source, vault=vault)
                skills.import_skill(vault, state, source, mode=mode, expect_sha256=plan['tree_sha256'],
                                    origin='ornek depo')
                name = source.name
                before = tree(vault)
                with mock.patch.object(imports, 'scan', side_effect=AssertionError('no digest')), \
                        mock.patch.object(imports, 'drift', side_effect=AssertionError('no drift')):
                    result = parts.status(vault)
                self.assertEqual(tree(vault), before)
                external = [part for part in result['parts'] if part['kind'] == 'external']
                self.assertEqual(len(result['parts']), len(parts.PARTS) + 1)
                part = external[0]
                self.assertEqual((part['id'], part['state'], part['switch']), ('external/' + name, 'on', 'none'))
                self.assertEqual(part['paths'], [root + '/skills/' + name + '/' for root in ('.agents', '.claude', '.kiro')])
                self.assertEqual((part['tree_sha256'], part['pinned'], part['origin']),
                                 (plan['tree_sha256'], True, 'ornek depo'))
                self.assertRegex(part['imported_at'], r'^\d{4}-\d\d-\d\dT')
                self.assertEqual(part['roots'], {'.agents/skills': 'folder', '.claude/skills':
                                                 'folder' if mode == 'copy' else 'link',
                                                 '.kiro/skills': 'folder' if mode == 'copy' else 'link'})
                human = parts.format_human(result)
                self.assertIn('external/' + name, human)
                self.assertIn('skill-remove', human)
                json.dumps(result)

    def test_an_unreadable_record_is_one_field_and_static_parts_stay(self):
        cases = ['{bozuk', '{"version": 2, "imports": {}}', '[]']
        for content in cases:
            with self.subTest(content=content):
                vault = write(self.fresh('bozuk' + str(len(os.listdir(self.base))))[0], {imports.RECORD: content})
                result = parts.status(vault)
                self.assertEqual([part['id'] for part in result['parts']], [part['id'] for part in parts.PARTS])
                self.assertIn('imports_error', result)
                self.assertNotIn(content, result['imports_error'])
                self.assertIn('.beyin-imports.json', parts.format_human(result))
        if POSIX:
            vault = self.fresh('bag-kayit')[0]
            (vault / imports.RECORD).symlink_to(write(self.base / 'dis', {'r.json': '{"version": 1, "imports": {}}'})
                                                / 'r.json')
            self.assertIn('imports_error', parts.status(vault))

    def test_record_text_is_escaped_cut_and_long_lists_counted(self):
        mark = '\x1b[31m\u202e\u200b'
        entries = {'ad%03d' % i: {'name': 'ad%03d' % i} for i in range(60)}
        entries['kotu' + mark] = {'imported_at': mark + 'A' * 10 ** 5, 'tree_sha256': 'degil',
                                  'pinned': 'evet', 'source': {'origin': mark + 'B' * 10 ** 5}}
        entries['../disari'] = {}
        entries['garip'] = 5
        entries['K' * 10 ** 5] = {}
        vault = self.fresh('kurcalanmis')[0]
        (vault / imports.RECORD).write_text(json.dumps({'version': 1, 'imports': entries}), encoding='utf-8')
        result = parts.status(vault)
        external = [part for part in result['parts'] if part['kind'] == 'external']
        self.assertEqual(len(external), len(entries))
        for value in (*strings(result), *parts.format_human(result).split('\n')):
            self.assertFalse(any(ch in value for ch in '\x1b\u202e\u200b'), repr(value[:60]))
        for part in external:
            self.assertLessEqual(len(part['id']), len('external/') + imports.MAX_PATH_CHARS + 3)
            for key in ('imported_at', 'origin'):
                self.assertLessEqual(len(part[key] or ''), imports.MAX_PATH_CHARS + 3)
        odd = next(part for part in external if part['id'].startswith('external/kotu'))
        self.assertEqual((odd['tree_sha256'], odd['pinned'], odd['paths'], odd['roots']), (None, None, [], None))
        self.assertEqual(next(part for part in external if part['id'] == 'external/../disari')['paths'], [])
        lines = parts.format_human(result).split('\n')
        self.assertLessEqual(sum('external/' in line for line in lines), imports.HUMAN_ITEMS)
        self.assertIn('  ... ve ' + str(len(entries) - imports.HUMAN_ITEMS) +
                      ' dış parça daha (tamamı --json çıktısında)', lines)


class PlanTest(Fixture):
    """Decisions 3, 5 and 9, invariant B: the plan writes nothing and says what would happen."""

    def test_plan_writes_nothing_and_classifies_files(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('plan', mode)
                own = vault / '.agents/skills/plan'
                (own / 'b.md').write_text('kendi ekim', encoding='utf-8')
                write(own, {'yeni/not.md': 'yeni', 'bos.txt': ''})
                (own / 'notlar/a.txt').unlink()
                before = self.everything(vault, state)
                missing = self.base / ('hic-yok-' + mode)
                plan = skills.removal_plan(vault, 'plan')
                self.assertEqual(self.everything(vault, state), before)
                self.assertFalse(missing.exists())
                self.assertEqual((plan['id'], plan['removable'], plan['record_only']), ('external/plan', True, False))
                primary = {(item['path'], item['reason']) for item in plan['keep'] if item['root'] == '.agents/skills'}
                self.assertEqual(primary, {('b.md', 'changed'), ('yeni/not.md', 'added'), ('bos.txt', 'added')})
                self.assertEqual({item['path'] for item in plan['delete'] if item['root'] == '.agents/skills'},
                                 {'SKILL.md'})
                if mode == 'symlink':
                    self.assertEqual(plan['links'], ['.claude/skills/plan', '.kiro/skills/plan'])
                    self.assertEqual({item['root'] for item in plan['delete'] + plan['keep']}, {'.agents/skills'})
                else:  # the other copies are untouched by the edit: all of their files go
                    self.assertEqual(plan['links'], [])
                    self.assertEqual({item['path'] for item in plan['delete'] if item['root'] == '.kiro/skills'},
                                     {'SKILL.md', 'b.md', 'notlar/a.txt'})
                self.assertEqual(plan['roots']['.agents/skills']['moved_to'], '.agents/.skill-backups/')
                self.assertRegex(plan['plan_sha256'], '^[0-9a-f]{64}$')
                self.assertEqual(skills.removal_plan(vault, 'plan'), plan)
                for item in plan['delete'] + plan['keep']:
                    self.assertNotIn('content', item)
                json.dumps(plan)
                self.assertIn('plan_sha256', imports.format_removal(plan))

    def test_unmatchable_recorded_paths_are_kept(self):
        """A recorded path that was escaped or cut cannot name a file: its file stays."""
        long = 'u' * 90 + '.md'
        trimmed = 'v' * 76 + '\u200b' + 'x' * 10  # cut inside an escape: shown as 79 plain characters
        vault, state, _ = self.imported('kesik', extra={long: 'uzun', 'a\u200bb.md': 'gizli', trimmed: 'kisa'})
        paths = [item['path'] for item in record(vault)['imports']['kesik']['files']]
        self.assertIn('u' * 80 + '...', paths)
        self.assertIn('v' * 76 + '...', paths)
        plan = skills.removal_plan(vault, 'kesik')
        kept = {(item['path'], item['reason']) for item in plan['keep'] if item['root'] == '.agents/skills'}
        self.assertEqual(kept, {('u' * 80 + '...', 'unmatched_name'), ('a\\u200bb.md', 'unmatched_name'),
                                ('v' * 76 + '...', 'unmatched_name')})
        # A user file named like a cut path, with the very bytes recorded for it, is still not matched.
        own = vault / '.agents/skills/kesik'
        os.rename(own / trimmed, own / ('v' * 76 + '...'))
        plan = skills.removal_plan(vault, 'kesik')
        self.assertNotIn('v' * 76 + '...', {item['path'] for item in plan['delete']})
        self.assertEqual([item['path'] for item in plan['delete'] if item['path'].startswith('v')], [])
        if 'v' * 76 + '...' in os.listdir(own):  # Windows drops a name's trailing dots: no such file there
            self.assertIn(('.agents/skills', 'v' * 76 + '...'), {(item['root'], item['path']) for item in plan['keep']})

    def test_a_record_entry_without_any_root_is_record_only(self):
        vault, state, _ = self.imported('elle')
        for root in SKILL_ROOTS:
            path = vault / root / 'elle'
            path.unlink() if path.is_symlink() else shutil.rmtree(path)
        plan = skills.removal_plan(vault, 'elle')
        self.assertEqual((plan['record_only'], plan['removable'], plan['delete'], plan['keep']), (True, True, [], []))
        self.assertIn('kayıt', imports.format_removal(plan))
        result = skills.remove_skill(vault, state, 'elle', plan['plan_sha256'])
        self.assertTrue(result['record_only'])
        self.assert_gone(vault, 'elle')
        self.assertNotIn('elle', [row[0] for row in baseline(state)])


class ScopeTest(Fixture):
    """Invariant G: only a recorded outside skill; nothing is written for anything else."""

    def test_refusals_write_nothing(self):
        vault, state, _ = self.imported('kayitli')
        write(vault, {'.agents/skills/kendi/SKILL.md': skill_md('kendi'),
                      '.agents/skills/beyin/SKILL.md': skill_md('beyin')})
        data = record(vault)
        data['imports']['beyin'] = dict(data['imports']['kayitli'], name='beyin')
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')
        missing = self.base / 'durum-yok'
        before = self.everything(vault, state)
        for name in ('kendi', 'beyin', 'yok', '..', '.', 'a/b', '.gizli', '', 'a\\b', '../kayitli', 'x' * 300):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    skills.removal_plan(vault, name)
                for target in (state, missing):
                    with self.assertRaises(ValueError):
                        skills.remove_skill(vault, target, name, '0' * 64)
                self.assertEqual(self.everything(vault, state), before)
                self.assertFalse(missing.exists())

    def test_a_damaged_record_refuses(self):
        vault, state, _ = self.imported('bozulan')
        (vault / imports.RECORD).write_text('{"version": 2}', encoding='ascii')
        before = self.everything(vault, state)
        with self.assertRaisesRegex(ValueError, 'damaged or from a newer version'):
            skills.removal_plan(vault, 'bozulan')
        with self.assertRaises(ValueError):
            skills.remove_skill(vault, state, 'bozulan', '0' * 64)
        self.assertEqual(self.everything(vault, state), before)


class ApplyTest(Fixture):
    """Decisions 4, 6 and 7, invariants D and E: unchanged files go, the rest survives where the result says."""

    def test_changed_and_added_files_survive_where_the_result_says(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('kalan', mode)
                own = vault / '.agents/skills/kalan'
                (own / 'b.md').write_text('kendi ekim', encoding='utf-8')
                write(own, {'yeni/not.md': 'yeni'})
                kept_bytes = {'b.md': b'kendi ekim', 'yeni/not.md': b'yeni'}
                plan, result = self.apply(vault, state, 'kalan')
                self.assert_gone(vault, 'kalan')
                self.assertNotIn('kalan', [row[0] for row in baseline(state)])
                self.assertEqual({(i['root'], i['path']) for i in result['deleted']},
                                 {(i['root'], i['path']) for i in plan['delete']})
                self.assertEqual({(i['root'], i['path'], i['reason']) for i in result['kept']},
                                 {(i['root'], i['path'], i['reason']) for i in plan['keep']})
                left = result['moved']['.agents/skills']
                self.assertTrue(left.startswith('.agents/.skill-backups/.v3-removed-kalan-'), left)
                self.assertEqual(result['left_in'], [left])
                self.assertEqual(files_under(vault / left), kept_bytes)
                if mode == 'copy':  # unchanged copies leave nothing behind
                    for root in ('.claude', '.kiro'):
                        self.assertEqual([p.name for p in (vault / root / '.skill-backups').iterdir()
                                          if p.name.startswith('.v3-removed-')], [])
                self.assertIn(left, imports.format_removal(result))
                for text, items in ((imports.format_removal(plan), plan['delete'] + plan['keep']),
                                    (imports.format_removal(result), result['deleted'] + result['kept'])):
                    for item in items:  # a person reads the whole path, the skill's name included
                        self.assertIn('  ' + item['root'] + '/kalan/' + item['path'], text)
                json.dumps(result)

    def test_an_unchanged_skill_leaves_nothing(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('temiz', mode)
                plan, result = self.apply(vault, state, 'temiz')
                self.assertEqual((result['left_in'], result['kept']), ([], []))
                for root in ('.agents', '.claude', '.kiro'):
                    backups = vault / root / '.skill-backups'
                    self.assertEqual([p.name for p in backups.iterdir() if p.name.startswith('.v3-removed-')]
                                     if backups.exists() else [], [])
                self.assert_gone(vault, 'temiz')
                if mode == 'symlink':
                    self.assertEqual(result['unlinked'], ['.claude/skills/temiz', '.kiro/skills/temiz'])

    def test_no_flag_and_a_stale_plan_write_nothing(self):
        """E: a file changed, a file added, a root changed after the plan: the old digest is refused."""
        changes = {'changed': lambda v: (v / '.agents/skills/eski/SKILL.md').write_text('x', encoding='utf-8'),
                   'added': lambda v: write(v, {'.kiro/skills/eski/yeni.txt': 'y'}),
                   'emptied': lambda v: (v / '.agents/skills/eski/b.md').write_bytes(b''),
                   'removed_file': lambda v: (v / '.claude/skills/eski/b.md').unlink(),
                   'root_gone': lambda v: shutil.rmtree(v / '.kiro/skills/eski'),
                   'record': lambda v: (v / imports.RECORD).write_text(
                       json.dumps({**record(v), 'imports': {'eski': {**record(v)['imports']['eski'], 'pinned': True}}}),
                       encoding='ascii')}
        for label, change in changes.items():
            with self.subTest(label):
                vault, state, _ = self.imported('eski', tag=label)
                plan = skills.removal_plan(vault, 'eski')
                change(vault)
                before = self.everything(vault, state)
                missing = self.base / ('eski-durum-yok-' + label)
                for target in (state, missing):
                    with self.assertRaisesRegex(ValueError, 'nothing was written'):
                        skills.remove_skill(vault, target, 'eski', plan['plan_sha256'])
                self.assertEqual(self.everything(vault, state), before)
                self.assertFalse(missing.exists())
        vault, state, _ = self.imported('bicim')
        before = self.everything(vault, state)
        for value in ('', 'g' * 64, '0' * 63, None):
            with self.assertRaisesRegex(ValueError, 'nothing was written'):
                skills.remove_skill(vault, state, 'bicim', value)
        self.assertEqual(self.everything(vault, state), before)

    def test_a_file_changed_after_the_lock_is_kept_not_deleted(self):
        """The bytes are read again, link not followed, right before each unlink."""
        vault, state, _ = self.imported('son-an')
        plan = skills.removal_plan(vault, 'son-an')
        real = skills._forget_baseline

        def edit_then_forget(db, name):
            real(db, name)
            moved = next((vault / '.agents/.skill-backups').glob('.v3-removed-son-an-*'))
            (moved / 'b.md').write_text('son anda', encoding='utf-8')

        with mock.patch.object(skills, '_forget_baseline', edit_then_forget):
            result = skills.remove_skill(vault, state, 'son-an', plan['plan_sha256'])
        self.assertIn({'root': '.agents/skills', 'path': 'b.md', 'reason': 'changed_after_plan'}, result['kept'])
        self.assertEqual(files_under(vault / result['moved']['.agents/skills']), {'b.md': b'son anda'})

    def test_a_failed_delete_stays_in_the_backup_and_is_reported(self):
        vault, state, _ = self.imported('silinemez')
        plan = skills.removal_plan(vault, 'silinemez')
        real = os.unlink

        def refuse(path, *args, **kwargs):
            if os.fspath(path).endswith('b.md'):
                raise OSError(13, 'denied')
            return real(path, *args, **kwargs)

        with mock.patch('os.unlink', refuse):
            result = skills.remove_skill(vault, state, 'silinemez', plan['plan_sha256'])
        self.assertIn({'root': '.agents/skills', 'path': 'b.md', 'reason': 'delete_failed'}, result['kept'])
        self.assertEqual(files_under(vault / result['moved']['.agents/skills']), {'b.md': b'b'})
        self.assert_gone(vault, 'silinemez')


class RollbackTest(Fixture):
    """Invariant F: a failure in (b), (c) or (d) puts the vault, the record and the baseline back."""

    def run_failure(self, mode, patcher):
        vault, state, _ = self.imported('geri', mode, tag=str(len(os.listdir(self.base))))
        own = vault / '.agents/skills/geri'
        (own / 'b.md').write_text('kendi', encoding='utf-8')
        plan = skills.removal_plan(vault, 'geri')
        before = self.everything(vault, state)
        recorded = (vault / imports.RECORD).read_bytes()
        with patcher(vault, mode), self.assertRaises((OSError, ValueError, sqlite3.Error)):
            skills.remove_skill(vault, state, 'geri', plan['plan_sha256'])
        self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)
        self.assertEqual(self.everything(vault, state), before)
        # Nothing is left half done: the same plan still applies.
        result = skills.remove_skill(vault, state, 'geri', plan['plan_sha256'])
        self.assert_gone(vault, 'geri')
        return result

    def test_failure_while_moving_copies_aside(self):
        real = os.rename  # Path.rename and a rename between folder descriptors both end here

        def patcher(vault, mode):
            calls = []

            def second_move_fails(path, target, *args, **kwargs):
                # copy: the second of three copies fails after one moved; symlink: the one copy fails
                # after both links were removed.
                if Path(target).name.startswith('.v3-removed-'):
                    calls.append(target)
                    if len(calls) == (2 if mode == 'copy' else 1):
                        raise OSError(13, 'denied')
                return real(path, target, *args, **kwargs)
            return mock.patch('os.rename', second_move_fails)

        for mode in MODES:
            with self.subTest(mode=mode):
                self.run_failure(mode, patcher)

    def test_failure_while_writing_the_record(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                self.run_failure(mode, lambda vault, mode: mock.patch.object(
                    skills, '_write_atomic', side_effect=OSError(28, 'no space')))

    def test_failure_while_dropping_the_baseline(self):
        def delete_then_fail(db, name):  # the row is gone inside the transaction, then the commit fails
            db.execute('DELETE FROM skills WHERE name=?', (name,))
            raise sqlite3.OperationalError('disk I/O error')

        for mode in MODES:
            with self.subTest(mode=mode):
                self.run_failure(mode, lambda vault, mode: mock.patch.object(
                    skills, '_forget_baseline', delete_then_fail))


@unittest.skipUnless(POSIX, 'symlinks')
class LinkTest(Fixture):
    """Decision 8 and invariant H: an unexpected root is refused; nothing outside the vault changes."""

    def trap(self, label):
        return write(self.base / ('tuzak-' + label), {'SKILL.md': skill_md('ornek'), 'b.md': 'b',
                                                      'notlar/a.txt': 'a'})

    def assert_refused(self, vault, state, trap, code):
        before = self.everything(vault, state, trap)
        plan = skills.removal_plan(vault, 'ornek')
        self.assertIs(plan['removable'], False)
        self.assertIn(code, {item['code'] for item in plan['refused']})
        for digest in (plan['plan_sha256'], '0' * 64):
            with self.assertRaisesRegex(ValueError, 'nothing was written'):
                skills.remove_skill(vault, state, 'ornek', digest)
        self.assertEqual(self.everything(vault, state, trap), before)
        self.assertIn('removable', json.dumps(plan))

    def test_each_unexpected_root(self):
        def link_other(vault, trap):
            other = write(vault / 'Notlar/baska', {'SKILL.md': 'x'})
            (vault / '.claude/skills/ornek').unlink()
            (vault / '.claude/skills/ornek').symlink_to(other, target_is_directory=True)

        def link_outside(vault, trap):
            (vault / '.kiro/skills/ornek').unlink()
            (vault / '.kiro/skills/ornek').symlink_to(trap, target_is_directory=True)

        def primary_link(vault, trap):
            shutil.rmtree(vault / '.agents/skills/ornek')
            (vault / '.agents/skills/ornek').symlink_to(trap, target_is_directory=True)

        def primary_link_inside(vault, trap):
            moved = vault / 'Notlar/kopya'
            moved.parent.mkdir()
            os.rename(vault / '.agents/skills/ornek', moved)
            (vault / '.agents/skills/ornek').symlink_to(moved, target_is_directory=True)

        def not_folder(vault, trap):
            (vault / '.kiro/skills/ornek').unlink()
            (vault / '.kiro/skills/ornek').write_text('dosya', encoding='utf-8')

        def backup_link(vault, trap):
            shutil.rmtree(vault / '.agents/.skill-backups')
            (vault / '.agents/.skill-backups').symlink_to(trap, target_is_directory=True)

        def root_outside(vault, trap):
            outside = write(self.base / 'disari-kok', {'ornek/SKILL.md': skill_md('ornek'), 'ornek/b.md': 'b'})
            (vault / '.kiro/skills/ornek').unlink()
            (vault / '.kiro/skills').rmdir()
            (vault / '.kiro/skills').symlink_to(outside, target_is_directory=True)
            return outside

        cases = {'link_other': link_other, 'link_outside': link_outside, 'primary': primary_link,
                 'primary_inside': primary_link_inside, 'not_folder': not_folder, 'backup_folder': backup_link,
                 'root_not_plain': root_outside}
        codes = {'link_other': 'link_other', 'link_outside': 'link_outside', 'primary': 'link_outside',
                 'primary_inside': 'link_other', 'not_folder': 'not_folder', 'backup_folder': 'backup_folder',
                 'root_not_plain': 'root_not_plain'}
        for label, prepare in cases.items():
            with self.subTest(label):
                trap = self.trap(label)
                vault, state, _ = self.imported('ornek', 'symlink', tag=label)
                outside = prepare(vault, trap)
                self.assert_refused(vault, state, outside or trap, codes[label])
                self.assertIn('ornek', record(vault)['imports'])  # the user fixes the root, then removes

    def test_inner_links_are_moved_not_followed(self):
        trap = self.trap('ic')
        vault, state, _ = self.imported('ornek', 'copy', tag='ic')
        (vault / '.agents/skills/ornek/disari').symlink_to(trap, target_is_directory=True)
        (vault / '.claude/skills/ornek/b.md').unlink()
        (vault / '.claude/skills/ornek/b.md').symlink_to(trap / 'b.md')
        before = tree(trap)
        plan, result = self.apply(vault, state)
        self.assertEqual(tree(trap), before)
        self.assertEqual({(i['root'], i['path'], i['reason']) for i in result['kept']},
                         {('.agents/skills', 'disari', 'link'), ('.claude/skills', 'b.md', 'link')})
        self.assertEqual(files_under(vault / result['moved']['.agents/skills']), {'disari': 'link'})
        self.assert_gone(vault)

    @unittest.skipIf(ROOTED, 'root reads everything')
    def test_an_unreadable_root_is_refused(self):
        trap = self.trap('okunamaz')
        vault, state, _ = self.imported('ornek', 'copy', tag='okunamaz')
        os.chmod(vault / '.kiro/skills/ornek', 0)
        self.addCleanup(os.chmod, vault / '.kiro/skills/ornek', 0o700)
        self.assert_refused(vault, state, trap, 'unreadable')


def deletion_paths():
    """Both ways step (e) walks to a file: by descriptors (dir_fd, POSIX) and by path (Windows)."""
    return (('dir_fd', True), ('path', False)) if POSIX else (('path', False),)


class DeletionTest(Fixture):
    """Review D1, K1, K6: what step (e) deletes is the moved file itself, never something a link leads to."""

    def after_commit(self, vault, action):
        """Run action(moved folders) right after the commit, before any file is deleted."""
        real = skills._forget_baseline

        def hook(db, name):
            real(db, name)
            action(sorted(p for root in ('.agents', '.claude', '.kiro') if (vault / root / '.skill-backups').is_dir()
                          for p in (vault / root / '.skill-backups').iterdir() if p.name.startswith('.v3-removed-')))
        return mock.patch.object(skills, '_forget_baseline', hook)

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_a_folder_swapped_for_a_link_is_not_entered(self):
        for label, fd in deletion_paths():
            with self.subTest(label):
                trap = write(self.base / ('takas-tuzak-' + label), {'notlar/a.txt': 'a'})  # the recorded bytes
                before = tree(trap)
                vault, state, _ = self.imported('takas', 'copy', tag=label)
                plan = skills.removal_plan(vault, 'takas')

                def swap(moved):
                    for folder in moved:
                        os.rename(folder / 'notlar', folder / '.saklanan')
                        (folder / 'notlar').symlink_to(trap / 'notlar', target_is_directory=True)

                with self.after_commit(vault, swap), mock.patch.object(skills, '_DIR_FD', fd):
                    result = skills.remove_skill(vault, state, 'takas', plan['plan_sha256'])
                self.assertEqual(tree(trap), before)
                for root in SKILL_ROOTS:
                    self.assertIn({'root': root, 'path': 'notlar/a.txt', 'reason': 'changed_after_plan'}, result['kept'])
                    self.assertNotIn({'root': root, 'path': 'notlar/a.txt'}, result['deleted'])
                    moved = vault / result['moved'][root]
                    self.assertEqual((moved / '.saklanan/a.txt').read_bytes(), b'a')

    def test_a_missing_folder_is_not_reported_deleted(self):
        """K1: a file the removal did not delete is never in `deleted`."""
        for label, fd in deletion_paths():
            with self.subTest(label):
                vault, state, _ = self.imported('kayip', 'copy', tag=label)
                plan = skills.removal_plan(vault, 'kayip')

                def rename(moved):
                    for folder in moved:
                        os.rename(folder / 'notlar', folder / 'notlar-tasindi')

                with self.after_commit(vault, rename), mock.patch.object(skills, '_DIR_FD', fd):
                    result = skills.remove_skill(vault, state, 'kayip', plan['plan_sha256'])
                for root in SKILL_ROOTS:
                    self.assertIn({'root': root, 'path': 'notlar/a.txt', 'reason': 'changed_after_plan'}, result['kept'])
                    self.assertEqual((vault / result['moved'][root] / 'notlar-tasindi/a.txt').read_bytes(), b'a')
                    for item in result['deleted']:
                        self.assertFalse(os.path.lexists(vault / result['moved'][item['root']] / item['path']))

    def test_a_file_replaced_after_its_check_survives(self):
        """K6: the entry about to be unlinked must be the one whose bytes were read."""
        for label, fd in deletion_paths():
            with self.subTest(label):
                vault, state, _ = self.imported('kimlik', 'copy', tag=label)
                plan = skills.removal_plan(vault, 'kimlik')
                moved = []
                done = []

                def replace_once():
                    if not done and moved:
                        done.append(True)
                        folder = next(p for p in moved if p.parent.parent.name == '.agents')
                        (folder / 'b.tmp').write_bytes(b'yeni')
                        os.replace(folder / 'b.tmp', folder / 'b.md')

                real_stat, real_identity = os.stat, skills._entry_identity

                def stat_hook(path, *args, dir_fd=None, follow_symlinks=True):
                    if dir_fd is not None and path == 'b.md' and not follow_symlinks:
                        replace_once()
                    return real_stat(path, *args, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

                def identity_hook(path):
                    if Path(path).name == 'b.md':
                        replace_once()
                    return real_identity(path)

                with self.after_commit(vault, moved.extend), mock.patch.object(skills, '_DIR_FD', fd), \
                        mock.patch('os.stat', stat_hook), mock.patch.object(skills, '_entry_identity', identity_hook):
                    result = skills.remove_skill(vault, state, 'kimlik', plan['plan_sha256'])
                self.assertTrue(done)
                self.assertIn({'root': '.agents/skills', 'path': 'b.md', 'reason': 'changed_after_plan'}, result['kept'])
                self.assertEqual((vault / result['moved']['.agents/skills'] / 'b.md').read_bytes(), b'yeni')

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_pruning_never_follows_a_link(self):
        for label, fd in deletion_paths():
            with self.subTest(label):
                trap = self.base / ('budama-tuzak-' + label)
                (trap / 'bos/ic').mkdir(parents=True)
                before = tree(trap)
                vault, state, _ = self.imported('budama', 'copy', tag=label)
                (vault / '.agents/skills/budama/disari').symlink_to(trap, target_is_directory=True)
                plan = skills.removal_plan(vault, 'budama')
                with mock.patch.object(skills, '_DIR_FD', fd):
                    result = skills.remove_skill(vault, state, 'budama', plan['plan_sha256'])
                self.assertEqual(tree(trap), before)
                self.assertEqual(files_under(vault / result['moved']['.agents/skills']), {'disari': 'link'})

    @unittest.skipUnless(POSIX, 'a racing process and symlinks')
    def test_a_racing_link_never_reaches_outside_the_vault(self):
        """D1 with a real race: another process keeps swapping the moved skill's subfolders for links to
        an outside trap holding the very bytes the record names. The trap must stay byte for byte."""
        rounds, folders, per = 300, 4, 60
        files = {'SKILL.md': skill_md('y'), **{'s%d/x%d.md' % (k, j): 'ayni' for k in range(folders) for j in range(per)}}
        trap = write(self.base / 'yaris-tuzak', {rel: data for rel, data in files.items() if rel != 'SKILL.md'})
        before = tree(trap)
        template, template_state = self.fresh('yaris-sablon')
        skills.import_skill(template, template_state,
                            write(self.base / 'yaris-paket' / 'y', files), mode='symlink')
        digest = skills.removal_plan(template, 'y')['plan_sha256']
        racer = self.base / 'yarisci.py'
        racer.write_text(textwrap.dedent("""
            import os, sys, time
            backups, trap, folders, stop = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
            print('hazir', flush=True)
            dest, deadline = None, time.time() + 5
            while dest is None and time.time() < deadline and not os.path.exists(stop):
                try:
                    found = [n for n in os.listdir(backups) if n.startswith('.v3-removed-')]
                except OSError:
                    found = []
                dest = os.path.join(backups, found[0]) if found else None
            i = 0
            while dest and not os.path.exists(stop) and os.path.lexists(dest):
                k = i % folders
                i += 1
                sub, hold = os.path.join(dest, 's%d' % k), os.path.join(dest, '.h%d' % k)
                try:
                    os.rename(sub, hold)
                except OSError:
                    continue
                try:
                    os.symlink(os.path.join(trap, 's%d' % k), sub)
                    os.unlink(sub)
                finally:
                    try:
                        os.rename(hold, sub)
                    except OSError:
                        pass
        """), encoding='utf-8', newline='\n')
        hits, misreported, deleted = [], [], 0
        for n in range(rounds):
            work = self.base / ('yaris-%d' % n)
            shutil.copytree(template.parent, work, symlinks=True, ignore=lambda folder, names: [
                name for name in names if Path(folder) == template.parent and name not in (template.name, template_state.name)])
            vault, state = work / template.name, work / template_state.name
            stop = work / 'dur'
            race = subprocess.Popen([sys.executable, '-I', str(racer), str(vault / '.agents/.skill-backups'), str(trap),
                                     str(folders), str(stop)], stdout=subprocess.PIPE)
            race.stdout.readline()
            try:
                result = skills.remove_skill(vault, state, 'y', digest)
            finally:
                stop.touch()
                race.wait(timeout=30)
                race.stdout.close()
            deleted += len(result['deleted'])
            misreported += [n for item in result['deleted']
                            if os.path.lexists(vault / result['moved'][item['root']] / item['path'])][:1]
            if tree(trap) != before:
                hits.append(n)
                shutil.rmtree(trap)
                write(trap, {rel: data for rel, data in files.items() if rel != 'SKILL.md'})
            shutil.rmtree(work)
        self.assertEqual((hits, misreported), ([], []), 'rounds that deleted outside the vault; rounds that '
                         'reported a file deleted that is still there')
        self.assertGreater(deleted, 0)


class LockAndUndoTest(Fixture):
    """Review K3, K4, K5, K6: the second check under the lock, links checked again, every undo complete."""

    def test_a_change_before_the_lock_is_caught_under_it(self):
        vault, state, _ = self.imported('kilit')
        plan = skills.removal_plan(vault, 'kilit')
        real, calls = skills.removal_plan, []

        def second_sees_a_change(*args):
            calls.append(args)
            if len(calls) == 2:
                (vault / '.agents/skills/kilit/b.md').write_text('arada', encoding='utf-8')
            return real(*args)

        with mock.patch.object(skills, 'removal_plan', second_sees_a_change):
            with self.assertRaisesRegex(ValueError, 'nothing was written'):
                skills.remove_skill(vault, state, 'kilit', plan['plan_sha256'])
        self.assertEqual(len(calls), 2)
        self.assertEqual((vault / '.agents/skills/kilit/b.md').read_text(encoding='utf-8'), 'arada')
        self.assertIn('kilit', record(vault)['imports'])
        self.assertIn('kilit', [row[0] for row in baseline(state)])

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_a_link_is_checked_again_before_it_goes(self):
        vault, state, _ = self.imported('bagli', 'symlink')
        plan = skills.removal_plan(vault, 'bagli')
        other = write(vault / 'Notlar/baska', {'SKILL.md': 'x'})
        real, calls = skills.removal_plan, []

        def retarget_after_second(*args):
            calls.append(args)
            found = real(*args)
            if len(calls) == 2:
                (vault / '.claude/skills/bagli').unlink()
                (vault / '.claude/skills/bagli').symlink_to(other, target_is_directory=True)
            return found

        with mock.patch.object(skills, 'removal_plan', retarget_after_second):
            with self.assertRaises(ValueError):
                skills.remove_skill(vault, state, 'bagli', plan['plan_sha256'])
        self.assertEqual(Path(os.path.realpath(vault / '.claude/skills/bagli')), other.resolve())
        self.assertTrue((vault / '.agents/skills/bagli').is_dir())
        self.assertIn('bagli', record(vault)['imports'])

    def test_a_backup_folder_made_by_the_removal_is_undone(self):
        """K3: a backup folder, or only its .gitignore, made by a removal that then fails, is gone again."""
        vault, state, _ = self.imported('yedek')
        shutil.rmtree(vault / '.kiro/.skill-backups')
        (vault / '.claude/.skill-backups/.gitignore').unlink()
        plan = skills.removal_plan(vault, 'yedek')
        before = self.everything(vault, state)
        with mock.patch.object(skills, '_write_atomic', side_effect=OSError(28, 'no space')):
            with self.assertRaises(ValueError):
                skills.remove_skill(vault, state, 'yedek', plan['plan_sha256'])
        self.assertEqual(self.everything(vault, state), before)

    def test_an_interrupt_right_after_a_step_is_undone(self):
        """K4: each undo is listed before its step runs, so a step cut short is still put back."""
        real_rename, real_unlink, real_replace = os.rename, Path.unlink, os.replace
        fired = []

        def interrupt_once(hit):
            if hit and not fired:
                fired.append(True)
                raise KeyboardInterrupt

        def after_rename(path, target, *args, **kwargs):
            done = real_rename(path, target, *args, **kwargs)
            interrupt_once(Path(target).name.startswith('.v3-removed-'))
            return done

        def after_unlink(path, *args, **kwargs):
            done = real_unlink(path, *args, **kwargs)
            interrupt_once(path.parent.name == 'skills')
            return done

        def after_replace(source, target, *args, **kwargs):
            done = real_replace(source, target, *args, **kwargs)
            interrupt_once(Path(target).name == imports.RECORD)
            return done

        cases = [('rename', 'copy', mock.patch('os.rename', after_rename)),
                 ('record', 'copy', mock.patch('os.replace', after_replace))]
        if POSIX:
            cases.append(('link', 'symlink', mock.patch.object(Path, 'unlink', after_unlink)))
        for label, mode, patcher in cases:
            with self.subTest(label):
                fired.clear()
                vault, state, _ = self.imported('kesinti', mode, tag=label)
                plan = skills.removal_plan(vault, 'kesinti')
                before = self.everything(vault, state)
                with patcher, self.assertRaises(KeyboardInterrupt):
                    skills.remove_skill(vault, state, 'kesinti', plan['plan_sha256'])
                self.assertTrue(fired)
                self.assertEqual(self.everything(vault, state), before)
                skills.remove_skill(vault, state, 'kesinti', plan['plan_sha256'])
                self.assert_gone(vault, 'kesinti')

    def test_errors_carry_no_local_path(self):
        """K5: a failure in (b) to (d) is reported by kind, without the vault's path."""
        vault, state, _ = self.imported('yol')
        plan = skills.removal_plan(vault, 'yol')
        before = self.everything(vault, state)

        def denied(path, target, *args, **kwargs):
            raise PermissionError(13, 'Permission denied', str(path), None, str(target))

        with mock.patch('os.rename', denied), self.assertRaises(ValueError) as raised:
            skills.remove_skill(vault, state, 'yol', plan['plan_sha256'])
        message = str(raised.exception)
        self.assertNotIn(str(self.base), message)
        self.assertNotIn(self.base.name, message)
        self.assertIn('PermissionError', message)
        self.assertIn('EACCES', message)
        self.assertEqual(self.everything(vault, state), before)

    def test_a_path_recorded_twice_with_different_bytes_names_no_file(self):
        vault, state, _ = self.imported('cift')
        data = record(vault)
        files = data['imports']['cift']['files']
        files.append({'path': 'b.md', 'size': 1, 'sha256': hashlib.sha256(b'x').hexdigest()})
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')
        plan = skills.removal_plan(vault, 'cift')
        self.assertNotIn('b.md', {item['path'] for item in plan['delete']})
        self.assertIn(('.agents/skills', 'b.md', 'added'), {(i['root'], i['path'], i['reason']) for i in plan['keep']})


class NameAliasTest(Fixture):
    """Review D2: a record key that names a skill only through case or Unicode folding reaches nothing."""

    def case_insensitive(self, folder):
        probe = folder / 'Harf-Denemesi'
        probe.mkdir()
        try:
            return os.path.lexists(folder / 'harf-denemesi')
        finally:
            probe.rmdir()

    def tampered(self, vault, key, folder_name):
        """A record entry under key whose files are the bytes of the skill folder_name."""
        data = record(vault) if (vault / imports.RECORD).exists() else {'version': 1, 'imports': {}}
        files = [{'path': rel, 'size': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
                 for rel, body in sorted(files_under(vault / '.agents/skills' / folder_name).items())]
        data['imports'][imports.record_key(key)] = {'name': imports._escape(key)[0], 'files': files}
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')

    def test_beyin_skills_by_case_and_normal_form(self):
        vault, state = self.fresh('beyin-harf')
        for root in SKILL_ROOTS:
            write(vault / root / 'beyin-doktor', {'SKILL.md': skill_md('beyin-doktor'), 'a.md': 'a'})
        keys = ('Beyin-Doktor', 'BEYIN-DOKTOR', 'BEYIN', 'Veri-Cek', unicodedata.normalize('NFD', 'Beyin-Kontrol'))
        for key in keys:
            self.tampered(vault, key, 'beyin-doktor')
        before = self.everything(vault, state)
        for key in keys:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, 'Beyin installs this skill'):
                    skills.removal_plan(vault, key)
                with self.assertRaises(ValueError):
                    skills.remove_skill(vault, state, key, '0' * 64)
        self.assertEqual(self.everything(vault, state), before)

    def test_a_users_skill_is_not_reached_through_another_spelling(self):
        for label, folder_name, key in (('harf', 'Notlarim', 'notlarim'),
                                        ('nfd', 'çay', unicodedata.normalize('NFD', 'çay'))):
            with self.subTest(label):
                vault, state = self.fresh('takma-' + label)
                for root in SKILL_ROOTS:
                    write(vault / root / folder_name, {'SKILL.md': skill_md('x'), 'a.md': 'a'})
                self.tampered(vault, key, folder_name)
                own = {root: files_under(vault / root / folder_name) for root in SKILL_ROOTS}
                plan = skills.removal_plan(vault, key)
                aliased = os.path.lexists(vault / '.agents/skills' / key)
                if aliased:  # this file system folds the name: the plan names the alias and refuses
                    self.assertIs(plan['removable'], False)
                    self.assertEqual({item['code'] for item in plan['refused']}, {'name_differs'})
                    with self.assertRaisesRegex(ValueError, 'nothing was written'):
                        skills.remove_skill(vault, state, key, plan['plan_sha256'])
                else:  # nothing under that exact name: only the record entry can go
                    self.assertTrue(plan['record_only'])
                    skills.remove_skill(vault, state, key, plan['plan_sha256'])
                self.assertEqual({root: files_under(vault / root / folder_name) for root in SKILL_ROOTS}, own)
                if label == 'harf' and self.case_insensitive(vault):
                    self.assertTrue(aliased)


class RoundTripTest(Fixture):
    """Decision 11 and invariant I: import, remove, import again; the mirror never reports a conflict."""

    def test_both_modes(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, source = self.imported('tur', mode)
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])
                (vault / '.agents/skills/tur/b.md').write_text('kendi', encoding='utf-8')
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])
                self.apply(vault, state, 'tur')
                result = skills.sync_skills(vault, state, mode)
                self.assertEqual(result['conflicts'], [])
                self.assertNotIn('tur', result['synced'])
                fresh = self.base / ('taze-durum-' + mode)
                self.assertNotIn('tur', skills.sync_skills(vault, fresh, mode)['synced'])
                self.assert_gone(vault, 'tur')
                again = skills.import_skill(vault, state, source, mode=mode)
                self.assertIn('tur', again['synced'])
                self.assertEqual(again['conflicts'], [])
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])
                self.assertEqual(record(vault)['imports']['tur']['tree_sha256'], imports.scan(source)['digest'])


class RandomTreeTest(Fixture):
    """Invariant C and D on generated trees: the plan's sets are what the apply does, byte for byte."""

    TRIALS = 300

    def test_plan_equals_apply(self):
        rng = random.Random(1210)
        letters = 'abcşz'
        for trial in range(self.TRIALS):
            mode = rng.choice(MODES)
            files = {'SKILL.md': skill_md('r')}
            for _ in range(rng.randint(0, 6)):
                depth = rng.randint(0, 2)
                rel = '/'.join(''.join(rng.choice(letters) for _ in range(rng.randint(1, 3))) + '.d'
                               for _ in range(depth))
                rel = (rel + '/' if rel else '') + ''.join(rng.choice(letters) for _ in range(rng.randint(1, 4)))
                files[rel] = bytes(rng.randrange(256) for _ in range(rng.choice((0, 1, 5, 40))))
            files = {rel: data for rel, data in files.items()
                     if not any(other.startswith(rel + '/') for other in files)}
            source = write(self.base / ('rp' + str(trial)) / 'r', files)
            vault, state = self.fresh('r' + str(trial))
            skills.import_skill(vault, state, source, mode=mode)
            folders = [root for root in SKILL_ROOTS if not (vault / root / 'r').is_symlink()]
            for root in folders:
                here = vault / root / 'r'
                for _ in range(rng.randint(0, 4)):
                    present = sorted(rel for rel, data in files_under(here).items() if data != 'link')
                    action = rng.choice(('edit', 'add', 'delete', 'empty', 'folder', 'link', 'same'))
                    target = rng.choice(present) if present else None
                    if action == 'edit' and target:
                        (here / target).write_bytes((here / target).read_bytes() + b'!')
                    elif action == 'same' and target:  # rewritten with the same bytes: still unchanged
                        (here / target).write_bytes((here / target).read_bytes())
                    elif action == 'delete' and target:
                        (here / target).unlink()
                    elif action == 'empty' and target:
                        (here / target).write_bytes(b'')
                    elif action == 'add':
                        write(here, {'ek%d/%d.txt' % (rng.randint(0, 2), rng.randint(0, 99)): 'ek'})
                    elif action == 'folder':
                        (here / ('bos%d' % rng.randint(0, 9))).mkdir(exist_ok=True)
                    elif action == 'link' and POSIX:
                        with contextlib.suppress(FileExistsError):
                            (here / ('bag%d' % rng.randint(0, 9))).symlink_to('SKILL.md')
            entry = record(vault)['imports']['r']
            recorded = {item['path']: (item['size'], item['sha256']) for item in entry['files']}
            expected_delete, expected_keep, contents = set(), set(), {}
            for root in folders:
                for rel, data in files_under(vault / root / 'r').items():
                    contents[root, rel] = data
                    if data != 'link' and recorded.get(rel) == (len(data), hashlib.sha256(data).hexdigest()):
                        expected_delete.add((root, rel))
                    else:
                        expected_keep.add((root, rel))
            with self.subTest(trial=trial, mode=mode):
                plan = skills.removal_plan(vault, 'r')
                self.assertEqual({(i['root'], i['path']) for i in plan['delete']}, expected_delete)
                self.assertEqual({(i['root'], i['path']) for i in plan['keep']}, expected_keep)
                result = skills.remove_skill(vault, state, 'r', plan['plan_sha256'])
                self.assertEqual({(i['root'], i['path']) for i in result['deleted']}, expected_delete)
                self.assertEqual({(i['root'], i['path']) for i in result['kept']}, expected_keep)
                for root in folders:
                    moved = result['moved'][root]
                    survivors = files_under(vault / moved) if (vault / moved).exists() else {}
                    self.assertEqual(survivors, {rel: contents[root, rel] for r, rel in expected_keep if r == root})
                    self.assertEqual((vault / moved).exists(), moved in result['left_in'])
                self.assert_gone(vault, 'r')
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])


class CliTest(Fixture):
    """The source CLI's plan writes nothing, not even a state folder; --plan and --apply exclude each other."""

    def test_source_cli(self):
        vault, state, _ = self.imported('cli')
        missing = self.base / 'cli-durum-yok'
        env = inherited_env(**isolated_env(self.base / 'home'))
        before = tree(vault)

        def cli(*args, state_folder=missing, code=0):
            done = run_python(SOURCE_CLI, ['--vault', vault, '--state', state_folder, *args], vault, env)
            self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
            return json.loads(done.stdout or done.stderr) if code != 2 else done.stderr.decode('utf-8')

        plan = cli('skill-remove', '--name', 'cli')
        self.assertEqual(cli('skill-remove', '--name', 'cli', '--plan'), plan)
        self.assertEqual(plan['plan_sha256'], skills.removal_plan(vault, 'cli')['plan_sha256'])
        self.assertIn('not allowed with', cli('skill-remove', '--name', 'cli', '--plan', '--apply', plan['plan_sha256'],
                                              code=2))
        self.assertIn('no imported skill', cli('skill-remove', '--name', 'yok', code=1)['message'])
        cli('parts')
        self.assertEqual(tree(vault), before)
        self.assertFalse(missing.exists())
        done = cli('skill-remove', '--name', 'cli', '--apply', plan['plan_sha256'], state_folder=state)
        self.assertEqual(done['removed'], 'external/cli')
        self.assert_gone(vault, 'cli')


class InstalledCliTest(Fixture):
    """The evidence flow with the real installer: import, edit, parts, plan, wrong and right digest, import again."""

    def test_installed_flow(self):
        vault, state = self.base / 'Kasa', self.base / 'state'
        vault.mkdir()
        env = inherited_env(**isolated_env(self.base / 'home'))
        done = run_python(INSTALLER, ['--vault', vault, '--state', state], ROOT, env)
        self.assertEqual(done.returncode, 0, done.stderr)

        def beyin(*args, code=0):
            done = run_python(vault / 'beyin.py', args, vault, env)
            self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
            return done.stdout.decode('utf-8').replace('\r\n', '\n') + done.stderr.decode('utf-8')

        source = self.package()
        beyin('--json', 'sync')
        parts_before = beyin('--json', 'parts')
        human_before = beyin('--human', 'parts')
        beyin('--json', 'skill-import', '--source', source)
        (vault / '.agents/skills/ornek/b.md').write_text('kendi', encoding='utf-8')
        write(vault, {'.agents/skills/ornek/ek.md': 'ek'})
        listed = json.loads(beyin('--json', 'parts'))
        self.assertIn('external/ornek', [part['id'] for part in listed['parts']])
        self.assertEqual(json.loads(parts_before)['parts'], listed['parts'][:-1])
        self.assertTrue(beyin('--human', 'parts').startswith(human_before.split('\nBu liste')[0]))
        plan = json.loads(beyin('--json', 'skill-remove', '--name', 'ornek'))
        self.assertIn('plan_sha256', beyin('--human', 'skill-remove', '--name', 'ornek', '--plan'))
        before = tree(vault), tree(state)
        self.assertIn('nothing was written', beyin('--json', 'skill-remove', '--name', 'ornek', '--apply', '1' * 64,
                                                   code=1))
        self.assertEqual((tree(vault), tree(state)), before)
        result = json.loads(beyin('--json', 'skill-remove', '--name', 'ornek', '--apply', plan['plan_sha256']))
        self.assertEqual(files_under(vault / result['moved']['.agents/skills']), {'b.md': b'kendi', 'ek.md': b'ek'})
        self.assert_gone(vault)
        self.assertNotIn('external/ornek', [part['id'] for part in json.loads(beyin('--json', 'parts'))['parts']])
        again = json.loads(beyin('--json', 'skill-import', '--source', source))
        self.assertEqual(again['conflicts'], [])
        self.assertEqual(json.loads(beyin('--json', 'skill-sync'))['conflicts'], [])


if __name__ == '__main__':
    unittest.main()
