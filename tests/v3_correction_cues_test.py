"""A correction said only in chat reaches the next session as a count when no rule file changed (#406, #463)."""
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_sync import SyncEngine
from v3_package_helpers import inherited_env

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

    def hook(self, event, session, prompt='', harness='claude', env=None, **extra):
        self.events += 1
        payload = dict({'hook_event_name': event, 'session_id': session, 'event_id': f'e{self.events}',
                        'cwd': str(self.vault), 'prompt': prompt}, **extra)
        done = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', harness],
                              input=json.dumps(payload), text=True, encoding='utf-8', capture_output=True,
                              timeout=60, env=dict(self.env, **(env or {})), cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')

    def opening(self, session='session-z', harness='claude'):
        return self.hook('SessionStart', session, harness=harness)

    def cli(self, *args, session=None, request=None):
        env = dict(self.env, **({'CLAUDE_CODE_SESSION_ID': session} if session else {}))
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), *args],
                              input=None if request is None else json.dumps(request), text=True, encoding='utf-8',
                              capture_output=True, timeout=60, env=env, cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def note_edit(self, source, old, new, session):
        digest = hashlib.sha256((self.vault / source).read_bytes()).hexdigest()
        self.cli('note-edit', '--file', '-', session=session,
                 request={'source': source, 'expected_sha256': digest, 'edits': [{'old': old, 'new': new}]})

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
        self.hook('UserPromptSubmit', 'session-a', CORRECTION)
        self.assertNotIn(b'Acquisition', self.cue_file('session-a').read_bytes())  # no project name in state
        opening = self.opening('session-b')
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
                self.hook('UserPromptSubmit', 'session-c', 'From now on always write prices in USD')
                self.assertIn(self.notice(1, 'session-c'), self.opening())
                change()
                self.assertNotIn('Earlier sessions', self.opening())

    def test_only_human_cue_sessions_with_unchanged_rules_count(self):
        # A write to an unrelated note does not save the correction.
        self.hook('UserPromptSubmit', 'session-d', 'No, that is wrong.')
        self.note_edit('notes/other.md', 'first body', 'second body', 'session-d')
        # No person typed it, a delegated agent sent it, or no memory.
        self.hook('UserPromptSubmit', 'session-f', CORRECTION, origin={'kind': 'task-notification'})
        self.hook('UserPromptSubmit', 'session-f2', CORRECTION, agent_id='agent-1', agent_type='helper')
        self.hook('UserPromptSubmit', 'session-h', CORRECTION, no_memory=True)
        self.hook('UserPromptSubmit', 'session-e', CORRECTION, harness='codex', originator='codex_exec')
        self.hook('UserPromptSubmit', 'session-e2', CORRECTION, env={'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'})
        self.hook('UserPromptSubmit', 'session-e3', CORRECTION, env={'CLAUDE_CODE_SESSION_ATTENDED': 'false'})
        # [kaydetme] holds for the rest of the session, also with the receipt reminder off.
        quiet = {'BEYIN_V3_NO_RECEIPT_REMINDER': '1'}
        self.hook('UserPromptSubmit', 'session-g', CORRECTION, env=quiet)
        self.hook('UserPromptSubmit', 'session-g', '[kaydetme] devam et', env=quiet)
        self.hook('UserPromptSubmit', 'session-g', CORRECTION, env=quiet)
        # An opt-out counts even from a turn that is itself not counted as a correction.
        self.hook('UserPromptSubmit', 'session-g2', CORRECTION)
        self.hook('UserPromptSubmit', 'session-g2', '[kaydetme]', env={'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'})
        # Marked with chat-trace backfill --skip, or older than the window.
        self.hook('UserPromptSubmit', 'session-j', CORRECTION)
        (self.state / 'chat-trace-backfill.json').write_text(json.dumps(
            {'schema': 1, 'sessions': {receipt_session('session-j'): 'skipped'}}), encoding='utf-8')
        self.hook('UserPromptSubmit', 'session-k', CORRECTION)
        old = self.cue_file('session-k')
        old.write_text(json.dumps(dict(json.loads(old.read_text(encoding='utf-8')), last=time.time() - 8 * 86400)),
                       encoding='utf-8')
        # One damaged file does not hide the others.
        for name, body in (('claude-' + 'a' * 24, '{"last": Infinity, "rules": []}'),
                           ('claude-' + 'b' * 24, '[1, 2]'), ('claude-' + 'c' * 24, '{"last": "1", "rules": []}'),
                           ('claude-' + 'd' * 24, '{"last": 1, "rules": {}}'), ('claude-' + 'e' * 24, 'not json'),
                           ('claude-' + 'f' * 24, '{"last": 1' + '0' * 400 + ', "rules": "x"}'),
                           ('claude-' + '0' * 24, '[' * 3000)):  # under the size cap: the parser's own limit
            (self.cues / (name + '.json')).write_text(body, encoding='utf-8')
        # Any client counts now: a rule change is seen on disk, whoever made it.
        self.hook('UserPromptSubmit', 'session-i', CORRECTION, harness='codex')
        self.cli('chat-trace', 'on')
        self.assertIn(self.notice(2, 'session-i'), self.opening())  # latest is Codex: no backfill command
        self.hook('UserPromptSubmit', 'session-a', CORRECTION)

        self.assertFalse(any(self.cue_file(s).exists() for s in ('session-f', 'session-f2', 'session-h', 'session-g',
                                                                   'session-g2', 'session-e2', 'session-e3')))
        self.assertFalse(self.cue_file('session-e', 'codex').exists())
        self.assertTrue(self.cue_file('session-i', 'codex').exists())
        # The current session is the (client, session) pair, and SessionStart deletes nothing.
        command = f'Read it with beyin.py chat-trace backfill --session {receipt_session("session-a")} --show'
        self.assertIn(self.notice(2, 'session-a', command), self.opening('session-d'))
        self.assertIn(self.notice(3, 'session-a', command), self.opening('session-i'))
        self.assertIn(self.notice(2, 'session-i'), self.opening('session-a'))
        self.assertTrue(old.exists())
        self.assertNotIn('Earlier sessions', self.hook('UserPromptSubmit', 'session-y', 'next task'))

    def test_a_correction_typed_through_remote_control_counts(self):
        # Remote Control hands the hook the same environment as `claude -p`; an inner `claude -p` inherits it.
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
                self.hook('UserPromptSubmit', f'session-u{index}', CORRECTION, env=remote, transcript_path=str(transcript))
                self.assertEqual(self.cue_file(f'session-u{index}').exists(), counted)

    def test_a_codex_exec_prompt_is_no_correction(self):
        # Codex's UserPromptSubmit payload has no originator field; only the first line of the session file names it.
        def turn(session, meta, prompt=CORRECTION):
            log = Path(self.temp.name).resolve() / f'rollout-{session}.jsonl'
            if meta is not None:
                log.write_text(json.dumps({'type': 'session_meta', 'payload': meta}) + '\n', encoding='utf-8')
            self.hook('UserPromptSubmit', session, prompt, harness='codex', transcript_path=str(log))

        turn('exec', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'})
        self.assertFalse(self.cue_file('exec', 'codex').exists())
        self.assertNotIn('Earlier sessions', self.opening())
        # The person's own terminal turn, another session's file, a missing one and an unreadable one still count.
        turn('tui', {'id': 'tui', 'originator': 'codex-tui', 'source': 'cli'})
        turn('other', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'})
        turn('missing', None)
        turn('damaged', ['codex_exec'])
        for session in ('tui', 'other', 'missing', 'damaged'):
            self.assertTrue(self.cue_file(session, 'codex').exists(), session)
        # An opt-out holds from an unattended turn too.
        turn('exec', {'id': 'exec', 'originator': 'codex_exec', 'source': 'exec'}, '[kaydetme]')
        self.assertTrue(self.cue_file('exec', 'codex').with_suffix('.optout').exists())

    def test_a_message_from_another_session_is_no_correction(self):
        # The prompt as Claude Code hands it to the hook: the envelope alone, no origin field (#1795).
        peer = f'<cross-session-message from="uds:/tmp/cc-socks/1.sock">\n{CORRECTION}\n</cross-session-message>'
        self.hook('UserPromptSubmit', 'session-r', peer)
        self.assertFalse(self.cue_file('session-r').exists())
        self.assertNotIn('Earlier sessions', self.opening())
        # A person who quotes it and corrects something typed that turn.
        self.hook('UserPromptSubmit', 'session-r', peer + '\nHayır, bundan sonra iki satır yaz')
        self.assertTrue(self.cue_file('session-r').exists())

    def test_ordinary_requests_and_pasted_text_are_not_corrections(self):
        # On one real user's 702 sessions the broad words and pasted documents raised 142 sessions,
        # most of them no correction; a correction is a short typed line.
        for prompt in ('Artık sorunsuz çalışıyor mu?', 'Always run the tests. Do not skip any, never.',
                       'Find the line that is wrong.', 'Bu ürünü neden tercih etmişler?', 'Paste: ' + 'hayır, yanlış anladın ' * 30):
            self.hook('UserPromptSubmit', 'session-p', prompt)
        self.assertFalse(self.cue_file('session-p').exists())
        for index, prompt in enumerate(('Hayır, sabitlensin', 'SANA LİNK ATTIĞIMDA HER ZAMAN BU TARAYICIYI KULLAN',
                                        'Mekanik bir şey istemiyorum', 'From now on, answer in English.',
                                        'That is wrong, use tabs.')):
            self.hook('UserPromptSubmit', f'session-q{index}', prompt)
            self.assertTrue(self.cue_file(f'session-q{index}').exists(), prompt)

    def test_a_typographic_apostrophe_is_the_same_cue_as_an_ascii_one(self):
        # macOS and iOS smart punctuation types U+2019 for the apostrophe in "that's".
        for index, prompt in enumerate(("That's wrong, use tabs.", 'That’s wrong, use tabs.',
                                        'Thats wrong, use tabs.')):
            self.hook('UserPromptSubmit', f'session-t{index}', prompt)
            self.assertTrue(self.cue_file(f'session-t{index}').exists(), prompt)

    def test_the_english_opt_out_alias_ends_the_sessions_cues_like_kaydetme(self):
        # [nosave] is the same opt-out as [kaydetme] in every hook (beyin_v3_hook.has_opt_out), in any case.
        self.hook('UserPromptSubmit', 'session-n', CORRECTION)
        self.assertTrue(self.cue_file('session-n').exists())
        self.hook('UserPromptSubmit', 'session-n', '[NoSave] continue')
        self.assertFalse(self.cue_file('session-n').exists())
        self.hook('UserPromptSubmit', 'session-n', CORRECTION)
        self.assertFalse(self.cue_file('session-n').exists())
        self.assertNotIn('Earlier sessions', self.opening('session-z'))

    def test_an_opt_out_in_a_first_prompt_sent_with_session_start_holds(self):
        # OpenCode sends the first human prompt of a session as SessionStart (beyin_v3_opencode.py).
        self.hook('SessionStart', 'session-s', '[NoSave] merhaba', harness='opencode')
        self.hook('UserPromptSubmit', 'session-s', CORRECTION, harness='opencode')
        self.assertFalse(self.cue_file('session-s', 'opencode').exists())
        self.hook('SessionStart', 'session-s2', 'merhaba', harness='opencode')
        self.hook('UserPromptSubmit', 'session-s2', CORRECTION, harness='opencode')
        self.assertTrue(self.cue_file('session-s2', 'opencode').exists())  # the setup can write a cue

    def test_an_opt_out_that_the_receipt_reminder_kept_before_this_version_holds(self):
        # A session opted out before the cue files existed has only the receipt reminder's marker.
        folder = self.state / 'receipt-reminders'
        folder.mkdir(parents=True)
        (folder / (hashlib.sha256(b'session-r').hexdigest() + '.optout')).write_bytes(b'')
        self.hook('UserPromptSubmit', 'session-r', CORRECTION)
        self.assertFalse(self.cue_file('session-r').exists())
        self.assertNotIn('Earlier sessions', self.opening('session-z'))

    def test_worker_retention_removes_expired_cues_and_leftover_temp_files(self):
        import beyin_v3_retention
        self.hook('UserPromptSubmit', 'session-old', CORRECTION)
        self.hook('UserPromptSubmit', 'session-new', CORRECTION)
        self.hook('UserPromptSubmit', 'session-new', '[kaydetme]')
        self.hook('UserPromptSubmit', 'session-new2', CORRECTION)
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


if __name__ == '__main__':
    unittest.main()
