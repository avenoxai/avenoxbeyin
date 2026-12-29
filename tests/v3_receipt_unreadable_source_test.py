"""Losing an indexed source must never make the original receipt public."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from unittest.mock import patch
import hashlib
import json
import os
import re
import unittest

from v3_product_test import VaultCase
from v3_root_excluded_dirs_test import WITHHELD, IndexedVault, projections, sync_mod
from v3_in_process import beyin_here, run_here
from beyin_v3_checkpoint import _left_open
from beyin_v3_companion import headings

# Reads the real database the way the SessionStart hook does: read-only, without a sync first.
RECEIPT_READER = '''import json, sqlite3, sys
from pathlib import Path
vault, state = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(vault / '.claude/scripts'))
from beyin_v3_projections import latest_receipts, recent_receipts
db = sqlite3.connect((state / 'memory.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)
try:
    latest = next((event['summary'] for _, event in latest_receipts(db, vault)), None)
    recap = {item['source']: [item['summary'], item['refs'], item.get('refs_withheld')] for item in recent_receipts(db, vault=vault)['items']}
finally:
    db.close()
print(json.dumps({'latest': latest, 'recap': recap}))
'''

PRIVATE_NOTE = '---\nvisibility: private\n---\nGizli not.\n'
BROKEN_NOTE = '---\nvisibility: private\ninvalid: [\n---\nGizli not.\n'

class ReceiptVault(IndexedVault):
    SOURCE = 'notlar/gizli.md'
    FILES = {'genel/genel.md': '# Genel not\n', SOURCE: PRIVATE_NOTE}

    def receipt(self, event_id, summary, *refs):
        payload = {'event_id': event_id, 'summary': summary, 'refs': refs or ['genel/genel.md']}
        done = run_here(self.vault / 'beyin.py', ['receipt', '--harness', 'claude'], self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)['source']

    def sync(self, *arguments):
        result = self.beyin('sync', *arguments)
        return result['status'], result['warnings'], result['conflicts']

    def views(self):
        files = sorted((self.vault / 'daily/v3').glob('*.md')) + [self.vault / 'knowledge/v3/outcomes.md']
        self.assertTrue(all(path.is_file() for path in files) and len(files) > 1)
        return ''.join(path.read_text(encoding='utf-8') for path in files)

class UnreadablePrivateRefTest(ReceiptVault):
    GENERAL, PRIVATE = 'Kuvars genel karar kaydi.', 'Kuvars gizli ayrinti kaydi.'

    def assert_withheld(self, reason):
        latest, items = self.read_only_receipts()
        self.assertEqual(latest, self.GENERAL, reason)
        source = 'receipts/' + hashlib.sha256(b'synthetic-private').hexdigest() + '.md'
        item, = [item for item in items if item['source'] == source]
        self.assertEqual(item['summary'], projections.WITHHELD_SUMMARY, reason)
        self.assertEqual((item['refs'], item['refs_withheld']), ([], WITHHELD), reason)
        opening = self.session_start()
        for text in (self.PRIVATE, 'gizli.md'):
            self.assertNotIn(text, json.dumps(items) + opening, reason)

    def stored(self):
        return self.sql("SELECT value FROM metadata WHERE key='index_unreadable_sources'")

    def submit(self):
        self.beyin('sync')
        # The private receipt is the newest one, so only the gate keeps it out of a session.
        self.receipt('synthetic-general', self.GENERAL)
        self.receipt('synthetic-private', self.PRIVATE, self.SOURCE)
        os.utime(self.vault / 'receipts', (10**9, 10**9))  # unchanged for long: a sync may skip what it proved
        self.assertEqual(self.indexed('notlar/'), [self.SOURCE])
        self.assert_withheld('the indexed private record withholds its receipt')

    def check_unreadable(self, sync, warned, reason):
        self.assertEqual(sync['status'], 'degraded')
        warning, = [item for item in sync['warnings'] if item['source'] == warned]
        self.assertIn(reason, warning['reason'])
        self.assertNotIn(str(self.vault), json.dumps(sync['warnings']))
        self.assertEqual(self.indexed('notlar/'), [])
        self.assertEqual(self.stored(), [(json.dumps([self.SOURCE]),)])
        self.assert_withheld('a source the sync could not read has unknown visibility: withheld')

    def check_readable_again(self):
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')
        self.assertEqual(self.indexed('notlar/'), [self.SOURCE])
        self.assertEqual(self.stored(), [])
        self.assert_withheld('the private record is back and withholds its receipt itself')

    def test_broken_metadata(self):
        self.submit()
        (self.vault / self.SOURCE).write_bytes(BROKEN_NOTE.encode('utf-8'))
        self.check_unreadable(self.beyin('sync'), self.SOURCE, '')
        (self.vault / self.SOURCE).write_bytes(PRIVATE_NOTE.encode('utf-8'))
        self.check_readable_again()

class ChangedReceiptTest(ReceiptVault):
    HEALTHY = 'succeeded', [], []

    def test_every_sync_finds_a_change_in_place(self):
        source, folder = self.receipt('shared-event', 'Summary written on device B'), self.vault / 'receipts'
        os.utime(folder, (1_600_000_000,) * 2)  # last changed long ago: the next sync keeps the scan signature
        for args in ((), ('--full',)):
            self.assertEqual(self.sync(*args), self.HEALTHY)
        before = folder.stat().st_mtime_ns
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'written on device B', b'changed on device A'))
        self.assertEqual(folder.stat().st_mtime_ns, before)
        for args in ((), ('--full',)):
            status, _warnings, conflicts = self.sync(*args)
            self.assertEqual(status, 'conflict')
            self.assertIn(('receipt_divergence', source), [(item.get('kind'), item.get('source')) for item in conflicts])

    def rename_linked_note(self, crlf=False):
        """Two receipts link notes/a.md; the person renames it in Obsidian, which updates the links."""
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('# Synthetic source\n', encoding='utf-8')
        summary = 'Seeds listed in [[a]], [[notes/a#Synthetic source|the list]] and [here](notes/a.md).'
        self.receipt('cites-the-note', summary, 'notes/a.md')
        source = self.receipt('links-the-note', summary)
        if crlf:  # Git for Windows checks the receipts out like this; the views stay as the engine wrote them.
            for path in (self.vault / 'receipts').glob('*.md'):
                path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
            self.assertEqual(self.sync('--full')[:2], ('succeeded', []))
        (self.vault / 'notes/a.md').rename(self.vault / 'notes/Bahçe Planı.md')
        for note in self.vault.rglob('*.md'):
            if not any(part.startswith('.') for part in note.relative_to(self.vault).parts):
                text = note.read_bytes().decode('utf-8')
                updated = (text.replace('[[a]]', '[[Bahçe Planı]]').replace('[[notes/a#', '[[notes/Bahçe Planı#')
                           .replace('(notes/a.md)', '(notes/Bah%C3%A7e%20Plan%C4%B1.md)'))
                if updated != text:
                    note.write_bytes(updated.encode('utf-8'))
        self.assertIn('[[Bahçe Planı]]', (self.vault / source).read_text(encoding='utf-8'))

    def rename_and_read(self, crlf):
        self.rename_linked_note(crlf)
        self.assertEqual(self.sync('--full'), self.HEALTHY)
        self.beyin('context', 'genel not')
        self.beyin('recap')
        self.receipt('next-event', 'Second result')
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        self.assertIn('Seeds listed in [[Bahçe Planı]], [[notes/Bahçe Planı#', outcomes)
        self.assertIn('Second result', outcomes)

    def test_a_link_updated_after_a_rename_does_not_block_context_and_recap(self):
        self.rename_and_read(crlf=False)

    def test_a_link_updated_in_a_crlf_receipt_keeps_the_views_refreshed(self):
        self.rename_and_read(crlf=True)

    def test_a_view_with_more_than_the_link_update_stays_a_manual_edit(self):
        self.rename_linked_note()
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        edited = outcomes.read_bytes() + b'\nMy own line\n'
        outcomes.write_bytes(edited)
        warnings = self.sync('--full')[1]
        self.assertEqual([item['source'] for item in warnings], ['knowledge/v3/outcomes.md'])
        self.assertEqual(outcomes.read_bytes(), edited)

    def test_only_the_target_of_a_link_may_change(self):
        source = self.vault / self.receipt('parentheses', 'See [plan](Ornek/plan.md).')
        source.write_bytes(source.read_bytes().replace(b'(Ornek/', b'(Ornek (1)/'))
        self.assertEqual(self.sync('--full')[2], [])
        summary = 'Seeds listed in [[a|the plan]], see [report](https://example.com/1)'
        source = self.receipt('linked-event', summary)
        original = (self.vault / source).read_bytes().decode('utf-8')
        for changed in (summary.replace('Seeds listed', 'Nothing listed'), summary.replace('the plan', 'the draft'),
                        summary.replace('example.com/1', 'example.com/2')):
            with self.subTest(changed=changed):
                text = original.replace(summary, changed).replace('[[a|', '[[b|')
                (self.vault / source).write_bytes(text.encode('utf-8'))
                conflicts = self.sync('--full')[2]
                self.assertEqual([(item.get('kind'), item['source']) for item in conflicts],
                                 [('receipt_divergence', source)])

class MissingFileTest(ReceiptVault):  # #899
    def lint(self):
        done = beyin_here(self.vault, self.env, 'lint', '--json')  # its exit code tells about orphans too
        return json.loads(done.stdout)['broken_links_count']

    def missing(self, expected):
        sync = self.beyin('sync')
        self.assertEqual(sync['status'], 'succeeded')
        warnings = [item['source'] for item in sync['warnings'] if item.get('kind') == 'missing_receipt_source']
        self.assertEqual(warnings, expected)
        self.assertEqual(self.lint(), 0)
        return self.views()

    def test_a_missing_receipt_file_leaves_no_broken_link_and_recovers_when_restored(self):
        source = self.receipt('synthetic-open-receipt', 'Acik makbuz ozeti.')
        link = f'[[{source}|synthetic-open-receipt]]'
        self.assertIn(link, self.missing([]))
        saved = (self.vault / source).read_bytes()
        (self.vault / source).unlink()
        views = self.missing([source])
        self.assertNotIn(f'[[{source}', views)
        self.assertIn(f'`{source}` (synthetic-open-receipt, file missing on disk)', views)
        self.assertIn('Acik makbuz ozeti.', views)
        self.assertEqual(self.missing([source]), views, 'a second sync leaves the views byte for byte')
        (self.vault / source).write_bytes(saved)
        self.assertIn(link, self.missing([]))

    def test_a_missing_receipt_with_a_private_ref_keeps_summary_and_event_id_withheld(self):
        source = self.receipt('synthetic-secret-event-canary', 'Gizli ozet sizmamali.', self.SOURCE)
        (self.vault / source).unlink()
        views = self.missing([source])
        for text in (f'[[{source}', 'Gizli ozet sizmamali.', 'synthetic-secret-event-canary'):
            self.assertNotIn(text, views)
        self.assertIn(projections.WITHHELD_SUMMARY, views)
        self.assertIn(f'`{source}` (file missing on disk)', views)

    def test_the_warning_names_the_command_that_ends_it(self):
        def warned():
            return [item['reason'] for item in self.beyin('sync')['warnings'] if item.get('kind') == 'missing_receipt_source']

        kept, removed = (self.receipt(event, 'Sentetik is.') for event in ('kept-receipt', 'removed-receipt'))
        (self.vault / removed).unlink()
        reason, = warned()
        self.assertRegex(reason, 'Restore it .*deleted on purpose')  # a lost file is not advised away first
        command = re.search(r'`(?:python3?|py -3) beyin\.py (receipt-forget --hash [0-9a-f]{64})`', reason)
        self.assertIsNotNone(command, reason)
        arguments = command[1].split()
        self.assertEqual(arguments[-1], Path(removed).stem)
        # As printed the command only previews: nothing is dropped and the warning stays.
        self.assertEqual(self.beyin(*arguments)['indexed_rows'], 1)
        self.assertEqual(warned(), [reason])
        self.assertEqual(self.beyin(*arguments, '--apply')['status'], 'forgotten')
        self.assertEqual(warned(), [])
        views = self.views()
        self.assertNotIn(removed, views)
        self.assertIn(f'[[{kept}|kept-receipt]]', views)

    def test_unclosed_tags_are_literal_in_both_views_only(self):
        summaries = {
            r'C:\Users\<ad>\Desktop plus List<T>': r'C:\Users\<ad>\Desktop plus List&lt;T&gt;',
            'a < b > c <EM>x</em> and <BR>': 'a < b > c <EM>x</em> and <BR>',
            '``kod `<x>` `` <müşteri>': '``kod `<x>` `` &lt;müşteri&gt;',
            'projects/<proje>/ and `projects/<proje>/` plus <br> and [[genel/genel]] then `unmatched projects/<other>/':
            'projects/&lt;proje&gt;/ and `projects/<proje>/` plus <br> and [[genel/genel]] '
            'then `unmatched projects/&lt;other&gt;/',
            'blog <time> + `.agents/skills-local/<skill>.md` and .agents/skills-local/<skill>.md '
            'plus /resume <id> and `<time>` with <br> <hr> <em>vurgu</em> '
            'and <section> `</section>` <https://example.com>':
            'blog &lt;time&gt; + `.agents/skills-local/<skill>.md` and .agents/skills-local/&lt;skill&gt;.md '
            'plus /resume &lt;id&gt; and `<time>` with <br> <hr> <em>vurgu</em> '
            'and &lt;section&gt; `</section>` <https://example.com>'}
        written = {}
        for number, summary in enumerate(summaries):
            path = self.vault / self.receipt(f'tags-{number}', summary)
            written[path] = path.read_bytes()
            self.assertIn(summary, written[path].decode('utf-8'))
        for _ in range(2):
            self.beyin('sync')
            self.assertEqual([self.views().count(expected) for expected in summaries.values()], [2] * len(summaries))
            self.assertEqual({path: path.read_bytes() for path in written}, written)

    def test_a_code_block_a_summary_leaves_open_ends_with_its_own_entry(self):
        for number, summary in enumerate(('Günlük:\n```\nyarım kalan log', '~~~sh\nls -la', 'Tamam: ```a``` ve\n```\nbitti\n```')):
            path = self.vault / self.receipt(f'fence-{number}', summary)
            self.assertIn(summary, path.read_text(encoding='utf-8'))
        self.receipt('last', 'Sonraki iş.')
        daily, = self.vault.glob('daily/v3/*.md')
        for page, level, count in ((daily, 2, 4), (self.vault / 'knowledge/v3/outcomes.md', 1, 1)):
            text = page.read_text(encoding='utf-8')
            self.assertEqual((_left_open(text), len(headings(text, level))), ('', count), text)
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')

    def test_doctor_counts_receipt_paths_whose_file_is_gone_and_names_none(self):
        def doctor():
            self.beyin('sync')
            result, human = self.beyin('doctor'), self.human('doctor')
            for name in ('genel.md', 'gizli.md'):  # a gone note's visibility is unknown: no path, private or not
                self.assertNotIn(name, json.dumps(result) + human)
            counts = result['receipt_refs']
            return result['status'], human, (counts['refs'], counts['missing'], counts['receipts'])

        self.receipt('r1', 'İş bitti.', 'genel/genel.md', self.SOURCE)
        self.receipt('r2', 'İş bitti.', 'genel/genel.md')
        self.receipt('r3', 'İş bitti.', self.SOURCE)
        self.beyin('receipt', '--event-id', 'dis', '--summary', 'Dış iş.', '--evidence', 'none',
                   '--reason', 'Yerel dosya yok')
        status, before, counts = doctor()
        self.assertEqual(counts, (4, 0, 0))
        self.assertNotIn('Oturum kayıtlarındaki yollar', before)
        receipts = {path.name: path.read_bytes() for path in (self.vault / 'receipts').iterdir()}

        (self.vault / 'genel/genel.md').rename(self.vault / 'genel/yeni-ad.md')
        self.assertEqual(doctor()[::2], (status, (4, 2, 2)))
        (self.vault / self.SOURCE).unlink()
        _status, human, counts = doctor()
        self.assertEqual(counts, (4, 4, 3))
        self.assertIn('4 bağlantıdan 4 tanesinin dosyası bulunamadı (3 kayıtta).', human)
        self.assertEqual(human.splitlines()[0], before.splitlines()[0])
        self.assertEqual({path.name: path.read_bytes() for path in (self.vault / 'receipts').iterdir()}, receipts)

class ProjectionTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.seed('notes/genel.md', 'Genel not.\n')

    def test_receipt_coverage_treats_naive_stamps_as_utc_in_every_local_zone(self):
        from beyin_v3_hook import _get_session_receipts

        class LocalDateTime(datetime):
            def timestamp(self):
                if self.tzinfo is None:
                    return self.replace(tzinfo=local).timestamp()
                return super().timestamp()

        turn = datetime(2026, 5, 1, 12, tzinfo=timezone.utc).timestamp()
        database = self.root / 'receipts.sqlite3'
        with closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT)')
            projections._checkpoint_schema(db)
            db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) '
                       'VALUES (?,?,?,?,?,?)', ('codex', 'synthetic', turn + 60, turn, turn, turn))
            for hours, stamp, covered in ((3, '2026-05-01T12:00:30', 1),
                                          (-5, '2026-05-01T11:59:30', 0),
                                          (3, '2026-05-01T15:00:30+03:00', 1),
                                          (-5, '2026-05-01T06:59:30-05:00', 0)):
                with self.subTest(hours=hours, stamp=stamp):
                    local = timezone(timedelta(hours=hours))
                    event = {'event_id': 'r1', 'harness': 'codex', 'session': 'synthetic',
                             'summary': 'Sentetik çalışma.', 'created_at': stamp, 'refs': ['notes/genel.md']}
                    db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?)', ('r1', json.dumps(event)))
                    db.commit()  # Stop reads through its own read-only connection.
                    with patch.object(projections, 'datetime', LocalDateTime), patch('datetime.datetime', LocalDateTime):
                        result = projections.receipt_coverage(db, now=turn + 120, read_only=True)
                        found = _get_session_receipts(database, 'codex', 'synthetic', turn)
                    self.assertEqual((result['covered'], result['missing']), (covered, 1 - covered))
                    self.assertEqual(len(found), covered)

    def test_only_an_absent_vault_path_counts_as_missing(self):
        missing = projections._vault_path_missing
        for relative, expected in (('notes/genel.md', False), ('notes\\genel.md', False), ('notes/yok.md', True),
                                   ('yok/genel.md', True), ('notes/genel.md/alt.md', True), ('/yok.md', False),
                                   ('../yok.md', False), ('notes/\0.md', False)):
            with self.subTest(relative):
                self.assertIs(missing(self.vault, relative), expected)
        with patch('os.stat', side_effect=PermissionError):
            self.assertIs(missing(self.vault, 'notes/yok.md'), False)

    def test_each_unindexed_receipt_path_is_looked_up_once_and_an_indexed_one_never(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE markdown_sources(source TEXT)')
            db.execute('CREATE TABLE receipts(id TEXT, payload TEXT)')
            db.execute("INSERT INTO markdown_sources VALUES ('notlar/genel.md')")
            db.executemany('INSERT INTO receipts VALUES (?,?)', [
                (name, json.dumps({'event_id': name, 'summary': 'x', 'refs': ['notlar/genel.md', 'notlar/yok.md']}))
                for name in ('a', 'b')] + [('bozuk', '{'), ('liste', '[]')])
            with patch.object(projections, '_vault_path_missing', return_value=True) as looked_up:
                self.assertEqual(projections.missing_receipt_refs(self.vault, db),
                                 {'refs': 4, 'missing': 2, 'receipts': 2})
        looked_up.assert_called_once_with(self.vault, 'notlar/yok.md')

    def test_an_error_listing_the_receipts_does_not_rewrite_every_view_as_missing(self):
        engine = sync_mod.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        engine.receipt('listing-event', 'Synthetic listing outcome.', ['notes/genel.md'], 'codex')
        real_listdir = os.listdir

        def failing_listdir(path='.'):
            if Path(path).name == 'receipts':
                raise PermissionError('synthetic listing failure')
            return real_listdir(path)
        warnings = []
        with engine.store._connect() as db, patch.object(projections.os, 'listdir', failing_listdir):
            outcomes = projections._receipt_view_contents(engine, db, warnings)['knowledge/v3/outcomes.md']
        source = 'receipts/' + hashlib.sha256(b'listing-event').hexdigest() + '.md'
        self.assertIn(f'[[{source}|listing-event]]', outcomes)
        self.assertNotIn('file missing on disk', outcomes)
        self.assertEqual([item for item in warnings if item.get('kind') == 'missing_receipt_source'], [])

class MovedPrivateRefTest(ReceiptVault):
    GENERAL = 'Zirkongenel karar kaydi.'
    CODE = 'Zirkonarac betigi guncellendi.'
    RENAMED = 'Zirkontasinan gizli ayrinti kaydi.'
    DELETED = 'Zirkonsilinen gizli ayrinti kaydi.'
    LINKED = 'Zirkonklasoru tasinan gizli ayrinti kaydi.'

    FILES = {'notlar/genel.md': 'Genel not.\n', 'kod/arac.py': 'print(1)\n',
             'notlar/gizli-a.md': PRIVATE_NOTE, 'notlar/gizli-b.md': PRIVATE_NOTE, 'arsiv/gizli-c.md': PRIVATE_NOTE}

    def assert_withheld(self, reason):
        self.assertEqual(self.read_only_receipts()[0], self.CODE, reason)
        recap = {item['summary'] for item in self.beyin('recap', '--days', '1')['items']}
        self.assertTrue({self.GENERAL, self.CODE, projections.WITHHELD_SUMMARY} <= recap, (reason, recap))
        views = self.views()
        self.assertIn(self.GENERAL, views, reason)
        self.assertIn(self.CODE, views, reason)
        opening = self.session_start()
        for private in (self.RENAMED, self.DELETED, self.LINKED):
            self.assertNotIn(private, recap, reason)
            self.assertNotIn(private, views, reason)
            self.assertNotIn(private, opening, reason)

    def test_a_renamed_or_deleted_private_note_keeps_its_receipts_withheld(self):
        self.beyin('sync')
        for number, (summary, ref) in enumerate(zip(
                (self.GENERAL, self.CODE, self.RENAMED, self.DELETED, self.LINKED), self.FILES)):
            self.receipt(f'moved-{number}', summary, ref)
        self.beyin('sync')
        self.assert_withheld('the indexed private records withhold their receipts')

        (self.vault / 'notlar/gizli-a.md').rename(self.vault / 'notlar/gizli-a-2026.md')
        (self.vault / 'notlar/gizli-b.md').unlink()
        # A folder moved with a link left at its old name: the old ref still reaches the private
        # note, but sync never walks a linked folder, so nothing says the note is private.
        (self.vault / 'arsiv').rename(self.vault / 'arsiv-2026')
        try:
            os.symlink('arsiv-2026', self.vault / 'arsiv', target_is_directory=True)
        except OSError:
            pass  # No symlink privilege (Windows): an ordinary folder move, still withheld.
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')
        self.assert_withheld('a ref that no longer resolves has unknown visibility: withheld')
        items = {item['summary']: item for item in self.beyin('recap', '--days', '1')['items']}
        self.assertEqual(items[projections.WITHHELD_SUMMARY]['refs'], [])
        self.assertEqual(items[projections.WITHHELD_SUMMARY]['refs_withheld'], {'private': 0, 'missing': 1})

if __name__ == '__main__':
    unittest.main()
