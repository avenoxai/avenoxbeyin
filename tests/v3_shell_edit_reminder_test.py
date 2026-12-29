#!/usr/bin/env python3
"""Vault notes changed through a client's shell tool or the Beyin command line reach the Stop reminder and the
receipt coverage (#212, #950), and a receipt closes both. Synthetic vaults and transcripts only."""
from datetime import datetime, timezone
import hashlib
import contextlib
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath as W
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, run_here
from v3_package_helpers import clean_environ, inherited_env, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.append(str(ROOT / 'scripts'))  # last: its beyin_v3 is the command line, not the runtime
import beyin_entry
import beyin_v3_hook as hook
from beyin_v3_preferences import receipt_notice
import beyin_v3_shell_edits as shell_edits
from beyin_v3_sync import SyncEngine

CANARY = 'SHELL_COMMAND_TEXT_CANARY_NEVER_PERSIST'
# The child process gets this long; the fixed probe needs milliseconds, the quadratic one minutes.
CHILD_TIMEOUT = 30
PROBE_LIMIT = 2.0

TIMED_SCAN = r'''
import json, sys, time
sys.path.insert(0, sys.argv[1])
from beyin_v3_shell_edits import shell_edit
payload = json.loads(sys.argv[2])
started = time.perf_counter()
result = shell_edit(payload, sys.argv[3], sys.argv[4])
print(json.dumps({"elapsed": time.perf_counter() - started, "result": result}))
'''
LEARNED = 'Kavram yazıldı.\nÖğrenilen: WAL zaman aşımı en az 5 sn.'


def digest(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


def stamp(at):
    """Claude Code writes milliseconds; Antigravity writes whole seconds."""
    moment = datetime.fromtimestamp(at, timezone.utc)
    return moment.isoformat(timespec='milliseconds' if at % 1 else 'seconds').replace('+00:00', 'Z')


def claude_call(command, at, tool='Bash', cwd=None, ident='t1'):
    row = {'type': 'assistant', 'timestamp': stamp(at), 'message': {'role': 'assistant', 'content': [
        {'type': 'text', 'text': 'Komutu çalıştırıyorum.'},
        {'type': 'tool_use', 'id': ident, 'name': tool, 'input': {'command': command, 'description': 'synthetic'}}]}}
    return dict(row, cwd=str(cwd)) if cwd else row


def claude_result(at, ident='t1', content='ok'):
    return {'type': 'user', 'timestamp': stamp(at), 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': ident, 'content': content}]}}


def claude_prompt(text, at=None):
    row = {'type': 'user', 'message': {'role': 'user', 'content': text}}
    return dict(row, timestamp=stamp(at)) if at else row


def claude_turn(command, issued, done, tool='Bash', cwd=None):
    return [claude_prompt('tur', issued - 1), claude_call(command, issued, tool, cwd), claude_result(done)]


def step(kind, at, *calls, **fields):
    """One Antigravity record; `calls` are the arguments of its run_command calls."""
    row = dict({'type': kind, 'status': 'DONE', 'created_at': stamp(at) if type(at) in (int, float) else at}, **fields)
    if calls:
        row['tool_calls'] = [{'name': 'run_command', 'args': args} for args in calls]
    return row


def arguments(command, cwd=None):
    """Antigravity stores string arguments JSON-quoted and numbers as plain text."""
    args = {'CommandLine': json.dumps(command, ensure_ascii=False), 'WaitMsBeforeAsync': '500'}
    return dict(args, Cwd=json.dumps(str(cwd), ensure_ascii=False)) if cwd is not None else args


def antigravity_turn(args, issued, done):
    return [step('USER_INPUT', issued - 1), step('PLANNER_RESPONSE', issued, args), step('GENERIC', done - 1),
            step('PLANNER_RESPONSE', done)]


def write_rows(path, rows, mode='w'):
    with path.open(mode, encoding='utf-8', newline='\n') as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n' for row in rows)
    return str(path)


class ShellEditCase(unittest.TestCase):
    start = staticmethod(run_here)  # a test about the processes a client starts takes run_python

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-shell-edit-'))).resolve()
        self.vault = self.root / 'Sentetik Kasa Ölçüm'
        self.state = self.root / 'state outside vault'
        self.logs = self.root / 'transcripts'
        home = self.root / 'home'
        for folder in (self.vault / 'notes', self.logs, home):
            folder.mkdir(parents=True)
        for name in ('a', 'b', 'Günlük Not'):
            self.write(f'notes/{name}.md', f'# {name}\n')
        self.age()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1',
                                 BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        self.count = 0

    def write(self, source, text='x\n', mode='w'):
        path = self.vault / source  # an absolute path stays itself
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode, encoding='utf-8') as handle:
            handle.write(text)
        return path

    def age(self):
        """Every note was last changed ten minutes ago."""
        for path in self.vault.rglob('*.md'):
            os.utime(path, (time.time() - 600,) * 2)

    def engine(self):
        return SyncEngine(self.vault, self.state)

    def receipt(self, session, summary='Not düzeltildi.', ref='notes/a.md'):
        self.count += 1
        self.engine().receipt(f'{session}-{self.count}', summary, [ref], self.harness, session=digest(session))

    def window(self, session, kind='edited'):
        return self.state / 'receipt-reminders' / (hashlib.sha256(session.encode('utf-8')).hexdigest() + '.' + kind)

    def observed(self, kind, folder='hook-queue', fields=('harness', 'event', 'session')):
        """The queued (or drained) events of edits that no editor tool reported."""
        events = [json.loads(path.read_text(encoding='utf-8')) for path in (self.state / folder).glob('*.json')]
        return [tuple(event[name] for name in fields) for event in events if event.get('observed') == kind]

    def gaps(self):
        self.assertEqual(hook.drain_queue(self.vault, self.state)['failed'], 0)
        return json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))

    def assert_no_command_text_kept(self):
        for path in self.state.rglob('*'):
            if path.is_file():
                self.assertNotIn(CANARY.encode(), path.read_bytes(), path.name)

    def record(self, session, *rows):
        write_rows(self.logs / (session + '.jsonl'), rows, 'a')

    def event(self, name, session, harness, **fields):
        self.count += 1
        log, options = str(self.logs / (session + '.jsonl')), []
        payload = {'event_id': f'{session}-{self.count}'}
        if harness == 'antigravity':
            options = ['--event', name]
            payload.update(hookEventName=name, conversationId=session, transcriptPath=log,
                           workspacePaths=[str(self.vault)])
        else:
            payload.update(hook_event_name=name, session_id=session, cwd=str(self.vault), transcript_path=log)
        result = as_text(self.start(SCRIPTS / 'beyin_v3_hook.py', ['--vault', self.vault, '--state', self.state,
                                                                   '--harness', harness, *options],
                                    self.vault, self.env, dict(payload, **fields)))
        self.assertEqual(result.returncode, 0, result.stderr)
        line, = [line for line in result.stdout.splitlines() if line.strip()]
        return json.loads(line)

    def antigravity_stop(self, session, **fields):
        return self.event('Stop', session, 'antigravity', **dict(
            {'fullyIdle': True, 'continuationActive': False, 'executionNum': 0, 'lastUserInput': 'edit'}, **fields))


def edit_notes(case, written):
    """What a command changes while it runs: notes by path, or a call."""
    for item in written:
        if callable(item):
            item()
        else:
            case.write(item, 'yeni\n', 'a')


class ClaudeTurns:
    harness, asks, quiet = 'claude', 'block', {}
    transcript, answered = 'transcript_path', {'stop_hook_active': True}

    def prompt(self, session, text='düzenle', at=None):
        self.record(session, claude_prompt(text, at or time.time()))
        return self.event('UserPromptSubmit', session, self.harness, prompt=text)

    def turn(self, session, command, *written, issued=None, done=None, tool='Bash'):
        self.count += 1
        self.record(session, claude_call(command, issued or time.time(), tool, self.vault, f'toolu_{self.count}'))
        edit_notes(self, written)
        self.record(session, claude_result(done or issued or time.time(), f'toolu_{self.count}'))

    def stop(self, session, **fields):
        return self.event('Stop', session, self.harness, **fields)


class AntigravityTurns:
    harness, asks, quiet = 'antigravity', 'continue', {'decision': 'stop'}
    transcript, answered = 'transcriptPath', {'continuationActive': True}

    def prompt(self, session, text='düzenle', at=None):
        self.record(session, step('USER_INPUT', at or time.time(), source='USER_EXPLICIT', content=text))
        return self.event('PreInvocation', session, self.harness, invocationNum=0, lastUserInput=text)

    def turn(self, session, command, *written, issued=None, done=None, args=None, content=''):
        issued = issued or time.time()
        self.record(session, step('PLANNER_RESPONSE', issued, args or arguments(command)))
        edit_notes(self, written)
        self.record(session, step('GENERIC', done or issued, content=content), step('PLANNER_RESPONSE', done or issued))

    def stop(self, session, **fields):
        return self.antigravity_stop(session, **fields)


