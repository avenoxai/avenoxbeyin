#!/usr/bin/env python3
"""Skill mirroring between the agent folders: what is copied, linked, kept as a conflict or left alone.

Vault content is not trusted: a shared or cloned vault can carry links, very large files or deep trees in the
skill folders. They must not carry anything out of the vault, stop the hook worker or be read again on every event.
"""
import builtins
from contextlib import closing, contextmanager
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
from unittest import mock

from v3_package_helpers import clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_skills as skills  # noqa: E402

SIDES = ('.agents', '.claude', '.kiro')
OLD = time.time_ns() - 3600 * 10**9  # Written an hour ago: outside any timestamp-granularity window.
FUTURE = time.time_ns() + 365 * 24 * 3600 * 10**9  # A date an archive, a copy or a fast clock can set.


class SkillsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-skills-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.fresh('main')

    def fresh(self, tag):
        """A new vault, state and outside folder, so subtests never share leftovers."""
        self.vault, self.state, self.outside = (self.root / tag / name for name in ('vault', 'state', 'outside'))
        for folder in (self.vault, self.state, self.outside):
            folder.mkdir(parents=True)

    def write(self, side, name, text, file='SKILL.md'):
        path = self.vault / side / 'skills' / name / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def read(self, side, name, file='SKILL.md'):
        return (self.vault / side / 'skills' / name / file).read_text(encoding='utf-8')

    def link(self, path, target, directory=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(target, path, target_is_directory=directory)
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable on host')

    def sync(self, mode='copy'):
        return skills.sync_skills(self.vault, self.state, mode=mode)

    def assert_synced(self, *names, mode='copy'):
        result = self.sync(mode)
        self.assertEqual((sorted(result['synced']), result['conflicts']), (sorted(names), []))
        return result

    def remove(self, name, *sides):
        for side in sides or SIDES:
            shutil.rmtree(self.vault / side / 'skills' / name)

    def rows(self, columns='name'):
        with closing(sqlite3.connect(self.state / 'skills.sqlite3')) as db:
            return sorted(db.execute(f'SELECT {columns} FROM skills'))


class MirrorTest(SkillsCase):
    def test_an_edit_on_one_side_reaches_the_others_and_the_old_copy_is_kept(self):
        self.write('.claude', 'sample', 'version 1')
        self.write('.claude', 'sample', 'pass', 'scripts/a.py')
        self.assert_synced('sample')
        self.assertEqual((self.read('.agents', 'sample'), self.read('.agents', 'sample', 'scripts/a.py')),
                         ('version 1', 'pass'))
        self.write('.agents', 'sample', 'version 2')
        self.assert_synced('sample')
        self.assertEqual(self.read('.claude', 'sample'), 'version 2')
        # Backups are beside the skills folder, where no client lists them as a skill.
        self.assertEqual([path.name for path in (self.vault / '.claude/skills').iterdir()], ['sample'])
        backups = list((self.vault / '.claude/.skill-backups').glob('.v3-backup-sample-*'))
        self.assertEqual([(path / 'SKILL.md').read_text(encoding='utf-8') for path in backups], ['version 1'])
        self.write('.claude', 'sample', 'version 3')
        self.assert_synced('sample')
        self.assertEqual(self.read('.agents', 'sample'), 'version 3')

        self.write('.agents', 'sample', 'codex edit')
        self.write('.claude', 'sample', 'claude edit')
        self.assertEqual(self.sync()['conflicts'], ['sample'])
        self.assertEqual((self.read('.agents', 'sample'), self.read('.claude', 'sample')),
                         ('codex edit', 'claude edit'))

    def test_two_different_skills_of_one_name_are_a_conflict_from_the_start(self):
        self.write('.agents', 'sample', 'a')
        self.write('.claude', 'sample', 'b')
        self.assertEqual(self.sync()['conflicts'], ['sample'])
        self.assertEqual((self.read('.agents', 'sample'), self.read('.claude', 'sample')), ('a', 'b'))

    def test_symlink_mode_keeps_one_store_and_falls_back_to_copies(self):
        denied = mock.patch.object(Path, 'symlink_to', side_effect=OSError('Synthetic symlink privilege denial'))
        for name, allowed in (('linked', True), ('fallback', False)):
            with self.subTest(name=name):
                self.fresh(name)
                self.write('.agents', name, 'original')
                if allowed:
                    self.assert_synced(name, mode='symlink')
                else:
                    with denied:
                        self.assert_synced(name, mode='symlink')
                target = self.vault / '.claude/skills' / name
                linked = target.is_symlink()
                self.assertTrue(target.is_dir())
                self.assertFalse(linked and not allowed)
                self.write('.claude', name, 'updated')
                if not linked:
                    self.assert_synced(name, mode='symlink')
                self.assertEqual(self.read('.agents', name), 'updated')

    def test_a_skill_linked_from_outside_is_unmanaged_and_blocks_nothing(self):
        (self.outside / 'SKILL.md').write_text('PRIVATE_CANARY', encoding='utf-8')
        self.link(self.vault / '.claude/skills/external', self.outside)
        result = self.sync()
        self.assertEqual((result['conflicts'], result['unmanaged']), ([], ['external']))
        self.assertFalse((self.vault / '.agents/skills/external').exists())
        self.link(self.vault / '.agents/skills/external', self.outside)  # the same link on both sides
        result = self.sync()
        self.assertEqual((result['conflicts'], result['unmanaged']), ([], ['external']))
        self.link(self.vault / '.agents/skills/sample', self.outside)
        self.write('.claude', 'sample', 'managed')
        result = self.sync()
        self.assertEqual((result['conflicts'], result['unmanaged']), (['sample'], ['external']))

    def test_non_skill_entries_are_unmanaged_not_conflicts(self):
        self.write('.agents', 'sample', 'one')
        self.write('.agents', 'shared_utils', 'pass', 'helper.py')
        (self.vault / '.claude/skills').mkdir(parents=True)
        (self.vault / '.claude/skills/LICENSE-upstream.txt').write_text('upstream license', encoding='utf-8')
        self.assertEqual(self.assert_synced('sample')['unmanaged'], ['LICENSE-upstream.txt', 'shared_utils'])
        self.assertEqual(self.read('.claude', 'sample'), 'one')
        self.assertFalse((self.vault / '.agents/skills/LICENSE-upstream.txt').exists())
        self.assertFalse((self.vault / '.claude/skills/shared_utils').exists())

    def test_managed_skill_losing_skill_md_stays_a_conflict(self):
        self.write('.agents', 'sample', 'one')
        self.assert_synced('sample')
        for side in ('.agents', '.claude'):
            self.write(side, 'sample', 'leftover', 'leftover.txt')
            (self.vault / side / 'skills/sample/SKILL.md').unlink()
        result = self.sync()
        self.assertEqual((result['conflicts'], result['unmanaged']), (['sample'], []))

    def test_mirroring_works_while_an_interrupted_update_left_its_neighbours_out(self):
        spec = importlib.util.spec_from_file_location('v3_skills_alone', SCRIPTS / 'beyin_v3_skills.py')
        alone = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {'beyin_v3_files': None, 'beyin_v3_managed': None}):
            spec.loader.exec_module(alone)
            self.write('.agents', 'sample', 'version 1')
            self.assertEqual(alone.sync_skills(self.vault, self.state, mode='copy')['synced'], ['sample'])
            self.write('.agents', 'sample', 'version 2')
            self.assertEqual(alone.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        self.assertEqual(self.read('.claude', 'sample'), 'version 2')

    def test_parked_folders_from_older_releases_move_out_of_skills_roots(self):
        # Older versions (#157) left backups and half copies inside the roots, where clients list them as skills.
        for side in ('.agents', '.claude'):
            self.write(side, 'sample', 'v1')
        self.write('.claude', '.v3-backup-sample-0123abcd', 'original')
        self.write('.agents', '.v3-skill-k2j3', 'half copy')
        result = self.assert_synced('sample')
        self.assertEqual(sorted(result['relocated_backups']), ['.v3-backup-sample-0123abcd', '.v3-skill-k2j3'])
        for side, name, text in (('.claude', '.v3-backup-sample-0123abcd', 'original'),
                                 ('.agents', '.v3-skill-k2j3', 'half copy')):
            self.assertEqual([path.name for path in (self.vault / side / 'skills').iterdir()], ['sample'])
            self.assertEqual((self.vault / side / '.skill-backups' / name / 'SKILL.md').read_text(encoding='utf-8'),
                             text)
        self.assertNotIn('relocated_backups', self.sync())


class RemovalTest(SkillsCase):
    """A skill removed everywhere frees its name; anything less stays visible."""

    def source(self, text, name='source'):
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        (folder / 'SKILL.md').write_text(text, encoding='utf-8', newline='\n')
        (folder / 'asset.txt').write_text('asset', encoding='utf-8')
        return folder

    def add(self, source, mode='copy', **options):
        return skills.import_skill(self.vault, self.state, source, mode=mode, **options)

    def test_full_removal_prunes_the_state_so_the_skill_can_come_back(self):
        self.write('.agents', 'sample', 'v1')
        self.assert_synced('sample')
        self.remove('sample')
        self.assert_synced()
        self.assertEqual(self.rows(), [])
        self.write('.agents', 'sample', 'v2')
        self.assert_synced('sample')
        self.assertEqual([self.read(side, 'sample') for side in SIDES], ['v2'] * 3)
        self.remove('sample', '.claude')  # one side only: a conflict, not a wish to remove or restore
        result = self.sync()
        self.assertEqual((result['conflicts'], result['synced']), (['sample'], []))
        self.assertFalse((self.vault / '.claude/skills/sample').exists())

    def test_import_keeps_assets_refuses_a_taken_name_and_works_after_full_removal(self):
        self.add(self.source('v1'), name='foo')
        self.assertEqual(self.read('.agents', 'foo', 'asset.txt'), 'asset')
        with self.assertRaises(ValueError):
            self.add(self.source('v2'), name='foo')
        self.assertEqual(self.read('.agents', 'foo'), 'v1')
        self.remove('foo')
        second = self.add(self.source('v2'), name='foo')
        self.assertEqual((second['conflicts'], second['synced']), ([], ['foo']))
        self.assertEqual([self.read(side, 'foo') for side in SIDES], ['v2'] * 3)

    def test_failed_reimport_preserves_the_previous_state_row(self):
        source = self.source('skill')
        self.add(source)
        self.remove('source')
        before = self.rows('name, hash')
        with mock.patch.object(skills, '_copy', side_effect=OSError('simulated copy failure')):
            with self.assertRaisesRegex(OSError, 'simulated copy failure'):
                self.add(source)
        self.assertFalse((self.vault / '.agents/skills/source').exists())
        self.assertEqual(self.rows('name, hash'), before)

    def test_competing_import_cannot_erase_the_winners_state(self):
        source = self.source('skill')
        self.add(source)
        self.remove('source')
        connect, winner = sqlite3.connect, []

        def connect_after_winner(*args, **kwargs):
            with mock.patch.object(sqlite3, 'connect', connect):
                winner.append(self.add(source))
            return connect(*args, **kwargs)

        with mock.patch.object(sqlite3, 'connect', side_effect=connect_after_winner):
            with self.assertRaises(ValueError):
                self.add(source)
        self.assertEqual(winner[0]['synced'], ['source'])
        self.remove('source', '.claude')
        self.assertEqual(self.sync()['conflicts'], ['source'])

    def mirrored(self, side, name):
        """A skill made at one root and linked to the others by symlink mode; skipped where links are not allowed."""
        self.write(side, name, 'v1')
        self.assertIn(name, self.sync('symlink')['synced'])
        if not (self.vault / '.kiro/skills' / name).is_symlink():
            self.skipTest('symlink unavailable on host')

    def test_a_dead_mirror_link_is_not_a_copy_of_a_deleted_skill(self):
        self.mirrored('.claude', 'fatura')  # .agents got a copy, .kiro a link to the Claude folder
        self.remove('fatura', '.claude')
        self.assertEqual(self.sync('symlink')['conflicts'], ['fatura'])
        self.assertEqual(self.read('.agents', 'fatura'), 'v1')
        self.remove('fatura', '.agents')
        self.assert_synced(mode='symlink')
        self.assertEqual([p.name for p in self.vault.glob('.*/skills/*') if not p.name.startswith('.')], [])
        # The name is free again and the new skill reaches every client.
        self.write('.claude', 'fatura', 'v2')
        self.assert_synced('fatura', mode='symlink')
        self.assertEqual([self.read(side, 'fatura') for side in ('.agents', '.kiro')], ['v2', 'v2'])

    def test_deleting_the_linked_original_leaves_no_conflict_and_frees_the_name(self):
        for step in ('sync', 'import'):
            with self.subTest(step=step):
                self.fresh(step)
                self.mirrored('.agents', 'fatura')  # Claude and Kiro hold only links
                self.remove('fatura', '.agents')
                if step == 'sync':
                    self.assertEqual(self.assert_synced(mode='symlink')['unmanaged'], [])
                else:
                    self.assertEqual(self.add(self.source('v2', 'fatura'), mode='symlink')['synced'], ['fatura'])

    def test_only_the_dead_link_of_a_recorded_skill_is_removed(self):
        self.mirrored('.agents', 'canli')
        self.mirrored('.agents', 'tasinan')
        root = self.vault / '.claude/skills'
        (root / 'tasinan').unlink()
        (root / 'tasinan').symlink_to('../../belgeler/tasinan')  # the person's own link, dead for now
        (root / 'kayitsiz').symlink_to('../../.agents/skills/kayitsiz')  # no sync here wrote this one
        result = self.sync('symlink')
        self.assertEqual((result['conflicts'], result['unmanaged']), (['tasinan'], ['kayitsiz']))
        self.assertTrue(all((root / name).is_symlink() for name in ('canli', 'tasinan', 'kayitsiz')))

    def synced_on_a_case_insensitive_disk(self):
        self.write('.agents', 'sample', 'skill')
        if not (self.vault / '.agents/skills/SAMPLE').is_dir():
            self.skipTest('requires a case-insensitive filesystem')
        self.assert_synced('sample')

    def rename_to_upper_case(self, *sides):
        for side in sides:
            root = self.vault / side / 'skills'
            (root / 'sample').rename(root / 'intermediate')
            (root / 'intermediate').rename(root / 'SAMPLE')

    def test_sync_keeps_state_when_a_case_alias_still_resolves(self):
        self.synced_on_a_case_insensitive_disk()
        self.rename_to_upper_case('.agents')
        (self.vault / '.agents/skills/SAMPLE/SKILL.md').unlink()
        self.remove('sample', '.claude', '.kiro')
        result = self.sync()
        self.assertEqual((result['conflicts'], result['unmanaged']), (['sample'], []))
        self.assertEqual(self.rows(), [('sample',)])

    def test_case_rename_cannot_recreate_a_removed_claude_mirror(self):
        self.synced_on_a_case_insensitive_disk()
        self.remove('sample', '.claude')
        self.rename_to_upper_case('.agents', '.kiro')
        result = self.sync()
        self.assertEqual((result['conflicts'], result['synced']), (['sample'], []))
        self.assertFalse((self.vault / '.claude/skills/sample').exists())
        self.assertEqual(self.rows(), [('sample',)])

    def test_case_rename_of_all_copies_keeps_one_state_row(self):
        self.synced_on_a_case_insensitive_disk()
        self.rename_to_upper_case(*SIDES)
        self.write('.claude', 'SAMPLE', 'edited')
        self.assert_synced('sample')
        for side in SIDES:
            self.assertEqual([path.name for path in (self.vault / side / 'skills').iterdir()], ['SAMPLE'])
            self.assertEqual(self.read(side, 'SAMPLE'), 'edited')
        self.assertEqual(self.rows(), [('sample',)])

    def test_sync_refuses_linked_state_database_before_pruning(self):
        self.write('.agents', 'sample', 'skill')
        self.assert_synced('sample')
        database = self.state / 'skills.sqlite3'
        outside = database.replace(self.outside / 'skills.sqlite3')
        self.link(database, outside, directory=False)
        self.remove('sample')
        with self.assertRaisesRegex(ValueError, 'skill state database must not be a symlink'):
            self.sync()
        self.assertEqual(self.rows(), [('sample',)])  # read through the link


class _CrtFile(io.FileIO):
    """A descriptor as the Windows C runtime writes it: text mode turns LF into CRLF."""

    def __init__(self, fd, text):
        super().__init__(fd, 'w')
        self.text = text

    def write(self, data):
        data = bytes(data)
        super().write(data.replace(b'\n', b'\r\n') if self.text else data)
        return len(data)


class WindowsCrt(types.ModuleType):
    """`os` with Windows descriptor semantics, so the newline handling is testable on any host.

    `os.open` without O_BINARY gives a text-mode descriptor, and a text `os.fdopen`
    writes os.linesep (CRLF) on top of that.
    """
    O_BINARY = 0x8000

    def __init__(self):
        super().__init__('os')
        self.text_fds = set()
        self.opened = []

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, flags, mode=0o777, *args, **kwargs):
        # The real descriptor is always binary, so only this double decides the newline
        # translation: on Windows 0x8000 is the real O_BINARY, elsewhere an unrelated flag.
        real_flags = (flags & ~self.O_BINARY) | getattr(os, 'O_BINARY', 0)
        fd = os.open(path, real_flags, mode, *args, **kwargs)
        self.opened.append(path)
        if not flags & self.O_BINARY:
            self.text_fds.add(fd)
        return fd

    def fdopen(self, fd, mode='r', buffering=-1, encoding=None, *args, **kwargs):
        if 'w' not in mode:
            return os.fdopen(fd, mode, buffering, encoding, *args, **kwargs)
        stream = io.BufferedWriter(_CrtFile(fd, fd in self.text_fds))
        if 'b' in mode:
            return stream
        return io.TextIOWrapper(stream, encoding=encoding or 'utf-8', newline='\r\n')


