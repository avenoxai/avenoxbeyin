"""Prompt delivery rechecks live content even after a same-size edit (#1534)."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from v3_product_test import VaultCase
from v3_package_helpers import ROOT, temp_has_change_time
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_search as search
import beyin_v3_sync as sync

_time_ns = time.time_ns
QUERY = 'nebula kalibrasyon planı'

def weak_signature(st):
    """A filesystem whose stat cannot see a rewrite that restores size and mtime."""
    return (st.st_size, st.st_mtime_ns, 0, '0')

class PromptSignatureTest(VaultCase):
    def setUp(self):
        super().setUp()
        for number in range(12):
            self.write(f'other-{number}', f'Bahçe sulama notu {number}: domates ve biber sırası.')
        self.note = self.write('target', 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.')
        self.second = self.write('second', 'Nebula kalibrasyon planı için yedek ayna listesi hazır.')
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.store = self.engine.store
        self.addCleanup(self.store.close)
        self.minutes = 0
        self.sync()
        self.sync()

    def write(self, id, text, visibility='internal'):
        return self.seed(f'{id}.md', f'---\nid: {id}\nkind: note\nvisibility: {visibility}\n---\n{text}\n')

    def sync(self):
        self.minutes += 1
        offset = self.minutes * 60_000_000_000
        with patch.object(sync.time, 'time_ns', side_effect=lambda: _time_ns() + offset):
            self.engine.sync()

    def rewrite(self, path, old, new):
        st, before = path.stat(), path.read_bytes()
        after = before.replace(old.encode('utf-8'), new.encode('utf-8'))
        self.assertNotEqual(after, before)
        self.assertEqual(len(after), len(before))
        path.write_bytes(after)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(weak_signature(path.stat()), weak_signature(st))

    def ids(self, result):
        return {record['id'] for record in result['records']}

    def search(self):
        return self.store.context_for('claude', QUERY, strict=True)

    def opening(self):
        return self.store.snapshot_context(limit=2)

    def test_read_only_selected_notes_and_recheck_visibility(self):
        calls = {'command': lambda: self.store.retrieve(QUERY, explicit=True, limit=2),
                 'list': lambda: self.store.retrieve(QUERY, explicit=True, limit=2, list_mode=True),
                 'opening': lambda: self.store.context_for('claude', QUERY, limit=2),
                 'open notes': self.opening, 'prompt': self.search}
        original, read = Path.read_bytes, []

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)

        for name, call in calls.items():
            read.clear()
            with self.subTest(name), patch.object(Path, 'read_bytes', counted):
                shown = self.ids(call())
                self.assertEqual(len(shown), 2)
                self.assertEqual(set(read), shown)
                if name == 'open notes':
                    self.assertEqual(len(read), 2)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        for name, call in calls.items():
            with self.subTest(name):
                shown = self.ids(call())
                self.assertTrue(shown)
                self.assertNotIn('target', shown)
        self.sync()
        self.assertEqual(self.ids(self.search()), {'second'})

    def test_one_odd_row_does_not_cost_the_opening(self):
        shown = self.ids(self.opening())
        for payload in (b'{"id":"odd","source":"gone.md","visibility":"internal"}', '{"source":"gone.md"}'):
            with self.subTest(payload):
                with self.store._connect() as db:
                    db.execute("INSERT OR REPLACE INTO records VALUES ('odd',?)", (payload,))
                self.assertEqual(self.ids(self.opening()), shown)

    def test_an_opening_shows_no_note_that_changed_or_became_private(self):
        shown = sorted(self.ids(self.opening()))
        first, second = (self.vault / f'{id}.md' for id in shown)
        self.rewrite(first, 'visibility: internal', 'visibility: private ')
        second.unlink()
        result = self.opening()
        self.assertEqual(len(result['records']), 2)
        self.assertFalse(self.ids(result) & set(shown))
        self.assertEqual(result['stale_count'], 2)

    def test_same_size_edit_then_deletion(self):
        self.rewrite(self.note, 'mercek', 'filtre')
        for state in ('changed', 'deleted'):
            if state == 'deleted':
                self.note.unlink()
            result = self.search()
            self.assertEqual((self.ids(result), result['stale_count']), ({'second'}, 1))

    def test_every_match_made_private_delivers_nothing(self):
        for path in (self.note, self.second):
            self.rewrite(path, 'visibility: internal', 'visibility: private ')
        result = self.search()
        self.assertEqual(result['records'], [])

    def test_same_clock_tick_cannot_publish_a_private_note(self):
        # The sync cache cannot see this change on a filesystem with a weak signature.
        with patch.object(sync, '_stat_signature', weak_signature):
            self.sync()
            self.sync()
            self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
            self.sync()
            self.assertEqual(self.ids(self.search()), {'second'})

    def test_note_deleted_during_the_search_is_not_delivered(self):
        original, calls = self.store._eligible, []

        def eligible(*args, **kwargs):
            result = original(*args, **kwargs)
            if not calls:
                self.note.unlink()
            calls.append(1)
            return result
        with patch.object(self.store, '_eligible', eligible):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(self.ids(result), {'second'})

    def test_a_note_made_private_while_the_notes_are_ranked_is_not_delivered(self):
        original = search.rank

        def rank(*args, **kwargs):
            found = original(*args, **kwargs)
            self.note.unlink()
            self.rewrite(self.second, 'visibility: internal', 'visibility: private ')
            return found
        with patch.object(search, 'rank', rank):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['abstained'])

    def test_file_links_follow_the_current_exclusion_rules(self):
        for folder, expected in [('private', {'second'}), ('node_modules', {'second'}), ('Ortak Depo', {'target', 'second'})]:
            moved = self.vault / folder / 'target.md'
            moved.parent.mkdir()
            os.replace(self.note, moved)
            self.link(self.note, moved)
            result = self.search()
            self.assertEqual((self.ids(result), result['stale_count']), (expected, 2 - len(expected)), folder)
            if folder == 'Ortak Depo':
                for name, key in (('index.json', 'excluded_dirs'), ('index-root.json', 'root_excluded_dirs')):
                    config = self.store.state_dir / name
                    config.write_text(json.dumps({key: ['ortak depo']}), encoding='utf-8')
                    self.assertEqual(self.ids(self.search()), {'second'})
                    config.unlink()
            self.note.unlink()
            os.replace(moved, self.note)

    def test_a_linked_folder_is_followed_to_where_it_ends(self):
        for folder, delivered in (('private', {'second'}), ('arsiv', {'second', 'deep'})):
            with self.subTest(folder):
                note = self.write('konu/alt/deep', 'Nebula kalibrasyon planı derin ayna notu.')
                note.write_bytes(note.read_bytes().replace(b'konu/alt/deep', b'deep'))
                self.sync()
                self.sync()
                moved = self.vault / folder
                os.replace(self.vault / 'konu', moved)
                self.link(self.vault / 'konu', moved)
                self.assertEqual(self.ids(self.search()) - {'target'}, delivered)
                (self.vault / 'konu').unlink()
                os.replace(moved, self.vault / 'konu')

    def test_a_companion_snapshot_follows_the_same_link_rule(self):
        probe = self.vault.parent / 'link-probe'
        try:
            probe.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:  # Skip the whole test: a skip inside subTest continues with moved files.
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        probe.unlink()
        for folder, delivered in (('private', []), ('arsiv', ['Last-Session.md'])):
            with self.subTest(folder):
                note = self.vault / 'Echo' / 'Last-Session.md'
                note.parent.mkdir()
                note.write_bytes('# Oturum\n\nNebula devir notu.\n'.encode('utf-8'))
                self.sync()
                self.assertEqual(len(self.store.source_snapshot(['Last-Session.md'])['records']), 1)
                moved = self.vault / folder
                os.replace(note.parent, moved)
                self.link(note.parent, moved)
                result = self.store.source_snapshot(['Last-Session.md'])
                self.assertEqual([Path(record['source']).name for record in result['records']], delivered)
                self.assertEqual(result['stale_excluded'], 0 if delivered else 1)
                note.parent.unlink()
                (moved / 'Last-Session.md').unlink()
                moved.rmdir()

    def link(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            os.replace(target, path)
            self.skipTest(f'symlinks unavailable: {exc.errno}')

    def test_a_locked_index_is_not_waited_for_long(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True, busy_timeout=0.05)
        lock = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute('BEGIN EXCLUSIVE')
        started = time.monotonic()
        self.assertRaises(sqlite3.OperationalError, self.store.context_for, 'claude', QUERY, strict=True)
        self.assertLess(time.monotonic() - started, 2)

    def test_next_match_replaces_a_note_made_private(self):
        def first():
            return self.ids(self.store.context_for('claude', QUERY, strict=True, limit=1))
        (top,) = first()
        paths = {'target': self.note, 'second': self.second}
        self.rewrite(paths[top], 'visibility: internal', 'visibility: private ')
        self.assertEqual(first(), paths.keys() - {top})

    def test_a_read_only_store_verifies_too(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)
        self.addCleanup(self.store.close)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        self.assertEqual(self.ids(self.search()), {'second'})

    def test_undelivered_rewrite_never_reaches_the_prompt(self):
        for number in range(6):
            self.rewrite(self.vault / f'other-{number}.md', 'visibility: internal', 'visibility: private ')
        result = self.store.context_for('claude', 'bahçe sulama domates biber', strict=True)
        self.assertTrue(result['records'])
        self.assertFalse(self.ids(result) & {f'other-{number}' for number in range(6)})

    def opened(self, prompt):
        """(ids that a prompt brings, notes whose files it opened)."""
        original, read = Path.read_bytes, []

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)
        with patch.object(Path, 'read_bytes', counted):
            return self.ids(self.store.context_for('claude', prompt, strict=True)), set(read)

    def test_a_prompt_opens_only_the_notes_it_may_bring(self):
        # On a busy disk or behind a virus scanner every opened file costs a prompt some of its few seconds (#1534).
        words = 'çorba masa duvar yangın ölçü müzik kamp hedef renk gübre poster fener liman köprü saksı'.split()
        for number in range(60):
            self.write(f'kalabalik-{number}', ' '.join(words[(number + step) % len(words)] for step in (0, 3, 7)) + ' listesi.')
        self.sync()
        long = ' '.join(words) + ' sonra yine baktım ama kimse bir şey söylemedi, sen ne dersin bu işe'
        shown, read = self.opened(long)
        self.assertEqual(shown, set())
        self.assertLessEqual(len(read), 1)
        shown, read = self.opened(QUERY)
        self.assertEqual(shown, {'target', 'second'})
        self.assertLessEqual(len(read - shown), 1)
        for number in range(9):
            self.write(f'nebula-{number}', f'Nebula kalibrasyon planı {number}: ' + 'ayna ölçümü tamam. ' * number)
        self.sync()
        shown, read = self.opened(QUERY)
        self.assertEqual((len(shown), read), (3, shown))

    def test_a_note_that_changed_gives_its_place_to_the_next_one(self):
        folder = self.vault / 'konu'
        for number in range(6):
            self.write(f'konu/sira-{number}', f'Nebula kalibrasyon planı {number}: ayna, mercek ve filtre sırası.')
        self.sync()
        self.sync()
        first = self.ids(self.search())
        self.assertEqual(len(first), 3)
        changes = {'edited': lambda path: self.rewrite(path, 'kalibrasyon', 'kalibrasyom'), 'deleted': lambda path: path.unlink(),
                   'private': lambda path: self.rewrite(path, 'visibility: internal', 'visibility: private ')}
        gone = set()
        for name, change in changes.items():
            top = sorted(self.ids(self.search()))[0]
            with self.subTest(name):
                change(next(path for path in self.vault.rglob('*.md') if f'\nid: {top}\n' in path.read_text(encoding='utf-8')))
                gone.add(top)
                shown = self.ids(self.search())
                self.assertEqual(len(shown), 3)
                self.assertFalse(shown & gone)
        os.replace(folder, self.vault / 'tasindi')
        self.assertEqual(self.ids(self.search()), {'target', 'second'} - gone)

    def test_reading_a_note_late_changes_no_answer(self):
        """Notes of one small vocabulary, a third of them changed since the sync: the answer is the one that reading
        every match at once gives."""
        chance = random.Random(5)  # meets the later note, the diary and the notes of a project asked for by name too
        words = sorted({''.join(chance.choice(('ba', 'ko', 'zi', 'tur', 'men', 'şe', 'lağ', 'dö')) for _ in range(3)) for _ in range(40)})
        projects = [word.title() for word in words[:3]]
        for number in range(90):
            some, folder = chance.sample(words, 5), chance.choice(('isler', 'ev', 'daily', 'arsiv'))
            name = f'2026-0{1 + number % 9}-{10 + number // 9}' if folder == 'daily' else f'{some[0].title()} {some[1]} {number}'
            self.seed(f'{folder}/{name}.md', f'---\nid: n{number}\nvisibility: internal\nproject: {chance.choice(projects)}\n'
                      f'updated_at: 2026-0{1 + number % 9}-01\n---\n# {name}\n\n{" ".join(some)} {some[0]}.example.com '
                      f'2026/{400 + number}\n\n{" ".join(chance.sample(words, 6))}.\n')
        self.sync()
        self.sync()
        paths = sorted(path for folder in ('isler', 'ev', 'daily', 'arsiv') for path in (self.vault / folder).glob('*.md'))
        for number, path in enumerate(chance.sample(paths, 30)):
            if number % 3 == 0:
                path.unlink()
            else:
                self.rewrite(path, 'visibility: internal', 'visibility: private ' if number % 3 == 1 else 'visibility: internai')
        if chance.random() < .5:
            os.replace(self.vault / 'arsiv', self.vault / 'tasindi')
        forms = ('{0} {1} ne zaman konuşmuştuk', '{0} hakkında ne biliyoruz', "{0}'yi aç", '{0}.example.com ne durumda', '2026/{2} neydi',
                 '{0} {1} nerede kaldı', '{0} kimdi', '{0} notunu aç', '{0} için ne karar vermiştik', '{3} {0}')
        prompts = [form.format(*(word.title() if chance.random() < .5 else word for word in chance.sample(words, 2)),
                               400 + chance.randrange(90), chance.choice(projects)) for form in forms for _ in range(8)]
        prompts += [' '.join(chance.choices(words, k=30)) for _ in range(4)]
        brought = 0
        for prompt in prompts:
            for project in (None, projects[0]):
                with self.subTest(prompt, project=project):
                    late = self.store.context_for('claude', prompt, strict=True, project=project)
                    with patch.object(self.store, '_homepage_dependent', lambda records: True):  # every match is read at once
                        early = self.store.context_for('claude', prompt, strict=True, project=project)
                    brought += bool(late['records'])
                    late.pop('stale_count'), early.pop('stale_count')  # of the notes that were looked at
                    self.assertEqual(late, early)
        self.assertGreater(brought, 10)

    def crowd(self):
        paths = [self.write(f'crowd-{number}', 'zorblax başka konu listesi mercek filtre.') for number in range(6)]
        self.write('rare', '# x\nzorblax kurulum adımı mercek.')
        self.sync()
        self.sync()
        for path in paths:
            self.rewrite(path, 'visibility: internal', 'visibility: private ')

    def rare(self):
        return self.store.context_for('claude', 'zorblax', strict=True)

    def test_a_filesystem_without_a_change_time_is_searched_as_before(self):
        def stats(st, **fields):
            return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_ino=0, st_reparse_tag=0, **fields)

        def fat(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            tick = st.st_mtime_ns - st.st_mtime_ns % 2_000_000_000
            return stats(st, st_mtime_ns=tick, st_ctime_ns=tick)

        def windows(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            return stats(st, st_mtime_ns=st.st_mtime_ns, st_ctime_ns=1_700_000_000_000_000_001, change_time=False)
        for source_stat in (fat, windows):
            with self.subTest(source_stat.__name__), patch.object(runtime, 'source_stat', source_stat), \
                    patch.object(sync, 'source_stat', source_stat):
                self.crowd()
                result = self.rare()
                self.assertEqual(self.ids(result), {'rare'})
                self.assertEqual(result['stale_count'], 6)

    @unittest.skipUnless(temp_has_change_time(), 'the temporary folder is on a filesystem without a change time')
    def test_undelivered_rewrite_no_longer_affects_ranking(self):
        self.crowd()
        result = self.rare()
        self.assertEqual(self.ids(result), {'rare'})
        self.assertEqual(result['stale_count'], 6)
        self.sync()
        with self.store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='crowd-0'").fetchone()
        self.assertEqual(json.loads(payload)['visibility'], 'private')

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_without_a_change_time_the_creation_time_is_used(self):
        for reader in (lambda: lambda path, follow_symlinks: 0, Mock(side_effect=OSError)):
            with patch.object(runtime, '_windows_change_time', reader):
                self.assertEqual(runtime._stat_signature(runtime.source_stat(self.note)),
                                 runtime._stat_signature(os.stat(self.note)))

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_an_unreadable_change_time_is_never_settled(self):
        read = runtime._windows_change_time()
        before = time.time_ns()
        self.assertGreaterEqual(read(self.vault / 'missing.md'), before)

    def test_a_link_is_not_followed_when_the_scan_asks_not_to(self):
        link = self.vault / 'link.md'
        try:
            link.symlink_to(self.note)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        before = runtime.source_stat(link, follow_symlinks=False).st_ctime_ns
        self.note.write_bytes(self.note.read_bytes() + b'more')
        self.assertEqual(runtime.source_stat(link, follow_symlinks=False).st_ctime_ns, before)

    @unittest.skipUnless(os.name == 'nt', 'Windows handles')
    def test_reading_many_notes_leaves_no_handle_open(self):
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

        def handles():
            count = wintypes.DWORD()
            self.assertTrue(kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)))
            return count.value
        runtime.source_stat(__file__)
        before = handles()
        for _ in range(500):
            runtime.source_stat(__file__)
        self.assertLess(handles() - before, 100)

class WindowsChangeTimeTest(unittest.TestCase):
    def test_read_change_time_and_release_only_valid_handles(self):
        kernel = Mock()
        with patch.object(ctypes, 'WinDLL', return_value=kernel, create=True):
            read = runtime._windows_change_time.__wrapped__()

        for handle in (None, wintypes.HANDLE(-1).value):
            kernel.CreateFileW.return_value = handle
            with patch.object(time, 'time_ns', return_value=42):
                self.assertEqual(read('note.md'), 42)
            kernel.CloseHandle.assert_not_called()

        kernel.CreateFileW.return_value = 7
        tick = 116_444_736_000_000_001  # 100 ns after the Unix epoch
        for ok, change, expected in ((True, tick, 100), (False, tick, 0), (True, 0, 0)):
            def information(handle, kind, info, size):
                info[3] = change
                return ok

            kernel.GetFileInformationByHandleEx.side_effect = information
            follow = bool(change)
            self.assertEqual(read('note.md', follow_symlinks=follow), expected)
            _, access, share, _, creation, flags, _ = kernel.CreateFileW.call_args.args
            self.assertEqual((access, share, creation, flags), (0x80, 7, 3, 0x02000000 if follow else 0x02200000))
            kernel.CloseHandle.assert_called_once_with(7)
            kernel.CloseHandle.reset_mock()

if __name__ == '__main__':
    unittest.main()
