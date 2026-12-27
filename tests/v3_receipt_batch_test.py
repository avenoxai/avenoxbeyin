"""The readers of the receipt table: privacy of each ref, bounded scans, and the hint that names the newest."""
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_sync_test import MODULE, load_module

sys.path.insert(0, str(MODULE.parent))
from beyin_v3_index import dir_key
import beyin_v3_projections as projections
from beyin_v3_projections import _hidden_ref_sources, latest_receipts, recent_receipts

class ReceiptReader(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.vault / 'receipts').mkdir()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL);
            CREATE INDEX source_lookup ON markdown_sources(source);
            CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        ''')
        self.scans = []
        self.db.set_trace_callback(lambda sql: self.scans.append(sql)
                                  if sql == 'SELECT source FROM markdown_sources' else None)

    def clear(self):
        for table in ('records', 'markdown_sources', 'receipts', 'metadata'):
            self.db.execute('DELETE FROM ' + table)

    def record(self, source, **metadata):
        self.db.execute('INSERT OR REPLACE INTO records VALUES (?,?)',
                        (source, json.dumps({'source': source, **metadata})))
        self.db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (source, source))

    def setting(self, key, values):
        self.db.execute('INSERT INTO metadata VALUES (?,?)', (key, json.dumps(values)))

    def receipt(self, number, ref='notes/public.md', session='selected'):
        ident = f'event-{number:03d}'
        event = {'event_id': ident, 'summary': ident, 'refs': [ref] if isinstance(ref, str) else ref,
                 'created_at': '2026-10-31T12:00:00Z', 'session': session}
        self.db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps(event)))
        path = self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.write_text('Synthetic receipt.\n', encoding='utf-8')
        return path

    def test_excluded_ancestors_in_any_spelling(self):
        alias = unicodedata.normalize('NFD', 'ARÇLAR-i-ı')
        self.setting(projections.EXCLUDED_DIRS_ROW, [dir_key('araclar'), dir_key('Arçlar-İ-I')])
        below = ['araclar/arac.py', 'araclar/not.md', 'araclar/NOT.MD', 'araclar/veri.json', 'ARACLAR/alt/arac.sh',
                 alias + '/NOT.MD', alias + '/ARAC.PY', alias + '\\veri.json']
        beside = ['notlar/arac.py', 'notlar/not.md', 'araclar.md', 'notlar/araclar']
        self.assertEqual(_hidden_ref_sources(self.db, below + beside), set(below))
        self.db.execute('DROP TABLE markdown_sources')
        self.assertEqual(_hidden_ref_sources(self.db, below), set(below))

    def test_latest_skips_missing_refs_but_stops_after_a_bounded_walk(self):
        live = 'notlar/genel.md'
        self.record(live, visibility='internal')
        (self.vault / 'notlar').mkdir()
        (self.vault / live).write_text('Genel not.\n', encoding='utf-8')
        self.receipt(0, live)
        for number in range(1, 3001):
            self.receipt(number, [live, f'eski/not-{number}.md'])
            if number == 100:
                self.assertEqual(next(latest_receipts(self.db, self.vault))[1]['event_id'], 'event-000')
        with patch.object(projections, '_hidden_ref_sources', wraps=_hidden_ref_sources) as gate:
            self.assertIsNone(next(latest_receipts(self.db, self.vault), None))
        self.assertLessEqual(sum(len(call.args[1]) for call in gate.call_args_list), 3 * 1024)

    def test_alias_scans_stay_bounded_across_hidden_batches(self):
        for number in range(1000):
            self.record(f'notes/{number}.md', visibility='private' if number else 'public')
        for spelling, expected in [('notes/0.md', 'event-199'), ('notes/1.md', 'event-000'), ('NOTES/1.MD', 'event-000')]:
            with self.subTest(spelling=spelling):
                self.db.execute('DELETE FROM receipts')
                for number in range(200):
                    self.receipt(number, spelling if number else 'notes/0.md')
                self.scans.clear()
                _, event = next(latest_receipts(self.db, self.vault))
                self.assertEqual(event['event_id'], expected)
                self.assertLessEqual(len(self.scans), 1 if expected == 'event-199' else 5)

    def test_privacy_and_sources_are_rechecked_after_each_yield(self):
        changes = ('visibility', 'alias-index', 'unreadable', 'provenance',
                   'excluded-directory', 'excluded-script', 'missing-source', 'symlink-source')
        for change in changes:
            with self.subTest(change=change):
                self.clear()
                self.record('notes/public.md', visibility='public')
                if change not in ('alias-index', 'excluded-script'):
                    self.record('vendor/target.md', visibility='public')
                # First skip a private receipt so the first yielded public receipt
                # comes from an expanded batch that also inspected the next target.
                self.record('notes/hidden.md', visibility='private')
                self.receipt(4, 'notes/hidden.md')
                self.receipt(3)
                target = self.receipt(2, 'VENDOR/TARGET.MD' if change == 'alias-index'
                                      else 'vendor/target.py' if change == 'excluded-script' else 'vendor/target.md')
                self.receipt(1)
                reader = latest_receipts(self.db, self.vault)
                self.assertEqual(next(reader)[1]['event_id'], 'event-003')
                if change in ('visibility', 'alias-index'):
                    self.record('vendor/target.md', visibility='private')
                elif change == 'missing-source':
                    target.unlink()
                elif change == 'symlink-source':
                    replacement = self.vault / 'replacement.md'
                    replacement.write_text('Synthetic replacement.\n', encoding='utf-8')
                    target.unlink()
                    try:
                        target.symlink_to(replacement)
                    except OSError as exc:
                        self.skipTest('Symlinks unavailable: ' + str(exc))
                elif change.startswith('excluded-'):
                    self.setting('index_excluded_dirs', ['vendor'])
                else:
                    self.setting({'unreadable': 'index_unreadable_sources',
                                  'provenance': 'receipt_view_sources'}[change], ['vendor/target.md'])
                self.assertEqual([event['event_id'] for _, event in reader], ['event-001'])

    def test_sessions_order_and_missing_sources_stay_filtered(self):
        self.record('notes/public.md', visibility='public')
        self.receipt(5, session='other')
        self.receipt(4).unlink()
        self.receipt(3)
        self.receipt(2, session='other')
        self.receipt(1)
        self.assertEqual([event['event_id'] for _, event in latest_receipts(
            self.db, self.vault, {'selected'})], ['event-003', 'event-001'])

    def test_private_and_untrusted_aliases_use_unicode_casefold(self):
        source = 'knowledge/Özel-öğüşç-İ-ı-ß.md'
        alias = 'KNOWLEDGE/öZEL-ÖĞÜŞÇ-i\u0307-ı-SS.MD'
        for metadata in ({'visibility': 'private'}, {'trust': 'untrusted'}, {'trusted': False},
                         {'status': 'untrusted'}, {'kind': 'untrusted'}):
            with self.subTest(metadata=metadata):
                self.record(source, **metadata)
                self.assertEqual(_hidden_ref_sources(self.db, [source, alias]), {source, alias})

    def test_private_and_unreadable_sources_are_hidden_under_every_spelling(self):
        pairs = (('case', 'knowledge/ozel.md', 'KNOWLEDGE/OZEL.MD'),
            ('nfc-nfd', 'knowledge/Özel.md', unicodedata.normalize('NFD', 'knowledge/Özel.md')),
            ('İ-i', 'knowledge/İstanbul.md', 'knowledge/istanbul.md'), ('I-ı', 'knowledge/Işık.md', 'knowledge/ışık.md'),
            ('ı-i', 'knowledge/ısı.md', 'knowledge/isi.md'),)
        for name, source, alias in pairs:
            for state in ('private', 'unreadable', 'public'):
                with self.subTest(name=name, state=state):
                    self.clear()
                    if state == 'unreadable':
                        self.setting('index_unreadable_sources', [source])
                    else:
                        self.record(source, visibility=state)
                    for refs in ([alias], [alias, source]):
                        self.assertEqual(_hidden_ref_sources(self.db, refs), set() if state == 'public' else set(refs))

    def test_alias_lookup_works_while_a_caller_iterates_the_same_connection(self):
        # SQLite cannot register a function while a statement is open on the connection.
        self.record('knowledge/ozel.md', visibility='private')
        self.db.execute('INSERT INTO receipts VALUES (?,?)', ('r', json.dumps({'refs': ['KNOWLEDGE/OZEL.MD']})))
        for ident in 'stuv':  # the cursor reads one row ahead: later calls run with it still open
            self.db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps({'refs': ['knowledge/yok.md']})))
        hidden = [_hidden_ref_sources(self.db, json.loads(payload)['refs'])
                  for (payload,) in self.db.execute('SELECT payload FROM receipts ORDER BY id')]
        self.assertEqual(hidden, [{'KNOWLEDGE/OZEL.MD'}] + [set()] * 4)

    def test_existing_receipt_alias_is_hidden_without_sync_or_rewrite(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/ozel.md').write_text('Synthetic private note.\n', encoding='utf-8')
        self.record('knowledge/ozel.md', visibility='private')
        self.receipt(1, 'KNOWLEDGE/OZEL.MD')
        before = self.db.execute('SELECT payload FROM receipts').fetchall()
        self.assertEqual(list(latest_receipts(self.db, self.vault)), [])
        item, = recent_receipts(self.db, vault=self.vault, today=date(2026, 10, 31))['items']
        self.assertEqual((item['refs'], item['refs_withheld']), ([], {'private': 1, 'missing': 0}))
        self.assertEqual(self.db.execute('SELECT payload FROM receipts').fetchall(), before)

    def test_large_ref_batch_only_withholds_private_aliases(self):
        visibilities = ({'visibility': 'private'}, {}, {'visibility': 'internal'}, {'visibility': 'public'})
        refs, hidden = ['knowledge/missing.md'], set()
        for number in range(505):
            source = 'knowledge/note-%d.md' % number
            metadata = visibilities[number % 4]
            self.record(source, **metadata)
            refs += [source, source.upper()]
            if metadata.get('visibility') == 'private':
                hidden.update(refs[-2:])
        self.assertEqual(_hidden_ref_sources(self.db, refs), hidden)

class ReceiptHeadTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'receipts').mkdir(parents=True)
        for ref in ('one.md', 'two.md'):
            (self.vault / ref).write_text('Public control.', encoding='utf-8')
        self.engine = load_module().SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.db = sqlite3.connect(self.state / 'memory.sqlite3')
        self.addCleanup(self.db.close)

    def add(self, ident, stamp='2026-05-06T00:00:00Z', *, ref='one.md', session='alpha', legacy=False):
        event = dict(event_id=ident, created_at=stamp, session=session, harness='claude',
                     refs=[ref], summary='Claim for ' + ident)
        path = self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.write_text(projections.render_receipt(event), encoding='utf-8')
        if legacy:
            self.change('INSERT OR REPLACE INTO receipts VALUES (?,?)', ident, json.dumps(event))
        return path

    def change(self, statement, *values):
        with self.db:
            self.db.execute(statement, values)

    def sync(self):
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')

    def latest(self, sessions=None, *, reads=None):
        loaded = []
        original = json.loads

        def decode(payload, *args, **kwargs):
            obj = original(payload, *args, **kwargs)
            if isinstance(obj, dict) and 'event_id' in obj and 'summary' in obj:
                loaded.append(obj['event_id'])
            return obj
        with patch.object(projections.json, 'loads', decode):
            result = projections.current_receipt(self.db, self.vault, self.state, sessions)
        if reads is not None:
            self.assertEqual(len(loaded), reads)
        return result[1]['event_id'] if result else None

    def test_warm_session_loads_one_claim_even_for_equal_instants(self):
        for i in range(40):
            self.add(f'b-{i:03d}')
        self.add('c', '2026-05-05T22:00:00-02:00', session='beta')
        self.add('z', '2026-05-06T01:59:59.999999+02:00')
        self.add('a', '2026-05-06T00:00:00')
        self.sync()
        self.db.execute('PRAGMA query_only=ON')
        self.assertEqual(self.latest(reads=1), 'c')
        self.assertEqual(self.latest({'beta'}, reads=1), 'c')
        self.assertEqual(self.latest({'alpha'}), 'b-039')
        self.assertIsNone(self.latest(set()))

    def test_old_writer_replay_edit_and_forget_invalidate_even_before_sync(self):
        self.add('initial')
        self.sync()
        self.add('z-last', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-last')
        raw, = self.db.execute("SELECT payload FROM receipts WHERE id='initial'").fetchone()
        self.change("UPDATE receipts SET payload=? WHERE id='initial'", raw.replace('2026-05-06', '2026-05-07'))
        self.assertEqual(self.latest(), 'initial')
        self.add('initial', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        self.change("DELETE FROM receipts WHERE id='z-last'")
        self.assertEqual(self.latest(), 'initial')
        self.assertFalse(self.db.execute("SELECT 1 FROM metadata WHERE key='receipt_head_v1'").fetchone())

    def test_private_changed_removed_and_quarantined_heads_do_not_shadow_other_work(self):
        self.add('earlier')
        head = self.add('newest', ref='two.md')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'newest')
        other = self.vault / 'two.md'
        original = other.read_bytes()
        other.write_text('---\nvisibility: private\n---\nNo longer visible.', encoding='utf-8')
        self.assertEqual(self.latest(), 'earlier')
        other.write_bytes(original)
        self.assertEqual(self.latest(reads=1), 'newest')
        raw = head.read_bytes()
        head.write_bytes(raw.replace(b'"internal"', b'"private"'))
        self.assertEqual(self.latest(), 'earlier')
        head.unlink()
        self.assertEqual(self.latest(), 'earlier')
        head.write_bytes(raw)
        self.change("INSERT INTO receipt_view_receipts VALUES ('newest')")
        self.assertEqual(self.latest(), 'earlier')

    def test_a_receipt_from_a_clock_that_ran_ahead_is_not_the_latest(self):
        now = 1_778_000_000  # 2026-05-05
        with patch.object(projections.time, 'time', lambda: now + 365 * 86400):
            self.add('earlier', '2026-05-04T10:00:00Z')
            self.add('wrong-year', '2027-05-05T10:00:00Z')
            self.sync()
            self.assertEqual(self.latest(), 'wrong-year')
        with patch.object(projections.time, 'time', lambda: now):
            self.assertEqual(self.latest(), 'earlier')  # the stored hint still names the other one
            self.add('today', '2026-05-05T16:00:00Z')
            self.engine.sync(full=True)  # reports the stored sync time in the future once
            self.assertEqual(self.latest(reads=1), 'today')
            self.assertEqual(self.latest({'alpha'}), 'today')
        with patch.object(projections.time, 'time', lambda: now - 7 * 365 * 86400):
            self.assertIsNotNone(self.latest())  # a clock that runs behind still shows a receipt

    def test_rollback_corrupt_or_missing_hints_and_disabled_trigger_are_safe(self):
        self.add('earlier')
        self.sync()
        query = "SELECT value FROM metadata WHERE key='receipt_head_v1'"
        restored, = self.db.execute(query).fetchone()
        self.add('newest')
        self.sync()
        hint, = self.db.execute(query).fetchone()
        self.assertRegex(hint, r'^[0-9]+:[0-9a-f]{64}$')
        with self.assertRaises(RuntimeError), self.db:
            self.db.execute("DELETE FROM receipts WHERE id='newest'")
            self.assertEqual(self.latest(), 'earlier')
            raise RuntimeError('abort')
        self.assertEqual(self.latest(reads=1), 'newest')
        older = self.db.execute("SELECT rowid FROM receipts WHERE id='earlier'").fetchone()[0]
        for bad in ('', 'not a locator', str(older) + ':' + hint.split(':')[1], restored):
            with self.subTest(hint=bad):
                self.change("UPDATE metadata SET value=? WHERE key='receipt_head_v1'", bad)
                self.assertEqual(self.latest(), 'newest')
                self.sync()  # a full sync repairs it
                self.assertEqual(self.latest(reads=1), 'newest')
        self.change("DELETE FROM metadata WHERE key='receipt_head_v1'")
        self.assertEqual(self.latest(), 'newest')
        self.sync()
        self.change('DROP TRIGGER invalidate_receipt_head_insert')
        self.add('z-new', legacy=True)
        self.assertEqual(self.latest(), 'z-new')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-new')

    def test_hint_does_not_extend_candidate_or_reference_budget(self):
        self.add('earlier')
        path = self.add('newest')
        self.sync()
        path.unlink()
        with patch.object(projections, 'LATEST_RECEIPT_CANDIDATES', 1):
            self.assertIsNone(self.latest())
        with patch.object(projections, 'LATEST_RECEIPT_REFS', 3):
            self.assertIsNone(self.latest())
        self.assertEqual(self.latest(), 'earlier')

if __name__ == '__main__':
    unittest.main()
