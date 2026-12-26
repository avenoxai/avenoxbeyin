"""A write run from outside the vault that carries a secret is refused, never masked.

The secret_filter preference is off in every profile, but the global bridge and the Stop
reminder ask agents working in other repositories to save notes, tasks and receipts. Such a
request is refused before anything is journaled, queued or written. Inside the vault, and with
the preference on, behaviour is unchanged. All keys below are synthetic.
"""
import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

KEY = 'AKIA' + 'SYNTHETICKEY0042'
ENV_LINE = 'AWS_SECRET_ACCESS_KEY=' + 'Synthetic0nlyValue' * 2
REF = 'notes/reference.md'
SESSION = '0123456789abcdef01234567'
TRACE = ('chat-trace', 'write', '--harness', 'codex', '--session')
RECEIPT = ('receipt', '--harness', 'codex', '--ref', REF)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_secrets as secrets  # noqa: E402
import beyin_v3_sync  # noqa: E402
import beyin_v3_web as web  # noqa: E402

SPEC = importlib.util.spec_from_file_location('outside_secret_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

# Commands that are deliberately not covered: reads, settings, state-only writers, and the
# writers the docs list as still following the preference (yakala is routed before the CLI).
# A new command must be added here or to OUTSIDE_SECRET_COMMANDS: that is the decision.
NOT_COVERED = {
    # Forget locates an existing receipt by identity and writes only an empty hash marker.
    'receipt-forget',
    'init', 'sync', 'recover-views', 'skill-sync', 'doctor', 'scheduled-check', 'hook-reconcile',
    'hook',  # Read-only prompt context, never persists caller input.
    'parts',  # Read-only listing of the part registry and today's switches.
    'rehber',  # Prints the skill's own text.
    'journey',  # Counts and optional fixed-format publication take no caller-supplied content.
    'recap', 'triage', 'audit', 'preferences', 'companion-compact', 'state-compact', 'skill-import',
    'ingest', 'note-read', 'feedback', 'goal', 'devices', 'context', 'jev-review', 'jev-memory', 'jev',
    'jev-audit', 'jev-answer', 'history', 'project-scope', 'selftest', 'ingest-server', 'bridge',
    'learn', 'workspace', 'lint', 'moc', 'session-writes', 'session-undo', 'receipt-forget-preview',
}


def note(**request):
    return {'source': 'notes/outside.md', 'text': 'Temiz govde.', **request}


TASK = {'source': 'tasks/outside-task.md', 'text': 'Kurulum.',
        'metadata': {'id': 'outside-task', 'title': 'Kurulum', 'status': 'active', 'owner': 'Synthetic Owner'}}
QUEUED = {'action': 'note_create', 'source': 'notes/queued.md'}
CHECKPOINT = {'event_id': 'checkpoint-r1', 'summary': 'Bitti ' + KEY, 'refs': [REF]}
# (the field the refusal names, the command, its request)
REFUSED = (
    ('text', ('note-create',), note(text='Deploy notu: ' + KEY)),
    ('text', ('note-create',), note(text='Ortam:\n' + ENV_LINE + '\n')),
    ('text', ('note-create',), note(text='Şifre: [REDACTED]Synthetic0nlyValue\nModem salonda\n')),
    ('metadata.tags[0]', ('note-create',), note(metadata={'tags': [KEY]})),
    ('metadata.title', ('note-create',), note(metadata={'title': 'Kur ' + KEY})),
    ('metadata.facts.password', ('note-create',), note(metadata={'facts': {'password': 123456789}})),
    ('title', ('homepage-create',), {'source': 'Workspace.md', 'expected_sha256': None, 'title': 'Ana sayfa ' + KEY,
                                     'selections': []}),
    ('text', ('task-create',), dict(TASK, text='Anahtar: ' + KEY)),
    ('metadata.owner', ('task-create',), dict(TASK, metadata=dict(TASK['metadata'], owner=KEY))),
    ('--summary', (*RECEIPT, '--event-id', 'outside-r1', '--summary', 'Bitti ' + KEY), None),
    ('--event-id', (*RECEIPT, '--event-id', KEY, '--summary', 'Temiz ozet.'), None),
    ('--link[0]', (*RECEIPT, '--event-id', 'outside-r2', '--summary', 'Temiz ozet.',
                   '--link', 'https://example.com/pr?token=' + KEY), None),
    ('links[0]', ('receipt',), {'event_id': 'outside-r4', 'summary': 'Temiz ozet.', 'refs': [REF],
                                'links': ['https://example.com/?k=' + KEY]}),
    # A shell keeps "...\\n..." as a backslash and an n; the receipt stored the second value in clear.
    *(('--summary', (*RECEIPT, '--event-id', 'gizli', '--summary', text), None) for text in (
        'Kullanım: token: 12.500.000\\nŞifre: Synthetic0nlyValue', 'Şifre: [REDACTED]\\nParola: Synthetic0nlyValue',
        'Token (panel): **Şifre:** Synthetic0nlyValue')),
    ('receipt.summary', ('checkpoint', '--harness', 'codex'), {'receipt': CHECKPOINT}),
    ('receipt.event_id', ('checkpoint', '--harness', 'codex'),
     {'receipt': dict(CHECKPOINT, event_id=KEY, summary='Temiz ozet.')}),
    ('card.body', ('checkpoint', '--harness', 'codex'), {'card': {'label': 'Oturum', 'body': 'Anahtar ' + KEY}}),
    ('--text', (*TRACE, SESSION, '--text', 'Konustuk: ' + KEY), None),
    ('payload.text', ('mutation-queue', '--enqueue'), dict(QUEUED, payload={'text': 'Kuyruk ' + KEY})),
    ('payload.metadata.tags[0]', ('mutation-queue', '--enqueue'),
     dict(QUEUED, payload={'text': 'Temiz kuyruk.', 'metadata': {'tags': [KEY]}})),
    ('mutation_id', ('mutation-queue', '--enqueue'), dict(QUEUED, payload={'text': 'Temiz.'}, mutation_id=KEY)),
)


def tree(root):
    """File hashes plus the folder list, so a created empty folder also counts as a change."""
    root = Path(root)
    return snapshot(root), sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_dir())