class SharedReminderTests:
    """The same rule for both clients: a note that a command of this turn names and that changed while it ran."""

    def test_an_edit_asks_once_until_a_receipt(self):
        self.start = run_python
        self.prompt('edit', 'notları düzelt')
        before = time.time()
        self.turn('edit', 'sed -i "" "s/a/b/" "notes/Günlük Not.md"  # ' + CANARY, 'notes/Günlük Not.md')
        answer = self.stop('edit')
        self.assertEqual(answer.get('decision'), self.asks)
        self.assertIn('Receipt session=' + digest('edit') + ';', answer['reason'])
        self.assertIn('--harness ' + self.harness, answer['reason'])
        marker = json.loads(self.window('edit').read_text(encoding='utf-8'))
        self.assertEqual(set(marker), {'at'})
        self.assertGreaterEqual(marker['at'], before - 1)
        self.assertLessEqual(marker['at'], time.time())
        self.assertEqual(self.observed('shell'), [(self.harness, 'PostToolUse', digest('edit'))])
        # The answering Stop and later ones keep the one reminder.
        self.assertEqual(self.stop('edit', **self.answered), self.quiet)
        self.assertEqual(self.stop('edit'), self.quiet)
        self.receipt('edit', ref='notes/Günlük Not.md')
        self.assertEqual(self.stop('edit'), self.quiet)
        self.assertFalse(self.window('edit').exists())
        self.assert_no_command_text_kept()

    def test_reads_outside_writes_views_and_unnamed_paths_leave_stop_quiet(self):
        outside = self.root / 'outside.md'
        changed_before = self.write('notes/b.md', 'başka yazar\n', 'a')
        os.utime(changed_before, (time.time() - 30,) * 2)
        for name, command, *written in (
                ('read', 'cat notes/a.md notes/b.md'),
                ('outside', 'cat > "%s" <<EOF\nx\nEOF' % outside, outside),
                ('dot-folder', 'echo x >> .obsidian/workspace.md', '.obsidian/workspace.md'),
                ('variable', 'NOTE=notes/a; echo x >> "$NOTE.md"', 'notes/a.md'),
                ('script', 'python3 tools/fix_links.py', 'notes/b.md'),
                # The sync rewrites these views itself.
                ('views', 'cat daily/v3/2026-11-07.md knowledge/v3/outcomes.md',
                 'daily/v3/2026-11-07.md', 'knowledge/v3/outcomes.md')):
            with self.subTest(name):
                self.prompt(name, 'bak')
                self.turn(name, command, *written)
                self.assertEqual(self.stop(name), self.quiet)
                self.assertFalse(self.window(name).exists())

    def test_a_later_write_to_a_note_the_command_only_read_is_not_this_sessions_edit(self):
        now = time.time()
        self.prompt('late', 'notu oku', at=now - 15)
        self.turn('late', 'cat notes/a.md "notes/Günlük Not.md"', issued=now - 12, done=now - 10)
        for source in ('notes/a.md', 'notes/Günlük Not.md'):
            self.write(source, 'başka oturum\n', 'a')
        self.assertEqual(self.stop('late'), self.quiet)
        self.assertFalse(self.window('late').exists())

    def test_only_the_current_turn_counts(self):
        now = time.time()
        for session in ('earlier', 'turns'):
            self.prompt(session, 'ilk tur', at=now - 20)
            self.turn(session, 'echo x >> notes/a.md', 'notes/a.md', issued=now - 19, done=now - 17)
        os.utime(self.vault / 'notes/a.md', (now - 18, now - 18))
        self.prompt('earlier', 'yeni soru', at=now - 2)
        self.assertEqual(self.stop('earlier'), self.quiet)
        self.assertFalse(self.window('earlier').exists())
        # A later read of a note with a receipt is no new edit; a later write is.
        self.receipt('turns', 'İlk tur bitti.')
        self.assertEqual(self.stop('turns'), self.quiet)
        self.prompt('turns', 'tekrar oku', at=now - 2)
        self.turn('turns', 'cat notes/a.md')
        self.assertEqual(self.stop('turns'), self.quiet)
        self.prompt('turns', 'bir satır daha')
        self.turn('turns', 'echo y >> notes/a.md', 'notes/a.md')
        self.assertEqual(self.stop('turns').get('decision'), self.asks)

    def test_unusable_transcripts_fail_open(self):
        self.prompt('t')
        self.turn('t', 'echo x >> notes/a.md', 'notes/a.md')
        log = self.logs / 't.jsonl'
        copy, broken, link = self.root / 't.txt', self.root / 'broken.jsonl', self.root / 'link.jsonl'
        copy.write_bytes(log.read_bytes())
        broken.write_bytes(b'{not json\n\xff\xfe\n' + log.read_bytes()[:40])
        values = [None, '', 't.jsonl', str(copy), str(self.logs), str(broken), str(self.root / 'yok.jsonl'),
                  r'\\server\share\t.jsonl', '//server/share/t.jsonl', 7]
        try:
            link.symlink_to(log)
            values.append(str(link))
        except (OSError, NotImplementedError):
            pass  # Windows without the symlink privilege
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(self.stop('t', **{self.transcript: value}), self.quiet)
        self.assertFalse(self.window('t').exists())
        self.assertEqual(self.stop('t').get('decision'), self.asks)

    def test_knowledge_note_written_through_the_shell_counts_as_distillation(self):
        for name, target in (('kavram', 'knowledge/concepts/wal.md'), ('not', 'notes/a.md')):
            with self.subTest(name):
                self.prompt(name, 'öğrenimi yaz')
                self.turn(name, 'cat >> ' + target + " <<'EOF'\nWAL\nEOF", target)
                self.receipt(name, LEARNED, 'notes/b.md')
                answer = self.stop(name)
                if name == 'kavram':
                    self.assertEqual(answer, self.quiet)
                else:
                    self.assertEqual(answer.get('decision'), self.asks)
                    self.assertIn('knowledge/concepts/', answer['reason'])
        self.prompt('before-receipt')
        self.turn('before-receipt', 'echo x >> knowledge/concepts/wal.md', 'knowledge/concepts/wal.md')
        self.assertEqual(self.stop('before-receipt').get('decision'), self.asks)
        self.assertIs(json.loads(self.window('before-receipt').read_text(encoding='utf-8')).get('knowledge'), True)

    def test_replayed_shell_edit_gives_its_learning_reminder_once(self):
        # Without a new prompt, each Stop reads the same turn and finds the same shell edit again.
        self.prompt('replay', 'notu düzelt')
        self.turn('replay', "sed -i 's/a/b/' notes/a.md", 'notes/a.md')
        self.receipt('replay', LEARNED)
        self.assertEqual(self.stop('replay').get('decision'), self.asks)
        for _ in range(2):
            self.assertEqual(self.stop('replay'), self.quiet)

    def test_shell_edited_turn_closes_coverage_despite_a_later_question(self):
        self.engine().sync()
        self.prompt('covered', 'notu güncelle')
        self.turn('covered', 'echo x >> notes/a.md', 'notes/a.md')
        self.receipt('covered')
        self.assertEqual(self.stop('covered'), self.quiet)
        self.prompt('covered', 'teşekkürler, durum ne?')
        self.assertEqual(self.stop('covered'), self.quiet)
        self.prompt('question', 'kaç not var?')
        self.assertEqual(self.stop('question'), self.quiet)
        gaps = self.gaps()
        self.assertEqual([item['session'] for item in gaps['checkpoints']], [digest('question')])
        self.assertTrue(gaps['checkpoints'][0].get('no_observed_edit'))
        coverage = gaps['receipt_coverage']
        self.assertEqual((coverage['covered'], coverage['total'], coverage['missing_no_observed_edit']), (1, 2, 1))
        self.assertEqual(self.observed('shell', 'hook-done'), [(self.harness, 'PostToolUse', digest('covered'))])


