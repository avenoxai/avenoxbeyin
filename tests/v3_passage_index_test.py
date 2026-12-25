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
import threading
import time
import unittest
from unittest.mock import ANY, patch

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
        with patch.object(index_store, 'read', return_value=(None, 'busy')), patch.object(passage, 'BUILD_SECONDS', 1e6), \
                patch.object(passage, '_forget_old_cache'):
            return self.ask(query, **options)

    def documents(self):
        snapshot, _status = index_store.read(self.state, passage._FORMAT)
        return snapshot and snapshot.docs

    def words(self):
        """The words the file has rows for."""
        db = sqlite3.connect(self.path)
        try:
            return {word for data, in db.execute('SELECT data FROM postings') for word in index_store._Slot(data).words}
        finally:
            db.close()

    def write(self, name, text):
        path = self.vault / 'knowledge' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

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

    def test_any_way_to_the_same_notes_leaves_the_same_rows(self):
        rng = random.Random(3)
        records = [{'id': f'n{at}', 'source': f'a/n{at}.md', 'title': f'Sepet {at % 7}', 'facts': {}, 'text': text_of(rng, 6)}
                   for at in range(40)]
        added = [(bytes.fromhex(passage._key(record)), bytes([at]) * 32, passage._passages(record))
                 for at, record in enumerate(records)]
        words = {word for _key, _payload, entry in added for item in entry for word in item[3].split()}
        soon = time.monotonic() + 600

        def rows(name, *steps):
            """{word: (its passages by note, how many notes)} after saving the steps in this order."""
            state = self.root / name
            state.mkdir()
            for add, drop in steps:
                snapshot, status = index_store.read(state, 'f')
                gone = {snapshot.by_key[key]: key for key, *_rest in drop} if drop else None
                self.assertTrue(index_store.save(state, 'f', status, add, None, gone, soon))
            snapshot, _status = index_store.read(state, 'f', words)
            self.assertEqual(snapshot.by_key.keys(), {key for key, *_rest in added})
            def places(numbers):
                return sorted((snapshot.docs[n >> index_store.BLOCK_BITS][0], n & index_store.BLOCK_MASK) for n in numbers)
            return {word: (places(body), places(head), docs) for word, (body, head, docs) in snapshot.postings.items()}
        expected = rows('at once', (added, ()))
        self.assertEqual(expected.keys(), words)
        for word, (body, head, docs) in expected.items():
            found = [(key, at, word in item[4].split()) for key, _payload, entry in added
                     for at, item in enumerate(entry) if word in item[3].split()]
            self.assertEqual((body, head), (sorted((key, at) for key, at, only in found if not only),
                                            sorted((key, at) for key, at, only in found if only)))
            self.assertEqual(docs, len({key for key, *_rest in found}))
        with patch.object(index_store, 'STEP', 7), patch.object(index_store, 'GROUP', 16):
            self.assertEqual(rows('in batches', (added[::-1], ())), expected)
            self.assertEqual(rows('with changes', (added[:25], ()), (added[25:], added[3:20]), (added[3:20], ())), expected)

    def test_a_prompt_past_its_time_keeps_a_second_of_work(self):
        # A second tokenises 750 to 1,800 notes. Half of it was thrown away, so 3,000 notes needed more prompts than 3.34.0.
        state = self.root / 'late'
        state.mkdir()
        entry = [(0, 0, 6, 'zirkon', '')]
        added = [(number.to_bytes(32, 'big'), b'', entry) for number in range(1100)]
        self.assertIs(index_store.save(state, 'f', 'missing', added, until=time.monotonic() - 1), False)
        snapshot, _status = index_store.read(state, 'f')
        self.assertEqual(len(snapshot.docs), 1024)

    def test_an_index_of_another_python_is_not_used(self):
        self.fill(3)
        self.ask('zirkon')
        code = ('import sys, unicodedata; sys.path.insert(0, sys.argv[1]); unicodedata.unidata_version = "1.0"\n'
                'import beyin_v3_passage as p; print(p.cache_current(sys.argv[2]))')
        other = subprocess.run([sys.executable, '-B', '-c', code, str(SCRIPTS), str(self.state)], capture_output=True, text=True)
        self.assertEqual((other.stdout.strip(), other.stderr), ('False', ''))
        self.assertTrue(passage.cache_current(self.state))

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

    def test_a_scoped_prompt_takes_out_what_no_note_stands_for(self):
        """It searches one project; a deleted or changed note of any other leaves the file all the same."""
        engine, signed = SyncEngine(self.vault, self.state), self.store._signed_records
        for known in (True, False):  # False: the rows are stored without the digest that recognises them
            for others in (0, 3):
                with self.subTest(known=known, others=others), patch.object(
                        self.store, '_signed_records', signed if known else lambda: (self.store._records(), None)):
                    for number in range(others):
                        self.write(f'kept{number}.md', f'# Kova {number}\n\nzirkon.\n')
                    note = self.write('gone.md', '# Zirkon\n\nquxzavor kova.\n')
                    engine.sync()
                    self.ask('zirkon kova')
                    self.assertIn('quxzavor', self.words())
                    before = len(self.documents())
                    if others:
                        self.write('gone.md', '# Zirkon\n\nquxmidor kova.\n')
                        engine.sync()
                        self.ask('zirkon kova', project='kuzey')
                        self.assertNotIn('quxzavor', self.words())
                        self.ask('zirkon kova')
                        self.assertIn('quxmidor', self.words())
                    note.unlink()
                    engine.sync()
                    self.ask('zirkon kova', project='kuzey')
                    self.assertFalse(self.words() & {'quxzavor', 'quxmidor'})
                    self.assertEqual(len(self.documents()), before - 1)

    def test_another_scope_does_not_drop_the_other_notes(self):
        self.fill(20)
        self.ask('zirkon')
        before = self.documents()
        self.ask('zirkon', project='kuzey')
        self.assertEqual(self.documents(), before)


