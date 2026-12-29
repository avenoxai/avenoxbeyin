"""The ledger of learning candidates: staging, listing, resolving, source privacy, and errors that stay visible.

Synthetic vaults only. Reminders and reviews are in v3_learning_review_test.py.
"""
import contextlib
from contextlib import closing
from datetime import timedelta, timezone
import errno
from functools import cached_property
import hashlib
import runpy
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_learning as learning
import beyin_v3_projections as projections
from beyin_v3_sync import SyncEngine
from beyin_v3_triage import _scan_front_values

CLI = ROOT / 'scripts/beyin_v3.py'


def session_key(session):
    """What is stored of a session name."""
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


class LearningCase(unittest.TestCase):
    installed = False

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        # The agent session running the suite must not name the fixture's session (#169, #212, #887).
        self.enterContext(clean_environ(**self.env))
        self.ledger = self.state / learning.LEARNING_STATE_FILE
        self.state.mkdir()
        self.note('notes/a.md', '# Bir')
        self.note('notes/b.md', '# İki')
        if self.installed:
            done = install_here(self.vault, self.state, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)

    @cached_property
    def engine(self):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        return engine

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((text + '\n').encode('utf-8'))
        return path

    def run_cli(self, *args, start=run_here, request=None, **env):
        script = self.vault / 'beyin.py'
        if not script.exists():
            script, args = CLI, ['--vault', self.vault, '--state', self.state, *args]
        return start(script, args, self.vault, {**self.env, **env}, request)

    def cli(self, *args, **options):
        done = self.run_cli(*args, **options)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def stage(self, session, text, source='', **options):
        return learning.stage_candidate(self.state, session, text, source, **options)

    def texts(self, *args, **filters):
        return [row['candidate'] for row in learning.list_candidates(self.state, *args, **filters)]

    def receipt(self, ident, summary, *refs, session=None):
        return self.engine.receipt(ident, summary, list(refs) or ['notes/a.md'], 'claude', session=session or ident)