class ClaudeReminderTest(ClaudeTurns, SharedReminderTests, ShellEditCase):
    def editor(self, session, source):
        """An editor tool's write followed by its PostToolUse, as the client sends it."""
        time.sleep(0.05)
        path = self.write(source, 'editör\n', 'a')
        self.event('PostToolUse', session, self.harness, tool_name='Edit', tool_input={'file_path': str(path)})

    def test_a_shell_written_knowledge_note_counts_when_a_later_editor_edit_opens_the_window(self):
        # The note is older than the window, so only the shell command of this turn is evidence.
        for name, target, expected in (('kavram', 'knowledge/concepts/wal.md', None), ('not', 'notes/a.md', self.asks)):
            with self.subTest(name):
                self.prompt(name, 'öğrenimi yaz')
                self.turn(name, 'cat >> ' + target + " <<'EOF'\nWAL\nEOF", target)
                os.utime(self.vault / target, (time.time() - 1,) * 2)  # past the clock step of the file system
                self.editor(name, 'notes/b.md')
                self.receipt(name, LEARNED, target)
                self.assertEqual(self.stop(name).get('decision'), expected)

    def test_a_shell_written_knowledge_note_is_kept_for_a_receipt_of_a_later_turn(self):
        # The Stop that asks for the receipt is the last one that can read this turn's commands.
        note = 'knowledge/concepts/wal.md'
        self.prompt('sonra', 'öğrenimi yaz')
        self.turn('sonra', 'echo WAL >> ' + note, note)
        os.utime(self.vault / note, (time.time() - 1,) * 2)
        self.editor('sonra', 'notes/b.md')
        last = self.window('sonra').stat().st_mtime
        self.assertIn('no receipt was written', self.stop('sonra')['reason'])
        self.assertEqual(self.window('sonra').stat().st_mtime, last)  # the last edit, which a receipt is compared with
        self.prompt('sonra', 'kaydı şimdi yaz')
        self.receipt('sonra', LEARNED, note)
        self.assertEqual(self.stop('sonra'), self.quiet)
        self.assertFalse(self.window('sonra').exists())

    def test_a_knowledge_note_this_turn_did_not_write_is_no_evidence_in_an_editor_window(self):
        note = 'knowledge/concepts/eski.md'
        for name in ('okunan', 'onceki'):
            with self.subTest(name):
                now = time.time()
                self.prompt(name, 'kavrama bak', at=now - 20)
                if name == 'onceki':  # an earlier turn wrote it; that turn's own receipt closed its window
                    self.turn(name, 'echo x >> ' + note, note, issued=now - 19, done=now - 17)
                    os.utime(self.vault / note, (now - 18,) * 2)
                    self.receipt(name, 'Kavram yazıldı.', note)
                    self.assertEqual(self.stop(name), self.quiet)
                    self.prompt(name, 'şimdi notu düzelt')
                else:  # the command names the note but did not change it
                    os.utime(self.write(note, '# Eski\n'), (now - 600,) * 2)
                    self.turn(name, 'cat ' + note)
                self.editor(name, 'notes/b.md')
                self.receipt(name, LEARNED, note)
                answer = self.stop(name)
                self.assertEqual(answer.get('decision'), self.asks)
                self.assertIn('Learnings were reported', answer['reason'])

    def test_commands_that_name_a_note_are_seen(self):
        home = '~/../' + self.vault.name  # the hook's HOME is beside the vault
        reads = ' '.join('notes/Günlük%d.md' % number for number in range(70))
        rows = [
            ('Bash', "python3 - <<'EOF'\nfrom pathlib import Path\np = Path(%r)\np.write_text('x')\nEOF"
                     % str(self.vault / 'notes/b.md'), 'notes/b.md'),
            ('Bash', "printf 'Claude'un notu\\n' >> notes/a.md", 'notes/a.md'),
            ('Bash', "sed -i 's/eski/yeni/' notes/*.md", 'notes/b.md'),
            ('Bash', 'cd notes && tee -a a.md < /dev/null', 'notes/a.md'),
            ('Bash', 'cd Kasa\\ Adim && echo x >> not.md', 'Kasa Adim/not.md'),
            ('PowerShell', 'Add-Content -Path "notes/a.md" -Value x', 'notes/a.md'),
            ('PowerShell', '@"\nBir "söz"\n"@ | Set-Content "notes/İş Notu.md"', 'notes/İş Notu.md'),
            ('Bash', "printf 'bir\niki\n' >> 'notes/İş Notu.md'", 'notes/İş Notu.md'),
            # Inside an inline script argument.
            ('Bash', 'python3 -c "open(\'notes/a.md\',\'a\').write(\'x\')"', 'notes/a.md'),
            ('Bash', 'bash -c "echo x >> notes/a.md"', 'notes/a.md'),
            ('Bash', "bash -lc 'echo x >> \"notes/İş Notu.md\"'", 'notes/İş Notu.md'),
            # Names inside a script do not hide a later edit.
            ('Bash', 'bash -c "wc -l %s | tail -1" && echo x >> notes/a.md' % reads, 'notes/a.md'),
            # Literal brackets, a bracket pattern beside a note of that very name, and home directories.
            ('Bash', 'echo x >> "notes/[Taslak] plan.md"', 'notes/[Taslak] plan.md'),
            ('Bash', "echo x >> 'notes/[2026] işler/a.md'", 'notes/[2026] işler/a.md'),
            ('Bash', "sed -i 's/x/y/' notes/[a-t].md", 'notes/t.md'),
            ('Bash', 'cd "%s/notes" && echo x >> t.md' % home, 'notes/t.md'),
            ('PowerShell', 'Set-Location "%s/notes"; Add-Content t.md x' % home, 'notes/t.md'),
            # An apostrophe inside a single-quoted name.
            ('PowerShell', "Add-Content -Path 'notes/Ali''nin planı.md' -Value x", "notes/Ali'nin planı.md"),
            ('Bash', "echo x >> 'notes/Ali'\\''nin planı.md'", "notes/Ali'nin planı.md"),
            ('PowerShell', 'Set-Location -Path notes; Add-Content -Path a.md -Value x', 'notes/a.md'),
            ('PowerShell', 'Set-Location -LiteralPath "notes"; Add-Content a.md x', 'notes/a.md'),
            ('PowerShell', "cd -Path:'notes'; Add-Content a.md x", 'notes/a.md'),
        ]
        if os.name == 'nt':  # a backslash separates folders only on Windows
            rows += [('PowerShell', 'powershell -NoProfile -Command "Add-Content -Path \'notes\\a.md\' -Value x"',
                      'notes/a.md'),
                     ('Bash', "pwsh -c 'Add-Content notes\\a.md x'", 'notes/a.md')]
        self.write('notes/[a-t].md')
        for number, (tool, command, target) in enumerate(rows):
            with self.subTest(tool=tool, command=command):
                self.write(target)
                self.age()
                self.prompt(f's{number}')
                self.turn(f's{number}', command, target, tool=tool)
                self.assertEqual(self.stop(f's{number}').get('decision'), 'block')
        self.age()
        self.prompt('read', 'oku')
        self.turn('read', 'cat "notes/[Taslak] plan.md"')
        self.assertEqual(self.stop('read'), {})
        # Codex keeps the editor-only window: the same transcript opens nothing.
        self.turn('codex', 'echo x >> notes/a.md', 'notes/a.md')
        self.assertEqual(self.event('Stop', 'codex', 'codex'), {})

    def test_names_inside_earlier_scripts_do_not_hide_a_later_edit(self):
        self.prompt('many')
        for _ in range(3):
            self.turn('many', 'bash -lc "cat %s | head"' % ' '.join('notes/Günlük%d.md' % n for n in range(70)))
        self.turn('many', 'echo x >> notes/a.md', 'notes/a.md')
        self.assertEqual(self.stop('many').get('decision'), 'block')

    def test_a_missing_name_is_left_out_before_its_folders_are_resolved(self):
        # On Windows resolve() tries the parents of a missing name one by one, and the scan has two seconds.
        probe, resolved, resolve = shell_edits._Probe(self.vault, None), [], Path.resolve

        def spy(path, *args, **kwargs):
            resolved.append(path.name)
            return resolve(path, *args, **kwargs)
        with patch.object(Path, 'resolve', spy):
            self.assertIsNone(probe._inside(self.vault / 'notes/yok.md'))
            self.assertIsNotNone(probe._inside(self.vault / 'notes/a.md'))
        self.assertEqual(resolved, ['a.md'])

    def notices(self):
        self.engine().sync()
        receipt_notice(self.state, 'on')

    def test_notice_merges_native_editor_and_shell_paths(self):
        self.start = run_python
        self.notices()
        self.prompt('count', 'notları düzenle')
        note = self.write('notes/a.md', 'editor edit\n', 'a')
        self.event('PostToolUse', 'count', 'claude', tool_input={'file_path': str(note)})
        self.turn('count', 'append notes/a.md notes/b.md # ' + CANARY, 'notes/a.md', 'notes/b.md')
        result = self.stop('count')
        self.assertEqual(result['decision'], 'block')
        self.assertIn('2 dosyada', result['systemMessage'])
        self.assertNotIn(CANARY, result['systemMessage'])
        self.prompt('count', 'soru')
        self.assertNotIn('systemMessage', self.stop('count'))
        self.assert_no_command_text_kept()

    def test_notice_counts_an_nfd_note_once_across_editor_and_shell(self):
        # An editor row keys a note by the spelling its folder lists; a command may name it in NFC (#1295).
        self.notices()
        nfd = unicodedata.normalize('NFD', 'notes/örnek.md')
        self.prompt('nfd')
        self.event('PostToolUse', 'nfd', 'claude', tool_input={'file_path': str(self.write(nfd, 'editor edit\n'))})
        self.turn('nfd', 'echo x >> ' + unicodedata.normalize('NFC', nfd), nfd)
        self.assertIn('1 dosyada', self.stop('nfd')['systemMessage'])

    def test_sibling_folder_spelled_like_the_vault_is_not_the_vault(self):
        # Vault membership is the folder's identity, not a case-folded prefix (#1295).
        self.notices()
        sibling = self.root / self.vault.name.casefold()
        (sibling / 'notes').mkdir(parents=True, exist_ok=True)
        if os.path.samefile(sibling, self.vault):
            self.skipTest('case-insensitive volume: the sibling spelling is the vault itself')
        self.prompt('sibling')
        self.turn('sibling', 'echo x >> "%s"' % (sibling / 'notes/b.md'), sibling / 'notes/b.md')
        self.assertEqual(self.stop('sibling'), {})
        self.assertFalse(self.window('sibling').exists())

    def test_subagent_meta_and_tool_result_records_are_not_turn_boundaries(self):
        self.prompt('nested', 'işi yap')
        self.turn('nested', 'echo x >> notes/a.md', 'notes/a.md')
        now = time.time()
        self.record('nested', dict(claude_prompt('alt görev', now), isSidechain=True),
                    dict(claude_prompt('Caveat', now), isMeta=True), claude_result(now, 'x', 'notes/a.md'))
        self.assertEqual(self.stop('nested').get('decision'), 'block')

    def test_opt_outs_skip_the_transcript(self):
        self.prompt('quiet', 'bunu [kaydetme]')
        self.turn('quiet', 'echo x >> notes/a.md', 'notes/a.md')
        self.assertEqual(self.stop('quiet'), {})
        self.prompt('env')
        self.turn('env', 'echo x >> notes/a.md', 'notes/a.md')
        with patch.dict(self.env, BEYIN_V3_NO_RECEIPT_REMINDER='1'):
            self.assertEqual(self.stop('env'), {})
        self.assertEqual(self.stop('env').get('decision'), 'block')


