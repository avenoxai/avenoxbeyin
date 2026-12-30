"""Three-way skill mirroring. Even a linked or oversized skill comes from an untrusted vault."""
import builtins
from contextlib import closing, contextmanager
import hashlib
import io
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_skills as skills  # noqa: E402

SIDES = ('.agents', '.claude', '.kiro')
OLD = time.time_ns() - 3600 * 10**9  # Written an hour ago: outside any timestamp-granularity window.
FUTURE = time.time_ns() + 365 * 24 * 3600 * 10**9  # A date an archive, a copy or a fast clock can set.


class SkillsCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-skills-'))).resolve()
        self.fresh('main')

    def fresh(self, tag):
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

    def test_reimport_with_different_case_replaces_stale_baseline(self):
        self.synced_on_a_case_insensitive_disk()
        self.remove('sample', *SIDES)
        source = self.outside / 'fresh-SAMPLE'
        source.mkdir()
        (source / 'SKILL.md').write_text('---\nname: SAMPLE\ndescription: fresh\n---\nfresh\n', encoding='utf-8')
        result = skills.import_skill(self.vault, self.state, source, name='SAMPLE', mode='copy')
        self.assertEqual(result['conflicts'], [])
        self.assertEqual(self.rows(), [('SAMPLE',)])
        for side in SIDES:
            self.assertIn('fresh', self.read(side, 'SAMPLE'))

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

class TreeHashTest(SkillsCase):
    def skill(self, name='sample', files=None):
        files = files or {'SKILL.md': '---\nname: sample\ndescription: test\n---\n# sample\n',
                          'assets/notes.txt': 'reference text\n' * 50, 'run.py': 'print(1)\n'}
        for file, text in files.items():
            os.utime(self.write('.agents', name, text, file), ns=(OLD, OLD))
        return self.vault / '.agents/skills' / name

    def later(self):
        ahead = types.SimpleNamespace(time_ns=lambda: time.time_ns() + 60 * 10**9)
        return mock.patch.object(skills, 'time', ahead)

    def lock_probe(self, record):
        def try_lock(path):
            with closing(sqlite3.connect(self.state / 'skills.sqlite3', timeout=0)) as db:
                try:
                    db.execute('BEGIN IMMEDIATE')
                except sqlite3.OperationalError:
                    record.append(path)
        return try_lock

    @contextmanager
    def opened_vault_files(self, on_open=None):
        vault = os.path.realpath(self.vault) + os.sep
        seen = []
        def watch(open_file):
            def observe(path, *args, **kwargs):
                if not isinstance(path, int):
                    full = os.path.realpath(os.fsdecode(path))
                    if full.startswith(vault):
                        seen.append(full)
                        if on_open:
                            on_open(full)
                return open_file(path, *args, **kwargs)
            return observe

        with (mock.patch.object(os, 'open', watch(os.open)), mock.patch.object(io, 'open', watch(io.open)),
              mock.patch.object(builtins, 'open', watch(builtins.open))):
            yield seen

    def assert_nothing_is_read(self, *names, mode):
        with self.opened_vault_files() as seen:
            self.assert_synced(*names, mode=mode)
        self.assertEqual(seen, [], 'an unchanged skill was read again')

    def test_edits_after_caching_are_still_mirrored(self):
        self.skill()
        with self.later():
            self.sync()
        self.write('.claude', 'sample', 'changed by the user\n', 'assets/notes.txt')
        self.assert_synced('sample')
        for side in SIDES:
            self.assertEqual(self.read(side, 'sample', 'assets/notes.txt'), 'changed by the user\n')

    @unittest.skipIf(os.name == 'nt', 'Windows reports creation time as st_ctime, so a restored mtime is not visible')
    def test_same_size_edit_with_restored_mtime_is_still_mirrored(self):
        self.skill()
        with self.later():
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
        for mode in ('symlink', 'copy'):
            with self.subTest(mode=mode):
                self.fresh(mode)
                self.skill()
                model = self.write('.agents', 'sample', 'weights' * 4096, 'assets/model.bin')
                os.utime(model, ns=(FUTURE, FUTURE))
                self.assert_synced('sample', mode=mode)
                locked = []
                with self.opened_vault_files(on_open=self.lock_probe(locked)):
                    self.sync(mode)
                with self.later():
                    with self.opened_vault_files(on_open=self.lock_probe(locked)):
                        first = self.sync(mode)
                    db = self.state / 'skills.sqlite3'
                    before = db.read_bytes()
                    self.assert_nothing_is_read('sample', mode=mode)
                    self.assertEqual(self.sync(mode), first)
                    self.assertEqual(db.read_bytes(), before)
                self.assertEqual(locked, [], 'skill files were read while the skills database was locked')
                self.write('.agents', 'sample', 'edited', 'assets/model.bin')
                self.assert_synced('sample', mode=mode)
                self.assertNotEqual(db.read_bytes(), before)
                self.assertEqual(self.read('.claude', 'sample', 'assets/model.bin'), 'edited')

    @unittest.skipIf(os.name == 'nt', 'Windows reports creation time as st_ctime')
    def test_just_changed_file_is_not_remembered_until_it_settles(self):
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
                self.close = self.listing.close

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

            def __iter__(self):
                for entry in self.listing:
                    listed.append(entry.name)
                    yield entry
        with mock.patch.object(skills, 'MAX_SKILL_FILES', 10), mock.patch.object(os, 'scandir', counting_scandir):
            result = self.sync('symlink')
        self.assertEqual(result.get('too_large'), ['many'])
        self.assertLess(len(listed), 40, 'the whole folder was listed before the bound applied')

    def test_skill_folder_name_that_is_not_utf8_keeps_sync_working(self):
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


if __name__ == "__main__":
    unittest.main()