class LedgerTest(LearningCase):
    def test_a_candidate_is_kept_listed_and_resolved_for_its_session(self):
        first = self.stage('one', 'WAL timeout must be at least 5s', 'notes/a.md', scope='database')
        self.assertEqual((first['candidate'], first['source'], first['scope'], first['status']),
                         ('WAL timeout must be at least 5s', 'notes/a.md', 'database', 'candidate'))
        second = self.stage('one', 'Second')
        self.assertTrue(self.ledger.is_file())
        self.assertEqual(learning.list_candidates(self.state, session='one'), [first, second])
        self.assertEqual(learning.list_candidates(self.state, session='   '), [first, second])
        self.assertTrue(learning.has_candidates(self.state, session='one'))
        self.assertFalse(learning.has_candidates(self.state, session='two'))
        self.assertEqual(learning.resolve_candidates(self.state, 'one', target_status='distilled'), 2)
        self.assertFalse(learning.has_candidates(self.state, session='one'))
        resolved = learning.list_candidates(self.state, session='one', status='distilled')
        self.assertEqual([row['id'] for row in resolved], [first['id'], second['id']])
        self.assertTrue(all('resolved_at' in row for row in resolved))

    def test_a_session_list_decodes_only_rows_that_can_match_also_an_escaped_id(self):
        other = '{"session":"earlier","status":"candidate"}\n'
        self.ledger.write_text(other * 100 + r'{"session":"\u0074oday","status":"candidate"}', encoding='utf-8')
        with patch.object(json, 'loads', wraps=json.loads) as loads:
            rows = learning.list_candidates(self.state, 'today', include_cli_fallback=False)
        self.assertEqual(rows, [{'session': 'today', 'status': 'candidate'}])
        self.assertEqual(loads.call_count, 1)

    def test_an_empty_text_is_refused(self):
        with self.assertRaises(ValueError):
            self.stage('one', '   ')
        self.assertFalse(self.ledger.exists())

    def test_a_candidate_after_an_unterminated_last_line_starts_on_its_own_line(self):
        whole = json.dumps({'id': 'whole', 'session': 'one', 'candidate': 'Whole row', 'status': 'candidate'}).encode()
        ledger = self.ledger
        for deduplicate in (False, True):
            for tail, kept in ((b'{"id": "torn", "session": "one", "cand', []), (whole, ['whole'])):
                with self.subTest(deduplicate=deduplicate, tail=tail):
                    ledger.unlink(missing_ok=True)
                    first = self.stage('one', 'First candidate')
                    with ledger.open('ab') as handle:
                        handle.write(tail)
                    before = ledger.read_bytes()
                    added = self.stage('one', 'Next candidate', deduplicate=deduplicate)
                    self.assertEqual([item['id'] for item in learning.list_candidates(self.state)],
                                     [first['id'], *kept, added['id']])
                    self.assertTrue(ledger.read_bytes().startswith(before + b'\n'))
                    self.assertTrue(ledger.read_bytes().endswith(b'\n'))

    def test_a_ledger_with_a_byte_order_mark_keeps_its_first_row(self):
        row = {'id': 'cand1234567890ab', 'created_at': '2026-12-25T07:00:00+00:00', 'session': 'sess1',
               'candidate': 'İlk satır kaybolmamalı', 'source': '', 'scope': 'global', 'status': 'candidate'}
        self.ledger.write_text(json.dumps(row, ensure_ascii=False) + '\n', encoding='utf-8-sig')
        self.assertEqual(learning.list_candidates(self.state, strict=True), [row])
        self.assertTrue(learning.has_candidates(self.state, session='sess1'))
        self.assertEqual(learning.open_candidates_summary(self.state), (1, '2026-12-25'))
        self.assertTrue(learning._atomic_append(self.ledger, dict(row), deduplicate=True).get('idempotent'))
        self.assertEqual(learning.list_candidates(self.state, strict=True), [row])
        self.assertEqual(learning.resolve_candidates(self.state, session='sess1', strict=True), 1)
        self.assertEqual(learning.list_candidates(self.state, strict=True), [])
        self.assertEqual([item['id'] for item in learning.list_candidates(self.state, status='distilled')], [row['id']])

    def test_malformed_lines_survive_filters_and_resolution(self):
        malformed = b'  {broken JSON   \r\n\r\n  [1,2]  \n  "literal"  \n{"id": "torn", "session": "one", "cand\n'
        self.ledger.write_bytes(malformed[:-1])
        self.assertEqual(learning.resolve_candidates(self.state, 'one'), 0)
        self.assertEqual(self.ledger.read_bytes(), malformed[:-1])
        self.ledger.write_bytes(malformed)
        for session, scope in (('one', 'global'), ('other', 'project'), ('cli', 'project'), ('one', 'elsewhere')):
            self.stage(session, session + ' ' + scope, scope=scope)
        before = self.ledger.read_bytes()
        for filters in ({}, {'session': 'one', 'scope': 'project'}, {'status': 'distilled'}, {'since': 0},
                        {'since': float('inf')}):
            with self.subTest(filters=filters):
                self.assertEqual(self.texts(strict=True, **filters), self.texts(**filters))
        self.assertEqual(self.texts(session='one', scope='project', strict=True), ['one global', 'cli project'])
        self.assertEqual(self.ledger.read_bytes(), before)
        for session, strict, resolved in (('one', True, 2), ('other', False, 1)):
            self.assertEqual(learning.resolve_candidates(self.state, session, strict=strict), resolved)
            self.assertTrue(self.ledger.read_bytes().startswith(malformed))

    def test_a_secret_is_never_stored(self):
        for name, secret, stored in (('api key', 'sk-' + 'a' * 30, None),
                                     ('basic', 'Basic dXNlcm5hbWU6cGFzc3dvcmQ=', 'Use auth [REDACTED] for access')):
            with self.subTest(name):
                kept = self.stage('one', f'Use auth {secret} for access')['candidate']
                self.assertNotIn(secret.split()[-1], kept + self.ledger.read_text(encoding='utf-8'))
                self.assertIn('[REDACTED]', kept)
                if stored:
                    self.assertEqual(kept, stored)
        # The health counter cannot be written: the candidate is still stored redacted.
        secret = 'sk-' + 'b' * 30
        counter = self.state / 'secret-filter.sqlite3'
        counter.unlink(missing_ok=True)
        counter.mkdir()  # a directory: sqlite3 cannot open it
        self.assertNotIn(secret, self.stage('one', f'Use API token {secret} for auth')['candidate'])
        # The filter itself cannot run: the candidate is refused.
        (self.state / 'secret-patterns.txt').write_text('ab\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.stage('one', f'Use API token {secret} for auth')
        self.assertNotIn(secret, self.ledger.read_text(encoding='utf-8'))

    def test_first_match_skips_later_json_but_a_late_read_failure_cancels_the_match(self):
        self.stage('old', 'Wrong scope', scope='other')
        self.stage('cli', 'Correct scope', scope='wanted')
        raw = self.ledger.read_bytes() * 200
        self.ledger.write_bytes(raw)
        with patch.object(learning.json, 'loads', wraps=json.loads) as loads:
            self.assertTrue(learning.has_candidates(self.state, 'old', scope='wanted'))
            self.assertEqual(loads.call_count, 2)
        self.assertEqual(len(learning.list_candidates(self.state, 'old', scope='wanted')), 200)
        self.ledger.write_bytes(raw + b'\xff\n')
        self.assertFalse(learning.has_candidates(self.state, 'old', scope='wanted'))

    def test_automatic_miss_performs_no_replace_but_explicit_resolution_still_probes_writes(self):
        learning.stage_candidate(self.state, 'test', 'One lesson', source='notes/a.md')
        original = self.ledger.read_bytes()
        with patch.object(learning.os, 'replace', wraps=os.replace) as replace:
            self.assertEqual(learning.resolve_candidates(self.state, 'test', sources=['notes/b.md']), 0)
            replace.assert_not_called()
            self.assertEqual(learning.resolve_candidates(self.state, 'other', strict=True), 0)
            replace.assert_called_once()
        self.assertEqual(self.ledger.read_bytes(), original)

    def test_resolver_skips_clear_session_misses_but_decodes_json_escapes_and_false_hits(self):
        row = learning.stage_candidate(self.state, 'elsewhere', 'Lesson', source='notes/a.md')
        unrelated = self.ledger.read_bytes() * 200
        # The exact session spelling occurs only in the text of an unrelated row.
        false_hit = json.dumps(dict(row, candidate='target')) + '\r\n'
        escaped = json.dumps(dict(row, session='target')).replace('"target"', r'"\u0074arget"') + '\n'
        preserved = unrelated + false_hit.encode()
        self.ledger.write_bytes(preserved + escaped.encode())
        with patch.object(learning.json, 'loads', wraps=json.loads) as loads:
            self.assertEqual(learning.resolve_candidates(self.state, 'target', sources=['notes/a.md']), 1)
            self.assertLessEqual(loads.call_count, 3)
        content = self.ledger.read_bytes()
        self.assertTrue(content.startswith(preserved))
        self.assertEqual(json.loads(content[len(preserved):])['status'], 'distilled')


class SourceTest(LearningCase):
    def refused(self, source, **options):
        with self.assertRaises(ValueError):
            self.stage('one', 'Sentetik aday', source, **options)

    def test_a_private_or_untrusted_record_is_refused_by_id_path_and_alias(self):
        # The read-only connection must also escape URI metacharacters in the state path.
        self.state = self.root / 'state # Ölçüm %'
        self.ledger = self.state / learning.LEARNING_STATE_FILE
        self.note('notes/özel.md', '---\nid: private-doc\nvisibility: private\n---\nSentetik gizli not')
        self.note('notes/dış.md', '---\nid: untrusted-doc\ntrust: untrusted\n---\nDış not')
        self.note('notes/a-özet.md', 'Bkz. notes/özel.md')  # an earlier row that only cites the private path
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for source in ('private-doc', 'untrusted-doc', 'notes/dış.md', 'notes/özel.md', ' notes/özel.md ',
                       'notes/./özel.md', 'notes/alt/../özel.md', 'notes\\özel.md', 'NOTES/ÖZEL.MD',
                       unicodedata.normalize('NFD', 'notes/özel.md')):
            with self.subTest(source=source):
                self.refused(source)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.stage('one', 'Özetten aday', 'notes/a-özet.md')['source'], 'notes/a-özet.md')

    def test_source_trust_fails_closed_on_db_error(self):
        self.engine.store.close()  # it has made the database
        with patch('sqlite3.connect', side_effect=sqlite3.OperationalError('database is locked')), \
                self.assertRaisesRegex(ValueError, 'trust check failed.*database is locked'):
            self.stage('one', 'Leak?', 'unknown-source')

    def test_cursor_checks_late_private_alias_and_malformed_rows_after_public_match(self):
        path = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE records (payload TEXT)')
            rows = [dict(id='target', source='notes/özel.md'), dict(id='unrelated', source='notes/other.md'),
                    dict(id='hidden', source='NOTES/O\u0308ZEL.MD', visibility='private')]
            db.executemany('INSERT INTO records VALUES (?)', [(json.dumps(row),) for row in rows])
            db.commit()
            self.refused('notes/özel.md')
            self.assertEqual(self.stage('one', 'Visible', 'notes/other.md')['source'], 'notes/other.md')
            db.execute("INSERT INTO records VALUES ('{')")
            db.commit()
            self.refused('notes/other.md')
            self.assertEqual(len(self.ledger.read_bytes().splitlines()), 1)

    def test_unindexed_and_excluded_notes_require_live_visibility_and_one_index_walk(self):
        source = 'Arşiv/seed.md'
        self.note(source, '---\nvisibility: private\n---\n# Seed')
        self.refused(source, vault=self.vault)
        self.assertFalse(self.ledger.exists())
        self.note(source, '# Seed')
        for i in range(4):
            self.stage('one', 'Visible ' + str(i), source, vault=self.vault)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as opened:
            self.assertEqual(len(self.texts(vault=self.vault)), 4)
            self.assertEqual(opened.call_count, 1)
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['Arşiv']}), encoding='utf-8')
        self.refused(source, vault=self.vault)
        self.assertEqual(self.texts(vault=self.vault), [])

    def test_live_candidate_rejects_nested_checkout_and_invalid_header(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        marker = self.vault / 'notes/.git'
        marker.write_text('gitdir: ../other', encoding='utf-8')
        self.refused('notes/a.md', vault=self.vault)
        marker.unlink()
        self.note('notes/a.md', '---\nvisibility: private')
        self.refused('notes/a.md', vault=self.vault)
        self.assertFalse(self.ledger.exists())

    def test_resolution_reads_repeated_sources_once_and_skips_removed_directories(self):
        source, folder, moved = 'notes/a.md', self.vault / 'notes', self.vault / 'moved'
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.stage('here', 'Test', source)
        self.ledger.write_bytes(self.ledger.read_bytes() * 128)
        original = self.ledger.read_bytes()
        folder.rename(moved)
        self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=[source], vault=self.vault), 0)
        self.assertEqual(self.ledger.read_bytes(), original)
        try:
            folder.symlink_to(moved, target_is_directory=True)
        except (NotImplementedError, OSError):
            pass  # Some Windows accounts cannot create symlinks.
        else:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', strict=True, vault=self.vault), 0)
            self.assertEqual(self.ledger.read_bytes(), original)
            folder.unlink()
        moved.rename(folder)
        with patch('beyin_v3_triage._scan_front_values', wraps=_scan_front_values) as reads:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=[source], vault=self.vault), 128)
            reads.assert_called_once()