class OldCacheTest(IndexCase):
    """passages.json of 3.34.0 and earlier: nothing would ever take a deleted note out of it again."""
    QUERY = 'zirkon yedekleme'

    def setUp(self):
        super().setUp()
        self.fill(10)
        self.old = self.state / passage.CACHE_NAME
        self.old.write_text('{"version":3,"params":[900,200,"adffa4ba0483a16c"],"records":{"x":[["Silinen",0,9,"yakamoz",""]]}}',
                            encoding='utf-8')
        self.expected = self.reference(self.QUERY)
        self.assertTrue(self.old.exists())

    def test_the_first_prompt_deletes_it_and_builds_the_index_once(self):
        self.assertEqual(self.ask(self.QUERY), self.expected)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.answers_from_index(self.QUERY), self.expected)

    def test_it_does_not_wait_for_a_complete_index(self):
        with patch.object(passage, 'BUILD_SECONDS', -1), self.assertRaises(passage.IndexPending):
            passage.context_for(self.store, 'claude', self.QUERY)
        self.assertFalse(self.old.exists())
        self.old.write_text('yakamoz', encoding='utf-8')  # a prompt of the old release that ended after the update
        passage.context_for(self.store, 'claude', self.QUERY, project='kuzey')
        self.assertFalse(self.old.exists())

    def test_the_standalone_job_writes_and_deletes_nothing(self):
        before = self.old.read_bytes()
        context = passage.context_for(self.store, 'claude', self.QUERY, write=False)
        self.assertEqual(context, self.expected[0])
        self.assertEqual(self.old.read_bytes(), before)
        self.assertFalse(self.path.exists())

    @unittest.skipIf(os.name == 'nt', 'symlinks need a privilege on Windows')
    def test_a_link_in_its_place_is_left_alone(self):
        target = self.root / 'elsewhere'
        self.old.rename(target)
        self.old.symlink_to(target)
        self.assertEqual(self.ask(self.QUERY), self.expected)
        self.assertTrue(self.old.is_symlink() and target.exists())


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

    def test_no_damage_lasts(self):
        """Each of these looked like a lock or a missing permission, so the file stayed as it was for good."""
        def flipped(at, bit):
            return self.sound[:at] + bytes([self.sound[at] ^ bit]) + self.sound[at + 1:]
        cases = {'format is no UTF-8': flipped(self.sound.index(passage._FORMAT.encode()) + 3, 0x80),
                 'schema format': flipped(47, 0x08), 'write version': flipped(18, 0x40),
                 'read and write version of a WAL file': self.sound[:18] + b'\2\2' + self.sound[20:],
                 'cut within a page': self.sound[:-100]}
        for name, data in cases.items():
            with self.subTest(name):
                self.path.write_bytes(data)
                self.check()
                docs = self.documents()
                self.assertIsNotNone(docs, 'the index must recover')
                doc = min(docs)
                self.assertTrue(index_store.save(self.state, passage._FORMAT, 'ok', gone={doc: docs[doc][0]}))
                self.check()
                self.assertEqual(len(self.documents()), len(docs))

    def test_damage_that_sqlite_reports_without_a_corrupt_code_is_repaired(self):
        text = self.sound.index(passage._FORMAT.encode())
        for name, at, bit in (('schema format', 47, 0x01), ('format text, no UTF-8', text, 0x80), ('format text', text, 0x01)):
            with self.subTest(name):
                data = bytearray(self.sound)
                data[at] ^= bit
                self.path.write_bytes(data)
                self.check()
                self.assertIsNotNone(self.documents(), 'the index must recover')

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

    def test_a_warm_run_finds_the_damage_no_prompt_asked_about(self):
        words = sorted(self.words())
        db = sqlite3.connect(self.path)
        with db:
            db.execute('DELETE FROM postings WHERE slot=(SELECT max(slot) FROM postings)')
        db.close()
        self.assertEqual(passage.warm(self.store)['status'], 'complete')
        self.assertIsNotNone(self.documents())
        self.assertIsNotNone(index_store.read(self.state, passage._FORMAT, words)[0], 'the damage must be gone')

    def test_a_damaged_index_goes_when_no_note_is_left(self):
        db = sqlite3.connect(self.path)
        with db:
            db.execute('UPDATE head SET total=total+1')
        db.close()
        with patch.object(self.store, '_signed_records', return_value=([], None)):
            self.assertEqual(passage.warm(self.store)['status'], 'complete')
        self.assertEqual((self.documents(), self.words()), ({}, set()))

    def updater(self):
        """The lock beyin_v3_update.locked() holds."""
        db = sqlite3.connect(self.state / 'update-lock.sqlite3', timeout=0, isolation_level=None)
        self.addCleanup(db.close)
        return db

    def test_every_write_holds_the_lock_of_the_updater(self):
        """Else a run that is about to create the index does so after a rollback that found none to delete."""
        free = []

        def watched(original):
            def call(*args, **kwargs):
                other = self.updater()
                try:
                    other.execute('BEGIN IMMEDIATE')
                    free.append(original.__name__)
                except sqlite3.OperationalError:
                    free.append(None)
                other.close()
                return original(*args, **kwargs)
            return call
        self.path.unlink()
        with patch.object(index_store, '_create', watched(index_store._create)), \
                patch.object(index_store, '_change', watched(index_store._change)):
            self.check()
            self.path.unlink()
            passage.warm(self.store)
        self.assertEqual(set(free), {None})
        self.assertEqual(len(free), 4)

    def test_nothing_is_written_while_the_updater_works(self):
        self.path.unlink()
        updater = self.updater()
        updater.execute('BEGIN IMMEDIATE')
        self.check()
        self.assertFalse(self.path.exists())
        updater.close()
        self.check()
        self.assertTrue(self.path.exists())

    def test_a_run_that_outlives_a_rollback_leaves_no_index(self):
        self.path.unlink()
        with patch.object(index_store, '__file__', str(self.root / 'gone/beyin_v3_passage_store.py')):
            self.check()
        self.assertFalse(self.path.exists())
        self.check()
        self.assertTrue(self.path.exists())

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