class InstalledVault(unittest.TestCase):
    """One installed vault for the class, with an ordinary project folder next to it."""
    SETTINGS = ()
    started = set()  # commands that have run outside in a process of their own

    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, cls.repo = root / 'vault', root / 'state', root / 'repo'
        cls.vault.mkdir()
        cls.repo.mkdir()
        cls.env = isolated_env(root / 'home')
        installed = install(cls.vault, cls.state, cls.env)
        if installed.returncode:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))
        (cls.repo / '.env').write_text(ENV_LINE + '\n', encoding='utf-8')
        cls.before_first_command()
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / REF).write_text('Synthetic reference.\n', encoding='utf-8')
        for args in (('sync',), ('chat-trace', 'on'), ('mutation-queue', '--enable'), *cls.SETTINGS):
            code, _, err = cls.run_cli(cls.vault, *args)
            if code:
                raise AssertionError(err)

    @classmethod
    def before_first_command(cls):
        pass

    @classmethod
    def run_cli(cls, cwd, *args, payload=None, env=None):
        """The first run of a command outside the vault is a real process, the next ones run here."""
        run = run_here if cwd != cls.repo or args[0] in cls.started else run_python
        if cwd == cls.repo:
            cls.started.add(args[0])
        done = run(cls.vault / 'beyin.py', list(args), cwd, env or cls.env, payload=payload)
        stdout, stderr = done.stdout.decode('utf-8'), done.stderr.decode('utf-8')
        text = stdout if stdout.strip() else stderr
        try:
            result = json.loads(text) if text.strip() else {}
        except ValueError:
            result = {'raw': text}
        return done.returncode, result, stderr

    def main(self, *args, request=None):
        """The command line's own main(), in this process and folder, which is outside the vault."""
        self.assertTrue(cli.outside_vault(self.vault))
        with patch('sys.stdin', io.StringIO(json.dumps(request))):
            return cli.main(['--vault', str(self.vault), '--state', str(self.state), *map(str, args)],
                            return_result=True)

    def content(self, source):
        return (self.vault / source).read_text(encoding='utf-8')


