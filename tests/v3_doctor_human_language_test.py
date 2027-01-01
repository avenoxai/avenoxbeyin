"""Tests for #965: plain Turkish doctor --human wording, diacritics, fallback, and summary header."""
import io, json
from pathlib import Path
import subprocess, sys, time, unittest
from v3_package_helpers import inherited_env, run_python
ROOT = Path(__file__).resolve().parents[1]
from v3_entry_test import load_entry, InstalledCase

def healthy_report():
    return {'status': 'never_seen', 'pending_events': 0, 'acknowledged_events': 0,
        'lifecycle': {name: dict(status='never_seen', events=[]) for name in ('codex', 'claude', 'antigravity')},
        'hook_paths': {'status': 'ok', 'checked': 10},
        'tracked_machine_files': {'status': 'skipped', 'reason': 'not_git_repository'},
        'companion_hygiene': {'status': 'ok', 'over_limit': [], 'files': {}},
        'companion_rules_opening': {'status': 'ok', 'budget': 5000, 'chars': 300, 'share': 300, 'clipped': False},
        'jev': {'mode': 'off', 'configured': False},
        'knowledge_freshness': {'last_distilled_at': None, 'total_receipts': 0},
        'boundary': {'status': 'attention', 'findings': ['no_root_obsidian: missing']},
        'backup': {'status': 'unknown', 'backup_verified': False}}
FORBIDDEN_JARGON = ('dead-weight', 'olu agirlik', 'not_git_repository', 'skipped (', 'git_unavailable',
    'git_timeout', 'not_worktree', 'makbuz', 'Makbuz', 'Jev: kapali', 'Henuz ', 'Hafiza hijyeni', 'Son bilgi damitmasi',)
QUEUE_ON = {'enabled': True, 'valid': True, 'identity': True, 'queue_exists': True, 'pending_count': 0,
            'conflict_count': 0, 'applied_count': 0, 'failed_count': 0, 'dismissed_count': 0, 'status': 'ok'}
