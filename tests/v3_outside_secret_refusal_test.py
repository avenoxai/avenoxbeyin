"""A write run from outside the vault that carries a secret is refused, never masked.

The secret_filter preference is off in every profile, but the global bridge and the Stop
reminder ask agents working in other repositories to save notes, tasks and receipts. Such a
request is refused before anything is journaled, queued or written when any caller-supplied
string in it holds a recognized secret. Nothing is masked, so what is stored always equals what
was asked. Inside the vault, and with the preference on, behaviour is unchanged.
All keys below are synthetic.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, run_python, snapshot

KEY = 'AKIA' + 'SYNTHETICKEY0042'
ENV_LINE = 'AWS_SECRET_ACCESS_KEY=' + 'Synthetic0nlyValue' * 2

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_secrets as secrets  # noqa: E402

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


def tree(root):
    """File hashes plus the folder list, so a created empty folder also counts as a change."""
    root = Path(root)
    return snapshot(root), sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_dir())


class OutsideSecretRefusalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory()
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        cls.vault.mkdir()
        cls.env = isolated_env(root / 'home')
        installed = install_here(cls.vault, cls.state, cls.env)
        if installed.returncode:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))
        # An ordinary project folder next to the vault, as the global bridge sees it.
        cls.repo = root / 'repo'
        cls.repo.mkdir()
        (cls.repo / '.env').write_text(ENV_LINE + '\n', encoding='utf-8')
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / 'notes/reference.md').write_text('Synthetic reference.\n', encoding='utf-8')
        for args in (('sync',), ('chat-trace', 'on'), ('mutation-queue', '--enable')):
            code, _, err = cls.run_cli(cls.vault, *args)
            if code:
                raise AssertionError(err)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def run_cli(cls, cwd, *args, payload=None, env=None):
        done = run_here(cls.vault / 'beyin.py', list(args), cwd, env or cls.env, payload=payload)
        stdout, stderr = done.stdout.decode('utf-8'), done.stderr.decode('utf-8')
        text = stdout if stdout.strip() else stderr
        try:
            result = json.loads(text) if text.strip() else {}
        except ValueError:
            result = {'raw': text}
        return done.returncode, result, stderr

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
        done = run_here(self.vault / 'beyin.py', ['preferences', '--human'], self.repo, self.env)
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
        done = run_here(self.vault / 'beyin.py', ['note-create', '--human'], self.repo, self.env,
                        payload={'source': 'notes/outside-human.md', 'text': 'Deploy ' + KEY})
        self.assertEqual(done.returncode, 1)
        output = (done.stdout + done.stderr).decode('utf-8')
        self.assertIn('text', output)
        self.assertNotIn(KEY, output)
        self.assertFalse((self.vault / 'notes/outside-human.md').exists())

    # note-create -----------------------------------------------------------------------
    def test_note_create_with_a_key_is_refused_from_outside(self):
        self.assert_refused('text', 'note-create', payload={
            'source': 'notes/outside-body.md', 'text': 'Deploy notu: ' + KEY})
        self.assert_refused('metadata.tags[0]', 'note-create', payload={
            'source': 'notes/outside-tag.md', 'text': 'Temiz govde.', 'metadata': {'tags': [KEY]}})
        self.assert_refused('metadata.title', 'note-create', payload={
            'source': 'notes/outside-title.md', 'text': 'Temiz govde.', 'metadata': {'title': 'Kur ' + KEY}})
        self.assert_refused('text', 'note-create', payload={
            'source': 'notes/outside-env.md', 'text': 'Ortam:\n' + ENV_LINE + '\n'})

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

    # note-edit -------------------------------------------------------------------------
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

    # homepage-create -------------------------------------------------------------------
    def test_homepage_create_with_a_key_in_the_title_is_refused_from_outside(self):
        self.assert_refused('title', 'homepage-create', payload={
            'source': 'Workspace.md', 'expected_sha256': None, 'title': 'Ana sayfa ' + KEY,
            'selections': []})

    # task-create / task-update ---------------------------------------------------------
    def test_task_create_and_update_with_a_key_are_refused_from_outside(self):
        task = {'source': 'tasks/outside-task.md', 'text': 'Kurulum.',
                'metadata': {'id': 'outside-task', 'title': 'Kurulum', 'status': 'active', 'owner': 'Synthetic Owner'}}
        self.assert_refused('text', 'task-create', payload=dict(task, text='Anahtar: ' + KEY))
        self.assert_refused('metadata.owner', 'task-create',
                            payload=dict(task, metadata=dict(task['metadata'], owner=KEY)))
        created = self.assert_written(self.repo, 'task-create', payload=task)
        update = {'id': 'outside-task', 'expected_revision': created['revision']}
        self.assert_refused('changes.next_action', 'task-update',
                            payload=dict(update, changes={'next_action': 'Sonra ' + KEY}))
        self.assert_refused('changes.title', 'task-update', payload=dict(update, changes={'title': KEY}))
        self.assert_written(self.vault, 'task-update', payload=dict(update, changes={'next_action': 'Sonra ' + KEY}))
        self.assertIn(KEY, (self.vault / 'tasks/outside-task.md').read_text(encoding='utf-8'))

    # receipt ---------------------------------------------------------------------------
    def test_receipt_with_a_key_is_refused_from_outside(self):
        base = ('receipt', '--harness', 'codex', '--ref', 'notes/reference.md')
        self.assert_refused('--summary', *base, '--event-id', 'outside-r1', '--summary', 'Bitti ' + KEY)
        self.assert_refused('--event-id', *base, '--event-id', KEY, '--summary', 'Temiz ozet.')
        self.assert_refused('--link[0]', *base, '--event-id', 'outside-r2', '--summary', 'Temiz ozet.',
                            '--link', 'https://example.com/pr?token=' + KEY)
        summary = self.repo / 'summary.txt'
        summary.write_text('Ozet\n' + ENV_LINE + '\n', encoding='utf-8')
        self.assert_refused('--summary-file', *base, '--event-id', 'outside-r3', '--summary-file', summary)
        self.assert_refused('links[0]', 'receipt', payload={
            'event_id': 'outside-r4', 'summary': 'Temiz ozet.', 'refs': ['notes/reference.md'],
            'links': ['https://example.com/?k=' + KEY]})
        result = self.assert_written(self.vault, *base, '--event-id', 'inside-r1', '--summary', 'Bitti ' + KEY)
        self.assertIn(KEY, (self.vault / result['source']).read_text(encoding='utf-8'))

    def test_an_inside_receipt_retried_exactly_from_outside_is_unchanged(self):
        args = ('receipt', '--harness', 'codex', '--event-id', 'retry-r1',
                '--summary', 'Temiz ozet, AKIA biçimi anlatıldı.', '--ref', 'notes/reference.md')
        first = self.assert_written(self.vault, *args)
        path = self.vault / first['source']
        written = path.read_bytes()
        again = self.assert_written(self.repo, *args)
        self.assertEqual(again['source'], first['source'])
        self.assertEqual(path.read_bytes(), written)

    # checkpoint ------------------------------------------------------------------------
    def test_checkpoint_with_a_key_is_refused_from_outside(self):
        receipt = {'event_id': 'checkpoint-r1', 'summary': 'Bitti ' + KEY, 'refs': ['notes/reference.md']}
        self.assert_refused('receipt.summary', 'checkpoint', '--harness', 'codex', payload={'receipt': receipt})
        self.assert_refused('card.body', 'checkpoint', '--harness', 'codex', payload={
            'card': {'label': 'Oturum', 'body': 'Anahtar ' + KEY}})
        self.assert_refused('receipt.event_id', 'checkpoint', '--harness', 'codex', payload={
            'receipt': dict(receipt, event_id=KEY, summary='Temiz ozet.')})
        result = self.assert_written(self.vault, 'checkpoint', '--harness', 'codex', payload={'receipt': receipt})
        self.assertEqual(result['steps']['receipt'], 'succeeded', result)

    # chat-trace ------------------------------------------------------------------------
    def test_chat_trace_write_with_a_key_is_refused_from_outside(self):
        session = '0123456789abcdef01234567'
        args = ('chat-trace', 'write', '--harness', 'codex', '--session', session)
        self.assert_refused('--text', *args, '--text', 'Konustuk: ' + KEY)
        trace = self.repo / 'trace.txt'
        trace.write_text('Konustuk: ' + KEY + '\n', encoding='utf-8')
        self.assert_refused('--file', *args, '--file', str(trace))
        self.assert_written(self.vault, *args, '--text', 'Konustuk: ' + KEY)

    def test_chat_trace_file_with_a_bom_from_outside_leaves_no_bom_in_the_note(self):
        trace = self.repo / 'bom.txt'
        trace.write_bytes(b'\xef\xbb\xbf' + 'Dışarıdan BOM özeti.'.encode('utf-8'))
        self.assert_written(self.repo, 'chat-trace', 'write', '--harness', 'codex', '--session',
                            '0123456789abcdef01234599', '--file', str(trace))
        written = [text for path in self.vault.rglob('*.md')
                   if 'Dışarıdan BOM özeti.' in (text := path.read_text(encoding='utf-8'))]
        self.assertTrue(written)
        self.assertNotIn('\ufeff', ''.join(written))

    # mutation-queue --enqueue -----------------------------------------------------------
    def test_mutation_queue_enqueue_with_a_key_is_refused_from_outside(self):
        item = {'action': 'note_create', 'source': 'notes/queued.md',
                'payload': {'text': 'Kuyruk ' + KEY}}
        self.assert_refused('payload.text', 'mutation-queue', '--enqueue', payload=item)
        clean = dict(item, payload={'text': 'Temiz kuyruk.', 'metadata': {'tags': [KEY]}})
        self.assert_refused('payload.metadata.tags[0]', 'mutation-queue', '--enqueue', payload=clean)
        self.assert_refused('mutation_id', 'mutation-queue', '--enqueue',
                            payload=dict(item, payload={'text': 'Temiz.'}, mutation_id=KEY))
        result = self.assert_written(self.vault, 'mutation-queue', '--enqueue', payload=item)
        self.assertEqual(result.get('status'), 'pending', result)
        # Reads of the queue from outside are not requests and are not touched.
        self.assert_written(self.repo, 'mutation-queue', '--list')

    # agent session variables do not change the decision ----------------------------------
    def test_refusal_holds_with_agent_session_variables(self):
        env = dict(self.env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        self.assert_refused('text', 'note-create', env=env, payload={
            'source': 'notes/outside-env-vars.md', 'text': 'Deploy notu: ' + KEY})

    def test_a_note_about_key_formats_is_not_refused(self):
        result = self.assert_written(self.repo, 'note-create', payload={
            'source': 'notes/key-formats.md',
            'text': 'AWS anahtarı AKIA ile başlar; GITHUB_TOKEN ortam değişkeninden okunur.'})
        self.assertEqual(result['secrets_redacted'], 0)

    def test_a_status_word_the_filter_keeps_is_not_refused_at_the_start_or_end_of_a_text(self):
        for index, text in enumerate(('Parola: değişti', 'Şifre: gerekli\nModem salonda', 'Şifre: değiştirilmedi.')):
            with self.subTest(text=text):
                source = f'notes/status-{index}.md'
                self.assert_written(self.repo, 'note-create', payload={'source': source, 'text': text})
                self.assertIn(text, (self.vault / source).read_text(encoding='utf-8'))
        self.assert_refused('metadata.facts.Şifre', 'note-create', payload={
            'source': 'notes/status-fact.md', 'text': 'Temiz.', 'metadata': {'facts': {'Şifre': 'değiştirilmedi.'}}})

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
        self.assert_refused('text', 'note-create', payload={
            'source': 'notes/half-masked.md', 'text': 'Şifre: [REDACTED]Synthetic0nlyValue\nModem salonda\n'})

    def test_a_secret_behind_a_literal_backslash_n_or_an_outer_label_is_refused(self):
        # A shell keeps "...\\n..." as a backslash and an n; the receipt stored the second value in clear.
        for index, text in enumerate(('Kullanım: token: 12.500.000\\nŞifre: Synthetic0nlyValue',
                                      'Şifre: [REDACTED]\\nParola: Synthetic0nlyValue',
                                      'Token (panel): **Şifre:** Synthetic0nlyValue')):
            with self.subTest(text=text):
                self.assert_refused('--summary', 'receipt', '--event-id', f'gizli-{index}', '--harness', 'claude',
                                    '--summary', text, '--ref', 'notes/reference.md')

    def test_a_place_or_a_usage_count_beside_a_label_is_written(self):
        text = ('Kullanıcı adı ve şifre: bkz [[hesaplar-2026]]\nKullanıcı adı / şifre: admin 192.168.1.100\n'
                'Token (giriş/çıkış): 48.213/12.500\nEski satır\n')
        self.assert_written(self.repo, 'note-create', payload={'source': 'notes/yerler.md', 'text': text})
        digest = self.assert_written(self.vault, 'note-read', 'notes/yerler.md')['sha256']
        self.assert_written(self.repo, 'note-edit', payload={
            'source': 'notes/yerler.md', 'expected_sha256': digest, 'edits': [{'old': 'Eski', 'new': 'Yeni'}]})
        self.assertIn(text.replace('Eski', 'Yeni'), (self.vault / 'notes/yerler.md').read_text(encoding='utf-8'))


    # review round 1 --------------------------------------------------------------------
    def test_a_pretty_printed_facts_list_is_read_like_the_metadata_filter(self):
        # The existing facts filter reads `password: "..."` for a list element; so does the check.
        request = self.repo / 'facts.json'
        request.write_text(json.dumps({'source': 'notes/outside-facts.md', 'text': 'Temiz.',
                                       'metadata': {'facts': {'password': ['hunter2hunter2']}}}, indent=2),
                           encoding='utf-8')
        self.assert_refused('metadata.facts.password[0]', 'note-create', '--file', request)

    def test_an_input_file_is_read_once(self):
        request = self.repo / 'once.json'
        request.write_text(json.dumps({'source': 'notes/read-once.md', 'text': 'Temiz.'}), encoding='utf-8')
        argv = ['--vault', str(self.vault), '--state', str(self.state), 'note-create', '--file', str(request)]
        self.assertTrue(cli.outside_vault(self.vault))  # The suite runs from the checkout.
        with patch.object(cli, 'read_json', wraps=cli.read_json) as reader:
            result, code = cli.main(argv, return_result=True)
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
            result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'receipt',
                                     '--event-id', 'read-once-r1', '--summary-file', str(summary),
                                     '--ref', 'notes/reference.md'], return_result=True)
        self.assertEqual(code, 0, result)
        self.assertEqual(len(opened), 1)

    def test_a_key_in_an_input_file_name_is_refused_by_option_name(self):
        named = self.repo / (KEY + '.json')
        named.write_text(json.dumps({'source': 'notes/named.md', 'text': 'Temiz.'}), encoding='utf-8')
        self.assert_refused('--file', 'note-create', '--file', named)
        self.assert_refused('--file', 'note-create', '--file', self.repo / ('missing-' + KEY + '.json'))
        self.assert_refused('--summary-file', 'receipt', '--event-id', 'named-r1', '--ref', 'notes/reference.md',
                            '--summary-file', self.repo / ('missing-' + KEY + '.txt'))

    def test_reads_previews_and_queue_review_are_not_checked(self):
        for args in (('mutation-queue', '--retry', KEY), ('mutation-queue', '--dismiss', KEY)):
            with self.subTest(args=args):
                outside, inside = self.run_cli(self.repo, *args), self.run_cli(self.vault, *args)
                self.assertNotEqual(outside[1].get('error'), 'OutsideSecretRefused', outside)
                self.assertEqual((outside[0], outside[1].get('error')), (inside[0], inside[1].get('error')))
        code, result, err = self.run_cli(self.repo, 'checkpoint', '--dry-run', '--harness', 'codex', payload={
            'receipt': {'event_id': 'preview-r1', 'summary': 'Bitti ' + KEY, 'refs': ['notes/reference.md']}})
        self.assertEqual(code, 0, (result, err))
        self.assert_written(self.repo, 'chat-trace', 'status')

    def test_embedded_refusal_leaves_the_callers_stdin_alone(self):
        import io
        stream = io.StringIO(json.dumps({'source': 'notes/embedded.md', 'text': 'Deploy ' + KEY}))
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

    # review round 2 --------------------------------------------------------------------
    def test_a_numeric_fact_is_read_in_its_field(self):
        self.assert_refused('metadata.facts.password', 'note-create', payload={
            'source': 'notes/numeric-fact.md', 'text': 'Temiz.', 'metadata': {'facts': {'password': 123456789}}})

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
        import io
        cases = (
            ('note-create', {'source': 'notes/backstop.md', 'text': 'Deploy ' + KEY}, 'notes/backstop.md'),
            ('task-create', {'source': 'tasks/backstop.md', 'text': 'Temiz.',
                             'metadata': {'id': 'backstop-task', 'title': 'Kur ' + KEY, 'status': 'active',
                                          'owner': 'Synthetic Owner'}}, 'tasks/backstop.md'),
            ('receipt', {'event_id': 'backstop-r1', 'summary': 'Bitti ' + KEY, 'refs': ['notes/reference.md']}, None))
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
            done = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', state, 'note-create'],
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
        import beyin_v3_web as web
        self.assertTrue(cli.outside_vault(self.vault))
        core = web.Core(self.vault, self.state, cli)
        created = core.create_task({'baslik': 'Web gorevi', 'sorumlu': 'Synthetic Owner',
                                    'aciklama': 'Anahtar ' + KEY})
        self.assertEqual(created['durum'], 'olusturuldu')
        written = [path for path in (self.vault / 'tasks').glob('web-gorevi-*.md')]
        self.assertEqual(len(written), 1)
        self.assertIn(KEY, written[0].read_text(encoding='utf-8'))


class PreferenceOnTest(unittest.TestCase):
    """With secret_filter on, every covered writer behaves outside exactly as inside: the
    existing masking or rejection, never the outside refusal."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = ScratchDirectory()
        root = Path(cls.tmp.name).resolve()
        cls.vault, cls.state, cls.repo = root / 'vault', root / 'state', root / 'repo'
        cls.vault.mkdir()
        cls.repo.mkdir()
        cls.env = isolated_env(root / 'home')
        if install_here(cls.vault, cls.state, cls.env).returncode:
            raise AssertionError('install failed')
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / 'notes/reference.md').write_text('Synthetic reference.\n', encoding='utf-8')
        for args in (('sync',), ('chat-trace', 'on'), ('mutation-queue', '--enable'),
                     ('preferences', '--secret-filter', 'on')):
            done = run_here(cls.vault / 'beyin.py', list(args), cls.vault, cls.env)
            if done.returncode:
                raise AssertionError(done.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def both(self, make, *args):
        """Run one request from inside and from outside; return what each did, names folded."""
        outcomes = {}
        for name, cwd in (('inside', self.vault), ('outside', self.repo)):
            request = make(name)
            argv = [part(name) if callable(part) else part for part in args]
            done = run_here(self.vault / 'beyin.py', argv, cwd, self.env, payload=request)
            text = (done.stdout if done.stdout.strip() else done.stderr).decode('utf-8')
            result = json.loads(text)
            result = {key: result.get(key) for key in
                      ('status', 'error', 'message', 'secrets_redacted', 'redacted', 'steps')}
            outcomes[name] = (done.returncode, json.dumps(result, sort_keys=True).replace(name, 'X'))
        self.assertEqual(outcomes['inside'], outcomes['outside'])
        self.assertNotIn('OutsideSecretRefused', outcomes['outside'][1])
        return outcomes['outside']

    def test_one_preference_snapshot_decides_the_whole_invocation(self):
        # The preference is turned off after the outside command took its snapshot (on):
        # the writer still masks; it never reads "off" halfway and writes the key.
        import beyin_v3_sync
        real = beyin_v3_sync.read_preferences
        argv = ['--vault', str(self.vault), '--state', str(self.state), 'note-create']
        self.assertTrue(cli.outside_vault(self.vault))
        import io
        request = json.dumps({'source': 'notes/snapshot.md', 'text': 'Deploy ' + KEY})
        with patch.object(beyin_v3_sync, 'read_preferences', lambda root: dict(real(root), secret_filter=False)), \
                patch('sys.stdin', io.StringIO(request)):
            result, code = cli.main(argv, return_result=True)
        self.assertEqual(code, 0, result)
        self.assertNotIn(KEY, (self.vault / 'notes/snapshot.md').read_text(encoding='utf-8'))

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
        import hashlib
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
                               '--summary', 'Bitti ' + KEY, '--ref', 'notes/reference.md')
        self.assertEqual(code, 0, text)
        self.assertIn('"secrets_redacted": 1', text)

    def test_checkpoint_receipt_masks(self):
        code, text = self.both(lambda n: {'receipt': {'event_id': 'pref-c-' + n, 'summary': 'Bitti ' + KEY,
                                                      'refs': ['notes/reference.md']}},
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


class FirstCommandTest(unittest.TestCase):
    """The check needs no index: the first command after install is refused just the same."""

    def test_refused_before_any_index_exists(self):
        with ScratchDirectory() as tmp:
            root = Path(tmp).resolve()
            vault, state, repo = root / 'vault', root / 'state', root / 'repo'
            vault.mkdir()
            repo.mkdir()
            env = isolated_env(root / 'home')
            self.assertEqual(install_here(vault, state, env).returncode, 0)
            before = tree(vault), tree(state)
            done = run_here(vault / 'beyin.py', ['mutation-queue', '--enqueue'], repo, env, payload={
                'action': 'note_create', 'source': 'notes/first.md', 'payload': {'text': 'Ilk ' + KEY}})
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn('OutsideSecretRefused', done.stderr.decode('utf-8'))
            done = run_here(vault / 'beyin.py', ['note-create'], repo, env, payload={
                'source': 'notes/first.md', 'text': 'Ilk ' + KEY})
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertEqual((tree(vault), tree(state)), before)


class PartialRuntimeTest(unittest.TestCase):
    """A CLI copied without the runtime modules (as the bridge-only and read-only checkout tests
    model) cannot screen a request: an outside covered write is refused, never let through."""

    def test_missing_detector_refuses_outside_and_leaves_inside_as_before(self):
        import shutil
        with ScratchDirectory() as tmp:
            root = Path(tmp).resolve()
            vault, state, repo, scripts = root / 'vault', root / 'state', root / 'repo', root / 'only-cli'
            for folder in (vault, repo, scripts):
                folder.mkdir()
            shutil.copyfile(ROOT / 'scripts/beyin_v3.py', scripts / 'beyin_v3_cli.py')
            env = isolated_env(root / 'home')
            request = {'source': 'notes/partial.md', 'text': 'Temiz metin.'}
            args = ['--vault', vault, '--state', state, 'note-create']
            done = run_here(scripts / 'beyin_v3_cli.py', args, repo, env, payload=request)
            self.assertEqual(done.returncode, 1)
            error = json.loads(done.stderr.decode('utf-8'))
            self.assertEqual(error['error'], 'OutsideSecretRefused')
            self.assertIn('beyin_v3_secrets.py) is missing', error['message'])
            # Inside the vault the check does not run: the command fails as it always did here.
            done = run_here(scripts / 'beyin_v3_cli.py', args, vault, env, payload=request)
            self.assertEqual(done.returncode, 1)
            self.assertNotIn('OutsideSecretRefused', done.stderr.decode('utf-8'))
            self.assertFalse((vault / 'notes/partial.md').exists())
            self.assertFalse(state.exists())
            for argv, payload, stream in (
                    (['note-edit'], {'source': 'notes/partial.md', 'expected_sha256': None, 'content': 'x'}, 'stdout'),
                    (['receipt', '--event-id', 'partial-r1', '--summary', 'Temiz.', '--ref', 'notes/a.md'], None, 'stderr')):
                with self.subTest(command=argv[0]):
                    done = run_here(scripts / 'beyin_v3_cli.py', ['--vault', vault, '--state', state, *argv],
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
            # A secret key holding a nested mapping inherits the key name unless the child names one too.
            self.assertEqual(secrets.secret_field({'metadata': {'api_key': {'prod': 'SyntheticSecretKey12345'}}}, state, ''),
                             'metadata.api_key.prod')
            self.assertEqual(secrets.secret_field({'metadata': {'api_key': {'env': {'prod': 'SyntheticSecretKey12345'}}}}, state, ''),
                             'metadata.api_key.env.prod')
            self.assertIsNone(secrets.secret_field({'metadata': {'api_key': {'note': 'bir not'}}}, state, ''))
            self.assertIsNone(secrets.secret_field({'metadata': {'api_key': {'token': '1.500.000'}}}, state, ''))
            # What people write about a key is no key: its date, owner, length, model and place.
            for about in ({'son_degisim': '2026-12-29'}, {'sorumlu': 'mehmet.kaya'}, {'cikti': 20480000},
                          {'sonraki': '2027-03-01T09:00:00'}, {'model': 'gpt-6.2-sol'}, {'yeri': '1Password kasası'},
                          {'gecmis': ['2025-01-01', '2026-01-01']}):
                for name in ('parola', 'token', 'api_key', 'wifi_sifresi'):
                    self.assertIsNone(secrets.secret_field({'facts': {name: about}}, state, ''), (name, about))
            self.assertEqual(secrets.secret_field({'facts': {'api_key': {'prod': ['SyntheticSecretKey12345']}}}, state, ''),
                             'facts.api_key.prod[0]')
            # A literal from secret-patterns.txt counts like a built-in pattern.
            Path(state, 'secret-patterns.txt').write_text('kurum-ici-deger-77\n', encoding='utf-8')
            self.assertEqual(secrets.secret_field(['x', 'not kurum-ici-deger-77'], state, 'refs'), 'refs[1]')
            self.assertEqual(sorted(os.listdir(state)), ['secret-patterns.txt'])


if __name__ == '__main__':
    unittest.main()