class OutsideSecretRefusalTest(InstalledVault):
    @classmethod
    def before_first_command(cls):
        """The check needs no index: the first command after install is refused just the same."""
        before = tree(cls.vault), tree(cls.state)
        cls.first = [run_python(cls.vault / 'beyin.py', args, cls.repo, cls.env, payload=request) for args, request in (
            (['mutation-queue', '--enqueue'], dict(QUEUED, payload={'text': 'Ilk ' + KEY})),
            (['note-create'], note(text='Ilk ' + KEY)))]
        cls.first_changed_nothing = (tree(cls.vault), tree(cls.state)) == before

    def test_refused_before_any_index_exists(self):
        for done in self.first:
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn('OutsideSecretRefused', done.stderr.decode('utf-8'))
        self.assertTrue(self.first_changed_nothing)

    def assert_refused(self, field, *args, payload=None, env=None):
        before = tree(self.vault), tree(self.state)
        code, result, err = self.run_cli(self.repo, *args, payload=payload, env=env)
        self.assertEqual(code, 1, (result, err))
        self.assertEqual(result.get('error'), 'OutsideSecretRefused', result)
        self.assertIn('refused: ' + field + ' holds', result['message'])
        self.assertNotIn(KEY, json.dumps(result))
        self.assertNotIn('Synthetic0nlyValue', json.dumps(result))
        self.assertEqual((tree(self.vault), tree(self.state)), before)

    def assert_written(self, cwd, *args, payload=None):
        code, result, err = self.run_cli(cwd, *args, payload=payload)
        self.assertEqual(code, 0, (result, err))
        return result

    def test_preferences_view_says_outside_writes_with_a_secret_are_refused(self):
        done = run_python(self.vault / 'beyin.py', ['preferences', '--human'], self.repo, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Sır süzgeci: kapalı (vault dışından çalışan CLI not, görev, receipt ve checkpoint yazmalarında sır '
                      'varsa yazma reddedilir; web sayfası, Yakala ve ingest-server kapsamda değil)',
                      done.stdout.decode('utf-8'))

    def test_journey_publication_outside_accepts_no_free_text_or_secret(self):
        code, result, _ = self.run_cli(self.repo, 'journey', '--write', KEY)
        self.assertNotEqual(code, 0)
        self.assertFalse((self.vault / 'knowledge/v3/journey.md').exists())
        code, result, err = self.run_cli(self.repo, 'journey', '--write', payload={'text': KEY})
        self.assertEqual(code, 0, (result, err))
        self.assertEqual(result['publication']['status'], 'ok')
        for name in ('journey.md', 'MOC.md'):
            text = (self.vault / 'knowledge/v3' / name).read_text(encoding='utf-8')
            for secret in (KEY, ENV_LINE):
                self.assertNotIn(secret, text)
            self.assertIn('visibility: private', text)

    def test_human_output_names_the_field(self):
        done = run_python(self.vault / 'beyin.py', ['note-create', '--human'], self.repo, self.env,
                          payload={'source': 'notes/outside-human.md', 'text': 'Deploy ' + KEY})
        self.assertEqual(done.returncode, 1)
        output = (done.stdout + done.stderr).decode('utf-8')
        self.assertIn('text', output)
        self.assertNotIn(KEY, output)
        self.assertFalse((self.vault / 'notes/outside-human.md').exists())

    def test_a_request_with_a_key_is_refused_from_outside(self):
        for field, args, request in REFUSED:
            with self.subTest(field=field, command=args[0], request=request):
                self.assert_refused(field, *args, payload=request)
        # The variables of an agent session do not change the decision.
        self.assert_refused('text', 'note-create', env=dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'),
                            payload=note(text='Deploy notu: ' + KEY))

    def test_a_key_in_an_input_file_or_its_name_is_refused(self):
        def file(name, text):
            (self.repo / name).write_text(text, encoding='utf-8')
            return self.repo / name
        clean = json.dumps(note())
        for field, args in (
                ('--summary-file', (*RECEIPT, '--event-id', 'outside-r3', '--summary-file',
                                    file('summary.txt', 'Ozet\n' + ENV_LINE + '\n'))),
                ('--file', (*TRACE, SESSION, '--file', file('trace.txt', 'Konustuk: ' + KEY + '\n'))),
                # The facts filter reads `password: "..."` for a list element; so does the check.
                ('metadata.facts.password[0]', ('note-create', '--file', file('facts.json', json.dumps(
                    note(metadata={'facts': {'password': ['hunter2hunter2']}}), indent=2)))),
                ('--file', ('note-create', '--file', file(KEY + '.json', clean))),
                ('--file', ('note-create', '--file', self.repo / ('missing-' + KEY + '.json'))),
                ('--summary-file', (*RECEIPT, '--event-id', 'named-r1',
                                    '--summary-file', self.repo / ('missing-' + KEY + '.txt')))):
            with self.subTest(field=field, command=args[0]):
                self.assert_refused(field, *args)

    def test_note_create_from_inside_keeps_the_key_as_before(self):
        for cwd, source in ((self.vault, 'notes/inside.md'), (self.vault / 'notes', 'notes/inside-sub.md')):
            with self.subTest(cwd=cwd.name):
                result = self.assert_written(cwd, 'note-create', payload={
                    'source': source, 'text': 'Deploy notu: ' + KEY, 'metadata': {'tags': [KEY]}})
                self.assertEqual(result['secrets_redacted'], 0)
                self.assertIn(KEY, (self.vault / source).read_text(encoding='utf-8'))

    def test_a_clean_request_from_outside_writes_the_same_bytes_as_inside(self):
        # The check reads stdin once and hands the same input on: BOM, CRLF and Turkish
        # letters arrive as they do without it.
        text = 'Şirket notu: İstanbul ıspanak, çağrı ve öğün.\r\nAWS anahtarı AKIA ile başlar.\r\n'
        raw = '﻿' + json.dumps({'text': text, 'metadata': {'tags': ['güvenlik']}}, ensure_ascii=False)
        written = {}
        for name, cwd in (('inside', self.vault), ('outside', self.repo)):
            source = 'notes/clean-' + name + '.md'
            body = raw.replace('{', '{"source": "' + source + '", ', 1).encode('utf-8')
            done = subprocess.run(
                [sys.executable, str(self.vault / 'beyin.py'), 'note-create'], cwd=cwd, env=self.env,
                input=body, capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            written[name] = (self.vault / source).read_bytes()
        self.assertEqual(written['inside'].replace(b'clean-inside', b'clean-outside'), written['outside'])

    def test_note_edit_with_a_key_is_refused_from_outside(self):
        note = self.vault / 'notes/edit-me.md'
        note.write_text('# Edit me\n\nPlain line.\n', encoding='utf-8')
        read = self.assert_written(self.vault, 'note-read', 'notes/edit-me.md')
        edit = {'source': 'notes/edit-me.md', 'expected_sha256': read['sha256'],
                'edits': [{'old': 'Plain line.', 'new': 'Plain line. ' + KEY}]}
        self.assert_refused('edits[0].new', 'note-edit', payload=edit)
        clean = dict(edit, edits=[{'old': 'Plain line.', 'new': 'Plain line, edited.'}])
        self.assert_refused('--idempotency-key', 'note-edit', '--idempotency-key', KEY, payload=clean)
        result = self.assert_written(self.vault, 'note-edit', payload=edit)
        self.assertEqual(result['status'], 'written')
        self.assertIn(KEY, note.read_text(encoding='utf-8'))

    def test_task_update_with_a_key_is_refused_from_outside(self):
        created = self.assert_written(self.repo, 'task-create', payload=TASK)
        update = {'id': 'outside-task', 'expected_revision': created['revision']}
        self.assert_refused('changes.next_action', 'task-update',
                            payload=dict(update, changes={'next_action': 'Sonra ' + KEY}))
        self.assert_refused('changes.title', 'task-update', payload=dict(update, changes={'title': KEY}))
        self.assert_written(self.vault, 'task-update', payload=dict(update, changes={'next_action': 'Sonra ' + KEY}))
        self.assertIn(KEY, self.content('tasks/outside-task.md'))

    def test_the_same_requests_are_written_from_inside(self):
        result = self.assert_written(self.vault, *RECEIPT, '--event-id', 'inside-r1', '--summary', 'Bitti ' + KEY)
        self.assertIn(KEY, self.content(result['source']))
        result = self.assert_written(self.vault, 'checkpoint', '--harness', 'codex', payload={'receipt': CHECKPOINT})
        self.assertEqual(result['steps']['receipt'], 'succeeded', result)
        self.assert_written(self.vault, *TRACE, SESSION, '--text', 'Konustuk: ' + KEY)
        result = self.assert_written(self.vault, 'mutation-queue', '--enqueue',
                                     payload=dict(QUEUED, payload={'text': 'Kuyruk ' + KEY}))
        self.assertEqual(result.get('status'), 'pending', result)

    def test_an_inside_receipt_retried_exactly_from_outside_is_unchanged(self):
        args = ('receipt', '--harness', 'codex', '--event-id', 'retry-r1',
                '--summary', 'Temiz ozet, AKIA biçimi anlatıldı.', '--ref', REF)
        first = self.assert_written(self.vault, *args)
        path = self.vault / first['source']
        written = path.read_bytes()
        again = self.assert_written(self.repo, *args)
        self.assertEqual(again['source'], first['source'])
        self.assertEqual(path.read_bytes(), written)

    def test_chat_trace_file_with_a_bom_from_outside_leaves_no_bom_in_the_note(self):
        trace = self.repo / 'bom.txt'
        trace.write_bytes(b'\xef\xbb\xbf' + 'Dışarıdan BOM özeti.'.encode('utf-8'))
        self.assert_written(self.repo, 'chat-trace', 'write', '--harness', 'codex', '--session',
                            '0123456789abcdef01234599', '--file', str(trace))
        written = [text for path in self.vault.rglob('*.md')
                   if 'Dışarıdan BOM özeti.' in (text := path.read_text(encoding='utf-8'))]
        self.assertTrue(written)
        self.assertNotIn('\ufeff', ''.join(written))

    def test_a_text_masked_as_the_refusal_asks_is_written_and_stays_editable(self):
        # The JSON form of the request glues the next line to the mask: `[REDACTED]\\nModem`.
        for index, line in enumerate(('Şifre: [REDACTED]', '(**şifre:** [REDACTED].)',
                                      'DB_PASSWORD=[REDACTED]\nDB_USER=ahmet')):
            with self.subTest(line=line):
                source, text = f'notes/masked-{index}.md', line + '\nKullanıcı adı: ahmet, modem salonda\n'
                self.assert_written(self.repo, 'note-create', payload={'source': source, 'text': text})
                digest = self.assert_written(self.vault, 'note-read', source)['sha256']
                self.assert_written(self.repo, 'note-edit', payload={
                    'source': source, 'expected_sha256': digest,
                    'edits': [{'old': 'salonda', 'new': 'koridorda'}]})
                self.assertIn(line, (self.vault / source).read_text(encoding='utf-8'))

    def test_a_place_or_a_usage_count_beside_a_label_is_written(self):
        text = ('Kullanıcı adı ve şifre: bkz [[hesaplar-2026]]\nKullanıcı adı / şifre: admin 192.168.1.100\n'
                'Token (giriş/çıkış): 48.213/12.500\nEski satır\n')
        self.assert_written(self.repo, 'note-create', payload={'source': 'notes/yerler.md', 'text': text})
        digest = self.assert_written(self.vault, 'note-read', 'notes/yerler.md')['sha256']
        self.assert_written(self.repo, 'note-edit', payload={
            'source': 'notes/yerler.md', 'expected_sha256': digest, 'edits': [{'old': 'Eski', 'new': 'Yeni'}]})
        self.assertIn(text.replace('Eski', 'Yeni'), (self.vault / 'notes/yerler.md').read_text(encoding='utf-8'))

    def test_an_input_file_is_read_once(self):
        request = self.repo / 'once.json'
        request.write_text(json.dumps(note(source='notes/read-once.md')), encoding='utf-8')
        with patch.object(cli, 'read_json', wraps=cli.read_json) as reader:
            result, code = self.main('note-create', '--file', request)
        self.assertEqual(code, 0, result)
        self.assertEqual(reader.call_count, 1)
        summary = self.repo / 'once.txt'
        summary.write_text('Temiz ozet.\n', encoding='utf-8')
        opened = []
        original = Path.open

        def counting(path, *args, **kwargs):
            if Path(path) == summary:
                opened.append(path)
            return original(path, *args, **kwargs)
        with patch.object(Path, 'open', counting):
            result, code = self.main('receipt', '--event-id', 'read-once-r1', '--summary-file', summary, '--ref', REF)
        self.assertEqual(code, 0, result)
        self.assertEqual(len(opened), 1)

    def test_reads_previews_and_queue_review_are_not_checked(self):
        for args in (('mutation-queue', '--retry', KEY), ('mutation-queue', '--dismiss', KEY)):
            with self.subTest(args=args):
                outside, inside = self.run_cli(self.repo, *args), self.run_cli(self.vault, *args)
                self.assertNotEqual(outside[1].get('error'), 'OutsideSecretRefused', outside)
                self.assertEqual((outside[0], outside[1].get('error')), (inside[0], inside[1].get('error')))
        code, result, err = self.run_cli(self.repo, 'checkpoint', '--dry-run', '--harness', 'codex',
                                         payload={'receipt': dict(CHECKPOINT, event_id='preview-r1')})
        self.assertEqual(code, 0, (result, err))
        self.assert_written(self.repo, 'chat-trace', 'status')
        self.assert_written(self.repo, 'mutation-queue', '--list')
        result = self.assert_written(self.repo, 'note-create', payload=note(
            source='notes/key-formats.md',
            text='AWS anahtarı AKIA ile başlar; GITHUB_TOKEN ortam değişkeninden okunur.'))
        self.assertEqual(result['secrets_redacted'], 0)

    def test_embedded_refusal_leaves_the_callers_stdin_alone(self):
        stream = io.StringIO(json.dumps(note(text='Deploy ' + KEY)))
        argv = ['--vault', str(self.vault), '--state', str(self.state), 'note-create']
        with patch('sys.stdin', stream):
            result, code = cli.main(argv, return_result=True)
            self.assertIs(sys.stdin, stream)
        self.assertEqual((code, result['error']), (1, 'OutsideSecretRefused'))
        self.assertEqual(stream.read(), '')

    def test_chat_trace_keeps_its_read_limit(self):
        args = ('chat-trace', 'write', '--harness', 'codex', '--session', '0123456789abcdef01234568', '--file', '-')
        long_text = 'a' * 5000
        results = []
        for cwd in (self.vault, self.repo):
            done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], cwd=cwd, env=self.env,
                                  input=long_text.encode(), capture_output=True, timeout=60)
            results.append((done.returncode, json.loads(done.stderr.decode('utf-8'))['message']))
        self.assertEqual(results[0], results[1])
        self.assertIn('never a transcript', results[1][1])

    def test_chat_trace_session_value_is_checked(self):
        # A valid session id the owner registered as a literal in secret-patterns.txt.
        session = 'c0ffee0123456789abcdef42'
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text(session + '\n', encoding='utf-8')
        try:
            self.assert_refused('--session', 'chat-trace', 'write', '--harness', 'codex', '--session', session,
                                '--text', 'Temiz ozet.')
        finally:
            patterns.unlink()

    def test_a_header_the_trace_writer_folds_is_refused_by_the_writer(self):
        # Split over two lines the request shows no Basic header; the trace folds it into one.
        header = 'Basic\n' + base64.b64encode(b'synthetic-user:synthetic-pass').decode()
        encoded = header.split('\n')[1]
        before = tree(self.vault)
        code, result, err = self.run_cli(self.repo, 'chat-trace', 'write', '--harness', 'codex',
                                         '--session', '0123456789abcdef0123456d', '--text', 'Giris: ' + header)
        self.assertEqual((code, result.get('error')), (1, 'OutsideSecretRefused'), (result, err))
        self.assertEqual(tree(self.vault), before)
        code, result, err = self.run_cli(self.repo, 'checkpoint', '--harness', 'codex', '--session',
                                         '0123456789abcdef0123456e', payload={'chat_trace': 'Giris: ' + header})
        self.assertIn('refused:', json.dumps(result), (result, err))
        self.assertEqual(tree(self.vault), before)
        self.assertNotIn(encoded, json.dumps(result))

    def test_the_writer_refuses_what_the_request_check_missed(self):
        # With the request check blinded, every field the existing filter masks is refused by
        # the sync engine itself, before the note, task or receipt exists.
        cases = (
            ('note-create', {'source': 'notes/backstop.md', 'text': 'Deploy ' + KEY}, 'notes/backstop.md'),
            ('task-create', {'source': 'tasks/backstop.md', 'text': 'Temiz.',
                             'metadata': {'id': 'backstop-task', 'title': 'Kur ' + KEY, 'status': 'active',
                                          'owner': 'Synthetic Owner'}}, 'tasks/backstop.md'),
            ('receipt', {'event_id': 'backstop-r1', 'summary': 'Bitti ' + KEY, 'refs': [REF]}, None))
        for command, request, source in cases:
            with self.subTest(command=command):
                before = tree(self.vault)
                argv = ['--vault', str(self.vault), '--state', str(self.state), command]
                with patch('beyin_v3_secrets.secret_field', return_value=None), \
                        patch('sys.stdin', io.StringIO(json.dumps(request))):
                    result, code = cli.main(argv, return_result=True)
                self.assertEqual((code, result.get('error')), (1, 'OutsideSecretRefused'), result)
                self.assertIn('the text being written', result['message'])
                self.assertEqual(tree(self.vault), before)

    def test_a_key_in_the_vault_or_state_path_is_refused_by_option_name(self):
        with ScratchDirectory() as tmp:
            root = Path(tmp).resolve()
            vault, state = root / ('vault-' + KEY), root / 'state'
            vault.mkdir()
            done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', state, 'note-create'],
                              self.repo, self.env, payload={'source': 'notes/a.md', 'text': 'Temiz.'})
            self.assertEqual(done.returncode, 1)
            error = json.loads(done.stderr.decode('utf-8'))
            self.assertEqual(error['error'], 'OutsideSecretRefused')
            self.assertIn('refused: --vault holds', error['message'])
            self.assertNotIn(KEY, done.stderr.decode('utf-8') + done.stdout.decode('utf-8'))
            self.assertFalse(state.exists())

    def test_a_preflight_error_writes_no_bytecode_on_direct_entry(self):
        env = {key: value for key, value in self.env.items() if key != 'PYTHONDONTWRITEBYTECODE'}
        scripts = self.vault / '.claude/scripts'
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text('abc\n', encoding='utf-8')  # Too short: the detector refuses to load it.
        try:
            before = tree(scripts)
            done = run_python(scripts / 'beyin_v3_cli.py', ['--vault', self.vault, '--state', self.state,
                                                            'note-edit'], self.repo, env,
                              payload={'source': 'notes/x.md', 'expected_sha256': None, 'content': 'Temiz.'})
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn('invalid secret literal', done.stdout.decode('utf-8'))
            self.assertEqual(tree(scripts), before)
        finally:
            patterns.unlink()

    def test_a_refusal_writes_no_bytecode_on_direct_entry(self):
        env = {key: value for key, value in self.env.items() if key != 'PYTHONDONTWRITEBYTECODE'}
        scripts = self.vault / '.claude/scripts'
        before = tree(scripts)
        done = run_python(scripts / 'beyin_v3_cli.py', ['--vault', self.vault, '--state', self.state, 'note-create'],
                          self.repo, env, payload={'source': 'notes/direct.md', 'text': 'Deploy ' + KEY})
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn('OutsideSecretRefused', done.stderr.decode('utf-8'))
        self.assertEqual(tree(scripts), before)

    def test_the_web_page_follows_the_preference_wherever_it_was_started(self):
        self.assertTrue(cli.outside_vault(self.vault))
        core = web.Core(self.vault, self.state, cli)
        created = core.create_task({'baslik': 'Web gorevi', 'sorumlu': 'Synthetic Owner',
                                    'aciklama': 'Anahtar ' + KEY})
        self.assertEqual(created['durum'], 'olusturuldu')
        written = [path for path in (self.vault / 'tasks').glob('web-gorevi-*.md')]
        self.assertEqual(len(written), 1)
        self.assertIn(KEY, written[0].read_text(encoding='utf-8'))