ATTENTION_GRID = (('hook error', {'hook-error.json': {'error': 'OSError'}}, 1),
    ('sync conflict', {'hook-health.json': {'sync': {'status': 'conflict'}}}, 1),
    ('pending events', {'status': 'pending', 'pending_events': 2}, 1),
    ('skill conflict', {'skill_conflicts': ['beyin']}, 1),
    ('instruction conflict', {'instruction_conflicts': [{'file': 'AGENTS.md', 'snippet': 'derle'}]}, 1),
    ('receipt view conflict', {'receipt_view_conflicts': [{'source': 'daily/v3/2026-11-01.md'}]}, 1),
    ('recovery required', {'updates': {'status': 'recovery_required'}}, 1),
    ('receipt line endings', {'receipt_line_endings': {'status': 'warning'}}, 1),
    ('scope unavailable', {'index_exclusions': {'status': 'unavailable', 'error': 'OSError'}}, 1),
    ('task check failed', {'task_completion': {'error': 'OperationalError'}}, 1),
    ('invalid Jev', {'jev': dict(mode='off', configured=True, config_valid=False)}, 1),
    ('Jev needs turn mode', {'jev': dict(mode='on', context_mode='session', context_mode_notice=True)}, 1),
    ('invalid reminder', {'context_fill': {'status': 'invalid', 'error': 'bad value'}}, 1),
    ('update blocked', {'exclusions_error': 'not valid JSON'}, 1),
    ('hygiene unavailable', {'companion_hygiene': {'status': 'unavailable', 'error': 'OSError'}}, 1),
    ('rules stale', {'companion_rules_opening': {'status': 'stale'}}, 1),
    ('project rules stale', {'companion_rules_opening': dict(status='ok', project_rules=[dict(status='stale')])}, 1),
    ('project rules clipped', {'companion_rules_opening': dict(status='ok', budget=5000, project_rules=[
        dict(status='clipped', source='a/Kurallar.md', chars=4000, share=2000)])}, 1),
    ('reference scan failed', {'instruction_references': dict(status='unavailable', error='PermissionError')}, 1),
    ('dead link', {'instruction_references': dict(dead_count=1, dead=[dict(file='AGENTS.md', line=1, target='Yok')])}, 1),
    ('invalid parallel', {'parallel_sessions': {'valid': False}}, 1),
    ('invalid dedupe', {'context_dedupe': {'valid': False}}, 1),
    ('invalid devices', {'devices': {'valid': False}}, 1),
    ('missing attributes', {'devices': dict(enabled=True, level='computers', gitattributes={'exists': False})}, 1),
    ('missing Python', {'global_bridge_paths': dict(status='stale', stale=[dict(harness='codex', reason='python_missing')])}, 1),
    ('invalid projects', {'project_scopes': dict(status='error', error='invalid JSON')}, 1),
    ('missing project', {'project_scopes': dict(status='warning', missing_folders=['Gone'])}, 1),
    ('device stash', {'devices': dict(enabled=True, valid=True, level='computers', stash_count=2)}, 1),
    ('rules clipped', {'companion_rules_opening': dict(status='clipped', chars=9000, budget=5000, share=2400)}, 1),
    ('invalid scope', {'index_exclusions': dict(status='ok', excluded_dirs=[], error='not valid JSON')}, 1),
    ('state split', {'state_location': dict(warnings=['state_split: two'], sibling_state_roots=['/a', '/b'])}, 1),
    ('tracked', {'tracked_machine_files': dict(status='warning', tracked=['.beyin-runtime.json'])}, 1),
    ('scheduled failure', {'scheduled_check': dict(status='error', age_hours=3, error='RuntimeError')}, 1),
    ('queue settings invalid', {'mutation_queue': {'valid': False}}, 1),
    ('queue file unreadable', {'mutation_queue': {'valid': True, 'enabled': True, 'queue_exists': True, 'status': 'invalid'}}, 1),
    ('queue unavailable', {'mutation_queue': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    ('queue conflict', {'mutation_queue': dict(QUEUE_ON, status='needs_attention', conflict_count=1)}, 1),
    ('queue failed', {'mutation_queue': dict(QUEUE_ON, status='needs_attention', failed_count=1)}, 1),
    ('queue pending', {'mutation_queue': dict(QUEUE_ON, status='pending', pending_count=2)}, 1),
    ('queue off with conflict', {'mutation_queue': dict(QUEUE_ON, enabled=False, status='needs_attention', conflict_count=1)}, 1),
    ('queue settings invalid and conflict', {'mutation_queue': dict(QUEUE_ON, valid=False, enabled=False,
                                                                    status='needs_attention', conflict_count=1)}, 2),
    ('scheduled check and the same live fault', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3,
                                                                     'issues': {'hook': 1}},
                                                 'hook-error.json': {'at': 1.0, 'error': 'OSError'}}, 1),
    ('scheduled sync finding and another live fault', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3,
                                                                           'issues': {'sync_conflict': 1}},
                                                       'skill_conflicts': ['beyin']}, 2),
    # Lines merged beside #990 in 3.19.0: a note only a non-standard spelling keeps private (#963,
    # a succeeded sync, so no sync line) and an identity file the opening starves (#916, #932).
    ('privacy spelling count', {'hook-health.json': {'sync': {'status': 'succeeded', 'warnings': [],
                                                              'privacy_frontmatter_count': 2}}}, 1),
    ('privacy spelling count and degraded sync', {'hook-health.json': {'sync': {
        'status': 'degraded', 'warnings': [{'source': 'a.md', 'reason': 'x'}], 'privacy_frontmatter_count': 1}}}, 2),
    ('private-looking property that hides nothing', {'hook-health.json': {'sync': {
        'status': 'succeeded', 'warnings': [], 'privacy_frontmatter_count': 1, 'privacy_open_count': 1}}}, 1),
    ('privacy spelling and a property that hides nothing', {'hook-health.json': {'sync': {
        'status': 'succeeded', 'warnings': [], 'privacy_frontmatter_count': 3, 'privacy_open_count': 1}}}, 2),
    ('identity omitted from opening', {'companion_opening': {'status': 'warn', 'identity': 'Core.md', 'budget': 8000,
                                                             'files': {'Core.md': {'chars': 900, 'share': 0,
                                                                                   'clipped': True, 'omitted': True}}}}, 1),
    ('identity clipped at opening', {'companion_opening': {'status': 'warn', 'identity': 'Soul.md', 'budget': 8000,
                                                           'files': {'Soul.md': {'chars': 900, 'share': 120,
                                                                                 'clipped': True, 'omitted': False}}}}, 1),
    # #988 (#964): the unreadable-notes block and the sync line are one fault, counted once.
    ('unreadable notes from the CLI sync', {'sync_warnings': {'count': 2, 'truncated': False, 'warnings': [
        {'source': 'a.md', 'reason': 'unterminated frontmatter'}, {'source': 'b.md', 'reason': 'invalid visibility'}]}}, 1),
    ('unreadable notes and a degraded hook sync', {'hook-health.json': {'sync': {'status': 'degraded'}},
                                                   'sync_warnings': {'count': 1, 'truncated': False, 'warnings': [
                                                       {'source': 'a.md', 'reason': 'unterminated frontmatter'}]}}, 1),
    ('missing companion file', {'companion_sources': {'status': 'missing', 'missing': ['Core.md'],
                                                      'identity_missing': True, 'directory': '850-Companion'}}, 1),
    ('companion folder ambiguous', {'companion_sources': {'status': 'ambiguous_directory', 'missing': []}}, 1),
    ('companion sources unavailable', {'companion_sources': {'status': 'unavailable', 'error': 'OSError', 'missing': []}}, 1),
    ('no unreadable notes, companion files present', {'sync_warnings': {'count': 0, 'warnings': [], 'truncated': False},
                                                      'companion_sources': {'status': 'ok', 'missing': []}}, 0),
    ('journal omitted from opening', {'companion_opening': {'status': 'ok', 'budget': 8000, 'files': {
        'Journal.md': {'chars': 900, 'share': 0, 'clipped': True, 'omitted': True}}}}, 0),
    ('journal clipped at opening', {'companion_opening': {'status': 'ok', 'budget': 8000, 'files': {
        'Journal.md': {'chars': 900, 'share': 40, 'clipped': True, 'omitted': False}}}}, 0),
    ('companion opening has no sources', {'companion_opening': {'status': 'no_sources', 'files': {}}}, 0),
    ('env overrides', {'env_overrides': {'BEYIN_V3_SKIP': '1', 'BEYIN_V3_ABSTAIN_COVERAGE': '0.6'}}, 0),
    ('privacy spelling count zero', {'hook-health.json': {'sync': {'status': 'succeeded', 'warnings': [],
                                                                   'privacy_frontmatter_count': 0}}}, 0),
    ('backup remote', {'backup': {'status': 'remote_configured', 'backup_verified': False}}, 0),
    ('unmanaged skills', {'skill_unmanaged': ['mine']}, 0),
    ('note usage', {'note_usage': {'tracked': 3, 'dead_weight_count': 1, 'feedback_totals': {}}}, 0),
    ('receipt coverage', {'receipt_coverage': {'total': 4, 'covered': 1, 'ratio': 0.25, 'last_7d': {}}}, 0),
    ('storage compact', {'state_storage': {'compact_suggested': True, 'database_bytes': 9000000, 'free_bytes': 5000000}}, 0),
    ('features on', {'parallel_sessions': {'enabled': True, 'active': 1}, 'context_dedupe': {'enabled': True, 'sessions': 2},
                     'mutation_queue': {'enabled': True, 'valid': True}, 'devices': {'enabled': True, 'level': 'icloud'}}, 0),
    ('queue on and empty', {'mutation_queue': dict(QUEUE_ON, status='ok', applied_count=3, dismissed_count=1)}, 0),
    ('scheduled check healthy', {'scheduled_check': {'status': 'ok', 'age_hours': 3}}, 0),
    ('jev on in turn mode', {'jev': {'mode': 'on', 'provider': 'typesafe', 'automatic_model_calls': True,
                                     'context_mode': 'turn', 'last_24h': {'calls': 4}}}, 0),
    ('new release', {'updates': {'status': 'available', 'version': '9.9.9', 'release_url': 'https://example.invalid/r'}}, 0),
)

class DoctorHumanLanguageUnitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entry = load_entry()

    def test_git_without_a_repo_is_quiet_and_errors_have_no_raw_codes(self):
        for reason in ('not_git_repository', 'not_worktree', 'git_unavailable', 'git_timeout',
                       'sparse_checkout_or_index', 'git_error'):
            skipped = reason in ('not_git_repository', 'not_worktree', 'git_unavailable')
            tracked = dict(status='skipped' if skipped else 'unavailable', reason=reason)
            report = dict(healthy_report(), tracked_machine_files=tracked)
            text = self.entry.human_result(report, 'doctor')
            self.assertEqual(self.entry._human_texts().doctor_report(report)[0], int(not skipped))
            self.assertNotIn(reason, text)
            if reason == 'git_timeout':
                self.assertIn('daha sonra tekrar deneyin', text)
            self.assertNotIn('.obsidian', text)
    def test_advice_and_figures_in_plain_turkish(self):
        self.assertIn('Akıllı bağlam desteği (Jev): kapalı', self.entry.human_result(healthy_report(), 'doctor'))
        self.assertIn('gölge (yalnız)', self.entry.human_result(dict(mode='shadow', provider='laya'), 'jev'))
        report = dict(healthy_report(), skill_conflicts=['fatura'],
                      note_usage=dict(tracked=12, dead_weight_count=3, feedback_totals=dict(ok=5, wrong=1, stale=2)),
                      jev=dict(mode='on', provider='typesafe', automatic_model_calls=True, last_24h=dict(calls=4)),
                      receipt_coverage=dict(total=4, covered=3, ratio=.75, hermes_without_terminal=2,
                                            missing_no_observed_edit=1, last_7d={'ratio': .5}),
                      knowledge_freshness=dict(last_distilled_at='2026-10-01T00:00:00Z', days_ago=3, receipts_since=7))
        text = self.entry.human_result(report, 'doctor')
        for word in ('fatura', 'sembolik bağlantı', '.agents/skills', '.claude/skills', '.kiro/skills', 'skill-sync',
                     '3 hiç kullanılmayan', 'faydalı: 5', 'yanlış: 1', 'eskimiş: 2', '4 çağrı', 'otomatik bağlam: açık',
                     '%75', 'son 7 gün: %50', '1 eksik oturumda düzenleme gözlenmedi',
                     'Hermes: 2', '3 gün önce', '7 oturum kaydı'):
            self.assertIn(word, text)
        for word in FORBIDDEN_JARGON:
            self.assertNotIn(word, text)
    def test_multiple_faults_add_up(self):
        over = {'Threads.md': dict(chars=12000, limit=8000), 'Last-Session.md': dict(chars=6000, limit=3000)}
        report = dict(healthy_report(), status='needs_attention',
                      companion_hygiene=dict(status='over_limit', over_limit=list(over), files=over))
        report['hook-health.json'] = {'sync': {'status': 'degraded'}}
        report['hook-error.json'] = {'error': 'INTERNAL_SECRET_TRACEBACK'}
        text = self.entry.human_result(report, 'doctor')
        self.assertEqual(text.splitlines()[0], 'Bakmanız gereken 4 şey var.')
        self.assertNotIn('INTERNAL_SECRET_TRACEBACK', text)
        self.assertIn('sync', text)
        bare = self.entry.human_result({'status': 'needs_attention'}, 'doctor')
        self.assertIn('1 şey', bare.splitlines()[0])
    def test_an_over_limit_file_with_open_conflict_markers_is_one_item(self):
        root, project = 'Hafiza', 'Projeler/Ev/Hafiza'
        size = {'chars': 9000, 'limit': 8000}
        reason = 'unresolved git conflict markers; resolve the merge before sync'
        report = dict(healthy_report(), status='needs_attention',
                      companion_hygiene={'status': 'over_limit', 'directory': root,
                                         'over_limit': ['Threads.md', 'Journal.md', project + '/Threads.md'],
                                         'files': {'Threads.md': size, 'Journal.md': size},
                                         'projects': [{'directory': project, 'files': {'Threads.md': size}}]},
                      sync_warnings={'count': 2, 'warnings': [{'source': root + '/Threads.md', 'reason': reason},
                                                              {'source': project + '/Threads.md', 'reason': reason}]})
        text = self.entry.human_result(report, 'doctor', '3.12.0')
        self.assertEqual([line.split(' ')[2] for line in text.splitlines() if line.startswith('Hafıza hijyeni: ')],
                         ['Journal.md'])
        self.assertEqual(text.splitlines()[0], 'Bakmanız gereken 2 şey var.')
        report['sync_warnings']['warnings'][0]['source'] = [root + '/Threads.md']  # a damaged record
        self.assertIn('Hafıza hijyeni: ', self.entry.human_result(report, 'doctor', '3.12.0'))
    def test_every_counted_item_prints_its_own_line(self):
        baseline = self.entry.human_result(healthy_report(), 'doctor', '3.12.0').splitlines()
        for label, overrides, expected in ATTENTION_GRID:
            with self.subTest(label):
                report = dict(healthy_report(), **overrides)
                count = self.entry._human_texts().doctor_report(report)[0]
                self.assertEqual(count, expected)
                lines = self.entry.human_result(report, 'doctor', '3.12.0').splitlines()
                self.assertIn(f'{expected} şey' if expected else 'Her şey yolunda', lines[0])
                self.assertTrue(self.entry.turkish_to_ascii(' '.join(lines)).isascii())
                new = [line for line in lines[1:] if line not in baseline and not line.startswith('Ajanınıza "beyin doktor"')]
                brief = self.entry.human_result(report, 'doctor', '3.12.0', brief=True).splitlines()
                opening = self.entry._human_texts().doctor_opening_lines(report, count, self.entry.python_command())
                self.assertEqual(brief[:len(opening)], opening)
                if expected:
                    self.assertTrue(set(brief[len(opening):-1]) & set(new), brief)
                    self.assertFalse(set(brief[len(opening):-1]) & set(baseline), brief)
                    self.assertTrue(brief[-1].endswith('beyin.py doctor --human'), brief)
    def test_a_step_to_take_is_named_in_the_terminal_too(self):
        opening = {'status': 'ok', 'identity': 'Core.md', 'files': {'Core.md': {'pinned_omitted': 2}}}
        for overrides, words in (({'skill_copies_behind': ['beyin']}, 'skill-sync'), ({'companion_opening': opening}, 'Sabitlenmiş'),
                                 ({'inbox': {'folders': [{'folder': 'Gelen', 'error': 'PermissionError'}]}}, 'okunamadı')):
            with self.subTest(words):
                self.assertIn(words, self.entry.human_result(dict(healthy_report(), **overrides), 'doctor', '3.12.0', brief=True))
    def test_update_guide_keeps_the_warning_before_deleting_state(self):
        location = dict(warnings=['state_split: two'], sibling_state_roots=['/a', '/b'])
        text = self.entry.human_result(dict(healthy_report(), state_location=location), 'doctor')
        self.assertIn('State konumu (bilgi): ', text)
        self.assertIn('`State konumu (bilgi):`', (ROOT / 'docs/v3/UPDATE.md').read_text(encoding='utf-8'))
    def test_queue_line_names_the_step_for_each_waiting_record(self):
        lines = {label: self.entry.human_result(dict(healthy_report(), **overrides), 'doctor', '3.12.0')
                 for label, overrides, _ in ATTENTION_GRID if label.startswith('queue')}
        self.assertIn('--list --status conflict', lines['queue conflict'])
        self.assertIn('--list --status failed', lines['queue failed'])
        self.assertIn('2 bekleyen', lines['queue pending'])
        self.assertIn('--replay', lines['queue pending'])
        both = dict(healthy_report(), mutation_queue=dict(QUEUE_ON, status='needs_attention', pending_count=1,
                                                          conflict_count=1, failed_count=1))
        text = self.entry.human_result(both, 'doctor', '3.12.0')
        self.assertEqual(self.entry._human_texts().doctor_report(both)[0], 1)  # one queue, one line
        self.assertIn('--replay; incelemek için: ', text)
        self.assertIn('beyin.py mutation-queue --list; inceledikten', text)  # both kinds: no --status filter
        self.assertNotIn('incelemek', lines['queue file unreadable'])
    def test_unreadable_scheduled_check_is_visible_in_both_reports(self):
        report = dict(healthy_report(), status='observed_metadata', scheduled_check={'status': 'unreadable'})
        for brief in (False, True):
            with self.subTest(brief=brief):
                count, lines = self.entry._human_texts().doctor_report(report, brief=brief)
                self.assertEqual(count, 1)
                self.assertEqual(sum('denetimin kaydı okunamadı' in line for line in lines), 1)
                self.assertNotIn('Her şey yolunda', lines[0])

    def test_scheduled_managed_changes_are_named_and_not_counted_twice(self):
        scheduled = {'status': 'needs_attention', 'age_hours': 1, 'issues': {'managed_files': 1}}
        report = dict(healthy_report(), scheduled_check=scheduled, skill_conflicts=['example'])
        self.assertEqual(self.entry._human_texts().doctor_report(report)[0], 2)
        text = self.entry.human_result(report, 'doctor', '3.12.0')
        self.assertIn('yönetilen dosya farkı (1)', text)
        self.assertIn('beyin.py doctor; düzelttikten sonra', text)
        scheduled['issues'] = {'managed_files': 1, 'sync_conflict': 1}
        self.assertIn('beyin.py sync; düzelttikten sonra', self.entry.human_result(report, 'doctor', '3.12.0'))
        scheduled['issues'] = {'managed_files': 1}
        report['katman'] = {'degisen_yonetilen': [{'path': 'example.py', 'reason': 'deleted'}]}
        self.assertEqual(self.entry._human_texts().doctor_report(report)[0], 2)
    def test_scheduled_damaged_file_is_named_and_not_counted_twice(self):
        scheduled = {'status': 'needs_attention', 'age_hours': 1, 'issues': {'damaged_files': 1}}
        report = dict(healthy_report(), scheduled_check=scheduled)
        self.assertEqual(self.entry._human_texts().doctor_report(report)[0], 1)
        text = self.entry.human_result(report, 'doctor', '3.12.0')
        self.assertIn('bozuk dosya (1)', text)
        self.assertIn('beyin.py doctor; düzelttikten sonra', text)
        report['damaged_files'] = [{'file': 'memory.sqlite3', 'location': 'state'}]
        self.assertEqual(self.entry._human_texts().doctor_report(report)[0], 1)

    def test_stream_encodings(self):
        import unicodedata
        turkish = 'Arşiv İstanbul Kâğıt ığüşöç'
        nfd = unicodedata.normalize('NFD', turkish)
        self.assertEqual(self.entry.safe_stream_text(turkish, io.StringIO()), turkish)
        for encoding in ('ascii', 'cp1252', 'cp437', 'cp1254', 'utf-8'):
            stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
            expected = {'utf-8': nfd, 'cp1254': turkish}.get(encoding, 'Arsiv Istanbul Kagit igusoc')
            self.assertEqual(self.entry.safe_stream_text(nfd, stream), expected)
        lowered = 'İstanbul Café'.lower()
        for encoding, expected in (('ascii', 'istanbul caf?'), ('cp1252', 'istanbul café'), ('cp437', 'istanbul café')):
            with self.subTest(encoding=encoding):
                stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='strict')
                self.assertEqual(self.entry.safe_stream_text(lowered, stream), expected)
        sample = 'Bakmanız gereken 1 şey var. 📦 arşive taşınır'
        for encoding in ('utf-8', 'cp1254', 'ascii', 'cp1252'):
            with self.subTest(encoding=encoding):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, errors='strict')
                self.entry.print_human(sample, stream)
                stream.flush()
                text = raw.getvalue().decode(encoding)
                if encoding in ('ascii', 'cp1252'):
                    self.assertIn('Bakmaniz gereken 1 sey var.', text)
                    self.assertIn('arsive tasinir', text)
                else:
                    self.assertIn('Bakmanız gereken 1 şey var.', text)
                if encoding == 'utf-8':
                    self.assertIn('📦', text)
        class UnknownEncodingStream(io.StringIO):
            encoding = 'nonexistent-codec-965'
        unknown_stream = UnknownEncodingStream()
        self.entry.print_human(sample, unknown_stream)
        unknown_out = unknown_stream.getvalue()
        self.assertIn('Bakmaniz gereken 1 sey var.', unknown_out)
        self.assertTrue(unknown_out.isascii())

