"""A correction said only in chat reaches the next session as a count when no rule file changed (#406, #463).

One turn of each kind runs in a process of its own, the others in this one.
"""
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from v3_in_process import as_text, run_here
from v3_package_helpers import ROOT, inherited_env, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_sync import SyncEngine

CORRECTION = 'Hayır, yanlış anladın: en fazla üç satır yaz'

def receipt_session(raw):
    return hashlib.sha256(raw.encode()).hexdigest()[:24]

class CorrectionCueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.state = Path(self.temp.name) / 'state'
        self.cues = self.state / 'correction-cues'
        (self.vault / 'Companion').mkdir(parents=True)
        (self.vault / 'Companion/Kurallar.md').write_bytes(b'# Kurallar\n\n- first rule\n')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/other.md').write_bytes(b'# Other\n\nfirst body\n')
        SyncEngine(self.vault, self.state).sync()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'CODEX_THREAD_ID',
                     'BEYIN_V3_NO_RECEIPT_REMINDER', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SESSION_ATTENDED'):
            self.env.pop(name, None)
        self.events = 0

    def beyin(self, script, *args, env=None, payload=None, start=run_here):
        done = as_text(start(script, ['--vault', self.vault, '--state', self.state, *args], self.vault,
                             dict(self.env, **(env or {})), payload=payload))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def hook(self, event, session, prompt='', harness='claude', env=None, start=run_here, **extra):
        self.events += 1
        payload = dict({'hook_event_name': event, 'session_id': session, 'event_id': f'e{self.events}',
                        'cwd': str(self.vault), 'prompt': prompt}, **extra)
        shown = self.beyin(SCRIPTS / 'beyin_v3_hook.py', '--harness', harness, env=env, payload=payload, start=start)
        return json.loads(shown or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')

    def say(self, session, prompt=CORRECTION, **options):
        self.hook('UserPromptSubmit', session, prompt, **options)

    def opening(self, session='session-z', **options):
        return self.hook('SessionStart', session, **options)

    def note_edit(self, source, old, new, session, **options):
        digest = hashlib.sha256((self.vault / source).read_bytes()).hexdigest()
        self.beyin(ROOT / 'scripts/beyin_v3.py', 'note-edit', '--file', '-', env={'CLAUDE_CODE_SESSION_ID': session},
                   payload={'source': source, 'expected_sha256': digest, 'edits': [{'old': old, 'new': new}]},
                   **options)

    def cue_file(self, session, harness='claude'):
        return self.cues / f'{harness}-{receipt_session(session)}.json'

    def notice(self, count, latest_session, read='Read it'):
        return (f'Earlier sessions with a possible user correction or preference and no change to Kurallar.md, '
                f'Core.md or Soul.md since: {count} (latest {date.today().isoformat()}, session '
                f'{receipt_session(latest_session)[:8]}). {read} and save what still holds.')

    def test_a_correction_with_no_rule_change_is_named_at_the_next_session_start(self):
        private = self.vault / 'projects/Acquisition-Target/Kurallar.md'
        private.parent.mkdir(parents=True)
        private.write_bytes(b'# Kurallar\n\n- keep it quiet\n')
        self.say('session-a', start=run_python)
        self.assertNotIn(b'Acquisition', self.cue_file('session-a').read_bytes())  # no project name in state
        opening = self.opening('session-b', start=run_python)
        self.assertIn(self.notice(1, 'session-a'), opening)
        self.assertNotIn('satır', opening)
        stored = b''.join(path.read_bytes() for path in self.state.rglob('*') if path.is_file())
        self.assertNotIn('satır'.encode(), stored)
        self.assertNotIn(b'satir', stored)
        self.assertEqual(set(json.loads(self.cue_file('session-a').read_text(encoding='utf-8'))), {'last', 'rules'})

    def test_any_change_to_a_rule_file_after_the_cue_closes_the_session(self):
        rules = self.vault / 'Companion/Kurallar.md'
        project_rules = self.vault / 'projects/x/Kurallar.md'
        project_rules.parent.mkdir(parents=True)
        project_rules.write_bytes(b'# Kurallar\n\n- EUR\n')
        steps = (
            ('note-edit', lambda: self.note_edit('Companion/Kurallar.md', '- first rule',
                                                 '- first rule\n- prices in USD', 'session-c')),
            ('editor Write', lambda: (
                (self.vault / 'Companion/Soul.md').write_bytes(b'# Soul\n\n- short answers\n'),
                self.hook('PostToolUse', 'session-c', tool_name='Write',
                          tool_input={'file_path': str(self.vault / 'Companion/Soul.md'),
                                      'content': '# Soul\n\n- short answers\n'}))),
            ('plain write', lambda: (self.vault / 'Companion/Core.md').write_bytes(b'# Core\n\n- Name: Ada\n')),
            ('project rules', lambda: project_rules.write_bytes(b'# Kurallar\n\n- USD, not EUR\n')),
            ('rule file restored to other bytes', lambda: rules.write_bytes(b'# Kurallar\n\n- first rule\n')),
            ('project rules.md, as the opening reads it', lambda: (
                (self.vault / 'projects/y').mkdir(), (self.vault / 'projects/y/rules.md').write_bytes(b'- USD\n'))),
        )
        for label, change in steps:
            with self.subTest(label):
                self.say('session-c', 'From now on always write prices in USD')
                self.assertIn(self.notice(1, 'session-c'), self.opening())
                change()
                self.assertNotIn('Earlier sessions', self.opening())

    def test_only_human_cue_sessions_with_unchanged_rules_count(self):
        self.say('session-d', 'No, that is wrong.')
        self.note_edit('notes/other.md', 'first body', 'second body', 'session-d', start=run_python)
        self.say('session-f', origin={'kind': 'task-notification'})
        self.say('session-f2', agent_id='agent-1', agent_type='helper')
        self.say('session-h', no_memory=True)
        self.say('session-e', harness='codex', originator='codex_exec')
        self.say('session-e2', env={'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'})
        self.say('session-e3', env={'CLAUDE_CODE_SESSION_ATTENDED': 'false'})
        quiet = {'BEYIN_V3_NO_RECEIPT_REMINDER': '1'}
        self.say('session-g', env=quiet)
        self.say('session-g', '[kaydetme] devam et', env=quiet)
        self.say('session-g', env=quiet)
        self.say('session-g2')
        self.say('session-g2', '[kaydetme]', env={'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'})
        self.say('session-j')
        (self.state / 'chat-trace-backfill.json').write_text(json.dumps(
            {'schema': 1, 'sessions': {receipt_session('session-j'): 'skipped'}}), encoding='utf-8')
        self.say('session-k')
        old = self.cue_file('session-k')
        old.write_text(json.dumps(dict(json.loads(old.read_text(encoding='utf-8')), last=time.time() - 8 * 86400)),
                       encoding='utf-8')
        for name, body in (('claude-' + 'a' * 24, '{"last": Infinity, "rules": []}'),
                           ('claude-' + 'b' * 24, '[1, 2]'), ('claude-' + 'c' * 24, '{"last": "1", "rules": []}'),
                           ('claude-' + 'd' * 24, '{"last": 1, "rules": {}}'), ('claude-' + 'e' * 24, 'not json'),
                           ('claude-' + 'f' * 24, '{"last": 1' + '0' * 400 + ', "rules": "x"}'),
                           ('claude-' + '0' * 24, '[' * 3000)):  # under the size cap: the parser's own limit
            (self.cues / (name + '.json')).write_text(body, encoding='utf-8')
        self.say('session-i', harness='codex')
        self.beyin(ROOT / 'scripts/beyin_v3.py', 'chat-trace', 'on')
        self.assertIn(self.notice(2, 'session-i'), self.opening())  # latest is Codex: no backfill command
        self.say('session-a')
        self.assertFalse(any(self.cue_file(s).exists() for s in ('session-f', 'session-f2', 'session-h', 'session-g',
                                                                   'session-g2', 'session-e2', 'session-e3')))
        self.assertFalse(self.cue_file('session-e', 'codex').exists())
        self.assertTrue(self.cue_file('session-i', 'codex').exists())
        command = f'Read it with beyin.py chat-trace backfill --session {receipt_session("session-a")} --show'
        self.assertIn(self.notice(2, 'session-a', command), self.opening('session-d'))
        self.assertIn(self.notice(3, 'session-a', command), self.opening('session-i'))
        self.assertIn(self.notice(2, 'session-i'), self.opening('session-a'))
        self.assertTrue(old.exists())
        self.assertNotIn('Earlier sessions', self.hook('UserPromptSubmit', 'session-y', 'next task'))

    def test_a_correction_typed_through_remote_control_counts(self):
        remote = {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli', 'CLAUDE_CODE_SESSION_ATTENDED': '0',
                  'CLAUDE_CODE_ENVIRONMENT_KIND': 'bridge'}
        row = lambda entry, text='tamam': json.dumps({'type': 'assistant', 'entrypoint': entry,
                                                      'message': {'content': text}}) + '\n'
        long_row = row('sdk-cli', 'x' * 300_000)
        cases = (('typed', row('cli') + row('remote-control') + '{"type":"mode"}\n', True),
                 ('long history', long_row + row('remote-control'), True),
                 ('half-written last row', row('remote-control') + '{"entrypoint":"sdk', True),
                 ('claude -p', row('sdk-cli'), False),
                 ('resumed by claude -p', row('remote-control') + row('sdk-cli'), False),
                 ('named only in a message', row('sdk-cli', '"entrypoint":"remote-control"'), False),
                 ('no entrypoint', '{"type":"mode"}\n[1]\n', False), ('empty', '', False), ('missing', None, False))
        for index, (label, text, counted) in enumerate(cases):
            with self.subTest(label):
                transcript = self.vault.parent / f'session-{index}.jsonl'
                if text is not None:
                    transcript.write_text(text, encoding='utf-8')
                self.say(f'session-u{index}', env=remote, transcript_path=str(transcript))
                self.assertEqual(self.cue_file(f'session-u{index}').exists(), counted)

    def test_a_correction_typed_through_a_remote_control_server_counts(self):
        # `claude remote-control` hands the hooks a log whose rows say `sdk-cli`, like `claude -p`.
        remote = {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli', 'CLAUDE_CODE_SESSION_ATTENDED': '0',
                  'CLAUDE_CODE_ENVIRONMENT_KIND': 'bridge'}
        def row(kind='assistant', **fields):
            return json.dumps({'type': kind, 'entrypoint': 'sdk-cli', 'message': {'content': 'tamam'}, **fields}) + '\n'
        printed = row('user', promptSource='sdk')
        cases = (('server log', '{0}/remote-control/{0}.jsonl', row(), True),
                 ('server log, half-written', '{0}/remote-control/{0}.jsonl', row() + '{"entry', True),
                 ('server log, no entrypoint', '{0}/remote-control/{0}.jsonl', '{"type":"mode"}\n', True),
                 ('another log in that folder', '{0}/remote-control/other.jsonl', row(), False),
                 ('project folder of that name', 'remote-control/{0}.jsonl', row(), False),
                 ('sub-agent of the session', '{0}/subagents/{0}.jsonl', row(), False),
                 ('claude -p inside', '{0}.jsonl', printed + row(), False))
        for index, (label, name, text, counted) in enumerate(cases):
            with self.subTest(label):
                session = f'session-s{index}'
                transcript = self.vault.parent / 'projects' / name.format(session)
                transcript.parent.mkdir(parents=True, exist_ok=True)
                transcript.write_text(text, encoding='utf-8')
                self.say(session, env=remote, transcript_path=str(transcript))
                self.assertEqual(self.cue_file(session).exists(), counted)

    def test_a_codex_exec_prompt_is_no_correction(self):
        def turn(session, meta, prompt=CORRECTION):
            log = Path(self.temp.name).resolve() / f'rollout-{session}.jsonl'
            if meta is not None:
                log.write_text(json.dumps({'type': 'session_meta', 'payload': meta}) + '\n', encoding='utf-8')
            self.hook('UserPromptSubmit', session, prompt, harness='codex', transcript_path=str(log))
        turn('exec', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'})
        self.assertFalse(self.cue_file('exec', 'codex').exists())
        self.assertNotIn('Earlier sessions', self.opening())
        turn('tui', {'id': 'tui', 'originator': 'codex-tui', 'source': 'cli'})
        turn('other', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'})
        turn('missing', None)
        turn('damaged', ['codex_exec'])
        for session in ('tui', 'other', 'missing', 'damaged'):
            self.assertTrue(self.cue_file(session, 'codex').exists(), session)
        turn('exec', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'}, '[kaydetme]')
        self.assertTrue(self.cue_file('exec', 'codex').with_suffix('.optout').exists())

    def test_a_correction_typed_beside_open_files_in_codex_counts(self):
        # The editor extension puts the open files above the typed line; that list alone can pass the length limit.
        ide = '# Context from my IDE setup:\n\n## Active file: notes/other.md\n\n## Open tabs:\n'
        ide += '- bundan sonra.md: notes/bundan sonra.md\n' * 20 + '\n## My request for Codex:\n'
        self.say('session-v1', ide + 'devam et', harness='codex')
        self.assertFalse(self.cue_file('session-v1', 'codex').exists())
        self.say('session-v2', ide + CORRECTION, harness='codex')
        self.assertTrue(self.cue_file('session-v2', 'codex').exists())

    def test_a_message_from_another_session_is_no_correction(self):
        # The prompt as Claude Code hands it to the hook: the envelope alone, no origin field (#1795).
        peer = f'<cross-session-message from="uds:/tmp/cc-socks/1.sock">\n{CORRECTION}\n</cross-session-message>'
        self.say('session-r', peer)
        self.assertFalse(self.cue_file('session-r').exists())
        self.assertNotIn('Earlier sessions', self.opening())
        self.say('session-r', peer + '\nHayır, bundan sonra iki satır yaz')
        self.assertTrue(self.cue_file('session-r').exists())

    def test_ordinary_requests_and_pasted_text_are_not_corrections(self):
        for prompt in ('Artık sorunsuz çalışıyor mu?', 'Always run the tests. Do not skip any, never.',
                       'Find the line that is wrong.', 'Bu ürünü neden tercih etmişler?', 'Paste: ' + 'hayır, yanlış anladın ' * 30):
            self.say('session-p', prompt)
        self.assertFalse(self.cue_file('session-p').exists())
        for index, prompt in enumerate(('Hayır, sabitlensin', 'SANA LİNK ATTIĞIMDA HER ZAMAN BU TARAYICIYI KULLAN',
                                        'Mekanik bir şey istemiyorum', 'From now on, answer in English.',
                                        # macOS and iOS type U+2019 for the apostrophe in "that's".
                                        'That is wrong, use tabs.', "That's wrong, use tabs.", 'That’s wrong, use tabs.',
                                        'Thats wrong, use tabs.')):
            self.say(f'session-q{index}', prompt)
            self.assertTrue(self.cue_file(f'session-q{index}').exists(), prompt)

    def test_every_form_of_opt_out_ends_the_cues_of_its_session(self):
        self.say('session-n')
        self.assertTrue(self.cue_file('session-n').exists())
        self.say('session-n', '[NoSave] continue')
        self.assertFalse(self.cue_file('session-n').exists())
        self.say('session-n')
        self.assertFalse(self.cue_file('session-n').exists())
        folder = self.state / 'receipt-reminders'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (hashlib.sha256(b'session-r').hexdigest() + '.optout')).write_bytes(b'')
        self.say('session-r')
        self.assertFalse(self.cue_file('session-r').exists())
        self.assertNotIn('Earlier sessions', self.opening())
        for session, first, counted in (('session-s', '[NoSave] merhaba', False), ('session-s2', 'merhaba', True)):
            self.hook('SessionStart', session, first, harness='opencode')
            self.say(session, harness='opencode')
            self.assertEqual(self.cue_file(session, 'opencode').exists(), counted)

    def test_worker_retention_removes_expired_cues_and_leftover_temp_files(self):
        import beyin_v3_retention
        self.say('session-old')
        self.say('session-new')
        self.say('session-new', '[kaydetme]')
        self.say('session-new2')
        leftover = self.cues / (self.cue_file('session-new2').name + '.' + 'f' * 32 + '.tmp')
        leftover.write_bytes(b'{')
        old = time.time() - 8 * 86400
        for path in (self.cue_file('session-old'), leftover):
            os.utime(path, (old, old))
        marker = self.cues / (self.cue_file('session-new').stem + '.optout')
        self.assertTrue(marker.exists())
        beyin_v3_retention.sweep_session_markers(self.state)
        beyin_v3_retention.sweep_temp_files(self.state)
        self.assertEqual(sorted(path.name for path in self.cues.iterdir()),
                         sorted((marker.name, self.cue_file('session-new2').name)))

    def test_retention_never_removes_correction_cue_optout_markers(self):
        import beyin_v3_retention
        self.hook('SessionStart', 'session-opt', '[kaydetme] merhaba', harness='opencode')
        marker = self.cue_file('session-opt', 'opencode').with_suffix('.optout')
        self.assertTrue(marker.exists())
        old = time.time() - 8 * 86400
        os.utime(marker, (old, old))
        self.assertEqual(beyin_v3_retention.stale_session_markers(self.state), [])
        beyin_v3_retention.sweep_session_markers(self.state)
        self.assertTrue(marker.exists())
        self.say('session-opt', harness='opencode')
        self.assertFalse(self.cue_file('session-opt', 'opencode').exists())