class InstalledSourceTest(LearningCase):
    installed = True

    def test_live_source_rechecks_paths_ids_and_private_aliases_before_cli_writes_and_reads(self):
        original = '---\nid: sample-id\n---\n# Örnek'
        path = self.note('notes/örnek.md', original)

        def stage(ref):
            return self.run_cli('learn', '--candidate', 'PRIVATE_SENTINEL', '--source', ref, '--session', 'check')

        def listed(*options):
            return self.cli('learn', '--list', *options)['candidates']

        self.cli('sync')
        self.assertEqual(stage('notes/örnek.md').returncode, 0)
        self.assertEqual(stage('sample-id').returncode, 0)
        self.cli('learn', '--candidate', 'Unsourced', '--session', 'check')
        before = self.ledger.read_bytes()
        for header in ('visibility: private', 'trusted: false', 'visibility: unknown'):
            self.note('notes/örnek.md', '---\nid: sample-id\n' + header + '\n---\n# Örnek')
            for ref in ('notes/örnek.md', 'sample-id', 'NOTES/ÖRNEK.MD', 'notes\\örnek.md'):
                with self.subTest(header=header, ref=ref):
                    blocked = stage(ref)
                    self.assertNotEqual(blocked.returncode, 0)
                    self.assertNotIn(b'PRIVATE_SENTINEL', blocked.stdout + blocked.stderr)
                    self.assertNotIn(ref.encode('utf-8'), blocked.stdout + blocked.stderr)
            self.assertEqual([row['candidate'] for row in listed('--session', 'check')], ['Unsourced'])
        self.assertEqual(self.ledger.read_bytes(), before)
        self.note('notes/örnek.md', original)
        self.assertEqual(len(listed()), 3)
        self.note('notes/örnek.md', original.replace('sample-id', 'replacement'))
        self.assertNotEqual(stage('sample-id').returncode, 0)
        self.assertNotIn('sample-id', [row['source'] for row in listed()])
        path.unlink()
        self.assertNotIn('PRIVATE_SENTINEL', str(listed()))
        self.assertNotEqual(stage('sample-id').returncode, 0)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_resolution_leaves_invisible_candidates_untouched_per_source(self):
        self.cli('sync')
        for session in ('automatic', 'explicit'):
            for source in ('notes/a.md', 'notes/b.md'):
                self.stage(session, 'Test', source, scope='one', vault=self.vault)
        hidden = self.ledger.read_bytes().splitlines(keepends=True)[::2]
        self.note('notes/a.md', '---\nvisibility: private\n---\n# A')
        self.assertEqual(len(self.cli('learn', '--list', '--session', 'explicit')['candidates']), 1)
        explicit = self.cli('learn', '--resolve', 'distilled', '--session', 'explicit', '--scope', 'one')
        self.assertEqual(explicit['resolved_count'], 1)
        automatic = self.cli('receipt', '--event-id', 'mixed', '--summary', 'Terminé', '--ref', 'notes/a.md',
                             '--ref', 'notes/b.md', '--session', 'automatic')
        self.assertEqual(automatic.get('candidates_resolved'), 1)
        self.assertEqual(self.ledger.read_bytes().splitlines(keepends=True)[::2], hidden)
        self.assertEqual(self.cli('learn', '--list', '--all')['candidates'], [])
        self.note('notes/a.md', 'a')
        self.cli('sync')
        self.assertEqual([r['session'] for r in self.cli('learn', '--list')['candidates']], ['automatic', 'explicit'])

    def test_opening_suppresses_counts_for_sourced_rows_and_hides_private_only(self):
        self.note('topic.md', '---\nid: topic-id\n---\n# Test')
        self.cli('sync')

        def start(session):
            hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
            response = run_here(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault,
                                self.env, dict(hook_event_name='SessionStart', session_id=session))
            self.assertEqual(response.returncode, 0, response.stderr)
            shown = json.loads(response.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
            self.assertNotIn('Open learning candidates:', shown)
            self.assertNotIn('SENTINEL', shown)
            return shown

        self.stage('previous', 'ID_SENTINEL', 'topic-id')
        self.assertIn('learn --list --all', start('id-only'))
        self.stage('previous', 'PATH_SENTINEL', 'topic.md')
        saved = self.ledger.read_bytes()
        self.note('topic.md', '---\nid: topic-id\nvisibility: private\n---\n# Test')
        self.assertNotIn('learn --list', start('hidden'))
        self.assertEqual(self.ledger.read_bytes(), saved)
        self.stage('earlier', 'No source')
        self.assertIn('learn --list --all', start('mixed'))


class ReceiptTest(LearningCase):
    def test_a_negative_or_empty_label_does_not_hide_an_inline_lesson(self):
        lesson = 'Günleri yerel saate göre grupla.'
        inline = 'Tarih hatası düzeltildi. Öğrenilen: ' + lesson
        for label in ('Öğrenilen: yok (rutin düzenleme)', 'Öğrenilen: yok', 'Öğrenilen: <tek cümle>'):
            other = 'Başlık güncellendi.\n' + label
            for summary in (inline + '\n' + other, other + '\n' + inline):
                with self.subTest(summary=summary):
                    self.assertEqual(learning.receipt_learning(summary), ('declared', (lesson,)))

    def test_an_example_does_not_turn_a_negative_receipt_into_review_work(self):
        summary = 'Öğrenilen: yok (rutin)\n\n    Done. Learned: example'
        saved = self.cli('receipt', '--event-id', 'example', '--summary', summary, '--ref', 'notes/a.md')
        self.assertNotIn('learning', saved)
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)

    def test_only_inline_labels_in_receipt_prose_can_override_a_negative(self):
        for example in ('    Done. Learned: example', '\tDone. Learned: example', '> Done. Learned: example',
                        '~~~\nDone. Learned: example\n~~~', 'Sample `Done. Learned: example`',
                        'Sample <!-- Done. Learned: example -->'):
            with self.subTest(example=example):
                summary = 'Öğrenilen: yok (rutin)\n\n' + example
                self.assertEqual(learning.receipt_learning(summary), ('none', ()))
                mixed = summary + '\n\nBitti. Öğrenilen: Önce `sync` çalıştır.'
                self.assertEqual(learning.receipt_learning(mixed), ('declared', ('Önce `sync` çalıştır.',)))

    def test_quoted_examples_include_list_items_and_lazy_continuation_lines(self):
        for quote in ('- > Bitti. Öğrenilen: örnek', '1. > Bitti. Öğrenilen: örnek',
                      '> <!-- açıklama --> Bitti. Öğrenilen: örnek',
                      '> Alıntı\nBitti. Öğrenilen: örnek', '- > Alıntı\n  Bitti. Öğrenilen: örnek'):
            summary = 'Öğrenilen: yok (rutin)\n\n' + quote
            with self.subTest(quote=quote):
                self.assertEqual(learning.receipt_learning(summary), ('none', ()))
                for boundary in ('\n\n', '\n- ', '\n## ', '\n---\n', '\n~~~\nörnek\n~~~\n'):
                    with self.subTest(boundary=boundary):
                        real = boundary + 'Bitti. Öğrenilen: Tarihi doğrula.'
                        self.assertEqual(learning.receipt_learning(summary + real), ('declared', ('Tarihi doğrula.',)))

    def test_a_standalone_lesson_still_takes_precedence_over_inline_labels(self):
        for summary in ('Öğrenilen: A.\nBitti. Öğrenilen: B.', 'Bitti. Öğrenilen: B.\nÖğrenilen: A.'):
            self.assertEqual(learning.receipt_learning(summary), ('declared', ('A.',)))

    def test_visible_inline_lessons_keep_their_own_text_in_order(self):
        summary = 'Learned: none\nDone. Learned: Keep `Done. Learned: example`. Learned: Check dates.'
        self.assertEqual(learning.receipt_learning(summary),
                         ('declared', ('Keep `Done. Learned: example`.', 'Check dates.')))

    def test_an_inline_non_lesson_keeps_the_standalone_label_classification(self):
        for label, kind in (('Öğrenilen: yok (rutin düzenleme)', 'none'),
                            ('Öğrenilen: <tek cümle>', 'empty_label')):
            with self.subTest(label=label):
                summary = 'Başlık güncellendi. Öğrenilen: yok\n' + label
                self.assertEqual(learning.receipt_learning(summary), (kind, ()))

    def test_a_receipt_closes_only_what_its_session_staged_from_its_sources(self):
        self.stage('here', 'Match', 'notes/a.md')
        self.stage('here', 'Match too', 'notes/a.md')
        for session, text, source in (('there', 'Other session', 'notes/a.md'), ('cli', 'Unscoped', 'notes/a.md'),
                                      ('here', 'Other source', 'notes/b.md')):
            self.stage(session, text, source)
        done = self.receipt('event', 'Saved A.\nÖğrenilen: Match', session='here')
        self.assertEqual((done['status'], done.get('candidates_resolved')), ('succeeded', 2))
        self.assertEqual(self.texts(session='here', status='distilled'), ['Match', 'Match too'])
        self.assertEqual(self.texts(), ['Other session', 'Unscoped', 'Other source'])
        # The same receipt again is a replay: a candidate staged in between stays open.
        self.stage('here', 'Later', 'notes/a.md')
        self.receipt('event', 'Saved A.\nÖğrenilen: Match', session='here')
        self.assertIn('Later', self.texts())

    def test_unmatched_rows_before_and_after_a_late_match_keep_their_bytes(self):
        self.stage('test', 'Other source', 'notes/b.md')
        first = self.ledger.read_bytes() + b'{broken\r\n[1, 2]\n'
        self.ledger.write_bytes(first)
        self.stage('test', 'Match', 'notes/a.md')
        self.ledger.write_bytes(self.ledger.read_bytes() + first)
        self.assertEqual(self.receipt('first', 'Synthetic', session='test').get('candidates_resolved'), 1)
        content = self.ledger.read_bytes()
        self.assertTrue(content.startswith(first) and content.endswith(first))
        before = self.ledger.stat()
        self.receipt('repeat', 'Synthetic', session='test')
        after = self.ledger.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertEqual(self.ledger.read_bytes(), content)

    def test_receipt_does_not_decide_between_scopes_for_the_same_source(self):
        for scope, source in (('global', 'notes/a.md'), ('one', 'NOTES/A.md'), ('two', 'notes\\a.md')):
            self.stage('here', 'Same lesson', source, scope=scope)
        before = self.ledger.read_bytes()
        with patch.object(learning.os, 'replace', wraps=os.replace) as replace:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=['notes/a.md']), 0)
            replace.assert_not_called()
        self.assertEqual(self.ledger.read_bytes(), before)
        self.stage('here', 'Other lesson', 'notes/b.md', scope='one')
        self.stage('there', 'Other session', 'notes/b.md', scope='two')
        done = self.receipt('ambiguous', 'Öğrenilen: yok (rutin)', 'notes/a.md', 'notes/b.md', session='here')
        self.assertEqual(done.get('candidates_resolved'), 1)
        self.assertTrue(self.ledger.read_bytes().startswith(before))
        self.assertEqual((len(self.texts('here')), len(self.texts('there'))), (3, 1))

    def test_the_session_variable_of_a_client_joins_a_candidate_and_its_receipt(self):
        for variable, harness, thread in (('CLAUDE_CODE_SESSION_ID', 'claude', '123e4567-e89b-12d3-a456-426614174000'),
                                          ('CODEX_THREAD_ID', 'codex', 'synthetic-codex-thread'),
                                          ('OPENCODE_SESSION_ID', 'opencode', 'ses_synthetic_learning')):
            with self.subTest(variable):
                shell = {variable: thread}
                source = self.note(f'notes/{harness}.md', '# Test').relative_to(self.vault).as_posix()
                staged = self.cli('learn', '--candidate', harness, '--source', source, **shell)
                self.assertEqual(staged['session'], session_key(thread))
                done = self.cli('receipt', *(() if harness == 'claude' else ('--harness', harness)), '--event-id',
                                harness, '--summary', 'Work.\nÖğrenilen: ' + harness, '--ref', source, **shell)
                self.assertEqual((done['status'], done.get('candidates_resolved')), ('succeeded', 1))
                saved = (self.vault / done['source']).read_text(encoding='utf-8')
                self.assertIn(session_key(thread), saved)
                self.assertNotIn(thread, saved)
                self.assertEqual(self.texts(session=session_key(thread), status='distilled'), [harness])
                self.assertFalse(learning.has_candidates(self.state, session=session_key(thread)))
                # A Claude identity in the same shell names the candidate's session.
                shell['CLAUDE_CODE_SESSION_ID'] = 'outer-claude'
                nested = self.cli('learn', '--candidate', 'Nested', **shell)
                self.assertEqual(nested['session'], session_key('outer-claude'))


