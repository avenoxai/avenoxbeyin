"""Consolidated doctor contracts: one-read index, hermes BOM, skill copies, hook registration, unused clients, private names, git hardening."""
import base64
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import io
import unittest
from v3_package_helpers import patient_hook, run_python, snapshot
from unittest import mock
from v3_entry_test import InstalledCase, load_entry
from v3_in_process import fresh_runtime, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'

class DoctorOneReadTest(unittest.TestCase):
    def test_the_reports_share_one_read_of_the_index(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault, reads = root / 'vault', Counter()
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/ret.md').write_text('---\nvalidity: rejected\nsupersedes: [yok]\n---\nReddedildi.\n', encoding='utf-8')
        def count(frame, event, _):
            if event == 'call' and frame.f_code.co_qualname == 'MemoryStore._records':
                reads[id(frame.f_locals['self'])] += 1
        with fresh_runtime(ROOT, isolated_env(root / 'home'), ROOT / 'scripts'):
            main = runpy.run_path(str(CLI))['main']
            for command in ('sync', 'doctor'):
                sys.setprofile(count if command == 'doctor' else None)
                try:
                    result, code = main(['--vault', str(vault), '--state', str(root / 'state'), command], return_result=True)
                finally:
                    sys.setprofile(None)
                self.assertEqual(code, 0, result)
        self.assertEqual(max(reads.values()), 1)
        self.assertEqual((result['validity']['ignored_rejection_count'], result['supersedes']['dead_count']), (1, 1))

class DoctorHermesBomTest(unittest.TestCase):
    def test_doctor_reads_bom_prefixed_hermes_local_context(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='beyin-doctor-hermes-bom-'))).resolve()
        home, vault, state = root / 'home', root / 'kasa-demo', root / 'state'
        vault.mkdir(exist_ok=True)
        env = inherited_env(**isolated_env(home), BEYIN_UPDATES_OFF='1')
        inst = install_here(vault, state, env, cwd=root, text=True, repeated=False)
        self.assertEqual(inst.returncode, 0, inst.stderr)
        module_digest = hashlib.sha256((vault / '.claude/scripts/beyin_v3_hermes.py').read_bytes()).hexdigest()
        (state / 'hermes-local-context.json').write_bytes(
            b'\xef\xbb\xbf' + json.dumps({'enabled': True, 'module_sha256': module_digest}).encode())
        doctor = run_here(CLI, ['--vault', vault, '--state', state, 'doctor'], root, env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr.decode('utf-8', 'replace'))
        report = json.loads(doctor.stdout)
        self.assertEqual(report.get('hermes_local_context'), {'enabled': True})
        self.assertIs(report.get('hermes_module_current'), True)

class SkillCopiesBehindTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.shared = self.write('.agents', 'ilk')
    def write(self, side, text, name='ornek'):
        path = self.vault / side / 'skills' / name / 'SKILL.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\nname: ' + name + '\ndescription: Deneme.\n---\n' + text + '\n', encoding='utf-8', newline='\n')
        return path
    def mirror(self):
        sys.path.insert(0, str(SCRIPTS)); self.addCleanup(sys.path.pop, 0)
        import beyin_v3_skills
        self.assertEqual(beyin_v3_skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
    def test_edit_is_named_until_the_copies_catch_up(self):
        self.mirror()
        before = self.doctor()
        self.assertEqual(before['skill_copies_behind'], [])
        self.write('.agents', 'ikinci')
        self.beyin('sync')
        copy = self.vault / '.claude/skills/ornek/SKILL.md'
        self.assertIn('ilk', copy.read_text(encoding='utf-8'))
        result = self.doctor()
        self.assertEqual(result['skill_copies_behind'], ['ornek'])
        self.assertEqual((result['status'], result['skill_conflicts']), (before['status'], []))
        human = self.beyin('doctor', '--human')
        for s in ('Kopyası geride kalan beceriler (bilgi): ornek.', 'beyin.py skill-sync'): self.assertIn(s, human)
        self.assertIn('ilk', copy.read_text(encoding='utf-8'))
        self.beyin('skill-sync')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
        self.assertNotIn('Kopyası geride', self.beyin('doctor', '--human'))
    def test_new_skill_without_copies_is_named(self):
        self.mirror()
        self.write('.agents', 'yeni', name='baska')
        self.assertEqual(self.doctor()['skill_copies_behind'], ['baska'])
    def test_two_sided_edit_is_left_to_conflict_reporting(self):
        self.mirror()
        self.write('.agents', 'bir'); self.write('.claude', 'iki')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
    def test_switched_off_mirroring_is_not_reported(self):
        self.mirror()
        self.write('.agents', 'ikinci')
        (self.vault / '.beyin-parts.json').write_text(json.dumps({'version': 1, 'parts': {'jobs/skill-mirror': 'off'}}), encoding='utf-8')
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
CLAUDE, CODEX, AGENTS = '.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json'
MISSING_KEY = 'hook_registrations_missing'

def _edited_cmd(text, change):
    def encoded(match):
        script = change(base64.b64decode(match[2]).decode('utf-16le'))
        return match[1] + base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return re.sub(r'(-EncodedCommand )([A-Za-z0-9+/=]+)', encoded, change(text))

def _as_bridge(command): return command.replace('beyin_v3_hook.py', 'beyin_v3_bridge.py')

def _with_project_root(command):
    if "'--vault'" in command: return command.replace("'--vault'", "'--project-root' '/x/beyin_v3_ornek' '--vault'")
    return command.replace('--vault', '--project-root /x/beyin_v3_ornek --vault')

class DoctorHookRegistrationTest(InstalledCase):
    def missing(self): return [(row['client'], row['reason']) for row in self.doctor().get(MISSING_KEY, [])]
    def assert_moved_away_is_healthy(self, name):
        kept = (self.vault / name).rename(self.vault / (name + '.tasindi'))
        self.assertEqual([row['path'] for row in self.doctor()['katman']['degisen_yonetilen']], [])
        kept.rename(self.vault / name)
    def test_a_deleted_registration_is_reported_and_the_advice_restores_it(self):
        for name in (CLAUDE, CODEX, AGENTS): (self.vault / name).write_text('{}', encoding='utf-8')
        self.assertNotIn(MISSING_KEY, self.doctor())
        self.observe('claude', 'codex', 'antigravity')
        (self.vault / CLAUDE).unlink()
        report = self.doctor()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual([(row['client'], row['file'], row['part'], row['reason']) for row in report[MISSING_KEY]],
                         [('claude', CLAUDE, 'hooks/claude', 'deleted'), ('codex', CODEX, 'hooks/codex', 'removed'),
                          ('antigravity', AGENTS, 'harnesses/antigravity', 'removed')])
        self.assertEqual(report['katman']['degisen_yonetilen'], [])
        human = self.beyin('doctor', '--human')
        for name in (CLAUDE, CODEX):
            lines = [line for line in human.splitlines() if name in line and 'kaydı silinmiş' in line]
            self.assertEqual(len(lines), 1, human)
            self.assertIn('beyin.py hook-reconcile', lines[0])
        self.assertIn('--exclude-component harnesses/antigravity', human)
        self.assertIn('otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir', human)
        self.assertIn('"parts" bölümünde hooks/codex için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced"', human)
        self.assertNotIn('Her şey yolunda', human)
        self.assertIn('kanca kaydı eksik', next(line for line in human.splitlines() if line.startswith('claude: ')))
        for name in (CODEX, AGENTS): (self.vault / name).rename(self.vault / (name + '.eski'))
        self.install()
        self.assertEqual(self.missing(), [])
    def test_a_registration_that_was_moved_or_switched_off_is_silent(self):
        self.observe('claude', 'codex', 'antigravity')
        self.assertEqual(self.missing(), [])
        original = (self.vault / CLAUDE).read_text(encoding='utf-8')
        (self.vault / CLAUDE).write_text('{}', encoding='utf-8')
        self.assertEqual(self.missing(), [('claude', 'removed')])
        shared = self.vault / '.claude/settings.json'
        before = shared.read_bytes() if shared.exists() else None
        shared.write_text(original, encoding='utf-8')
        self.assertEqual(self.missing(), [])
        self.assert_moved_away_is_healthy(CLAUDE)
        shared.unlink() if before is None else shared.write_bytes(before)
        for client, name, target in (('claude', CLAUDE, '.claude/settings.json'), ('codex', CODEX, '.codex/hooks.json'),
                                     ('antigravity', AGENTS, '.gemini/config/hooks.json')):
            with self.subTest(client):
                if client != 'claude':
                    original = (self.vault / name).read_text(encoding='utf-8')
                    (self.vault / name).write_text('{}', encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                path = self.home / target
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(original, encoding='utf-8')
                self.assertNotIn((client, 'removed'), self.missing())
                self.assert_moved_away_is_healthy(name)
                bridge = _edited_cmd(original, _as_bridge)
                self.assertNotEqual(bridge, original)
                path.write_text(bridge, encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                path.write_text(_edited_cmd(bridge, _with_project_root), encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                path.write_text('{bozuk', encoding='utf-8')
                gone = (self.vault / name).rename(self.vault / (name + '.tasindi'))
                self.assertEqual([row['path'] for row in self.doctor()['katman']['degisen_yonetilen']], [name])
                gone.rename(self.vault / name)
                path.write_text('{}', encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
        (self.vault / '.beyin-parts.json').write_text(json.dumps(
            {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'off'}}), encoding='utf-8')
        self.assertEqual(self.missing(), [('antigravity', 'removed')])
        (self.vault / '.beyin-exclusions.json').write_text(json.dumps(
            {'excluded_components': ['harnesses/antigravity']}), encoding='utf-8')
        self.assertEqual(self.missing(), [])
    def test_an_unreadable_hook_file_stays_the_other_check_s_finding(self):
        self.observe('claude')
        (self.vault / CLAUDE).write_text('{broken', encoding='utf-8')
        report = self.doctor()
        self.assertNotIn(MISSING_KEY, report)
        self.assertEqual(report['hook_paths']['status'], 'stale')
ALL_CLIENTS = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')
SUMMARY = 'Henüz oturum gözlenmeyen istemciler'

def make_lifecycle(observed):
    return {name: dict(status='observed_metadata', events=['SessionStart']) if name in observed
            else dict(status='never_seen', events=[]) for name in ALL_CLIENTS}

class DoctorUnusedClientsUnitTest(unittest.TestCase):
    entry = load_entry()
    def render(self, result): return self.entry.human_result(result, 'doctor', '3.18.0')
    def test_damaged_entry_does_not_imply_a_session(self):
        self.assertIn(SUMMARY + ': codex (1)', self.render({'status': 'never_seen', 'lifecycle': {'codex': None}}))
    def test_never_seen_client_with_stale_hook_path_is_kept_visible(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'hook_paths': {'status': 'stale', 'checked': 12,
                'stale': [{'file': '.codex/hooks.json', 'reason': 'unreadable'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'agentSpawn', 'reason': 'other_vault', 'path': '/old'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'stop', 'reason': 'other_vault', 'path': '/old'}]}})
        lines = text.splitlines()
        for s in ('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', 'claude: olay görüldü',
                  'kiro: henüz oturum gözlenmedi (kanca yolu eski)'): self.assertIn(s, lines)
        self.assertIn('Kanca (hook) dosyası okunamadı: .codex/hooks.json. ', text)
        self.assertIn('işaret ediyor (2 eski yol)', text)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: antigravity, hermes, opencode, omp, pi (5)', lines)
    def test_never_seen_client_with_bridge_omp_or_hermes_warning_is_kept_visible(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'global_bridge_paths': {'status': 'stale',
                'stale': [{'harness': 'opencode', 'file': '/home/u/.config/opencode/plugin.js'}]},
            'omp_global_hook': {'path': '/home/u/.omp/agent/hooks/pre/beyin-v3.ts', 'stale': True},
            'receipt_coverage': {'total': 0, 'covered': 0, 'ratio': None, 'hermes_without_terminal': 2}})
        lines = text.splitlines()
        for s in ('claude: olay görüldü', 'hermes: henüz oturum gözlenmedi (kapanış sinyali eksik)',
                  'opencode: henüz oturum gözlenmedi (genel köprü yolu eski)',
                  'omp: henüz oturum gözlenmedi (genel kanca kopyası eski)',
                  'Henüz oturum gözlenmeyen istemciler: codex, antigravity, kiro, pi (4)'): self.assertIn(s, lines)
    def test_omp_error_and_observed_client_warning(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'hook_paths': {'status': 'stale', 'checked': 4,
                'stale': [{'file': '.claude/settings.local.json', 'event': 'SessionStart', 'reason': 'other_vault', 'path': '/old'}],
}, 'omp_global_hook': {'status': 'unavailable', 'error': 'PermissionError'}})
        lines = text.splitlines()
        self.assertIn('claude: olay görüldü (kanca yolu eski)', lines)
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: PermissionError)', lines)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: codex, antigravity, hermes, opencode, kiro, pi (6)', lines)
    def test_control_and_bidi_characters_are_sanitized_in_client_lines(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0, 'lifecycle': {
                'codex\nfake': {'status': 'observed_metadata', 'events': ['Stop']},
                'omp': {'status': 'never_seen', 'events': []}, 'pi\tclient': {'status': 'never_seen', 'events': []},
}, 'omp_global_hook': {'status': 'unavailable', 'error': 'bad\x1b\u202ehook\nline'}})
        for s in ('\x1b', '\u202e'): self.assertNotIn(s, text)
        self.assertIn('codex / fake: olay görüldü', text.splitlines())
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: bad??hook / line)', text.splitlines())
        self.assertIn('Henüz oturum gözlenmeyen istemciler: pi client (1)', text.splitlines())

