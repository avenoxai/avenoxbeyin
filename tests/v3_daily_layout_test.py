#!/usr/bin/env python3
"""Generated daily views: which file they live in, whose text they never touch, and which day they are named by."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, install, run_python

sys.path[:0] = [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'scripts')]
import beyin_entry  # noqa: E402
import beyin_v3_mutation as mutation  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402
import beyin_v3_projections as projections  # noqa: E402
import beyin_v3_sync as sync_module  # noqa: E402
from beyin_v3_hook import drain_queue  # noqa: E402
from beyin_v3_sync import SyncEngine, render  # noqa: E402

DAY = '2026-09-28'
NOON = DAY + 'T12:00:00+00:00'
OUTCOMES = 'knowledge/v3/outcomes.md'
FLAT, V3 = f'daily/{DAY}.md', f'daily/v3/{DAY}.md'
VIEWS = {'flat': FLAT, 'v3': V3}
HUMAN = b'# My day\r\nHuman journal.\r\n'


def sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


class DailyFixture(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-daily-layout-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.zone = timezone.utc
        self.zone_patch = patch.object(projections, '_local_zone', lambda: self.zone)
        self.zone_patch.start()
        self.addCleanup(self.zone_patch.stop)
        self.new_vault('vault')

    def new_vault(self, name):
        self.vault = self.root / name
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/source.md').write_text('# Source\nPublic note.\n', encoding='utf-8')
        self.new_state(name + '-state')

    def new_state(self, name):
        self.engine = SyncEngine(self.vault, self.root / name)

    def sync(self, status='succeeded', **options):
        result = self.engine.sync(**options)
        self.assertEqual(result['status'], status, result)
        return result

    def layout(self, layout, status='succeeded'):
        """Choose the layout and let a sync apply it."""
        preferences.save_daily_layout(self.vault, layout)
        return self.sync(status)

    def receipt(self, ident='seed', refs=('notes/source.md',), stamp=NOON, summary='Recorded result.'):
        source = 'receipts/' + sha(ident) + '.md'
        (self.vault / 'receipts').mkdir(exist_ok=True)
        (self.vault / source).write_bytes(render(
            {'kind': 'receipt', 'event_id': ident, 'harness': 'codex', 'refs': list(refs),
             'visibility': 'internal', 'created_at': stamp}, summary + '\n').encode())
        return source

    def read(self, source):
        return (self.vault / source).read_bytes()

    def write(self, source, data):
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        return data

    def assertViews(self, *present):
        for source in VIEWS.values():
            self.assertEqual((self.vault / source).exists(), source in present, source)

    def assertWarned(self, result, source, *reasons, **fields):
        self.assertTrue(any(w['source'] == source and dict(w, **fields) == w and
                            (not reasons or any(reason in w['reason'] for reason in reasons))
                            for w in result['warnings']), result['warnings'])

    def db(self, statement, *values):
        with self.engine.store._connect() as db:
            return db.execute(statement, values).fetchall()

    def tracked(self):
        with self.engine.store._connect() as db:
            return dict(projections.receipt_view_rows(db))

    def visible(self):
        with self.engine.store._connect() as db:
            return [event['event_id'] for _, event in projections.latest_receipts(db, self.vault)]

    def cli(self, *args, run=run_here):
        result = run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.engine.state, *args],
                     ROOT, inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class DailyLayoutTest(DailyFixture):
    def test_default_v3_bytes_are_unchanged(self):
        source = self.receipt()
        self.sync()
        header = '---\n{\n  "generated": true,\n  "kind": "receipt-index"\n}\n---\n'
        daily = (header + '# Recorded outcomes\n\nAgent-authored claims, not independently verified facts.\n\n'
                 '## ' + NOON + '\n\nRecorded result.\n\nSource: [[' + source + '|seed]]\n')
        outcomes = (header + '# Outcome source index\n\nThis index links semantic receipts. '
                    'It is not an automatic knowledge compiler.\n\n- 2026-09-28: Recorded result.\n'
                    '  Source: [[' + source + '|seed]]\n')
        self.assertEqual(self.read(V3), daily.encode())
        self.assertEqual(self.read(OUTCOMES), outcomes.encode())
        self.assertViews(V3)
        self.layout('v3')
        self.assertEqual(self.read(V3), daily.encode())

    def test_untouched_views_move_between_layouts_byte_for_byte(self):
        self.receipt()
        self.sync()
        original = self.read(V3)
        for layout in ('flat', 'v3'):
            self.layout(layout)
            self.assertViews(VIEWS[layout])
            self.assertEqual(self.read(VIEWS[layout]), original)
            self.assertEqual(set(self.tracked()), {VIEWS[layout], OUTCOMES})

    def test_off_retires_owned_views_but_keeps_receipts_and_human_daily(self):
        source = self.receipt()
        original = self.read(source)
        self.write(FLAT, HUMAN)
        self.sync()
        self.assertViews(FLAT, V3)
        self.assertTrue((self.vault / OUTCOMES).is_file())

        self.assertEqual(self.cli('preferences', '--daily-layout', 'off', run=run_python)['daily_layout'], 'off')
        for _ in range(2):
            self.sync()
            self.assertViews(FLAT)
            self.assertFalse((self.vault / OUTCOMES).exists())
            self.assertEqual(self.tracked(), {})
            self.assertEqual((self.read(FLAT), self.read(source)), (HUMAN, original))
            self.assertEqual(self.visible(), ['seed'])

        self.assertEqual(self.cli('preferences', '--daily-layout', 'v3')['daily_layout'], 'v3')
        self.sync()
        self.assertViews(FLAT, V3)
        self.assertTrue((self.vault / OUTCOMES).is_file())

    def test_off_preserves_an_edited_and_an_untracked_view(self):
        self.receipt()
        self.sync()
        changed = self.write(V3, self.read(V3) + b'\nMy edit.\n')
        self.layout('off', 'degraded')
        self.assertEqual(self.read(V3), changed)
        self.assertFalse((self.vault / OUTCOMES).exists())
        self.assertIn(V3, self.tracked())

        self.new_vault('second')
        self.receipt()
        self.layout('flat')
        original = self.read(FLAT)
        preferences.save_daily_layout(self.vault, 'off')
        self.new_state('new-state')
        self.engine.sync()
        self.assertEqual(self.read(FLAT), original)
        self.assertViews(FLAT)

    def test_recent_outcomes_keep_full_receipts_with_a_human_flat_daily(self):
        preferences.save_daily_layout(self.vault, 'flat')
        self.write(FLAT, HUMAN)
        # Insert newest first. Projection order follows the receipt timestamp.
        sources = [self.receipt(f'event-{minute}', stamp=f'{DAY}T12:{minute:02d}:00+00:00')
                   for minute in reversed(range(50))]
        self.sync()
        self.assertEqual(self.read(OUTCOMES).count(b'  Source: [['), 50)
        self.assertIn(sources[-1].encode(), self.read(OUTCOMES))

        sources.append(self.receipt('event-50', stamp=DAY + 'T12:50:00+00:00'))
        originals = [self.read(source) for source in sources]
        self.sync()
        body = self.read(OUTCOMES).decode()
        self.assertEqual(body.count('  Source: [['), 50)
        self.assertNotIn('|event-0]]', body)
        self.assertLess(body.index('|event-1]]'), body.index('|event-50]]'))
        self.assertIn('recap --since', body)
        self.assertIn('`receipts/`', body)
        self.assertEqual(self.read(FLAT), HUMAN)
        self.assertEqual([self.read(source) for source in sources], originals)
        recap = self.cli('recap', '--since', '2026-09-27', '--until', '2026-09-29', '--limit', '100', run=run_python)
        self.assertEqual({item['source'] for item in recap['items']}, set(sources))

    def test_sync_can_prove_and_replace_an_oversized_legacy_index(self):
        sources = sorted(self.receipt(f'old-{i}') for i in range(51))
        self.sync()
        # Old writers preserved CRLF inside summaries and used bare links.
        # An editor later saved the index with LF throughout.
        summary = 'First line.\r\nSecond line.'
        legacy = render({'generated': True, 'kind': 'receipt-index'},
                        '# Outcome source index\n\nThis index links semantic receipts. '
                        'It is not an automatic knowledge compiler.\n\n' +
                        ''.join(f'- {DAY}: {summary}\n  Source: [[{s}]]\n' for s in sources))
        self.write(OUTCOMES, legacy.replace('\r\n', '\n').encode())
        for ident, payload in self.db('SELECT id, payload FROM receipts'):
            self.db('UPDATE receipts SET payload=? WHERE id=?',
                    json.dumps(dict(json.loads(payload), summary=summary)), ident)
        self.db('UPDATE receipt_views SET hash=? WHERE path=?', sha(legacy), OUTCOMES)
        with self.engine.store._connect() as db:
            self.assertEqual(projections.project_receipts(self.engine, db), [])
        self.assertEqual(self.read(OUTCOMES).count(b'  Source: [['), 50)

    def test_receipt_link_alias_cannot_break_the_wikilink(self):
        source = 'receipts/' + 'a' * 64 + '.md'
        for alias, shown in (('update-check-2026-10-16', '|update-check-2026-10-16'),
                             ('a|b]]c#d^e\n[[x', '|a b c d e x'), (' ||[] ', '')):
            self.assertEqual(projections._receipt_link(source, alias), '[[' + source + shown + ']]')
        self.assertEqual(len(projections._receipt_link(source, 'x' * 200)), len('[[' + source + '|]]') + 80)

    def test_views_written_by_older_engines_take_the_alias_without_conflict(self):
        source = self.receipt()
        self.sync()
        # Bytes an engine before #514 wrote and tracked: bare hash link.
        old = self.write(V3, self.read(V3).replace(b'|seed]]', b']]'))
        self.db('UPDATE receipt_views SET hash=? WHERE path=?', sha(old), V3)
        self.assertEqual(self.sync().get('conflicts', []), [])
        self.assertIn(('[[' + source + '|seed]]').encode(), self.read(V3))

    def test_flat_tracking_is_invisible_to_older_engines(self):
        self.receipt()
        self.layout('flat')
        legacy = dict(self.db('SELECT path,hash FROM receipt_views'))
        self.assertNotIn(FLAT, legacy)
        self.assertTrue(all(projections.is_receipt_view_source(path) for path in legacy))
        self.assertEqual(self.db('SELECT path,hash FROM receipt_flat_views'), [(FLAT, sha(self.read(FLAT)))])

    def test_original_flat_tracking_migrates_without_losing_edited_view(self):
        self.receipt()
        self.layout('flat')
        digest = self.tracked()[FLAT]
        # The first version of this feature kept the row in the older table.
        self.db('DELETE FROM receipt_flat_views WHERE path=?', FLAT)
        self.db('INSERT INTO receipt_views VALUES (?,?)', FLAT, digest)
        edited = self.write(FLAT, self.read(FLAT) + b'Human addition.\n')
        self.layout('v3', 'degraded')
        self.assertEqual(self.read(FLAT), edited)
        self.assertEqual(self.db('SELECT hash FROM receipt_views WHERE path=?', FLAT), [])
        self.assertEqual(self.db('SELECT hash FROM receipt_flat_views WHERE path=?', FLAT), [(digest,)])
        self.sync(recover_views=True)
        self.assertViews(V3)

    def test_human_or_foreign_daily_is_indexed_and_never_claimed_even_with_recovery(self):
        foreign = render({'generated': True, 'kind': 'journal'}, '# Another generator\n').encode()
        for name, original in (('human', HUMAN), ('foreign', foreign)):
            with self.subTest(name):
                self.new_vault(name)
                preferences.save_daily_layout(self.vault, 'flat')
                self.write(FLAT, original)
                self.receipt(refs=[FLAT])
                for state in (name + '-state', name + '-fresh-state'):
                    self.new_state(state)
                    for recover in (False, True):
                        self.assertEqual(self.sync(recover_views=recover)['conflicts'], [])
                        self.assertEqual(self.read(FLAT), original)
                        self.assertNotIn(FLAT, self.tracked())
                        self.assertIn('seed', self.visible())
                        self.assertEqual(self.db('SELECT id FROM receipt_view_receipts'), [])
                        [[known]] = self.db('SELECT value FROM metadata WHERE key=?',
                                            projections.RECEIPT_VIEW_SOURCES_ROW)
                        self.assertNotIn(FLAT, json.loads(known))
                        if name == 'human':
                            self.assertEqual(len(self.db('SELECT id FROM markdown_sources WHERE source=?', FLAT)), 1)
                self.assertIn(b'Recorded result.', self.read(OUTCOMES))
                self.assertFalse((self.vault / 'daily/.archive').exists())

    def test_transition_to_flat_with_human_daily_retires_only_old_view(self):
        self.receipt()
        self.sync()
        self.write(FLAT, HUMAN)
        self.layout('flat')
        self.assertEqual(self.read(FLAT), HUMAN)
        self.assertViews(FLAT)

    def test_edited_views_in_both_transitions_stay_visible_until_recovered(self):
        self.receipt()
        hint = 'beyin.py sync --recover-views'
        for old, new, run in (('v3', 'flat', run_python), ('flat', 'v3', run_here)):
            with self.subTest(old=old):
                self.layout(old)
                original = self.write(VIEWS[old], self.read(VIEWS[old]) + b'\nUser edit\r\n')
                self.assertWarned(self.layout(new, 'degraded'), VIEWS[old], kind='receipt_view')
                self.assertEqual(self.read(VIEWS[old]), original)
                self.assertViews(FLAT, V3)
                # The latest CLI sync reports real conflicts even before a hook sees them.
                shown = [self.cli('doctor', run=run)]
                self.assertEqual(drain_queue(self.vault, self.engine.state)['failed'], 0)
                shown.append(self.cli('doctor'))
                hook_health = self.engine.state / 'hook-health.json'
                recorded = hook_health.read_bytes()
                self.engine.sync(index_only=True)
                shown.append(self.cli('doctor'))
                for doctor in shown:
                    self.assertEqual(doctor['sync_status'], 'degraded')
                    self.assertEqual([w['source'] for w in doctor['receipt_view_conflicts']], [VIEWS[old]])
                    self.assertIn(hint, beyin_entry.human_result(doctor, 'doctor'))
                self.assertEqual(shown[2]['receipt_view_conflicts'], shown[1]['receipt_view_conflicts'])

                recovered = self.cli('sync', '--recover-views', run=run)
                self.assertEqual(recovered['status'], 'succeeded', recovered)
                clean = self.cli('doctor')
                self.assertEqual(hook_health.read_bytes(), recorded)
                self.assertEqual((clean['receipt_view_conflicts'], clean['sync_status']), ([], 'succeeded'))
                self.assertEqual(clean['sync_warnings']['count'], 0)
                human = beyin_entry.human_result(clean, 'doctor')
                self.assertNotIn(hint, human)
                self.assertNotIn('Kaynak eşitlemesinde sorun var', human)
                self.assertViews(VIEWS[new])
                [view] = recovered['recovered_views']
                self.assertEqual(self.read(view['archive']), original)

    def test_flat_symlink_is_warned_and_skipped_without_failing_sync(self):
        preferences.save_daily_layout(self.vault, 'flat')
        self.receipt()
        target = self.root / 'outside.md'
        target.write_bytes(HUMAN)
        self.link(target)
        for recover in (False, True):
            result = self.sync('degraded', recover_views=recover)
            self.assertEqual(result['conflicts'], [])
            self.assertWarned(result, FLAT, 'symlink', 'outside vault')
            self.assertTrue((self.vault / FLAT).is_symlink())
            self.assertEqual(target.read_bytes(), HUMAN)
            self.assertTrue((self.vault / OUTCOMES).is_file())
            self.assertIn('seed', self.visible())

    def test_tracked_flat_replaced_by_symlink_is_preserved_with_warning(self):
        self.receipt()
        self.layout('flat')
        (self.vault / FLAT).unlink()
        original = self.read('notes/source.md')
        self.link(self.vault / 'notes/source.md')
        self.assertEqual(self.sync('degraded', recover_views=True)['conflicts'], [])
        self.assertTrue((self.vault / FLAT).is_symlink())
        self.assertEqual(self.read('notes/source.md'), original)

    def link(self, target):
        (self.vault / 'daily').mkdir(exist_ok=True)
        try:
            (self.vault / FLAT).symlink_to(target)
        except OSError as exc:
            self.skipTest('Symlinks unavailable: ' + str(exc))

    def test_two_machines_share_preference_and_produce_identical_views(self):
        self.receipt()
        self.layout('flat')
        other = self.root / 'second-vault'
        shutil.copytree(self.vault, other)
        second = SyncEngine(other, self.root / 'second-state')
        self.assertEqual(preferences.read_daily_layout(other), 'flat')
        for layout in ('flat', 'v3'):  # both independent states also converge on the reverse transition
            self.layout(layout)
            shutil.copyfile(self.vault / '.beyin-daily-layout.json', other / '.beyin-daily-layout.json')
            self.assertEqual(second.sync()['status'], 'succeeded')
            for path in (VIEWS[layout], OUTCOMES):
                self.assertEqual((other / path).read_bytes(), self.read(path))
        self.assertFalse((other / FLAT).exists())

    def test_installed_entry_projects_flat_with_shipped_modules(self):
        preferences.save_daily_layout(self.vault, 'flat')
        installed = install(self.vault, self.engine.state, inherited_env())
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.receipt()  # a new receipt, after the installer's historical migration snapshot
        synced = run_python(self.vault / 'beyin.py', ['sync', '--json'], self.vault, inherited_env())
        self.assertEqual(synced.returncode, 0, synced.stderr)
        # The child process uses the real local zone, not the UTC of this fixture.
        self.zone_patch.stop()
        local_name = projections.receipt_day(NOON) + '.md'
        self.assertTrue((self.vault / 'daily' / local_name).is_file())
        self.assertFalse((self.vault / 'daily/v3' / local_name).exists())
        self.assertEqual(preferences.read_daily_layout(self.vault), 'flat')
        human = run_here(self.vault / 'beyin.py', ['preferences', '--human'], self.vault, inherited_env())
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn('Daily düzeni: flat (daily/YYYY-MM-DD.md)', human.stdout.decode('utf-8'))

    def test_malformed_shared_layout_keeps_sync_and_freezes_views(self):
        # .beyin-daily-layout.json travels through git; a merge conflict must not stop
        # indexing, receipts or hooks. Views stay as they are until the file is valid.
        self.receipt()
        self.layout('flat')
        before = self.read(FLAT)
        name = '.beyin-daily-layout.json'
        self.write(name, b'<<<<<<< HEAD\n{"schema": 1, "daily_layout": "flat"}\n=======\n'
                         b'{"schema": 1, "daily_layout": "v3"}\n>>>>>>> other\n')
        second = self.receipt('second')
        self.assertIn(name, [issue.get('source') for issue in self.sync('degraded')['warnings']])
        self.assertEqual(self.read(FLAT), before)
        self.assertViews(FLAT)
        self.assertIn(FLAT, self.tracked())
        written = self.cli('receipt', '--harness', 'codex', '--event-id', 'during-conflict',
                           '--summary', 'Kayıt sürüyor.', '--ref', 'notes/source.md', run=run_python)
        self.assertEqual(written['status'], 'succeeded')
        self.write(name, b'{"schema": 1, "daily_layout": "flat"}\n')
        self.sync()
        self.assertIn(second.encode(), self.read(FLAT))

    def test_flat_name_alone_is_not_view_provenance(self):
        self.assertFalse(projections.is_receipt_view_source(FLAT))
        self.assertTrue(projections.is_receipt_view_source(FLAT, proven=True))
        self.assertTrue(projections.is_receipt_view_source(V3))


class ViewAfterStateResetTest(DailyFixture):
    """The state is new, so nothing tracks the view of the layout chosen before: an orphan."""

    def orphans(self):
        """An orphan flat view, then an orphan v3 view beside a human daily: (old view, new view, its text)."""
        for old, new in (('flat', 'v3'), ('v3', 'flat')):
            with self.subTest(old=old):
                self.new_vault('orphan-' + old)
                self.receipt()
                self.layout(old)
                generated = self.read(VIEWS[old])
                if new == 'flat':
                    self.write(FLAT, HUMAN)
                preferences.save_daily_layout(self.vault, new)
                self.new_state('rebuilt-' + old)
                yield VIEWS[old], VIEWS[new], HUMAN if new == 'flat' else generated

    def test_an_unchanged_orphan_is_retired(self):
        for old, new, expected in self.orphans():
            for _ in range(2):
                self.sync()
                self.assertViews(new)
                self.assertEqual(self.read(new), expected)
                self.assertNotIn(old, self.tracked())
                self.assertEqual(new in self.tracked(), expected != HUMAN)
            self.assertEqual(list(self.vault.glob('daily/**/.archive')), [])

    def test_an_edited_orphan_is_preserved_until_explicit_recovery(self):
        for old, new, expected in self.orphans():
            original = self.write(old, self.read(old) + b'\nHuman addition\r\n')
            for _ in range(2):
                self.assertWarned(self.sync('degraded'), old, kind='receipt_view')
                self.assertEqual((self.read(old), self.read(new)), (original, expected))
                self.assertEqual(new in self.tracked(), expected != HUMAN)
            [view] = self.sync(recover_views=True)['recovered_views']
            self.assertViews(new)
            self.assertEqual(self.read(new), expected)
            self.assertEqual(self.read(view['archive']), original)
            self.assertEqual((self.vault / view['archive']).parent, (self.vault / old).parent / '.archive')

    def test_legacy_orphan_recorded_as_alias_can_still_be_retired(self):
        self.receipt()
        self.layout('flat')
        preferences.save_daily_layout(self.vault, 'v3')
        self.new_state('rebuilt-state')
        # The original implementation kept an orphan only in its alias table
        # after one sync. Upgrading that already-built state must repair it too.
        self.db('CREATE TABLE receipt_view_aliases(source TEXT PRIMARY KEY, identity TEXT NOT NULL)')
        self.db('INSERT INTO receipt_view_aliases VALUES (?,?)', FLAT, json.dumps(
            {'identity': self.engine._source_identity(self.vault / FLAT), 'sha256': sha(self.read(FLAT))}))
        self.sync()
        self.assertViews(V3)


class ViewDerivedReceiptTest(DailyFixture):
    """A receipt whose only source is a generated view repeats the engine's own text: it stays withheld."""

    def setUp(self):
        super().setUp()
        self.receipt()
        self.layout('flat')
        self.derived = self.receipt('view-derived', [FLAT])
        self.marker = self.vault / 'receipts' / (sha('view-derived') + projections.RECEIPT_VIEW_RECEIPT_SUFFIX)

    def reuse_day(self):
        """The view is retired, and the user writes a journal under its name."""
        self.sync()
        self.layout('v3')
        self.assertViews(V3)
        self.write(FLAT, HUMAN)
        self.receipt('human-derived', [FLAT])

    def assertWithheld(self, *visible):
        self.assertEqual(set(self.visible()), {'seed', *visible})

    def test_withheld_across_state_rebuild_and_layout_change(self):
        self.sync()
        self.assertWithheld()
        preferences.save_daily_layout(self.vault, 'v3')
        self.new_state('fresh-state')
        self.engine.sync()
        self.assertWithheld()

    def test_edited_tracked_flat_view_stays_quarantined_without_generated_header(self):
        self.write(FLAT, HUMAN)
        self.sync('degraded')
        self.assertWithheld()
        self.assertEqual(self.read(FLAT), HUMAN)

    def test_provenance_survives_human_reuse_state_reset_and_a_copied_vault(self):
        immutable = self.read(self.derived)
        self.reuse_day()
        self.sync()
        self.assertWithheld('human-derived')
        self.new_state('rebuilt-state')
        self.sync()
        self.assertWithheld('human-derived')
        with self.engine.store._connect() as db:
            recap = projections.recent_receipts(db, vault=self.vault, today=date.fromisoformat(DAY))
        self.assertNotIn(self.derived, [item['source'] for item in recap['items']])
        self.assertEqual(self.read(self.derived), immutable)
        shutil.copytree(self.vault, self.root / 'copied-vault')
        self.vault = self.root / 'copied-vault'
        self.new_state('copied-state')
        self.sync()
        self.assertWithheld('human-derived')

    def test_pre_upgrade_quarantine_rows_are_backfilled_after_view_retirement(self):
        self.reuse_day()
        self.marker.unlink()  # the old version had only the existing SQLite quarantine row
        self.sync()
        self.assertTrue(self.marker.is_file())
        self.new_state('rebuilt-state')
        self.sync()
        self.assertWithheld('human-derived')

    def test_damaged_quarantine_marker_stays_fail_closed_without_hiding_new_human_receipts(self):
        self.reuse_day()
        self.sync()
        invalid_schema = json.dumps({'schema': True, 'kind': 'receipt-view-quarantine',
                                     'event_id_sha256': sha('view-derived')})
        for number, malformed in enumerate(('{broken', '[]', invalid_schema, 'x' * 5000)):
            with self.subTest(malformed=malformed[:30]):
                self.marker.write_text(malformed, encoding='utf-8')
                self.new_state(f'rebuilt-{number}')
                self.sync('degraded')
                self.assertEqual(self.marker.read_text(encoding='utf-8'), malformed)
                self.assertWithheld('human-derived')

    def assertViewWaitsForMarker(self, failure, reason):
        """The view may go only after the marker is safely on disk: it stays while that fails, then goes."""
        original = self.read(FLAT)
        preferences.save_daily_layout(self.vault, 'v3')
        with failure:
            result = self.sync('degraded')
        self.assertTrue(any(reason in w['reason'] for w in result['warnings']))
        self.assertEqual(self.read(FLAT), original)
        self.assertWithheld()
        self.sync()
        self.assertViews(V3)
        self.new_state('rebuilt-state')
        self.engine.sync()
        self.assertWithheld()

    def test_quarantine_marker_write_failure_preserves_view_and_retries(self):
        atomic = sync_module.atomic

        def fail_marker(path, content):
            if str(path).endswith(projections.RECEIPT_VIEW_RECEIPT_SUFFIX):
                raise OSError('injected provenance write failure')
            return atomic(path, content)
        self.assertViewWaitsForMarker(patch.object(sync_module, 'atomic', fail_marker),
                                      'receipt quarantine provenance unavailable')

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_quarantine_directory_fsync_failure_keeps_view_until_durable(self):
        receipts_inode = (self.vault / 'receipts').stat().st_ino
        fsync = os.fsync

        def fail_directory(fd):
            info = os.fstat(fd)
            if stat.S_ISDIR(info.st_mode) and info.st_ino == receipts_inode:
                raise OSError('injected receipts directory durability failure')
            return fsync(fd)
        self.assertViewWaitsForMarker(patch('os.fsync', fail_directory), 'provenance not durable')

    def test_flat_archive_alias_sidecar_survives_state_rebuild(self):
        raw = self.write(FLAT, b'# View with removed header\n')
        try:
            os.link(self.vault / FLAT, self.vault / 'notes/alias.md')
        except OSError as exc:
            self.skipTest('Hard links unavailable: ' + str(exc))
        self.receipt('alias-derived', ['notes/alias.md'])
        [view] = self.sync(recover_views=True)['recovered_views']
        archive = self.vault / view['archive']
        self.assertEqual(archive.parent, self.vault / 'daily/.archive')
        self.assertEqual(archive.read_bytes(), raw)
        self.new_state('fresh-state')
        self.sync()
        self.assertNotIn('alias-derived', self.visible())
        sidecar = Path(str(archive) + '.provenance.json')
        sidecar.write_text(json.dumps(dict(json.loads(sidecar.read_text(encoding='utf-8')), view=V3)), encoding='utf-8')
        warnings = []
        self.assertEqual(projections.archived_receipt_view_aliases(self.engine, warnings), set())
        self.assertTrue(warnings, 'sidecar must belong to the adjacent view directory')