class AntigravityReminderTest(AntigravityTurns, SharedReminderTests, ShellEditCase):
    def test_a_stop_that_is_not_idle_and_text_in_an_answer_open_nothing(self):
        self.prompt('ag-pause')
        self.turn('ag-pause', 'echo x >> notes/b.md', 'notes/b.md')
        self.assertEqual(self.stop('ag-pause', fullyIdle=False), self.quiet)
        self.assertFalse(self.window('ag-pause').exists())
        # A command's output may look like a transcript record.
        spoof = json.dumps(step('PLANNER_RESPONSE', time.time(), {'CommandLine': 'echo x >> notes/a.md'}))
        self.prompt('ag-untrusted', 'komut')
        self.turn('ag-untrusted', 'echo harmless', 'notes/a.md', content=spoof + '\nnotes/a.md')
        self.assertEqual(self.stop('ag-untrusted'), self.quiet)
        self.assertFalse(self.window('ag-untrusted').exists())

    def test_commands_folders_and_cut_arguments_reach_the_stop_hook(self):
        notes, outside = self.vault / 'notes', self.root / 'Projects/Dış/a.md'
        heredoc = json.dumps("cat > notes/b.md <<'EOF'\n" + 'uzun satır\n' * 400 + 'EOF', ensure_ascii=False)
        for number, (args, target, asks) in enumerate((
                (arguments('Set-Content -Path "%s" -Value "x"' % (notes / 'a.md')), 'notes/a.md', True),
                (arguments('Set-Location "%s"; Add-Content -Path a.md -Value "x"' % notes), 'notes/a.md', True),
                (arguments('cd notes && printf "x\\n" >> b.md'), 'notes/b.md', True),
                (arguments('echo x >> "notes/Günlük Not.md"'), 'notes/Günlük Not.md', True),
                # The command's own Cwd is its base.
                (arguments('echo x >> a.md', notes), 'notes/a.md', True),
                (arguments('echo x >> a.md', outside.parent), outside, False),
                # A long write that Antigravity cut to a prefix is still seen by the name in its first words.
                ({'CommandLine': heredoc[:2000] + '<truncated %d bytes>' % (len(heredoc) - 2000)}, 'notes/b.md', True),
                ({'CommandLine': '"echo x >> notes/a.md'}, 'notes/a.md', False))):
            with self.subTest(args=args):
                self.age()
                session = f'ag-{number}'
                self.prompt(session)
                self.turn(session, '', target, args=args)
                self.assertEqual(self.stop(session).get('decision'), 'continue' if asks else 'stop')
                self.assertEqual(self.window(session).exists(), asks)


class CommandLineWindowTest(ClaudeTurns, ShellEditCase):  # Bridge and Pi (#500, #505, #385)
    """A note or task written with beyin.py opens the edit window itself; the transcript is not read for it."""

    def setUp(self):
        super().setUp()
        self.engine().sync()
        self.project = self.root / 'Projects' / 'Örnek'
        self.project.mkdir(parents=True)
        self.bridge = 'python3 ' + str(self.vault / 'beyin.py')

    def cli(self, *args, payload=None, cwd=None, **session):
        result = as_text(self.start(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                                    cwd or self.vault, dict(self.env, **session), payload))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def create(self, source, text='# Sentetik\n', **options):
        self.cli('note-create', '--file', '-', payload={'source': source, 'text': text}, **options)

    def bridge_stop(self, session, harness='claude', **fields):
        payload = dict({'hook_event_name': 'Stop', 'session_id': session, 'cwd': str(self.project)}, **fields)
        return hook.receipt_reminder(payload, self.state, harness, 'Stop', vault=self.vault, bridge_cli=self.bridge)

    def test_a_cli_write_closes_coverage_despite_a_later_question(self):
        self.start = run_python
        written = []

        def create():
            self.create('notes/cli.md', CLAUDE_CODE_SESSION_ID='cli')
            written.append(time.time())

        self.prompt('cli', 'not yaz')
        self.turn('cli', 'python3 beyin.py note-create --file -', create)
        flag = self.window('cli', 'cli')
        at = json.loads(flag.read_text(encoding='utf-8'))['at']
        self.assertLessEqual(at, written[0])
        self.receipt('cli', 'Not yazıldı.', 'notes/cli.md')
        self.assertEqual(self.stop('cli'), {})
        self.assertFalse(flag.exists())
        self.assertLessEqual(self.observed('cli', fields=['at'])[0][0], written[0])
        self.prompt('cli', 'teşekkürler, durum ne?')
        self.assertEqual(self.stop('cli'), {})
        gaps = self.gaps()
        self.assertEqual(gaps['checkpoints'], [])
        self.assertEqual((gaps['receipt_coverage']['covered'], gaps['receipt_coverage']['total']), (1, 1))
        self.assertEqual(self.observed('cli', 'hook-done'), [('claude', 'PostToolUse', digest('cli'))])
        # A later turn that writes again is reminded and stays missing without a receipt.
        self.prompt('cli', 'bir not daha yaz')
        self.create('notes/cli-2.md', CLAUDE_CODE_SESSION_ID='cli')
        self.assertEqual(self.stop('cli').get('decision'), 'block')
        gap, = self.gaps()['checkpoints']
        self.assertEqual(gap['session'], digest('cli'))
        self.assertFalse(gap.get('no_observed_edit'))

    def test_the_flag_reaches_coverage_after_both_reminders_and_only_for_claude(self):
        # [kaydetme] spends both one-shot reminders; the edit still reaches coverage, like an editor's.
        self.prompt('quiet-cli', 'not yaz [kaydetme]')
        self.create('notes/quiet.md', CLAUDE_CODE_SESSION_ID='quiet-cli')
        flag = self.window('quiet-cli', 'cli')
        self.assertEqual(self.event('Stop', 'quiet-cli', 'codex'), {})
        self.assertTrue(flag.exists())
        self.assertEqual(self.stop('quiet-cli', stop_hook_active=True), {})
        self.assertFalse(flag.exists())
        gap, = self.gaps()['checkpoints']
        self.assertEqual(gap['session'], digest('quiet-cli'))
        self.assertFalse(gap.get('no_observed_edit'))

    def test_the_global_bridge_never_reads_a_transcript(self):
        fields = {'transcript_path': str(self.logs / 'bridge.jsonl'), 'transcriptPath': str(self.logs / 'bridge.jsonl'),
                  'workspacePaths': [str(self.project)]}
        for harness in ('claude', 'antigravity'):
            with self.subTest(harness=harness), patch.object(shell_edits, 'shell_edit', return_value=None) as scan:
                self.assertIsNone(self.bridge_stop('quiet', harness, **fields))
                scan.assert_not_called()
                self.bridge = None  # the vault's own hook does
                self.assertIsNone(self.bridge_stop('quiet', harness, **fields))
                self.assertEqual(scan.call_count, 1)
                self.bridge = 'python3 beyin.py'

    def test_a_write_from_a_project_folder_uses_the_bridge_session(self):
        for variable, harness, asks in (('CLAUDE_CODE_SESSION_ID', 'claude', 'block'),
                                        ('ANTIGRAVITY_CONVERSATION_ID', 'antigravity', 'continue')):
            with self.subTest(harness=harness):
                raw = 'ext-' + harness
                self.create(f'notes/{raw}.md', cwd=self.project, **{variable: raw})
                session = json.dumps([str(self.project.resolve()), raw])
                flag = self.window(session, 'cli')
                self.assertTrue(flag.is_file())
                self.assertTrue(self.window(session).is_file())
                self.assertFalse(self.window(raw).exists() or self.window(raw, 'cli').exists())
                if harness == 'antigravity':
                    # A Codex Stop is reminded, but the flag is not its own.
                    self.assertEqual(self.bridge_stop(session, 'codex')['decision'], 'block')
                    self.assertTrue(flag.exists())
                    self.window(session, 'done').unlink()
                answer = self.bridge_stop(session, harness, conversationId=session, workspacePaths=[str(self.project)],
                                          event_id='bridge-' + harness)
                self.assertEqual(answer['decision'], asks)
                self.assertIn(self.bridge, answer['reason'])
                self.assertFalse(flag.exists())
                self.assertIn((harness, 'PostToolUse', digest(session)), self.observed('cli'))
        self.assertEqual(len(self.observed('cli')), 2)

    def test_pi_opens_its_window_without_a_flag_nobody_would_consume(self):
        self.create('notes/pi.md', PI_SESSION_ID='pi-cli')
        self.assertTrue(self.window('pi-cli').exists())
        self.assertFalse(self.window('pi-cli', 'cli').exists())

    def test_antigravity_cli_writes_queue_an_observed_edit_and_continue_once(self):
        note = {'ANTIGRAVITY_CONVERSATION_ID': 'ag-note'}
        self.create('notes/ag-note.md', **note)
        written_at = time.time()
        flag, edited = self.window('ag-note', 'cli'), self.window('ag-note')
        self.assertLessEqual(json.loads(flag.read_text(encoding='utf-8'))['at'], written_at)
        self.assertNotIn('knowledge', json.loads(edited.read_text(encoding='utf-8')))
        answer = self.antigravity_stop('ag-note')
        self.assertEqual(answer.get('decision'), 'continue')
        self.assertIn('--harness antigravity', answer['reason'])
        self.assertIn('Receipt session=' + digest('ag-note'), answer['reason'])
        self.assertFalse(flag.exists())
        self.assertEqual(self.observed('cli'), [('antigravity', 'PostToolUse', digest('ag-note'))])
        self.assertEqual(self.antigravity_stop('ag-note'), {'decision': 'stop'})

        self.cli('task-create', '--file', '-', ANTIGRAVITY_CONVERSATION_ID='ag-task',
                 payload={'source': 'tasks/ag-task.md', 'text': 'Synthetic task.',
                          'metadata': {'id': 'ag-task', 'title': 'AG Task', 'status': 'inbox', 'owner': 'ben'}})
        self.assertTrue(self.window('ag-task').is_file())
        self.assertTrue(self.window('ag-task', 'cli').is_file())

    def test_antigravity_knowledge_receipt_and_learning_use_its_own_session(self):
        self.start = run_python
        own, lesson = {'ANTIGRAVITY_CONVERSATION_ID': 'ag-know'}, 'knowledge/concepts/ag-lesson.md'
        self.create(lesson, '# Synthetic lesson\n', **own)
        self.assertTrue(self.window('ag-know', 'cli').is_file())
        self.assertIs(json.loads(self.window('ag-know').read_text(encoding='utf-8')).get('knowledge'), True)
        # Also inside another client's shell.
        receipt = self.cli('receipt', '--harness', 'antigravity', '--event-id', 'ag-know-1', '--summary',
                           'Öğrenilen: sentetik kavram kaydedildi.', '--ref', lesson,
                           CLAUDE_CODE_SESSION_ID='outer-claude', **own)
        text = (self.vault / receipt['source']).read_text(encoding='utf-8')
        self.assertIn('"session": "' + digest('ag-know') + '"', text)
        self.assertNotIn(digest('outer-claude'), text)
        self.assertEqual(self.antigravity_stop('ag-know'), {'decision': 'stop'})
        self.assertFalse(self.window('ag-know', 'cli').exists())
        self.assertEqual(self.observed('cli'), [('antigravity', 'PostToolUse', digest('ag-know'))])
        self.cli('learn', '--candidate', 'Antigravity aday öğrenim.', '--source', lesson, **own)
        listed = self.cli('learn', '--list', '--session', digest('ag-know'), **own)
        self.assertEqual([item['session'] for item in listed['candidates']], [digest('ag-know')])

    def codex_turn(self, session, turn, *notes, writer=None, ref=None):
        """Codex: the notes with beyin.py, then an editor write that opens the window, then the receipt if `ref`."""
        self.harness = 'codex'
        self.event('UserPromptSubmit', session, 'codex', turn_id=turn, prompt='öğrenimi yaz')
        for note in notes:
            self.create(note, CODEX_THREAD_ID=writer or session)
            os.utime(self.vault / note, (time.time() - 1,) * 2)  # past the clock step of the file system
        self.write('notes/b.md', 'editör\n', 'a')
        self.event('PostToolUse', session, 'codex', turn_id=turn, tool_name='apply_patch', tool_input={
            'command': '*** Begin Patch\n*** Update File: notes/b.md\n@@\n+editör\n*** End Patch\n'})
        if ref:
            self.receipt(session, LEARNED, ref)

    def codex_stop(self, session, turn='t1', **fields):
        return self.event('Stop', session, 'codex', turn_id=turn, **fields).get('reason', '')

    def test_codex_knows_a_note_its_turn_wrote_before_the_editor_window(self):
        # Codex has no record of shell calls; the write log names the note, the session and the time (#3938).
        note = 'knowledge/concepts/kireç-ölçümü.md'
        self.codex_turn('kavram', 't1', note, ref=note)
        self.assertEqual(self.codex_stop('kavram'), '')
        self.assertFalse(self.window('kavram').exists())

        with self.subTest('a message sent into the running turn starts no turn'):
            note = 'knowledge/concepts/ara.md'
            self.event('UserPromptSubmit', 'ara', 'codex', turn_id='t1', prompt='başla')
            self.create(note, CODEX_THREAD_ID='ara')
            os.utime(self.vault / note, (time.time() - 1,) * 2)
            time.sleep(0.05)
            self.codex_turn('ara', 't1', ref=note)
            self.assertEqual(self.codex_stop('ara'), '')

        with self.subTest('the receipt comes in the next turn'):
            note = 'knowledge/concepts/sonra.md'
            self.codex_turn('sonra', 't1', note)
            self.assertIn('no receipt was written', self.codex_stop('sonra'))
            self.assertEqual(self.codex_stop('sonra', stop_hook_active=True), '')
            time.sleep(0.05)
            self.event('UserPromptSubmit', 'sonra', 'codex', turn_id='t2', prompt='kaydı şimdi yaz')
            self.receipt('sonra', LEARNED, note)
            self.assertEqual(self.codex_stop('sonra', 't2'), '')

    def test_codex_takes_no_old_or_foreign_note_for_the_learning_of_this_turn(self):
        log = self.state / 'writes.sqlite3'

        def unreadable():
            log.write_bytes(b'not a database')

        for name, prepare, writer in (('onceki', None, None), ('baskasi', None, 'baska-oturum'), ('turnsuz', None, None),
                                      ('yok', log.unlink, None), ('bozuk', unreadable, None)):
            with self.subTest(name):
                note = f'knowledge/concepts/{name}.md'
                if name == 'onceki':  # its own turn closed with a receipt; this turn only cites it
                    self.codex_turn(name, 't1', note, ref=note)
                    self.assertEqual(self.codex_stop(name), '')
                    time.sleep(0.05)
                    self.codex_turn(name, 't2', ref=note)
                else:
                    self.codex_turn(name, None if name == 'turnsuz' else 't1', note, writer=writer)
                    self.receipt(name, LEARNED, note)
                if prepare:
                    prepare()
                self.assertIn('Learnings were reported', self.codex_stop(name, 't2'))
                self.assertEqual(self.codex_stop(name, 't2'), '')

    def test_a_damaged_flag_is_consumed_by_a_continued_stop(self):
        flag = self.window('ag-corrupt', 'cli')
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text('{not-json', encoding='utf-8')
        self.assertEqual(self.antigravity_stop('ag-corrupt', continuationActive=True), {'decision': 'stop'})
        self.assertFalse(flag.exists())
        self.assertEqual(self.observed('cli'), [('antigravity', 'PostToolUse', digest('ag-corrupt'))])

    def test_doctor_names_missing_sessions_without_observed_edits(self):
        coverage = {'ratio': 0.25, 'covered': 1, 'total': 4, 'missing': 3, 'last_7d': {'ratio': 0.25, 'total': 4}}
        for missing, note in ((2, '; 2 eksik oturumda düzenleme gözlenmedi'), (0, '')):
            result = {'status': 'ok', 'receipt_coverage': dict(coverage, missing_no_observed_edit=missing)}
            self.assertIn('Oturum kaydı kapsamı: %25 (1/4 oturum, son 7 gün: %25)' + note + '\n',
                          beyin_entry.human_result(result, 'doctor') + '\n')