class DoctorUnusedClientsEndToEndTest(InstalledCase):
    def check_clients(self, observed, status, broken=False):
        data = self.doctor()
        self.assertEqual((data['status'], tuple(data['lifecycle'])), (status, ALL_CLIENTS))
        self.assertEqual(data['lifecycle'], make_lifecycle(observed))
        text = self.beyin('doctor', '--human')
        lines = text.splitlines()
        for name in observed: self.assertIn(f'{name}: olay görüldü', lines)
        if broken:
            self.assertEqual(data['hook_paths']['status'], 'stale')
            self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', lines)
            self.assertNotIn('başka bir kuruluma işaret ediyor', text)
        else: self.assertNotIn('henüz oturum gözlenmedi', text)
        unused = [n for n in ALL_CLIENTS if n not in observed and not (broken and n == 'codex')]
        expected = [f"{SUMMARY}: {', '.join(unused)} ({len(unused)})"] if unused else []
        self.assertEqual([line for line in lines if line.startswith(SUMMARY)], expected)
    def test_human_collapses_unused_clients_and_json_stays_full(self):
        self.check_clients([], 'never_seen')
        self.observe('claude')
        self.check_clients(['claude'], 'observed_metadata')
        hooks = self.vault / '.codex/hooks.json'
        before = hooks.read_bytes()
        hooks.write_bytes(b'{broken-json')
        self.check_clients(['claude'], 'needs_attention', broken=True)
        hooks.write_bytes(before)
        self.observe(*ALL_CLIENTS)
        self.check_clients(ALL_CLIENTS, 'observed_metadata')
SECRET = 'gizlikonu'
REJECTED = 'validity: rejected\nrejected_reason: Yanlış.\nrejected_at: 2026-09-24\n'

class DoctorPrivateNamesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='doctor-private-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.vault, self.state = base / 'vault', base / 'state'
        self.vault.mkdir(exist_ok=True)
        self.env = inherited_env(**isolated_env(base / 'home'), BEYIN_UPDATES_OFF='1')
    def note(self, source, front, body='Metin.'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + front + '---\n' + body + '\n', encoding='utf-8')
        return path
    def pair(self, folder, name, front, body='Metin.', private='visibility: private\n'):
        return (self.note(f'{folder}/{SECRET}-{name}.md', front + private, body),
                self.note(f'{folder}/{name}.md', front, body))
    def cli(self, *args):
        result = run_here(CLI, ['--vault', self.vault, '--state', self.state, *args], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return json.loads(result.stdout)
    def human(self, report):
        for folder in (str(SCRIPTS), str(ROOT / 'scripts')):
            sys.path.insert(0, folder)
            self.addCleanup(sys.path.remove, folder)
        import beyin_entry
        return beyin_entry.human_result(report, 'doctor', '3.4.0') + '\n'
    def test_every_report_counts_a_private_note_and_names_only_the_shared_one(self):
        self.pair('tasks', 'biten', 'kind: task\nstatus: done\n')
        self.pair('tasks', 'kati', 'kind: task\nstatus: done\ncompletion_contract: strict\n')
        self.pair('notes', 'bakilacak', 'review_at: 2026-01-02\n', private='private: true\n')
        self.pair('notes', 'bozuk-tarih', 'review_at: yakında\n', private='tags: [gizli]\n')
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        self.pair('notes', 'etkisiz-ret', REJECTED)
        self.pair('Makaleler', 'uzun', 'kind: note\n', 'kelime ' * 900)
        for path in self.pair('tasks', 'eski', 'kind: task\nstatus: done\n'):
            os.utime(path, (time.time() - 60 * 86400,) * 2)
        self.assertEqual(self.cli('preferences', '--word-cap-warning', 'on')['hygiene']['word_cap_warning'], True)
        self.cli('sync')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        for section, key, count, private, sources in (
                ('task_completion', 'legacy_done', 'legacy_done', 2, ['tasks/biten.md', 'tasks/eski.md']),
                ('task_completion', 'strict_issues', 'strict_issue', 1, ['tasks/kati.md']),
                ('review', 'due', 'due', 1, ['notes/bakilacak.md']),
                ('review', 'invalid', 'invalid', 1, ['notes/bozuk-tarih.md']),
                ('supersedes', 'dead', 'dead', 1, ['notes/yerine.md']),
                ('validity', 'ignored_rejections', 'ignored_rejection', 1, ['notes/etkisiz-ret.md']),
                ('word_cap', 'over', 'over', 1, ['Makaleler/uzun.md']),
                ('closed_tasks', 'closed', 'closed', 1, ['tasks/eski.md'])):
            with self.subTest(report=section, rows=key):
                rows = report[section]
                self.assertEqual(sorted(row.get('source', row.get('file')) for row in rows[key]), sources)
                self.assertEqual((rows[count + '_count'], rows[count + '_private_count'], rows['truncated']),
                                 (len(sources) + private, private, False))
        text = self.human(report)
        self.assertNotIn(SECRET, text)
        for line in ('review_at, bilgi): notes/bakilacak.md (', ' gün), 1 özel not.\n',
                     'Gerçek tarih olmayan review_at (bilgi): notes/bozuk-tarih.md, 1 özel not.\n',
                     'Makaleler/uzun.md (900 kelime), 1 özel not.\n', '1 referans özel notlarda; o notların adını sync yazar.'):
            self.assertIn(line, text)
        for s in ('tane daha', 'referans daha'): self.assertNotIn(s, text)
    def test_a_link_to_a_private_rejected_note_does_not_say_where_it_is(self):
        self.note(f'{SECRET}/iddia.md', 'kind: inference\nvisibility: private\n' + REJECTED)
        self.note('notes/dayanan.md', '', 'Kaynak: [[iddia]]')
        self.note(f'notes/{SECRET}-dayanan.md', 'visibility: private\n', 'Kaynak: [[iddia]]')
        self.note(f'{SECRET}/ortak.md', 'visibility: private\n')
        self.note('a/ortak.md', 'kind: inference\n' + REJECTED)
        self.note('notes/belirsiz.md', '', 'Kaynak: [[ortak]]')
        self.cli('sync')
        report = self.cli('doctor')['validity']
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        self.assertEqual([(row['source'], row['link']) for row in report['rejected_dependents']], [('notes/dayanan.md', '[[iddia]]')])
        self.assertEqual((report['rejected_dependent_count'], report['rejected_dependent_private_count']), (2, 1))
        self.assertEqual([(row['source'], row['candidates']) for row in report['ambiguous_rejected_links']],
                         [('notes/belirsiz.md', ['a/ortak.md'])])
    def test_the_stored_sync_result_and_the_latest_knowledge_note_follow_the_same_rule(self):
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        for name in ('kopya', f'{SECRET}-kopya'):
            front = 'visibility: private\n' if SECRET in name else 'kind: note\n'
            self.note(f'notes/{name}.md', front)
            self.note(f'notes/{name} 2.md', front)
        os.utime(self.note('knowledge/concepts/kavram.md', 'kind: concept\n'), (time.time() - 5 * 86400,) * 2)
        os.utime(self.note(f'knowledge/concepts/{SECRET}.md', 'visibility: private\n'), (time.time() - 3 * 86400,) * 2)
        hook = run_here(SCRIPTS / 'beyin_v3_hook.py',
                        ['--vault', self.vault, '--state', self.state, '--harness', 'claude', '--worker'],
                        self.vault, self.env)
        self.assertEqual(hook.returncode, 0, hook.stderr.decode('utf-8', 'replace'))
        stored = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']
        self.assertIn(SECRET, json.dumps(stored), 'the state file keeps what sync found')
        conflict = {'reason': 'choose_value', 'field': 'facts.sonuc', 'source_value': 'a', 'homepage_value': 'b'}
        stored['workspace_homepages'] = {'updated': 0, 'warnings': [{'homepage': f'notes/{SECRET}-silinen.md', 'reason': 'x'}],
                                         'conflicts': [dict(conflict, homepage=f'notes/{SECRET}-yerine.md', source='notes/yerine.md'),
                                                       dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]}
        (self.state / 'hook-health.json').write_text(json.dumps({'at': time.time(), 'sync': stored}), encoding='utf-8')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        sync = report['hook-health.json']['sync']
        self.assertEqual(([row['source'] for row in sync['supersedes_issues']], sync['supersedes_issues_private_count']),
                         (['notes/yerine.md'], 1))
        self.assertEqual(([row['source'] for row in sync['sync_copy_candidates']], sync['sync_copy_candidates_private_count']),
                         (['notes/kopya 2.md'], 1))
        self.assertEqual(sorted(row.get('source', '') for row in sync['warnings']), ['', 'notes/kopya 2.md'])
        self.assertEqual(sync['workspace_homepages'], {'updated': 0, 'warnings': [{'reason': 'x', 'private': True}],
            'conflicts': [{'reason': 'choose_value', 'private': True}, dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]})
        self.assertEqual((report['knowledge_freshness']['days_ago'], report['knowledge_freshness']['latest_source']), (3, None))
    def test_a_vault_without_private_notes_keeps_the_report_it_had(self):
        self.note('tasks/biten.md', 'id: g1\nkind: task\nstatus: done\n')
        self.note('notes/bakilacak.md', 'id: n1\nreview_at: 2026-01-02\n')
        self.cli('sync')
        report = self.cli('doctor')
        self.assertEqual(report['task_completion'], {
            'strict_issue_count': 0, 'strict_issues': [], 'legacy_done_count': 1,
            'legacy_done': [{'id': 'g1', 'source': 'tasks/biten.md'}], 'truncated': False})
        self.assertEqual(sorted(report['review']), ['due', 'due_count', 'invalid', 'invalid_count', 'truncated'])
        self.assertNotIn('özel not', self.human(report))
    def test_knowledge_freshness_hides_private_note_with_unterminated_or_dashed_frontmatter(self):
        for name, content in (('unterminated', '---\nvisibility: private\ntitle: Therapy\nSecret body\n'),
            ('dashes', '---\ntitle: Therapy\n----\nvisibility: private\n---\nSecret\n'), ):
            with self.subTest(case=name):
                path = self.vault / 'knowledge/concepts' / f'{SECRET}-{name}.md'
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding='utf-8')
                os.utime(path, (time.time() - 86400,) * 2)
                report = self.cli('doctor')
                self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
                self.assertIsNone(report['knowledge_freshness']['latest_source'])
                self.assertIsNotNone(report['knowledge_freshness']['days_ago'])
                path.unlink()
        acik = self.note('knowledge/concepts/acik.md', 'kind: concept\n', 'Acik.')
        os.utime(acik, (time.time() - 3600,) * 2)
        report = self.cli('doctor')
        self.assertEqual(report['knowledge_freshness']['latest_source'], 'knowledge/concepts/acik.md')

