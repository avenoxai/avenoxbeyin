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
import unittest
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
        self.assertIn('Kopyası geride kalan beceriler (bilgi): ornek.', human)
        self.assertIn('beyin.py skill-sync', human)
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


def _as_bridge(command):
    return command.replace('beyin_v3_hook.py', 'beyin_v3_bridge.py')


def _with_project_root(command):
    if "'--vault'" in command:
        return command.replace("'--vault'", "'--project-root' '/x/beyin_v3_ornek' '--vault'")
    return command.replace('--vault', '--project-root /x/beyin_v3_ornek --vault')


class DoctorHookRegistrationTest(InstalledCase):
    def missing(self):
        return [(row['client'], row['reason']) for row in self.doctor().get(MISSING_KEY, [])]

    def assert_moved_away_is_healthy(self, name):
        kept = (self.vault / name).rename(self.vault / (name + '.tasindi'))
        self.assertEqual([row['path'] for row in self.doctor()['katman']['degisen_yonetilen']], [])
        kept.rename(self.vault / name)

    def test_a_deleted_registration_is_reported_and_the_advice_restores_it(self):
        for name in (CLAUDE, CODEX, AGENTS):
            (self.vault / name).write_text('{}', encoding='utf-8')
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
        for name in (CODEX, AGENTS):
            (self.vault / name).rename(self.vault / (name + '.eski'))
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

    def render(self, result):
        return self.entry.human_result(result, 'doctor', '3.18.0')

    def test_damaged_entry_does_not_imply_a_session(self):
        self.assertIn(SUMMARY + ': codex (1)', self.render({'status': 'never_seen', 'lifecycle': {'codex': None}}))

    def test_never_seen_client_with_stale_hook_path_is_kept_visible(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'hook_paths': {'status': 'stale', 'checked': 12,
                'stale': [{'file': '.codex/hooks.json', 'reason': 'unreadable'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'agentSpawn', 'reason': 'other_vault', 'path': '/old'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'stop', 'reason': 'other_vault', 'path': '/old'}]}})
        lines = text.splitlines()
        self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', lines)
        self.assertIn('claude: olay görüldü', lines)
        self.assertIn('kiro: henüz oturum gözlenmedi (kanca yolu eski)', lines)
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
        self.assertIn('claude: olay görüldü', lines)
        self.assertIn('hermes: henüz oturum gözlenmedi (kapanış sinyali eksik)', lines)
        self.assertIn('opencode: henüz oturum gözlenmedi (genel köprü yolu eski)', lines)
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca kopyası eski)', lines)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: codex, antigravity, kiro, pi (4)', lines)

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
        self.assertNotIn('\x1b', text)
        self.assertNotIn('\u202e', text)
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
        for name in observed:
            self.assertIn(f'{name}: olay görüldü', lines)
        if broken:
            self.assertEqual(data['hook_paths']['status'], 'stale')
            self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', lines)
            self.assertNotIn('başka bir kuruluma işaret ediyor', text)
        else:
            self.assertNotIn('henüz oturum gözlenmedi', text)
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
        self.assertNotIn('tane daha', text)
        self.assertNotIn('referans daha', text)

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
        for name, content in (
            ('unterminated', '---\nvisibility: private\ntitle: Therapy\nSecret body\n'),
            ('dashes', '---\ntitle: Therapy\n----\nvisibility: private\n---\nSecret\n'),
        ):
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
        for folder in (self.home, self.vault, self.state):
            folder.mkdir()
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
        with mock.patch.dict(os.environ, poison):
            report = GIT_CLI.receipt_line_endings(self.vault)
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
            if kwargs.get('text') or kwargs.get('encoding'):
                out = out.decode()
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
                if label == 'receipt_line_endings':
                    self.assertIn('check-attr', calls[-1])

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


if __name__ == '__main__':
    unittest.main()
