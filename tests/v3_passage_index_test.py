"""The on-disk passage index: the same notes as scoring every passage, and never a wrong answer.

The reference is the same query with no index at all: every passage tokenised, held in memory and
scored. bench/passage_index_equality.py compares whole releases the same way on larger vaults.
"""
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_passage_store as index_store  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

WORDS = ('zirkon kovası yedekleme sunucu karar toplantı boy boyum boyumu ev evim kilo kilom claude-mem claudemem e-posta '
         'eposta D-68 d68 ADR-0007 adr0007 kuzey.md ornek.com sürüm güncelleme İstanbul ŞEHİR notlarımızı çalışıyor '
         'deploy release index cache server 2026 v3.31 rapor müşteri ödeme fatura Jev ABC2 .env').split()


def text_of(rng, blocks):
    parts = ['# ' + ' '.join(rng.choices(WORDS, k=2))]
    for _ in range(blocks):
        if rng.random() < .3:
            parts.append('#' * rng.randint(2, 4) + ' ' + ' '.join(rng.choices(WORDS, k=2)))
        filler = [''.join(rng.choices('abcdeıioöuüklmnrst', k=rng.randint(3, 8))) for _ in range(rng.randint(1, 25))]
        parts.append(' '.join(rng.sample(filler + rng.choices(WORDS, k=rng.randint(1, 8)), k=len(filler))) + '.')
    return '\n\n'.join(parts) + '\n'


class IndexCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-passage-index-', ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.path = self.state / index_store.NAME

    def note(self, id, text, folder='knowledge', **extra):
        source = f'{folder}/{id}.md'
        (self.vault / folder).mkdir(parents=True, exist_ok=True)
        (self.vault / source).write_bytes(text.encode('utf-8'))
        previous = {row['id']: row['revision'] for row in self.store._records()}
        record = dict({'id': id, 'source': source, 'text': text, 'title': text.split('\n')[0].strip('# '), 'facts': {},
                       'kind': 'note', 'visibility': 'internal', 'updated_at': '2026-09-20T10:00:00Z'}, **extra)
        if id in previous:
            return self.store.update_task(id, previous[id], {key: record[key] for key in record if key not in ('id', 'source')})
        return self.store.ingest(record)

    def fill(self, count, seed=1):
        rng = random.Random(seed)
        for number in range(count):
            self.note(f'n{number}', text_of(rng, rng.randint(1, 9)), rng.choice(('knowledge', 'daily', 'projects/kuzey')),
                      **({'project': 'kuzey'} if number % 5 == 0 else {}))
        return rng

    def ask(self, query, **options):
        context = passage.context_for(self.store, 'claude', query, **options)
        return [context, context.evidence if hasattr(context, 'evidence') else None, getattr(context, 'wider', None),
                getattr(context, 'extensions', None), passage.loose_ranking(self.store, query, options.get('project'))]

    def reference(self, query, **options):
        with patch.object(index_store, 'read', return_value=(None, 'busy')), patch.object(passage, 'BUILD_SECONDS', 1e6):
            return self.ask(query, **options)

    def documents(self):
        snapshot, _status = index_store.read(self.state, passage._FORMAT)
        return snapshot and snapshot.docs

    def answers_from_index(self, query):
        with patch.object(passage, '_passages', side_effect=AssertionError('tokenised again')):
            return self.ask(query)