class InstalledReportTest(InstalledCase):
    def test_scheduled_record_in_doctor(self):
        finished = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 9000))
        for status, expected in (('ok', 'sağlıklı'), ('error', 'denetim tamamlanamadı'),
                                 ('needs_attention', 'dikkat gerekiyor (eşitleme çakışması (1), eşitleme uyarısı (2))')):
            issues = {'sync_conflict': 1, 'sync_degraded': 2} if status == 'needs_attention' else {}
            record = dict(schema=1, status=status, finished_at=finished, issues=issues)
            (self.state / 'scheduled-check.json').write_text(json.dumps(record), encoding='utf-8')
            self.assertIn('son kontrol 2 saat önce, ' + expected, self.beyin('doctor', '--human'))
        path = self.state / 'scheduled-check.json'
        path.write_text('{broken', encoding='utf-8')
        self.assertEqual(self.doctor()['scheduled_check'], {'status': 'unreadable'})
        human = self.beyin('doctor', '--human')
        self.assertIn('Son zamanlanmış denetimin kaydı okunamadı', human)
        self.assertNotIn('Her şey yolunda', human)
        self.assertEqual(path.read_text(encoding='utf-8'), '{broken')

    def test_a_healthy_vault_answers_a_terminal_in_one_line(self):
        vault, env = self.vault, self.env
        def terminal(*args):
            run = 'import runpy, sys; sys.stdout.isatty = lambda: True; runpy.run_path("beyin.py", run_name="__main__")'
            done = run_python('-c', [run, *args], vault, env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.decode()
        (vault / 'Günce.md').write_text('---\nvisibility: private\n---\nÖzel.\n', encoding='utf-8')
        terminal('sync')
        self.observe('claude')
        self.assertEqual(terminal('doktor').strip(), 'Her şey yolunda; yapmanız gereken bir şey yok.')
        full = terminal('doctor', '--human')
        for line in ('claude: olay görüldü', 'Özel: 1 not (bilgi).', 'Yedek (bilgi): ', 'Sürüm kontrolü henüz yapılmadı'):
            self.assertIn(line, full)
        self.assertEqual(json.loads(terminal('doctor', '--json'))['privacy']['private_notes'], 1)
        self.assertIn('Proje kuralı sorgu teşhisi', terminal('doctor', '--query', 'Örnek'))
        (vault / 'Eksik.md').write_text('---\ntitle: Açık\n', encoding='utf-8')
        terminal('sync')
        brief = terminal('doctor')
        self.assertIn('Bakmanız gereken 1 şey var.', brief)
        self.assertIn('Eksik.md', brief)
        self.assertNotIn('Yedek (bilgi)', brief)
        self.assertIn('beyin.py doctor --human', brief.splitlines()[-1])

    def test_only_managed_root_bytecode_is_exempt_from_code_directory_warning(self):
        import py_compile
        vault = self.vault
        cache = vault / '__pycache__'
        bytecode = Path(py_compile.compile(str(vault / 'beyin.py'), doraise=True))
        def boundary():
            return self.doctor()['boundary']
        clean = boundary()
        self.assertEqual(clean['code_dirs'], [])
        self.assertFalse(any(finding.startswith('code_inside_vault:') for finding in clean['findings']))
        self.assertTrue(bytecode.is_file())
        nested = vault / 'notes' / '__pycache__'
        nested.mkdir(parents=True)
        (nested / bytecode.name).touch()
        self.assertEqual(boundary()['code_dirs'], ['notes/__pycache__'])
        (cache / 'other.cpython-314.pyc').touch()
        mixed = boundary()
        self.assertEqual(mixed['code_dirs'], ['__pycache__', 'notes/__pycache__'])
        self.assertTrue(any(finding.startswith('code_inside_vault:') for finding in mixed['findings']))
    def test_installed_doctor_human_vs_json_healthy_and_over_limit(self):
        self.beyin_json('sync')
        text = self.beyin('doctor', '--human')
        self.assertTrue(text.startswith('Her şey yolunda'), text)
        self.assertNotIn(str(self.state), text)
        for ch in 'şğıöüç':
            self.assertIn(ch, text)
        for forbidden in FORBIDDEN_JARGON:
            self.assertNotIn(forbidden, text)
        payload = self.doctor()
        self.assertEqual((payload['status'], payload['companion_hygiene']['over_limit']), ('never_seen', []))
        self.assertTrue({'tracked_machine_files', 'jev', 'note_usage'} <= payload.keys())
        threads = self.vault / '🔮 850-Companion/Threads.md'
        threads.write_text('# Threads\n\n' + ('- Aktif konu satırı.\n' * 500), encoding='utf-8')
        warning = self.beyin('doctor', '--human')
        self.assertIn('1 şey', warning.splitlines()[0])
        self.assertIn('Hafıza hijyeni: Threads.md', warning)
        self.assertIn('arşive taşınır', warning)
        self.assertEqual(self.doctor()['companion_hygiene']['over_limit'], ['Threads.md'])
    def test_installed_queue_conflict_is_counted_until_dismissed(self):
        root, vault, cli = self.root, self.vault, self.beyin
        (vault / 'notes').mkdir(exist_ok=True)
        (vault / 'notes' / 'conflict.md').write_text('# Conflict\n\nbody\n', encoding='utf-8', newline='\n')
        mutation = root / 'mutation.json'
        mutation.write_text(json.dumps({'action': 'note_create', 'source': 'notes/conflict.md',
                                        'payload': {'text': '# New\n'}}), encoding='utf-8', newline='\n')
        cli('sync')
        cli('mutation-queue', '--enable')
        cli('mutation-queue', '--enqueue', '--file', mutation)
        self.assertIn('--replay', cli('doctor', '--human'))
        self.assertEqual(json.loads(cli('mutation-queue', '--replay'))['conflicts'], 1)
        self.assertEqual(self.doctor()['mutation_queue']['status'], 'needs_attention')
        human = cli('doctor', '--human')
        for word in ('1 şey', '--retry', '--dismiss', '--status conflict'):
            self.assertIn(word, human)
        listed = json.loads(cli('mutation-queue', '--list', '--status', 'conflict'))
        records = listed['mutations'] if isinstance(listed, dict) else listed
        self.assertEqual(len(records), 1)
        cli('mutation-queue', '--dismiss', records[0]['mutation_id'])
        self.assertIn('Her şey yolunda', cli('doctor', '--human').splitlines()[0])

    def test_installed_goal_and_jev_commands_preserve_payload_in_human_mode(self):
        self.beyin_json('preferences', '--session-goal', 'on')
        self.beyin_json('sync')
        human_goal = self.beyin('goal', '--harness', 'claude', '--session', 's1', '--set', 'Release v3.44', '--human')
        parsed = json.loads(human_goal)
        self.assertEqual(parsed, {'goals': ['Release v3.44']})
        self.assertNotIn('İşlem sonucu: tamamlandı', human_goal)
        read_goal = self.beyin('goal', '--harness', 'claude', '--session', 's1', '--human')
        self.assertEqual(json.loads(read_goal), {'goals': ['Release v3.44']})
        entry = load_entry()
        for cmd, payload in (
            ('jev-review', {'verdict': 'reject', 'reason': 'missing evidence'}),
            ('jev-answer', {'verdict': 'unsupported', 'claims': []}),
            ('jev-memory', {'verdict': 'keep', 'score': 0.9}),
        ):
            with self.subTest(command=cmd):
                self.assertEqual(json.loads(entry.human_result(payload, cmd)), payload)
        # Negative control: commands with a Turkish text form keep rendering prose.
        self.assertIn('Eşitleme', entry.human_result({'status': 'succeeded', 'indexed': 1}, 'sync'))

class LastCheckTimeTest(unittest.TestCase):
    @unittest.skipUnless(hasattr(time, 'tzset'), 'TZ selects the process zone on POSIX only')
    def test_the_last_update_check_is_shown_in_local_time(self):
        code = ("import runpy, sys; entry = runpy.run_path(sys.argv[1]); "
                "print(entry['update_lines']({'status': 'disabled', 'checked_at': 1798754400})[-1])")
        shown = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'scripts/beyin_entry.py')], text=True,
                               capture_output=True, encoding='utf-8', env=inherited_env(TZ='Etc/GMT-3'), timeout=60)
        self.assertEqual(shown.stdout.strip(), 'Son kontrol: 2027-01-01 01:00', shown.stderr)  # 22:00 UTC
