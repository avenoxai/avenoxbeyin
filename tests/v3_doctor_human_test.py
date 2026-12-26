"""What `doctor --human` prints for a report: plain Turkish, one line for each counted fault, safe on every console."""
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, inherited_env

sys.path.insert(0, str(ROOT / 'scripts'))
import beyin_entry as entry

NOTHING_TO_DO = 'Her şey yolunda; sırada ilk oturumu açmak var.'
NEVER_SEEN = ('Henüz gerçek bir istemci oturumu gözlenmedi; ilk sohbetinizde izlenmeye başlar '
              '(Codex, Kiro ve Antigravity önce güven onayı ister).')
UNUSED = 'Henüz oturum gözlenmeyen istemciler: '
ALL_CLIENTS = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')


def healthy_report():
    return {
        'status': 'never_seen',
        'pending_events': 0,
        'acknowledged_events': 0,
        'lifecycle': {
            'codex': {'status': 'never_seen', 'events': []},
            'claude': {'status': 'never_seen', 'events': []},
            'antigravity': {'status': 'never_seen', 'events': []},
        },
        'hook-health.json': None,
        'hook-error.json': None,
        'hook_paths': {'status': 'ok', 'checked': 10},
        'tracked_machine_files': {'status': 'skipped', 'tracked': [], 'reason': 'not_git_repository'},
        'state_location': {'warnings': []},
        'updates': {'status': 'unknown'},
        'companion_hygiene': {'status': 'ok', 'over_limit': [], 'files': {}},
        'companion_rules_opening': {'status': 'ok', 'budget': 5000, 'chars': 300, 'share': 300, 'clipped': False},
        'instruction_references': {'checked_files': 4, 'dead_count': 0, 'dead': [], 'truncated': False},
        'jev': {'mode': 'off', 'configured': False},
        'knowledge_freshness': {
            'last_distilled_at': None,
            'days_ago': None,
            'receipts_since': 0,
            'total_receipts': 0,
            'latest_source': None,
        },
        'instruction_conflicts': [],
        'skill_conflicts': [],
        'receipt_view_conflicts': [],
        'task_completion': {'strict_issue_count': 0, 'strict_issues': []},
        'validity': {'ignored_rejection_count': 0, 'ignored_rejections': []},
        'supersedes': {'dead_count': 0, 'dead': [], 'truncated': False},
        'boundary': {'status': 'attention', 'findings': ['no_root_obsidian: missing']},
        'backup': {'status': 'unknown', 'backup_verified': False},
        'project_scopes': {'status': 'absent'},
    }


FORBIDDEN_JARGON = (
    'dead-weight',
    'olu agirlik',
    'not_git_repository',
    'skipped (',
    'git_unavailable',
    'git_timeout',
    'not_worktree',
    'makbuz',
    'Makbuz',
    'Jev: kapali',
    'Henuz ',
    'Hafiza hijyeni',
    'Son bilgi damitmasi',
)


# beyin_v3_mutation.status() for an enabled queue file with no records in it.
# beyin_v3_mutation.status() for an enabled queue file with no records in it.
QUEUE_ON = {'enabled': True, 'valid': True, 'identity': True, 'queue_exists': True, 'pending_count': 0,
            'conflict_count': 0, 'applied_count': 0, 'failed_count': 0, 'dismissed_count': 0, 'status': 'ok'}