# daily/v3 is named by the reader's local day while receipt stamps stay as written (#149, #1546).
PLUS3 = timezone(timedelta(hours=3), 'UTC+3')
LATE_UTC = '2026-09-28T21:30:00+00:00'  # 00:30 on 2026-09-29 at UTC+3
NEXT_V3 = 'daily/v3/2026-09-29.md'
LATE = 'Late night outcome.'


class DailyLocalDayTest(DailyFixture):
    def days(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in (self.vault / 'daily/v3').glob('*.md'))

    def sync_in(self, zone, status='succeeded'):
        self.zone = zone
        result = self.sync(status)
        self.assertEqual(result['conflicts'], [])
        return result

    def test_receipt_day_follows_the_zone_and_an_unreadable_stamp_has_none(self):
        for stamp, zone, day in ((LATE_UTC, PLUS3, '2026-09-29'), (LATE_UTC, timezone.utc, '2026-09-28'),
                                 ('2026-09-28T21:30:00Z', PLUS3, '2026-09-29'),
                                 ('2026-09-28T21:30:00', PLUS3, '2026-09-29'),  # naive is UTC
                                 ('2026-09-29T00:30:00+03:00', timezone.utc, '2026-09-28'),
                                 ('2026-13-45T00:00:00+00:00', PLUS3, None), ('../../evil', PLUS3, None),
                                 ('', PLUS3, None), (5, PLUS3, None), (None, PLUS3, None)):
            with self.subTest(stamp=stamp, zone=zone):
                self.assertEqual(projections.receipt_day(stamp, zone), day)

    def test_an_untouched_view_of_the_utc_day_is_replaced_so_no_outcome_is_listed_twice(self):
        self.receipt('ev-late', stamp=LATE_UTC, summary=LATE)
        self.receipt('ev-noon', stamp='2026-09-28T09:00:00+00:00', summary='Noon outcome.')
        self.sync_in(timezone.utc)  # the view as main named it before #149
        self.assertEqual(self.days(), [V3])
        self.sync_in(PLUS3)
        self.assertEqual(self.days(), [V3, NEXT_V3])
        self.assertNotIn(LATE.encode(), self.read(V3))
        self.assertIn(LATE.encode(), self.read(NEXT_V3))
        self.assertIn(('## ' + LATE_UTC).encode(), self.read(NEXT_V3))  # the stamp itself stays as written
        self.assertIn(b'- 2026-09-29: ' + LATE.encode(), self.read(OUTCOMES))

    def test_day_left_without_outcomes_is_removed_file_and_tracking_row(self):
        self.receipt('ev-late', stamp=LATE_UTC, summary=LATE)
        for deleted_by_hand in (False, True):
            self.sync_in(timezone.utc)
            self.assertEqual(set(self.tracked()), {V3, OUTCOMES})
            if deleted_by_hand:
                (self.vault / V3).unlink()
            self.sync_in(PLUS3)
            self.assertEqual(self.days(), [NEXT_V3])
            self.assertEqual(set(self.tracked()), {NEXT_V3, OUTCOMES})

    def test_edited_stale_view_is_never_removed_and_is_reported(self):
        self.receipt('ev-late', stamp=LATE_UTC, summary=LATE)
        self.sync_in(timezone.utc)
        edited = self.write(V3, self.read(V3) + b'\nMy own note.\n')
        self.assertWarned(self.sync_in(PLUS3, 'degraded'), V3, 'manual receipt view edit preserved',
                          kind='receipt_view')
        self.assertEqual(self.read(V3), edited)
        self.assertEqual(self.days(), [V3, NEXT_V3])
        # Moving the note out of the generated folder resolves it; nothing else is touched.
        (self.vault / V3).rename(self.vault / 'notes/kept.md')
        self.sync_in(PLUS3)
        self.assertEqual(self.read('notes/kept.md'), edited)
        self.assertNotIn(V3, self.tracked())

    def test_unreadable_stamp_is_skipped_with_a_warning_not_given_an_invented_day(self):
        self.receipt('ev-ok', stamp=LATE_UTC)
        self.sync_in(PLUS3)
        # An older runtime row; receipt files are validated on read.
        self.db('INSERT INTO receipts VALUES (?,?)', 'ev-bad', json.dumps(
            {'event_id': 'ev-bad', 'summary': 'Bad stamp.', 'refs': ['notes/source.md'], 'harness': 'codex',
             'created_at': '2026-13-45T00:00:00+00:00'}))
        self.assertWarned(self.sync_in(PLUS3, 'degraded'), 'receipts/' + sha('ev-bad') + '.md', 'unreadable receipt')
        self.assertEqual(self.days(), [NEXT_V3])
        self.assertNotIn(b'Bad stamp.', self.read(OUTCOMES))


