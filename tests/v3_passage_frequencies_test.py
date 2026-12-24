#!/usr/bin/env python3
"""One changed note corrects the saved word counts instead of counting the whole vault again (#1534).

The counts decide which notes a prompt gets, so a corrected index must equal a full count exactly.
"""
import hashlib
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_sync as sync

WORDS = ('nebula kalibrasyon mercek ayna bahçe sulama domates plan karar toplantı quartz anchor İstanbul şehir '
         'ölçüm rapor sürüm taslak müşteri fatura').split()


def note(number, text, **fields):
    return dict(dict(id=f'n{number}', revision=1, source=f'notes/n{number}.md', title=f'Not {number}', aliases=[],
                     facts={}, text=text, source_sha256=hashlib.sha256(text.encode()).hexdigest()), **fields)


class FrequencyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-frequencies-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.cache = self.state / passage.CACHE_NAME

    def full(self, pool):
        """The index of the same notes with nothing saved."""
        return passage.build(self.root / 'none', pool, write=False)

    def assertSameIndex(self, index, pool):
        expected = self.full(pool)
        self.assertEqual(index.block_df, expected.block_df)
        self.assertEqual(index.source_df, expected.source_df)
        self.assertEqual(index.passages, expected.passages)
        self.assertEqual(index.head_only, expected.head_only)

    def assertSavedCountsHold(self):
        """Whatever is on disk: its counts are a full count of the notes it says it counted."""
        blob = passage._read_cache(self.cache)
        if blob is None or 'counted' not in blob:
            return
        self.assertEqual(len(blob['counted']), len(blob['records']))
        block, source = {}, {}
        for (_key, entry), mark in zip(blob['records'].items(), blob['counted']):
            if mark == '1':
                passage._count(entry, block, source, 1)
        self.assertEqual((blob['block_df'], blob['source_df']), (block, source))

    def text(self, rng):
        return '\n\n'.join(rng.choice(('', '## ' + rng.choice(WORDS) + '\n')) + ' '.join(rng.choices(WORDS, k=rng.randint(0, 30)))
                           for _ in range(rng.randint(1, 4)))

    def change(self, rng, pool, number):
        """One edit, deletion, new note, move, metadata change or reordering of the pool."""
        kind = rng.choice(('edit', 'edit', 'edit', 'delete', 'add', 'move', 'title', 'order', 'nothing', 'back'))
        at = rng.randrange(len(pool)) if pool else None
        if kind == 'add' or at is None:
            pool.insert(rng.randint(0, len(pool)), note(number, self.text(rng)))
        elif kind == 'delete':
            self.lost = pool.pop(at)
        elif kind == 'edit':
            self.lost = pool[at]
            pool[at] = note(0, self.text(rng), id=pool[at]['id'], source=pool[at]['source'])
        elif kind == 'move':
            pool[at] = dict(pool[at], source=f'tasindi/{number}.md')
        elif kind == 'title':
            pool[at] = dict(pool[at], title=self.text(rng)[:60], aliases=rng.sample(WORDS, 2), facts={'k': rng.choice(WORDS)})
        elif kind == 'order':
            rng.shuffle(pool)
        elif kind == 'back' and self.lost is not None and self.lost['id'] not in {record['id'] for record in pool}:
            pool.append(self.lost)

    def test_random_changes_equal_a_full_count(self):
        corrected = counted = 0
        real = passage._frequencies

        def watched(*args):
            nonlocal corrected, counted
            result = real(*args)
            corrected += bool(result[2])
            counted += result[2] is None
            return result
        for seed in range(int(os.environ.get('BEYIN_FREQUENCY_SEEDS', '12'))):
            rng = random.Random(seed)
            self.lost = None
            self.cache.unlink(missing_ok=True)
            pool = [note(number, self.text(rng)) for number in range(rng.choice((2, 30, 60)))]
            with patch.object(passage, 'UNSAVED_NOTES', rng.choice((0, 3, 32))), \
                    patch.object(passage, 'UNSAVED_CHARS', rng.choice((0, 400, 65536))), \
                    patch.object(passage, '_frequencies', watched):
                for step in range(40):
                    for number in range(rng.choice((0, 1, 1, 1, 2, 12))):
                        self.change(rng, pool, 1000 + step * 20 + number)
                    # A project or another audience ranks its own part of the same notes.
                    asked = pool if rng.random() < .8 else [record for record in pool if rng.random() < .5]
                    hook, write, stopped = rng.random() < .7, rng.random() < .9, rng.random() < .15
                    with self.subTest(seed=seed, step=step, hook=hook, write=write, stopped=stopped):
                        token = runtime._context_deadline.set(time.monotonic() + 600 if hook else None)
                        try:
                            index = passage.build(self.state, asked, write=write, seconds=-1 if stopped else None)
                        except passage.IndexPending:
                            index = None
                        finally:
                            runtime._context_deadline.reset(token)
                        if index is not None:
                            self.assertSameIndex(index, asked)
                        self.assertSavedCountsHold()
        self.assertGreater(corrected, 100, (corrected, counted))

    def counting(self, pool, hook=True):
        """(index, how many notes were counted, how often the cache was written) of one prompt."""
        with patch.object(passage, '_count', wraps=passage._count) as count, \
                patch.object(passage, '_write_cache', wraps=passage._write_cache) as write:
            token = runtime._context_deadline.set(time.monotonic() + 600 if hook else None)
            try:
                index = passage.build(self.state, pool)
            finally:
                runtime._context_deadline.reset(token)
        return index, count.call_count, write.call_count

    def test_one_change_costs_one_note(self):
        pool = [note(number, f'nebula kalibrasyon {number}') for number in range(200)]
        self.assertEqual(self.counting(pool)[1:], (200, 1))
        saved = self.cache.read_bytes()
        self.assertEqual(self.counting(pool)[1:], (0, 0))
        edited = [note(0, 'mercek değişti'), *pool[1:]]
        for name, changed, notes in (('edited', edited, 2), ('deleted', pool[1:], 1), ('added', [*pool, note(900, 'yeni ayna')], 1),
                                     ('moved', [dict(pool[0], source='arsiv/n0.md'), *pool[1:]], 2)):
            with self.subTest(name):
                index, counted, written = self.counting(changed)
                self.assertEqual((counted, written), (notes, 0))
                self.assertSameIndex(index, changed)
                self.assertEqual(self.cache.read_bytes(), saved)  # 100 MB in a real vault: not after every edit

    def test_enough_changes_are_saved(self):
        pool = [note(number, f'nebula kalibrasyon {number}') for number in range(200)]
        self.counting(pool)
        many = [note(number, f'mercek {number}') if number <= passage.UNSAVED_NOTES // 2 else record
                for number, record in enumerate(pool)]
        long = [note(0, 'mercek ' * (passage.UNSAVED_CHARS // 7 + 1)), *pool[1:]]
        for name, changed in (('many notes', many), ('one long note', long)):
            with self.subTest(name):
                self.assertEqual(self.counting(changed)[2], 1)
                self.assertEqual(self.counting(changed)[1:], (0, 0))
                self.assertSavedCountsHold()
        # Outside a prompt nothing waits for the write: `sync --passages` saves every change.
        self.assertEqual(self.counting(pool[1:], hook=False)[2], 1)
        self.assertSavedCountsHold()

    def test_old_versions_of_edited_notes_give_way_at_the_size_limit(self):
        def pool(version):
            return [note(number, f'nebula {number} sürüm {version} ' + 'ayna ' * 20) for number in range(40)]
        self.counting(pool(0))
        limit = int(self.cache.stat().st_size * 1.7)  # room for the notes of today, not for two versions of each
        with patch.object(passage, 'CACHE_MAX_BYTES', limit):
            for version in range(1, 5):
                with self.subTest(version=version):
                    index, _counted, _written = self.counting(pool(version))
                    self.assertSameIndex(index, pool(version))
                    self.assertEqual(index.saved, True)
                    self.assertEqual(self.counting(pool(version))[1:], (0, 0))
                    self.assertLessEqual(self.cache.stat().st_size, limit)
                    self.assertSavedCountsHold()
            # Notes that do not fit by themselves are still reported.
            many = pool(9) + [note(100 + number, 'mercek ' * 40) for number in range(80)]
            self.assertEqual(self.counting(many)[0].saved, passage.OVERSIZED)

    def test_a_small_project_leaves_the_file_to_the_whole_vault(self):
        pool = [note(number, f'nebula mercek {number}') for number in range(400)]
        project = pool[:20] + [note(900, 'yeni proje notu')]
        passage.build(self.state, pool)
        before = self.cache.read_bytes()
        for in_hook in (False, True):
            for limit in (passage.CACHE_MAX_BYTES, len(before) + 50):
                with self.subTest(in_hook=in_hook, limit=limit), patch.object(passage, 'CACHE_MAX_BYTES', limit):
                    if in_hook:
                        with runtime._context_budget(time.monotonic() + 600):
                            index = passage.build(self.state, project)
                    else:
                        index = passage.build(self.state, project)
                    self.assertSameIndex(index, project)
                    self.assertEqual(self.cache.read_bytes(), before)
        with patch.object(passage, '_passages', side_effect=AssertionError('tokenised again')):
            self.assertEqual(passage.build(self.state, pool).sources, 400)
        blob = passage._read_cache(self.cache)
        passage._write_cache(self.cache, dict(blob, counted='1' * 9999, pool=''))  # damaged: not a sign of a larger vault
        self.assertSameIndex(passage.build(self.state, pool), pool)
        self.assertEqual(passage._read_cache(self.cache)['counted'], blob['counted'])
        # An import too large for one prompt is saved step by step, beside the vault's notes.
        with runtime._context_budget(time.monotonic() + 600), self.assertRaises(passage.IndexPending):
            passage.build(self.state, [*project, note(901, 'ikinci yeni not')], seconds=-1)
        saved = passage._read_cache(self.cache)
        self.assertEqual((len(saved['records']), saved['counted']), (401, blob['counted'] + '0'))
        self.assertEqual([saved[name] for name in ('block_df', 'source_df')], [blob[name] for name in ('block_df', 'source_df')])
        self.assertSavedCountsHold()
        self.assertSameIndex(passage.build(self.state, pool + [project[-1]]), pool + [project[-1]])
        passage._write_cache(self.cache, blob)
        with patch.object(passage, 'CACHE_MAX_BYTES', self.cache.stat().st_size + 5), \
                runtime._context_budget(time.monotonic() + 600), self.assertRaises(passage.IndexPending):
            passage.build(self.state, [*project, note(901, 'ikinci yeni not')], seconds=-1)
        self.assertEqual(passage._read_cache(self.cache), blob)  # no room for it: the vault's notes stay
        self.assertSavedCountsHold()

    def test_a_warm_up_reads_no_unchanged_note_and_leaves_no_old_version(self):
        vault = self.root / 'vault'
        vault.mkdir()
        for number in range(12):
            (vault / f'n{number}.md').write_text(f'Nebula kalibrasyon planı {number}.\n', encoding='utf-8')
        engine, now = sync.SyncEngine(vault, self.state), time.time_ns
        for minute in (0, 1):  # the second sync settles the signatures
            with patch.object(sync.time, 'time_ns', side_effect=lambda: now() + minute * 60_000_000_000):
                engine.sync()
        store = runtime.MemoryStore(self.state, vault, read_only=True)
        passage.warm(store)
        blob = passage._read_cache(self.cache)
        # A version no counted pool holds, as another project's prompt or a stopped step can leave behind.
        passage._write_cache(self.cache, dict(blob, counted=blob['counted'] + '0', records=dict(
            blob['records'], eski=[['', 0, 9, 'eskisozcuk', '']])))
        read = []
        original = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda path: read.append(path.suffix) or original(path)):
            self.assertEqual(passage.warm(store)['status'], 'complete')
        self.assertNotIn('.md', read)
        self.assertEqual(passage._read_cache(self.cache), blob)
        (vault / 'n3.md').write_text('---\nvisibility: private\n---\nNebula kalibrasyon planı 3.\n', encoding='utf-8')
        passage.warm(store)  # not synced yet: its signature no longer holds, so it is read and left out
        self.assertEqual(len(passage._read_cache(self.cache)['records']), 11)
        self.assertSavedCountsHold()

    def test_damaged_or_older_counts_are_counted_again(self):
        pool = [note(number, f'nebula kalibrasyon {number}') for number in range(20)]
        self.counting(pool)
        good = self.cache.read_text(encoding='utf-8')
        edited = [note(0, 'mercek değişti'), *pool[1:]]

        def broken(**fields):
            return json.dumps(dict(json.loads(good), **fields))
        blob = json.loads(good)
        first = next(iter(blob['records']))
        cases = dict(short=broken(counted='1'), number=broken(counted=5), missing=broken(source_df=None), empty=broken(block_df={}),
                     negative=broken(source_df=dict.fromkeys(blob['source_df'], 0)),
                     high=broken(block_df={token: number + 5 for token, number in blob['block_df'].items()}),
                     words=broken(block_df=dict.fromkeys(blob['block_df'], 'x')),
                     entry=broken(records=dict(blob['records'], **{first: [['', 0, 0, 5, '']]})),
                     shape=broken(records=dict(blob['records'], **{first: 'x'})))
        for name, text in cases.items():
            for changed in (pool, edited, pool[1:]):
                with self.subTest(name, notes=len(changed), edited=changed is edited):
                    if name in ('empty', 'negative', 'high', 'words') and changed is pool:
                        continue  # nothing to correct: a complete saved index is taken as it is, as before
                    self.cache.write_text(text, encoding='utf-8')
                    index, counted, written = self.counting(changed)
                    self.assertSameIndex(index, changed)
                    if name in ('short', 'number') and changed is pool:
                        self.assertEqual((counted, written), (0, 0))  # the hash of the whole pool still vouches
                        continue
                    self.assertGreaterEqual(counted, len(changed))  # no part of a damaged file is trusted
                    self.assertEqual((written, *self.counting(changed)[1:]), (1, 0, 0))  # and it is repaired once
        # A cache of 3.31.0 has no `counted`; it still serves an unchanged vault and one with new notes.
        blob.pop('counted')
        for changed, notes in ((pool, 0), ([*pool, note(90, 'yeni ayna')], 1), (edited, 20)):
            with self.subTest('3.31.0', notes=notes):
                self.cache.write_text(json.dumps(blob), encoding='utf-8')
                index, counted, _written = self.counting(changed)
                self.assertEqual(counted, notes)
                self.assertSameIndex(index, changed)

    def test_an_older_release_reads_the_new_file(self):
        pool = [note(number, f'nebula {number}') for number in range(20)]
        self.counting(pool)
        blob = json.loads(self.cache.read_text(encoding='utf-8'))
        # What 3.31.0 checks before it takes the saved counts: the version and this hash of the keys in order.
        self.assertEqual(blob['pool'], hashlib.sha256('\n'.join(passage._key(record) for record in pool).encode()).hexdigest())
        self.assertEqual((blob['version'], blob['params']), (passage.CACHE_VERSION, passage._PARAMS))

    def test_edits_left_unsaved_do_not_pile_up_against_the_time_limit(self):
        """One edit before every prompt, where reading the cache alone takes longer than BUILD_SECONDS."""
        vault = self.root / 'vault'
        vault.mkdir()
        paths = [vault / f'n{number}.md' for number in range(60)]
        for number, path in enumerate(paths):
            path.write_text(f'Bahçe sulama notu {number}, domates ve biber.\n', encoding='utf-8')
        (vault / 'hedef.md').write_text('Nebula kalibrasyon planı: önce mercek ölçülür.\n', encoding='utf-8')
        engine, now, slow = sync.SyncEngine(vault, self.state), [0.0], dict(_read_cache=10.0, _key=1.0, _passages=0.0)
        engine.sync()

        def late(name, real):
            def call(*args):
                now[0] += slow[name]
                return real(*args)
            return patch.object(passage, name, call)

        def prompt():
            store = runtime.MemoryStore(self.state, vault, read_only=True)
            result = store.context_for('claude', 'nebula kalibrasyon planı', strict=True, deadline=time.monotonic() + 600)
            self.assertEqual([record['source'] for record in result['records']], ['hedef.md'])
            return store._passage_index is not None
        self.assertTrue(prompt())
        clock = type('Clock', (), {'monotonic': staticmethod(lambda: now[0])})
        with late('_read_cache', passage._read_cache), late('_key', passage._key), \
                late('_passages', passage._passages), patch.object(passage, 'time', clock):
            saves = 0
            for number, path in enumerate(paths[:40]):
                path.write_text(f'Bahçe sulama notu {number} düzeltildi.\n', encoding='utf-8')
                engine.sync()
                before = self.cache.read_bytes()
                with self.subTest(edit=number + 1):
                    self.assertTrue(prompt(), 'the prompt had no passage index and ranked whole notes')
                saves += self.cache.read_bytes() != before
            self.assertEqual(saves, 2)  # an edit takes one note away and adds one: every 17th prompt saves
            slow['_passages'] = 10.0  # the limit still stops what takes long itself
            for path in paths[:3]:
                path.write_text('Bahçe sulama notu yine düzeltildi.\n' + path.name, encoding='utf-8')
            engine.sync()
            self.assertFalse(prompt())

    def test_a_note_that_leaves_the_pool_leaves_the_counts(self):
        """The real path: notes edited, deleted, moved and made private between prompts of one synced vault."""
        vault = self.root / 'vault'
        vault.mkdir()

        def write(name, text, visibility='internal'):
            path = vault / f'{name}.md'
            path.parent.mkdir(exist_ok=True)
            path.write_text(f'---\nid: {Path(name).name}\nkind: note\nvisibility: {visibility}\n---\n{text}\n', encoding='utf-8')
            return path
        paths = [write(f'n{number}', f'Nebula kalibrasyon planı {number}: gizlisözcük{number} aynası.') for number in range(30)]
        engine = sync.SyncEngine(vault, self.state)
        engine.sync()

        def prompt():
            store = runtime.MemoryStore(self.state, vault, read_only=True)
            store.context_for('claude', 'nebula kalibrasyon planı', strict=True, deadline=time.monotonic() + 600)
            index = store._passage_index[1]
            eligible, _ = store._eligible()
            self.assertSameIndex(index, passage.pool(store, eligible))
            return index
        self.assertIn('gizlisozcuk3', prompt().source_df)
        saved = self.cache.read_bytes()
        (vault / 'arsiv').mkdir()
        for change in (lambda: write('n3', 'Nebula kalibrasyon planı artık başka.'), paths[4].unlink,
                       lambda: os.replace(paths[5], vault / 'arsiv/n5.md'),
                       lambda: write('n6', 'Nebula kalibrasyon planı 6: gizlisözcük6 aynası.', 'private')):
            change()
            prompt()  # the edited file is stale until the sync: it already left the pool
            engine.sync()
            index = prompt()
        self.assertEqual([word for word in index.source_df if word.startswith('gizlisozcuk') and word[11:] in ('3', '4', '6')], [])
        self.assertIn('gizlisozcuk5', index.source_df)
        self.assertEqual(self.cache.read_bytes(), saved)


if __name__ == '__main__':
    unittest.main()