class SameNotesTest(IndexCase):
    def test_every_prompt_gets_what_a_full_scan_finds(self):
        rng = self.fill(60)
        prompts = [' '.join(rng.choices(WORDS, k=rng.randint(1, 7))) for _ in range(90)]
        prompts += ['D-68', 'boyum', 'claude-mem nedir', 'ABC2 bak', 'https://ornek.com/a?id=d68 yedekleme', '', 'tamam',
                    text_of(rng, 60), text_of(rng, 200)]
        found = 0
        for number, prompt in enumerate(prompts):
            options = rng.choice(({}, {}, {}, {'project': 'kuzey'}, {'audience': 'public'}, {'limit': 1}, {'statuses': ['archived']}))
            if number % 9 == 0:  # notes change between prompts
                self.note(f'n{rng.randrange(60)}', text_of(rng, 4))
            with self.subTest(prompt=prompt[:80], options=options):
                expected = self.reference(prompt, **options)
                self.assertEqual(self.ask(prompt, **options), expected)
                self.assertEqual(self.ask(prompt, **options), expected)
            found += bool(expected[0]['records'])
        self.assertGreater(found, 50)

    def test_a_pool_past_the_old_size_limit_is_kept(self):
        self.fill(12)
        with patch.object(passage, 'CACHE_MAX_BYTES', 2000):
            first = self.ask('zirkon kovası yedekleme')
            self.assertTrue(first[0]['records'])
            self.assertEqual(self.answers_from_index('zirkon kovası yedekleme'), first)

    def test_a_prompt_reads_only_the_rows_of_its_words(self):
        self.fill(60)
        self.ask('zirkon')
        read = []
        slot = index_store._slot
        with patch.object(index_store, '_slot', lambda db, groups, number: read.append(number) or slot(db, groups, number)):
            self.answers_from_index('zirkon kovası yedekleme')
        self.assertLess(len(read), 10)

    def test_the_projects_own_note_is_found_by_its_name(self):
        """#1549 searches other words than the prompt's own: without the case ending of the project."""
        self.fill(30)
        self.note('kararlar', '# Defter\n\nZirkon kovası burada durur.\n', 'projects/kuzey', project='kuzey', title='Kararlar')
        for prompt in ("Kuzey'in kararları", 'kuzey kararları', "KUZEY’in kararlar", "Kuzey'in kovası"):
            with self.subTest(prompt):
                expected = self.reference(prompt, project='kuzey')
                self.assertEqual(self.ask(prompt, project='kuzey'), expected)
                self.assertEqual(self.ask(prompt, project='kuzey'), expected)
        self.assertEqual(self.ask("Kuzey'in kararları", project='kuzey')[0]['records'][0]['id'], 'kararlar')

    def test_a_product_update_does_not_start_from_zero(self):
        """Every release changes the signature epoch, so no row is known unchanged; the notes still are."""
        self.fill(20)
        SyncEngine(self.vault, self.state).sync()
        first = self.ask('zirkon kovası yedekleme')
        with sqlite3.connect(self.state / 'memory.sqlite3') as db:
            db.execute("UPDATE metadata SET value='another release' WHERE key='source_signature_epoch'")
        db.close()
        with patch.object(passage, '_passages', side_effect=AssertionError('tokenised again')):
            self.assertEqual(self.ask('zirkon kovası yedekleme'), first)

    def test_a_word_the_index_was_not_read_for_is_an_error_not_an_absence(self):
        self.fill(5)
        self.ask('zirkon')
        records = self.store._records()
        index = passage.build(self.state, records, words={'zirkon'})
        with self.assertRaises(LookupError):
            passage.search(index, {'sunucu'})

    def test_an_edit_leaves_no_trace_of_the_old_note(self):
        self.fill(60)
        self.note('gizli', '# Kavanoz\n\nYakamozlu kavanoz yedekleme planı.\n')
        self.ask('zirkon')
        self.assertIn(b'yakamoz', self.path.read_bytes())
        self.note('gizli', '# Sepet\n\nMantarlı sepet yedekleme planı.\n')
        self.assertEqual(self.ask('yakamozlu kavanoz')[0]['records'], [])
        data = self.path.read_bytes()
        self.assertNotIn(b'yakamoz', data)
        self.assertNotIn(b'Kavanoz', data)
        self.assertEqual(len(self.documents()), sum(not r['source'].startswith('daily/') for r in self.store._records()))

    def test_private_deleted_and_moved_notes_go_with_the_next_prompt(self):
        self.fill(20)
        for id in ('a', 'b', 'c'):
            self.note(id, f'# Yakamoz {id}\n\nYakamozlu kavanoz planı {id}.\n')
        self.assertEqual(len(self.ask('yakamozlu kavanoz planı')[0]['records']), 3)
        self.note('a', '# Yakamoz a\n\nYakamozlu kavanoz planı a.\n', visibility='private')
        (self.vault / 'knowledge/b.md').unlink()  # not synced yet
        (self.vault / 'knowledge/c.md').rename(self.vault / 'knowledge/d.md')
        self.assertEqual(self.ask('yakamozlu kavanoz planı')[0]['records'], [])
        self.assertNotIn(b'yakamoz', self.path.read_bytes())

    def test_a_note_that_turns_private_while_the_passages_are_ranked_is_not_delivered(self):
        self.note('a', '# Yakamoz\n\nYakamozlu kavanoz planı.\n')
        self.ask('yakamozlu kavanoz')
        search = passage.search

        def slow(*args, **kwargs):
            (self.vault / 'knowledge/a.md').write_text('---\nprivate: true\n---\n# Yakamoz\n', encoding='utf-8')
            return search(*args, **kwargs)
        with patch.object(passage, 'search', slow):
            self.assertEqual(passage.context_for(self.store, 'claude', 'yakamozlu kavanoz')['records'], [])

    def test_another_scope_does_not_drop_the_other_notes(self):
        self.fill(20)
        self.ask('zirkon')
        before = self.documents()
        self.ask('zirkon', project='kuzey')
        self.assertEqual(self.documents(), before)