class PreferenceOnTest(InstalledVault):
    """With secret_filter on, every covered writer behaves outside exactly as inside: the
    existing masking or rejection, never the outside refusal."""
    SETTINGS = (('preferences', '--secret-filter', 'on'),)

    def both(self, make, *args):
        """Run one request from inside and from outside; return what each did, names folded."""
        outcomes = {}
        for name, cwd in (('inside', self.vault), ('outside', self.repo)):
            argv = [part(name) if callable(part) else part for part in args]
            code, result, _ = self.run_cli(cwd, *argv, payload=make(name))
            result = {key: result.get(key) for key in
                      ('status', 'error', 'message', 'secrets_redacted', 'redacted', 'steps')}
            outcomes[name] = (code, json.dumps(result, sort_keys=True).replace(name, 'X'))
        self.assertEqual(outcomes['inside'], outcomes['outside'])
        self.assertNotIn('OutsideSecretRefused', outcomes['outside'][1])
        return outcomes['outside']

    def test_one_preference_snapshot_decides_the_whole_invocation(self):
        # The preference is turned off after the outside command took its snapshot (on):
        # the writer still masks; it never reads "off" halfway and writes the key.
        real = beyin_v3_sync.read_preferences
        with patch.object(beyin_v3_sync, 'read_preferences', lambda root: dict(real(root), secret_filter=False)):
            result, code = self.main('note-create', request=note(source='notes/snapshot.md', text='Deploy ' + KEY))
        self.assertEqual(code, 0, result)
        self.assertNotIn(KEY, self.content('notes/snapshot.md'))

    def test_note_create_masks(self):
        code, text = self.both(lambda n: {'source': f'notes/{n}.md', 'text': 'Deploy ' + KEY,
                                          'metadata': {'title': 'Kur ' + KEY,
                                                       'facts': {'password': ['hunter2hunter2']}}}, 'note-create')
        self.assertEqual(code, 0)
        for name in ('inside', 'outside'):
            written = (self.vault / f'notes/{name}.md').read_text(encoding='utf-8')
            self.assertNotIn(KEY, written)
            self.assertNotIn('hunter2hunter2', written)

    def test_note_edit_rejects(self):
        # Bytes, not text mode: on Windows write_text turns the newline into CRLF, the hash no
        # longer matched and both runs ended in a conflict (exit 2) instead of the rejection.
        content = b'Plain line.\n'
        for name in ('inside', 'outside'):
            (self.vault / f'notes/edit-{name}.md').write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        code, text = self.both(lambda n: {'source': f'notes/edit-{n}.md', 'expected_sha256': sha,
                                          'edits': [{'old': 'Plain line.', 'new': 'Plain ' + KEY}]}, 'note-edit')
        # The message proves the existing rejection; a setup failure (conflict, usage) cannot pass.
        self.assertIn('secret_filter rejected', text)
        self.assertEqual(code, 1)
        for name in ('inside', 'outside'):
            self.assertEqual((self.vault / f'notes/edit-{name}.md').read_bytes(), content)

    def test_task_create_and_update_mask(self):
        code, text = self.both(lambda n: {'source': f'tasks/{n}.md', 'text': 'Anahtar ' + KEY,
                                          'metadata': {'id': 'pref-' + n, 'title': 'Kur', 'status': 'active',
                                                       'owner': 'Synthetic Owner'}}, 'task-create')
        self.assertEqual(code, 0)
        code, text = self.both(lambda n: {'id': 'pref-' + n, 'expected_revision': 1,
                                          'changes': {'next_action': 'Sonra ' + KEY}}, 'task-update')
        self.assertEqual(code, 0, text)
        for name in ('inside', 'outside'):
            self.assertNotIn(KEY, (self.vault / f'tasks/{name}.md').read_text(encoding='utf-8'))

    def test_receipt_masks(self):
        code, text = self.both(lambda n: None, 'receipt', '--harness', 'codex', '--event-id', lambda n: 'pref-r-' + n,
                               '--summary', 'Bitti ' + KEY, '--ref', REF)
        self.assertEqual(code, 0, text)
        self.assertIn('"secrets_redacted": 1', text)

    def test_checkpoint_receipt_masks(self):
        code, text = self.both(lambda n: {'receipt': {'event_id': 'pref-c-' + n, 'summary': 'Bitti ' + KEY,
                                                      'refs': [REF]}},
                               'checkpoint', '--harness', 'codex')
        self.assertEqual(code, 0, text)
        self.assertIn('"receipt": "succeeded"', text)  # checkpoint exits 0 even when a step fails.

    def test_chat_trace_write_rejects(self):
        code, text = self.both(lambda n: None, 'chat-trace', 'write', '--harness', 'codex',
                               '--session', lambda n: ('0123456789abcdef0123456' + ('a' if n == 'inside' else 'b')),
                               '--text', 'Konustuk ' + KEY)
        self.assertIn('secret_filter rejected', text)  # Not a setup error such as a bad session id.
        self.assertEqual(code, 1, text)

    def test_mutation_queue_enqueue_is_accepted(self):
        code, text = self.both(lambda n: {'action': 'note_create', 'source': f'notes/queued-{n}.md',
                                          'payload': {'text': 'Kuyruk ' + KEY}}, 'mutation-queue', '--enqueue')
        self.assertEqual(code, 0, text)