def _load_mod(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
GIT = shutil.which('git')
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
GIT_CLI = _load_mod('scripts/beyin_v3.py', 'beyin_v3_cli_doctor_git')
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
sys.path.pop(0)

class _GitBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-doctor-git-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.vault = self.tmp / 'home', self.tmp / 'vault'
        self.state = self.tmp / 'state'
        for folder in (self.home, self.vault, self.state): folder.mkdir()
        self.marker = self.tmp / 'PWNED'
    def git(self, *args):
        env = inherited_env(**GIT_ENV)
        env = {key: value for key, value in env.items() if not key.upper().startswith('GIT_') or key in GIT_ENV}
        done = subprocess.run([GIT, '-C', str(self.vault), *args], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
    def marker_program(self, name):
        program = self.tmp / name
        program.write_text("#!/bin/sh\ntouch '%s'\nexit 1\n" % self.marker, encoding='utf-8')
        program.chmod(0o755)
        return program

@unittest.skipUnless(GIT, 'git is not installed')
@unittest.skipIf(os.name == 'nt', 'the marker program is a POSIX shell script; argv is checked on every OS below')
class RepositoryConfigTest(_GitBase):
    def hostile_repository(self):
        self.git('init', '-q')
        (self.vault / 'note.md').write_text('# note\n', encoding='utf-8')
        self.git('add', 'note.md')
        self.git('config', 'core.autocrlf', 'true')
        self.git('config', 'core.fsmonitor', str(self.marker_program('fsmonitor.sh')))
    def test_doctor_does_not_run_the_repository_fsmonitor(self):
        self.hostile_repository()
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING='utf-8',
                            BEYIN_V3_NO_SPAWN='1', BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                            PYTHONDONTWRITEBYTECODE='1', **GIT_ENV)
        done = subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault),
                               '--state', str(self.state), 'doctor'], capture_output=True, encoding='utf-8',
                              env=env, cwd=str(self.tmp), stdin=subprocess.DEVNULL, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.marker.exists(), 'doctor ran the vault\'s core.fsmonitor program')
        self.assertEqual(json.loads(done.stdout)['receipt_line_endings']['status'], 'warning')
    def test_receipt_probe_ignores_git_environment_redirects(self):
        self.hostile_repository()
        trace = self.tmp / 'trace'
        poison = dict(GIT_ENV, GIT_DIR=str(self.tmp / 'wrong.git'), GIT_INDEX_FILE=str(self.tmp / 'wrong-index'),
                      GIT_TRACE=str(trace), GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='core.fsmonitor',
                      GIT_CONFIG_VALUE_0=str(self.marker_program('env-fsmonitor.sh')))
        with mock.patch.dict(os.environ, poison): report = GIT_CLI.receipt_line_endings(self.vault)
        self.assertEqual(report['status'], 'warning')
        self.assertFalse(self.marker.exists())
        self.assertFalse(trace.exists())
        self.assertFalse((self.tmp / 'wrong-index').exists())
    def test_a_git_only_in_the_vault_is_never_started(self):
        planted = self.vault / 'git'
        planted.write_text("#!/bin/sh\ntouch '%s'\nexit 0\n" % self.marker, encoding='utf-8')
        planted.chmod(0o755)
        old = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, old)
        with mock.patch.dict(os.environ, dict(GIT_ENV, PATH=os.pathsep.join(('.', str(self.vault))))):
            backup, tracked = GIT_CLI.backup_advisory(self.vault), GIT_CLI.tracked_machine_files(self.vault)
            receipts = GIT_CLI.receipt_line_endings(self.vault)
        self.assertFalse(self.marker.exists(), 'a git inside the vault was started')
        self.assertEqual((backup['status'], backup['reason']), ('unavailable', 'git_unavailable'))
        self.assertEqual((tracked['status'], tracked['reason']), ('skipped', 'git_unavailable'))
        self.assertEqual(receipts['status'], 'unavailable')