class OpeningTest(LearningCase):
    def test_startup_budget_never_reports_a_partial_count(self):
        self.stage('one', 'First candidate')
        first_length = self.ledger.stat().st_size
        self.stage('two', 'Second candidate')
        self.assertIsNone(learning.open_candidates_summary(self.state, max_bytes=first_length))
        self.assertEqual(learning.open_candidates_summary(self.state, max_bytes=self.ledger.stat().st_size)[0], 2)

    def test_opening_ignores_malformed_sources_and_counts_legacy_rows_like_list(self):
        row = self.stage('old', 'Test')
        row.pop('source')
        rows = [dict(row, source=bad, created_at='2010-10-10T08:30:00Z') for bad in (None, [], {}, 0, False, 1)]
        rows.append(dict(row, created_at='2026-12-01T00:00:00Z'))
        self.ledger.write_text(''.join(json.dumps(item) + '\n' for item in rows), encoding='utf-8')
        self.assertEqual(learning.list_candidates(self.state, vault=self.vault), [rows[-1]])
        self.assertEqual(learning.open_candidates_summary(self.state, vault=self.vault), (1, '2026-12-01'))

    def test_opening_oldest_candidate_date_is_the_local_day(self):
        row = self.stage('old', 'Test')
        self.ledger.write_text(json.dumps(dict(row, created_at='2026-12-31T22:00:00+00:00')) + '\n', encoding='utf-8')
        with patch.object(projections, '_local_zone', return_value=timezone(timedelta(hours=3))):
            self.assertEqual(learning.open_candidates_summary(self.state), (1, '2027-01-01'))

    def test_opening_never_walks_the_index_for_candidate_sources(self):
        self.note('topic.md', '---\nid: topic-id\n---\n# Test')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.stage('s', 'ID', 'topic-id')
        self.stage('s', 'Path', 'topic.md')
        sql = []
        connect = sqlite3.connect

        class Traced(sqlite3.Connection):
            def execute(self, statement, *args):
                sql.append(statement)
                return super().execute(statement, *args)

        with patch.object(sqlite3, 'connect', lambda *a, **kw: connect(*a, factory=Traced, **kw)):
            self.assertEqual(learning.open_candidates_summary(self.state, vault=self.vault), (None, None))
        self.assertTrue(sql)
        self.assertFalse([q for q in sql if 'FROM records' in q and 'WHERE id' not in q])
        self.assertIsNone(learning.open_candidates_summary(self.state, vault=self.vault, max_bytes=1))
        self.note('topic.md', '# Oversized\n' + 'x' * (64 * 1024))
        self.assertIsNone(learning.open_candidates_summary(self.state, vault=self.vault))


