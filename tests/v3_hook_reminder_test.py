"""Stop asks once for a missing receipt or an undistilled learning, for Claude and Codex."""
import json
import os
import re
import shutil
import time
import unittest

from v3_hook_test import CLI, HookCase, digest, load_hook, session_key
from v3_package_helpers import run_python

LEARNED = 'Refactor bitti.\nÖğrenilen: WAL timeout en az 5 sn.'
NO_RECEIPT = 'no receipt was written'
UNDISTILLED = 'Learnings were reported'


class ReminderCase(HookCase):
    def edit(self, session, harness='claude', path=None, **fields):
        """The editor tool has changed a file, or this note of the vault."""
        if path is not None:
            fields.update(cwd=str(self.vault), tool_input=(
                {'file_path': str(self.vault / path)} if harness == 'claude' else
                {'command': f'*** Begin Patch\n*** Update File: {path}\n@@\n-a\n+b\n*** End Patch'}))
        return self.lifecycle('PostToolUse', session, harness, **fields)

    def stop(self, session, harness='claude', **fields):
        return self.lifecycle('Stop', session, harness, **fields)

    def prompt(self, session, text='Next', harness='claude'):
        return json.dumps(self.lifecycle('UserPromptSubmit', session, harness, prompt=text), ensure_ascii=False)

    def assertAsked(self, session, words, harness='claude', **fields):
        answer = self.stop(session, harness, **fields)
        self.assertEqual(answer.get('decision'), 'block')
        self.assertIn(words, answer['reason'])
        return answer

    def write(self, path, text='# Not\n', age=None):
        note = self.vault / path
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(text, encoding='utf-8')
        if age is not None:
            before = time.time() - age
            os.utime(note, (before, before))