@unittest.skipUnless(hasattr(time, 'tzset'), 'time.tzset is POSIX only')
class SystemZoneTest(DailyFixture):
    def setUp(self):
        super().setUp()
        self.zone_patch.stop()
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(time.tzset)
        self.addCleanup(environment.stop)

    def system_zone(self, name):
        os.environ['TZ'] = name
        time.tzset()

    def written(self, event_id):
        before = datetime.now(timezone.utc)
        self.engine.receipt(event_id, 'Outcome of ' + event_id + '.', ['notes/source.md'], 'codex')
        stamp = sync_module.parse(self.read('receipts/' + sha(event_id) + '.md').decode())[0]['created_at']
        self.assertTrue(before <= datetime.fromisoformat(stamp) <= datetime.now(timezone.utc), stamp)
        return stamp

    def headings(self):
        return [line[3:] for path in sorted((self.vault / 'daily/v3').glob('*.md'))
                for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('## ')]

    def test_receipt_keeps_the_hour_of_the_place_it_was_written_in(self):
        self.receipt('ev-old', stamp='2026-09-28T09:00:00+00:00')  # written before the offset was stored
        stamps = ['2026-09-28T09:00:00+00:00']
        # POSIX signs. Order follows the instant, whether the wall clock runs ahead or behind the one before.
        for place, zone, offset in (('berlin', 'Etc/GMT-1', '+01:00'), ('istanbul', 'Etc/GMT-3', '+03:00'),
                                    ('alaska', 'Etc/GMT+9', '-09:00')):
            self.system_zone(zone)
            stamps.append(self.written('ev-' + place))
            self.assertTrue(stamps[-1].endswith(offset), stamps[-1])
            self.assertEqual(sorted(self.headings()), sorted(stamps))
        report = self.sync()
        self.assertEqual((report['conflicts'], report['warnings']), ([], []))
        self.assertEqual(self.headings(), stamps)

    def test_a_view_and_a_conflict_copy_are_named_by_the_system_local_day(self):
        class Late(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 31, 22, 5, tzinfo=timezone.utc)
        self.system_zone('Etc/GMT-3')
        self.receipt('ev-late', stamp=LATE_UTC)
        self.assertEqual(self.sync()['conflicts'], [])
        self.assertEqual([path.name for path in (self.vault / 'daily/v3').glob('*.md')], ['2026-09-29.md'])
        with patch.object(mutation.datetime, 'datetime', Late):
            name = mutation.isolate_conflict(self.vault, {'source': 'notes/source.md', 'payload': {'text': 'Metin.'}},
                                             self.engine)
        self.assertRegex(name, r'^notes/source\.sync-conflict-20270101-010500-[0-9a-f]{8}\.md$')


if __name__ == '__main__':
    unittest.main()