class ErrorsCase(LearningCase):
    """An explicit list or resolution says that it failed (#587); a hook's best effort stays quiet."""

    LISTING, RESOLUTION = ('learning candidate %s failed' % name for name in ('listing', 'resolution'))

    def setUp(self):
        super().setUp()
        self.record = self.stage('one', 'Private candidate canary', 'notes/a.md')
        self.original = self.ledger.read_bytes()

    def listed(self, strict=True):
        return learning.list_candidates(self.state, strict=strict)

    def resolved(self, strict=True):
        return learning.resolve_candidates(self.state, 'one', strict=strict)

    def assert_strict_error(self, call, message):
        with self.assertRaises(OSError) as caught:
            call()
        self.assertEqual(str(caught.exception), message)  # without the path and the contents

    def assert_cli_error(self, message, *args):
        """The same error in every form of the installed command, and nothing private beside it."""
        for prefix in ((), ('--json',), ('--human',)):
            with self.subTest(prefix=prefix, args=args):
                done = self.run_cli(*prefix, *args)
                self.assertEqual((done.returncode, done.stdout), (1, b''))
                if prefix == ('--human',):
                    self.assertEqual(done.stderr.decode('utf-8').splitlines(), ['İşlem tamamlanamadı: ' + message])
                else:
                    self.assertEqual(json.loads(done.stderr), {'error': 'OSError', 'message': message})

    def full_disk(self):
        """The ledger can no longer be replaced."""
        real = os.replace

        def replace(source, target):
            if Path(target).name == learning.LEARNING_STATE_FILE:
                raise OSError(errno.ENOSPC, 'private synthetic error', str(target))
            return real(source, target)
        return patch.object(os, 'replace', replace)

    @contextlib.contextmanager
    def without_permission(self, path):
        mode = stat.S_IMODE(path.stat().st_mode)
        try:
            path.chmod(0)
            try:
                self.ledger.read_bytes()
            except PermissionError:
                yield
            else:
                self.skipTest('effective user bypasses file permissions')
        finally:
            path.chmod(mode)


