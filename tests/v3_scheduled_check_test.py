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
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
PRIVATE = 'Maas-Butce'  # a note name that must never reach a notification
SECRET = 'sk-ant-api03-parola-GIZLI'  # a conflicted note whose name looks like a secret


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scheduled = load('beyin_v3_scheduled_under_test', SCRIPTS / 'beyin_v3_scheduled.py')

# Stands in for the CLI in run(): prints the sync or doctor JSON the test wrote beside it.
FAKE_CLI = '''import json, pathlib, sys
outputs = json.loads((pathlib.Path(__file__).parent / 'outputs.json').read_text(encoding='utf-8'))
print(json.dumps(outputs[sys.argv[-1]]))
'''
HEALTHY = {'sync': {'status': 'succeeded', 'conflicts': [], 'warnings': []}, 'doctor': {'status': 'observed_metadata'}}
TROUBLED = {'sync': {'status': 'conflict', 'warnings': [],
                     'conflicts': [{'id': 'a', 'reason': PRIVATE}, {'source': 'notes/' + PRIVATE + '.md'}]},
            'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE], 'hook_paths': {'status': 'stale'}}}


class CliTest(unittest.TestCase):
    """The real CLI against a synthetic vault: exit codes, the record, the lock, doctor."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-scheduled-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/a.md').write_text('---\n{"id": "a"}\n---\nSynthetic note.\n', encoding='utf-8')
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1')

    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), *args], capture_output=True, text=True,
                              encoding='utf-8', env=self.env, timeout=300)

    def snapshot(self):
        return {path: path.read_bytes() for path in self.vault.rglob('*') if path.is_file()}

    def test_healthy_run_is_recorded_and_shown_by_doctor_without_touching_notes(self):
        self.assertEqual(json.loads(self.cli('doctor').stdout)['scheduled_check'], {'status': 'never_run'})
        before = self.snapshot()
        ran = self.cli('scheduled-check')
        self.assertEqual(ran.returncode, 0, ran.stderr)
        record = json.loads(ran.stdout)
        self.assertEqual((record['status'], record['sync_status'], record['issues']), ('ok', 'succeeded', {}))
        self.assertEqual(before, self.snapshot())
        self.assertNotIn('notification', record, 'no notification without --notify')
        shown = json.loads(self.cli('doctor').stdout)['scheduled_check']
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

    def test_a_damaged_index_is_a_finding_and_the_last_healthy_record_does_not_stay(self):
        self.assertEqual(self.cli('scheduled-check').returncode, 0)
        index = self.state / 'memory.sqlite3'
        healthy = index.read_bytes()
        for damaged in (b'not a database' * 40, healthy[:len(healthy) // 2]):
            with self.subTest(size=len(damaged)):
                index.write_bytes(damaged)
                ran = self.cli('scheduled-check')
                self.assertEqual(ran.returncode, 4, ran.stdout + ran.stderr)
                record = json.loads(ran.stdout)
                self.assertEqual((record['status'], record['sync_status'], record['issues']),
                                 ('needs_attention', 'succeeded', {'index_rebuilt': 1}))
                self.assertEqual(json.loads(self.cli('doctor').stdout)['scheduled_check']['issues'], {'index_rebuilt': 1})
                self.assertIn(damaged, [path.read_bytes() for path in self.state.glob('memory.sqlite3.bozuk*')])
                self.assertIn('Beyin: yeniden kurulan arama dizini (1) - ayrinti: beyin.py doctor',
                              scheduled.session_notice(self.state))
                self.assertEqual(self.cli('scheduled-check').returncode, 0)

    def test_a_running_check_skips_and_a_dead_runs_lock_file_does_not(self):
        self.state.mkdir(parents=True)
        lock = self.state / 'scheduled-check.lock'
        lock.write_text('12345', encoding='ascii')  # left by a run that died: no OS lock behind it
        old = time.time() - 30
        os.utime(lock, (old, old))
        first = self.cli('scheduled-check')
        self.assertEqual(first.returncode, 0, first.stderr)
        holder = subprocess.Popen(
            [sys.executable, '-c', 'import importlib.util, sys\n'
             'spec = importlib.util.spec_from_file_location("s", sys.argv[1]); m = importlib.util.module_from_spec(spec)\n'
             'spec.loader.exec_module(m)\nh = open(sys.argv[2], "a+b")\nprint(m._lock(h), flush=True)\nsys.stdin.read()\n',
             str(SCRIPTS / 'beyin_v3_scheduled.py'), str(lock)],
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
        after = self.cli('scheduled-check')
        self.assertEqual(after.returncode, 0, 'the OS released the lock with its holder: ' + after.stderr)

    def test_runs_started_together_over_an_old_lock_file_never_crash(self):
        self.state.mkdir(parents=True)
        lock = self.state / 'scheduled-check.lock'
        lock.write_text('12345', encoding='ascii')
        old = time.time() - 3 * 3600
        os.utime(lock, (old, old))
        command = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state',
                   str(self.state), 'scheduled-check']
        runs = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding='utf-8', env=self.env) for _ in range(6)]
        results = [(run.wait(300), run.communicate()) for run in runs]
        codes = sorted(code for code, _ in results)
        self.assertTrue(set(codes) <= {0, 3}, results)
        self.assertIn(0, codes)

    def test_doctor_passes_only_known_fields(self):
        self.state.mkdir(parents=True)
        (self.state / 'scheduled-check.json').write_text(json.dumps({
            'schema': 1, 'status': 'error', 'finished_at': '2026-01-01T00:00:00Z', 'error': 'notes/' + PRIVATE + '.md',
            'issues': {'sync_conflict': 2, 'injected': 9, 'task': 'many'}, 'note': PRIVATE,
            'notification': '<b>x</b>', 'told_at': 'yesterday'}), encoding='utf-8')
        shown = json.loads(self.cli('doctor').stdout)['scheduled_check']
        self.assertEqual(set(shown), {'status', 'finished_at', 'age_hours', 'notify', 'issues', 'error'})
        self.assertEqual((shown['issues'], shown['error'], shown['notify']), ({'sync_conflict': 2}, 'other', False))
        self.assertNotIn(PRIVATE, json.dumps(shown))
        (self.state / 'scheduled-check.json').write_text('{"status": "ok", "finished_at": 7}', encoding='utf-8')
        self.assertEqual(json.loads(self.cli('doctor').stdout)['scheduled_check'], {'status': 'unreadable'})

    def test_return_result_mode_hands_back_the_record_and_the_code(self):
        # The installed entry point calls main(return_result=True) in human mode.
        (self.vault / 'notes/b.md').write_text('---\n{"id": "a"}\n---\nSame id, other text.\n', encoding='utf-8')
        cli = load('beyin_v3_cli_under_test', ROOT / 'scripts/beyin_v3.py')
        with mock.patch.dict(os.environ, {'BEYIN_V3_NO_SPAWN': '1'}):
            result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'scheduled-check'],
                                    return_result=True)
        self.assertEqual((result['status'], code), ('needs_attention', 4))
        entry = load('beyin_entry_under_test', ROOT / 'scripts/beyin_entry.py')
        text = entry.human_result(result, 'scheduled-check')
        self.assertNotIn('tamamlanamadi', text)
        self.assertIn('beyin.py doctor', text)
        self.assertIn('tamamlanamadı', entry.human_result({'status': 'error', 'error': 'RuntimeError'}, 'scheduled-check'))


class RunCase(unittest.TestCase):
    """run() with a stand-in CLI and the notifier replaced."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-scheduled-notify-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state, self.cli = root / 'vault', root / 'state', root / 'fake/cli.py'
        self.vault.mkdir()
        self.cli.parent.mkdir()
        self.cli.write_text(FAKE_CLI, encoding='utf-8')
        self.shown = []
        self.answer = 'shown'
        self.now = 1_800_000_000

    def display(self, text):
        self.shown.append(text)
        return self.answer

    def step(self, outputs, notify=True, days=1):
        (self.cli.parent / 'outputs.json').write_text(json.dumps(outputs), encoding='utf-8')
        self.now += days * 86400
        record, code = scheduled.run(self.vault, self.state, self.cli, notify=notify, now=self.now,
                                     display=self.display)
        return record, code


class NotifyTest(RunCase):
    """When it speaks, what it says."""

    def test_only_a_change_or_a_weekly_reminder_speaks(self):
        self.assertEqual(self.step(HEALTHY)[1], 0)
        self.assertEqual(self.shown, [], 'a first healthy run stays quiet')
        record, code = self.step(TROUBLED)
        self.assertEqual((code, record['notification'], len(self.shown)), (4, 'shown', 1))
        self.assertEqual(self.shown[0], 'Beyin: sync cakismasi (2), hook uyarisi (1), skill/talimat cakismasi (1)'
                                        ' - ayrinti: beyin.py doctor')
        for _ in range(6):
            self.step(TROUBLED)
        self.assertEqual(len(self.shown), 1, 'the same problem is not repeated every night')
        self.step(TROUBLED)  # seven days after the first notification
        self.assertEqual(len(self.shown), 2)
        self.assertTrue(self.shown[1].startswith('Beyin (hatirlatma): sync cakismasi (2)'))
        self.step(HEALTHY)
        self.assertEqual(self.shown[2], 'Beyin: sorunlar giderildi, kasa saglikli.')
        self.step(HEALTHY)
        self.assertEqual(len(self.shown), 3)
        self.assertFalse(any(PRIVATE in text or '.md' in text for text in self.shown))

    def test_a_new_kind_speaks_once_while_another_problem_is_open(self):
        skill = {'sync': HEALTHY['sync'], 'doctor': {'status': 'needs_attention', 'skill_conflicts': [PRIVATE]}}
        both = {'sync': {'status': 'conflict', 'conflicts': [{'id': 'a'}]}, 'doctor': skill['doctor']}
        more = {'sync': {'status': 'conflict', 'conflicts': [{'id': 'a'}, {'id': 'b'}]}, 'doctor': skill['doctor']}
        self.step(skill)
        self.assertTrue(scheduled.session_notice(self.state))
        self.step(both)
        self.assertEqual(self.shown[1:], ['Beyin: sync cakismasi (1), skill/talimat cakismasi (1) - ayrinti: beyin.py doctor'])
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
        (self.cli.parent / 'outputs.json').write_text(json.dumps(TROUBLED), encoding='utf-8')
        entry = load('beyin_entry_notice_probe', ROOT / 'scripts/beyin_entry.py')
        first, _ = scheduled.run(self.vault, self.state, self.cli, now=self.now)
        self.assertIn('oturumunun açılışında', entry.human_result(first, 'scheduled-check'))
        self.assertTrue(scheduled.session_notice(self.state))
        repeated, _ = scheduled.run(self.vault, self.state, self.cli, now=self.now)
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
        self.step(TROUBLED)
        (self.cli.parent / 'outputs.json').write_text('{}', encoding='utf-8')
        self.now += 86400
        record, code = scheduled.run(self.vault, self.state, self.cli, notify=True, now=self.now, display=self.display)
        self.assertEqual((record['status'], record['error'], code), ('error', 'RuntimeError', 1))
        self.assertEqual(len(self.shown), 1)
        self.step(TROUBLED)
        self.assertEqual(len(self.shown), 1, 'still the same problem once the check runs again')

    def test_a_failed_sync_with_no_damaged_file_stays_an_error(self):
        record, code = self.step({'doctor': HEALTHY['doctor']})  # the stand-in sync exits 1
        self.assertEqual((record['status'], record['error'], code), ('error', 'RuntimeError', 1))
        self.assertEqual((self.shown, scheduled.session_notice(self.state)), ([], ''))

    def test_attention_leaves_a_session_line_whatever_the_notification_did(self):
        # osascript returns 0 under Focus and a toast can drop silently: "shown" proves nothing.
        for answer in ('shown', 'failed', 'unavailable'):
            with self.subTest(answer=answer):
                self.answer = answer
                self.step(HEALTHY)
                record, _ = self.step(TROUBLED)
                self.assertEqual(record['notification'], answer)
                line = scheduled.session_notice(self.state)
                self.assertTrue(line.startswith('Zamanlanmis denetim dikkat gerektiren bir sonuc buldu; '
                                                'kullaniciya soyle: Beyin: sync cakismasi (2)'), line)
                self.assertTrue(line.endswith('\n') and line.count('\n') == 1)
                self.assertEqual(scheduled.session_notice(self.state), '', 'said once')

    def test_the_line_follows_the_notification_rhythm_and_a_recovery_takes_it_back(self):
        self.step(TROUBLED)
        scheduled.session_notice(self.state)  # a session said it
        for _ in range(6):
            self.step(TROUBLED)
        self.assertEqual(scheduled.session_notice(self.state), '', 'the same problem is not said every night')
        self.step(TROUBLED)  # the weekly reminder
        self.assertIn('Beyin (hatirlatma): sync cakismasi (2)', scheduled.session_notice(self.state))
        self.step(HEALTHY)
        self.step(TROUBLED)  # a new problem, unsaid by any session yet
        self.assertTrue((self.state / 'scheduled-notice.json').exists())
        self.step(HEALTHY)
        self.assertFalse((self.state / 'scheduled-notice.json').exists(), 'a recovery takes back an unsaid line')
        self.assertEqual(scheduled.session_notice(self.state), '')
        self.assertEqual(self.shown[-1], 'Beyin: sorunlar giderildi, kasa saglikli.')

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

    def test_degraded_sync_counts_its_warnings(self):
        sync = {'status': 'degraded', 'conflicts': [], 'warnings': [{'source': PRIVATE}, {'source': 'b'}]}
        self.assertEqual(scheduled.issues(sync, {}), {'sync_degraded': 2})
        self.assertEqual(scheduled.issues({'status': 'degraded'}, {}), {'sync_degraded': 1})
        self.assertEqual(scheduled.message('needs_attention', {'sync_degraded': 2}),
                         'Beyin: sync uyarisi (2) - ayrinti: beyin.py doctor')

    def test_a_degraded_sync_alone_makes_a_run_need_attention(self):
        tmp = ScratchDirectory(prefix='v3-scheduled-issues-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cli = root / 'fake/cli.py'
        cli.parent.mkdir()
        cli.write_text(FAKE_CLI, encoding='utf-8')
        (cli.parent / 'outputs.json').write_text(json.dumps({
            'sync': {'status': 'degraded', 'conflicts': [], 'warnings': [{'source': PRIVATE}]},
            'doctor': {'status': 'observed_metadata', 'hook-error.json': {'error': 'OSError'}}}), encoding='utf-8')
        record, code = scheduled.run(root / 'vault', root / 'state', cli)
        self.assertEqual((record['status'], record['issues'], code),
                         ('needs_attention', {'sync_degraded': 1, 'hook': 1}, 4))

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

    def run_show(self, platform, returncode=0, error=None, which='/usr/bin/notify-send'):
        calls = []

        def fake(argv, **options):
            calls.append((argv, options))
            if error:
                raise error
            return subprocess.CompletedProcess(argv, returncode)
        with mock.patch.object(scheduled.subprocess, 'run', fake), \
                mock.patch.object(scheduled.shutil, 'which', lambda name: which):
            return scheduled.show('Beyin: sync cakismasi (2)', platform=platform), calls

    def test_windows_uses_powershell_5_toast_with_the_text_as_a_literal_argument(self):
        result, calls = self.run_show('win32')
        self.assertEqual(result, 'shown')
        argv, options = calls[0]
        self.assertTrue(argv[0].lower().endswith(os.path.join('windowspowershell', 'v1.0', 'powershell.exe')))
        self.assertEqual(argv[1:4], ['-NoProfile', '-NonInteractive', '-EncodedCommand'])
        self.assertNotIn('BEYIN_NOTIFY_TEXT', options['env'])
        script = base64.b64decode(argv[4]).decode('utf-16le')
        self.assertIn('ToastNotificationManager', script)
        self.assertTrue(script.endswith("} 'Avenox Beyin' 'Beyin: sync cakismasi (2)'\nexit $LASTEXITCODE"), script)
        self.assertEqual(script.count('sync cakismasi'), 1, 'the text is only the argument literal')

    def test_text_outside_printable_ascii_never_reaches_powershell(self):
        for text in ('Beyin: \u2019; Write-Output x', 'Beyin: a\nb', 'Beyin: \u0131'):
            with self.subTest(text=text):
                calls = []
                with mock.patch.object(scheduled.subprocess, 'run', lambda argv, **o: calls.append(argv)):
                    self.assertEqual(scheduled.show(text, platform='win32'), 'failed')
                self.assertEqual(calls, [])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1')
    def test_windows_powershell_receives_quotes_and_subexpressions_literally(self):
        text = "Beyin: a'b $(Write-Output PWNED); `whoami` \"q\" - ayrinti"
        probe = "param($Title, $Text)\n[Console]::Out.Write($Title + '|' + $Text)\n"
        ran = subprocess.run([scheduled._windows_powershell(), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                              scheduled._encoded(probe, scheduled.TITLE, text)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((ran.returncode, ran.stdout), (0, 'Avenox Beyin|' + text), ran.stderr)

    def test_macos_passes_the_text_as_an_argument(self):
        result, calls = self.run_show('darwin')
        self.assertEqual(result, 'shown')
        self.assertEqual(calls[0][0][:2], ['/usr/bin/osascript', '-e'])
        self.assertEqual(calls[0][0][-1], 'Beyin: sync cakismasi (2)')

    def test_linux_uses_notify_send_and_skips_when_it_is_missing(self):
        result, calls = self.run_show('linux')
        self.assertEqual((result, calls[0][0][0], calls[0][0][-1]),
                         ('shown', '/usr/bin/notify-send', 'Beyin: sync cakismasi (2)'))
        self.assertEqual(self.run_show('linux', which=None), ('unavailable', []))

    def test_a_refusing_or_missing_notifier_is_reported(self):
        self.assertEqual(self.run_show('darwin', returncode=1)[0], 'failed')
        self.assertEqual(self.run_show('darwin', error=FileNotFoundError())[0], 'unavailable')
        self.assertEqual(self.run_show('win32', error=subprocess.TimeoutExpired('x', 30))[0], 'failed')


class InstalledTest(unittest.TestCase):
    """Through a real install: the entry point's human mode and the session-start line."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-scheduled-installed-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.env.pop('BEYIN_V3_FILTER_HARNESS_TURNS', None)
        result = run_installer(self.vault, self.state, self.env, timeout=120, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def session_start(self):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': 's1-1', 'cwd': str(self.vault)}
        result = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                 str(self.vault), '--state', str(self.state), '--harness', 'claude'],
                                input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8',
                                env=self.env, cwd=self.vault, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def scheduled_check(self):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'scheduled-check', '--human'],
                              capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.vault, timeout=300)

    def test_human_mode_says_attention_and_the_session_says_it_once(self):
        (self.vault / 'a.md').write_text('---\n{"id": "dup"}\n---\nOne.\n', encoding='utf-8')
        (self.vault / 'b.md').write_text('---\n{"id": "dup"}\n---\nTwo.\n', encoding='utf-8')
        ran = self.scheduled_check()
        self.assertEqual(ran.returncode, 4, ran.stdout + ran.stderr)
        self.assertIn('kontrol gerektiren bir sorun var', ran.stdout + ran.stderr)
        self.assertIn('oturumunun açılışında da tek satır', ran.stdout + ran.stderr)
        self.assertNotIn('tamamlanamadi', ran.stdout + ran.stderr)
        self.assertIn('kullaniciya soyle: Beyin: sync uyarisi (2)', self.session_start())
        self.assertNotIn('Zamanlanmis denetim', self.session_start())
        again = self.scheduled_check()
        self.assertEqual(again.returncode, 4)
        self.assertNotIn('oturumunun açılışında', again.stdout + again.stderr, 'an already said problem is not announced again')

    def test_update_and_rollback_leave_doctor_and_session_start_working(self):
        # Everything scheduled-check keeps is in the state folder: the vault preference schema an
        # older version validates stays untouched, and doctor/SessionStart survive a rollback.
        (self.vault / 'a.md').write_text('---\n{"id": "dup"}\n---\nOne.\n', encoding='utf-8')
        (self.vault / 'b.md').write_text('---\n{"id": "dup"}\n---\nTwo.\n', encoding='utf-8')
        prefs = self.vault / '.beyin-preferences.json'
        before = prefs.read_bytes() if prefs.exists() else None
        self.assertEqual(self.scheduled_check().returncode, 4)
        self.assertEqual(before, prefs.read_bytes() if prefs.exists() else None)
        package = self.vault.parent / 'upgrade.zip'
        for argv in ([str(ROOT / 'scripts/build_v3_release.py'), '--output', str(package), '--version', '99.0.0'],
                     [str(self.vault / 'beyin.py'), 'update', '--package', str(package)],
                     [str(self.vault / 'beyin.py'), 'rollback']):
            done = subprocess.run([sys.executable, *argv], capture_output=True, text=True, encoding='utf-8',
                                  env=self.env, cwd=self.vault, timeout=600)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        doctor = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'doctor'], capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=self.vault, timeout=300)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertEqual(json.loads(doctor.stdout)['scheduled_check']['status'], 'needs_attention')
        self.assertIn('kullaniciya soyle: Beyin: sync uyarisi (2)', self.session_start())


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


class ThreadCountsTest(RunCase):
    """The open topics of Threads.md that got no new date, as counts in the same record and line (#1401)."""

    def setUp(self):
        super().setUp()
        path = mock.patch.object(sys, 'path', [str(SCRIPTS), *sys.path])
        path.start()
        self.addCleanup(path.stop)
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
        self.assertEqual(line, 'Zamanlanmis denetim acik konulari saydi; kullaniciya soyle, sormadan konu kapatma: '
                               'Beyin: 2 acik konuda en az 14 gundur yeni tarih yok (toplam 4, tarihsiz 1)'
                               ' - ayrinti: beyin.py triage\n')
        for _ in range(6):
            self.step(HEALTHY)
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
        (self.cli.parent / 'outputs.json').write_text('{}', encoding='utf-8')
        self.now += 86400
        record, code = scheduled.run(self.vault, self.state, self.cli, now=self.now)
        self.assertEqual((record['status'], code, record['threads_told_at']), ('error', 1, told))
        self.assertNotIn('threads', record)
        self.step(HEALTHY)
        self.assertEqual(self.waiting(), {})

    def test_doctor_and_the_human_lines_show_the_numbers_only(self):
        record, _ = self.step(HEALTHY)
        shown = scheduled.doctor(self.state, now=self.now)
        self.assertEqual(shown['threads'], {'open': 4, 'stale': 2, 'undated': 1, 'days': 14})
        entry = load('beyin_entry_thread_counts', ROOT / 'scripts/beyin_entry.py')
        text = entry.human_result(record, 'scheduled-check')
        self.assertIn('Acik konular (bilgi): toplam 4, en az 14 gundur yeni tarih almayan 2, tarihsiz 1. '
                      'Liste: beyin.py triage', text)
        self.assertTrue(entry.turkish_to_ascii(text).isascii())
        report = {'status': 'observed_metadata', 'scheduled_check': shown}
        self.assertIn('Açık konular (bilgi): toplam 4', entry.human_result(report, 'doctor'))
        self.assertEqual(entry.doctor_attention_count(report), 0)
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
