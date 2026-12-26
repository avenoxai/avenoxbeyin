"""Receipt field flags and JSON modes through the installed public entry point."""
from contextlib import closing
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, snapshot

TOKEN = 'github_pat_' + 'A1b2C3d4E5' * 4


def session_key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


class ReceiptCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-receipt-cli-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Beyin Ölçüm'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        (self.vault / 'notes').mkdir()
        for name in ('ilk.md', 'ikinci.md'):
            (self.vault / 'notes' / name).write_text('# Kaynak\n', encoding='utf-8')

    def beyin(self, *args, payload=None, env=None, cwd=None, run=run_here):
        """run=run_python starts a real process; the default runs the same script in this one."""
        return run(self.vault / 'beyin.py', args, cwd or self.vault, env or self.env, payload)

    def cli(self, *args, **options):
        return self.beyin('receipt', *args, **options)

    def submit(self, *args, **options):
        result = self.cli(*args, **options)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
        return json.loads(result.stdout.decode('utf-8'))

    def saved(self, event_id):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row[0])

    def test_embedded_receipt_preserves_caller_output_encoding(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'
        spec = importlib.util.spec_from_file_location('embedded_receipt_cli', script)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        for encoding in ('ascii', 'cp1252'):
            with self.subTest(encoding=encoding):
                with closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stdout, \
                     closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stderr:
                    before = (stdout.encoding, stdout.errors, stderr.encoding, stderr.errors)
                    with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                         patch.object(sys, 'stdin', io.StringIO()):
                        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                            'receipt', '--event-id', 'embedded-' + encoding,
                            '--summary', 'Ölçüm kaydedildi. Öğrenilen: yok', '--ref', 'notes/ilk.md'],
                            return_result=True)
                    self.assertEqual((code, result['status']), (0, 'succeeded'))
                    self.assertEqual((stdout.encoding, stdout.errors, stderr.encoding, stderr.errors), before)
                    self.assertEqual((stdout.buffer.getvalue(), stderr.buffer.getvalue()), (b'', b''))

    def test_flags_file_and_stdin_give_the_same_receipt(self):
        payload = {'event_id': 'same-payload', 'summary': 'Doğrulandı.\nÖğrenilen: yok',
                   'refs': ['notes/ikinci.md', 'notes/ilk.md'], 'session': 'claude-session'}
        flags = self.submit('--harness', 'claude', '--session', payload['session'],
                            '--event-id', payload['event_id'], '--summary', payload['summary'],
                            '--ref', payload['refs'][0], '--ref', payload['refs'][1], run=run_python)
        saved = self.saved(payload['event_id'])
        self.assertEqual({key: value for key, value in saved.items() if key != 'created_at'},
                         dict(payload, harness='claude'))
        source = self.vault / flags['source']
        original = source.read_bytes()
        receipt_json = self.root / 'receipt.json'
        receipt_json.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.submit('--harness', 'claude', '--file', receipt_json), flags)
        self.assertEqual(self.submit('--harness', 'claude', payload=payload, run=run_python), flags)
        self.assertEqual(self.saved(payload['event_id']), saved)
        self.assertEqual(source.read_bytes(), original)

    def test_long_raw_session_uses_the_checkpoint_key_in_flags_and_json(self):
        raw = 'local-' + 'ab' * 32
        payload = {'event_id': 'long-session', 'summary': 'Synthetic result',
                   'refs': ['notes/ilk.md'], 'session': raw}

        def submit(**changes):
            return self.submit('--harness', 'hermes', '--file', '-', payload=dict(payload, **changes))

        result = self.submit('--harness', 'hermes', '--session', raw,
                             '--event-id', payload['event_id'], '--summary', payload['summary'],
                             '--ref', payload['refs'][0])
        self.assertEqual(self.saved(payload['event_id'])['session'], session_key(raw))
        self.assertEqual(submit(), result)
        self.assertEqual(submit(session=session_key(raw)), result)

        accepted = 'a_b-' * 16
        submit(event_id='session-at-limit', session=accepted)
        self.assertEqual(self.saved('session-at-limit')['session'], accepted)
        # One character past the stored limit is the first raw ID that takes the key.
        submit(event_id='session-over-limit', session=accepted + 'z')
        self.assertEqual(self.saved('session-over-limit')['session'], session_key(accepted + 'z'))

    def test_raw_channel_session_joins_its_checkpoint_and_learning_candidate(self):
        raw = 'telegram:42'
        checkpoint = self.root / 'checkpoint.json'
        checkpoint.write_text(json.dumps({'receipt': {'event_id': 'from-checkpoint', 'summary': 'Synthetic result',
                                                      'refs': ['notes/ilk.md']}}), encoding='utf-8')
        done = self.beyin('checkpoint', '--file', checkpoint, '--harness', 'hermes', '--session', raw)
        self.assertEqual(json.loads(done.stdout)['steps']['receipt'], 'succeeded', done.stdout)
        staged = self.beyin('learn', '--candidate', 'Synthetic lesson', '--source', 'notes/ikinci.md', '--session', raw)
        self.assertEqual(staged.returncode, 0, staged.stderr.decode('utf-8'))
        result = self.submit('--harness', 'hermes', '--session', raw, '--event-id', 'bare',
                             '--summary', 'Synthetic result', '--ref', 'notes/ikinci.md')
        self.assertEqual(self.saved('bare')['session'], session_key(raw))
        self.assertEqual(self.saved('from-checkpoint')['session'], session_key(raw))
        self.assertEqual(result.get('candidates_resolved'), 1)

        for blank in ('', '  ', 5):
            with self.subTest(session=blank):
                refused = self.cli('--harness', 'hermes', '--file', '-', payload={
                    'event_id': 'blank', 'summary': 'Synthetic result', 'refs': ['notes/ilk.md'], 'session': blank})
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('invalid receipt session', (refused.stdout + refused.stderr).decode('utf-8'))

    def test_summary_text_is_saved_as_written(self):
        turkish = 'İş tamamlandı; çığ ve şüphe kontrol edildi.\nDoğrulama: geçti.\nÖğrenilen: yok'
        literal = r'Doğrulandı.\nÖğrenilen: yok'
        mixed = 'İlk satır.\r\nİkinci satır.\nÖğrenilen: yok'
        for event, text, saved in (('turkish', turkish, turkish), ('literal-backslash-n', literal, literal)):
            with self.subTest(event):
                result = self.submit('--event-id', event, '--summary', text, '--ref', 'notes/ilk.md')
                self.assertEqual(self.saved(event)['summary'], saved)
                self.assertIn((saved + '\n').encode('utf-8'), (self.vault / result['source']).read_bytes())
        # Windows PowerShell 5.1 `Set-Content -Encoding UTF8` and `Out-File` write a BOM.
        for event, raw, saved in (('line-endings', mixed.encode('utf-8'), mixed.replace('\r\n', '\n')),
                                  ('bom', b'\xef\xbb\xbf' + turkish.encode('utf-8'), turkish)):
            with self.subTest(event):
                summary_file = self.root / 'özet.txt'
                summary_file.write_bytes(raw)
                self.submit('--event-id', event, '--summary-file', summary_file, '--ref', 'notes/ilk.md')
                self.assertEqual(self.saved(event)['summary'], saved)
        self.submit('--file', '-', payload={'event_id': 'line-endings', 'summary': mixed, 'refs': ['notes/ilk.md']})

    def test_an_input_file_that_is_not_utf8_is_named(self):
        ansi = self.root / 'ansi.txt'
        ansi.write_bytes('Toplantı özeti şöyle'.encode('cp1254'))
        before = snapshot(self.vault)
        flags = ['--event-id', 'ansi', '--summary-file', ansi, '--ref', 'notes/ilk.md']
        for command, option in ((['receipt', *flags], '--summary-file'),
                                (['chat-trace', 'write', '--harness', 'claude', '--session', 'a' * 24,
                                  '--file', ansi], '--file')):
            # Outside the vault the secret check reads the file first.
            for cwd in (self.vault, self.root):
                with self.subTest(command=command[0], outside=cwd == self.root):
                    result = self.beyin(*command, cwd=cwd)
                    self.assertEqual(result.returncode, 1)
                    error = json.loads(result.stdout.decode('utf-8') or result.stderr.decode('utf-8'))
                    self.assertEqual(error['error'], 'Utf8InputError', error)
                    self.assertIn(f'{option} {ansi} is not valid UTF-8', error['message'])
        self.assertEqual(snapshot(self.vault), before)

    def test_harness_and_session_come_from_flag_then_payload_then_environment(self):
        stdin, codex = ('--file', '-'), ('--harness', 'codex')
        file = ('--file', self.root / 'receipt.json')
        antigravity = {'harness': 'antigravity', 'session': 'ag-session-1'}
        in_claude = session_key('synthetic-claude')
        cases = (  # name, inside a Claude shell, arguments, payload fields (None: flags), harness, session
            ('flags', False, (), None, 'codex', None),
            # A bare receipt in a Claude-only shell is that session's receipt (#212, #368).
            ('flags-in-claude', True, (), None, 'claude', in_claude),
            ('flags-codex-in-claude', True, codex, None, 'codex', None),
            ('json', False, stdin, {}, 'codex', None),
            ('json-in-claude', True, stdin, {}, 'claude', in_claude),
            ('json-flag-codex-in-claude', True, (*codex, *stdin), {}, 'codex', None),
            ('json-codex-in-claude', True, stdin, {'harness': 'codex'}, 'codex', None),
            ('json-claude-in-claude', True, stdin, {'harness': 'claude'}, 'claude', in_claude),
            ('json-session-in-claude', True, stdin, {'session': 'manual'}, 'codex', 'manual'),
            ('json-antigravity-bare', False, (), antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-dash', False, stdin, antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-file', False, file, antigravity, 'antigravity', 'ag-session-1'),
            ('json-flag-wins', False, ('--harness', 'claude', *stdin), {'harness': 'antigravity'}, 'claude', None),
        )
        for name, claude, args, fields, harness, session in cases:
            with self.subTest(name):
                env = dict(self.env, CLAUDE_CODE_SESSION_ID='synthetic-claude') if claude else self.env
                wanted = {'event_id': name, 'summary': 'Doğrulandı.\nÖğrenilen: yok', 'refs': ['notes/ilk.md']}
                if fields is None:
                    result = self.submit(*args, '--event-id', name, '--summary', wanted['summary'],
                                         '--ref', 'notes/ilk.md', env=env)
                else:
                    payload = dict(wanted, **fields)
                    file[1].write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                    result = self.submit(*args, env=env, payload=None if args is file else payload)
                wanted['harness'] = harness
                if session:
                    wanted['session'] = session
                saved = self.saved(name)
                saved.pop('created_at')
                self.assertEqual(saved, wanted)
                self.assertIn(f'"harness": "{harness}"', (self.vault / result['source']).read_text(encoding='utf-8'))

    def test_json_payload_without_a_required_field_or_object_says_so(self):
        good = {'event_id': 'alan', 'summary': 'Öğrenilen: yok', 'refs': ['notes/ilk.md']}
        cases = [({k: v for k, v in good.items() if k != name}, 'event id and summary required')
                 for name in ('event_id', 'summary')]
        cases += [(value, 'receipt payload must be a JSON object') for value in (['alan'], 'alan', 5)]
        for harness, run in (((), run_here), (('--harness', 'codex'), run_here), ((), run_python)):
            for payload, message in cases if run is run_here else cases[:1]:
                with self.subTest(payload=payload, harness=harness, run=run.__name__):
                    before = snapshot(self.vault)
                    result = self.cli(*harness, '--file', '-', payload=payload, run=run)
                    self.assertEqual(result.returncode, 1, result.stdout.decode('utf-8'))
                    self.assertEqual(json.loads(result.stderr.decode('utf-8')),
                                     {'error': 'ValueError', 'message': message})
                    self.assertEqual(snapshot(self.vault), before)
        self.submit('--file', '-', payload=good)

    def test_wrong_flags_exit_two_and_write_nothing(self):
        event, summary, ref = ('--event-id', 'wrong'), ('--summary', 'Summary'), ('--ref', 'notes/ilk.md')
        summary_file, session = ('--summary-file', 'unused.txt'), ('--session', 'session')
        cases = [
            ((*summary, *ref), '--event-id is required in flag mode'),
            ((*event, *ref), '--summary or --summary-file is required in flag mode'),
            ((*event, *summary, *summary_file, *ref), 'use exactly one of --summary and --summary-file'),
            ((*event, *summary), '--ref is required in flag mode (at least one)'),
        ]
        for flag in (event, summary, summary_file, ref, session):
            cases.append((flag[:1], 'expected one argument'))
            for filename in ('-', 'receipt.json'):
                cases.append((('--file', filename, *flag), '--file cannot be combined with receipt flags'))
        before = snapshot(self.vault), snapshot(self.state)
        for number, (args, message) in enumerate(cases):
            with self.subTest(args=args):
                result = self.cli(*args, run=run_here if number else run_python)
                self.assertEqual(result.returncode, 2, result.stderr.decode('utf-8'))
                self.assertIn(message, result.stderr.decode('utf-8'))
                self.assertEqual(result.stdout, b'')
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)
        shown = self.cli('--help')
        self.assertEqual(shown.returncode, 0, shown.stderr.decode('utf-8'))
        self.assertIn('--link', shown.stdout.decode('utf-8'))

    def test_links_name_external_results_beside_vault_refs(self):
        pull = 'https://github.com/avenoxai/avenoxbeyin/pull/320#issuecomment-1'
        flags = self.submit('--harness', 'claude', '--event-id', 'linked', '--summary', 'PR açıldı.',
                            '--ref', 'notes/ilk.md', '--link', pull, '--link', 'http://örnek.test/a:b', '--link', pull)
        saved = self.saved('linked')
        self.assertEqual(saved['links'], [pull, 'http://örnek.test/a:b'])  # kept in order, once each
        self.assertEqual(saved['refs'], ['notes/ilk.md'])
        self.assertIn(pull, (self.vault / flags['source']).read_text(encoding='utf-8'))
        # JSON mode gives the same receipt; a different link set for the same event id is a collision.
        payload = {'event_id': 'linked', 'summary': 'PR açıldı.', 'refs': ['notes/ilk.md'],
                   'links': [pull, 'http://örnek.test/a:b']}
        self.assertEqual(self.submit('--harness', 'claude', '--file', '-', payload=payload), flags)
        changed = self.cli('--harness', 'claude', '--file', '-', payload=dict(payload, links=[pull]))
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('collision', changed.stderr.decode('utf-8') + changed.stdout.decode('utf-8'))
        # Recap shows the links; a fresh state rebuilds them from the receipt source.
        recap = self.beyin('recap', run=run_python)
        self.assertEqual(recap.returncode, 0, recap.stderr.decode('utf-8'))
        item = next(item for item in json.loads(recap.stdout)['items'] if item['source'] == flags['source'])
        self.assertEqual(item['links'], saved['links'])
        (self.state / 'memory.sqlite3').unlink()
        rebuilt = self.beyin('sync')
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr.decode('utf-8'))
        self.assertEqual(self.saved('linked')['links'], saved['links'])

        plain = self.submit('--event-id', 'no-links', '--summary', 'Öğrenilen: yok', '--ref', 'notes/ilk.md')
        self.assertNotIn('links', self.saved('no-links'))
        self.assertNotIn('"links"', (self.vault / plain['source']).read_text(encoding='utf-8'))

    def test_unsafe_links_are_refused_and_nothing_is_written(self):
        cases = [[link] for link in (
            'notes/ilk.md', 'ftp://example.com/a', 'javascript:alert(1)', 'https://user:pw@example.com/',
            'https://example.com/a b', 'https://example.com/\x07', 'https:///no-host',
            'https://example.com/?token=' + TOKEN, 'https://example.com/' + 'a' * 2048)]
        cases.append(['https://example.com/' + str(n) for n in range(21)])
        before = snapshot(self.vault)
        for links in cases:
            with self.subTest(link=links[0][:40], count=len(links)):
                flags = [part for link in links for part in ('--link', link)]
                result = self.cli('--event-id', 'unsafe', '--summary', 'Özet', '--ref', 'notes/ilk.md', *flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(snapshot(self.vault), before)  # no receipt source; state may hold a first sync

    def test_synced_links_have_the_same_secret_and_count_gate(self):
        cases = [
            ['https://example.com/?token=' + TOKEN],
            ['https://example.com/?token=' + TOKEN.replace('_', '%5F')],
            ['https://example.com/' + str(n) for n in range(21)],
        ]
        receipts = self.vault / 'receipts'
        receipts.mkdir(exist_ok=True)
        for index, links in enumerate(cases):
            ident = 'remote-unsafe-' + str(index)
            path = receipts / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
            data = {'kind': 'receipt', 'event_id': ident, 'harness': 'codex', 'refs': ['notes/ilk.md'],
                    'links': links, 'visibility': 'internal', 'created_at': '2026-10-12T12:00:00+00:00'}
            path.write_text('---\n' + json.dumps(data) + '\n---\nRemote outcome\n', encoding='utf-8')
        before = snapshot(receipts)
        result = self.beyin('sync')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'degraded')
        self.assertEqual(snapshot(receipts), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 0)
        recap = self.beyin('recap')
        self.assertNotIn(TOKEN.encode(), recap.stdout)
        self.assertEqual(json.loads(recap.stdout)['items'], [])

    def test_an_invalid_json_harness_writes_neither_vault_nor_state(self):
        unused = self.root / 'unused-state'
        before = snapshot(self.vault)
        for bad in ('', None, 123, ['claude'], 'unknown-client', 'manual'):
            payload = {'event_id': 'bad-harness', 'harness': bad, 'summary': 'Özet', 'refs': ['notes/ilk.md']}
            for options in ((), ('--state', unused)):
                with self.subTest(harness=bad, options=options):
                    result = self.beyin(*options, 'receipt', '--file', '-', payload=payload)
                    self.assertEqual(result.returncode, 1, result.stderr.decode('utf-8'))
                    self.assertEqual(json.loads(result.stderr),
                                     {'error': 'ValueError', 'message': 'invalid receipt harness'})
                    self.assertFalse(unused.exists())
                    self.assertEqual(snapshot(self.vault), before)

    def test_explicit_harness_reports_state_failure_before_reading_json(self):
        state = self.root / 'blocked-state'
        state.write_bytes(b'not a directory')
        result = self.beyin('--state', state, 'receipt', '--harness', 'claude', '--file', self.root / 'missing.json')
        self.assertEqual(result.returncode, 1, result.stderr.decode('utf-8'))
        self.assertEqual(json.loads(result.stderr)['error'], 'FileExistsError')


if __name__ == '__main__':
    unittest.main()
