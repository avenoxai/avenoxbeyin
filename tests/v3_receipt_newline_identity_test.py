"""Installed receipt identities ignore line endings without losing edit protection (#602)."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python

LEGACY = 'First line\r\nSecond line'
PRIVATE = b'---\nvisibility: private\n---\nSynthetic private source\n'
WITHHELD = b'[summary withheld: the receipt refers to a private or untrusted source]'


def lf(raw):
    return raw.replace(b'\r\n', b'\n')


def crlf(raw):
    return raw.replace(b'\n', b'\r\n')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class ReceiptNewlineIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-receipt-newlines-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        # The installed CLI and in-process sync must project receipts to the same local day.
        if 'TZ' in os.environ:
            self.env['TZ'] = os.environ['TZ']
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('# Synthetic source\n', encoding='utf-8')
        (self.vault / 'notes/b.md').write_text('# Other source\n', encoding='utf-8')

    def cli(self, *args, payload=None, ok=True, run=run_here):
        """run=run_python starts a real process; the default runs the same script in this one."""
        result = run(self.vault / 'beyin.py', args, self.vault, self.env, payload)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout.decode())
        return result

    def receipt(self, event='r1', summary='First line\nSecond line', harness='claude', ref='notes/a.md'):
        return self.cli('receipt', '--harness', harness, payload={
            'event_id': event, 'summary': summary, 'refs': [ref]})

    def assert_collision(self, **changes):
        payload = dict({'event_id': 'r1', 'summary': 'First line\nSecond line', 'refs': ['notes/a.md']}, **changes)
        self.assertIn(b'event id collision', self.cli('receipt', payload=payload, ok=False).stderr)

    def database(self):
        return closing(sqlite3.connect(self.state / 'memory.sqlite3'))

    def payload(self, event='r1'):
        with self.database() as db:
            return db.execute('SELECT payload FROM receipts WHERE id=?', (event,)).fetchone()[0]

    def saved(self, event='r1'):
        return json.loads(self.payload(event))

    def index_summary(self, summary):
        """Replace the indexed summary of r1, in the engine's own JSON form."""
        text = json.dumps(dict(self.saved(), summary=summary), ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'))
        with self.database() as db, db:
            db.execute('UPDATE receipts SET payload=? WHERE id=?', (text, 'r1'))

    def reset_index(self):
        with self.database() as db, db:
            db.execute('DELETE FROM receipts')
            db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")

    def views(self):
        return sorted((self.vault / 'daily').rglob('*.md')) + [self.vault / 'knowledge/v3/outcomes.md']

    def rewrite(self, paths, change):
        """Apply change to the bytes of each file; return what each one holds afterwards."""
        written = {}
        for path in paths:
            written[path] = change(path.read_bytes())
            path.write_bytes(written[path])
        return written

    def assert_kept(self, written):
        for path, raw in written.items():
            self.assertEqual(path.read_bytes(), raw)

    def tracking(self, view):
        """The table and the key that hold the tracked hash of this view."""
        relative = view.relative_to(self.vault).as_posix()
        flat = relative.startswith('daily/') and not relative.startswith('daily/v3/')
        return 'receipt_flat_views' if flat else 'receipt_views', relative

    def track(self, written):
        with self.database() as db, db:
            for view, raw in written.items():
                table, relative = self.tracking(view)
                db.execute(f'UPDATE {table} SET hash=? WHERE path=?', (sha(raw), relative))

    def seed_legacy(self):
        """Recreate the pre-fix writer's mixed LF wrapper and CRLF summary exactly."""
        source = self.vault / self.receipt()['source']

        def mixed(raw):
            return raw.replace(b'First line\nSecond line', LEGACY.encode())

        self.rewrite([source], mixed)
        self.index_summary(LEGACY)
        self.track(self.rewrite(self.views(), mixed))
        return source

    def sync(self):
        """A full sync without anything to report."""
        report = self.cli('sync', '--full')
        self.assertEqual(report['status'], 'succeeded', report)
        self.assertEqual(report.get('conflicts', []), [], report)
        self.assertEqual(report.get('warnings', []), [], report)

    def view_snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
                for path in self.views()}

    def assert_legacy_lf_migration(self):
        source = self.seed_legacy()
        source_bytes, payload = source.read_bytes(), self.payload()
        expected = {path: lf(path.read_bytes()) for path in self.views()}
        self.sync()
        self.assert_kept(expected)
        with self.database() as db:
            for path in self.views():
                table, relative = self.tracking(path)
                tracked = db.execute(f'SELECT hash FROM {table} WHERE path=?', (relative,)).fetchone()[0]
                self.assertEqual(tracked, sha(path.read_bytes()))
        for save in (False, True, True):
            if save:
                self.rewrite(self.views(), lf)
            before = self.view_snapshot()
            self.sync()
            self.assertEqual(self.view_snapshot(), before, 'LF saves must not cause another replacement')
        self.receipt(harness='codex')
        self.assertEqual(self.view_snapshot(), before)
        self.assertEqual(source.read_bytes(), source_bytes)
        self.assertEqual(self.payload(), payload)

    def test_legacy_views_migrate_to_lf_once_and_lf_saves_are_stable(self):
        self.assert_legacy_lf_migration()

    def test_flat_legacy_views_migrate_to_lf_once_and_lf_saves_are_stable(self):
        self.cli('preferences', '--daily-layout', 'flat')
        self.assert_legacy_lf_migration()

    def assert_fresh_state_and_legacy_daily(self, *changes, retired):
        from v3_sync_test import load_module
        subject = load_module()
        from beyin_v3_preferences import save_daily_layout
        source = self.seed_legacy()
        source_bytes = source.read_bytes()
        daily = self.views()[0]
        for change in changes:
            self.rewrite(self.views() if change is lf else [daily], change)
        before = daily.read_bytes()
        save_daily_layout(self.vault, 'flat')
        engine = subject.SyncEngine(self.vault, self.root / 'fresh-state')
        report = engine.sync(full=True)
        if retired:
            self.assertEqual((report['status'], report['conflicts'], report['warnings']), ('succeeded', [], []))
            self.assertFalse(daily.exists())
            self.assertNotIn(b'\r', (self.vault / 'daily' / daily.name).read_bytes())
        else:
            self.assertEqual(report['status'], 'degraded', report)
            self.assertEqual(daily.read_bytes(), before)
            self.assertTrue(any(w['source'] == daily.relative_to(self.vault).as_posix()
                                and w.get('kind') == 'receipt_view' for w in report['warnings']), report)
        self.assertEqual(source.read_bytes(), source_bytes)
        with engine.store._connect() as db:
            payload, = db.execute("SELECT payload FROM receipts WHERE id='r1'").fetchone()
            self.assertEqual(json.loads(payload)['summary'], LEGACY)

    def test_fresh_state_retires_exact_raw_legacy_daily(self):
        self.assert_fresh_state_and_legacy_daily(retired=True)

    def test_fresh_state_retires_exact_lf_legacy_daily(self):
        self.assert_fresh_state_and_legacy_daily(lf, retired=True)

    def test_fresh_state_preserves_edited_lf_stale_daily(self):
        self.assert_fresh_state_and_legacy_daily(lf, lambda raw: raw + b'Human annotation\n', retired=False)

    def test_stale_adoption_requires_exact_observed_hash_not_normalized_bytes(self):
        self.assert_fresh_state_and_legacy_daily(lf, crlf, retired=False)

    def test_legacy_lf_migration_keeps_hardlink_alias_excluded(self):
        self.seed_legacy()
        view = self.vault / 'knowledge/v3/outcomes.md'
        alias = self.vault / 'notes/view-alias.md'
        try:
            os.link(view, alias)
        except OSError as exc:
            self.skipTest('Hard links unavailable: ' + str(exc))
        original = alias.read_bytes()
        self.sync()
        self.assertNotIn(b'\r', view.read_bytes())
        self.assertEqual(alias.read_bytes(), original)
        self.assertFalse(alias.samefile(view))
        self.sync()
        with self.database() as db:
            self.assertNotIn(('notes/view-alias.md',), db.execute('SELECT source FROM markdown_sources').fetchall())

    def test_legacy_lf_migration_keeps_current_privacy_filter(self):
        source = self.seed_legacy()
        before, indexed = source.read_bytes(), self.saved()
        self.sync()
        (self.vault / 'notes/a.md').write_bytes(PRIVATE)
        self.sync()
        for path in self.views():
            self.assertNotIn(b'First line', path.read_bytes())
            self.assertIn(WITHHELD, path.read_bytes())
            self.assertNotIn(b'\r', path.read_bytes())
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.saved(), indexed)

    def test_changed_privacy_cannot_prove_drifted_legacy_view(self):
        self.seed_legacy()
        self.rewrite(self.views(), lf)
        before = self.view_snapshot()
        (self.vault / 'notes/a.md').write_bytes(PRIVATE)
        report = self.cli('sync', '--full')
        self.assertEqual(report['status'], 'degraded', report)
        self.assertEqual(self.view_snapshot(), before)
        self.assertEqual(len([w for w in report['warnings'] if w.get('kind') == 'receipt_view']), 2)

    def test_new_summary_file_and_json_replays_use_lf(self):
        summary = 'İlk satır\r\nİkinci satır\rSon satır\n'
        path = self.root / 'summary.txt'
        path.write_bytes(summary.encode())
        first = self.cli('receipt', '--event-id', 'r1', '--summary-file', path, '--ref', 'notes/a.md', run=run_python)
        self.assertEqual(self.saved()['summary'], 'İlk satır\nİkinci satır\nSon satır\n')
        for output in [self.vault / first['source'], *self.views()]:
            self.assertNotIn(b'\r', output.read_bytes())
        self.receipt(summary=summary, harness='codex')
        self.receipt(summary=summary.replace('\r\n', '\n').replace('\r', '\n'))

    def test_legacy_replay_preserves_source_and_index(self):
        source = self.seed_legacy()
        before, indexed = source.read_bytes(), self.saved()
        self.receipt(summary='First line\nSecond line', harness='codex')
        self.receipt(summary='First line\rSecond line')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.saved(), indexed)

    def assert_new_receipt_reaches_the_views(self, *shown):
        """Views that lost their CRLF spelling are proven, so a new receipt rewrites them at once."""
        self.rewrite(self.views(), lf)
        self.assertNotIn('source_sync', self.receipt('r2', 'New recorded result'))
        for view in self.views():
            raw = view.read_bytes()
            self.assertNotIn(b'\r', raw)
            for text in (b'New recorded result', *shown):
                self.assertIn(text, raw)
        self.sync()

    def test_legacy_normalized_views_accept_new_receipt_without_intermediate_sync(self):
        self.seed_legacy()
        self.assert_new_receipt_reaches_the_views()

    def test_flat_views_recover_newline_only_changes(self):
        self.cli('preferences', '--daily-layout', 'flat')
        self.seed_legacy()
        self.assert_new_receipt_reaches_the_views()

    def test_legacy_sources_and_views_normalize_without_divergence(self):
        source = self.seed_legacy()
        self.rewrite([source, *self.views()], lf)
        before = source.read_bytes()
        self.sync()
        self.receipt(harness='codex')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.saved()['summary'], LEGACY)

    def test_full_crlf_checkout_and_state_reset_replay(self):
        summary = 'First line\nSecond line\n'
        source = self.vault / self.receipt(summary=summary)['source']
        self.rewrite([source, *self.views()], crlf)
        before = source.read_bytes()
        self.sync()
        self.receipt(summary=summary)
        self.reset_index()
        self.receipt(summary=summary, harness='codex')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.saved()['harness'], 'claude')

    def assert_edited_views_stay(self, change):
        written = self.rewrite(self.views(), lambda raw: change(lf(raw)))
        second = self.receipt('r2', 'New recorded result')
        self.assertEqual(len(second['source_sync']['warnings']), 2)
        self.receipt('r3', 'Third result')
        self.assert_kept(written)
        self.assertEqual(self.cli('sync', '--full')['status'], 'degraded')

    def test_normalized_view_with_an_added_line_stays_preserved(self):
        self.seed_legacy()
        self.assert_edited_views_stay(lambda raw: raw + b'Human annotation\n')

    def test_tracked_hash_not_links_decides_legacy_ownership(self):
        self.seed_legacy()
        self.assert_edited_views_stay(lambda raw: raw.replace(b'First line', b'Altered line'))

    def test_released_engine_view_with_real_edit_stays_preserved(self):
        self.seed_released()
        self.assert_edited_views_stay(lambda raw: raw.replace(b'Second line', b'Edited line'))

    def test_actual_summary_refs_links_and_source_edits_still_conflict(self):
        source = self.seed_legacy()
        for changes in ({'summary': 'Changed line\nSecond line'}, {'refs': ['notes/b.md']},
                        {'links': ['https://example.com/changed']}):
            with self.subTest(changes=changes):
                self.assert_collision(**changes)
        self.rewrite([source], lambda raw: raw.replace(b'First line', b'Changed line'))
        report = self.cli('sync', '--full')
        self.assertEqual(report['status'], 'conflict')
        self.assertEqual(report['conflicts'][0]['kind'], 'receipt_divergence')

    def test_legacy_trailing_cr_keeps_indexed_summary_and_replays_after_state_reset(self):
        source = self.vault / self.receipt(summary='Trailing line')['source']
        spellings = [source.read_bytes().replace(b'Trailing line\n', b'Trailing line\r\n'), source.read_bytes()]
        self.index_summary('Trailing line\r')
        for raw in spellings:
            source.write_bytes(raw)
            self.sync()
            self.receipt(summary='Trailing line\n')
        self.assertEqual(self.saved()['summary'], 'Trailing line\r')

        source.write_bytes(spellings[0])
        self.reset_index()
        self.receipt(summary='Trailing line\r')
        self.assertEqual(self.saved()['summary'], 'Trailing line\r')
        self.assertEqual(source.read_bytes(), spellings[0])

    def test_newline_only_stale_daily_is_retired_on_layout_change(self):
        self.seed_legacy()
        old_daily = self.views()[0]
        self.rewrite([old_daily], lf)
        self.cli('preferences', '--daily-layout', 'flat')
        self.sync()
        self.assertFalse(old_daily.exists())
        self.assertTrue((self.vault / 'daily' / old_daily.name).exists())

    def assert_racing_view_preserved(self, stale, newline_only=False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
        from beyin_v3_sync import SyncEngine
        from beyin_v3_projections import _receipt_view_contents, project_receipts
        from beyin_v3_preferences import save_daily_layout
        self.seed_legacy()
        path = self.views()[0] if stale else self.vault / 'knowledge/v3/outcomes.md'
        if not newline_only:
            self.rewrite([path], lf)
        before = path.read_bytes()
        inode = path.stat().st_ino
        concurrent = lf(before) if newline_only else before + b'Concurrent human edit\n'
        if stale:
            save_daily_layout(self.vault, 'flat')
        engine = SyncEngine(self.vault, self.state)
        # The engine canonicalizes its root; temp paths may still use /var
        # aliases on macOS or short directory names on Windows.
        target = path.resolve()
        read_bytes = Path.read_bytes
        reads = []

        def raced(candidate):
            raw = read_bytes(candidate)
            if candidate.resolve() == target:
                reads.append(raw)
                if len(reads) == 1:
                    candidate.write_bytes(concurrent)
            return raw

        with engine.store._connect() as db:
            replaced = not stale and not newline_only
            if replaced:
                # An indexed new receipt requires a real replacement, even when
                # the old view already uses the canonical LF output spelling.
                event = dict(self.saved(), event_id='pending', summary='Pending result')
                db.execute('INSERT INTO receipts VALUES (?,?)', ('pending', json.dumps(event)))
            desired = _receipt_view_contents(engine, db)
            if replaced:
                self.assertIn('Pending result', desired[target.relative_to(engine.root).as_posix()])
            with patch.object(Path, 'read_bytes', raced):
                issues = project_receipts(engine, db, desired=desired)
            if newline_only:
                tracked = db.execute('SELECT hash FROM receipt_views WHERE path=?',
                                     ('knowledge/v3/outcomes.md',)).fetchone()[0]
                self.assertEqual(tracked, sha(before))
        self.assertGreaterEqual(len(reads), 2, 'projection must reread the target before changing it')
        self.assertEqual(path.read_bytes(), concurrent)
        if newline_only:
            self.assertEqual(path.stat().st_ino, inode, 'a concurrent LF save must not be replaced')
        self.assertTrue(any(item['reason'] == 'receipt view changed during projection' for item in issues), issues)

    def test_newline_repair_rechecks_raw_bytes_before_replacement(self):
        self.assert_racing_view_preserved(stale=False)

    def test_newline_retirement_rechecks_raw_bytes_before_unlink(self):
        self.assert_racing_view_preserved(stale=True)

    def test_lf_migration_rechecks_even_concurrent_newline_only_save(self):
        self.assert_racing_view_preserved(stale=False, newline_only=True)

    def alias_vault(self):
        # A spelling resolve() changes on every OS, without needing
        # symlink privileges (macOS /var and Windows short temp paths do too).
        self.vault = self.vault / '..' / self.vault.name
        self.assertNotEqual(self.vault, self.vault.resolve())

    def test_newline_repair_race_with_aliased_vault_path(self):
        self.alias_vault()
        self.assert_racing_view_preserved(stale=False)

    def test_newline_retirement_race_with_aliased_vault_path(self):
        self.alias_vault()
        self.assert_racing_view_preserved(stale=True)

    def test_released_reader_trailing_cr_replays_as_same_receipt(self):
        # V3.12 read a CRLF checkout (core.autocrlf) by dropping only the final LF.
        text = 'İlk satır\nİkinci satır'
        source = self.vault / self.receipt(summary=text)['source']
        self.rewrite([source], crlf)
        self.index_summary('İlk satır\r\nİkinci satır\r')
        indexed, before = self.saved(), source.read_bytes()
        self.receipt(summary=text, harness='codex')
        self.receipt(summary='İlk satır\r\nİkinci satır\r\n')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.saved(), indexed)
        for ending in ('.', '\n\n', ' '):
            with self.subTest(ending=ending):
                self.assert_collision(summary=text + ending)
        self.sync()

    def test_crlf_checkout_indexes_like_the_released_reader(self):
        # Rollback keeps memory.sqlite3, and V3.12 compares a source's reading
        # with its indexed row byte for byte. A CRLF checkout (core.autocrlf)
        # pulled from another device must be indexed exactly as V3.12 reads it:
        # only the final LF dropped, so a trailing CR stays.
        two_lines, one_line = 'İlk satır\nİkinci satır', 'Tek satır özet'
        sources = [self.vault / self.receipt('r1', two_lines)['source'],
                   self.vault / self.receipt('r0', one_line)['source']]
        before = self.rewrite(sources, crlf)
        self.reset_index()
        self.sync()
        indexed = self.saved('r1'), self.saved('r0')
        self.assertEqual([event['summary'] for event in indexed], ['İlk satır\r\nİkinci satır\r', one_line + '\r'])
        self.receipt('r1', two_lines, harness='codex')
        self.receipt('r0', one_line + '\r\n')
        self.sync()
        self.assert_kept(before)
        self.assertEqual((self.saved('r1'), self.saved('r0')), indexed)

    def seed_released(self, ref='notes/a.md', first_line='First line'):
        """Recreate a V3.12.0 view: hash-named links, an unwithheld CRLF summary, LF wrapper."""
        text = first_line + '\nSecond line'
        legacy = crlf(text.encode())
        # The current view escapes unclosed bare <tag> tokens; V3.12.0 wrote them raw.
        rendered = re.sub(r'<([a-zA-Z][\w-]*)>', r'&lt;\1&gt;', text).encode()
        link = self.receipt(summary=text, ref=ref)['source']
        self.rewrite([self.vault / link], lambda raw: raw.replace(text.encode(), legacy))
        self.index_summary(legacy.decode())

        def released(raw):
            raw = raw.replace(b'[[' + link.encode() + b'|r1]]', b'[[' + link.encode() + b']]')
            raw = raw.replace(WITHHELD, legacy).replace(rendered, legacy)
            self.assertNotIn(b'|r1]]', raw)
            self.assertIn(b'[[' + link.encode() + b']]', raw)
            self.assertIn(legacy, raw)
            return raw

        self.track(self.rewrite(self.views(), released))

    def test_released_engine_view_recovers_after_newline_drift(self):
        # A view stuck under V3.12.0 is proven in that release's format, then rewritten.
        self.seed_released()
        self.assert_new_receipt_reaches_the_views(b'|r1]]')

    def test_released_engine_view_with_path_placeholder_recovers_after_newline_drift(self):
        # V3.12.0 wrote /<proje>/ raw; only the current rendering escapes it (#1582).
        self.seed_released(first_line='projects/<proje>/')
        self.assert_new_receipt_reaches_the_views(b'projects/&lt;proje&gt;/')
        for view in self.views():
            self.assertNotIn(b'<proje>', view.read_bytes())

    def test_released_engine_view_with_bare_tag_recovers_after_newline_drift(self):
        self.seed_released(first_line='blog <time> + RELATED')
        self.assert_new_receipt_reaches_the_views(b'blog &lt;time&gt; + RELATED')
        for view in self.views():
            self.assertNotIn(b'<time>', view.read_bytes())

    def test_released_engine_view_drops_private_summary_on_recovery(self):
        (self.vault / 'notes/gizli.md').write_bytes(PRIVATE)
        self.cli('sync')
        self.seed_released('notes/gizli.md')
        self.assert_new_receipt_reaches_the_views(WITHHELD)
        for view in self.views():
            self.assertNotIn(b'Second line', view.read_bytes())


if __name__ == '__main__':
    unittest.main()
