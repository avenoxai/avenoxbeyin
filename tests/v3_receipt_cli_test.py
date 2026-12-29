"""Receipt field flags and JSON modes through the installed public entry point."""
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from v3_product_test import InstalledVault, load_script
from v3_in_process import install_here, run_here
from v3_package_helpers import ScratchDirectory, isolated_env, snapshot
from v3_update_test import PreparedFolder

TOKEN = 'github_pat_' + 'A1b2C3d4E5' * 4

def session_key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]

class ReceiptCliTest(InstalledVault):
    NAME = 'Beyin Ölçüm'

    @classmethod
    def setUpClass(cls):
        cls._temp = ScratchDirectory(prefix='v3-receipt-cli-')
        cls.addClassCleanup(cls._temp.cleanup)
        cls.root = Path(cls._temp.name).resolve()
        cls.vault = cls.root / cls.NAME
        cls.vault.mkdir()
        cls.state = cls.root / 'state'
        cls.env = isolated_env(cls.root / 'home')
        cls.env['BEYIN_UPDATES_OFF'] = '1'
        done = install_here(cls.vault, cls.state, cls.env, repeated=False)
        if done.returncode:
            raise AssertionError(done.stderr.decode('utf-8', errors='replace'))
        notes = cls.vault / 'notes'
        notes.mkdir(parents=True, exist_ok=True)
        for name in ('ilk.md', 'ikinci.md'):
            (notes / name).write_text('# Kaynak\n', encoding='utf-8')
        cls._prepared = PreparedFolder(cls.root)

    def setUp(self):
        self._prepared.restore()

    def beyin(self, *args, payload=None, env=None, cwd=None, run=run_here):
        return run(self.vault / 'beyin.py', args, cwd or self.vault, env or self.env, payload)

    def cli(self, *args, **options):
        return self.beyin('receipt', *args, **options)

    def submit(self, *args, **options):
        result = self.cli(*args, **options)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
        return json.loads(result.stdout)

    def saved(self, event_id):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row[0])

    def test_embedded_receipt_preserves_caller_output_encoding(self):
        cli = load_script(Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py')
        for encoding in ('ascii', 'cp1252'):
            with self.subTest(encoding=encoding):
                with closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stdout, \
                     closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stderr:
                    before = (stdout.encoding, stdout.errors, stderr.encoding, stderr.errors)
                    with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                         patch.object(sys, 'stdin', io.StringIO()):
                        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                            'receipt', '--event-id', 'embedded-' + encoding,
                            '--summary', 'Ölçüm kaydedildi. Öğrenilen: yok', '--ref', 'notes/ilk.md'], return_result=True)
                    self.assertEqual((code, result['status']), (0, 'succeeded'))
                    self.assertEqual((stdout.encoding, stdout.errors, stderr.encoding, stderr.errors), before)
                    self.assertEqual((stdout.buffer.getvalue(), stderr.buffer.getvalue()), (b'', b''))

    def test_flags_file_and_stdin_give_the_same_receipt(self):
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
        self.assertEqual(self.submit('--harness', 'claude', '--file', receipt_json), flags)
        self.assertEqual(self.submit('--harness', 'claude', payload=payload), flags)
        self.assertEqual(self.saved(payload['event_id']), saved)
        self.assertEqual(source.read_bytes(), original)

    def test_long_raw_session_uses_the_checkpoint_key_in_flags_and_json(self):
        # #1415 uses the same session id as checkpoint.
        raw = 'local-' + 'ab' * 32
        payload = {'event_id': 'long-session', 'summary': 'Synthetic result', 'refs': ['notes/ilk.md'], 'session': raw}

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
            ('flags-codex-in-claude', True, codex, None, 'codex', None), ('json', False, stdin, {}, 'codex', None),
            ('json-in-claude', True, stdin, {}, 'claude', in_claude),
            ('json-flag-codex-in-claude', True, (*codex, *stdin), {}, 'codex', None),
            ('json-codex-in-claude', True, stdin, {'harness': 'codex'}, 'codex', None),
            ('json-claude-in-claude', True, stdin, {'harness': 'claude'}, 'claude', in_claude),
            ('json-session-in-claude', True, stdin, {'session': 'manual'}, 'codex', 'manual'),
            ('json-antigravity-bare', False, (), antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-dash', False, stdin, antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-file', False, file, antigravity, 'antigravity', 'ag-session-1'),
            ('json-flag-wins', False, ('--harness', 'claude', *stdin), {'harness': 'antigravity'}, 'claude', None),)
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

    def test_help_lists_file_and_link_options(self):
        help_text = self.cli('--help').stdout
        for flag in (b'--summary-file', b'--link'):
            self.assertIn(flag, help_text)

    def test_wrong_flags_exit_two_and_write_nothing(self):
        event, summary, ref = ('--event-id', 'wrong'), ('--summary', 'Summary'), ('--ref', 'notes/ilk.md')
        summary_file, session = ('--summary-file', 'unused.txt'), ('--session', 'session')
        cases = [((*summary, *ref), b'--event-id is required'),
                 ((*event, *ref), b'--summary or --summary-file is required'),
                 ((*event, *summary, *summary_file, *ref), b'use exactly one of --summary and --summary-file'),
                 ((*event, *summary), b'--ref is required')]
        for flag in (event, summary, summary_file, ref, session):
            cases.append((flag[:1], flag[0].encode()))
            cases.extend((('--file', path, *flag), b'--file cannot be combined') for path in ('-', 'receipt.json'))
        before = snapshot(self.vault), snapshot(self.state)
        for args, message in cases:
            result = self.cli(*args)
            self.assertEqual((result.returncode, result.stdout), (2, b''), args)
            self.assertIn(message, result.stderr, args)
            self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_links_name_external_results_beside_vault_refs(self):
        pull = 'https://github.com/avenoxai/avenoxbeyin/pull/320#issuecomment-1'
        flags = self.submit('--harness', 'claude', '--event-id', 'linked', '--summary', 'PR açıldı.',
                            '--ref', 'notes/ilk.md', '--link', pull, '--link', 'http://örnek.test/a:b', '--link', pull)
        saved = self.saved('linked')
        self.assertEqual(saved['links'], [pull, 'http://örnek.test/a:b'])  # kept in order, once each
        self.assertEqual(saved['refs'], ['notes/ilk.md'])
        self.assertIn(pull, (self.vault / flags['source']).read_text(encoding='utf-8'))
        payload = {'event_id': 'linked', 'summary': 'PR açıldı.', 'refs': ['notes/ilk.md'],
                   'links': [pull, 'http://örnek.test/a:b']}
        self.assertEqual(self.submit('--harness', 'claude', '--file', '-', payload=payload), flags)
        changed = self.cli('--harness', 'claude', '--file', '-', payload=dict(payload, links=[pull]))
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('collision', changed.stderr.decode('utf-8') + changed.stdout.decode('utf-8'))
        recap = self.beyin('recap')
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
        cases = [['https://example.com/?token=' + TOKEN], ['https://example.com/?token=' + TOKEN.replace('_', '%5F')],
            ['https://example.com/' + str(n) for n in range(21)],]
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
