"""`ingest` takes a list completely or names what it wrote; an inbox file nobody can read makes the scan partial.

Synthetic vaults, no network.
"""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage

CLI = ROOT / 'scripts/beyin_v3.py'


class InboxCase(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-ingest-inbox-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()


class IngestBatchTest(InboxCase):
    """The whole list is validated before the first write; an error names the failing index."""

    def setUp(self):
        super().setUp()
        self.source = self.vault / 'knowledge/kaynak.md'
        self.source.parent.mkdir(parents=True)
        self.source.write_text('Nebula batch ingest source.\n', encoding='utf-8')
        self.env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')

    def ingest(self, *records, run=run_here):
        """Ingest (id, text) pairs, or a record as it is; `ingest` of one record takes it without a list."""
        records = [{'id': record[0], 'source': 'knowledge/kaynak.md', 'text': record[1]}
                   if isinstance(record, tuple) else record for record in records]
        return run(CLI, ['--vault', self.vault, '--state', self.state, '--json', 'ingest'],
                   self.vault, self.env, records if len(records) > 1 else records[0])

    def stored(self, query='SELECT id FROM records ORDER BY id'):
        database = self.state / 'memory.sqlite3'
        if not database.is_file():
            return []
        with contextlib.closing(sqlite3.connect(database)) as db:
            return [row if len(row) > 1 else row[0] for row in db.execute(query)]

    def assert_refused(self, result, error):
        self.assertEqual(result.stdout.strip(), b'')
        self.assertNotEqual(result.returncode, 0)
        answer = json.loads(result.stderr)
        self.assertEqual((answer['error'], answer['failed_index'], answer['written_ids']), (error, 1, []))
        return answer['message']

    def test_a_bad_item_writes_nothing_and_reports_its_index(self):
        invalid = self.ingest(('batch-first', 'X'), {'id': 'invalid'}, run=run_python)
        self.assertEqual(self.assert_refused(invalid, 'ValueError'), 'record text required')
        self.assert_refused(self.ingest(('batch-dup', 'A'), ('batch-dup', 'B')), 'RevisionConflict')
        self.assertEqual(self.stored(), [])
        single = self.ingest(('already', 'A'))
        self.assertEqual(single.returncode, 0, single.stderr)
        self.assertEqual(json.loads(single.stdout)['id'], 'already')
        self.assert_refused(self.ingest(('batch-new', 'Y'), ('already', 'B')), 'RevisionConflict')
        self.assertEqual(self.stored(), ['already'])

    def test_a_valid_batch_writes_every_item(self):
        result = self.ingest(('batch-one', 'X'), ('batch-two', 'Y'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([item['id'] for item in json.loads(result.stdout)], ['batch-one', 'batch-two'])
        self.assertEqual(self.stored(), ['batch-one', 'batch-two'])

    def test_a_source_removed_after_the_check_reports_what_was_written(self):
        second = self.vault / 'knowledge/second.md'
        second.write_bytes(b'Synthetic second source.\n')
        batch = self.root / 'batch.json'
        batch.write_text(json.dumps([{'id': 'batch-first', 'source': 'knowledge/kaynak.md', 'text': 'First'},
                                     {'id': 'batch-second', 'source': 'knowledge/second.md', 'text': 'Second'}]))
        before = self.source.read_bytes(), batch.read_bytes()
        validated = []
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, 'path', sys.path[:]))
        spec = importlib.util.spec_from_file_location('beyin_batch_cli_subject', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        engine = cli.load_engine()
        real_ingest, real_validate = engine.MemoryStore.ingest, engine.MemoryStore._validate

        def validate(store, record, **kwargs):
            result = real_validate(store, record, **kwargs)
            validated.append(record['id'])
            return result

        def ingest(store, record):
            if record['id'] == 'batch-second':  # both have passed the check and the first is written
                self.assertEqual(validated, ['batch-first', 'batch-second', 'batch-first'])
                second.unlink()
            return real_ingest(store, record)
        with patch.dict(os.environ, self.env, clear=True), patch.object(cli, 'load_engine', return_value=engine), \
                patch.multiple(engine.MemoryStore, ingest=ingest, _validate=validate):
            answer, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), '--json', 'ingest',
                                     '--file', str(batch)], return_result=True)
        self.assertEqual(code, 1)
        self.assertEqual((answer['error'], answer['message']), ('ValueError', 'source missing or outside vault'))
        self.assertEqual((answer['failed_index'], answer['written_ids']), (1, ['batch-first']))
        self.assertEqual(self.stored(), ['batch-first'])
        self.assertEqual(self.stored('SELECT event_type,record_id FROM events ORDER BY sequence'),
                         [('ingest', 'batch-first')])
        self.assertEqual((self.source.read_bytes(), batch.read_bytes()), before)
        self.assertFalse(second.exists())
        self.assertEqual(list((self.state / 'journal').glob('*')), [])