# One fault per row: (label, report overrides, expected summary count). A counted row must
# print its own line; a check that prints nothing (an 'unavailable' optional report) counts 0.
# One fault per row: (label, report overrides, expected summary count). A counted row must
# print its own line; a check that prints nothing (an 'unavailable' optional report) counts 0.
ATTENTION_GRID = (
    ('sync degraded', {'hook-health.json': {'sync': {'status': 'degraded'}}}, 1),
    ('sync conflict', {'hook-health.json': {'sync': {'status': 'conflict'}}}, 1),
    ('hook error', {'hook-error.json': {'at': 1.0, 'error': 'OSError'}}, 1),
    ('pending events', {'status': 'pending', 'pending_events': 2}, 1),
    ('stale hook paths', {'hook_paths': {'status': 'stale', 'stale': [{'file': '.codex/hooks.json', 'reason': 'unreadable'}]}}, 1),
    ('lost hook entries', {'hook_paths': {'status': 'stale', 'checked': 20, 'missing': [
        {'file': '.claude/settings.local.json', 'events': ['Stop']}]}}, 1),
    ('stale bridges', {'global_bridge_paths': {'status': 'stale', 'stale': [{'harness': 'codex'}]}}, 1),
    ('bridge without its Python', {'global_bridge_paths': {'status': 'stale', 'stale': [
        {'harness': 'codex', 'event': 'Stop', 'reason': 'python_missing'}]}}, 1),
    ('stale omp copy', {'omp_global_hook': {'path': '/home/u/.omp/agent/hooks/pre/beyin-v3.ts', 'stale': True}}, 1),
    ('skill conflict', {'skill_conflicts': ['beyin']}, 1),
    ('instruction conflict', {'instruction_conflicts': [{'file': 'AGENTS.md', 'snippet': 'derle'}]}, 1),
    ('receipt view conflict', {'receipt_view_conflicts': [{'source': 'daily/v3/2026-11-01.md'}]}, 1),
    ('exclusions error', {'exclusions_error': 'not valid JSON'}, 1),
    ('companion over limit', {'companion_hygiene': {'status': 'over_limit', 'over_limit': ['Threads.md'],
                                                    'files': {'Threads.md': {'chars': 9000, 'limit': 8000}}}}, 1),
    ('companion unavailable', {'companion_hygiene': {'status': 'unavailable', 'error': 'OSError'}}, 1),
    ('rules clipped', {'companion_rules_opening': {'status': 'clipped', 'chars': 9000, 'budget': 5000, 'share': 2400}}, 1),
    ('rules stale', {'companion_rules_opening': {'status': 'stale'}}, 1),
    ('project rules clipped', {'companion_rules_opening': {'status': 'ok', 'budget': 5000, 'project_rules': [
        {'status': 'clipped', 'source': 'projects/a/Kurallar.md', 'chars': 4000, 'share': 2000}]}}, 1),
    ('project rules stale', {'companion_rules_opening': {'status': 'ok', 'project_rules': [
        {'status': 'stale', 'source': 'projects/a/Kurallar.md'}]}}, 1),
    ('task completion', {'task_completion': {'strict_issue_count': 2, 'strict_issues': []}}, 1),
    ('task completion error', {'task_completion': {'strict_issue_count': 0, 'error': 'OperationalError: x'}}, 1),
    ('validity', {'validity': {'ignored_rejection_count': 1, 'ignored_rejections': []}}, 1),
    ('validity error', {'validity': {'ignored_rejection_count': 0, 'error': 'OperationalError: x'}}, 1),
    ('project scopes error', {'project_scopes': {'status': 'error', 'error': 'invalid JSON: JSONDecodeError'}}, 1),
    ('project scopes warning', {'project_scopes': {'status': 'warning', 'missing_folders': ['Gone']}}, 1),
    ('project scopes unavailable', {'project_scopes': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    ('recovery required', {'updates': {'status': 'recovery_required'}}, 1),
    ('context fill invalid', {'context_fill': {'status': 'invalid', 'error': 'bad value'}}, 1),
    ('jev config invalid', {'jev': {'mode': 'off', 'configured': True, 'config_valid': False}}, 1),
    ('knowledge freshness unavailable', {'knowledge_freshness': {'status': 'unavailable', 'error': 'OperationalError'}}, 1),
    ('references unavailable', {'instruction_references': {'status': 'unavailable', 'error': 'PermissionError'}}, 1),
    ('dead references', {'instruction_references': {'dead_count': 1, 'dead': [{'file': 'AGENTS.md', 'line': 1, 'target': 'Yok'}]}}, 1),
    ('dead supersedes', {'supersedes': {'dead_count': 1, 'dead': [
        {'source': 'a.md', 'value': 'b', 'reason': 'unresolved supersedes reference'}]}}, 1),
    ('parallel invalid', {'parallel_sessions': {'valid': False}}, 1),
    ('parallel unavailable', {'parallel_sessions': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    ('dedupe invalid', {'context_dedupe': {'valid': False}}, 1),
    ('dedupe unavailable', {'context_dedupe': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    ('queue settings invalid', {'mutation_queue': {'valid': False}}, 1),
    ('queue file unreadable', {'mutation_queue': {'valid': True, 'enabled': True, 'queue_exists': True, 'status': 'invalid'}}, 1),
    ('queue unavailable', {'mutation_queue': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    # Counts as beyin_v3_mutation.status() reports them: a conflict or failed record is not applied
    # until it is retried or dismissed, a pending one until --replay runs.
    ('queue conflict', {'mutation_queue': dict(QUEUE_ON, status='needs_attention', conflict_count=1)}, 1),
    ('queue failed', {'mutation_queue': dict(QUEUE_ON, status='needs_attention', failed_count=1)}, 1),
    ('queue pending', {'mutation_queue': dict(QUEUE_ON, status='pending', pending_count=2)}, 1),
    ('queue off with conflict', {'mutation_queue': dict(QUEUE_ON, enabled=False, status='needs_attention', conflict_count=1)}, 1),
    ('queue settings invalid and conflict', {'mutation_queue': dict(QUEUE_ON, valid=False, enabled=False,
                                                                    status='needs_attention', conflict_count=1)}, 2),
    ('jev cannot run in context mode', {'jev': {'mode': 'on', 'provider': 'typesafe', 'automatic_model_calls': True,
                                                'context_mode': 'session', 'last_24h': {'calls': 0},
                                                'context_mode_notice': "Automatic context requires context_mode 'turn'"}}, 1),
    ('scheduled check found something', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3,
                                                             'issues': {'sync_conflict': 1}}}, 1),
    ('scheduled check failed', {'scheduled_check': {'status': 'error', 'age_hours': 3, 'error': 'RuntimeError'}}, 1),
    ('scheduled check with no named kind', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3}}, 1),
    # A kind the live report already counts is not counted twice; a CLI sync finding, which this
    # report does not repeat, and a failed run are.
    ('scheduled check and the same live fault', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3,
                                                                     'issues': {'hook': 1}},
                                                 'hook-error.json': {'at': 1.0, 'error': 'OSError'}}, 1),
    ('scheduled sync finding and another live fault', {'scheduled_check': {'status': 'needs_attention', 'age_hours': 3,
                                                                           'issues': {'sync_conflict': 1}},
                                                       'skill_conflicts': ['beyin']}, 2),
    ('scheduled check failed and a live fault', {'scheduled_check': {'status': 'error', 'age_hours': 3, 'error': 'RuntimeError'},
                                                 'skill_conflicts': ['beyin']}, 2),
    ('devices invalid', {'devices': {'valid': False}}, 1),
    ('devices pending stash', {'devices': {'enabled': True, 'valid': True, 'level': 'computers', 'stash_count': 2}}, 1),
    ('devices gitattributes archive union', {
        'devices': {
            'enabled': True, 'valid': True, 'level': 'computers',
            'gitattributes': {'exists': True, 'receipts_no_text': True, 'archive_no_text': True,
                              'archive_union_conflict': True, 'missing_union_rules': []},
        },
    }, 1),
    ('devices gitattributes missing rules', {
        'devices': {
            'enabled': True, 'valid': True, 'level': 'computers',
            'gitattributes': {'exists': False, 'receipts_no_text': False, 'archive_no_text': False,
                              'archive_union_conflict': False, 'missing_union_rules': ['**/Last-Session.md merge=union']},
        },
    }, 1),
    ('devices unavailable', {'devices': {'status': 'unavailable', 'error': 'OSError'}}, 0),
    ('index scope unavailable', {'index_exclusions': {'status': 'unavailable', 'error': 'OSError'}}, 1),
    ('index json invalid', {'index_exclusions': {'status': 'ok', 'excluded_dirs': [], 'error': 'not valid JSON'}}, 1),
    ('state split', {'state_location': {'warnings': ['state_split: two'], 'sibling_state_roots': ['/a', '/b']}}, 1),
    ('unknown state warning', {'state_location': {'warnings': ['future_code: later']}}, 0),
    ('receipt line endings', {'receipt_line_endings': {'status': 'warning'}}, 1),
    ('tracked machine files', {'tracked_machine_files': {'status': 'warning', 'tracked': ['.beyin-runtime.json']}}, 1),
    ('git check unavailable', {'tracked_machine_files': {'status': 'unavailable', 'reason': 'git_timeout'}}, 1),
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
    # Information only: never counted.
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

# Lines a report may carry under "nothing to do": '(bilgi)' advice, feature states, client states
# and the optional release notice. Anything else is a problem line and must be counted.
# Lines a report may carry under "nothing to do": '(bilgi)' advice, feature states, client states
# and the optional release notice. Anything else is a problem line and must be counted.
INFORMATION_LINE = re.compile('|'.join((
    r'.*\(bilgi\)',
    r'Beyin \S', r'Henüz gerçek bir istemci oturumu gözlenmedi', r'Oturum olayları normal şekilde gözleniyor',
    r'Sağlık kontrolü tamamlandı', r'Bekleyen iş: 0$', r'İlk adım: bu klasörü ',
    r'Henüz oturum gözlenmeyen istemciler: ', r'[a-z]+: olay görüldü$',
    r'Akıllı bağlam desteği \(Jev\): ', r'Bağlam doluluk hatırlatması: (etkin|kapalı)',
    r'Son bilgi damıtması: (bugün|\d+ gün önce|henüz kavram notu)', r'Oturum kaydı kapsamı: ', r'Hermes: \d+ oturumda',
    r'Not kullanım takibi: ', r'Paralel oturum bildirimi: açık ', r'Oturum içi tekrar önleme: açık ',
    r'Çevrimdışı işlem kuyruğu: (açık|kapalı) \(0 bekleyen, 0 çakışma, 0 başarısız\)$', r'Çoklu cihaz: ',
    r'Sır süzgeci ', r'Hariç tutulan bileşenler: ', r'Sıcak klasörler ', r'Soğuk klasörler ',
    r'Beyin güncel: ', r'Yeni sürüm: ', r'Sürüm notları: ', r'Güncellemek için: ', r'Son kontrol: ',
    r'Sürüm (bildirimleri kapalı|kontrolü henüz yapılmadı|kontrolü yapılamadı)', r'Kurulu sürüm resmi',
)))


def show(report):
    return entry.human_result(report, 'doctor', '3.12.0')


def summary(count):
    return f'Bakmanız gereken {count} şey var.' if count else NOTHING_TO_DO


class ReportLinesTest(unittest.TestCase):
    def test_healthy_report_starts_with_all_good_summary_and_turkish_diacritics(self):
        text = show(healthy_report())
        self.assertEqual(text.splitlines()[0], NOTHING_TO_DO)
        self.assertEqual(entry.doctor_attention_count(healthy_report()), 0)
        for ch in ('ş', 'ğ', 'ı', 'ö', 'ü', 'ç'):
            self.assertIn(ch, text)
        for forbidden in FORBIDDEN_JARGON:
            self.assertNotIn(forbidden, text)

    def test_every_counted_item_prints_its_own_line_and_nothing_to_do_hides_none(self):
        baseline = show(healthy_report()).splitlines()
        rows = (('healthy', {}, 0), *ATTENTION_GRID,
                ('ahead', {'updates': {'status': 'ahead'}}, 0),
                ('observed', {'lifecycle': {'claude': {'status': 'observed_metadata', 'events': ['Stop']}}}, 0))
        for label, overrides, expected in rows:
            with self.subTest(label):
                report = dict(healthy_report(), **overrides)
                self.assertEqual(entry.doctor_attention_count(report), expected)
                text = show(report)
                first, *lines = text.splitlines()
                if label != 'observed':
                    self.assertEqual(first, summary(expected))
                if expected:
                    new = [line for line in lines
                           if line not in baseline and not line.startswith('Ajanınıza "beyin doktor"')]
                    self.assertTrue(new, 'counted but printed nothing')
                else:
                    # A sub-report whose own verdict is needs_attention is always counted.
                    self.assertNotIn('needs_attention', [value.get('status') for value in report.values()
                                                         if isinstance(value, dict)])
                    for line in lines:
                        self.assertTrue(INFORMATION_LINE.match(line), 'problem line under "nothing to do": ' + line)
                # Every letter doctor prints is one the fallback folds: no '?' on an ASCII or cp1252 console.
                folded = entry.turkish_to_ascii(text)
                self.assertTrue(folded.isascii(), sorted({ch for ch in folded if not ch.isascii()}))

    def test_a_line_names_the_fault_and_the_step_in_plain_turkish(self):
        over_limit = {'status': 'over_limit', 'over_limit': ['Threads.md'],
                      'files': {'Threads.md': {'chars': 12000, 'limit': 8000}}}
        git = {'not_git_repository': ('skipped', 'Git deposu değil', 0),
               'not_worktree': ('skipped', 'Git çalışma alanı değil', 0),
               'git_unavailable': ('skipped', 'Git bulunamadı', 0),
               'git_timeout': ('unavailable', 'yanıt vermediği', 1),
               'sparse_checkout_or_index': ('unavailable', 'Kısmi Git çalışma alanı', 1),
               'git_error': ('unavailable', 'Git bilgisi okunamadığı', 1)}
        # (label, report overrides, summary count, shown, not shown)
        rows = [(reason, {'tracked_machine_files': {'status': status, 'reason': reason}}, count, [phrase],
                 ['skipped (', reason]) for reason, (status, phrase, count) in git.items()]
        rows += [
            ('over limit', {'companion_hygiene': over_limit}, 1,
             ['Hafıza hijyeni: Threads.md 12000 karakter (sınır 8000).', 'arşive taşınır'], []),
            ('degraded sync', {'status': 'needs_attention', 'hook-health.json': {'sync': {'status': 'degraded'}}}, 1,
             ['beyin.py sync'], []),
            ('hook error', {'status': 'needs_attention', 'hook-error.json': {'error': 'INTERNAL_SECRET_TRACEBACK'}}, 1,
             [], ['INTERNAL_SECRET_TRACEBACK']),
            ('clipped rules', {'companion_rules_opening': {'status': 'clipped', 'chars': 9000, 'budget': 5000,
                                                           'share': 2400}}, 1, ['Kurallar.md açılışta kırpılıyor'], []),
            ('four faults', {'status': 'needs_attention', 'hook-error.json': {'error': 'TimeoutError'},
                             'hook-health.json': {'sync': {'status': 'degraded'}},
                             'companion_hygiene': {
                                 'status': 'over_limit', 'over_limit': ['Threads.md', 'Last-Session.md'],
                                 'files': {'Threads.md': {'chars': 12000, 'limit': 8000},
                                           'Last-Session.md': {'chars': 6000, 'limit': 3000}}}}, 4, [], []),
            ('note usage', {'note_usage': {'tracked': 12, 'dead_weight_count': 3,
                                           'feedback_totals': {'ok': 5, 'wrong': 1, 'stale': 2}}}, 0,
             ['Not kullanım takibi: 12 kayıt, 3 hiç kullanılmayan not', 'faydalı: 5, yanlış: 1, eskimiş: 2'],
             ['dead-weight', 'olu agirlik']),
            ('jev off', {}, 0, ['Akıllı bağlam desteği (Jev): kapalı'], ['Jev: kapalı']),
            ('jev on', {'jev': {'mode': 'on', 'provider': 'typesafe', 'automatic_model_calls': True,
                                'last_24h': {'calls': 4}}}, 0,
             ['Akıllı bağlam desteği (Jev): açık', 'otomatik bağlam: açık', '4 çağrı'], []),
            ('receipts', {'receipt_coverage': {'total': 4, 'covered': 3, 'ratio': 0.75, 'missing_no_observed_edit': 1,
                                               'last_7d': {'total': 4, 'ratio': 0.75}, 'hermes_without_terminal': 2},
                          'knowledge_freshness': {'last_distilled_at': '2026-10-01T00:00:00Z', 'days_ago': 3,
                                                  'receipts_since': 7, 'total_receipts': 10}}, 0,
             ['Oturum kaydı kapsamı: %75 (3/4 oturum, son 7 gün: %75); 1 eksik oturumda düzenleme gözlenmedi',
              'Hermes: 2 oturumda son tur için kapanış sinyali gözlenmedi (oturum kaydı kapsamı dışında).',
              'Son bilgi damıtması: 3 gün önce (o tarihten beri 7 oturum kaydı)'], ['makbuz', 'Makbuz'])]
        for label, overrides, count, shown, hidden in rows:
            with self.subTest(label):
                text = show(dict(healthy_report(), **overrides))
                self.assertEqual(text.splitlines()[0], summary(count))
                for part in shown:
                    self.assertIn(part, text)
                for part in hidden:
                    self.assertNotIn(part, text)
        # Safety net: a bare needs_attention still counts as one.
        self.assertEqual(show({'status': 'needs_attention'}).splitlines()[0], summary(1))

    def test_skill_conflict_line_gives_the_possible_reasons_and_all_three_folders(self):
        # One copy with node_modules/.bin links, or a copy deleted on one side: there are no "two versions".
        text = show(dict(healthy_report(), skill_conflicts=['fatura', 'pdf-araci']))
        line = next(line for line in text.splitlines() if 'fatura' in line)
        for part in ('eşitlenmedi: fatura, pdf-araci.', 'biri silinmiş', 'sembolik bağlantı', '.agents/skills',
                     '.claude/skills', '.kiro/skills', 'beyin.py skill-sync'):
            self.assertIn(part, line)
        self.assertNotIn('İki sürüm', text)

    def test_an_over_limit_file_with_open_conflict_markers_is_one_item(self):
        # companion-compact refuses such a file, so its advice would not work before the merge is resolved.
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
        text = show(report)
        self.assertEqual([line.split(' ')[2] for line in text.splitlines() if line.startswith('Hafıza hijyeni: ')],
                         ['Journal.md'])
        self.assertEqual(text.splitlines()[0], summary(2))
        report['sync_warnings']['warnings'][0]['source'] = [root + '/Threads.md']  # a damaged record
        self.assertIn('Hafıza hijyeni: ', show(report))

    def test_docs_quote_the_lines_doctor_prints(self):
        # UPDATE.md step 7 has users scan for a prefix before they delete a state directory.
        laya = {'mode': 'shadow', 'provider': 'laya', 'automatic_model_calls': False, 'last_24h': {'calls': 0}}
        vendored = {'status': 'none', 'excluded_dirs': [], 'vendored_hint': {
            'notes': 3, 'dirs': [{'dir': 'vendor/lib', 'notes': 3}], 'names': ['vendor'], 'truncated': False}}
        freshness = 'Son bilgi damıtması: '
        # (guide, what it quotes, what doctor prints: the quote itself when None, the report that prints it)
        rows = (
            ('UPDATE.md', '`State konumu (bilgi):`', 'State konumu (bilgi): ',
             {'state_location': {'warnings': ['state_split: two'], 'sibling_state_roots': ['/a', '/b']}}),
            ('PREFERENCES.md', f'`{freshness}3 gün önce (o tarihten beri 12 oturum kaydı)`',
             freshness + '3 gün önce (o tarihten beri 12 oturum kaydı)',
             {'knowledge_freshness': {'last_distilled_at': '2026-11-01T00:00:00Z', 'days_ago': 3, 'receipts_since': 12}}),
            ('PREFERENCES.md',
             f'`{freshness}henüz kavram notu damıtılmadı (toplam N oturum kaydı; çalıştıkça oluşur)`',
             freshness + 'henüz kavram notu damıtılmadı (toplam 0 oturum kaydı; çalıştıkça oluşur)', {}),
            ('PREFERENCES.md', f'`{freshness}ölçülemedi (<hata>); daha sonra tekrar deneyin.`',
             freshness + 'ölçülemedi (OperationalError); daha sonra tekrar deneyin.',
             {'knowledge_freshness': {'status': 'unavailable', 'error': 'OperationalError'}}),
            ('PREFERENCES.md', '`Talimat çelişkisi: ...`', 'Talimat çelişkisi: ',
             {'instruction_conflicts': [{'file': 'AGENTS.md', 'snippet': 'derleyici yönetir'}]}),
            ('PREFERENCES.md', '`İndeks kapsamı (bilgi): ...`', 'İndeks kapsamı (bilgi): ',
             {'index_exclusions': vendored}),
            ('PREFERENCES.md', '`İndeks dışı klasör adları`', 'İndeks dışı klasör adları',
             {'index_exclusions': {'status': 'ok', 'excluded_dirs': ['3rdparty']}}),
            ('PREFERENCES.md', '`index.json geçersiz (...)`', 'index.json geçersiz (',
             {'index_exclusions': {'status': 'ok', 'excluded_dirs': [], 'error': 'not valid JSON'}}),
            ('PREFERENCES.md', '`İndeks kapsamı denetlenemedi (...)`', 'İndeks kapsamı denetlenemedi (',
             {'index_exclusions': {'status': 'unavailable', 'error': 'OSError'}}),
            ('JEV.md', '`doctor --human` çıktısında `gölge (yalnız)`', 'Akıllı bağlam desteği (Jev): gölge (yalnız)',
             {'jev': laya}),
            # The prefix as a console that cannot print Turkish letters shows it.
            ('PREFERENCES.md', '`Son bilgi damitmasi: ...`', freshness, {}),
        )
        for doc, quoted, printed, overrides in rows:
            with self.subTest(doc=doc, quoted=quoted):
                self.assertIn(quoted, (ROOT / 'docs/v3' / doc).read_text(encoding='utf-8'))
                self.assertIn(printed, show(dict(healthy_report(), **overrides)))
        self.assertEqual(entry.turkish_to_ascii('State konumu (bilgi): '), 'State konumu (bilgi): ')
        self.assertIn('gölge (yalnız)', entry.human_result(dict(laya, features={}), 'jev'))
        self.assertIn('`jev status` ve `doctor --human` çıktısında `gölge (yalnız)`',
                      (ROOT / 'docs/v3/JEV.md').read_text(encoding='utf-8'))

    def test_queue_line_names_the_step_for_each_waiting_record(self):
        lines = {label: show(dict(healthy_report(), **overrides))
                 for label, overrides, _ in ATTENTION_GRID if label.startswith('queue')}
        self.assertIn('Çevrimdışı işlem kuyruğu: açık (0 bekleyen, 1 çakışma, 0 başarısız); incelemek için: '
                      'python3 beyin.py mutation-queue --list --status conflict; inceledikten sonra kayıt kimliğiyle '
                      '--retry ya da --dismiss', lines['queue conflict'].replace('py -3', 'python3'))
        self.assertIn('--list --status failed;', lines['queue failed'])
        self.assertIn('(2 bekleyen, 0 çakışma, 0 başarısız); kasaya uygulamak için: ', lines['queue pending'])
        self.assertIn('beyin.py mutation-queue --replay', lines['queue pending'])
        both = dict(healthy_report(), mutation_queue=dict(QUEUE_ON, status='needs_attention', pending_count=1,
                                                          conflict_count=1, failed_count=1))
        text = show(both)
        self.assertEqual(entry.doctor_attention_count(both), 1)  # one queue, one line
        self.assertIn('--replay; incelemek için: ', text)
        self.assertIn('beyin.py mutation-queue --list; inceledikten', text)  # both kinds: no --status filter
        self.assertNotIn('incelemek', lines['queue file unreadable'])

    def test_scheduled_findings_are_named_and_not_counted_twice(self):
        # (issues of the scheduled check, count, what its line says, the live finding of the same kind)
        for issues, words, live in (
                ({'managed_files': 1}, ('yönetilen dosya farkı (1)', 'beyin.py doctor; düzelttikten sonra'),
                 {'katman': {'degisen_yonetilen': [{'path': 'example.py', 'reason': 'deleted'}]}}),
                ({'managed_files': 1, 'sync_conflict': 1}, ('beyin.py sync; düzelttikten sonra',), None),
                ({'damaged_files': 1}, ('bozuk dosya (1)', 'beyin.py doctor; düzelttikten sonra'),
                 {'damaged_files': [{'file': 'memory.sqlite3', 'location': 'state'}]})):
            with self.subTest(issues=issues):
                scheduled = {'status': 'needs_attention', 'age_hours': 1, 'issues': issues}
                report = dict(healthy_report(), scheduled_check=scheduled, skill_conflicts=['example'])
                self.assertEqual(entry.doctor_attention_count(report), 2)
                for part in words:
                    self.assertIn(part, show(report))
                if live:
                    self.assertEqual(entry.doctor_attention_count(dict(report, **live)), 2)

    def test_scheduled_record_read_by_the_real_reader_is_counted_and_named(self):
        scripts = ROOT / 'template/.claude/scripts'
        spec = importlib.util.spec_from_file_location('v3_doctor_human_scheduled', scripts / 'beyin_v3_scheduled.py')
        scheduled = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scheduled)
        finished = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 7200))
        with ScratchDirectory(prefix='v3-doctor-human-scheduled-') as tmp:
            record = Path(tmp) / scheduled.RECORD_FILE
            for status, issues, expected in (('needs_attention', {'sync_conflict': 1, 'sync_degraded': 2}, 1),
                                             ('error', {}, 1), ('ok', {}, 0)):
                with self.subTest(status):
                    record.write_text(json.dumps({'schema': 1, 'status': status, 'started_at': finished,
                                                  'finished_at': finished, 'issues': issues}),
                                      encoding='utf-8', newline='\n')
                    report = dict(healthy_report(), scheduled_check=scheduled.doctor(tmp))
                    self.assertEqual(report['scheduled_check']['status'], status)
                    self.assertEqual(entry.doctor_attention_count(report), expected)
                    line = next(line for line in show(report).splitlines() if line.startswith('Zamanlanmış denetim'))
                    if status == 'needs_attention':
                        self.assertIn('2 saat önce, dikkat gerekiyor (eşitleme çakışması (1), eşitleme uyarısı (2)).', line)
                    if expected:
                        self.assertIn('. Ayrıntı için: ', line)
                        self.assertIn(' beyin.py sync; düzelttikten sonra kaydı yenilemek için: ', line)
                        self.assertTrue(line.endswith(' beyin.py scheduled-check'), line)
                        self.assertNotIn('(bilgi)', line)
                    else:
                        self.assertEqual(line, 'Zamanlanmış denetim (bilgi): son kontrol 2 saat önce, sağlıklı.')

    def test_notes_the_hook_sync_could_not_read_are_named_and_information_is_not(self):
        warnings = [
            {'source': 'notes/copy 2.md', 'reason': 'possible file sync copy; compare it with the original'},
            {'source': 'receipts/abc.md', 'reason': 'missing source', 'kind': 'missing_receipt_source'},
            {'source': 'knowledge/v3/outcomes.md', 'reason': 'manual receipt view edit preserved', 'kind': 'receipt_view'},
            {'source': 'notes/unclosed.md', 'reason': 'unterminated frontmatter'}]
        human = show({'status': 'needs_attention',
                      'hook-health.json': {'sync': {'status': 'degraded', 'warnings': warnings}}})
        self.assertIn('Okunamayan veya indekslenmeyen notlar (1):', human)
        self.assertIn('notes/unclosed.md', human)
        self.assertNotIn('notes/copy 2.md', human)
        self.assertNotIn('knowledge/v3/outcomes.md', human)

    def test_unreadable_note_reason_maps_common_reasons_and_sanitizes_fallback(self):
        for reason, word in (
                ('unterminated frontmatter', "'---'"),
                ('source is not valid UTF-8: invalid UTF-8 sequence', 'UTF-8'),
                ('unsupported YAML metadata; use JSON frontmatter', 'YAML'),
                ('Expecting property name enclosed in double quotes: line 2', 'JSON'),
                ('unresolved git conflict markers; resolve the merge before sync', 'git çakışma'),
                ('interrupted receipt of an earlier version cannot be read back (unresolved git conflict markers; '
                 'resolve the merge before sync); its journal is kept as *.diverged in the state folder', '.diverged'),
                ('invalid visibility', 'visibility'),
                ('symlink source rejected', 'symlink'),
                ('[Errno 13] Permission denied', 'izin hatası')):
            with self.subTest(reason):
                self.assertIn(word, entry.unreadable_note_reason(reason))
        fallback = entry.unreadable_note_reason('custom\nline\u202e\x1b[31merror')
        for character in '\n\u202e\x1b':
            self.assertNotIn(character, fallback)

    @unittest.skipUnless(hasattr(time, 'tzset'), 'TZ selects the process zone on POSIX only')
    def test_the_last_update_check_is_shown_in_local_time(self):
        code = ("import runpy, sys; entry = runpy.run_path(sys.argv[1]); "
                "print(entry['update_lines']({'status': 'disabled', 'checked_at': 1798754400})[-1])")
        shown = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'scripts/beyin_entry.py')], text=True,
                               capture_output=True, encoding='utf-8', env=inherited_env(TZ='Etc/GMT-3'), timeout=60)
        self.assertEqual(shown.stdout.strip(), 'Son kontrol: 2027-01-01 01:00', shown.stderr)  # 22:00 UTC