class ReceiptReminderTest(ReminderCase):
    def setUp(self):
        super().setUp()
        self.engine = self.seed()
        self.receipts = 0

    def receipt(self, session, summary='Edited the task note.', refs=('notes/task.md',), harness='claude'):
        self.receipts += 1
        self.engine.receipt(f'receipt-{self.receipts}', summary, list(refs), harness, session=session_key(session))

    def test_opt_in_stop_notice_only_accompanies_a_missing_receipt(self):
        from beyin_v3_preferences import receipt_notice
        receipt_notice(self.state, 'on')
        for harness in ('claude', 'codex'):
            session = 'sensitive-project-' + harness
            self.assertEqual(self.stop(session, harness), {})
            self.edit(session, harness)
            answer = self.assertAsked(session, 'Receipt session=', harness)
            self.assertEqual(answer['systemMessage'], 'Beyin: iş kaydı yazılmadı. Ajana hatırlatıldı.')
            self.assertEqual(self.stop(session, harness), {})
        receipt_notice(self.state, 'off')
        self.edit('off')
        self.assertEqual(set(self.stop('off')), {'decision', 'reason'})

    def test_turn_notice_counts_distinct_paths_without_naming_them(self):
        from beyin_v3_preferences import receipt_notice
        receipt_notice(self.state, 'on')
        for harness in ('claude', 'codex'):
            name = 'turn-count-' + harness
            self.prompt(name, 'notları düzenle', harness)
            for path in ('notes/Müşteri-sırrı.md', 'notes/Genel.md', 'notes/Müşteri-sırrı.md'):
                self.write(path)
                self.edit(name, harness, path)
            self.receipt(name, 'İş bitti.', [path], harness)
            self.assertEqual(self.stop(name, harness),
                             {'systemMessage': 'Beyin: bu turda kasada 2 dosyada düzenleme gözlendi.'})
            self.assertEqual(self.stop(name, harness), {})
            self.prompt(name, 'soru', harness)
            self.assertEqual(self.stop(name, harness), {})

    def test_claude_context_mode_defers_receipt_once_and_keeps_retrieval(self):
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        reminder = 'Reminder from the previous turn'
        session = 'context-mode-private-session-id'
        self.edit(session)
        self.assertEqual(self.stop(session), {})
        self.assertEqual(self.stop(session), {})
        pending, = (self.state / 'receipt-reminders').glob('*.pending-receipt')
        self.assertEqual(pending.read_bytes(), b'')
        self.assertNotIn(session, pending.name)
        self.assertNotIn(reminder, self.prompt('unrelated', 'Nebula calibration'))
        self.assertNotIn(reminder, self.prompt(session, '<task-notification>done</task-notification>'))
        answer = self.lifecycle('UserPromptSubmit', session, prompt='Nebula calibration owner')
        self.assertNotIn('decision', answer)
        context = answer['hookSpecificOutput']['additionalContext']
        self.assertIn(reminder, context)
        self.assertIn('Nebula calibration owner is Synthetic Reviewer', context)
        self.assertNotIn(session, context)
        self.assertNotIn(reminder, self.prompt(session))
        self.edit('other-client', 'codex')
        self.assertAsked('other-client', 'Receipt session=', 'codex')

    def test_claude_context_mode_checks_receipt_and_opt_out_before_delivery(self):
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        for session, prompt in (('received', 'Next'), ('opted-out', '[KAYDETME] Next'), ('disabled', 'Next')):
            self.edit(session)
            self.assertEqual(self.stop(session), {})
            if session == 'received':
                self.receipt(session)
            if session == 'disabled':
                self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
            self.assertNotIn('Reminder from the previous turn', self.prompt(session, prompt))
            if session != 'disabled':
                self.assertNotIn('Reminder from the previous turn', self.prompt(session))

    def test_claude_context_mode_defers_learning_reminder_once(self):
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.edit('deferred')
        self.receipt('deferred', LEARNED)
        self.assertEqual(self.stop('deferred'), {})
        self.assertIn(UNDISTILLED, self.prompt('deferred'))
        self.assertNotIn(UNDISTILLED, self.prompt('deferred'))

    def test_only_a_receipt_of_this_client_and_session_closes_the_window(self):
        self.edit('receipted')
        self.receipt('receipted')
        self.assertEqual(self.stop('receipted'), {})
        self.edit('other-harness', 'codex')
        self.receipt('other-harness', harness='claude')
        self.assertAsked('other-harness', 'Receipt session=', 'codex')
        self.edit('no-session')
        self.engine.receipt('no-session', 'Edited the task note.', ['notes/task.md'], 'claude')
        self.assertAsked('no-session', 'Receipt session=')

    def test_stop_receipt_reminder_returns_in_each_new_edit_window(self):
        # A window that needed a reminder (and a learning reminder) closes like one that did not.
        for name, summary in (('reminded', 'Edited the task note.'), ('both-reminded', LEARNED)):
            with self.subTest(session=name):
                self.edit(name)
                self.assertAsked(name, 'Receipt session=')
                self.receipt(name, summary)
                if summary == LEARNED:
                    self.assertAsked(name, UNDISTILLED)
                self.assertEqual(self.stop(name), {})
                self.edit(name)
                self.assertAsked(name, NO_RECEIPT)
                if summary == LEARNED:
                    self.receipt(name, summary)
                    self.assertAsked(name, UNDISTILLED)

    def test_an_edit_after_the_receipt_of_the_same_turn_needs_another_one(self):
        self.edit('late')
        self.receipt('late', 'Edited.\nÖğrenilen: yok')
        self.edit('late')
        self.assertAsked('late', 'no receipt was written after the edits')
        # The answer to the reminder: the older receipt is not asked about.
        self.receipt('late', 'Edited again.\nÖğrenilen: yok (rutin)')
        self.assertEqual(self.stop('late', stop_hook_active=True), {})
        self.edit('late')
        self.assertAsked('late', NO_RECEIPT)
        self.receipt('late')
        self.assertEqual(self.stop('late'), {})

    def test_an_unanswered_late_edit_reminder_does_not_silence_the_next_window(self):
        self.edit('unanswered')
        self.receipt('unanswered')
        for _ in range(2):
            self.edit('unanswered')
            self.assertAsked('unanswered', NO_RECEIPT)
            self.assertEqual(self.stop('unanswered'), {})

    def test_the_session_card_or_the_lesson_after_the_receipt_needs_no_second_receipt(self):
        for path, reminded in (('🔮 850-Companion/Last-Session.md', False), ('knowledge/concepts/kilit.md', False),
                               ('knowledge/index.md', False), ('notes/task.md', True)):
            with self.subTest(path=path):
                name = 'closing-' + path
                self.edit(name)
                self.receipt(name)
                self.write(path)
                self.edit(name, path=path, tool_name='Write')
                self.assertEqual(bool(self.stop(name)), reminded)

    def test_claudes_own_memory_after_the_receipt_is_no_new_work(self):
        home = os.path.abspath('/home/u')  # with a drive on Windows, where /home/u alone is no absolute path
        for path, own in ((os.path.join(home, '.claude', 'projects', '-home-u-is', 'memory', 'MEMORY.md'), True),
                          (os.path.join(home, 'is', 'memory', 'a.md'), False)):
            with self.subTest(path=path):
                payload = {'tool_name': 'Write', 'tool_input': {'file_path': path}}
                self.assertEqual(self.hook._edits_only_session_notes(self.vault, payload), own)

    def test_a_lesson_declared_when_answering_a_reminder_stays_due(self):
        self.edit('stays-due')
        self.assertAsked('stays-due', NO_RECEIPT)
        self.receipt('stays-due', LEARNED)
        self.assertEqual(self.stop('stays-due', stop_hook_active=True), {})
        self.edit('stays-due')
        self.receipt('stays-due', 'Edited again.\nÖğrenilen: yok (rutin)')
        self.assertAsked('stays-due', UNDISTILLED)
        # Without further edits it comes at the next Stop, once.
        self.edit('chain')
        self.assertAsked('chain', 'knowledge/concepts/')
        self.receipt('chain', LEARNED)
        self.assertEqual(self.stop('chain', stop_hook_active=True), {})
        self.assertAsked('chain', UNDISTILLED)
        self.assertEqual(self.stop('chain'), {})

    def test_the_note_a_learning_reminder_asked_for_needs_no_second_receipt(self):
        for name, fields in (('continued-note', {'stop_hook_active': True}), ('fresh-note', {})):
            with self.subTest(session=name):
                self.edit(name)
                self.receipt(name, LEARNED)
                self.assertAsked(name, UNDISTILLED)
                self.edit(name)
                self.assertEqual(self.stop(name, **fields), {})
                self.assertEqual(self.stop(name), {})

    def test_a_receipt_seen_by_a_continued_stop_closes_the_window_and_the_gap(self):
        self.prompt('continued', 'update the calibration note')
        self.edit('continued')
        reason = self.assertAsked('continued', 'Receipt session=')['reason']
        session = re.search(r'Receipt session=([0-9a-f]{24});', reason).group(1)
        self.engine.receipt('gap', 'Edited the task note.', ['notes/task.md'], 'claude', session=session)
        self.assertEqual(self.stop('continued', stop_hook_active=True), {})
        self.assertEqual(self.hook.drain_queue(self.vault, self.state)['failed'], 0)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(gaps['potential_missing_receipts'], 0)
        self.prompt('continued')
        self.edit('continued')
        self.assertAsked('continued', NO_RECEIPT)

    def test_a_declared_learning_needs_a_knowledge_note_of_this_window(self):
        human = ('🧠 500-Knowledge/Ajanlar/wal.md', '500-Knowledge/Ajanlar/wal.md')
        other, generated = ('notes/500-Knowledge-plan.md',), ('knowledge/index.md', 'knowledge/log.md')
        for name, summary, written, refs, asked in (
                ('no note', LEARNED, (), (), UNDISTILLED),
                ('none with a reason', 'Bugfix.\nÖğrenilen: Yok (rutin hata düzeltmesi)', (), (), None),
                ('bare none', 'Bugfix.\nÖğrenilen: Yok', (), (), 'Öğrenilen: yok'),
                ('concept', LEARNED, ('knowledge/concepts/wal.md',), ('knowledge/concepts/wal.md',), None),
                ('human root', LEARNED, human[:1], human[:1], None),
                ('plain human root', LEARNED, human[1:], human[1:], None),
                ('other root', LEARNED, other, other, UNDISTILLED),
                # A V2 compiler run, git pull or iCloud sync touches these; nothing was distilled.
                ('generated', LEARNED, generated, generated[:1], UNDISTILLED)):
            with self.subTest(name):
                self.edit(name)
                for path in written:
                    self.write(path)
                self.receipt(name, summary, ('notes/task.md', *refs))
                if asked:
                    self.assertAsked(name, asked)
                self.assertEqual(self.stop(name), {})

    def test_stop_knowledge_reminder_does_not_accept_untouched_refs(self):
        for harness in ('claude', 'codex'):
            for root in ('knowledge/concepts', '500-Knowledge', '🧠 500-Knowledge'):
                with self.subTest(harness=harness, root=root):
                    name = f'old-{harness}-{root}'
                    path = f'{root}/existing-{harness}.md'
                    self.write(path)
                    os.utime(self.vault / path, (0, 0))
                    self.edit(name, harness)
                    self.receipt(name, LEARNED, [path], harness)
                    self.assertAsked(name, UNDISTILLED, harness)
                    self.assertEqual(self.stop(name, harness), {})

    def test_a_knowledge_note_the_editor_wrote_counts_by_its_path(self):
        # The write precedes the PostToolUse that opens the window, so its file time cannot show it. The
        # path of the tool can: Claude file_path, Codex patch header, there also after the fifth file (#509).
        others = ''.join(f'*** Update File: notes/file{i}.md\n+change {i}\n' for i in range(1, 6))
        for name, harness, path, header, cited in (
                ('claude', 'claude', '🧠 500-Knowledge/Öğrenim-claude.md', None, True),
                ('codex', 'codex', '🧠 500-Knowledge/Öğrenim-codex.md', '*** Add File: ', True),
                ('sixth file', 'codex', 'knowledge/concepts/sqlite-wal.md', others + '*** Update File: ', True),
                ('not cited', 'claude', '🧠 500-Knowledge/Ajanlar/wal.md', None, False),
                ('not cited, plain root', 'claude', '500-Knowledge/Ajanlar/wal.md', None, False)):
            with self.subTest(name):
                self.write(path, age=10)
                change = {'file_path': str(self.vault / path)} if header is None else {
                    'command': f'*** Begin Patch\n{header}{path}\n+WAL\n*** End Patch\n'}
                self.edit(name, harness, tool_input=change, cwd=str(self.vault))
                self.receipt(name, LEARNED, [path] if cited else ['notes/task.md'], harness)
                self.assertEqual(self.stop(name, harness), {})

    def test_stop_knowledge_reminder_reads_every_receipt_of_the_window(self):
        # #1517: a later receipt that cites the note written with note-edit closes the window; a later
        # declared learning after an earlier 'Öğrenilen: yok' still needs a note.
        interim = 'Ara sonuç.\nÖğrenilen: yok (kalıcı öğrenim yok).'
        for name, before, after, asked in (
                ('later-cites', [LEARNED], [LEARNED], None),
                ('middle-none', [LEARNED, interim], [LEARNED], None),
                ('none-then-learned', [interim, LEARNED], [], UNDISTILLED),
                ('learned-then-bare', [LEARNED, 'Bitti.\nÖğrenilen: Yok'], [], UNDISTILLED)):
            with self.subTest(case=name):
                self.edit(name)
                for summary in before:
                    self.receipt(name, summary)
                for summary in after:
                    note = f'knowledge/concepts/{name}.md'
                    self.engine.note_create(note, 'WAL timeout en az 5 sn.', {'id': name})
                    self.receipt(name, summary, [note])
                if asked:
                    self.assertAsked(name, asked)
                self.assertEqual(self.stop(name), {})