class OldCacheTest(IndexCase):
    """Update from 3.31.0 and back."""

    def setUp(self):
        super().setUp()
        self.fill(10)
        records = [r for r in self.store._records() if not r['source'].startswith('daily/')]
        self.old = self.state / passage.CACHE_NAME
        self.old.write_text(json.dumps({'version': passage.CACHE_VERSION, 'params': passage._PARAMS, 'pool': 'x', 'block_df': {},
                                        'source_df': {}, 'records': {passage._key(r): passage._passages(r) for r in records}}),
                            encoding='utf-8')

    def test_its_passages_are_taken_over_and_it_is_deleted(self):
        expected = self.reference('zirkon yedekleme')
        self.assertEqual(self.answers_from_index('zirkon yedekleme'), expected)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.answers_from_index('zirkon yedekleme'), expected)

    def test_it_stays_until_the_index_is_complete(self):
        expected = self.reference('zirkon yedekleme')
        with patch.object(index_store.os, 'open', side_effect=PermissionError('no')):
            self.assertEqual(self.answers_from_index('zirkon yedekleme'), expected)
        self.assertTrue(self.old.exists())
        passage.context_for(self.store, 'claude', 'zirkon', project='kuzey')  # only that project's notes are saved
        self.assertTrue(self.old.exists())
        with patch.object(index_store, 'STEP', 2), patch.object(passage, 'BUILD_SECONDS', -1), \
                runtime._context_budget(time.monotonic() + 60):  # a hook spreads the takeover over prompts
            self.assertEqual(self.answers_from_index('zirkon yedekleme'), expected)
            self.assertTrue(self.old.exists())
            for _ in range(10):
                self.assertEqual(self.answers_from_index('zirkon yedekleme'), expected)
        self.assertFalse(self.old.exists())

    def test_the_standalone_job_reads_it_and_writes_nothing(self):
        before = self.old.read_bytes()
        with patch.object(passage, '_passages', side_effect=AssertionError('tokenised again')):
            context = passage.context_for(self.store, 'claude', 'zirkon yedekleme', write=False)
        self.assertEqual(context, self.reference('zirkon yedekleme')[0])
        self.assertEqual(self.old.read_bytes(), before)
        self.assertFalse(self.path.exists())