class ConsoleEncodingTest(unittest.TestCase):
    def test_ascii_fallback_composes_decomposed_letters_and_keeps_utf8_bytes(self):
        decomposed = unicodedata.normalize('NFD', 'Arşiv İstanbul Kâğıt ığüşöç')
        composed = unicodedata.normalize('NFC', decomposed)
        self.assertNotEqual(decomposed, composed)
        # 'İ'.lower() leaves i + U+0307, which NFC cannot compose; precomposed é still reaches cp1252.
        lowered = 'İstanbul Café'.lower()
        self.assertEqual(lowered[1], '\u0307')
        for text, encoding, expected in ((decomposed, 'ascii', 'Arsiv Istanbul Kagit igusoc'),
                                         (decomposed, 'cp1252', 'Arsiv Istanbul Kagit igusoc'),
                                         (decomposed, 'cp437', 'Arsiv Istanbul Kagit igusoc'),
                                         (decomposed, 'cp1254', composed),
                                         (lowered, 'ascii', 'istanbul caf?'),
                                         (lowered, 'cp1252', 'istanbul café'),
                                         (lowered, 'cp437', 'istanbul café'),
                                         # A stream that takes the text as it is gets it unchanged.
                                         (decomposed, 'utf-8', decomposed)):
            with self.subTest(encoding=encoding, text=ascii(text)):
                stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='strict')
                self.assertEqual(entry.safe_stream_text(text, stream), expected)

    def test_stream_encoding_fallback_handles_utf8_cp1254_cp1252_ascii_and_unknown(self):
        sample = show(dict(
            healthy_report(),
            companion_hygiene={'status': 'over_limit', 'over_limit': ['Threads.md'],
                               'files': {'Threads.md': {'chars': 9500, 'limit': 8000}}},
            index_exclusions={'status': 'none', 'excluded_dirs': [], 'archive_hint': {
                'notes': 2, 'dirs': [{'dir': '📦 900-Archive', 'notes': 2}], 'names': ['📦 900-Archive'],
                'truncated': False}}))
        turkish = ('Bakmanız gereken 1 şey var.', 'Hafıza hijyeni: Threads.md 9500 karakter (sınır 8000).')
        plain = ('Bakmaniz gereken 1 sey var.', 'Hafiza hijyeni: Threads.md 9500 karakter (sinir 8000).',
                 'arsive tasinir')
        for encoding, shown in (('utf-8', (*turkish, '📦 900-Archive')), ('cp1254', turkish),
                                ('ascii', plain), ('cp1252', plain)):
            with self.subTest(encoding=encoding):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, errors='strict')
                entry.print_human(sample, stream)
                stream.flush()
                for part in shown:
                    self.assertIn(part, raw.getvalue().decode(encoding))

        class UnknownEncodingStream(io.StringIO):
            encoding = 'nonexistent-codec-965'

        unknown, memory = UnknownEncodingStream(), io.StringIO()
        entry.print_human(sample, unknown)
        self.assertIn(plain[0], unknown.getvalue())
        self.assertTrue(unknown.getvalue().isascii())
        entry.print_human(sample, memory)  # encoding=None keeps the Turkish letters
        self.assertIn(turkish[0], memory.getvalue())