class PartialRuntimeTest(unittest.TestCase):
    """A CLI copied without the runtime modules (as the bridge-only and read-only checkout tests
    model) cannot screen a request: an outside covered write is refused, never let through."""

    def test_missing_detector_refuses_outside_and_leaves_inside_as_before(self):
        with ScratchDirectory() as tmp:
            root = Path(tmp).resolve()
            vault, state, repo, scripts = root / 'vault', root / 'state', root / 'repo', root / 'only-cli'
            for folder in (vault, repo, scripts):
                folder.mkdir()
            shutil.copyfile(ROOT / 'scripts/beyin_v3.py', scripts / 'beyin_v3_cli.py')
            env = isolated_env(root / 'home')
            request = {'source': 'notes/partial.md', 'text': 'Temiz metin.'}
            args = ['--vault', vault, '--state', state, 'note-create']
            done = run_python(scripts / 'beyin_v3_cli.py', args, repo, env, payload=request)
            self.assertEqual(done.returncode, 1)
            error = json.loads(done.stderr.decode('utf-8'))
            self.assertEqual(error['error'], 'OutsideSecretRefused')
            self.assertIn('beyin_v3_secrets.py) is missing', error['message'])
            # Inside the vault the check does not run: the command fails as it always did here.
            done = run_python(scripts / 'beyin_v3_cli.py', args, vault, env, payload=request)
            self.assertEqual(done.returncode, 1)
            self.assertNotIn('OutsideSecretRefused', done.stderr.decode('utf-8'))
            self.assertFalse((vault / 'notes/partial.md').exists())
            self.assertFalse(state.exists())
            for argv, payload, stream in (
                    (['note-edit'], {'source': 'notes/partial.md', 'expected_sha256': None, 'content': 'x'}, 'stdout'),
                    (['receipt', '--event-id', 'partial-r1', '--summary', 'Temiz.', '--ref', 'notes/a.md'], None, 'stderr')):
                with self.subTest(command=argv[0]):
                    done = run_python(scripts / 'beyin_v3_cli.py', ['--vault', vault, '--state', state, *argv],
                                      repo, env, payload=payload)
                    self.assertEqual(done.returncode, 1)
                    error = json.loads(getattr(done, stream).decode('utf-8'))
                    self.assertEqual(error['error'], 'OutsideSecretRefused', error)
                    self.assertIn('is missing', error['message'])
            self.assertFalse(state.exists())