class TurnCommandsTest(unittest.TestCase):
    """Which commands of a transcript belong to the current turn, and when each one ran."""

    def commands(self, *rows):
        return [found[2] for found in shell_edits.turn_commands([json.dumps(row).encode() for row in rows])]

    def test_claude_commands_back_to_the_prompt_with_their_results(self):
        at = datetime(2026, 11, 7, 10, 0, 5, tzinfo=timezone.utc).timestamp()
        naive = dict(claude_call('naive', at, ident='t2'), timestamp='2026-11-07T10:00:05')
        rows = [claude_prompt('eski'), claude_call('old', at, ident='t0'), claude_result(at + 2, 't0'),
                claude_prompt([{'type': 'text', 'text': 'yeni tur'}]),
                claude_call('echo new >> a.md', at, cwd='/v'), {'type': 'progress', 'data': 'x'}, claude_result(at + 2),
                naive, claude_result(at + 2, 't2'),  # no zone: skipped
                claude_call('x', at, 'Read', ident='t3'), claude_result(at + 2, 't3'),
                claude_call('still running', at, ident='t4')]  # no result yet: skipped
        lines = [json.dumps(row, separators=(',', ':')).encode() for row in rows]
        found = shell_edits.turn_commands([*lines, b'{broken', b''])
        self.assertEqual([item[:4] for item in found], [(at, at + 2, 'echo new >> a.md', '/v')])

    def test_a_compaction_summary_inside_the_turn_does_not_hide_the_commands_before_it(self):
        def call(ident, command, second):
            return [claude_call(command, 1795000000 + second, ident=ident), claude_result(1795000001 + second, ident)]

        old, before, after = call('t0', 'old', 1), call('t1', 'echo x >> a.md', 5), call('t2', 'echo y >> a.md', 20)
        prompt = [claude_prompt('notu güncelle')]
        summary = [{'type': 'system', 'subtype': 'compact_boundary'},
                   {'type': 'user', 'isCompactSummary': True, 'message': {'content': 'Önceki konuşmanın özeti ...'}}]
        self.assertEqual(self.commands(*old, *prompt, *before, *summary, *after), ['echo x >> a.md', 'echo y >> a.md'])
        self.assertEqual(self.commands(*old, *prompt, *before, *summary), ['echo x >> a.md'])
        self.assertEqual(self.commands(*old, *before, *summary, *prompt, *after), ['echo y >> a.md'])  # a new request

    def antigravity(self, *rows, **options):
        lines = [row if isinstance(row, bytes) else json.dumps(row).encode() for row in rows]
        return shell_edits.antigravity_turn_commands(lines, **options)

    def test_antigravity_commands_of_the_turn_and_their_shell(self):
        def run(at, *commands):
            return step('PLANNER_RESPONSE', at, *({'CommandLine': command} for command in commands))

        now = 1795000000
        spoof = json.dumps(run(now + 40, 'echo spoof >> notes/a.md'))
        planner = run(now + 11, 'echo first >> notes/a.md', '   ', 'echo second >> notes/b.md')
        planner['tool_calls'][:0] = [{'name': 'read_file', 'args': {'Path': 'notes/a.md'}},
                                     {'name': 'run_command', 'args': 'not-a-dict'}]
        rows = [step('USER_INPUT', now + 1), run(now + 2, 'echo old >> notes/a.md'), step('GENERIC', now + 3),
                run(now + 4), step('USER_INPUT', now + 10), planner, step('GENERIC', now + 13, content=spoof),
                run(now + 15, 'echo third >> notes/a.md'), step('GENERIC', now + 17), run(now + 20),
                b'{corrupt', b'\xff\xfe', b'']
        # Each planner's commands end with the next PLANNER_RESPONSE.
        self.assertEqual(self.antigravity(*rows, powershell=False), [
            (now + 11, now + 15, 'echo first >> notes/a.md', None, False),
            (now + 11, now + 15, 'echo second >> notes/b.md', None, False),
            (now + 15, now + 20, 'echo third >> notes/a.md', None, False)])
        for options, powershell in (({'powershell': True}, True), ({}, os.name == 'nt')):
            self.assertEqual([item[4] for item in self.antigravity(*rows, **options)], [powershell] * 3)

        # A compaction ends the turn too; without a later planner the next record is the end.
        self.assertEqual(self.antigravity(
            step('USER_INPUT', now + 1), run(now + 2, 'echo before >> notes/a.md'), step('GENERIC', now + 3),
            step('CHECKPOINT', now + 4), run(now + 5, 'echo after >> notes/a.md'), step('GENERIC', now + 7),
            powershell=False), [(now + 5, now + 7, 'echo after >> notes/a.md', None, False)])

        # No zone, a clock that went back, and a command that still runs.
        self.assertEqual(self.antigravity(step('USER_INPUT', now + 1), run('2026-11-27T21:17:02', 'naive'),
                                          run(now + 10, 'skew'), run(now + 8, 'still-running'), powershell=False), [])

        huge = 'echo ' + 'x' * (shell_edits.MAX_COMMAND_CHARS + 50) + ' >> notes/a.md'
        clipped, = self.antigravity(step('USER_INPUT', now + 1), run(now + 2, huge), run(now + 3), powershell=False)
        self.assertEqual(len(clipped[2]), shell_edits.MAX_COMMAND_CHARS)
        with patch.object(shell_edits, 'MAX_COMMANDS', 2):
            capped = self.antigravity(step('USER_INPUT', now + 1), run(now + 2, 'cmd1', 'cmd2', 'cmd3'), run(now + 3),
                                      powershell=False)
        self.assertEqual([item[2] for item in capped], ['cmd2', 'cmd3'])

    def test_antigravity_arguments_are_read_as_antigravity_writes_them(self):
        # Read raw, a JSON-quoted command was one quoted word and no named file was ever found (#950). A long
        # one is cut to its quoted prefix plus `<truncated N bytes>`.
        arg = shell_edits.antigravity_arg
        heredoc = "cat > \"notes/Günlük Not.md\" <<'EOF'\nsatır \\ \"tırnak\"\nEOF"
        for value, expected in (
                (json.dumps('echo x >> notes/a.md'), 'echo x >> notes/a.md'),
                (json.dumps(heredoc, ensure_ascii=False), heredoc), (json.dumps(heredoc), heredoc),
                ('  ' + json.dumps('/Users/u/Kasa/notes') + ' ', '/Users/u/Kasa/notes'),
                ('echo x >> notes/a.md', 'echo x >> notes/a.md'),  # not quoted: taken as written
                ('"echo x >> notes/a.md', None), ('"a.md" "b.md"', None), ('"\\q"', None),
                (json.dumps(''), None), (json.dumps('   '), None), ('', None), (None, None), (7, None),
                (['echo'], None)):
            with self.subTest(value=value):
                self.assertEqual(arg(value), expected)
                self.assertEqual(arg(value, prefix=True), expected)
        long = 'echo x >> notes/a.md && cat ' + ' '.join('notes/n%d.md' % n for n in range(400))
        quoted = json.dumps(long)
        for cut in range(1990, 2010):
            with self.subTest(cut=cut):
                value = quoted[:cut] + '<truncated %d bytes>' % (len(quoted) - cut)
                self.assertIsNone(arg(value))  # a cut working directory is never a base
                kept = arg(value, prefix=True)
                self.assertTrue(long.startswith(kept), kept[-40:])
                self.assertTrue(kept.endswith(' '), kept[-40:])  # whole words only: a cut name is dropped
                self.assertEqual(shell_edits.markdown_tokens(kept)[:2], ['notes/a.md', 'notes/n0.md'])
        # A cut inside a backslash escape (json.dumps writes the letter as six ASCII characters, and the
        # quote and backslash as two) drops the partial escape, then the partial word.
        escaped = json.dumps('echo x >> notes/a.md ' + 'ç' * 50 + ' "q" \\ son')
        for cut in range(len(json.dumps('echo x >> notes/a.md ')) + 1, len(escaped) - 1):
            with self.subTest(escape_cut=cut):
                kept = arg(escaped[:cut] + '<truncated 9 bytes>', prefix=True)
                self.assertEqual(shell_edits.markdown_tokens(kept), ['notes/a.md'])