def lifecycle(*observed):
    return {name: {'status': 'observed_metadata', 'events': ['SessionStart']} if name in observed
            else {'status': 'never_seen', 'events': []} for name in ALL_CLIENTS}


def unused_line(*names):
    return f'{UNUSED}{", ".join(names)} ({len(names)})'


class UnusedClientsTest(unittest.TestCase):
    """Clients nobody has opened share one line; one with a fault of its own keeps its line."""

    def test_never_seen_clients_share_one_line_unless_something_is_wrong_with_them(self):
        only_claude, claude = lifecycle('claude'), 'claude: olay görüldü'
        # (label, report, lines it must print)
        rows = (
            ('one client', {'status': 'observed_metadata', 'lifecycle': only_claude,
                            'hook_paths': {'status': 'ok', 'checked': 16}},
             [claude, unused_line('codex', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')]),
            ('two clients', {'status': 'observed_metadata', 'lifecycle': lifecycle('codex', 'claude')},
             ['codex: olay görüldü', claude, unused_line('antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')]),
            ('no client', {'status': 'never_seen', 'lifecycle': lifecycle()}, [NEVER_SEEN, unused_line(*ALL_CLIENTS)]),
            ('all clients', {'status': 'observed_metadata', 'lifecycle': lifecycle(*ALL_CLIENTS)},
             [name + ': olay görüldü' for name in ALL_CLIENTS]),
            ('no lifecycle', {'status': 'never_seen'}, [NEVER_SEEN]),
            ('empty lifecycle', {'status': 'never_seen', 'lifecycle': {}}, [NEVER_SEEN]),
            ('null lifecycle', {'status': 'never_seen', 'lifecycle': None}, [NEVER_SEEN]),
            ('list lifecycle', {'status': 'never_seen', 'lifecycle': ['not-a-dict']}, [NEVER_SEEN]),
            ('null client', {'status': 'never_seen', 'lifecycle': {
                'codex': None, 'claude': {'status': 'observed_metadata', 'events': ['Stop']}}},
             [claude, unused_line('codex')]),
            ('stale hook paths', {'status': 'needs_attention', 'lifecycle': only_claude, 'hook_paths': {
                'status': 'stale', 'checked': 12, 'stale': [
                    {'file': '.codex/hooks.json', 'reason': 'unreadable'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'agentSpawn', 'reason': 'other_vault', 'path': '/old'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'stop', 'reason': 'other_vault', 'path': '/old'}]}},
             ['codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', claude,
              'kiro: henüz oturum gözlenmedi (kanca yolu eski)',
              unused_line('antigravity', 'hermes', 'opencode', 'omp', 'pi')]),
            ('bridge, omp and hermes warnings', {
                'status': 'needs_attention', 'lifecycle': only_claude,
                'global_bridge_paths': {'status': 'stale', 'stale': [
                    {'harness': 'opencode', 'file': '/home/u/.config/opencode/plugin.js'}]},
                'omp_global_hook': {'path': '/home/u/.omp/agent/hooks/pre/beyin-v3.ts', 'stale': True},
                'receipt_coverage': {'total': 0, 'covered': 0, 'ratio': None, 'hermes_without_terminal': 2}},
             [claude, 'hermes: henüz oturum gözlenmedi (kapanış sinyali eksik)',
              'opencode: henüz oturum gözlenmedi (genel köprü yolu eski)',
              'omp: henüz oturum gözlenmedi (genel kanca kopyası eski)',
              unused_line('codex', 'antigravity', 'kiro', 'pi')]),
            ('omp error and a warning for the observed client', {
                'status': 'needs_attention', 'lifecycle': only_claude,
                'hook_paths': {'status': 'stale', 'checked': 4, 'stale': [
                    {'file': '.claude/settings.local.json', 'event': 'SessionStart', 'reason': 'other_vault',
                     'path': '/old'}]},
                'omp_global_hook': {'status': 'unavailable', 'error': 'PermissionError'}},
             [claude + ' (kanca yolu eski)',
              'omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: PermissionError)',
              unused_line('codex', 'antigravity', 'hermes', 'opencode', 'kiro', 'pi')]),
            ('healthy siblings and a hook error of no client', {
                'status': 'needs_attention', 'lifecycle': only_claude, 'hook_paths': {'status': 'ok', 'checked': 16},
                'global_bridge_paths': {'status': 'ok', 'checked': 2},
                'omp_global_hook': {'path': '/home/u/.omp/agent/hooks/pre/beyin-v3.ts', 'stale': False},
                'hook-error.json': {'at': 1.0, 'error': 'OSError'},
                'receipt_coverage': {'total': 1, 'covered': 1, 'ratio': 1.0, 'hermes_without_terminal': False}},
             [claude, unused_line('codex', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')]),
            ('control and bidi characters', {
                'status': 'needs_attention', 'lifecycle': {
                    'codex\nfake': {'status': 'observed_metadata', 'events': ['Stop']},
                    'omp': {'status': 'never_seen', 'events': []},
                    'pi\tclient': {'status': 'never_seen', 'events': []}},
                'omp_global_hook': {'status': 'unavailable', 'error': 'bad\x1b\u202ehook\nline'}},
             ['codex / fake: olay görüldü',
              'omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: bad??hook / line)',
              unused_line('pi client')]),
        )
        for label, report, expected in rows:
            with self.subTest(label):
                text = entry.human_result(dict(report, pending_events=0), 'doctor', '3.18.0')
                lines = text.splitlines()
                for line in expected:
                    self.assertIn(line, lines)
                # Nothing else about a client nobody has opened.
                self.assertEqual(text.count('henüz oturum gözlenmedi'),
                                 sum(': henüz oturum' in line for line in expected))
                self.assertEqual(text.count(UNUSED), sum(line.startswith(UNUSED) for line in expected))
                for character in '\x1b\u202e':
                    self.assertNotIn(character, text)


if __name__ == '__main__':
    unittest.main()