class ErrorsTest(ErrorsCase):
    def test_a_failed_read_is_no_empty_or_partial_list(self):
        @contextlib.contextmanager
        def interrupted(*args, **kwargs):
            def lines():
                yield self.original.decode('utf-8')
                raise OSError('Private candidate canary and private path')
            yield lines()

        for name, failure in (('open', PermissionError(13, 'canary', str(self.ledger))), ('read', interrupted)):
            with self.subTest(name), patch('builtins.open', side_effect=failure):
                self.assertEqual(self.listed(strict=False), [])
                self.assertFalse(learning.has_candidates(self.state))
                self.assert_strict_error(self.listed, self.LISTING)
        self.assertEqual(self.ledger.read_bytes(), self.original)

    def test_the_probe_of_the_ledger_does_not_depend_on_what_is_file_suppresses(self):
        error = PermissionError(13, 'private stat canary', str(self.ledger))
        for call, message, nothing in ((self.listed, self.LISTING, []), (self.resolved, self.RESOLUTION, 0)):
            with self.subTest(message):
                with patch.object(Path, 'stat', side_effect=error):
                    self.assert_strict_error(call, message)
                # Preserve the default API on both pre-3.14 and 3.14 pathlib behavior.
                with patch.object(Path, 'is_file', side_effect=error), self.assertRaises(PermissionError) as caught:
                    call(strict=False)
                self.assertIs(caught.exception, error)
                with patch.object(Path, 'is_file', return_value=False):
                    self.assertEqual(call(strict=False), nothing)
                for error_type in (FileNotFoundError, NotADirectoryError):
                    with patch.object(Path, 'stat', side_effect=error_type('synthetic')):
                        self.assertEqual(call(), nothing)
        self.assertEqual(self.ledger.read_bytes(), self.original)

    def test_missing_and_nonregular_ledgers_stay_empty(self):
        self.ledger.unlink()
        self.assertEqual((self.listed(), self.resolved()), ([], 0))
        self.ledger.mkdir()
        for strict in (True, False):
            self.assertEqual((self.listed(strict), self.resolved(strict)), ([], 0))

    def test_a_linked_ledger_is_followed(self):
        target = self.state / 'synthetic-ledger.jsonl'
        self.ledger.rename(target)
        try:
            self.ledger.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlink creation is unavailable')
        self.assertEqual(self.listed(), [self.record])
        self.assertEqual(self.resolved(), 1)
        # The replacement takes the place of the link and leaves its original target intact.
        self.assertFalse(self.ledger.is_symlink())
        self.assertEqual(target.read_bytes(), self.original)
        self.ledger.unlink()
        target.unlink()
        self.ledger.symlink_to(target)
        self.assertEqual((self.listed(), self.resolved()), ([], 0))

    def test_receipt_keeps_best_effort_and_replay_contract(self):
        with self.full_disk():
            result = self.receipt('event', 'Saved synthetic note', session='one')
        self.assertEqual(result['status'], 'succeeded')
        self.assertNotIn('candidates_resolved', result)
        source = self.vault / result['source']
        before = source.read_bytes()
        with self.engine.store._connect() as db:
            self.assertIsNotNone(db.execute('SELECT payload FROM receipts WHERE id=?', ('event',)).fetchone())
        replay = self.receipt('event', 'Saved synthetic note', session='one')
        self.assertEqual((replay['status'], replay['source']), ('succeeded', result['source']))
        self.assertNotIn('candidates_resolved', replay)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.ledger.read_bytes(), self.original)

    def test_the_embedded_command_returns_its_error_without_printing(self):
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, 'path', sys.path[:]))
        main = runpy.run_path(str(CLI))['main']
        # macOS temporary paths can use /var while the CLI resolves /private/var.
        alias = self.root / 'state-alias'
        with contextlib.suppress(OSError, NotImplementedError):
            alias.symlink_to(self.state, target_is_directory=True)
        original_open = open
        for state in filter(Path.exists, (self.state, alias)):
            blocked = []

            def unreadable(path, *args, **kwargs):
                if Path(path).resolve() == self.ledger.resolve():
                    blocked.append(path)
                    raise PermissionError(13, 'Private candidate canary', str(self.ledger))
                return original_open(path, *args, **kwargs)
            with self.subTest(state=state.name), contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr, \
                    patch('builtins.open', side_effect=unreadable):
                result, code = main(['--vault', str(self.vault), '--state', str(state), 'learn', '--list'],
                                    return_result=True)
            self.assertEqual((len(blocked), code), (1, 1))
            self.assertEqual(result, {'error': 'OSError', 'message': self.LISTING})
            self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))
        self.assertEqual(self.ledger.read_bytes(), self.original)

    @unittest.skipIf(os.name == 'nt', 'POSIX directory permissions required')
    def test_strict_probe_sanitizes_real_unsearchable_state(self):
        with self.without_permission(self.state):
            self.assert_strict_error(self.resolved, self.RESOLUTION)
        self.assertEqual(self.ledger.read_bytes(), self.original)