class NamedPathTest(unittest.TestCase):
    """The words of a command that name a note, and the folder they start from."""

    def test_markdown_tokens(self):
        for command, tokens in (
                ("sed -i '' 's/a/b/' \"🎯 100-Merkez/İş Notu.md\" notes/a.md>notes/b.md",
                 ['🎯 100-Merkez/İş Notu.md', 'notes/a.md', 'notes/b.md']),
                ('cp x Şifre\\ Notu.md && beyin.py receipt --ref=notes/c.md', ['Şifre Notu.md', 'notes/c.md']),
                ('cat "$HOME/x.md" https://example.test/a.md ${D}/b.md notes/{a,b}.md', []),
                ('a.mdx README.MD README.MD', ['README.MD']),
                # Only a script argument is opened: a message that quotes a name stays one word.
                ('git commit -m "bkz \'notes/a.md\'"', []),
                ('grep -c "x" notes/a.md', ['notes/a.md']),
                ('python3 -c "print(1)" notes/a.md', ['notes/a.md']),
                # An empty word beside another one, and an apostrophe in double quotes.
                ("sed -i '' 's/a/b/' 'notes/a.md'", ['notes/a.md']),
                ('cat "notes/Ali\'nin.md"', ["notes/Ali'nin.md"]),
                ('echo "bir\niki" >> "notes/İş Planı.md"', ['Planı.md', 'notes/İş Planı.md'])):
            with self.subTest(command):
                self.assertEqual(shell_edits.markdown_tokens(command), tokens)
        for command, tokens in (
                ('Set-Content -Path notes\\a.md -Value "x"', ['notes\\a.md']),
                (r'Set-Content -Path "C:\vault\note.md" -Value "ok"', [r'C:\vault\note.md']),
                ("Set-Content -Path 'a.md' -Value ''", ['a.md']),
                # The quote that ends a longer text does not hide the name after it.
                ('@"\nBir "söz"\n"@ | Out-File "notes/İş Planı.md" -Encoding utf8', ['Planı.md', 'notes/İş Planı.md']),
                ("$t = @'\nAyşe'nin sözü\n'@; Set-Content -Path 'notes/İş Planı.md' $t",
                 ['Planı.md', 'notes/İş Planı.md']),
                ('Set-Content "notes/Ali\'\'nin.md" x', ["notes/Ali''nin.md"])):
            with self.subTest(powershell=command):
                self.assertEqual(shell_edits.markdown_tokens(command, powershell=True), tokens)

    def test_powershell_double_quotes_treat_backtick_not_backslash_as_escape(self):
        self.assertEqual(
            shell_edits.markdown_tokens(r'Set-Location "Kasa Adim\"; Add-Content "İş Notu.md" x', powershell=True),
            ['İş Notu.md'],
        )
        self.assertEqual(
            shell_edits.markdown_tokens(r'Copy-Item "C:\src\" "C:\vault\İş Notu.md"', powershell=True),
            [r'C:\vault\İş Notu.md'],
        )
        scripts = []
        cmd = 'powershell -Command "Add-Content -Path `"Kasa Adim\\İş Notu.md`" -Value `"x`""'
        shell_edits.markdown_tokens(cmd, powershell=True, scripts=scripts)
        self.assertEqual(scripts, [('Add-Content -Path "Kasa Adim\\İş Notu.md" -Value "x"', True)])
        self.assertEqual(shell_edits.markdown_tokens(scripts[0][0], powershell=True), [r'Kasa Adim\İş Notu.md'])
        # Unterminated PowerShell double-quoted run with backtick-escaped quotes scans linearly.
        start = time.monotonic()
        shell_edits.markdown_tokens('"' + '`"' * 32000, powershell=True)
        shell_edits.markdown_tokens('\n' + '"' * 32000 + '.md' * 10000, powershell=True)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_receipt_views_match_case_insensitively_and_git_bash_drive_paths_map_on_windows(self):
        # A case-insensitive volume keeps the typed case in resolve(): `Daily/V3/...` is the sync's view.
        with tempfile.TemporaryDirectory(prefix='v3-shell-case-') as folder:
            probe = shell_edits._Probe(Path(folder), None)
            for relative in ('Daily/V3/2026-11-07.md', 'KNOWLEDGE/v3/Outcomes.md', 'Daily/2026-11-07.md'):
                self.assertTrue(probe.generated(relative), relative)
            self.assertFalse(probe.generated('Notlar/Daily/V3/2026-11-07.md'))
            probe.views = {'daily/2026-11-07.md'}
            self.assertTrue(probe.generated('DAILY/2026-11-07.md'))
            self.assertFalse(probe.generated('Daily/2026-11-06.md'))
        msys = shell_edits.msys_drive
        self.assertEqual(msys('/c/Users/x/Kasa Ölçüm/notes/a.md'), 'C:/Users/x/Kasa Ölçüm/notes/a.md')
        self.assertEqual(msys('/cygdrive/d/v/a.md'), 'D:/v/a.md')
        self.assertEqual(msys('/c'), 'C:/')
        for text in ('/home/x/a.md', '/cd/a.md', 'c/a.md', 'notes/a.md'):
            self.assertEqual(msys(text), text)
        if os.name == 'nt':
            base = Path('D:/w')
            self.assertEqual(list(shell_edits._paths('/c/v/a.md', [base])), [Path('C:/v/a.md')])
            # PowerShell reads /c/v as a folder on the current drive, not as drive C.
            self.assertEqual(list(shell_edits._paths('/c/v/a.md', [base], powershell=True)), [base / '/c/v/a.md'])

    def test_network_paths_are_looked_up_only_on_the_vault_share(self):
        # A transcript names any host; only the vault's own share can hold a vault file. A vault on
        # a share keeps its own folders as bases and probes (the Claude path before #950).
        other = shell_edits.other_share
        local, share = W(r'C:\Users\u\Kasa'), W(r'\\NAS\ev\Kasa')
        for path, root, expected in (
                (W(r'C:\Users\u\Kasa\notes\a.md'), local, False), (W(r'D:\x.md'), local, False),
                (W(r'notes\a.md'), local, False), (W(r'\\evil\s\a.md'), local, True),
                (W('//evil/s/a.md'), local, True), (W(r'\\?\C:\Users\u\Kasa\a.md'), local, True),
                (W(r'\\.\pipe\a.md'), local, True), (W(r'\\nas\EV\Kasa\notes\a.md'), share, False),
                (W('//NAS/ev/Kasa/notes'), share, False), (W(r'Z:\Kasa\a.md'), share, False),
                (W(r'\\evil\ev\Kasa\a.md'), share, True), (W(r'\\NAS\other\a.md'), share, True),
                (W(r'\\?\UNC\NAS\ev\Kasa\a.md'), share, True),
                (PurePosixPath('//server/share/a.md'), PurePosixPath('/Users/u/Kasa'), False)):
            with self.subTest(path=str(path), root=str(root)):
                self.assertIs(other(path, root), expected)