class ReminderStateTest(ReminderCase):
    """Without an index: the reminder needs none."""

    def test_stop_receipt_reminder_blocks_once_for_claude_and_codex(self):
        for harness in ('claude', 'codex'):
            session = 'reminder-' + harness
            self.assertEqual(self.edit(session, harness), {})
            queued = len(self.queued())
            reason = self.assertAsked(session, f'receipt --harness {harness} --session {session_key(session)}',
                                      harness)['reason']
            self.assertIn('--event-id EVENT_ID --summary "Work result" --ref PATH', reason)
            # The hook subprocess sees only the isolated PATH, so ask for the launcher there.
            cli = self.hook._local_cli('python3 beyin.py', which=lambda name: shutil.which(name, path=self.env['PATH']))
            self.assertIn(cli + ' receipt --file RECEIPT_JSON --harness ' + harness, reason)
            self.assertIn('Receipt session=' + session_key(session) + ';', reason)
            for words in ('separate line in the receipt summary', 'Learned:', 'Öğrenilen: yok (<reason>)'):
                self.assertIn(words, reason)
            # The Stop checkpoint is queued before any reminder work.
            self.assertEqual(len(self.queued()), queued + 1)
            self.edit(session, harness)
            self.assertEqual(self.stop(session, harness), {})
        # Other harnesses have no Stop block contract here.
        for harness in ('hermes', 'opencode', 'omp'):
            self.edit('other-' + harness, harness)
            self.assertEqual(self.stop('other-' + harness, harness), {})

    def test_reminder_command_uses_the_py_launcher_only_on_windows_that_has_it(self):
        hook, text = load_hook(), 'run python3 beyin.py receipt'
        found, missing = (lambda name: name), (lambda name: None)
        self.assertEqual(hook._local_cli(text, 'nt', found), 'run py -3 beyin.py receipt')
        self.assertEqual(hook._local_cli(text, 'nt', missing), 'run python beyin.py receipt')
        self.assertEqual(hook._local_cli(text, 'posix', found), text)

    def test_installed_hook_reminds_in_real_processes(self):
        self.install()
        script = self.vault / '.claude/scripts/beyin_v3_hook.py'
        self.write('notes/synthetic.md')
        self.assertEqual(self.edit('installed', path='notes/synthetic.md', tool_name='Write', script=script), {})
        self.assertAsked('installed', 'Receipt session=', script=script)

    def test_stop_receipt_reminder_passes_without_edits(self):
        self.assertEqual(self.stop('no-edits'), {})
        # The global bridge (--metadata-only) keeps no reminder state.
        self.edit('bridged', extra=['--metadata-only'])
        self.assertEqual(self.stop('bridged'), {})
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_stop_receipt_reminder_fails_open_on_broken_runtime_state(self):
        self.edit('broken')
        database = self.state / 'memory.sqlite3'
        database.write_bytes(b'not a sqlite database')
        self.assertEqual(self.stop('broken'), {})
        database.unlink()
        self.assertAsked('broken', 'Receipt session=')

    def test_stop_receipt_reminder_honours_user_opt_out(self):
        for session, harness, prompt in (('opt-out', 'codex', 'bunu [kaydetme]'),
                                         ('alias', 'claude', 'skip this one [NoSave]'),
                                         ('case', 'claude', 'Bunu lütfen [KAYDETME]')):
            with self.subTest(prompt=prompt):
                self.prompt(session, prompt, harness)
                self.edit(session, harness)
                self.assertEqual(self.stop(session, harness), {})
                self.assertTrue((self.state / 'receipt-reminders' / (digest(session) + '.optout')).exists())
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.edit('env-opt-out')
        self.assertEqual(self.stop('env-opt-out'), {})
        del self.env['BEYIN_V3_NO_RECEIPT_REMINDER']
        self.assertEqual(self.stop('env-opt-out'), {})

    def test_kaydetme_is_kept_while_the_reminder_or_the_sync_is_off(self):
        self.seed()
        preferences = self.vault / '.beyin-preferences.json'
        for off in ('reminder', 'sync'):
            if off == 'reminder':
                self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
            else:
                del self.env['BEYIN_V3_NO_RECEIPT_REMINDER']
                preferences.write_text(json.dumps({'auto_sync': False}), encoding='utf-8')
            for harness, event in (('antigravity', 'PreInvocation'), ('claude', 'UserPromptSubmit'),
                                   ('codex', 'UserPromptSubmit')):
                for prompt, kept in (('[KAYDETME] fix the note', True), ('fix the note', False)):
                    with self.subTest(harness=harness, off=off, prompt=prompt):
                        session = f'optout-{harness}-{off}-{kept}'
                        self.lifecycle(event, session, harness, extra=['--event', event], conversationId=session,
                                       invocationNum=0, cwd=str(self.vault), prompt=prompt, lastUserInput=prompt)
                        marker = self.state / 'receipt-reminders' / (digest(session) + '.optout')
                        self.assertEqual(marker.exists(), kept)

    def test_stop_receipt_reminder_quiet_paths_keep_the_one_reminder(self):
        self.edit('quiet')
        self.assertEqual(self.stop('quiet', stop_hook_active=True), {})
        self.assertEqual(self.stop('quiet', extra=['--metadata-only']), {})
        preferences = self.vault / '.beyin-preferences.json'
        preferences.write_text(json.dumps({'auto_sync': False}), encoding='utf-8')
        self.assertEqual(self.stop('quiet'), {})
        preferences.unlink()
        self.assertAsked('quiet', 'Receipt session=')

    def test_stop_receipt_reminder_sees_cli_writes_from_the_claude_bash_tool(self):
        # #212: Bash is not a PostToolUse matcher. A source write through beyin.py names its Claude
        # session through CLAUDE_CODE_SESSION_ID, so Stop sees it; other shells mark nothing.
        def write(name, session=None):
            env = dict(self.env, **({'CLAUDE_CODE_SESSION_ID': session} if session else {}))
            note = {'source': 'notes/' + name + '.md', 'text': '# Synthetic ' + name + '\n'}
            return run_python(CLI, [*self.place(), 'note-create', '--file', '-'], self.vault, env, note).returncode
        reminders = self.state / 'receipt-reminders'
        self.prompt('bash-write', 'not yaz')
        self.assertEqual(write('bash-write', 'bash-write'), 0)
        self.assertAsked('bash-write', 'Receipt session=')
        # A refused write and a write from the user's own terminal leave no edit window.
        self.prompt('refused', 'tekrar yaz')
        self.assertNotEqual(write('bash-write', 'refused'), 0)
        self.assertEqual(write('terminal'), 0)
        self.assertEqual(self.stop('refused'), {})
        self.assertEqual([path.name for path in reminders.glob('*.edited')], [digest('bash-write') + '.edited'])
        # The user opt-out covers this path too.
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.assertEqual(write('opted-out', 'opted-out'), 0)
        self.assertFalse((reminders / (digest('opted-out') + '.edited')).exists())

    def test_knowledge_update_requires_a_recent_file_not_a_ref_alone(self):
        receipt = {'refs': ['knowledge/concepts/existing.md']}
        note = self.vault / receipt['refs'][0]
        note.parent.mkdir(parents=True)
        self.assertFalse(self.hook._has_knowledge_update(None, receipt, 20))
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 20))
        note.write_text('# Existing\n', encoding='utf-8')
        os.utime(note, (10, 10))
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 20))
        note.write_text('# Updated\nNew knowledge.\n', encoding='utf-8')
        os.utime(note, (30, 30))
        self.assertTrue(self.hook._has_knowledge_update(self.vault, receipt, 20))
        # A parallel session's recent note does not count when this receipt does not cite it (#509).
        self.assertFalse(self.hook._has_knowledge_update(self.vault, {'refs': ['notes/task.md']}, 20))
        note.unlink()
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 20))

    def test_generated_view_does_not_satisfy_stop_like_doctor_skips_it(self):
        folder = self.vault / 'knowledge/concepts'
        for path, text, counts in (('concepts/view.MD', '---\n{"generated": true}\n---\n# View\n', False),
                                   ('INDEX.MD', '# Index\n', False),
                                   ('concepts/wal.MD', '---\nid: wal\n---\n# WAL\n', True)):
            with self.subTest(path=path):
                self.write('knowledge/' + path, text)
                os.utime(self.vault / 'knowledge' / path, (30, 30))
                self.assertIs(self.hook._has_knowledge_update(self.vault, {'refs': ['knowledge/' + path]}, 20), counts)
        for name, counts in (('view.MD', False), ('wal.MD', True)):
            edit = {'hook_event_name': 'PostToolUse', 'tool_input': {'file_path': str(folder / name)}}
            self.assertIs(self.hook._edits_knowledge(self.vault, edit), counts)

    def test_knowledge_update_rejects_symlink_and_nonknowledge_target(self):
        self.seed()
        folder = self.vault / 'knowledge/concepts'
        folder.mkdir(parents=True)
        alias = folder / 'alias.md'
        try:
            alias.symlink_to(self.vault / 'notes/task.md')
        except OSError:
            self.skipTest('symlinks unavailable')
        receipt = {'refs': ['knowledge/concepts/alias.md']}
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 0))
        alias.unlink()
        folder.rmdir()
        folder.symlink_to(self.vault / 'notes', target_is_directory=True)
        receipt = {'refs': ['knowledge/concepts/task.md']}
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 0))

    def test_learning_declaration_reads_only_the_label_line(self):
        from beyin_v3_learning import receipt_learning
        cases = {
            # Declared learnings the first regex missed.
            'Learned: WAL needs a 5 second busy timeout': True,
            '- Öğrenilen — WAL timeout en az 5 sn': True,
            'Öğrenilen: yoklama akışı artık idempotent': True,
            'ÖĞRENİLEN: WAL timeout': True,
            'KALICI ÖĞRENİM: WAL timeout': True,
            # Explicit "no learning" answers and non-labels the first regex flagged.
            'Öğrenilen: Hiçbiri': False,
            'ÖĞRENİLEN: HİÇBİRİ': False,
            'Öğrenilen: kalıcı öğrenim bulunmadı': False,
            'Yapılan: fix.\nÖğrenilen:\n\nAçık kalan: testler': False,
            'Fixed machine learning: pipeline config': False,
            'Tuned learning-rate schedule in the trainer': False,
            'Ders-plan sayfası düzeltildi': False,
            'Öğrenilen: yok.': False,
            # A parenthetical only explains a "none" answer; text after it is still a learning.
            'Öğrenilen: yok (rutin kontrol)': False,
            'Öğrenilen: yok (ayrıntı araştırma notunda).': False,
            'Learned: none (routine check)': False,
            'Öğrenilen: yok (rutin) ama WAL timeout en az 5 sn': True,
            'Öğrenilen: yoklama (idempotent) akışı': True,
        }
        for summary, expected in cases.items():
            with self.subTest(summary=summary):
                self.assertIs(receipt_learning(summary)[0] == 'declared', expected)


if __name__ == '__main__':
    unittest.main()
