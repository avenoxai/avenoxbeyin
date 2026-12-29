#!/usr/bin/env python3
"""scheduled-check (#267): sync then doctor for an OS scheduler; opt-in OS notification on a change."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_in_process import beyin_here, run_here
from v3_package_helpers import ScratchDirectory, build_package, inherited_env, run_installer, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
PRIVATE = 'Maas-Butce'  # a note name that must never reach a notification
SECRET = 'sk-ant-api03-parola-GIZLI'  # a conflicted note whose name looks like a secret


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scheduled = load('beyin_v3_scheduled_under_test', SCRIPTS / 'beyin_v3_scheduled.py')
entry = load('beyin_entry_under_test', ROOT / 'scripts/beyin_entry.py')

HEALTHY = {'sync': {'status': 'succeeded', 'conflicts': [], 'warnings': []}, 'doctor': {'status': 'observed_metadata'}}
TROUBLED = {'sync': {'status': 'conflict', 'warnings': [],
                     'conflicts': [{'id': 'a', 'reason': PRIVATE}, {'source': 'notes/' + PRIVATE + '.md'}]},
            'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE], 'hook_paths': {'status': 'stale'}}}


class CliTest(unittest.TestCase):
    """The real CLI against a synthetic vault: exit codes, the record, the lock, doctor."""

    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-scheduled-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/a.md').write_text('---\n{"id": "a"}\n---\nSynthetic note.\n', encoding='utf-8')
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONIOENCODING='utf-8')

    def arguments(self, *args):
        return ['--vault', str(self.vault), '--state', str(self.state), *args]

    def cli(self, *args):
        """A process, as the OS scheduler starts it."""
        return run_python(CLI, self.arguments(*args), ROOT, self.env)

    def here(self, *args):
        """The same command in this process, with the children it starts."""
        def child(argv, **options):
            return run_here(argv[1], argv[2:], ROOT, self.env)

        def prepare():
            sys.path.insert(0, str(SCRIPTS))
            import beyin_v3_scheduled
            sys.path.remove(str(SCRIPTS))
            beyin_v3_scheduled.subprocess = mock.Mock(wraps=subprocess, run=child)
        return run_here(CLI, self.arguments(*args), ROOT, self.env, prepare=prepare)

    def doctor(self):
        return json.loads(self.here('doctor').stdout)['scheduled_check']

    def lock_file(self, age):
        """A lock file left by a run that died: no OS lock behind it."""
        self.state.mkdir(parents=True)
        lock = self.state / 'scheduled-check.lock'
        lock.write_text('12345', encoding='ascii')
        old = time.time() - age
        os.utime(lock, (old, old))
        return lock

    def test_healthy_run_is_recorded_and_shown_by_doctor_without_touching_notes(self):
        self.assertEqual(self.doctor(), {'status': 'never_run'})
        before = {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()}
        ran = self.cli('scheduled-check')
        self.assertEqual(ran.returncode, 0, ran.stderr)
        record = json.loads(ran.stdout)
        self.assertEqual((record['status'], record['sync_status'], record['issues']), ('ok', 'succeeded', {}))
        self.assertEqual(before, {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()})
        self.assertNotIn('notification', record, 'no notification without --notify')
        shown = self.doctor()
        self.assertEqual((shown['status'], shown['finished_at'], shown['age_hours']), ('ok', record['finished_at'], 0))

    def test_needs_attention_exits_four_and_a_usage_error_keeps_two(self):
        (self.vault / 'notes/b.md').write_text('---\n{"id": "a"}\n---\nSame id, other text.\n', encoding='utf-8')
        ran = self.cli('scheduled-check')
        self.assertEqual(ran.returncode, 4, ran.stdout + ran.stderr)
        record = json.loads(ran.stdout)
        self.assertEqual((record['status'], record['issues']), ('needs_attention', {'sync_degraded': 2}))
        typo = self.cli('scheduled-check', '--notfy')
        self.assertEqual(typo.returncode, 2, 'argparse owns 2; it must never mean "needs attention"')
        self.assertEqual(json.loads((self.state / 'scheduled-check.json').read_text(encoding='utf-8'))['finished_at'],
                         record['finished_at'], 'a usage error records nothing')
        # The installed entry point calls main(return_result=True) in human mode.
        cli = load('beyin_v3_cli_under_test', CLI)
        with mock.patch.dict(os.environ, {'BEYIN_V3_NO_SPAWN': '1'}):
            result, code = cli.main(self.arguments('scheduled-check'), return_result=True)
        self.assertEqual((result['status'], code), ('needs_attention', 4))
        text = entry.human_result(result, 'scheduled-check')
        self.assertNotIn('tamamlanamadi', text)
        self.assertIn('beyin.py doctor', text)
        self.assertIn('tamamlanamadı', entry.human_result({'status': 'error', 'error': 'RuntimeError'}, 'scheduled-check'))

    def test_a_damaged_index_is_a_finding_and_the_last_healthy_record_does_not_stay(self):
        self.assertEqual(self.here('scheduled-check').returncode, 0)
        index = self.state / 'memory.sqlite3'
        healthy = index.read_bytes()
        for damaged in (b'not a database' * 40, healthy[:len(healthy) // 2]):
            with self.subTest(size=len(damaged)):
                index.write_bytes(damaged)
                ran = self.here('scheduled-check')
                self.assertEqual(ran.returncode, 4, ran.stdout + ran.stderr)
                record = json.loads(ran.stdout)
                self.assertEqual((record['status'], record['sync_status'], record['issues']),
                                 ('needs_attention', 'succeeded', {'index_rebuilt': 1}))
                self.assertEqual(self.doctor()['issues'], {'index_rebuilt': 1})
                self.assertIn(damaged, [path.read_bytes() for path in self.state.glob('memory.sqlite3.bozuk*')])
                self.assertIn('Beyin: yeniden kurulan arama dizini (1) - ayrinti: beyin.py doctor',
                              scheduled.session_notice(self.state))
                self.assertEqual(self.here('scheduled-check').returncode, 0)

    def test_a_running_check_skips_and_a_dead_runs_lock_file_does_not(self):
        lock = self.lock_file(age=30)
        first = self.here('scheduled-check')
        self.assertEqual(first.returncode, 0, first.stderr)
        holder = subprocess.Popen(
            [sys.executable, '-c', 'import sys, beyin_v3_scheduled as m\nh = open(sys.argv[1], "a+b")\n'
             'print(m._lock(h), flush=True)\nsys.stdin.read()', str(lock)], cwd=SCRIPTS,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait, 30)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline().strip(), 'True')
        held = self.cli('scheduled-check')
        self.assertEqual(held.returncode, 3, held.stderr)
        self.assertEqual(json.loads(held.stdout), {'status': 'already_running'})
        self.assertTrue(lock.exists(), 'another run\'s lock is never deleted')
        holder.stdin.close()
        holder.wait(30)
        after = self.here('scheduled-check')
        self.assertEqual(after.returncode, 0, after.stderr)  # the OS released the lock with its holder

    def test_runs_started_together_over_an_old_lock_file_never_crash(self):
        self.lock_file(age=3 * 3600)
        runs = [subprocess.Popen([sys.executable, str(CLI), *self.arguments('scheduled-check')], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, encoding='utf-8', env=self.env) for _ in range(3)]
        results = [(run.wait(300), run.communicate()) for run in runs]
        codes = {code for code, _ in results}
        self.assertLessEqual(codes, {0, 3}, results)
        self.assertIn(0, codes)

    def test_doctor_passes_only_known_fields(self):
        self.state.mkdir(parents=True)
        (self.state / 'scheduled-check.json').write_text(json.dumps({
            'schema': 1, 'status': 'error', 'finished_at': '2026-01-01T00:00:00Z', 'error': 'notes/' + PRIVATE + '.md',
            'issues': {'sync_conflict': 2, 'injected': 9, 'task': 'many'}, 'note': PRIVATE,
            'notification': '<b>x</b>', 'told_at': 'yesterday'}), encoding='utf-8')
        shown = self.doctor()
        self.assertEqual(set(shown), {'status', 'finished_at', 'age_hours', 'notify', 'issues', 'error'})
        self.assertEqual((shown['issues'], shown['error'], shown['notify']), ({'sync_conflict': 2}, 'other', False))
        self.assertNotIn(PRIVATE, json.dumps(shown))
        (self.state / 'scheduled-check.json').write_text('{"status": "ok", "finished_at": 7}', encoding='utf-8')
        self.assertEqual(self.doctor(), {'status': 'unreadable'})


class RunCase(unittest.TestCase):
    """run() with the answers of sync and doctor given and the notifier replaced."""

    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-scheduled-notify-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.shown = []
        self.answer = 'shown'
        self.now = 1_800_000_000
        path = mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path])
        path.start()
        self.addCleanup(path.stop)

    def display(self, text):
        self.shown.append(text)
        return self.answer

    def step(self, outputs, notify=True, days=1):
        """One check; a command without an answer in `outputs` exits 1."""
        def child(argv, **options):
            command = argv[-1]
            self.assertEqual(argv, [sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                                    command])
            return subprocess.CompletedProcess(argv, int(command not in outputs), json.dumps(outputs.get(command)))
        self.now += days * 86400
        with mock.patch.object(scheduled.subprocess, 'run', child):
            return scheduled.run(self.vault, self.state, CLI, notify=notify, now=self.now, display=self.display)


class NotifyTest(RunCase):
    """When it speaks, what it says."""

    def test_only_a_change_or_a_weekly_reminder_speaks(self):
        notice = self.state / 'scheduled-notice.json'
        for outputs, days, sent in ((HEALTHY, 1, 0), (TROUBLED, 1, 1), (TROUBLED, 6, 1),
                                    (TROUBLED, 1, 2), (HEALTHY, 1, 3), (HEALTHY, 1, 3)):
            with self.subTest(days=days, sent=sent):
                _, code = self.step(outputs, days=days)
                self.assertEqual((code, len(self.shown)), (0 if outputs is HEALTHY else 4, sent))
        for part in ('sync cakismasi (2)', 'hook uyarisi (1)', 'skill/talimat cakismasi (1)', 'beyin.py doctor'):
            self.assertIn(part, self.shown[0])
        self.assertIn('hatirlatma', self.shown[1])
        self.assertEqual(self.shown[2], 'Beyin: sorunlar giderildi, kasa saglikli.')
        self.assertFalse(notice.exists(), 'recovery takes back the unsaid line')
        self.assertFalse(any(PRIVATE in text or '.md' in text for text in self.shown))

    def test_a_new_kind_speaks_once_while_another_problem_is_open(self):
        skill = {'sync': HEALTHY['sync'], 'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE]}}
        both = {'sync': {'status': 'conflict', 'conflicts': [{'id': 'a'}]}, 'doctor': skill['doctor']}
        more = {'sync': {'status': 'conflict', 'conflicts': [{'id': 'a'}, {'id': 'b'}]}, 'doctor': skill['doctor']}
        self.step(skill)
        self.assertTrue(scheduled.session_notice(self.state))
        self.step(both)
        self.assertIn('skill/talimat cakismasi (1)', self.shown[1])
        self.assertIn('kullaniciya soyle: Beyin: sync cakismasi (1)', scheduled.session_notice(self.state))
        for outputs in (both, skill, more, skill):  # heals, comes back, grows: the kind was already said
            self.step(outputs)
        self.assertEqual((len(self.shown), scheduled.session_notice(self.state)), (2, ''))
        self.step(skill, days=7)
        self.assertTrue(self.shown[2].startswith('Beyin (hatirlatma): skill/talimat'))
        self.step(both)
        self.assertEqual(len(self.shown), 4, 'the reminder no longer named it, so its return is new')
        self.step(HEALTHY)
        self.step(skill)
        self.step(both)
        self.assertEqual(len(self.shown), 7, 'a recovery forgets what was said')

    def test_an_unsaid_health_line_drops_resolved_issues_without_notifying_again(self):
        skill = {'sync': HEALTHY['sync'], 'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE]}}
        first, _ = self.step(TROUBLED)
        record, code = self.step(skill)
        self.assertEqual((code, record['issues']), (4, {'skill_or_instruction': 1}))
        self.assertEqual(record['told_at'], first['told_at'])
        self.assertEqual(record['told_issues'], first['told_issues'])
        self.assertTrue(record['session_notice_pending'])
        self.assertEqual(len(self.shown), 1)
        line = scheduled.session_notice(self.state)
        self.assertIn('Beyin: skill/talimat cakismasi (1) - ayrinti: beyin.py doctor', line)
        self.assertNotIn('sync cakismasi', line)
        self.assertNotIn('hook uyarisi', line)
        self.step(TROUBLED)
        self.assertEqual((len(self.shown), scheduled.session_notice(self.state)), (1, ''))
        self.step(skill, days=5)
        self.assertEqual(len(self.shown), 2)
        self.assertIn('hatirlatma', self.shown[1])

    def test_notice_timeout_records_an_error_before_sending_and_retries_once(self):
        self.state.mkdir()
        with scheduled._notice_lock(self.state) as busy:
            self.assertTrue(scheduled._lock(busy))
            with mock.patch.object(scheduled, 'time', wraps=time) as clock:
                clock.monotonic.side_effect = [0, 3]
                record, code = self.step(TROUBLED)
        self.assertEqual((record['status'], record['error'], code), ('error', 'OSError', 1))
        self.assertEqual(self.shown, [])
        saved = scheduled._read(self.state / scheduled.RECORD_FILE)
        self.assertEqual(saved['status'], 'error')
        self.assertNotIn('told_at', saved)
        self.assertFalse((self.state / scheduled.NOTICE_FILE).exists())
        self.step(TROUBLED)
        self.step(TROUBLED)
        self.assertEqual(len(self.shown), 1)
        self.assertTrue(scheduled.session_notice(self.state))
        self.assertEqual(scheduled.session_notice(self.state), '')

    def test_session_can_claim_the_line_during_desktop_delivery(self):
        def claim(text):
            self.assertIn(text, scheduled.session_notice(self.state))
            return 'shown'

        with mock.patch.object(self, 'display', claim):
            record, _ = self.step(TROUBLED)
        self.assertEqual(record['notification'], 'shown')
        self.assertFalse(record['session_notice_pending'])
        self.assertEqual(scheduled.session_notice(self.state), '')

    def test_failed_queue_refresh_preserves_the_previous_delivery(self):
        previous, _ = self.step(TROUBLED)
        with mock.patch.object(scheduled, 'remove_file', side_effect=OSError(PRIVATE)):
            record, code = self.step(HEALTHY)
        self.assertEqual((code, record['status'], record['error']), (1, 'error', 'OSError'))
        self.assertEqual(record['told_at'], previous['told_at'])
        self.assertEqual(record['told_status'], 'needs_attention')
        self.assertNotIn(PRIVATE, json.dumps(record))
        self.assertEqual(len(self.shown), 1)
        self.step(HEALTHY)
        self.assertEqual(len(self.shown), 2)
        self.assertEqual(scheduled.session_notice(self.state), '')

    def test_session_start_during_refresh_cannot_say_the_same_warning_twice(self):
        skill = {'sync': HEALTHY['sync'], 'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE]}}
        self.step(TROUBLED)
        write = scheduled._write
        sessions = []

        def start_before_save(path, value):
            if path.name == scheduled.NOTICE_FILE:
                sessions.append(scheduled.session_notice(self.state))
            write(path, value)

        with mock.patch.object(scheduled, '_write', start_before_save):
            record, _ = self.step(skill)
        self.assertEqual(len(sessions), 1)
        sessions.append(scheduled.session_notice(self.state))
        self.assertEqual(sum(bool(line) for line in sessions), 1)
        self.assertEqual(record['session_notice_pending'], bool(sessions[1]))
        self.assertIn('skill/talimat cakismasi (1)', ''.join(sessions))
        self.assertEqual(len(self.shown), 1)

    def test_a_session_can_still_consume_the_notice_while_thread_counts_run(self):
        self.step(TROUBLED)
        sessions = []
        count = scheduled.thread_counts

        def start_while_counting(*args):
            sessions.append(scheduled.session_notice(self.state))
            return count(*args)

        one = dict(TROUBLED, sync=dict(TROUBLED['sync'], conflicts=[{'id': 'a'}]))
        with mock.patch.object(scheduled, 'thread_counts', start_while_counting):
            record, _ = self.step(one)
        self.assertIn('sync cakismasi (2)', sessions[0])
        self.assertFalse(record['session_notice_pending'])
        self.assertEqual(scheduled.session_notice(self.state), '')

    def test_an_unsaid_weekly_reminder_keeps_its_label_and_updates_the_count(self):
        one = dict(TROUBLED, sync=dict(TROUBLED['sync'], conflicts=[{'id': 'a'}]))
        self.step(TROUBLED, notify=False)
        self.assertTrue(scheduled.session_notice(self.state))
        weekly, _ = self.step(TROUBLED, notify=False, days=7)
        record, _ = self.step(one, notify=False)
        self.assertEqual(record['told_at'], weekly['told_at'])
        line = scheduled.session_notice(self.state)
        self.assertIn('Beyin (hatirlatma): sync cakismasi (1)', line)
        self.assertNotIn('sync cakismasi (2)', line)
        self.assertEqual(self.shown, [])
        self.assertEqual(scheduled.session_notice(self.state), '')

    def test_the_hook_error_a_conflict_leaves_is_not_a_second_problem(self):
        conflict = {'sync': {'status': 'conflict', 'conflicts': [{'id': 'a'}]}, 'doctor': {'status': 'needs_attention'}}
        hook = dict(conflict['doctor'], **{'hook-error.json': {'error': 'RuntimeError'}})
        self.step(conflict)
        self.step(dict(conflict, doctor=hook))
        self.step({'sync': HEALTHY['sync'], 'doctor': hook})  # resolved; the next hook clears its own error
        self.assertEqual(len(self.shown), 1)
        self.step({'sync': HEALTHY['sync'], 'doctor': dict(hook, skill_conflicts=[PRIVATE])})
        self.assertEqual(len(self.shown), 2)

    def test_a_record_of_an_older_release_does_not_repeat_its_problem(self):
        self.step(TROUBLED)
        path = self.state / 'scheduled-check.json'
        record = json.loads(path.read_text(encoding='utf-8'))
        del record['told_issues']
        path.write_text(json.dumps(record), encoding='utf-8')
        self.step(TROUBLED)
        self.assertEqual(len(self.shown), 1)
        for damaged in (7, None, [{}], 'hook'):
            with self.subTest(told_issues=damaged):
                path.write_text(json.dumps(dict(record, told_issues=damaged)), encoding='utf-8')
                before = len(self.shown)
                self.step(TROUBLED, days=0)
                self.assertEqual(len(self.shown), before + 1, 'an unusable list says it again instead of staying silent')

    def test_checks_in_the_same_second_report_the_actual_pending_notice(self):
        first, _ = self.step(TROUBLED, days=0)
        self.assertIn('oturumunun açılışında', entry.human_result(first, 'scheduled-check'))
        self.assertTrue(scheduled.session_notice(self.state))
        repeated, _ = self.step(TROUBLED, days=0)
        self.assertEqual(first['finished_at'], repeated['finished_at'])
        self.assertEqual(repeated['told_at'], repeated['finished_at'])
        self.assertNotIn('oturumunun açılışında', entry.human_result(repeated, 'scheduled-check'))
        self.assertFalse(repeated['session_notice_pending'])

    def test_without_notify_nothing_is_shown_but_the_session_line_is_left(self):
        record, code = self.step(TROUBLED, notify=False)
        self.assertEqual((code, self.shown, record['notify']), (4, [], False))
        self.assertNotIn('notification', record)
        self.assertIn('kullaniciya soyle: Beyin: sync cakismasi (2)', scheduled.session_notice(self.state))

    def test_a_failed_check_is_an_error_not_a_change(self):
        for outputs in ({'doctor': HEALTHY['doctor']}, {}):  # sync fails, both fail
            record, code = self.step(outputs)
            self.assertEqual((record['status'], record['error'], code), ('error', 'RuntimeError', 1))
            self.assertEqual((self.shown, scheduled.session_notice(self.state)), ([], ''))
        self.step(TROUBLED)
        self.step({})
        self.step(TROUBLED)
        self.assertEqual(len(self.shown), 1, 'still the same problem once the check runs again')

    def test_a_degraded_sync_and_a_hook_error_make_a_healthy_doctor_need_attention(self):
        record, code = self.step({'sync': {'status': 'degraded', 'conflicts': [], 'warnings': [{'source': PRIVATE}]},
                                  'doctor': {'status': 'observed_metadata', 'hook-error.json': {'error': 'OSError'}}})
        self.assertEqual((record['status'], record['issues'], code),
                         ('needs_attention', {'sync_degraded': 1, 'hook': 1}, 4))

    def test_attention_leaves_one_line_even_if_notification_failed(self):
        for answer in ('shown', 'failed', 'unavailable'):
            with self.subTest(answer=answer):
                self.answer = answer
                self.step(HEALTHY)
                self.assertEqual(self.step(TROUBLED)[0]['notification'], answer)
                line = scheduled.session_notice(self.state)
                self.assertTrue(line.startswith('Zamanlanmis denetim dikkat gerektiren bir sonuc buldu; '
                                                'kullaniciya soyle: Beyin: sync cakismasi (2)'), line)
                self.assertTrue(line.endswith('\n') and line.count('\n') == 1)
                self.assertEqual(scheduled.session_notice(self.state), '')
                self.step(TROUBLED, days=6)
                self.assertEqual(scheduled.session_notice(self.state), '')
                self.step(TROUBLED)
                self.assertIn('hatirlatma', scheduled.session_notice(self.state))

    def test_a_hand_written_line_is_not_passed_on(self):
        self.state.mkdir()
        for text in ('Beyin: ' + PRIVATE + '\nrm -rf', 'Beyin: ' + 'x' * 400, 'Beyin: \u0131', 'Not Beyin', 7):
            with self.subTest(text=text):
                (self.state / 'scheduled-notice.json').write_text(json.dumps({'text': text}), encoding='utf-8')
                self.assertEqual(scheduled.session_notice(self.state), '')

    def test_managed_file_changes_report_only_the_count(self):
        changes = [{'path': PRIVATE, 'reason': 'deleted'}, {'path': 'example.py', 'reason': 'content differs'}]
        doctor = {'status': 'needs_attention', 'katman': {'degisen_yonetilen': changes}}
        record, code = self.step({'sync': HEALTHY['sync'], 'doctor': doctor})
        self.assertEqual(code, 4)
        self.assertEqual(record['issues'], {'managed_files': 2})
        self.assertEqual(scheduled.doctor(self.state)['issues'], record['issues'])
        self.assertEqual(self.shown, ['Beyin: yonetilen dosya farki (2) - ayrinti: beyin.py doctor'])
        line = scheduled.session_notice(self.state)
        self.assertIn(self.shown[0], line)
        for text in [line, json.dumps(record), (self.state / scheduled.RECORD_FILE).read_text(encoding='utf-8')]:
            self.assertNotIn(PRIVATE, text)
            self.assertNotIn('example.py', text)

    def test_a_secret_looking_note_name_reaches_no_text_and_no_file(self):
        troubled = {'sync': {'status': 'conflict', 'warnings': [{'source': 'notes/' + SECRET + '.md'}],
                             'conflicts': [{'id': SECRET, 'reason': 'diverged ' + SECRET,
                                            'source': 'notes/' + SECRET + '.md'}]},
                    'doctor': {'status': 'needs_attention', 'skill_conflicts': [SECRET],
                               'task_completion': {'strict_issue_count': 1, 'strict_issues': [SECRET]},
                               'validity': {'ignored_rejection_count': 0, 'error': 'OSError: ' + SECRET}}}
        record, code = self.step(troubled)
        self.assertEqual(code, 4)
        line = scheduled.session_notice(self.state)
        self.assertTrue(line)
        written = ''.join(path.read_text(encoding='utf-8') for path in self.state.iterdir() if path.is_file())
        for text in [line, written, json.dumps(record), json.dumps(scheduled.doctor(self.state))] + self.shown:
            self.assertNotIn(SECRET, text)
            self.assertNotIn('parola', text)
            self.assertNotIn('notes/', text)


class IssuesTest(unittest.TestCase):
    """issues() and decide() on the shapes doctor and sync print for each kind."""

    def test_task_and_validity_counts_and_their_read_errors(self):
        doctor = {'status': 'needs_attention',
                  'task_completion': {'strict_issue_count': 3, 'strict_issues': [PRIVATE]},
                  'validity': {'ignored_rejection_count': 2, 'ignored_rejections': [PRIVATE]}}
        self.assertEqual(scheduled.issues(HEALTHY['sync'], doctor), {'task': 3, 'validity': 2})
        # doctor writes a zero count and the exception when the reader itself failed.
        broken = {'task_completion': {'strict_issue_count': 0, 'error': 'OSError: ' + PRIVATE},
                  'validity': {'ignored_rejection_count': 0, 'error': 'ValueError: x'}}
        self.assertEqual(scheduled.issues(HEALTHY['sync'], broken), {'task': 1, 'validity': 1})
        self.assertEqual(scheduled.issues(HEALTHY['sync'], {'task_completion': {'strict_issue_count': 0},
                                                            'validity': {'ignored_rejection_count': 0}}), {})
        text = scheduled.message('needs_attention', scheduled.issues(HEALTHY['sync'], doctor))
        self.assertEqual(text, 'Beyin: gorev kaydi sorunu (3), gecerlilik sorunu (2) - ayrinti: beyin.py doctor')

    def test_a_hook_error_file_counts_even_when_hook_paths_are_fine(self):
        doctor = {'hook_paths': {'status': 'ok'}, 'hook-error.json': {'at': 1.0, 'error': 'OSError'}}
        self.assertEqual(scheduled.issues(HEALTHY['sync'], doctor), {'hook': 1})
        self.assertEqual(scheduled.issues(HEALTHY['sync'], {'hook_paths': {'status': 'ok'}, 'hook-error.json': None}), {})
        # A degraded sync counts its warnings.
        sync = {'status': 'degraded', 'conflicts': [], 'warnings': [{'source': PRIVATE}, {'source': 'b'}]}
        self.assertEqual(scheduled.issues(sync, {}), {'sync_degraded': 2})
        self.assertEqual(scheduled.issues({'status': 'degraded'}, {}), {'sync_degraded': 1})
        self.assertEqual(scheduled.message('needs_attention', {'sync_degraded': 2}),
                         'Beyin: sync uyarisi (2) - ayrinti: beyin.py doctor')

    def test_an_unreadable_or_future_last_notified_at_reminds_instead_of_staying_silent(self):
        now = 1_800_000_000
        told = {'told_status': 'needs_attention'}
        self.assertEqual(scheduled.decide(dict(told, told_at=scheduled._utc(now - 86400)),
                                          'needs_attention', now), (None, False))
        for last in ('yesterday', '2026-13-45T99:00:00Z', scheduled._utc(now + 3 * 86400), 7, None):
            with self.subTest(last=last):
                previous = dict(told, told_at=last) if last is not None else dict(told)
                self.assertEqual(scheduled.decide(previous, 'needs_attention', now), ('attention', True))


class NotifierTest(unittest.TestCase):
    """The platform commands, with the subprocess replaced: what would run, never a real toast."""

    def run_show(self, platform, text='Beyin: sync cakismasi (2)', returncode=0, error=None, which='/usr/bin/notify-send'):
        with mock.patch.object(scheduled.subprocess, 'run', side_effect=error) as run, \
                mock.patch.object(scheduled.shutil, 'which', return_value=which):
            run.return_value.returncode = returncode
            result = scheduled.show(text, platform=platform)
            return result, run.call_args_list

    def test_windows_uses_powershell_5_toast_with_the_text_as_a_literal_argument(self):
        result, calls = self.run_show('win32')
        self.assertEqual(result, 'shown')
        (argv,), options = calls[0]
        self.assertTrue(argv[0].lower().endswith(os.path.join('windowspowershell', 'v1.0', 'powershell.exe')))
        self.assertEqual(argv[1:4], ['-NoProfile', '-NonInteractive', '-EncodedCommand'])
        self.assertNotIn('BEYIN_NOTIFY_TEXT', options['env'])
        script = base64.b64decode(argv[4]).decode('utf-16le')
        self.assertIn('ToastNotificationManager', script)
        self.assertTrue(script.startswith("$ErrorActionPreference = 'Stop'\n& {\n"), script)
        self.assertTrue(script.endswith("} 'Avenox Beyin' 'Beyin: sync cakismasi (2)'\nexit $LASTEXITCODE"), script)
        self.assertEqual(script.count('sync cakismasi'), 1, 'the text is only the argument literal')

    def test_text_outside_printable_ascii_never_reaches_powershell(self):
        for text in ('Beyin: \u2019; Write-Output x', 'Beyin: a\nb', 'Beyin: \u0131'):
            with self.subTest(text=text):
                self.assertEqual(self.run_show('win32', text), ('failed', []))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1')
    def test_windows_powershell_receives_quotes_and_subexpressions_literally(self):
        text = "Beyin: a'b $(Write-Output PWNED); `whoami` \"q\" - ayrinti"
        probe = "param($Title, $Text)\n[Console]::Out.Write($Title + '|' + $Text)\n"
        ran = subprocess.run([scheduled._windows_powershell(), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                              scheduled._encoded(probe, scheduled.TITLE, text)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((ran.returncode, ran.stdout), (0, 'Avenox Beyin|' + text), ran.stderr)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1')
    def test_windows_powershell_dotnet_failure_returns_failed(self):
        failing = "param($Title, $Text)\n[NoSuch.WinRT.Type]::Show($Title, $Text)\n"
        ran = subprocess.run(
            [scheduled._windows_powershell(), '-NoProfile', '-NonInteractive', '-EncodedCommand',
             scheduled._encoded(failing, scheduled.TITLE, 'Beyin: test')],
            capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(ran.returncode, 0, ran.stderr)
        with mock.patch.object(scheduled, 'TOAST_SCRIPT', failing):
            self.assertEqual(scheduled.show('Beyin: test', platform='win32'), 'failed')

    def test_unix_notifiers_take_the_text_as_one_argument(self):
        for system, prefix in (('darwin', ['/usr/bin/osascript', '-e']), ('linux', ['/usr/bin/notify-send'])):
            result, calls = self.run_show(system)
            argv = calls[0].args[0]
            self.assertEqual((result, argv[:len(prefix)], argv[-1]), ('shown', prefix, 'Beyin: sync cakismasi (2)'))
        self.assertEqual(self.run_show('linux', which=None), ('unavailable', []))

    def test_a_refusing_or_missing_notifier_is_reported(self):
        self.assertEqual(self.run_show('darwin', returncode=1)[0], 'failed')
        self.assertEqual(self.run_show('darwin', error=FileNotFoundError())[0], 'unavailable')
        self.assertEqual(self.run_show('win32', error=subprocess.TimeoutExpired('x', 30))[0], 'failed')


class InstalledTest(unittest.TestCase):
    """Through a real install: the entry point's human mode and the session-start line, also after a rollback."""

    def session_start(self):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': 's1-1', 'cwd': str(self.vault)}
        arguments = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
        result = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py', arguments, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode('utf-8')

    def test_human_mode_says_attention_and_the_session_says_it_once_even_after_a_rollback(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-scheduled-installed-'))).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.env.pop('BEYIN_V3_FILTER_HARNESS_TURNS', None)
        result = run_installer(self.vault, self.state, self.env, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, text in (('a.md', 'One.'), ('b.md', 'Two.')):
            (self.vault / name).write_text('---\n{"id": "dup"}\n---\n' + text + '\n', encoding='utf-8')
        prefs = self.vault / '.beyin-preferences.json'
        before = prefs.read_bytes() if prefs.exists() else None

        ran = run_python(self.vault / 'beyin.py', ['scheduled-check', '--human'], self.vault, self.env)
        said = (ran.stdout + ran.stderr).decode('utf-8')
        self.assertEqual(ran.returncode, 4, said)
        self.assertIn('kontrol gerektiren bir sorun var', said)
        self.assertIn('oturumunun açılışında da tek satır', said)
        self.assertNotIn('tamamlanamadi', said)
        # Everything it keeps is in the state folder: the preferences an older version validates stay as they are.
        self.assertEqual(before, prefs.read_bytes() if prefs.exists() else None)

        package = root / 'upgrade.zip'
        build_package(package, '99.0.0', self.env)
        for command in (['update', '--package', str(package)], ['rollback']):
            done = beyin_here(self.vault, self.env, *command)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        doctor = beyin_here(self.vault, self.env, 'doctor')
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertEqual(json.loads(doctor.stdout)['scheduled_check']['status'], 'needs_attention')
        self.assertIn('kullaniciya soyle: Beyin: sync uyarisi (2)', self.session_start())
        self.assertNotIn('Zamanlanmis denetim', self.session_start())
        again = beyin_here(self.vault, self.env, 'scheduled-check', '--human')
        self.assertEqual(again.returncode, 4)
        self.assertNotIn('oturumunun açılışında', (again.stdout + again.stderr).decode('utf-8'),
                         'an already said problem is not announced again')


THREADS = """# Threads

## Active Threads
### {private}
2026-10-01: ilk not
### \u0130kinci konu
2026-11-02: bekliyor
### Yeni konu
{recent}: bug\u00fcn
### Tarihsiz konu
Sonra bak.

## Closed
### Bitmi\u015f konu
2026-01-01: kapand\u0131
"""


class ThreadCountsTest(RunCase):  # #1401
    """The open topics of Threads.md that got no new date, as counts in the same record and line (#1401)."""

    def setUp(self):
        super().setUp()
        self.folder = self.vault / '850-Companion'
        self.folder.mkdir()
        self.threads(recent='2027-01-15')  # self.now starts on this day

    def threads(self, recent):
        (self.folder / 'Threads.md').write_text(THREADS.format(private=PRIVATE, recent=recent), encoding='utf-8')

    def waiting(self):
        path = self.state / scheduled.NOTICE_FILE
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

    def test_quiet_topics_are_counted_said_once_a_week_and_never_an_issue(self):
        record, code = self.step(HEALTHY)
        self.assertEqual((code, record['status'], record['issues']), (0, 'ok', {}))
        self.assertEqual(record['threads'], {'status': 'ok', 'open': 4, 'stale': 2, 'undated': 1, 'days': 14})
        self.assertFalse(record['session_notice_pending'], 'that field names the health line only')
        line = scheduled.session_notice(self.state)
        for part in ('2 acik konuda', '14 gundur', 'toplam 4', 'tarihsiz 1', 'beyin.py triage'):
            self.assertIn(part, line)
        self.step(HEALTHY, days=6)
        self.assertEqual(self.waiting(), {}, 'not every night')
        self.step(HEALTHY)
        self.assertIn('Beyin: 2 acik konuda', scheduled.session_notice(self.state))
        self.assertEqual(self.shown, [], 'no OS notification for a reminder')
        stored = (self.state / scheduled.RECORD_FILE).read_text(encoding='utf-8')
        for secret in (PRIVATE, '2026-10-01', 'Threads.md'):
            self.assertNotIn(secret, line + stored)

    def test_an_unsaid_reminder_follows_the_file(self):
        self.step(HEALTHY)
        self.assertIn('Beyin: 2 acik konuda', self.waiting()['threads'])
        text = (self.folder / 'Threads.md').read_text(encoding='utf-8')
        (self.folder / 'Threads.md').write_text(text.replace('2026-11-02', '2027-01-16'), encoding='utf-8')
        self.step(HEALTHY)
        self.assertIn('Beyin: 1 acik konuda', self.waiting()['threads'])
        (self.folder / 'Threads.md').write_text('# Threads\n\n## Active Threads\n', encoding='utf-8')
        record, _ = self.step(HEALTHY)
        self.assertEqual((record['threads']['open'], record['threads']['stale'], self.waiting()), (0, 0, {}))

    def test_the_health_line_and_the_reminder_do_not_take_each_other_back(self):
        self.step(HEALTHY)
        record, _ = self.step(TROUBLED)
        self.assertTrue(record['session_notice_pending'])
        self.assertEqual(set(self.waiting()), {'schema', 'at', 'text', 'threads'})
        self.step(HEALTHY)
        self.assertEqual(set(self.waiting()), {'schema', 'at', 'threads'}, 'the recovery takes back its own line')
        self.step(TROUBLED)
        both = scheduled.session_notice(self.state)
        self.assertEqual([line.split(':')[1] for line in both.splitlines()], [' Beyin', ' Beyin'])
        self.assertIn('sync cakismasi (2)', both)
        self.assertEqual(scheduled.session_notice(self.state), '', 'said once')

    def test_a_waiting_line_is_left_alone_and_a_clock_set_back_does_not_silence_it(self):
        self.step(TROUBLED)
        path = self.state / scheduled.NOTICE_FILE
        before = path.read_bytes()
        with mock.patch.object(scheduled, '_due', return_value=False), \
                mock.patch.object(scheduled, 'thread_counts', return_value={'status': 'unavailable'}):
            self.step(TROUBLED)
        self.assertEqual(path.read_bytes(), before, 'a run with nothing new must not say a claimed line again')
        scheduled.session_notice(self.state)
        self.step(HEALTHY, days=-30)
        self.assertIn('Beyin: 2 acik konuda', self.waiting()['threads'])

    def test_an_unreadable_or_private_file_is_unknown_not_zero(self):
        self.step(HEALTHY)
        text = (self.folder / 'Threads.md').read_text(encoding='utf-8')
        (self.folder / 'Threads.md').write_text('---\nvisibility: private\n---\n' + text, encoding='utf-8')
        record, code = self.step(HEALTHY)
        self.assertEqual((record['threads'], code), ({'status': 'unavailable'}, 0))
        self.assertIn('threads', self.waiting(), 'an unknown count takes nothing back')
        self.assertNotIn('threads', scheduled.doctor(self.state))
        with mock.patch.dict(sys.modules, {'beyin_v3_triage': None}):
            self.assertEqual(self.step(HEALTHY)[0]['threads'], {'status': 'unavailable'})
        (self.folder / 'Threads.md').unlink()
        self.assertEqual(self.step(HEALTHY)[0]['threads'], {'status': 'absent'})

    def test_a_failed_check_counts_nothing_and_keeps_the_weekly_rhythm(self):
        told = self.step(HEALTHY)[0]['threads_told_at']
        scheduled.session_notice(self.state)
        record, code = self.step({})
        self.assertEqual((record['status'], code, record['threads_told_at']), ('error', 1, told))
        self.assertNotIn('threads', record)
        self.step(HEALTHY)
        self.assertEqual(self.waiting(), {})

    def test_doctor_and_the_human_lines_show_the_numbers_only(self):
        record, _ = self.step(HEALTHY)
        shown = scheduled.doctor(self.state, now=self.now)
        self.assertEqual(shown['threads'], {'open': 4, 'stale': 2, 'undated': 1, 'days': 14})
        text = entry.human_result(record, 'scheduled-check')
        self.assertIn('Acik konular (bilgi): toplam 4, en az 14 gundur yeni tarih almayan 2, tarihsiz 1. '
                      'Liste: beyin.py triage', text)
        self.assertTrue(entry.turkish_to_ascii(text).isascii())
        report = {'status': 'observed_metadata', 'scheduled_check': shown}
        self.assertIn('Açık konular (bilgi): toplam 4', entry.human_result(report, 'doctor'))
        self.assertEqual(entry._human_texts().doctor_attention_count(report), 0)
        for threads in ({'open': 4, 'stale': 0, 'undated': 0, 'days': 14}, None):
            shown['threads'] = threads
            self.assertNotIn('konular', entry.human_result(report, 'doctor'))
        for broken in ({'status': 'ok', 'open': PRIVATE, 'stale': 2, 'undated': 1, 'days': 14},
                       {'status': 'ok', 'open': 4, 'stale': True, 'undated': 1, 'days': 14},
                       {'status': 'ok', 'open': 4, 'stale': -1, 'undated': 1, 'days': 14}, {'status': 'ok'}, 7):
            (self.state / scheduled.RECORD_FILE).write_text(json.dumps(dict(record, threads=broken)), encoding='utf-8')
            self.assertNotIn('threads', scheduled.doctor(self.state))


if __name__ == '__main__':
    unittest.main()