class ProbeTest(unittest.TestCase):
    """shell_edit() on a transcript: which named notes changed while their command ran."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-shell-probe-'))).resolve()
        self.vault, self.state = self.root / 'Sentetik Kasa Ölçüm', self.root / 'state'
        self.issued = int(time.time()) - 100
        self.seen = {'at': float(self.issued), 'knowledge': False}

    def note(self, path, at=None):
        path = self.vault / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x\n', encoding='utf-8')
        os.utime(path, (at or self.issued + 3,) * 2)
        return path

    def probe(self, rows, harness='claude', **options):
        log = write_rows(self.root / 'log.jsonl', rows)
        payload = {'transcript_path': log, 'cwd': str(self.vault)}
        if harness == 'antigravity':
            payload = {'transcriptPath': log, 'workspacePaths': ['relative/skip', str(self.vault)]}
        return shell_edits.shell_edit(payload, self.vault, harness=harness, **dict({'state': self.state}, **options))

    def test_dated_daily_note_counts_unless_the_index_owns_it_as_a_receipt_view(self):
        self.state.mkdir()
        db = sqlite3.connect(self.state / 'memory.sqlite3')
        with db:
            db.execute('CREATE TABLE receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT)')
            db.execute("INSERT INTO receipt_flat_views VALUES ('daily/2026-11-07.md', 'x')")
        db.close()
        for day, seen in (('2026-11-07', False), ('2026-11-06', True)):
            with self.subTest(day):
                self.note(f'daily/{day}.md')
                rows = claude_turn(f'cat daily/{day}.md', self.issued, self.issued + 6)
                self.assertEqual(self.probe(rows) is not None, seen)
        # Without readable ownership a dated daily note is treated as a view.
        self.assertIsNone(self.probe(rows, state=None))

    def test_tail_bound_keeps_the_latest_commands(self):
        self.note('notes/a.md')
        prompt, *turn = claude_turn('echo x >> notes/a.md', self.issued, self.issued + 6)
        filler = [claude_result(self.issued, 'other', 'y' * 2000)] * 4
        with patch.object(shell_edits, 'TAIL_BYTES', 4096):
            self.assertIsNotNone(self.probe([prompt, *filler, *turn]))
            self.assertIsNone(self.probe([prompt, *turn, *filler]))
        self.assertIsNotNone(self.probe([prompt, *turn, *filler]))

    def test_tail_rejects_unc_reparse_point_and_samestat_mismatch(self):
        log = self.root / 'ok.jsonl'
        log.write_text('{"type":"USER_INPUT"}\n', encoding='utf-8')
        self.assertIsNotNone(shell_edits._tail(str(log)))
        for unc in (r'\\server\share\transcript.jsonl', '//server/share/transcript.jsonl',
                    r'\\?\C:\transcript.jsonl'):
            with self.subTest(unc=unc):
                self.assertIsNone(shell_edits._tail(unc))
        real = log.lstat()

        class FakeReparse:
            st_mode, st_ino, st_dev, st_size = real.st_mode, real.st_ino, real.st_dev, real.st_size
            st_file_attributes, st_reparse_tag = stat.FILE_ATTRIBUTE_REPARSE_POINT, 0xA000000C

        with patch.object(Path, 'lstat', return_value=FakeReparse()):
            self.assertIsNone(shell_edits._tail(str(log)))
        with patch('os.path.samestat', return_value=False):
            self.assertIsNone(shell_edits._tail(str(log)))

    def test_unquoted_cd_folder_reads_backslashes_as_its_shell_does(self):
        # POSIX: a backslash escapes the next character. PowerShell: it separates folders, so its
        # rows name an existing folder only on Windows.
        windows = os.name == 'nt'
        names = ('Kasa Adim/not.md', 'Kasa Adim/alt/not.md', 'Kasa/not.md', 'Kasa/Alt/not.md',
                 "R&D; Ali'nin'/not.md")
        for name in names:
            self.note(name)
        absolute = (self.vault / 'Kasa Adim').as_posix().replace(' ', '\\ ')
        if windows:
            absolute = '/' + absolute[0].lower() + absolute[2:]  # Git Bash: /c/...
        for tool, command, target, seen in (
                ('Bash', 'cd Kasa\\ Adim && echo x >> not.md', names[0], True),
                ('Bash', 'cd Kasa\\ Adim/alt && echo x >> not.md', names[1], True),
                ('Bash', 'cd Kasa\\ Adim; cd alt; echo x >> not.md', names[1], True),
                ('Bash', 'cd Kasa\\ Adim\\\n  && echo x >> not.md', names[0], True),
                ('Bash', 'cd ' + absolute + ' && echo x >> not.md', names[0], True),
                ('Bash', "cd R\\&D\\;\\ Ali\\'nin\\' && echo x >> not.md", names[4], True),
                ('Bash', 'cd "Kasa Adim" && echo x >> not.md', names[0], True),
                ('Bash', 'pushd Kasa && echo x >> not.md', names[2], True),
                ('PowerShell', 'SL Kasa; Add-Content not.md x', names[2], True),
                ('Bash', 'cd Kasa\\ Adim && echo x >> not.md', names[2], False),
                ('Bash', 'cd Kasa\\Alt; echo x >> not.md', names[3], False),
                ('Bash', 'cd Kasa/"Alt Klasor" && echo x >> not.md', names[3], False),
                ('PowerShell', 'cd Kasa\\ Adim; Add-Content not.md x', names[0], False),
                ('PowerShell', 'cd Kasa\\Alt; Add-Content not.md x', names[3], windows),
                ('PowerShell', 'cd .\\Kasa; Add-Content not.md x', names[2], windows),
                ('PowerShell', 'cd Kasa\\ ; Add-Content not.md x', names[2], windows),
                ('PowerShell', 'cd "Kasa Adim"; Add-Content not.md x', names[0], True)):
            with self.subTest(tool=tool, command=command, target=target):
                for name in names:
                    os.utime(self.vault / name, (self.issued + 3 if name == target else self.issued - 600,) * 2)
                rows = claude_turn(command, self.issued, self.issued + 6, tool, self.vault)
                self.assertEqual(self.probe(rows), self.seen if seen else None)

    def test_antigravity_run_command_cwd_is_the_commands_own_base(self):
        # Relative names resolve there first. A folder outside the vault, a relative, network or cut Cwd
        # adds no vault file.
        notes = self.note('notes/a.md').parent
        outside = self.note(self.root / 'Dış Proje/a.md').parent
        for cwd, seen in ((json.dumps(str(notes), ensure_ascii=False), True), (json.dumps(str(notes)), True),
                          (str(notes), True), (json.dumps(str(outside), ensure_ascii=False), False),
                          (json.dumps('notes'), False), (json.dumps('\\\\evil\\s'), False),
                          (json.dumps(str(notes))[:-3] + '<truncated 3 bytes>', False), (None, False)):
            with self.subTest(cwd=cwd):
                args = dict(arguments('echo x >> a.md'), **({} if cwd is None else {'Cwd': cwd}))
                rows = antigravity_turn(args, self.issued, self.issued + 6)
                self.assertEqual(self.probe(rows, 'antigravity'), self.seen if seen else None)
        self.assertIsNone(self.probe(claude_turn('echo x >> notes/a.md', self.issued, self.issued + 6), 'codex'))

    def test_claude_and_antigravity_transcripts_count_the_same_commands(self):
        # One command, one working directory and one window give one answer in both transcript shapes, and a
        # read whose named files did not change while it ran never counts (#950).
        tool = 'PowerShell' if os.name == 'nt' else 'Bash'  # the tokenizer Antigravity uses here
        names = ('notes/a.md', 'notes/Günlük Not.md', 'knowledge/concepts/k.md',
                 'daily/v3/2026-11-07.md', '.obsidian/x.md', 'notes/sub/c.md')
        for name in names:
            self.note(name)
        outside, project = self.note(self.root / 'dış.md'), self.root / 'Dış Proje'
        project.mkdir()
        commands = (
            ('cat notes/a.md', 'notes/a.md'), ('grep -n x "notes/Günlük Not.md"', 'notes/Günlük Not.md'),
            ('ls notes/*.md', 'notes/a.md'), ('git log -- notes/a.md', None),
            ('head -3 notes/a.md && wc -l notes/a.md', None), ('python3 beyin.py note-read notes/a.md', None),
            ('python3 beyin.py context "notes/a.md"', None), ('echo x >> notes/a.md', 'notes/a.md'),
            ("sed -i '' 's/a/b/' knowledge/concepts/k.md", 'knowledge/concepts/k.md'),
            ('cd notes/sub && echo y >> c.md', 'notes/sub/c.md'),
            ('cat daily/v3/2026-11-07.md', 'daily/v3/2026-11-07.md'),
            ('echo z >> .obsidian/x.md', '.obsidian/x.md'), ('echo z >> "%s"' % outside, None),
            ('echo z >> "%s"' % (self.vault /'notes/a.md'), 'notes/a.md'), ('echo $X >> notes/a.md', 'notes/a.md'),
            # Named relative to notes/: seen only from a working directory there.
            ('echo x >> a.md', 'notes/a.md'), ('cat "Günlük Not.md"', 'notes/Günlük Not.md'),
            ('cd sub && echo y >> c.md', 'notes/sub/c.md'), ('cat ../knowledge/concepts/k.md', 'knowledge/concepts/k.md'))
        relative = {command for command, _ in commands[-4:]}
        folders = {'none': None, 'vault': self.vault, 'notes': self.vault / 'notes', 'outside': project,
                   'share': '\\\\evil\\s', 'relative': 'notes'}
        issued, done = self.issued, self.issued + 6
        changed = {'inside': issued + 3, 'before': issued - 10, 'after': done + 10, 'untouched': issued - 600}
        counted = 0
        for command, target in commands:
            for where, folder in folders.items():
                for when, at in changed.items():
                    with self.subTest(command=command, cwd=where, when=when):
                        for name in names:
                            os.utime(self.vault / name, (at if name == target else issued - 600,) * 2)
                        expected = self.probe(claude_turn(command, issued, done, tool, folder))
                        found = self.probe(antigravity_turn(arguments(command, folder), issued, done), 'antigravity')
                        self.assertEqual(found, expected)
                        # Seen: a named vault note (no dot folder, no receipt view the sync rewrites)
                        # changed while the command ran, named from a base the command really had.
                        seen = (target is not None and when == 'inside' and not target.startswith(('.', 'daily/'))
                                and (command not in relative or where == 'notes'))
                        self.assertEqual(found is not None, seen)
                        counted += seen
        self.assertGreaterEqual(counted, 40)  # the grid also proves real edits are seen

    def test_observed_paths_use_the_spelling_the_folder_lists(self):
        tool = 'PowerShell' if os.name == 'nt' else 'Bash'
        nfd = unicodedata.normalize('NFD', 'notes/örnek.md')
        self.note(nfd)
        plain = self.note('notes/a.md')
        cases = [(unicodedata.normalize('NFC', nfd), self.vault, nfd)]
        lower = Path(str(self.vault).lower())
        if (lower / 'notes/a.md').exists() and os.path.samefile(lower / 'notes/a.md', plain):
            cases.append((lower / 'notes/a.md', lower, 'notes/a.md'))  # a case-insensitive volume
        for named, cwd, expected in cases:
            with self.subTest(expected):
                observed = set()
                rows = claude_turn(f'echo x >> "{named}"', self.issued, self.issued + 6, tool, cwd)
                self.assertIsNotNone(self.probe(rows, observed_paths=observed))
                self.assertEqual(observed, {expected})

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell backslash paths')
    def test_powershell_double_quoted_edits_are_seen(self):
        note = self.note('Kasa Adim/İş Notu.md')
        os.utime(note, (self.issued + 3, self.issued + 3))
        for command in (
            r'Set-Location "Kasa Adim\"; Add-Content "İş Notu.md" x',
            'powershell -Command "Add-Content -Path `"Kasa Adim\\İş Notu.md`" -Value `"x`""',
        ):
            with self.subTest(command=command):
                rows = claude_turn(command, self.issued, self.issued + 6, 'PowerShell', self.vault)
                self.assertIsNotNone(self.probe(rows))

    def test_long_whitespace_and_quote_runs_scan_in_linear_time(self):
        # Such a command, written by an agent that followed injected text, once held the Stop hook for minutes.
        self.note('notes/a.md')
        head, tail = 'cd notes\n', '\nprintf x >> a.md'
        room = 64 * 1024 - len(head) - len(tail) - 8
        shapes = {
            'blank lines': '\n' * room,
            'whitespace-only lines': '\n  ' * (room // 3),
            'CRLF blank lines': '\r\n' * (room // 2),
            'tab and blank lines': '\t\n' * (room // 2),
            'escaped double quotes': '"' + '\\"' * (room // 2 - 1),
            'backslashes after cd': 'cd ' + '\\' * (room - 3),
            'escaped blanks after cd': 'cd ' + 'a\\ ' * (room // 3 - 1),
            'cd and backslash runs': ';cd \\' * (room // 5),
        }
        for name, run in shapes.items():
            with self.subTest(shape=name):
                command = head + run + tail
                self.assertLessEqual(len(command), 64 * 1024)
                log = write_rows(self.root / 'log.jsonl',
                                 claude_turn(command, self.issued, self.issued + 6, cwd=self.vault))
                payload = json.dumps({'cwd': str(self.vault), 'transcript_path': log})
                try:
                    result = subprocess.run([sys.executable, '-c', TIMED_SCAN, str(SCRIPTS), payload, str(self.vault),
                                             str(self.state)], env=inherited_env(PYTHONIOENCODING='utf-8'),
                                            capture_output=True, text=True, timeout=CHILD_TIMEOUT)
                except subprocess.TimeoutExpired:
                    self.fail('shell_edit still scanning after %d s' % CHILD_TIMEOUT)
                self.assertEqual(result.returncode, 0, result.stderr)
                outcome = json.loads(result.stdout)
                self.assertLess(outcome['elapsed'], PROBE_LIMIT)
                # The directory change before the run still counts: the edit is seen.
                self.assertIsNotNone(outcome['result'])


BUSY = [{'type': 'subagent', 'status': 'running', 'description': 'TASK_TEXT_CANARY'}]


class BackgroundStopTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-stop-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        (self.vault / 'not.md').write_text('Rapor hazır.\n', encoding='utf-8')
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.addCleanup(os.umask, os.umask(0o077))

    def event(self, name, session='work', client='claude', **fields):
        args = [hook.__file__, '--vault', str(self.vault), '--state', str(self.state), '--harness', client]
        payload = dict(fields, hook_event_name=name, session_id=session, cwd=str(self.vault))
        output = io.StringIO()
        with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(output):
            hook.main()
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(output.getvalue())

    def receipt(self, summary):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.receipt('work-1', summary, ['not.md'], 'claude', session='work')

    def test_reminds_once_after_the_agent_is_done(self):
        self.event('PostToolUse')
        for tasks in (BUSY, [{'type': 'workflow', 'status': 'running'}]):
            self.assertEqual(self.event('Stop', background_tasks=tasks), {})
        events = [json.loads(p.read_bytes()) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertCountEqual([e['event'] for e in events], ['PostToolUse', 'Stop', 'Stop'])
        self.assertNotIn('TASK_TEXT_CANARY', json.dumps(events))
        self.assertEqual(self.event('Stop', background_tasks=[])['decision'], 'block')
        self.assertEqual(self.event('Stop'), {})

    def test_receipt_written_during_the_wait_is_enough(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=[]), {})
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.edited')))

    def test_continued_stop_closes_its_window_while_an_agent_runs(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop')['decision'], 'block')
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=BUSY, stop_hook_active=True), {})
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.edited')))

    def test_learning_reminder_waits_too(self):
        self.event('PostToolUse')
        self.receipt('Rapor güncellendi.\nÖğrenilen: Özet önce yazılır.')
        self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.assertIn('Learnings were reported', self.event('Stop')['reason'])

    def test_shell_edit_seen_at_the_pause_is_not_lost(self):
        with patch.object(hook, '_shell_edit', return_value={'at': time.time(), 'knowledge': False}):
            self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.assertEqual(self.event('Stop')['decision'], 'block')

    def test_deferred_mode_leaves_no_notice_during_the_wait(self):
        os.environ['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.event('PostToolUse')
        for tasks, expected in ((BUSY, False), ([], True)):
            self.event('Stop', background_tasks=tasks)
            self.assertEqual(any((self.state / 'receipt-reminders').glob('*.pending-receipt')), expected)

    def test_everything_else_reminds_as_before(self):
        controls = [None, [], 'running', [None], [{'type': 'subagent', 'status': 'completed'}],
                    [{'type': 'shell', 'status': 'running'}], [{'type': 'monitor', 'status': 'running'}]]
        for i, (client, tasks) in enumerate([*(('claude', tasks) for tasks in controls), ('codex', BUSY)]):
            with self.subTest(client=client, tasks=tasks):
                self.event('PostToolUse', str(i), client)
                self.assertEqual(self.event('Stop', str(i), client, background_tasks=tasks)['decision'], 'block')

if __name__ == '__main__':
    unittest.main()