class DamageTest(IndexCase):
    QUERIES = ('zirkon kovası yedekleme', 'claude-mem kararı', 'boyum kilom')

    def setUp(self):
        super().setUp()
        self.fill(14)
        self.expected = [self.reference(query) for query in self.QUERIES]
        self.ask(self.QUERIES[0])
        self.sound = self.path.read_bytes()

    def check(self, **options):
        for query, expected in zip(self.QUERIES, self.expected):
            self.assertEqual(self.ask(query, **options), expected)

    def test_flipped_bytes_never_change_an_answer(self):
        rng = random.Random(5)
        noticed = 0
        for _ in range(150):
            data = bytearray(self.sound)
            used = [at for at in (rng.randrange(len(data)) for _ in range(60)) if data[at]] or [100]
            for at in used[:rng.choice((1, 1, 3))]:
                data[at] ^= 1 << rng.randrange(8)
            self.path.write_bytes(data)
            _snapshot, status = index_store.read(self.state, passage._FORMAT, {'zirkon', 'kova', 'yedekl'})
            noticed += status != 'ok'
            query = rng.randrange(len(self.QUERIES))
            self.assertEqual(self.ask(self.QUERIES[query]), self.expected[query])
        self.assertGreater(noticed, 20)

    def test_lost_and_foreign_pages(self):
        size = 4096
        other = self.root / 'other'
        pages = [self.sound[at:at + size] for at in range(0, len(self.sound), size)]
        rng = random.Random(6)
        cases = [b'', b'x', self.sound[:size], self.sound[:len(self.sound) // 2], self.sound[:-size], b'\0' * len(self.sound)]
        for _ in range(12):
            mixed = list(pages)
            mixed[rng.randrange(1, len(mixed))] = rng.choice((b'\0' * size, rng.choice(pages)))
            cases.append(b''.join(mixed))
        # Pages of two commits: what is left when the journal of a killed write is deleted.
        shutil.copytree(self.state, other)
        with patch.object(self, 'state', other):
            self.note('n1', '# Sepet\n\nZirkon kovası.\n')
            records = self.store._records()
            passage.build(other, [r for r in records if not r['source'].startswith('daily/')], whole=True)
        self.fill(14)
        newer = (other / index_store.NAME).read_bytes()
        self.expected = [self.reference(query) for query in self.QUERIES]
        for _ in range(12):
            cases.append(b''.join(rng.choice((self.sound, newer))[at:at + size] for at in range(0, len(newer), size)))
        for number, data in enumerate(cases):
            with self.subTest(number=number):
                self.path.write_bytes(data)
                self.check()
                self.assertIsNotNone(self.documents(), 'the index must recover')

    def test_a_locked_file_is_only_slower(self):
        self.note('n1', '# Sepet\n\nZirkon kovası yedekleme sepeti.\n')
        self.expected = [self.reference(query) for query in self.QUERIES]
        with patch.object(index_store, 'WAIT', 0.05):
            for lock in ('IMMEDIATE', 'EXCLUSIVE'):
                other = sqlite3.connect(self.path, isolation_level=None)
                self.addCleanup(other.close)
                other.execute('BEGIN ' + lock)
                self.check()
                other.close()
        self.assertEqual(self.path.read_bytes(), self.sound)

    def test_a_full_disk_is_only_slower(self):
        self.note('n1', text_of(random.Random(9), 400))
        self.expected = [self.reference(query) for query in self.QUERIES]
        connect = sqlite3.connect

        def full(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.execute('PRAGMA max_page_count=1')
            return db
        with patch.object(index_store.sqlite3, 'connect', full):
            self.check()
        self.check()

    @unittest.skipIf(os.name == 'nt', 'symlinks need a privilege on Windows')
    def test_a_link_in_its_place_is_left_alone(self):
        target = self.root / 'elsewhere'
        target.write_bytes(self.sound)
        self.path.unlink()
        self.path.symlink_to(target)
        self.check()
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_bytes(), self.sound)

    def test_a_folder_in_its_place_is_only_slower(self):
        self.path.unlink()
        self.path.mkdir()
        self.check()


WRITER = '''
import sys, time
sys.path.insert(0, sys.argv[1])
import beyin_v3 as runtime, beyin_v3_passage as passage, beyin_v3_passage_store as index_store
store = runtime.MemoryStore(sys.argv[2], sys.argv[3], read_only=True)
records = [r for r in store._records() if not r['source'].startswith('daily/')]
print('ready', flush=True)
end = time.monotonic() + float(sys.argv[4])
turn = 0
while time.monotonic() < end:
    turn += 1
    # Drops and restores most notes, so that every commit changes rows a prompt reads.
    passage.build(store.state_dir, records[turn % 7:] if turn % 2 else records, whole=True)
'''


class TogetherTest(IndexCase):
    def writer(self, seconds):
        process = subprocess.Popen([sys.executable, '-c', WRITER, str(SCRIPTS), str(self.state), str(self.vault), str(seconds)],
                                   stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), b'ready')
        return process

    def test_two_writers_and_a_reader(self):
        self.fill(40)
        queries = DamageTest.QUERIES
        expected = [self.reference(query) for query in queries]
        writers = [self.writer(3), self.writer(3)]
        turns = 0
        while any(process.poll() is None for process in writers):
            self.assertEqual(self.ask(queries[turns % 3]), expected[turns % 3])
            turns += 1
        self.assertEqual([process.returncode for process in writers], [0, 0])
        self.assertGreater(turns, 5)

    def test_a_killed_writer(self):
        self.fill(40)
        queries = DamageTest.QUERIES
        expected = [self.reference(query) for query in queries]
        rng = random.Random(3)
        for turn in range(12):
            process = self.writer(30)
            time.sleep(rng.random() * .15)
            process.kill()
            process.wait()
            self.assertEqual(self.ask(queries[turn % 3]), expected[turn % 3])
            self.assertIsNotNone(self.documents())


if __name__ == '__main__':
    unittest.main()