class InboxFileErrorsTest(InboxCase):
    """Unreadable inbox metadata is an incomplete scan, not a pending capture."""

    def setUp(self):
        super().setUp()
        self.inbox = self.vault / 'inbox'
        self.inbox.mkdir()
        self.state.mkdir()
        self.good = self.inbox / 'readable.md'
        self.good.write_text('# Readable capture\n', encoding='utf-8')
        self.blocked = self.inbox / 'blocked.md'
        self.blocked.write_text('---\ntur: yakala\ndurum: islendi\ncreated: 2020-01-01\n---\n# Processed\n',
                                encoding='utf-8')

    def opening(self, target, instead):
        """Path.open() with another answer for one file."""
        original = Path.open

        def open_file(path, *args, **kwargs):
            return instead() if path.resolve() == target.resolve() else original(path, *args, **kwargs)
        return patch.object(Path, 'open', open_file)

    def test_a_failed_read_does_not_guess_pending_state_from_mtime(self):
        def refuse(*args):
            raise PermissionError('PRIVATE-CANARY')

        class FailedStream:
            read = refuse
        before = self.blocked.read_bytes()
        for name, instead in (('open', refuse), ('read', lambda: contextlib.nullcontext(FailedStream()))):
            with self.subTest(name), self.opening(self.blocked, instead):
                report = hygiene.inbox_report(self.vault, state=self.state)
                row = report['folders'][0]
                self.assertEqual((row['notes'], row.get('error')), (1, 'PermissionError'), row)
                self.assertTrue(report['attention'])
                summary = triage.scan_inbox(self.vault, self.good.stat().st_mtime, self.state)
                self.assertEqual((summary['count'], summary.get('status')), (1, 'partial'), summary)
                human = triage.format_human({'inbox': summary})
                self.assertIn('Taranabilen bekleyen kaynak: 1 (eksik tarama)', human)
                self.assertNotIn('PRIVATE-CANARY', json.dumps(report) + json.dumps(summary) + human)
        self.assertEqual(self.blocked.read_bytes(), before)

    def test_readable_bad_date_still_uses_mtime_and_processed_card_stays_excluded(self):
        self.good.write_text('---\ncreated: not-a-date\n---\n# Readable capture\n', encoding='utf-8')
        report = hygiene.inbox_report(self.vault, state=self.state, now=self.good.stat().st_mtime)
        self.assertEqual(report['folders'][0]['notes'], 1)
        self.assertEqual(report['folders'][0]['oldest_days'], 0)
        self.assertNotIn('error', report['folders'][0])
        self.assertFalse(report['attention'])

    def test_index_filename_is_excluded_before_opening(self):
        index = self.inbox / 'Inbox.md'
        index.write_text('# Inbox index\n', encoding='utf-8')
        with self.opening(index, lambda: self.fail('Known index filename must not be read')):
            report = hygiene.inbox_report(self.vault, state=self.state)
        self.assertEqual(report['folders'][0]['notes'], 1)
        self.assertNotIn('error', report['folders'][0])


class InstalledInboxFileErrorsTest(InboxCase):
    @unittest.skipIf(os.name == 'nt', 'POSIX file permissions required')
    def test_permission_loss_is_partial_in_cli_and_recovers_without_writes(self):
        vault, state, env = self.vault, self.state, isolated_env(self.root / 'home')
        done = install_here(vault, state, env)
        self.assertEqual(done.returncode, 0, done.stderr)

        def cli(*args):
            done = beyin_here(vault, env, *args)
            self.assertEqual((done.returncode, done.stderr), (0, b''))
            return done.stdout.decode('utf-8')

        cli('preferences', '--inbox-report', 'on')
        cli('doctor')
        inbox = vault / 'inbox'
        inbox.mkdir(exist_ok=True)
        (inbox / 'readable.md').write_text('# Waiting\n', encoding='utf-8')
        blocked = inbox / 'blocked.md'
        for front, restored_count in (('tur: yakala\ndurum: islendi\n', 1), ('', 2)):
            with self.subTest(processed=bool(front)):
                blocked.write_text('---\n' + front + 'created: 2020-01-01\n---\n# PRIVATE-CANARY\n', encoding='utf-8')
                before_vault, before_state = snapshot(vault), snapshot(state)
                before_times = {p: p.stat().st_mtime_ns for p in vault.rglob('*.md')}
                blocked.chmod(0)
                try:
                    try:
                        blocked.read_bytes()
                    except PermissionError:
                        pass
                    else:
                        self.skipTest('current user bypasses file permissions')
                    for flags in ((), ('--json',)):
                        report = json.loads(cli('triage', *flags))['inbox']
                        self.assertEqual(report.get('status'), 'partial', report)
                        self.assertEqual(report['count'], 1)
                        self.assertEqual(report['folders'][0]['error'], 'PermissionError')
                        self.assertNotIn('PRIVATE-CANARY', json.dumps(report))
                    self.assertIn('Taranabilen bekleyen kaynak: 1 (eksik tarama)', cli('triage', '--human'))
                    doctor = json.loads(cli('doctor'))['inbox']
                    self.assertEqual(doctor['folders'][0]['notes'], 1)
                    self.assertEqual(doctor['folders'][0]['error'], 'PermissionError')
                    self.assertTrue(doctor['attention'])
                    self.assertIn('inbox (okunamadı: PermissionError)', cli('doctor', '--human'))
                finally:
                    blocked.chmod(0o600)
                self.assertEqual(snapshot(vault), before_vault)
                self.assertEqual(snapshot(state), before_state)
                self.assertEqual({p: p.stat().st_mtime_ns for p in before_times}, before_times)
                recovered = json.loads(cli('triage'))['inbox']
                self.assertEqual(recovered['count'], restored_count)
                self.assertNotIn('status', recovered)


if __name__ == '__main__':
    unittest.main()