class InstalledErrorsTest(ErrorsCase):
    installed = True

    def test_a_ledger_that_is_not_utf8_is_reported_and_left_alone(self):
        corrupt = self.original + b'\xff\xfe\n'
        self.ledger.write_bytes(corrupt)
        self.assertEqual((self.listed(strict=False), self.resolved(strict=False)), ([], 0))
        self.assertFalse(learning.has_candidates(self.state))
        self.assert_strict_error(self.listed, self.LISTING)
        self.assert_strict_error(self.resolved, self.RESOLUTION)
        self.assert_strict_error(lambda: learning.open_candidates_summary(self.state), self.LISTING)
        receipt = self.receipt('utf8-event', 'Saved synthetic note', session='one')
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertNotIn('candidates_resolved', receipt)
        self.assert_cli_error(self.LISTING, 'learn', '--list')
        self.assert_cli_error(self.RESOLUTION, 'learn', '--resolve', 'distilled', '--session', 'one')
        self.assertEqual(self.ledger.read_bytes(), corrupt)

    def test_a_full_disk_is_reported_and_a_later_try_succeeds(self):
        resolve = 'learn', '--resolve', 'distilled', '--session'
        with self.full_disk():
            self.assertEqual(self.resolved(strict=False), 0)
            self.assert_strict_error(self.resolved, self.RESOLUTION)
            self.assert_cli_error(self.RESOLUTION, *resolve, 'one')
        for target in ('_ledger_lock', 'os.fsync', 'os.replace'):
            with self.subTest(target=target), \
                    patch('beyin_v3_learning.' + target, side_effect=OSError('private path and synthetic contents')):
                self.assert_strict_error(self.resolved, self.RESOLUTION)
        self.assertEqual(self.ledger.read_bytes(), self.original)
        for session, count in (('other-session', 0), ('one', 1), ('one', 0)):
            self.assertEqual(self.cli(*resolve, session)['resolved_count'], count)

    @unittest.skipIf(os.name == 'nt', 'POSIX file permissions required')
    def test_installed_cli_reports_unreadable_ledger_without_private_data(self):
        before = self.ledger.stat()
        with self.without_permission(self.ledger):
            self.assertEqual(self.listed(strict=False), [])
            self.assertFalse(learning.has_candidates(self.state))
            self.assert_cli_error(self.LISTING, 'learn', '--list')
        after = self.ledger.stat()
        self.assertEqual((after.st_ino, after.st_size, after.st_mtime_ns),
                         (before.st_ino, before.st_size, before.st_mtime_ns))
        self.assertEqual(self.ledger.read_bytes(), self.original)
        self.assertEqual(self.cli('learn', '--list'), {'candidates': [self.record]})