class DecisionTest(unittest.TestCase):
    def test_every_command_is_declared_covered_or_not(self):
        commands = set(cli.parser()._subparsers._group_actions[0].choices)
        covered = set(cli.OUTSIDE_SECRET_COMMANDS)
        self.assertEqual(covered & NOT_COVERED, set())
        self.assertEqual(commands - covered, NOT_COVERED,
                         'decide whether a new command is covered by the outside secret refusal')

    def test_outside_is_decided_by_folder_identity(self):
        with ScratchDirectory() as tmp:
            root = Path(tmp).resolve()
            vault = root / 'vault'
            (vault / 'notes').mkdir(parents=True)
            cases = [(vault, False), (vault / 'notes', False), (root, True)]
            link = root / 'link'
            try:
                link.symlink_to(vault, target_is_directory=True)
                cases.append((link / 'notes', False))
            except (OSError, NotImplementedError):
                pass
            for cwd, outside in cases:
                with self.subTest(cwd=cwd), patch.object(Path, 'cwd', return_value=cwd):
                    self.assertIs(cli.outside_vault(vault), outside)
            with patch.object(Path, 'cwd', side_effect=FileNotFoundError):
                self.assertIs(cli.outside_vault(vault), True)

    def test_secret_field_names_the_field_never_the_value(self):
        with ScratchDirectory() as state:
            self.assertIsNone(secrets.secret_field({'text': 'temiz', 'tags': ['a']}, state, ''))
            self.assertEqual(secrets.secret_field({'metadata': {'tags': ['a', KEY]}}, state, ''),
                             'metadata.tags[1]')
            # A secret used as an object key is named by its parent, never spelled out.
            self.assertEqual(secrets.secret_field({'metadata': {KEY: 'x'}}, state, ''),
                             'metadata (an object key)')
            self.assertEqual(secrets.secret_field({KEY: 'x'}, state, ''), 'the request (an object key)')
            # A metadata pair is read the way it lands in front matter.
            self.assertEqual(secrets.secret_field({'metadata': {'password': 'hunter2hunter2'}}, state, ''),
                             'metadata.password')
            # A literal from secret-patterns.txt counts like a built-in pattern.
            Path(state, 'secret-patterns.txt').write_text('kurum-ici-deger-77\n', encoding='utf-8')
            self.assertEqual(secrets.secret_field(['x', 'not kurum-ici-deger-77'], state, 'refs'), 'refs[1]')
            self.assertEqual(sorted(os.listdir(state)), ['secret-patterns.txt'])


if __name__ == '__main__':
    unittest.main()
