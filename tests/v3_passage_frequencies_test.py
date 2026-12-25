#!/usr/bin/env python3
"""One changed note corrects the saved index instead of counting the whole vault again (#1534).

The counts decide which notes a prompt gets, so a corrected index must equal a full count exactly.
"""
import hashlib
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_passage_store as index_store
import beyin_v3_sync as sync

WORDS = ('nebula kalibrasyon mercek ayna bahçe sulama domates plan karar toplantı quartz anchor İstanbul şehir '
         'ölçüm rapor sürüm taslak müşteri fatura').split()
LOOKUPS = passage._lookups(passage._tokens(' '.join(WORDS)))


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
        self.cache = self.state / index_store.NAME

    def full(self, pool, words):
        """The index of the same notes with nothing saved."""
        return passage.build(self.root / 'none', pool, write=False, words=words)

    def assertSameIndex(self, index, pool, words=LOOKUPS):
        expected = self.full(pool, words)
        self.assertEqual(index.block_df, expected.block_df)
        self.assertEqual(index.source_df, expected.source_df)
        self.assertEqual((index.total, index.sources), (expected.total, expected.sources))
        found, wanted = ([(index_.passage(at)[:4], tokens.count(' '), words.intersection(tokens.split()))
                          for at, tokens in index_.candidates(sorted(words), 1, ())] for index_ in (index, expected))
        self.assertEqual([row for row in found if row[2]], [row for row in wanted if row[2]])  # memory lists all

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
        for seed in range(int(os.environ.get('BEYIN_FREQUENCY_SEEDS', '12'))):
            rng = random.Random(seed)
            self.lost = None
            self.cache.unlink(missing_ok=True)
            pool = [note(number, self.text(rng)) for number in range(rng.choice((2, 30, 60)))]
            for step in range(40):
                for number in range(rng.choice((0, 1, 1, 1, 2, 12))):
                    self.change(rng, pool, 1000 + step * 20 + number)
                # A project or another audience ranks its own part of the same notes.
                whole = rng.random() < .8
                asked = pool if whole else [record for record in pool if rng.random() < .5]
                hook, write, stopped = rng.random() < .7, rng.random() < .9, rng.random() < .15
                with self.subTest(seed=seed, step=step, hook=hook, write=write, stopped=stopped):
                    token = runtime._context_deadline.set(time.monotonic() + 600 if hook else None)
                    try:
                        index = passage.build(self.state, asked, write=write, seconds=-1 if stopped else None,
                                              words=LOOKUPS, whole=whole)
                    except passage.IndexPending:
                        continue
                    finally:
                        runtime._context_deadline.reset(token)
                    self.assertSameIndex(index, asked)

    def prompt(self, pool):
        """(index, how many notes were tokenised) of one prompt."""
        with patch.object(passage, '_passages', wraps=passage._passages) as tokenise:
            index = passage.build(self.state, pool, words=LOOKUPS, whole=True)
        return index, tokenise.call_count

    def test_one_change_costs_one_note(self):
        pool = [note(number, f'nebula kalibrasyon {number}') for number in range(200)]
        self.assertEqual(self.prompt(pool)[1], 200)
        edited = [note(0, 'mercek değişti'), *pool[1:]]
        for name, changed, notes in (('nothing', pool, 0), ('edited', edited, 1), ('deleted', pool[1:], 0),
                                     ('added', [*pool[1:], note(900, 'yeni ayna')], 1),
                                     ('moved', [dict(pool[1], source='arsiv/n1.md'), *pool[2:]], 1)):
            with self.subTest(name):
                index, tokenised = self.prompt(changed)
                self.assertEqual(tokenised, notes)
                self.assertSameIndex(index, changed)
                saved = self.cache.read_bytes()
                index, tokenised = self.prompt(changed)
                self.assertEqual((tokenised, self.cache.read_bytes()), (0, saved))
                self.assertSameIndex(index, changed)

    def test_edits_left_unsaved_do_not_pile_up_against_the_time_limit(self):
        """One edit before every prompt, a locked index and reading that takes longer than BUILD_SECONDS."""
        vault = self.root / 'vault'
        vault.mkdir()
        paths = [vault / f'n{number}.md' for number in range(60)]
        for number, path in enumerate(paths):
            path.write_text(f'Bahçe sulama notu {number}, domates ve biber.\n', encoding='utf-8')
        (vault / 'hedef.md').write_text('Nebula kalibrasyon planı: önce mercek ölçülür.\n', encoding='utf-8')
        engine, now, slow = sync.SyncEngine(vault, self.state), [0.0], dict(read=10.0, _key=1.0, _passages=0.0)
        engine.sync()

        def late(name, module=passage):
            real = getattr(module, name)

            def call(*args, **kwargs):
                now[0] += slow[name]
                return real(*args, **kwargs)
            return patch.object(module, name, call)

        def prompt():
            store = runtime.MemoryStore(self.state, vault, read_only=True)
            result = store.context_for('claude', 'nebula kalibrasyon planı', strict=True, deadline=time.monotonic() + 600)
            self.assertEqual([record['source'] for record in result['records']], ['hedef.md'])
            return store._passage_index is not None
        self.assertTrue(prompt())
        clock = type('Clock', (), {'monotonic': staticmethod(lambda: now[0])})
        with late('read', index_store), late('_key'), late('_passages'), patch.object(passage, 'time', clock), \
                patch.object(index_store, 'save', return_value=False):
            for number, path in enumerate(paths[:40]):
                path.write_text(f'Bahçe sulama notu {number} düzeltildi.\n', encoding='utf-8')
                engine.sync()
                with self.subTest(edit=number + 1):
                    self.assertTrue(prompt(), 'the prompt had no passage index and ranked whole notes')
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
            self.assertSameIndex(index, passage.pool(store, eligible), index.words)
            return self.cache.read_bytes()
        self.assertIn(b'gizlisozcuk3', re.findall(rb'gizlisozcuk\d+', prompt()))
        (vault / 'arsiv').mkdir()
        for change in (lambda: write('n3', 'Nebula kalibrasyon planı artık başka.'), paths[4].unlink,
                       lambda: os.replace(paths[5], vault / 'arsiv/n5.md'),
                       lambda: write('n6', 'Nebula kalibrasyon planı 6: gizlisözcük6 aynası.', 'private')):
            change()
            prompt()  # the edited file is stale until the sync: it already left the pool
            engine.sync()
            data = prompt()
        self.assertEqual({word for word in re.findall(rb'gizlisozcuk\d+', data)} & {b'gizlisozcuk3', b'gizlisozcuk4', b'gizlisozcuk6'}, set())
        self.assertIn(b'gizlisozcuk5', data)

    def test_a_small_project_leaves_the_index_of_the_whole_vault(self):
        pool = [note(number, f'nebula mercek {number}') for number in range(400)]
        new = note(900, 'yeni proje notu')

        def build(asked, vault, whole=False):
            """(notes in the index, notes tokenised) of one prompt."""
            rows = {id(record): hashlib.sha256(repr(record).encode()).digest() for record in vault}
            with patch.object(passage, '_passages', wraps=passage._passages) as tokenise, \
                    runtime._context_budget(time.monotonic() + 600):
                index = passage.build(self.state, asked, words=LOOKUPS, payloads=rows, whole=whole, records=vault)
            self.assertSameIndex(index, asked)
            return len(index_store.read(self.state, passage._FORMAT)[0].docs), tokenise.call_count
        self.assertEqual(build(pool, pool, whole=True), (400, 400))
        vault = [*pool, new]
        self.assertEqual(build([*pool[:20], new], vault), (401, 1))
        self.assertEqual(build(vault, vault, whole=True), (401, 0))
        # Prompts of a project alone still take out the words of notes that were deleted, hidden or edited.
        vault = [note(0, 'mercek degisti'), *pool[1:300], new]
        self.assertEqual(build([vault[0], new], vault), (301, 1))
        self.assertEqual(build(vault, vault, whole=True), (301, 0))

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
        # A version no note holds any more, as another project's prompt or a stopped step can leave behind.
        old = passage._passages(note(99, 'eskisozcuk'))
        self.assertTrue(index_store.save(self.state, passage._FORMAT, 'ok', [(b'x' * 32, b'', old)]))
        self.assertIn(b'eskisozcuk', self.cache.read_bytes())
        read = []
        original = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda path: read.append(path.suffix) or original(path)):
            self.assertEqual(passage.warm(store)['status'], 'complete')
        self.assertNotIn('.md', read)
        self.assertNotIn(b'eskisozcuk', self.cache.read_bytes())
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), 12)
        (vault / 'n3.md').write_text('---\nvisibility: private\n---\nNebula kalibrasyon planı 3.\n', encoding='utf-8')
        passage.warm(store)  # not synced yet: its signature no longer holds, so it is read and left out
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), 11)


if __name__ == '__main__':
    unittest.main()
