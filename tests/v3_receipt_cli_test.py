"""Receipt field flags and JSON modes through the installed public entry point."""
from contextlib import closing
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import install, isolated_env, run_python, snapshot


class ReceiptCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-receipt-cli-')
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

    def cli(self, *args, payload=None):
        return run_python(self.vault / 'beyin.py', ['receipt', *args], self.vault, self.env, payload)

    def saved(self, event_id):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row[0])

    def submit(self, *args, payload=None):
        result = self.cli(*args, payload=payload)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
        return json.loads(result.stdout.decode('utf-8'))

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

    def assert_parse_error(self, args, message):
        before = snapshot(self.vault), snapshot(self.state)
        result = self.cli(*args)
        self.assertEqual(result.returncode, 2, result.stderr.decode('utf-8'))
        self.assertIn(message, result.stderr.decode('utf-8'))
        self.assertEqual(result.stdout, b'')
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_flags_match_json_file_payload_and_repeated_refs(self):
        payload = {'event_id': 'same-payload', 'summary': 'Doğrulandı.\nÖğrenilen: yok',
                   'refs': ['notes/ikinci.md', 'notes/ilk.md'], 'session': 'claude-session'}
        flags = self.submit('--harness', 'claude', '--session', payload['session'],
                            '--event-id', payload['event_id'], '--summary', payload['summary'],
                            '--ref', payload['refs'][0], '--ref', payload['refs'][1])
        saved = self.saved(payload['event_id'])
        self.assertEqual({key: value for key, value in saved.items() if key != 'created_at'},
                         dict(payload, harness='claude'))
        source = self.vault / flags['source']
        original = source.read_bytes()
        receipt_json = self.root / 'receipt.json'
        receipt_json.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        json_mode = self.submit('--harness', 'claude', '--file', receipt_json)
        self.assertEqual(flags, json_mode)
        self.assertEqual(self.saved(payload['event_id']), saved)
        self.assertEqual(source.read_bytes(), original)

    def test_long_raw_session_uses_the_checkpoint_key_in_flags_and_json(self):
        raw = 'local-' + 'ab' * 32
        key = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]
        payload = {'event_id': 'long-session', 'summary': 'Synthetic result',
                   'refs': ['notes/ilk.md'], 'session': raw}
        result = self.submit('--harness', 'hermes', '--session', raw,
                             '--event-id', payload['event_id'], '--summary', payload['summary'],
                             '--ref', payload['refs'][0])
        self.assertEqual(self.saved(payload['event_id'])['session'], key)
        self.assertEqual(self.submit('--harness', 'hermes', '--file', '-', payload=payload), result)
        self.assertEqual(self.submit('--harness', 'hermes', '--file', '-', payload=dict(payload, session=key)),
                         result)

        accepted = 'a_b-' * 16
        self.submit('--harness', 'hermes', '--file', '-',
                    payload=dict(payload, event_id='session-at-limit', session=accepted))
        self.assertEqual(self.saved('session-at-limit')['session'], accepted)

        # One character past the stored limit is the first raw ID that takes the key.
        over = accepted + 'z'
        self.submit('--harness', 'hermes', '--file', '-',
                    payload=dict(payload, event_id='session-over-limit', session=over))
        self.assertEqual(self.saved('session-over-limit')['session'],
                         hashlib.sha256(over.encode('utf-8')).hexdigest()[:24])

    def test_raw_channel_session_joins_its_checkpoint_and_learning_candidate(self):
        # `checkpoint` accepted this ID; the bare receipt lost the record with 'invalid receipt session' (#1415).
        raw = 'telegram:42'
        key = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]
        checkpoint = self.root / 'checkpoint.json'
        checkpoint.write_text(json.dumps({'receipt': {'event_id': 'from-checkpoint', 'summary': 'Synthetic result',
                                                      'refs': ['notes/ilk.md']}}), encoding='utf-8')
        done = run_python(self.vault / 'beyin.py', ['checkpoint', '--file', checkpoint, '--harness', 'hermes',
                                                    '--session', raw], self.vault, self.env)
        self.assertEqual(json.loads(done.stdout)['steps']['receipt'], 'succeeded', done.stdout)
        staged = run_python(self.vault / 'beyin.py', ['learn', '--candidate', 'Synthetic lesson', '--source',
                                                      'notes/ikinci.md', '--session', raw], self.vault, self.env)
        self.assertEqual(staged.returncode, 0, staged.stderr.decode('utf-8'))
        result = self.submit('--harness', 'hermes', '--session', raw, '--event-id', 'bare',
                             '--summary', 'Synthetic result', '--ref', 'notes/ikinci.md')
        self.assertEqual(self.saved('bare')['session'], key)
        self.assertEqual(self.saved('from-checkpoint')['session'], key)
        self.assertEqual(result.get('candidates_resolved'), 1)

        for blank in ('', '  ', 5):
            with self.subTest(session=blank):
                refused = self.cli('--harness', 'hermes', '--file', '-', payload={
                    'event_id': 'blank', 'summary': 'Synthetic result', 'refs': ['notes/ilk.md'], 'session': blank})
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('invalid receipt session', (refused.stdout + refused.stderr).decode('utf-8'))

    def test_multiline_turkish_summary_is_preserved(self):
        summary = 'İş tamamlandı; çığ ve şüphe kontrol edildi.\nDoğrulama: geçti.\nÖğrenilen: yok'
        result = self.submit('--event-id', 'turkish', '--summary', summary, '--ref', 'notes/ilk.md')
        self.assertEqual(self.saved('turkish')['summary'], summary)
        self.assertIn((summary + '\n').encode('utf-8'), (self.vault / result['source']).read_bytes())

    def test_literal_backslash_n_is_not_expanded(self):
        summary = r'Doğrulandı.\nÖğrenilen: yok'
        self.submit('--event-id', 'literal', '--summary', summary, '--ref', 'notes/ilk.md')
        self.assertEqual(self.saved('literal')['summary'], summary)

    def test_summary_file_preserves_utf8_and_normalizes_line_endings(self):
        summary = 'İlk satır.\r\nİkinci satır.\nÖğrenilen: yok'
        summary_file = self.root / 'özet.txt'
        summary_file.write_bytes(summary.encode('utf-8'))
        self.submit('--event-id', 'summary-file', '--summary-file', summary_file, '--ref', 'notes/ilk.md')
        self.assertEqual(self.saved('summary-file')['summary'], summary.replace('\r\n', '\n'))
        self.submit('--file', '-', payload={'event_id': 'summary-file', 'summary': summary,
                                           'refs': ['notes/ilk.md']})

    def test_summary_file_drops_utf8_bom(self):
        # Windows PowerShell 5.1 `Set-Content -Encoding UTF8` and `Out-File` write a BOM.
        summary = 'Öğrenilen: yok'
        summary_file = self.root / 'bom.txt'
        summary_file.write_bytes(b'\xef\xbb\xbf' + summary.encode('utf-8'))
        self.submit('--event-id', 'bom', '--summary-file', summary_file, '--ref', 'notes/ilk.md')
        self.assertEqual(self.saved('bom')['summary'], summary)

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
                    result = run_python(self.vault / 'beyin.py', command, cwd, self.env)
                    self.assertEqual(result.returncode, 1)
                    error = json.loads(result.stdout.decode('utf-8') or result.stderr.decode('utf-8'))
                    self.assertEqual(error['error'], 'Utf8InputError', error)
                    self.assertIn(f'{option} {ansi} is not valid UTF-8', error['message'])
        self.assertEqual(snapshot(self.vault), before)

    def test_json_stdin_default_and_explicit_file_are_unchanged(self):
        for args in ([], ['--file', '-']):
            with self.subTest(args=args):
                event_id = 'stdin-' + str(len(args))
                payload = {'event_id': event_id, 'summary': 'Öğrenilen: yok', 'refs': ['notes/ilk.md']}
                self.submit(*args, '--harness', 'claude', payload=payload)
                saved = self.saved(event_id)
                self.assertEqual({key: value for key, value in saved.items() if key != 'created_at'},
                                 dict(payload, harness='claude'))

    def test_session_is_optional_and_harness_defaults_to_codex(self):
        self.submit('--event-id', 'optional-session', '--summary', 'Öğrenilen: yok', '--ref', 'notes/ilk.md')
        saved = self.saved('optional-session')
        self.assertNotIn('session', saved)
        self.assertEqual(saved['harness'], 'codex')

    def test_codex_receipt_does_not_borrow_claude_environment_session(self):
        env = dict(self.env, CLAUDE_CODE_SESSION_ID='outer-claude-session')
        for mode, harness_args in (('default', ()), ('explicit', ('--harness', 'codex'))):
            with self.subTest(mode=mode):
                event_id = 'codex-in-claude-' + mode
                result = run_python(
                    self.vault / 'beyin.py',
                    ['receipt', *harness_args, '--event-id', event_id,
                     '--summary', 'Test result', '--ref', 'notes/ilk.md'],
                    self.vault, env,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
                saved = self.saved(event_id)
                if mode == 'default':
                    # A bare receipt in a Claude-only shell is that session's receipt (#212, #368).
                    self.assertEqual((saved['harness'], saved['session']),
                                     ('claude', hashlib.sha256(b'outer-claude-session').hexdigest()[:24]))
                else:
                    self.assertEqual(saved['harness'], 'codex')
                    self.assertNotIn('session', saved)

    def test_implicit_receipt_uses_sole_claude_session_but_explicit_codex_never_borrows_it(self):
        self.env['CLAUDE_CODE_SESSION_ID'] = 'synthetic-claude'
        payload = {'summary': 'Öğrenilen: yok', 'refs': ['notes/ilk.md']}
        self.submit('--file', '-', payload=dict(payload, event_id='implicit'))
        saved = self.saved('implicit')
        self.assertEqual(saved['harness'], 'claude')
        self.assertEqual(saved['session'], hashlib.sha256(b'synthetic-claude').hexdigest()[:24])

        self.submit('--harness', 'codex', '--file', '-', payload=dict(payload, event_id='cli-codex'))
        self.submit('--file', '-', payload=dict(payload, harness='codex', event_id='json-codex'))
        for event in ('cli-codex', 'json-codex'):
            self.assertEqual(self.saved(event)['harness'], 'codex')
            self.assertNotIn('session', self.saved(event))

        self.submit('--file', '-', payload=dict(payload, event_id='explicit-session', session='manual'))
        saved = self.saved('explicit-session')
        self.assertEqual((saved['harness'], saved['session']), ('codex', 'manual'))

    def test_json_payload_without_a_required_field_or_object_says_so(self):
        good = {'event_id': 'alan', 'summary': 'Öğrenilen: yok', 'refs': ['notes/ilk.md']}
        cases = [({k: v for k, v in good.items() if k != name}, 'event id and summary required')
                 for name in ('event_id', 'summary')]
        cases += [(value, 'receipt payload must be a JSON object') for value in (['alan'], 'alan', 5)]
        for harness in ((), ('--harness', 'codex')):
            for payload, message in cases:
                with self.subTest(payload=payload, harness=harness):
                    before = snapshot(self.vault)
                    result = self.cli(*harness, '--file', '-', payload=payload)
                    self.assertEqual(result.returncode, 1, result.stdout.decode('utf-8'))
                    self.assertEqual(json.loads(result.stderr.decode('utf-8')),
                                     {'error': 'ValueError', 'message': message})
                    self.assertEqual(snapshot(self.vault), before)
        self.submit('--file', '-', payload=good)

    def test_missing_event_id_exits_two(self):
        self.assert_parse_error(['--summary', 'Summary', '--ref', 'notes/ilk.md'],
                                '--event-id is required in flag mode')

    def test_missing_summary_exits_two(self):
        self.assert_parse_error(['--event-id', 'missing-summary', '--ref', 'notes/ilk.md'],
                                '--summary or --summary-file is required in flag mode')

    def test_both_summary_options_exit_two(self):
        self.assert_parse_error(['--event-id', 'both', '--summary', 'Summary', '--summary-file', 'unused.txt',
                                 '--ref', 'notes/ilk.md'], 'use exactly one of --summary and --summary-file')

    def test_missing_ref_exits_two(self):
        self.assert_parse_error(['--event-id', 'missing-ref', '--summary', 'Summary'],
                                '--ref is required in flag mode (at least one)')

    def test_file_cannot_be_combined_with_any_receipt_field_flag(self):
        for filename in ('-', 'receipt.json'):
            for flag, value in (('--event-id', 'mixed'), ('--summary', 'Summary'),
                                ('--summary-file', 'unused.txt'), ('--ref', 'notes/ilk.md'),
                                ('--session', 'session')):
                with self.subTest(filename=filename, flag=flag):
                    self.assert_parse_error(['--file', filename, flag, value],
                                            '--file cannot be combined with receipt flags')

    def test_missing_flag_values_exit_two(self):
        for flag in ('--event-id', '--summary', '--summary-file', '--ref', '--session'):
            with self.subTest(flag=flag):
                self.assert_parse_error([flag], 'expected one argument')

    def test_links_name_external_results_beside_vault_refs(self):
        pull = 'https://github.com/avenoxai/avenoxbeyin/pull/320#issuecomment-1'
        flags = self.submit('--harness', 'claude', '--event-id', 'linked', '--summary', 'PR açıldı.',
                            '--ref', 'notes/ilk.md', '--link', pull, '--link', 'http://örnek.test/a:b', '--link', pull)
        saved = self.saved('linked')
        self.assertEqual(saved['links'], [pull, 'http://örnek.test/a:b'])  # kept in order, once each
        self.assertEqual(saved['refs'], ['notes/ilk.md'])
        source = self.vault / flags['source']
        self.assertIn(pull, source.read_text(encoding='utf-8'))
        # JSON mode gives the same receipt; a different link set for the same event id is a collision.
        payload = {'event_id': 'linked', 'summary': 'PR açıldı.', 'refs': ['notes/ilk.md'],
                   'links': [pull, 'http://örnek.test/a:b']}
        self.assertEqual(self.submit('--harness', 'claude', '--file', '-', payload=payload), flags)
        changed = self.cli('--harness', 'claude', '--file', '-', payload=dict(payload, links=[pull]))
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('collision', changed.stderr.decode('utf-8') + changed.stdout.decode('utf-8'))
        # Recap shows the links; a fresh state rebuilds them from the receipt source.
        recap = run_python(self.vault / 'beyin.py', ['recap'], self.vault, self.env)
        self.assertEqual(recap.returncode, 0, recap.stderr.decode('utf-8'))
        item = next(item for item in json.loads(recap.stdout.decode('utf-8'))['items'] if item['source'] == flags['source'])
        self.assertEqual(item['links'], saved['links'])
        (self.state / 'memory.sqlite3').unlink()
        rebuilt = run_python(self.vault / 'beyin.py', ['sync'], self.vault, self.env)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr.decode('utf-8'))
        self.assertEqual(self.saved('linked')['links'], saved['links'])

    def test_receipt_without_links_is_unchanged(self):
        result = self.submit('--event-id', 'no-links', '--summary', 'Öğrenilen: yok', '--ref', 'notes/ilk.md')
        self.assertNotIn('links', self.saved('no-links'))
        self.assertNotIn('"links"', (self.vault / result['source']).read_text(encoding='utf-8'))

    def test_unsafe_links_are_refused_and_nothing_is_written(self):
        token = 'github_pat_' + 'A1b2C3d4E5' * 4
        for link in ('notes/ilk.md', 'ftp://example.com/a', 'javascript:alert(1)', 'https://user:pw@example.com/',
                     'https://example.com/a b', 'https://example.com/\x07', 'https:///no-host',
                     'https://example.com/?token=' + token, 'https://example.com/' + 'a' * 2048):
            with self.subTest(link=link[:40]):
                before = snapshot(self.vault)
                result = self.cli('--event-id', 'unsafe', '--summary', 'Özet', '--ref', 'notes/ilk.md', '--link', link)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(snapshot(self.vault), before)  # no receipt source; state may hold a first sync
        too_many = {'event_id': 'many', 'summary': 'Özet', 'refs': ['notes/ilk.md'],
                    'links': ['https://example.com/' + str(n) for n in range(21)]}
        self.assertNotEqual(self.cli('--file', '-', payload=too_many).returncode, 0)

    def test_help_lists_json_and_flag_modes(self):
        result = self.cli('--help')
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
        for flag in ('--file', '--harness', '--event-id', '--summary', '--summary-file', '--ref', '--link', '--session'):
            self.assertIn(flag, result.stdout.decode('utf-8'))

    def test_synced_links_have_the_same_secret_and_count_gate(self):
        token = 'github_pat_' + 'A1b2C3d4E5' * 4
        cases = [
            ['https://example.com/?token=' + token],
            ['https://example.com/?token=' + token.replace('_', '%5F')],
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
        result = run_python(self.vault / 'beyin.py', ['sync'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'degraded')
        self.assertEqual(snapshot(receipts), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 0)
        recap = run_python(self.vault / 'beyin.py', ['recap'], self.vault, self.env)
        self.assertNotIn(token.encode(), recap.stdout)
        self.assertEqual(json.loads(recap.stdout)['items'], [])

    def test_json_payload_harness_is_honored_when_cli_flag_omitted(self):
        receipt_json = self.root / 'antigravity-receipt.json'
        for name, args, write_file in (
            ('stdin-bare', (), False),
            ('stdin-dash', ('--file', '-'), False),
            ('file-path', ('--file', receipt_json), True),
        ):
            with self.subTest(mode=name):
                event_id = 'json-harness-' + name
                payload = {
                    'event_id': event_id,
                    'harness': 'antigravity',
                    'summary': 'Doğrulandı.\nÖğrenilen: yok',
                    'refs': ['notes/ilk.md'],
                    'session': 'ag-session-1',
                }
                if write_file:
                    receipt_json.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                    res = self.submit(*args)
                else:
                    res = self.submit(*args, payload=payload)
                saved = self.saved(event_id)
                self.assertEqual(saved['harness'], 'antigravity')
                self.assertEqual(saved['session'], 'ag-session-1')
                self.assertIn('"harness": "antigravity"',
                              (self.vault / res['source']).read_text(encoding='utf-8'))

        # JSON harness also drives env_session lookup when session is omitted.
        env_with_claude = dict(self.env, CLAUDE_CODE_SESSION_ID='claude-env-session-42')
        payload = {
            'event_id': 'json-harness-env-session',
            'harness': 'claude',
            'summary': 'Doğrulandı.\nÖğrenilen: yok',
            'refs': ['notes/ilk.md'],
        }
        proc = run_python(self.vault / 'beyin.py', ['receipt', '--file', '-'],
                          self.vault, env_with_claude, payload)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8'))
        saved = self.saved('json-harness-env-session')
        self.assertEqual(saved['harness'], 'claude')
        self.assertEqual(saved['session'],
                         hashlib.sha256(b'claude-env-session-42').hexdigest()[:24])

    def test_explicit_cli_harness_overrides_json_payload_harness(self):
        payload = {
            'event_id': 'cli-overrides-json',
            'harness': 'antigravity',
            'summary': 'Doğrulandı.\nÖğrenilen: yok',
            'refs': ['notes/ilk.md'],
        }
        self.submit('--harness', 'claude', '--file', '-', payload=payload)
        self.assertEqual(self.saved('cli-overrides-json')['harness'], 'claude')

    def test_json_payload_without_harness_still_defaults_to_codex(self):
        payload = {
            'event_id': 'json-default-codex',
            'summary': 'Doğrulandı.\nÖğrenilen: yok',
            'refs': ['notes/ilk.md'],
        }
        self.submit('--file', '-', payload=payload)
        self.assertEqual(self.saved('json-default-codex')['harness'], 'codex')

    def test_json_payload_invalid_harness_is_refused_without_writing(self):
        for bad in ('', None, 123, ['claude'], 'unknown-client', 'manual'):
            with self.subTest(harness=bad):
                before = snapshot(self.vault)
                payload = {
                    'event_id': 'json-bad-harness',
                    'harness': bad,
                    'summary': 'Doğrulandı.\nÖğrenilen: yok',
                    'refs': ['notes/ilk.md'],
                }
                proc = self.cli('--file', '-', payload=payload)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(snapshot(self.vault), before)

    def test_invalid_json_harness_does_not_initialize_state(self):
        state = self.root / 'unused-state'
        payload = {'event_id': 'invalid-harness-fresh-state', 'harness': None,
                   'summary': 'Özet', 'refs': ['notes/ilk.md']}
        before = snapshot(self.vault)
        proc = run_python(self.vault / 'beyin.py', ['--state', state, 'receipt', '--file', '-'],
                          self.vault, self.env, payload)
        self.assertEqual(proc.returncode, 1, proc.stderr.decode('utf-8'))
        self.assertEqual(json.loads(proc.stderr),
                         {'error': 'ValueError', 'message': 'invalid receipt harness'})
        self.assertFalse(state.exists())
        self.assertEqual(snapshot(self.vault), before)

    def test_explicit_harness_reports_state_failure_before_reading_json(self):
        state = self.root / 'blocked-state'
        state.write_bytes(b'not a directory')
        missing_input = self.root / 'missing-receipt.json'
        proc = run_python(self.vault / 'beyin.py',
                          ['--state', state, 'receipt', '--harness', 'claude', '--file', missing_input],
                          self.vault, self.env)
        self.assertEqual(proc.returncode, 1, proc.stderr.decode('utf-8'))
        self.assertEqual(json.loads(proc.stderr)['error'], 'FileExistsError')


if __name__ == '__main__':
    unittest.main()