class LinkConfinementTest(SkillsCase):
    """Backups and copies stay inside the vault, and a looping or broken link never wedges the hook queue."""

    def setUp(self):
        super().setUp()
        home = self.root / 'home'
        home.mkdir()
        environment = clean_environ(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1')
        environment.start()
        self.addCleanup(environment.stop)

    def outside_entries(self):
        return sorted(p.relative_to(self.outside).as_posix() for p in self.outside.rglob('*'))

    def drain_one(self):
        """Queue one real hook event and drain it the way the hook worker does."""
        note = self.vault / 'knowledge/a.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('---\ntitle: A\n---\n# A\nhello\n', encoding='utf-8')
        payload = {'hook_event_name': 'Stop', 'session_id': 'synthetic-session', 'cwd': str(self.vault)}
        hook.enqueue_event(self.vault, self.state, payload, 'claude')
        self.assertEqual(hook.drain_queue(self.vault, self.state), {'processed': 1, 'failed': 0, 'pending': 0})
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']

    def test_linked_backup_folder_keeps_parked_skills_in_the_vault(self):
        for side in SIDES:
            with self.subTest(side=side):
                self.fresh('side' + side)
                self.link(self.vault / side / '.skill-backups', self.outside)
                self.write(side, '.v3-backup-planted', 'planted')
                health = self.drain_one()
                self.assertEqual(self.outside_entries(), [])
                self.assertEqual(self.read(side, '.v3-backup-planted'), 'planted')
                self.assertIn('.v3-backup-planted', health['skill_conflicts'])
                self.assertNotIn('relocated_backups', health)

    def test_linked_backup_folder_never_stages_a_copy_outside(self):
        self.link(self.vault / '.claude' / '.skill-backups', self.outside)
        self.write('.agents', 'sample', 'one')
        self.assertIn('sample', self.sync()['conflicts'])
        self.assertEqual(self.outside_entries(), [])
        self.assertFalse((self.vault / '.claude/skills/sample').exists())

    def test_backup_folder_linked_inside_the_vault_is_refused_too(self):
        # A link is never how this folder is made, so even one that stays in the vault
        # must not let parked folders land in another skills root.
        self.link(self.vault / '.agents' / '.skill-backups', self.vault / '.claude' / 'skills')
        parked = self.write('.agents', '.v3-skill-stale', 'stale')
        self.assertIn('.v3-skill-stale', self.sync()['conflicts'])
        self.assertTrue(parked.is_file())
        self.assertFalse((self.vault / '.claude/skills/.v3-skill-stale').exists())

    def test_planted_gitignore_link_is_never_written_through(self):
        backups = self.vault / '.agents' / '.skill-backups'
        self.link(backups / '.gitignore', self.outside / 'created.txt', directory=False)
        self.write('.agents', '.v3-backup-old', 'original')
        self.assertEqual(self.sync()['relocated_backups'], ['.v3-backup-old'])
        self.assertEqual(self.outside_entries(), [])
        self.assertEqual((backups / '.v3-backup-old/SKILL.md').read_text(encoding='utf-8'), 'original')

    def test_backup_gitignore_is_one_plain_pattern_line(self):
        # As this host writes it, and with the Windows C runtime replayed: git strips one trailing CR only,
        # so `*\r\r\n` stops ignoring the backups.
        crt = WindowsCrt()
        for name, system in (('host', os), ('windows', crt)):
            with self.subTest(name=name):
                self.fresh(name)
                self.write('.agents', 'sample', 'one')
                with mock.patch.object(skills, 'os', system):
                    self.assert_synced('sample')
                self.assertEqual((self.vault / '.claude/.skill-backups/.gitignore').read_bytes(), b'*\n')
        self.assertTrue(crt.opened)

    def test_backup_folder_is_never_created_through_a_linked_parent(self):
        # `.agents` leaves the vault while its `skills` link comes back in: the skills root
        # itself is inside, but the backup folder beside it would not be.
        inside = self.vault / 'real-skills'
        parked = inside / '.v3-backup-old/SKILL.md'
        parked.parent.mkdir(parents=True)
        parked.write_text('original', encoding='utf-8')
        self.link(self.outside / 'skills', inside)
        self.link(self.vault / '.agents', self.outside)
        self.assertIn('.v3-backup-old', self.sync()['conflicts'])
        self.assertEqual(self.outside_entries(), ['skills'])
        self.assertTrue(parked.is_file())

    def long_link(self, link, target):
        """A link in the vault that reaches `target` through folders too deep to name.

        Each hop stays short for the OS, but the folder chain is longer than the path limit,
        so a lookup by absolute path cannot follow it while the OS itself still can.
        """
        if os.name == 'nt' or not {os.mkdir, os.open, os.symlink} <= os.supports_dir_fd:
            self.skipTest('needs POSIX folder descriptors')
        try:
            limit = os.pathconf(self.vault, 'PC_PATH_MAX')
        except (OSError, ValueError):
            limit = 4096
        chain = self.vault / '.deep'
        chain.mkdir()
        names, hops = [], ['.hop0']
        # `.hop0` -> `.deep`, then each `hopN` sits two folders above the next one.
        os.symlink('.deep', self.vault / '.hop0')
        fd = os.open(chain, os.O_RDONLY)
        anchor = os.dup(fd)
        try:
            while len(str(chain)) + 201 * len(names) <= limit + 400:
                name = chr(ord('a') + len(names) % 26) * 200
                os.mkdir(name, dir_fd=fd)
                child = os.open(name, os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = child
                names.append(name)
                if len(names) % 2 == 0:
                    hops.append(f'hop{len(hops)}')
                    os.symlink(f'{names[-2]}/{names[-1]}', hops[-1], dir_fd=anchor)
                    os.close(anchor)
                    anchor = os.dup(fd)
            os.symlink(str(target), 'out', dir_fd=fd)
        finally:
            os.close(fd)
            os.close(anchor)
        tail = [names[-1]] if len(names) % 2 else []
        self.link(link, os.path.relpath(self.vault, link.parent) + '/' + '/'.join(hops + tail + ['out']))
        self.assertTrue(link.exists(), 'the OS must follow the long link')

    def test_link_through_folders_past_the_path_limit_never_leaves_the_vault(self):
        # The lookup by absolute name gives up partway and would join the rest as plain names,
        # which looks like a path inside the vault; the OS follows the links out of it.
        cases = {
            'harness folder': lambda: self.long_link(self.vault / '.agents', self.outside),
            'skills root': lambda: self.long_link(self.vault / '.agents/skills', self.outside / 'skills'),
        }
        for label, plant in cases.items():
            with self.subTest(link=label):
                self.fresh('long-' + label.replace(' ', '-'))
                (self.outside / 'skills').mkdir()
                plant()
                self.write('.claude', 'helper', 'vault skill')
                health = self.drain_one()
                self.assertEqual(self.outside_entries(), ['skills'])
                self.assertTrue(health['skill_conflicts'])

    def test_skill_link_through_folders_past_the_path_limit_is_not_imported(self):
        secret = self.outside / 'secret'
        secret.mkdir()
        (secret / 'SKILL.md').write_text('outside the vault', encoding='utf-8')
        (self.vault / '.agents/skills').mkdir(parents=True)
        self.long_link(self.vault / '.agents/skills/secret', secret)
        self.write('.agents', 'good', 'kept')
        result = self.sync()
        self.assertIn('secret', result['unmanaged'])
        self.assertIn('good', result['synced'])
        for side in ('.claude', '.kiro'):
            self.assertFalse(os.path.lexists(self.vault / side / 'skills/secret'))

    def test_overlong_link_chain_does_not_stop_other_skills(self):
        # Python 3.11 resolves a link chain recursively; a very long one must stay one entry.
        (self.vault / 'chain/c0').mkdir(parents=True)
        for index in range(1, 1200):
            self.link(self.vault / f'chain/c{index}', f'c{index - 1}')
        self.link(self.vault / '.claude/skills/deep', os.path.join('..', '..', 'chain', 'c1199'))
        self.write('.agents', 'good', 'kept')
        result = self.sync()
        self.assertIn('good', result['synced'])
        self.assertIn('deep', result['unmanaged'] + result['conflicts'])

    def test_looping_skill_link_does_not_wedge_the_queue(self):
        self.link(self.vault / '.claude/skills/loop', 'loop')
        self.assertEqual(self.drain_one()['skill_unmanaged'], ['loop'])
        self.assertEqual(skills.sync_skills(self.vault, self.state)['unmanaged'], ['loop'])

    def test_looping_or_broken_skills_root_does_not_wedge_the_queue(self):
        for target in ('skills', 'missing'):
            with self.subTest(target=target):
                self.fresh('root-' + target)
                self.link(self.vault / '.kiro/skills', target)
                health = self.drain_one()
                self.assertTrue(health['skill_error'])
                self.assertTrue(health['skill_conflicts'])


class TreeHashTest(SkillsCase):
    """An unchanged skill is not read again, none is read under the database lock, and too large ones are left alone."""

    def skill(self, name='sample', files=None):
        files = files or {'SKILL.md': '---\nname: sample\ndescription: test\n---\n# sample\n',
                          'assets/notes.txt': 'reference text\n' * 50, 'run.py': 'print(1)\n'}
        for file, text in files.items():
            os.utime(self.write('.agents', name, text, file), ns=(OLD, OLD))
        return self.vault / '.agents/skills' / name

    @contextmanager
    def later(self):
        """The mirroring module's clock a minute ahead: files just written have settled."""
        ahead = types.SimpleNamespace(time_ns=lambda: time.time_ns() + 60 * 10**9)
        with mock.patch.object(skills, 'time', ahead):
            yield

    def lock_probe(self, record):
        db_path = self.state / 'skills.sqlite3'

        def try_lock(path):
            other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
            try:
                other.execute('BEGIN IMMEDIATE')
                other.execute('ROLLBACK')
            except sqlite3.OperationalError:
                record.append(path)
            finally:
                other.close()
        return try_lock

    @contextmanager
    def opened_vault_files(self, on_open=None):
        """Every file inside the vault that is opened, by any of the open entry points."""
        vault = os.path.realpath(self.vault) + os.sep
        seen = []
        real_os_open, real_io_open = os.open, io.open

        def note(path):
            try:
                full = os.path.realpath(os.fspath(path))
            except TypeError:
                return
            if full.startswith(vault):
                seen.append(full)
                if on_open:
                    on_open(full)

        def os_open(path, *args, **kwargs):
            note(path)
            return real_os_open(path, *args, **kwargs)

        def io_open(file, *args, **kwargs):
            if not isinstance(file, int):
                note(file)
            return real_io_open(file, *args, **kwargs)

        with mock.patch.object(os, 'open', os_open), mock.patch.object(io, 'open', io_open), \
                mock.patch.object(builtins, 'open', io_open):
            yield seen

    def assert_nothing_is_read(self, *names, mode):
        with self.opened_vault_files() as seen:
            self.assert_synced(*names, mode=mode)
        self.assertEqual(seen, [], 'an unchanged skill was read again')

    def test_unchanged_skill_is_not_read_again(self):
        for mode in ('copy', 'symlink'):
            with self.subTest(mode=mode):
                self.fresh(mode)
                self.skill()
                self.assert_synced('sample', mode=mode)
                # Copies made by the first pass are new files; once their timestamps settle they
                # are seen once more and remembered.
                with self.later():
                    self.sync(mode)
                    self.assert_nothing_is_read('sample', mode=mode)

    def test_edits_after_caching_are_still_mirrored(self):
        self.skill()
        for _ in range(3):
            self.sync()
        self.write('.claude', 'sample', 'changed by the user\n', 'assets/notes.txt')
        self.assert_synced('sample')
        for side in SIDES:
            self.assertEqual(self.read(side, 'sample', 'assets/notes.txt'), 'changed by the user\n')

    @unittest.skipIf(os.name == 'nt', 'Windows reports creation time as st_ctime, so a restored mtime is not visible')
    def test_same_size_edit_with_restored_mtime_is_still_mirrored(self):
        self.skill()
        for _ in range(3):
            self.sync()
        before = (self.vault / '.claude/skills/sample/run.py').stat()
        edited = self.write('.claude', 'sample', 'print(2)\n', 'run.py')
        os.utime(edited, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assert_synced('sample')
        self.assertEqual(self.read('.agents', 'sample', 'run.py'), 'print(2)\n')

    def test_stored_hash_keeps_the_released_format(self):
        """Rollback and update read the same skills table: the digest must not change form."""
        folder = self.skill()
        self.sync()
        digest = hashlib.sha256()
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                digest.update(path.relative_to(folder).as_posix().encode())
                digest.update(b'\0')
                digest.update(path.read_bytes())
        self.assertEqual(self.rows('name, hash'), [('sample', digest.hexdigest())])

    def sparse(self, path, size):
        with open(path, 'wb') as handle:
            handle.truncate(size)

    @contextmanager
    def bounded_memory(self):
        tracemalloc.start()
        try:
            yield
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 32 * 1024 * 1024, 'the skill file was loaded whole')

    def test_large_asset_is_hashed_in_bounded_memory(self):
        self.sparse(self.skill() / 'assets/model.bin', 48 * 1024 * 1024)
        with self.bounded_memory():
            self.assert_synced('sample', mode='symlink')

    @unittest.skipIf(os.name == 'nt', 'a sparse file needs an explicit flag on Windows')
    def test_oversized_skill_is_never_read_and_left_unmanaged(self):
        model = self.skill() / 'model.bin'
        self.sparse(model, skills.MAX_SKILL_BYTES + 1)  # no disk blocks, only an apparent size
        with self.bounded_memory(), self.opened_vault_files() as seen:
            result = self.assert_synced(mode='symlink')
        self.assertNotIn(os.path.realpath(model), seen)
        self.assertEqual((result['unmanaged'], result['too_large']), (['sample'], ['sample']))
        self.assertFalse(os.path.lexists(self.vault / '.claude/skills/sample'))

    def test_skill_over_the_size_or_file_bounds_is_reported_not_mirrored(self):
        big = {'SKILL.md': 'skill\n', 'asset.txt': 'x' * 4096}
        many = {'SKILL.md': 'skill\n', **{f'node_modules/p{i}/index.js': '1' for i in range(40)}}
        for name, files, bound, value in (('big', big, 'MAX_SKILL_BYTES', 1024), ('many', many, 'MAX_SKILL_FILES', 20)):
            with self.subTest(bound=bound):
                folder = self.skill(name, files)
                with mock.patch.object(skills, bound, value):
                    result = self.sync()
                    with self.assertRaisesRegex(ValueError, 'too'):
                        skills.import_skill(self.vault, self.state, folder, name=name + '-copy', mode='copy')
                self.assertIn(name, result['unmanaged'])
                self.assertIn(name, result['too_large'])
                self.assertNotIn(name, result['conflicts'])
                self.assertFalse(os.path.lexists(self.vault / '.claude/skills' / name))
                # Within the bounds again, the same skill mirrors normally.
                self.assertIn(name, self.sync()['synced'])

    def test_skill_contents_are_read_without_holding_the_database_lock(self):
        # Without links sync_skills falls back to a copy, and the first copy reads under the lock.
        self.link(self.state / 'link', self.skill())
        sqlite3.connect(self.state / 'skills.sqlite3').close()
        locked = []
        with self.opened_vault_files(on_open=self.lock_probe(locked)) as seen:
            self.assert_synced('sample', mode='symlink')
        self.assertTrue(seen)
        self.assertEqual(locked, [], 'skill files were read while the skills database was locked')

    def test_future_dated_file_is_remembered_and_never_read_under_the_lock(self):
        """Vault content sets mtimes: a date in the future must not make a skill unrememberable."""
        for mode in ('symlink', 'copy'):
            with self.subTest(mode=mode):
                self.fresh(mode)
                self.skill()
                model = self.write('.agents', 'sample', 'weights' * 4096, 'assets/model.bin')
                os.utime(model, ns=(FUTURE, FUTURE))
                self.assert_synced('sample', mode=mode)
                locked = []
                # Right after mirroring, before the timestamps settle: read again, but never
                # while the skills database is locked.
                with self.opened_vault_files(on_open=self.lock_probe(locked)):
                    self.sync(mode)
                with self.later():
                    with self.opened_vault_files(on_open=self.lock_probe(locked)):
                        self.sync(mode)
                    self.assert_nothing_is_read('sample', mode=mode)
                self.assertEqual(locked, [], 'skill files were read while the skills database was locked')
                # A later edit sets a current mtime and is still mirrored.
                self.write('.agents', 'sample', 'edited', 'assets/model.bin')
                self.assert_synced('sample', mode=mode)
                self.assertEqual(self.read('.claude', 'sample', 'assets/model.bin'), 'edited')

    @unittest.skipIf(os.name == 'nt', 'Windows reports creation time as st_ctime')
    def test_just_changed_file_is_not_remembered_until_it_settles(self):
        """A file changed moments ago can change again within the same timestamp tick."""
        def remembered():
            with closing(sqlite3.connect(self.state / 'skills.sqlite3')) as db:
                return db.execute('SELECT count(*) FROM skill_trees').fetchone()[0]
        self.skill()  # Old mtime, but the change time is now.
        self.sync('symlink')
        self.assertEqual(remembered(), 0)
        with self.later():
            self.sync('symlink')
        self.assertEqual(remembered(), 1)

    def test_flat_folder_past_the_file_bound_is_not_listed_whole(self):
        self.skill('many', {'SKILL.md': 'skill\n', **{f'cache/{i}.bin': '' for i in range(60)}})
        listed = []
        real_scandir = os.scandir

        class counting_scandir:
            def __init__(self, path='.'):
                self.listing = real_scandir(path)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

            def close(self):
                self.listing.close()

            def __iter__(self):
                for entry in self.listing:
                    listed.append(entry.name)
                    yield entry
        with mock.patch.object(skills, 'MAX_SKILL_FILES', 10), mock.patch.object(os, 'scandir', counting_scandir):
            result = self.sync('symlink')
        self.assertEqual(result.get('too_large'), ['many'])
        self.assertLess(len(listed), 40, 'the whole folder was listed before the bound applied')

    def test_skill_folder_name_that_is_not_utf8_keeps_sync_working(self):
        """On Linux a folder name is bytes; one that is not UTF-8 reaches the code as a surrogate."""
        for name in ('good', 'weird'):
            self.skill(name)
        real = skills._real

        def as_on_linux(path):
            found = real(path)
            return Path(str(found).replace(os.sep + 'weird', os.sep + 'w\udcffird')) if found is not None else found
        with mock.patch.object(skills, '_real', as_on_linux):
            self.assert_synced('good', 'weird', mode='symlink')
            with self.later():
                self.sync('symlink')
                self.assert_nothing_is_read('good', 'weird', mode='symlink')
        self.assertEqual(self.rows(), [('good',), ('weird',)])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'only Linux file systems keep names that are not UTF-8')
    def test_real_non_utf8_folder_name_does_not_stop_other_skills(self):
        self.skill('good')
        weird = os.path.join(os.fsencode(self.vault / '.agents/skills'), b'w\xffird')
        try:
            os.mkdir(weird)
        except OSError as exc:
            self.skipTest(f'this file system refuses the name: {exc}')
        with open(os.path.join(weird, b'SKILL.md'), 'wb') as handle:
            handle.write(b'---\nname: weird\ndescription: t\n---\n')
        result = self.sync('symlink')
        self.assertIn('good', result['synced'])
        self.assertNotIn('skill-sync', result['conflicts'])
        with self.later():
            self.assertIn('good', self.sync('symlink')['synced'])
        self.assertIn(('good',), self.rows())


# Every SKILL.md this repository ships through any installer, V2 editions included.
SHIPPED = sorted([*ROOT.glob('template/*/skills/*/SKILL.md'), ROOT / 'scripts/skill.beyin-doktor.windows.md'])
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
# YAML plain scalars may not start with an indicator, and ': ' or ' #' inside one ends the
# value or turns the line into a mapping/comment.
YAML_INDICATORS = tuple('-?:,[]{}#&*!|>\'"%@`')


def frontmatter(path):
    lines = path.read_text(encoding='utf-8').split('\n')
    if lines[0] != '---' or '---' not in lines[1:]:
        raise AssertionError(f'{path}: frontmatter must open and close with ---')
    fields = {}
    for line in lines[1:lines.index('---', 1)]:
        key, separator, value = line.partition(': ')
        if not separator or not NAME.fullmatch(key):
            raise AssertionError(f'{path}: unexpected frontmatter line {line!r}')
        fields[key] = value
    return fields


def mentions(text, name):
    return re.finditer(r'(?<![\w-])' + re.escape(name) + r'(?![\w-])', text)


class SkillDescriptionTest(unittest.TestCase):
    """Agents read the one-line `description` as YAML (#598), and starters only name skills that V3 ships."""

    def test_shipped_skill_frontmatter_is_a_single_line_plain_yaml_scalar(self):
        self.assertTrue(SHIPPED)
        for path in SHIPPED:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                fields = frontmatter(path)
                self.assertEqual(set(fields), {'name', 'description'})
                self.assertTrue(NAME.fullmatch(fields['name']))
                self.assertLessEqual(len(fields['name']), 64)
                if path.name == 'SKILL.md':
                    self.assertEqual(fields['name'], path.parent.name)
                description = fields['description']
                self.assertTrue(0 < len(description) <= 1024, len(description))
                self.assertEqual(description, description.strip())
                self.assertFalse(description.startswith(YAML_INDICATORS), description[:20])
                self.assertNotIn(': ', description)
                self.assertNotIn(' #', description)
                self.assertNotIn('\t', description)
                self.assertFalse(description.endswith(':'))

    def test_starter_boundaries_name_only_shipped_skills_or_say_they_may_be_absent(self):
        spec = importlib.util.spec_from_file_location('beyin_skill_description_installer', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        # beyin-kontrol and veri-cek are carried by the installer itself; template/.agents mirrors them for readers.
        starters = set(installer.STARTER_SKILLS) | {name for name, _ in installer.EMBEDDED_SKILLS}
        root = ROOT / 'template/.agents/skills'
        self.assertEqual(starters, {path.parent.name for path in root.glob('*/SKILL.md')})
        others = sorted({path.parent.name for path in SHIPPED if path.name == 'SKILL.md'} - starters)
        self.assertIn('gecmis-import', others)
        for name in sorted(starters):
            description = frontmatter(root / name / 'SKILL.md')['description']
            groups = [(m.start(), m.end()) for m in re.finditer(r'\([^()]*\)', description)]
            for other in others:
                for mention in mentions(description, other):
                    with self.subTest(skill=name, mentions=other):
                        group = next((description[a:b] for a, b in groups if a < mention.start() < b), '')
                        # "(kasada varsa gecmis-import)": V3 never installs it, a V2 vault may keep it.
                        self.assertIn('varsa', group, description)


if __name__ == '__main__':
    unittest.main()
