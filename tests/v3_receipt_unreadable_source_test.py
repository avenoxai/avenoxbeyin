#!/usr/bin/env python3
"""Receipts whose files, or the notes they name, are unreadable, gone, renamed or changed; synthetic fixtures only.

The receipt gate decides from the indexed record. A sync that cannot read a source drops its record, so
without a stored trace the gate would take "no record" for "not private" and open the receipt's summary.
"""
from contextlib import closing
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from v3_excluded_dirs_installed_test import WITHHELD, InstalledVault  # adds the scripts folder to sys.path
from v3_in_process import beyin_here, run_here
from v3_package_helpers import ScratchDirectory
import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod

PRIVATE_NOTE = '---\nvisibility: private\n---\nGizli not.\n'
# visibility stays in place; only an unrelated field is malformed.
BROKEN_NOTE = '---\nvisibility: private\ninvalid: [\n---\nGizli not.\n'


class ReceiptVault(InstalledVault):
    SOURCE = 'notlar/gizli.md'
    FILES = {'genel/genel.md': '# Genel not\n', SOURCE: PRIVATE_NOTE}

    def receipt(self, event_id, summary, *refs):
        """Send a receipt as an agent does, through standard input. Returns its path in the vault."""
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

    def sync_without(self, folder):
        """Sync with os.walk as it behaves when `folder` cannot be listed (#1367), for Windows and root too:
        onerror is told, nothing under the folder is yielded."""
        real_walk, closed = os.walk, self.vault / folder

        def walk(top, **kwargs):
            for directory, dirs, files in real_walk(top, **kwargs):
                yield directory, dirs, files
                if Path(directory) == closed.parent and closed.name in dirs:
                    dirs.remove(closed.name)
                    if kwargs.get('onerror') is not None:
                        kwargs['onerror'](PermissionError(errno.EACCES, 'Permission denied', str(closed)))

        engine = sync_mod.SyncEngine(self.vault, self.state)
        try:
            with patch.object(sync_mod.os, 'walk', walk):
                return engine.sync()
        finally:
            getattr(engine.store, 'close', lambda: None)()

    def check_closed_directory(self, sync_closed):
        self.submit()
        for attempt in ('first', 'second'):
            # The second sync finds no record left to remember the path by: the list is carried over.
            with self.subTest(attempt):
                self.check_unreadable(sync_closed(), 'notlar', 'directory could not be read (PermissionError)')
        self.check_readable_again()

    def test_a_directory_the_walk_cannot_list(self):
        self.check_closed_directory(lambda: self.sync_without('notlar'))

    def test_a_directory_closed_by_its_mode_bits(self):
        folder = self.vault / 'notlar'
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        try:
            os.listdir(folder)
        except PermissionError:
            pass
        else:
            self.skipTest('mode bits do not close a directory to this process (Windows, root)')
        finally:
            folder.chmod(0o700)

        def sync_closed():
            folder.chmod(0)
            try:
                return self.beyin('sync')
            finally:
                folder.chmod(0o700)

        self.check_closed_directory(sync_closed)

    def test_a_closed_directory_that_never_held_an_indexed_note_stays_quiet(self):
        # A volume's own lost+found or "System Volume Information" must not degrade every sync.
        (self.vault / 'bos').mkdir()
        self.beyin('sync')
        sync = self.sync_without('bos')
        self.assertEqual([sync['status'], sync['warnings'], sync['deleted']], ['succeeded', [], 0])
        self.assertEqual(self.stored(), [])


class ChangedReceiptTest(ReceiptVault):
    """sync --full compares every receipt file with what was submitted; a link the user's editor updated may differ."""

    HEALTHY = 'succeeded', [], []

    def pin_signature(self):
        """The receipts folder counts as already read, so a normal sync does not look into it."""
        st = (self.vault / 'receipts').stat()
        self.sql("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_signature', ?)",
                 (f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}',))
        return st.st_mtime_ns

    def test_full_sync_finds_a_change_in_place_that_a_warm_sync_does_not_look_for(self):
        source = self.receipt('shared-event', 'Summary written on device B')
        self.pin_signature()
        self.assertEqual(self.sync('--full'), self.HEALTHY)
        before = self.pin_signature()
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'written on device B', b'changed on device A'))
        self.assertEqual((self.vault / 'receipts').stat().st_mtime_ns, before)
        self.assertEqual(self.sync()[::2], ('succeeded', []))
        status, _warnings, conflicts = self.sync('--full')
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
        # The views took the same update: they are not a manual edit and still receive new receipts.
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


class MissingFileTest(ReceiptVault):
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

    def test_unclosed_tags_are_literal_in_both_views_only(self):
        summaries = {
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
            self.assertEqual([self.views().count(expected) for expected in summaries.values()], [2, 2])
            self.assertEqual({path: path.read_bytes() for path in written}, written)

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
        # Information, not one more item to fix.
        self.assertEqual(human.splitlines()[0], before.splitlines()[0])
        self.assertEqual({path.name: path.read_bytes() for path in (self.vault / 'receipts').iterdir()}, receipts)


class ProjectionTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='beyin-receipt-projection-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/genel.md').write_text('Genel not.\n', encoding='utf-8')

    def test_only_an_unclosed_unescaped_tag_becomes_literal(self):
        for summary, expected in (
                ('List<T> ve a<b>c', 'List&lt;T&gt; ve a&lt;b&gt;c'),
                ('<EM>vurgu</em> <i>x</I> <BR>', '<EM>vurgu</em> <i>x</I> <BR>'),
                # Markdown already shows an escaped '<' as text; an entity after a backslash shows as '&lt;'.
                (r'C:\Users\<ad>\Desktop', r'C:\Users\<ad>\Desktop'),
                (r'\\<ad> ve \\\<ad>', r'\\&lt;ad&gt; ve \\\<ad>'),
                ('a < b > c <!-- not --> <Şifre> <a@b.co>', 'a < b > c <!-- not --> <Şifre> <a@b.co>'),
                ('``kod `<x>` `` <müşteri>', '``kod `<x>` `` &lt;müşteri&gt;')):
            with self.subTest(summary):
                self.assertEqual(projections._literal_unclosed_tags(summary), expected)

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
        self.addCleanup(lambda: getattr(engine.store, 'close', lambda: None)())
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


if __name__ == '__main__':
    unittest.main()