class CommandTest(LearningCase):  # #151. Only files shipped in a release are available.
    installed = True

    def test_real_process_stages_lists_and_refuses_conflicting_actions(self):
        staged = self.cli('learn', '--candidate', 'Kurulu kasada aday', '--source', 'notes/a.md', '--scope', 'infra',
                          start=run_python)
        self.assertEqual((staged['candidate'], staged['scope'], staged['session']),
                         ('Kurulu kasada aday', 'infra', 'cli'))
        self.assertEqual(self.cli('learn', '--list', start=run_python), {'candidates': [staged]})
        ledger = self.ledger.read_bytes()
        for arguments in (['--list', '--resolve', 'discarded'], ['--candidate', 'Yeni ders', '--resolve', 'distilled'],
                          ['--candidate', 'Yeni ders', '--list']):
            with self.subTest(arguments=arguments):
                refused = self.run_cli('learn', *arguments)
                self.assertEqual(refused.returncode, 2, refused.stdout)
                self.assertIn(b'--resolve', refused.stderr)
                self.assertEqual(self.ledger.read_bytes(), ledger)

    def test_scoped_list_shows_exactly_the_candidates_the_resolver_selects(self):
        def listed(*args):
            return {item['id'] for item in self.cli('learn', '--list', *args)['candidates']}

        def lines_by_id():
            return {json.loads(line)['id']: line for line in self.ledger.read_bytes().splitlines(keepends=True)}

        session = 'synthetic-session-to-normalize-past-24-characters'
        own = self.cli('learn', '--candidate', 'Target session candidate', '--session', session)['id']
        other = self.cli('learn', '--candidate', 'Another session candidate', '--session', 'synthetic-other')['id']
        unscoped = self.cli('learn', '--candidate', 'Unscoped CLI candidate')['id']
        before = lines_by_id()
        self.assertEqual(listed(), {own, other, unscoped})
        self.assertEqual(listed('--session', session, '--all'), {own, other, unscoped})
        self.assertEqual(listed('--session', 'cli'), {unscoped})
        self.assertEqual(listed('--session', session), {own})
        self.assertEqual(lines_by_id(), before, 'listing must not rewrite the ledger')
        resolved = self.cli('learn', '--resolve', 'distilled', '--session', session)
        self.assertEqual((resolved['status'], resolved['resolved_count']), ('succeeded', 1))
        after = lines_by_id()
        self.assertEqual(json.loads(after[own])['status'], 'distilled')
        self.assertEqual((after[other], after[unscoped]), (before[other], before[unscoped]))
        self.assertEqual(listed('--session', session), set())
        self.assertEqual(listed(), {other, unscoped})
        self.assertEqual(self.cli('learn', '--resolve', 'discarded', '--session', 'cli')['resolved_count'], 1)
        self.assertEqual(listed(), {other})

    def test_explicit_scope_resolves_only_that_scope(self):
        for session in ('here', 'other'):
            for scope in ('one', 'two', 'global'):
                self.stage(session, 'Candidate', scope=scope)

        def scopes(*session):
            return sorted(item['scope'] for item in learning.list_candidates(self.state, *session))

        def discard(*options):
            return self.cli('learn', '--resolve', 'discarded', *options)['resolved_count']

        for scope in ('one', 'two'):
            visible = learning.list_candidates(self.state, scope=scope)
            self.assertCountEqual([item['scope'] for item in visible], [scope, 'global'] * 2)
        blank = self.run_cli('learn', '--resolve', 'discarded', '--scope', ' ', '--all')
        self.assertNotEqual(blank.returncode, 0)
        self.assertEqual(len(scopes()), 6)
        self.assertEqual(discard('--scope', 'one', '--session', 'here'), 1)
        self.assertEqual(scopes('here'), ['global', 'two'])
        self.assertEqual(discard('--scope', 'two', '--all'), 2)
        self.assertEqual(scopes(), ['global', 'global', 'one'])
        self.assertEqual(discard('--all'), 3)
        self.assertEqual(len(self.texts(status='discarded')), 6)

    def test_resolve_with_source_leaves_other_sources_open(self):
        for text, source in (('Match', 'notes/a.md'), ('Other source', 'notes/b.md'), ('No source', '')):
            self.stage('one', text, source)
        before = self.ledger.read_bytes()
        discard = 'learn', '--resolve', 'discarded', '--session', 'one', '--source'
        for source in ('', ' '):
            with self.subTest(source=source):
                refused = self.run_cli(*discard, source)
                self.assertEqual(refused.returncode, 1, refused.stdout)
                self.assertIn(b'learning source cannot be empty', refused.stderr)
        self.assertEqual(self.cli(*discard, 'notes/missing.md')['resolved_count'], 0)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.cli(*discard, 'notes\\a.md')['resolved_count'], 1)
        left = self.cli('learn', '--list', '--session', 'one')['candidates']
        self.assertEqual([row['candidate'] for row in left], ['Other source', 'No source'])


if __name__ == '__main__':
    unittest.main()
