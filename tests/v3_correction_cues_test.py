"""A correction said only in chat reaches the next session as a count when nothing was saved (#406, #463)."""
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
        self.vault.mkdir()
        (self.vault / 'Kurallar.md').write_bytes(b'# Kurallar\n\n- first rule\n')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/other.md').write_bytes(b'# Other\n\nfirst body\n')
        SyncEngine(self.vault, self.state).sync()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'CODEX_THREAD_ID'):
            self.env.pop(name, None)
        self.events = 0

    def hook(self, event, session, prompt='', harness='claude', **extra):
        self.events += 1
        payload = dict({'hook_event_name': event, 'session_id': session, 'event_id': f'e{self.events}',
                        'cwd': str(self.vault), 'prompt': prompt}, **extra)
        done = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', harness],
                              input=json.dumps(payload), text=True, encoding='utf-8', capture_output=True,
                              timeout=60, env=self.env, cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')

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

    def notice(self, count, latest_session, read='Read it'):
        return (f'Earlier sessions with a user correction or preference and no write to Kurallar.md, Core.md or '
                f'Soul.md: {count} (latest {date.today().isoformat()}, session {receipt_session(latest_session)[:8]}). '
                f'{read} and save what still holds.')

    def test_a_correction_with_no_rule_write_is_named_at_the_next_session_start(self):
        self.hook('UserPromptSubmit', 'session-a', CORRECTION)
        opening = self.hook('SessionStart', 'session-b')
        self.assertIn(self.notice(1, 'session-a'), opening)
        self.assertNotIn('satır', opening)
        stored = b''.join(path.read_bytes() for path in self.state.rglob('*') if path.is_file())
        self.assertNotIn('satır'.encode(), stored)
        self.assertNotIn(b'satir', stored)

    def test_only_human_cue_sessions_without_a_rule_file_write_count(self):
        self.hook('UserPromptSubmit', 'session-a', CORRECTION)
        # A rule saved with note-edit, or with an editor tool in a project folder, closes the session.
        self.hook('UserPromptSubmit', 'session-c', 'From now on always write prices in USD')
        self.note_edit('Kurallar.md', '- first rule', '- first rule\n- prices in USD', 'session-c')
        self.hook('UserPromptSubmit', 'session-e', 'bundan sonra her zaman USD yaz')
        rules = self.vault / 'projects/x/Kurallar.md'
        rules.parent.mkdir(parents=True)
        rules.write_bytes(b'# Kurallar\n\n- USD\n')
        self.hook('PostToolUse', 'session-e', tool_name='Write',
                  tool_input={'file_path': str(rules), 'content': '# Kurallar\n\n- USD\n'})
        import beyin_v3_hook
        beyin_v3_hook.drain_queue(self.vault, self.state)
        # A write to an unrelated note does not save the correction.
        self.hook('UserPromptSubmit', 'session-d', 'No, that is wrong.')
        self.note_edit('notes/other.md', 'first body', 'second body', 'session-d')
        # No person typed it, the person opted out, no memory, or a client whose writes are not attributed.
        self.hook('UserPromptSubmit', 'session-f', CORRECTION, origin={'kind': 'task-notification'})
        self.hook('UserPromptSubmit', 'session-g', CORRECTION)
        self.hook('UserPromptSubmit', 'session-g', '[kaydetme] devam et')
        self.hook('UserPromptSubmit', 'session-h', CORRECTION, no_memory=True)
        self.hook('UserPromptSubmit', 'session-i', CORRECTION, harness='codex')
        # Marked with chat-trace backfill --skip, or older than the window.
        self.hook('UserPromptSubmit', 'session-j', CORRECTION)
        (self.state / 'chat-trace-backfill.json').write_text(json.dumps(
            {'schema': 1, 'sessions': {receipt_session('session-j'): 'skipped'}}), encoding='utf-8')
        self.hook('UserPromptSubmit', 'session-k', CORRECTION)
        old = self.state / 'correction-cues' / f'claude-{receipt_session("session-k")}.json'
        value = json.loads(old.read_text(encoding='utf-8'))
        old.write_text(json.dumps(dict(value, last=time.time() - 8 * 86400)), encoding='utf-8')

        self.assertEqual(sorted(path.name for path in (self.state / 'correction-cues').iterdir()), sorted(
            f'claude-{receipt_session(s)}.json' for s in ('session-a', 'session-c', 'session-d', 'session-e',
                                                         'session-j', 'session-k')))
        # The current session is not an earlier one.
        self.assertIn(self.notice(1, 'session-a'), self.hook('SessionStart', 'session-d'))
        self.assertIn(self.notice(2, 'session-d'), self.hook('SessionStart', 'session-z'))
        self.assertFalse(old.exists())
        self.cli('chat-trace', 'on')
        command = f'Read it with beyin.py chat-trace backfill --session {receipt_session("session-d")} --show'
        self.assertIn(self.notice(2, 'session-d', command), self.hook('SessionStart', 'session-y'))
        self.assertNotIn('Earlier sessions', self.hook('UserPromptSubmit', 'session-y', 'next task'))

    def test_ordinary_requests_and_pasted_text_are_not_corrections(self):
        # On one real user's 702 sessions the broad words and pasted documents raised 142 sessions,
        # most of them no correction; a correction is a short typed line.
        for prompt in ('Artık sorunsuz çalışıyor mu?', 'Always run the tests. Do not skip any, never.',
                       'Bu ürünü neden tercih etmişler?', 'Paste: ' + 'hayır, yanlış anladın ' * 30):
            self.hook('UserPromptSubmit', 'session-p', prompt)
        self.assertFalse((self.state / 'correction-cues' / f'claude-{receipt_session("session-p")}.json').exists())
        for prompt in ('Hayır, sabitlensin', 'SANA LİNK ATTIĞIMDA HER ZAMAN BU TARAYICIYI KULLAN',
                       'Mekanik bir şey istemiyorum', 'From now on, answer in English.'):
            self.hook('UserPromptSubmit', 'session-q', prompt)
        value = json.loads((self.state / 'correction-cues' / f'claude-{receipt_session("session-q")}.json')
                           .read_text(encoding='utf-8'))
        self.assertEqual(value['count'], 4)