class LateWriterTest(IndexCase):
    """A run read the notes, and then another process took one of them out of the index for good."""

    def test_it_does_not_bring_the_note_back(self):
        signed, passages = self.store._signed_records, passage._passages
        prompt, warm = lambda: self.ask('zirkon kova'), lambda: passage.warm(self.store)
        for number in range(6):
            self.write(f'n{number}.md', f'# Zirkon {number}\n\nkova.\n')
        for run in (prompt, warm):
            for moment in ('notes read', 'note tokenised'):
                for found in ('ok', 'missing', 'damaged', 'foreign', 'never held it'):
                    with self.subTest(run='prompt' if run is prompt else 'warm', moment=moment, found=found):
                        self.path.unlink(missing_ok=True)
                        note = self.write('gone.md', '# Dolap\n\neskihali.\n')
                        if found == 'never held it':
                            note.unlink()
                        SyncEngine(self.vault, self.state).sync()
                        if found in ('ok', 'never held it'):
                            prompt()
                        elif found == 'damaged':
                            self.path.write_bytes(b'x' * 5000)
                        elif found == 'foreign':
                            index_store._create(self.path, 'another format', 0)
                        # No answer to the prompt: a prompt that delivers a note reads it again first.
                        note.write_text('# Dolap\n\nquxzavor.\n', encoding='utf-8')
                        SyncEngine(self.vault, self.state).sync()
                        done = []

                        def another_process():
                            if not done:
                                done.append(1)
                                note.unlink()
                                SyncEngine(self.vault, self.state).sync()
                                passage.warm(runtime.MemoryStore(self.state, self.vault))
                                self.assertEqual(len(self.documents()), 6)

                        def read():
                            rows = signed()
                            if moment == 'notes read':
                                another_process()
                            return rows

                        def tokenised(record):
                            if moment == 'note tokenised':
                                another_process()
                            return passages(record)
                        with patch.object(self.store, '_signed_records', read), patch.object(passage, '_passages', tokenised):
                            run()
                        self.assertTrue(done)
                        self.assertNotIn('quxzavor', self.words())
                        self.assertEqual(len(self.documents()), 6)

    def test_a_note_deleted_while_it_is_written_is_taken_out_by_the_run_that_follows(self):
        """`sync --passages` says it is done while a prompt that still found the note is on its way to the file."""
        self.fill(6)
        self.ask('zirkon kova')
        note = self.write('gone.md', '# Dolap\n\nquxzavor.\n')
        SyncEngine(self.vault, self.state).sync()
        change, answers = index_store._change, []

        def delete_and_clean():
            note.unlink()
            SyncEngine(self.vault, self.state).sync()
            answers.append(passage.warm(runtime.MemoryStore(self.state, self.vault))['status'])

        def slow(*args):
            if not answers and not cleaner.is_alive():
                cleaner.start()
                time.sleep(0.5)
            return change(*args)
        cleaner = threading.Thread(target=delete_and_clean)
        with patch.object(index_store, '_change', slow), patch.object(index_store, 'WAIT', 20.0):
            self.ask('zirkon kova')
            cleaner.join()
        self.assertEqual(answers, ['complete'])
        self.assertNotIn('quxzavor', self.words())

    def test_a_stopped_update_gets_no_index(self):
        """The updater that cancels it may be the old one, which would leave the file behind."""
        self.fill(6)
        journal = self.state / 'update-journal.json'
        journal.write_text('{}', encoding='utf-8')
        expected = self.reference('zirkon kova')
        self.assertEqual(self.ask('zirkon kova'), expected)
        self.assertEqual(passage.warm(self.store)['status'], 'pending')
        self.assertFalse(self.path.exists())
        journal.unlink()
        self.assertEqual(self.ask('zirkon kova'), expected)
        self.assertTrue(self.path.exists())

    def test_a_warm_run_among_other_pythons_ends(self):
        """Two Pythons with other Unicode tables throw out each other's index: neither can finish."""
        self.fill(12)
        build, steps = passage.build, []

        def disturbed(*args, **kwargs):
            steps.append(1)
            self.assertLess(len(steps), 40, 'the run does not end')
            try:
                return build(*args, **kwargs)
            finally:
                if index_store.current(self.state, passage._FORMAT):
                    index_store._create(self.path, 'another format', 0)
        with patch.object(passage, 'build', disturbed), patch.object(passage, 'WARM_STEP_SECONDS', -1.0):
            self.assertEqual(passage.warm(self.store)['status'], 'pending')

    def test_a_locked_index_is_not_called_complete(self):
        note = self.write('gone.md', '# Dolap\n\nquxzavor.\n')
        SyncEngine(self.vault, self.state).sync()
        passage.warm(self.store)
        note.unlink()
        SyncEngine(self.vault, self.state).sync()
        lock = sqlite3.connect(self.path, isolation_level=None)
        lock.execute('BEGIN EXCLUSIVE')
        with patch.object(index_store, 'WAIT', 0.05):
            self.assertEqual(passage.warm(self.store), {'status': 'pending', 'records': 0, 'seconds': ANY})
        lock.close()
        self.assertIn('quxzavor', self.words())
        self.assertEqual(passage.warm(self.store)['status'], 'complete')
        self.assertNotIn('quxzavor', self.words())

    def test_a_run_of_many_steps_finishes(self):
        self.fill(40)
        with patch.object(passage, 'WARM_STEP_SECONDS', -1.0):
            self.assertEqual(passage.warm(self.store)['status'], 'complete')
        self.answers_from_index('zirkon kovası')

    def test_a_warm_run_among_prompts_keeps_what_it_tokenised(self):
        self.fill(30)
        original, made, turn = passage._passages, [], []

        def tokenised(record):
            made.append(record['id'])
            if len(made) % 4 == 3 and len(turn) < 9:
                turn.append(1)
                self.note(f'yeni{len(turn)}', '# Zirkon\n\nkova.\n')
                with patch.object(passage, '_passages', original):
                    passage.context_for(runtime.MemoryStore(self.state, self.vault), 'claude', 'zirkon', fallback_pending=True)
            return original(record)
        with patch.object(passage, '_passages', tokenised), patch.object(passage, 'BUILD_SECONDS', -1.0), \
                patch.object(passage, 'WARM_STEP_SECONDS', 0.02):
            self.assertEqual(passage.warm(self.store)['status'], 'complete')
        self.assertGreater(len(turn), 4)
        self.assertEqual(len(made), len(set(made)))
        passage.warm(self.store)  # the notes that came after its start
        self.answers_from_index('zirkon kova')

    def test_a_prompt_waits_for_a_lock_no_longer_than_it_has_time(self):
        self.fill(5)
        self.ask('zirkon kovası')
        self.note('n1', '# Zirkon\n\nyeni kova.\n')
        waits, connect = [], sqlite3.connect

        class Watched(sqlite3.Connection):
            def execute(self, statement, *args):
                if statement.startswith('PRAGMA busy_timeout='):
                    waits.append(int(statement.partition('=')[2]) / 1000)
                return super().execute(statement, *args)

        def watched(path, *args, **kwargs):
            if 'memory.sqlite3' not in str(path):
                waits.append(kwargs['timeout'])
            return connect(path, *args, factory=Watched, **kwargs)
        with patch.object(index_store.sqlite3, 'connect', watched):
            self.store.context_for('claude', 'zirkon kovası', strict=True, deadline=time.monotonic() + 0.9)
        self.assertGreater(len(waits), 2)
        self.assertLessEqual(max(waits), 0.9 + 1e-6)  # the clock of Windows may not have moved yet
        self.assertEqual(waits[-1], 0)  # less than a second is left, and that belongs to the search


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
        self.assertGreater(turns, 1)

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
            # A prompt waits for nobody: while Windows still holds a file of the killed process, the next ones save.
            for _ in range(20):
                if self.documents() is not None:
                    break
                time.sleep(.05)
                self.assertEqual(self.ask(queries[turn % 3]), expected[turn % 3])
            self.assertEqual(index_store.read(self.state, passage._FORMAT)[1], 'ok')


if __name__ == '__main__':
    unittest.main()