@unittest.skipUnless(GIT, 'git is not installed')
class AbsoluteProgramTest(_GitBase):
    def record(self, calls, answers=()):
        answers = list(answers)
        def run(argv, *args, **kwargs):
            if argv[0] == GIT or 'core.fsmonitor=false' in argv:
                self.assertEqual(kwargs['env'].get('GIT_OPTIONAL_LOCKS'), '0')
            calls.append(list(argv))
            out = answers.pop(0) if answers else b''
            if kwargs.get('text') or kwargs.get('encoding'): out = out.decode()
            return subprocess.CompletedProcess(argv, 0, out, b'' if isinstance(out, bytes) else '')
        return run
    def assert_absolute_outside_vault(self, label, argv):
        first = str(argv[0])
        self.assertTrue(os.path.isabs(first), '%s starts a bare %r' % (label, first))
        resolved = Path(first).resolve()
        self.assertNotIn(self.vault, (resolved, *resolved.parents), '%s starts a program in the vault' % label)
    def test_doctor_probes_start_an_absolute_git(self):
        old = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, old)
        for label, probe, answers in (('backup_advisory', GIT_CLI.backup_advisory, [b'true\n']),
                ('tracked_machine_files', GIT_CLI.tracked_machine_files, [b'true\n']),
                ('receipt_line_endings', GIT_CLI.receipt_line_endings, [b'true\n', b'true\n', b''])):
            calls = []
            with self.subTest(probe=label), mock.patch.object(GIT_CLI.subprocess, 'run', self.record(calls, answers)):
                probe(self.vault)
                self.assertTrue(calls, label)
                for argv in calls:
                    self.assert_absolute_outside_vault(label, argv)
                    self.assertIn('core.fsmonitor=false', argv, label)
                if label == 'receipt_line_endings': self.assertIn('check-attr', calls[-1])
    def test_windows_shortcut_starts_powershell_from_system32(self):
        calls, system_root = [], str(self.tmp / 'Windows')
        with mock.patch.dict(os.environ, {'SystemRoot': system_root}), \
                mock.patch.object(yakala.subprocess, 'run', self.record(calls)):
            with self.assertRaises(OSError):
                yakala._windows_shortcut(self.tmp / 'out' / 'Beyne At.lnk', 'pythonw.exe', 'pencere')
        self.assertEqual(len(calls), 1)
        self.assert_absolute_outside_vault('_windows_shortcut', calls[0])
        expected = os.path.join(system_root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        self.assertEqual(os.path.normcase(str(calls[0][0])), os.path.normcase(expected))
if __name__ == '__main__': unittest.main()
COMPANION = '🔮 850-Companion'

class DoctorProjectRuleQueryTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.hook = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
    def _run_cli(self, *args, cwd=ROOT):
        return run_here(CLI, ['--vault', self.vault, '--state', self.state, '--json', *args], cwd, self.env)
    def _diagnose(self, query, harness='codex', cwd=None):
        res = self._run_cli('doctor', '--harness', harness, '--query', query, cwd=cwd or self.vault)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)['project_rule_diagnosis']
    def _hook_text(self, event, query, harness, cwd):
        payload = {'hook_event_name': event, 'session_id': f'parity-{event}', 'cwd': str(cwd)}
        if event == 'UserPromptSubmit' or harness in ('hermes', 'opencode'): payload['prompt'] = query
        res = run_here(self.hook, ['--vault', self.vault, '--state', self.state, '--harness', harness],
                         cwd, self.env, payload)
        self.assertEqual(res.returncode, 0, res.stderr)
        output = json.loads(res.stdout)
        text = output.get('hookSpecificOutput', {}).get('additionalContext', '')
        if event == 'SessionStart' or output and not text.startswith('Project rules ['):
            self.assertIn('Receipt session=', text)
        return text
    def _hook_projects(self, event, query, harness, cwd):
        text = self._hook_text(event, query, harness, cwd)
        return {path.name for path in (self.vault / 'projects').iterdir()
                if f'[projects/{path.name}/Kurallar.md]\n' in text}
    def _assert_matches_hook(self, query, harness='codex', cwd=None):
        cwd = cwd or self.vault
        diag = self._diagnose(query, harness, cwd)
        for key, event in (('opening', 'SessionStart'), ('turn', 'UserPromptSubmit')):
            claimed = {diag[key]['project']} if diag[key]['status'] == 'matched' else set()
            self.assertEqual(claimed, self._hook_projects(event, query, harness, cwd), (key, harness, query))
        return diag
    def _seed_project(self, name, body, *, sync=True):
        proj = self.vault / 'projects' / name
        proj.mkdir(parents=True, exist_ok=True)
        (proj / 'Kurallar.md').write_text(body, encoding='utf-8', newline='\n')  # one length on Windows too
        if sync: self.beyin_json('sync')
    def test_default_doctor_unchanged_without_query(self):
        self.assertNotIn('project_rule_diagnosis', self.doctor())
        self.assertNotIn('Proje kuralı sorgu teşhisi', self.beyin('doctor', '--human'))
    def test_harness_without_query_errors(self):
        res = self._run_cli('doctor', '--harness', 'codex')
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('--query', res.stderr.decode('utf-8', errors='replace'))
    def test_rules_without_triggers(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        folder = self.vault / 'projects/Atlas'
        for harness in ('codex', 'claude'):
            with self.subTest(harness):
                d = self._assert_matches_hook('Atlas geliştirme', harness)
                self.assertEqual((d['measurement'], d['harness']), ('reference_only', harness))
                self.assertIsNone(d['active_project'])
                self.assertEqual(d['opening'], {'status': 'no_active_project', 'project': None})
                self.assertEqual((d['turn']['status'], d['turn']['project']), ('not_triggered', None))
                d = self._assert_matches_hook('tamamen alakasiz soru', harness, folder)
                self.assertEqual((d['active_project'], d['turn']['status']), ('Atlas', 'no_match'))
                self.assertEqual((d['opening']['matched_via'], d['opening']['rule_status']), ('folder', 'fits'))
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        for harness in ('codex', 'claude'):
            d = self._assert_matches_hook('Atlas nerede kaldık?', harness)
            turn = d['turn']
            self.assertEqual((turn['project'], turn['path'], turn['rule_status']), ('Atlas', 'opening', 'fits'))
            self.assertEqual(d['turn_budget'], d['opening_budget'])
        d = self._assert_matches_hook('Atlas nerede kaldık?', cwd=self.vault / 'projects/Beta')
        self.assertEqual(d['turn']['project'], 'Beta')
    def test_another_active_project_drops_the_trigger(self):
        for name in ('Atlas', 'Beta'):
            self._seed_project(name, f'---\n{{"tetikler": ["{name}"]}}\n---\n# {name}\n- {name} kuralı.\n')
        folder = self.vault / 'projects/Atlas'
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('Beta geliştirme', harness, folder)
            self.assertEqual((diag['opening']['project'], diag['turn']['status'], diag['turn']['triggered_project']),
                             ('Atlas', 'other_active_project', 'Beta'))
        diag = self._assert_matches_hook('Atlas geliştirme', cwd=folder)
        self.assertEqual(diag['turn']['project'], 'Atlas')
        wrap = run_here(self.vault / 'beyin.py', ['doctor', '--human', '--query', 'Beta geliştirme'], folder, self.env)
        self.assertEqual(wrap.returncode, 0, wrap.stderr)
        self.assertIn('Beta tetiklendi, ancak çalışma klasörü Atlas', wrap.stdout.decode())
    def test_clients_that_open_with_the_first_prompt(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        for harness in ('hermes', 'opencode'):
            diag = self._assert_matches_hook('Atlas geliştirme', harness)
            self.assertEqual((diag['opening']['project'], diag['opening']['matched_via']), ('Atlas', 'name'))
    def test_project_rules_still_open_with_the_companion_off(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        (self.vault / '.beyin-parts.json').write_text(
            json.dumps({'version': 1, 'parts': {'seed/companion': 'off'}}), encoding='utf-8')
        diag = self._assert_matches_hook('Atlas nerede kaldık?', cwd=self.vault / 'projects/Atlas')
        for key in ('opening', 'turn'):
            self.assertEqual((diag[key]['project'], diag[key]['rule_status']), ('Atlas', 'fits'))
    def test_project_with_tetikler_matches_in_turn(self):
        self._seed_project('Atlas',
            '---\n{"tetikler": ["Atlas", "gelistirme"]}\n---\n# Atlas Kuralları\n- Atlas geliştirme kuralı.\n')
        diag = self._assert_matches_hook('Atlas geliştirme')
        self.assertEqual((diag['opening']['status'], diag['turn']['status'], diag['turn']['path']),
                         ('no_active_project', 'matched', 'trigger'))
        self.assertEqual((diag['turn']['project'], diag['turn']['rule_status']), ('Atlas', 'fits'))
    def test_ambiguous_projects_and_turn_trigger_interaction(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        self.assertEqual(self._assert_matches_hook('Atlas ve Beta')['turn']['status'], 'not_triggered')
        diag = self._assert_matches_hook('Atlas ve Beta nerede kaldık?')
        self.assertEqual((diag['turn']['status'], diag['turn']['conflict_count']), ('ambiguous', 2))
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('Atlas ve Beta')
        self.assertEqual((diag['turn']['status'], diag['turn']['conflict_count']), ('ambiguous', 2))
    def test_unrelated_query_reports_no_match(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('tamamen alakasiz soru', 'claude')
        self.assertEqual((diag['opening']['status'], diag['turn']['status']), ('no_active_project', 'no_match'))
        self.assertIsNone(diag['turn']['project'])
    def test_failed_diagnosis_keeps_the_completed_opening_results(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        plain = json.loads(self._run_cli('doctor').stdout.decode())
        from unittest.mock import Mock
        def prepare():
            sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
            import beyin_v3_companion
            beyin_v3_companion.diagnose_project_rule_query = patcher
        patcher = Mock(side_effect=RuntimeError('SECRET_DETAIL'))
        args = ['--vault', self.vault, '--state', self.state, '--json', 'doctor', '--query', 'Atlas']
        res = run_here(CLI, args, self.vault, self.env, prepare=prepare)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(b'SECRET_DETAIL', res.stdout)
        data = json.loads(res.stdout)
        self.assertEqual(data['project_rule_diagnosis'], {
            'status': 'unavailable', 'error': 'RuntimeError', 'harness': 'claude', 'measurement': 'reference_only'})
        self.assertNotEqual(plain['companion_rules_opening']['status'], 'unavailable')
        for key in ('companion_rules_opening', 'companion_opening'): self.assertEqual(data[key], plain[key])
    def test_before_the_first_sync_the_opening_is_not_synced_instead_of_an_error(self):
        state = self.root / 'fresh-state'
        for existing in (False, True):  # no index file, and one that was never initialized
            if existing:
                state.mkdir()
                (state / 'memory.sqlite3').touch()
            args = ['--vault', self.vault, '--state', state]
            res = run_here(CLI, [*args, '--json', 'doctor', '--query', 'Atlas'], self.vault, self.env)
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            for key in ('companion_rules_opening', 'companion_opening'):
                self.assertEqual(data[key], {'status': 'not_synced'})
            self.assertEqual(data['project_rule_diagnosis'], {
                'status': 'not_synced', 'harness': 'claude', 'measurement': 'reference_only'})
        from v3_entry_test import load_entry
        [line] = load_entry()._human_texts().project_rule_diagnosis_lines(data['project_rule_diagnosis'])
        self.assertIn('beyin.py sync', line)
    def test_tight_budget(self):
        self._seed_atlas_rules('- Atlas kural satırı.\n', 200)
        self.beyin('preferences', '--context-chars', '2000')
        diag = self._assert_matches_hook('Atlas', cwd=self.vault / 'projects/Atlas')
        for field in ('opening', 'turn'):
            item = diag[field]
            self.assertEqual((item['status'], item['rule_status'], item['clipped']), ('matched', 'clipped', True))
    def test_a_trigger_word_that_is_not_the_name_matches(self):
        self._seed_project('Atlas', '---\n{"tetikler": ["füzyon"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('Füzyon planı')
        self.assertEqual((diag['turn']['matched_via'], diag['turn']['rule_status']), ('trigger', 'fits'))
    def test_budget_measurement_follows_the_hook_at_each_limit(self):
        folder = self.vault / 'projects/Atlas'
        plain, turkish = '- Sade kural burada durur.\n', '- şğüöçı İĞÜŞÖÇ ğüşöçı.\n'
        cases = (('claude', 4000, 0, plain, 2000, 'fits', 'clipped'),  # a prompt gives rules a third
                 ('claude', 12000, 0, plain, 3500, 'fits', 'clipped'),  # of what the client shows
                 ('claude', 12000, 3000, plain, 2900, 'clipped', 'fits'),  # a separate opening budget
                 ('codex', 12000, 0, turkish, 6500, 'clipped', 'clipped'))  # Codex counts bytes
        for harness, chars, opening_chars, line, length, opening, turn in cases:
            with self.subTest(harness=harness, chars=chars, opening=opening_chars, length=length):
                saved = self._run_cli('preferences', '--context-chars', chars, '--companion-context-chars', opening_chars)
                self.assertEqual(saved.returncode, 0, saved.stderr)
                body = self._seed_atlas_rules(line, length // len(line))
                diag = self._diagnose('Atlas işi', harness, folder)
                for key, event, expected in (('opening', 'SessionStart', opening), ('turn', 'UserPromptSubmit', turn)):
                    text = self._hook_text(event, 'Atlas işi', harness, folder)
                    self.assertIn('[projects/Atlas/Kurallar.md]\n', text)
                    self.assertEqual('fits' if body in text else 'clipped', expected, (key, 'hook'))
                    self.assertEqual(diag[key]['rule_status'], expected, (key, 'diagnosis'))
    def _seed_atlas_rules(self, line, count):
        body = '# Atlas\n' + line * count + '- Son kural.'
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n' + body + '\n')
        return body
    def test_budget_measurement_counts_the_separate_codex_identity_block(self):
        folder = self.vault / 'projects/Atlas'
        core = next(self.vault.glob('*/Core.md'))
        core.write_text('# Core\n' + '- Kimlik satiri.\n' * 250, encoding='utf-8', newline='\n')
        path = self.vault / '.codex/hooks.json'
        hooks = json.loads(path.read_text(encoding='utf-8'))
        for group in hooks['hooks']['SessionStart']:
            for handler in group['hooks']:
                handler['additionalContextLimit'] = 4500  # moves Core.md out of the measured opening
        path.write_text(json.dumps(hooks), encoding='utf-8')
        saved = self._run_cli('preferences', '--context-chars', 12000, '--companion-context-chars', 0)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        line = '- Sade kural burada durur.\n'
        def shown(count):
            body = self._seed_atlas_rules(line, count)
            text = self._hook_text('SessionStart', 'Atlas işi', 'codex', folder)
            self.assertEqual(text.count('- Kimlik satiri.'), 250, 'Core.md has its own block')
            return 'fits' if body in text else 'clipped'
        fits, clipped = 200, 400
        self.assertEqual((shown(fits), shown(clipped)), ('fits', 'clipped'))
        while clipped - fits > 1:
            middle = (fits + clipped) // 2
            if shown(middle) == 'fits':
                fits = middle
            else:
                clipped = middle
        for count, expected in ((fits, 'fits'), (clipped, 'clipped')):
            self._seed_atlas_rules(line, count)
            diag = self._diagnose('Atlas işi', 'codex', folder)
            self.assertEqual(diag['opening']['rule_status'], expected, (count, 'diagnosis'))
    def test_settings_and_budgets_without_room_are_named(self):
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3
        import beyin_v3_companion
        store = beyin_v3.MemoryStore(self.state, self.vault, read_only=True)
        beyin_v3_companion.save_context(self.state, 0)  # the opening uses the 60 characters below too
        tight = beyin_v3_companion.diagnose_project_rule_query(
            store, 'claude', 'Atlas', 60, cwd=self.vault / 'projects/Atlas')
        for key in ('opening', 'turn'):
            self.assertEqual((tight[key]['status'], tight[key]['rule_status'], tight[key]['share']),
                             ('matched', 'no_room', 0))
        res = self._run_cli('preferences', '--context-mode', 'off')
        self.assertEqual(res.returncode, 0, res.stderr)
        for broken, status, human in ((False, 'context_off', 'bağlam modu kapalı'),
                                      (True, 'preferences_invalid', 'ayarlar geçersiz')):
            if broken: (self.vault / '.beyin-preferences.json').write_text('{', encoding='utf-8')
            with self.subTest(status=status):
                self.assertEqual(self._diagnose('Atlas'), {
                    'harness': 'codex', 'measurement': 'reference_only', 'status': status})
                self.assertIn(human, self.beyin('doctor', '--human', '--query', 'Atlas'))
    def test_privacy_and_read_only_guarantees(self):
        self._seed_project('GizliProje',
            '---\n{"visibility": "private", "tetikler": ["gizlianahtar"]}\n---\n- PRIVATE_SECRET_RULE\n')
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- PUBLIC_SECRET_BODY\n')
        # Check private project does not leak body or source, nor match turn trigger
        res_priv = self._run_cli('doctor', '--harness', 'codex', '--query', 'GizliProje gizlianahtar',
                                 cwd=self.vault / 'projects/GizliProje')
        self.assertEqual(res_priv.returncode, 0, res_priv.stderr)
        raw_priv = res_priv.stdout.decode()
        for s in ('PRIVATE_SECRET_RULE', 'projects/GizliProje/Kurallar.md'): self.assertNotIn(s, raw_priv)
        priv_diag = json.loads(raw_priv)['project_rule_diagnosis']
        self.assertNotEqual(priv_diag['turn']['status'], 'matched')
        self.assertEqual(priv_diag['opening'].get('rule_status'), 'unavailable')
        before_vault = snapshot(self.vault)
        human_out = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas UNIQUE_UNSAVED_QUERY_TOKEN')
        for s in ('PUBLIC_SECRET_BODY', 'UNIQUE_UNSAVED_QUERY_TOKEN'): self.assertNotIn(s, human_out)
        self.assertEqual(snapshot(self.vault), before_vault)
        for p in self.state.rglob('*'):
            if p.is_file(): self.assertNotIn(b'UNIQUE_UNSAVED_QUERY_TOKEN', p.read_bytes(), f'Query persisted in {p}')
    def test_wrapper_human_output_explains_and_keeps_attention_count(self):
        self._seed_project('Atlas', '# Atlas\n- Sade kural.\n')
        base_first_line = self.beyin('doctor', '--human').splitlines()[0]
        human = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(human.splitlines()[0], base_first_line)
        for fragment in ('Proje kuralı sorgu teşhisi', 'codex', 'gerçek istemci teslimatı'):
            self.assertIn(fragment, human)
        self.includes(human, 'komutun çalıştığı klasör bir projeye ait değil', 'tetikler')
    def test_session_context_mode_explains_turn_skipped(self):
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Sade kural.\n')
        pref_res = self._run_cli('preferences', '--context-mode', 'session')
        self.assertEqual(pref_res.returncode, 0, pref_res.stderr)
        diag = self._diagnose('Atlas', cwd=self.vault / 'projects/Atlas')
        self.assertEqual((diag['opening']['status'], diag['turn']['status']), ('matched', 'context_mode_session'))
        self.assertIsNone(diag['turn']['project'])
        human = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas')
        self.assertIn('bağlam modu "session"', human)


def healthy_report(): return {'status': 'never_seen', 'pending_events': 0, 'acknowledged_events': 0,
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
    ('invalid dedupe', {'context_dedupe': {'valid': False}}, 1), ('invalid devices', {'devices': {'valid': False}}, 1),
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
    def setUpClass(cls): cls.entry = load_entry()
    def test_git_without_a_repo_is_quiet_and_errors_have_no_raw_codes(self):
        for reason in ('not_git_repository', 'not_worktree', 'git_unavailable', 'git_timeout',
                       'sparse_checkout_or_index', 'git_error'):
            skipped = reason in ('not_git_repository', 'not_worktree', 'git_unavailable')
            tracked = dict(status='skipped' if skipped else 'unavailable', reason=reason)
            report = dict(healthy_report(), tracked_machine_files=tracked)
            text = self.entry.human_result(report, 'doctor')
            self.assertEqual(self.entry._human_texts().doctor_report(report)[0], int(not skipped))
            self.assertNotIn(reason, text)
            if reason == 'git_timeout': self.assertIn('daha sonra tekrar deneyin', text)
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
                     'Hermes: 2', '3 gün önce', '7 oturum kaydı'): self.assertIn(word, text)
        for word in FORBIDDEN_JARGON: self.assertNotIn(word, text)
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
    def test_scheduled_managed_changes_are_named_and_not_counted_twice(self):
        scheduled = {'status': 'needs_attention', 'age_hours': 1, 'issues': {'managed_files': 1}}
        report = dict(healthy_report(), scheduled_check=scheduled, skill_conflicts=['example'])
        self.assertEqual(self.entry._human_texts().doctor_report(report)[0], 2)
        text = self.entry.human_result(report, 'doctor', '3.12.0')
        for s in ('yönetilen dosya farkı (1)', 'beyin.py doctor; düzelttikten sonra'): self.assertIn(s, text)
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
        for s in ('bozuk dosya (1)', 'beyin.py doctor; düzelttikten sonra'): self.assertIn(s, text)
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
                    for s in ('Bakmaniz gereken 1 sey var.', 'arsive tasinir'): self.assertIn(s, text)
                else: self.assertIn('Bakmanız gereken 1 şey var.', text)
                if encoding == 'utf-8': self.assertIn('📦', text)
        class UnknownEncodingStream(io.StringIO): encoding = 'nonexistent-codec-965'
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
        for s in ('Bakmanız gereken 1 şey var.', 'Eksik.md'): self.assertIn(s, brief)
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
        for ch in 'şğıöüç': self.assertIn(ch, text)
        for forbidden in FORBIDDEN_JARGON: self.assertNotIn(forbidden, text)
        payload = self.doctor()
        self.assertEqual((payload['status'], payload['companion_hygiene']['over_limit']), ('never_seen', []))
        self.assertTrue({'tracked_machine_files', 'jev', 'note_usage'} <= payload.keys())
        threads = self.vault / '🔮 850-Companion/Threads.md'
        threads.write_text('# Threads\n\n' + ('- Aktif konu satırı.\n' * 500), encoding='utf-8')
        warning = self.beyin('doctor', '--human')
        self.assertIn('1 şey', warning.splitlines()[0])
        for s in ('Hafıza hijyeni: Threads.md', 'arşive taşınır'): self.assertIn(s, warning)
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
        for word in ('1 şey', '--retry', '--dismiss', '--status conflict'): self.assertIn(word, human)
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
        for cmd, payload in (('jev-review', {'verdict': 'reject', 'reason': 'missing evidence'}),
            ('jev-answer', {'verdict': 'unsupported', 'claims': []}), ('jev-memory', {'verdict': 'keep', 'score': 0.9}),
        ):
            with self.subTest(command=cmd): self.assertEqual(json.loads(entry.human_result(payload, cmd)), payload)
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


if __name__ == '__main__': unittest.main()
