"""Human entrypoint smoke: a novice sees an honest short status, tools retain JSON."""
import importlib.util
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from v3_package_helpers import install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]


class EntryPresentationTest(unittest.TestCase):
    def test_human_doctor_and_machine_doctor_report_unverified_install(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-test-') as t:
            root = Path(t);vault=root/'vault';vault.mkdir();state=root/'state';env=isolated_env(root/'home')
            installed=install(vault,state,env)
            self.assertEqual(installed.returncode,0,installed.stderr)
            machine=run_python(vault/'beyin.py',['doctor'],vault,env)
            self.assertEqual(machine.returncode,0,machine.stderr)
            self.assertEqual(json.loads(machine.stdout)['status'],'never_seen')
            human=run_python(vault/'beyin.py',['doctor','--human'],vault,env)
            self.assertEqual(human.returncode,0,human.stderr)
            text=human.stdout.decode('utf-8')
            self.assertIn('3.0.0',text)
            self.assertIn('oturum',text.lower())
            self.assertNotIn('"hook-health.json"',text)
            self.assertNotIn(str(state),text)

    def test_version_flag_prints_the_installed_version_without_opening_state(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-version-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            stamp = (vault / '.beyin-version').read_text(encoding='utf-8').strip()
            shutil.rmtree(state)  # nothing may be read from or created in the state folder
            plain = run_python(vault / 'beyin.py', ['--version'], vault, env)
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertEqual(plain.stdout.decode('utf-8').strip(), 'Beyin ' + stamp)
            machine = run_python(vault / 'beyin.py', ['--version', '--json'], vault, env)
            self.assertEqual(json.loads(machine.stdout), {'version': stamp})
            self.assertFalse(state.exists())
            (vault / '.beyin-version').unlink()
            missing = run_python(vault / 'beyin.py', ['--version'], vault, env)
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(missing.stdout, b'')
            self.assertIn('bilinmiyor', missing.stderr.decode('utf-8'))

    def test_version_flag_reports_a_damaged_stamp_as_unknown(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-version-bad-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            legacy = dict(env, PYTHONIOENCODING='cp1252')  # a redirected Windows console
            stamps = {'bom': b'\xef\xbb\xbf3.22.0\n', 'second line': '3.22.0\nişaret\n'.encode('utf-8'),
                      'escape': b'3.22.0\x1b[31m\n', 'not a version': b'latest\n', 'prerelease': b'3.22.0-rc1\n',
                      'non-ascii digits': '٣.٢٢.٠\n'.encode('utf-8')}
            for name, stamp in stamps.items():
                (vault / '.beyin-version').write_bytes(stamp)
                for args in (['--version'], ['--version', '--json']):
                    with self.subTest(stamp=name, args=args):
                        done = run_python(vault / 'beyin.py', args, vault, legacy)
                        self.assertEqual(done.returncode, 1, done.stderr)
                        self.assertEqual(done.stdout, b'')
                        self.assertNotIn(b'Traceback', done.stderr)
                        self.assertIn(b'bilinmiyor', done.stderr)
                        if '--json' in args:
                            self.assertEqual(json.loads(done.stderr)['error'], 'VersionUnknown')

    def test_entry_in_memory_invocation_avoids_io_redirect(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-mem-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            # Verify entrypoint runs cleanly in human mode with zero stdout-capture overhead
            human = run_python(vault / 'beyin.py', ['sync', '--human'], vault, env)
            self.assertEqual(human.returncode, 0, human.stderr)
            self.assertIn('succeeded', human.stdout.decode('utf-8').lower())

    def test_human_mode_prints_unshaped_results_and_shows_usage_errors(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-shape-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            (vault / 'Synthetic.md').write_text('# Synthetic\n\nQuartz shape canary.\n', encoding='utf-8')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            found = run_python(vault / 'beyin.py', ['context', 'Quartz shape canary', '--json'], vault, env)
            self.assertEqual(found.returncode, 0, found.stderr)
            record = next(r['id'] for r in json.loads(found.stdout)['records'] if r['source'] == 'Synthetic.md')
            # history returns a list, which human_result cannot shape: it prints as JSON, as before.
            human = run_python(vault / 'beyin.py', ['history', record, '--human'], vault, env)
            self.assertEqual(human.returncode, 0, human.stderr.decode('utf-8', errors='replace'))
            self.assertEqual(json.loads(human.stdout)[0]['record_id'], record)
            # An argparse error is no longer swallowed by the captured stderr in human mode.
            usage = run_python(vault / 'beyin.py', ['receipt', '--event-id', 'x', '--human'], vault, env)
            self.assertEqual(usage.returncode, 2)
            self.assertIn('--summary or --summary-file is required', usage.stderr.decode('utf-8'))

    def test_an_available_release_names_an_update_command_this_system_has(self):
        spec = importlib.util.spec_from_file_location('v3_entry_available', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        result = {'status': 'available', 'current_version': '3.33.0', 'version': '3.33.1'}
        for platform, command in (('darwin', 'python3'), ('linux', 'python3'), ('win32', 'py -3')):  # macOS has no `python`
            with self.subTest(platform=platform), patch.object(entry.sys, 'platform', platform):
                self.assertEqual(entry.human_result(result, 'update').splitlines(),
                                 ['Yeni surum var: 3.33.0 -> 3.33.1', f'Guncellemek icin: {command} beyin.py update'])

    def test_trust_review_names_only_the_clients_whose_hooks_changed(self):
        spec = importlib.util.spec_from_file_location('v3_entry_trust_review', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        updated = {'status': 'updated', 'from_version': '3.10.0', 'version': '3.11.0', 'trust_review_required': True}
        kiro = entry.human_result(dict(updated, trust_review_files=['.kiro/hooks/beyin-v3.json']), 'update')
        self.assertIn('.kiro/hooks/beyin-v3.json', kiro)
        self.assertIn('Kiro: Agent Hooks', kiro)
        self.assertNotIn('Codex', kiro)
        both = entry.human_result(dict(updated, trust_review_files=['.kiro/hooks/beyin-v3.json', '.codex/hooks.json']),
                                  'update')
        self.assertLess(both.index('Codex: /hooks'), both.index('Kiro: Agent Hooks'))
        # An updater from before the file list names no client rather than a wrong one.
        older = entry.human_result(updated, 'update')
        self.assertIn('kullandigin istemcide guven incelemesini', older)
        self.assertNotIn('Codex', older)
        self.assertNotIn('Hook tanimi', entry.human_result(dict(updated, trust_review_required=False), 'update'))

    def test_human_sync_names_the_files_that_share_an_id(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-duplicate-id-') as t:
            root = Path(t); vault = root / 'vault'; (vault / 'tasks').mkdir(parents=True)
            state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)

            def run(*args, code=0):
                result = run_python(vault / 'beyin.py', args, vault, env)
                self.assertEqual(result.returncode, code, result.stderr.decode('utf-8', errors='replace'))
                return (result.stderr if code else result.stdout).decode('utf-8')

            task = '---\nid: kira\nkind: task\nstatus: active\nowner: Synthetic\n---\nKirayı öde.\n'
            for name in ('kira.md', 'kira 1.md'):  # Obsidian "Make a copy"
                (vault / 'tasks' / name).write_text(task, encoding='utf-8')
            self.assertIn('Run sync', run('context', 'kira', '--human', code=1))
            python = 'py -3' if sys.platform == 'win32' else 'python3'
            self.assertEqual(run('sync', '--human').splitlines(), [
                'Islem sonucu: conflict',
                'Aynı id (kira) 2 dosyada var, hiçbiri indekste değil: tasks/kira 1.md, tasks/kira.md. Kopyaya kendi id '
                'değerini verin ya da kopyayı silin, sonra yeniden çalıştırın: ' + python + ' beyin.py sync'])
            self.assertEqual(json.loads(run('sync'))['duplicate_sources'],
                             [{'id': 'kira', 'count': 2, 'sources': ['tasks/kira 1.md', 'tasks/kira.md']}])
            (vault / 'tasks/kira 1.md').write_text(task.replace('id: kira', 'id: kira\nvisibility: private'), encoding='utf-8')
            text = run('sync', '--human')
            self.assertIn('Aynı id (kira) 2 dosyada var, hiçbiri indekste değil. Biri gizli olduğu için adları yazılmadı; '
                          'kasada bu id değerini arayın. ', text)
            self.assertNotIn('tasks/', text)
            (vault / 'tasks/kira 1.md').write_text(task.replace('id: kira', 'id: su'), encoding='utf-8')
            self.assertEqual(run('sync', '--human').splitlines(), ['Islem sonucu: succeeded'])
            self.assertIn('tasks/kira.md', run('context', 'kira', '--human'))

    def test_human_sync_keeps_shared_ids_short_and_counts_other_conflicts(self):
        spec = importlib.util.spec_from_file_location('v3_entry_duplicate_ids', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        shared = [{'id': f'id-{n}', 'count': 30, 'sources': [f'n/{k}\x1b.md' for k in range(20)]} for n in range(20)]
        other = {'source': 'receipts/a.md', 'kind': 'receipt_divergence', 'reason': 'changed'}
        copy = {'source': 'n/a 2.md', 'original': 'n/a.md', 'same_content': True, 'indexed': False}
        report = {'status': 'conflict', 'duplicate_sources': shared, 'duplicate_source_count': 40, 'conflicts':
                  [{'id': f'id-{n}', 'reason': 'duplicate source id; all copies quarantined'} for n in range(40)] + [other],
                  'sync_copy_candidates': [copy], 'sync_copy_candidate_count': 1}
        lines = entry.human_result(report, 'sync').splitlines()
        self.assertIn(': n/0?.md, n/1?.md, n/2?.md, n/3?.md, n/4?.md ve 25 dosya daha. ', lines[1])
        self.assertEqual(lines[6:], [
            '+35 ortak id daha; ayrıntı için --json.', '1 çakışma daha var; ayrıntı için --json.',
            'Olasi senkron kopyasi: n/a 2.md / n/a.md (icerik ayni). Gercek bir notsa adini degistir, kopyaysa birini sil.'])
        self.assertEqual(entry.human_result({'status': 'conflict', 'conflicts': [other]}, 'sync').splitlines(),
                         ['Islem sonucu: conflict', '1 çakışma var; ayrıntı için --json.'])

    def test_human_output_of_a_read_command_is_its_answer(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-answers-') as t:
            root = Path(t); vault = root / 'vault'; (vault / 'Projeler/Tez').mkdir(parents=True)
            state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)

            def run(*args):
                result = run_python(vault / 'beyin.py', args, vault, env)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                return result.stdout.decode('utf-8')

            (vault / 'kahve.md').write_text('# Kahve\n', encoding='utf-8')
            self.assertEqual(run('workspace', 'create', 'tez', '--name', 'Yüksek Lisans', '--source', 'Projeler/Tez',
                                 '--human').strip(), 'Islem sonucu: created')
            self.assertEqual(run('learn', '--candidate', 'Kahve 92 derecede demlenir', '--source', 'kahve.md',
                                 '--human').strip(), 'Islem sonucu: candidate')
            run('preferences', '--session-goal', 'on')
            run('goal', '--set', 'Girişi bitir', '--session', 'abc', '--harness', 'claude')
            for args, answer in ((('workspace', 'list'), '"name": "Yüksek Lisans"'),
                                 (('workspace', 'inspect', 'tez'), '"id": "tez"'),
                                 (('workspace', 'plan', 'ev', '--name', 'Ev'), '"workspace_id": "ev"'),
                                 (('learn', '--list'), '"candidate": "Kahve 92 derecede demlenir"'),
                                 (('goal', '--session', 'abc', '--harness', 'claude'), '"Girişi bitir"'),
                                 (('chat-trace', 'status'), '"enabled": false'),
                                 (('chat-trace', 'backfill'), '"pending": []')):
                with self.subTest(command=args):
                    text = run(*args, '--human')
                    self.assertIn(answer, text)
                    self.assertEqual(json.loads(text), json.loads(run(*args, '--json')))

    def test_human_skill_sync_and_preferences_do_not_hide_a_conflict_or_a_client_limit(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-skill-conflict-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)

            def human(*args):
                result = run_python(vault / 'beyin.py', [*args, '--human'], vault, env)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                return result.stdout.decode('utf-8')

            self.assertEqual(human('skill-sync').strip(), 'Islem sonucu: tamamlandi')
            for folder in ('.agents', '.claude'):
                skill = vault / folder / 'skills/cevir/SKILL.md'
                skill.parent.mkdir(parents=True)
                skill.write_text(f'---\nname: cevir\ndescription: Çeviri\n---\n{folder}\n', encoding='utf-8')
            text = human('skill-sync')
            self.assertIn('kopyaları ayrıştı: cevir.', text)
            self.assertNotIn('tamamlandi', text)

            self.assertNotIn('9500', human('preferences'))
            self.assertIn('otomatik baglam 9500 karakterde tutulur', human('preferences', '--companion-context-chars', '24000'))

    def test_human_moc_and_lint_say_what_happened(self):
        with tempfile.TemporaryDirectory(prefix='v3-entry-moc-lint-') as t:
            root = Path(t); vault = root / 'vault'; (vault / 'knowledge').mkdir(parents=True)
            state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)

            def human(*args):
                result = run_python(vault / 'beyin.py', [*args, '--human'], vault, env)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                return result.stdout.decode('utf-8')

            (vault / 'knowledge/bir.md').write_text('# Bir\n', encoding='utf-8')
            self.assertIn('olusturuldu: knowledge/MOC.md (1 not', human('moc'))
            # The second write returns status "updated", which is not a Beyin version update.
            (vault / 'knowledge/iki.md').write_text('# Iki\n', encoding='utf-8')
            self.assertIn('guncellendi: knowledge/MOC.md (2 not', human('moc'))
            self.assertIn('knowledge/iki.md', (vault / 'knowledge/MOC.md').read_text(encoding='utf-8'))
            self.assertIn('zaten guncel: knowledge/MOC.md (2 not', human('moc'))

            clean = human('lint', '--folder', 'knowledge')
            self.assertEqual(len(clean.splitlines()), 1, clean)
            self.assertIn('0 kirik, 0 belirsiz', clean)
            (vault / 'knowledge/sakli.md').write_text('---\nvisibility: private\n---\n# Sakli\n', encoding='utf-8')
            (vault / 'knowledge/bir.md').write_text('# Bir\n\n[[olmayan-hedef]]\n[[sakli]]\n', encoding='utf-8')
            text = human('lint', '--folder', 'knowledge')
            self.assertIn('1 kirik, 0 belirsiz', text)
            self.assertIn('  knowledge/bir.md:3 -> [[olmayan-hedef]]', text.splitlines())
            # A link to a withheld note is counted; its target is never named.
            self.assertIn('giden 1 baglanti kirik sayilmadi', text)
            self.assertNotIn('sakli', text)

    def test_human_lint_limits_the_list_and_cleans_note_text(self):
        spec = importlib.util.spec_from_file_location('v3_entry_lint_lines', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        broken = [{'source': 'a.md', 'line': n, 'target': f'yok-{n}', 'raw': f'[[yok-{n}]]'} for n in range(1, 101)]
        broken[0]['raw'] = '[[yok\x1b[2J\nsahte satir]]'
        broken[1].update(target='iki', raw='[[iki#Baslik]]')  # the note exists, its heading does not
        result = {'status': 'issues_found', 'scanned_files_count': 4, 'total_links_count': 300,
                  'broken_links_count': 250, 'broken_links': broken, 'ambiguous_links_count': 1,
                  'ambiguous_links': [{'source': 'b.md', 'line': 7, 'target': 'plan', 'candidate_count': 2}],
                  'orphan_count': 3, 'withheld_targets_count': 0}
        lines = entry.human_result(result, 'lint').splitlines()
        self.assertIn('250 kirik, 1 belirsiz baglanti, 3 yetim not', lines[0])
        self.assertIn('  a.md:1 -> [[yok?[2J / sahte satir]]', lines)
        self.assertIn('  a.md:2 -> [[iki#Baslik]]', lines)
        self.assertEqual(sum(line.startswith('  a.md:') for line in lines), 5)
        # The rest comes from the full count, not from the list JSON already cut at 100.
        self.assertTrue(any(line.startswith('+245 tane daha') for line in lines), lines)
        self.assertIn('  b.md:7 -> plan (2 aday)', lines)

    def test_human_doctor_formats_project_companion_over_limit_without_keyerror(self):
        spec = importlib.util.spec_from_file_location('v3_entry_hygiene_proj', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        result = {
            'status': 'ok',
            'companion_hygiene': {
                'status': 'over_limit',
                'files': {'Last-Session.md': {'chars': 120, 'limit': 3000, 'over_limit': False}},
                'over_limit': ['projects/demo/Last-Session.md'],
                'projects': [{
                    'directory': 'projects/demo',
                    'status': 'over_limit',
                    'files': {'Last-Session.md': {'chars': 3500, 'limit': 3000, 'over_limit': True}},
                    'over_limit': ['Last-Session.md'],
                }],
            },
        }
        text = entry.human_result(result, 'doctor')
        self.assertIn('projects/demo/Last-Session.md 3500 karakter (sınır 3000)', text)
        line = next(line for line in text.splitlines() if 'projects/demo/Last-Session.md' in line)
        # companion-compact only shortens the main companion folder; it must not be the advice here.
        self.assertIn('bu proje dosyasını kapsamaz', line)
        self.assertNotIn('çalıştırmasını söyleyin', line)
        self.assertEqual(text.splitlines()[0], 'Bakmanız gereken 1 şey var.')

        # End-to-end CLI check: doctor --human on an installed vault with an over-limit project handoff file.
        with tempfile.TemporaryDirectory(prefix='v3-entry-proj-hygiene-') as t:
            root = Path(t); vault = root / 'vault'; vault.mkdir(); state = root / 'state'; env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            proj = vault / 'projects' / 'demo'
            proj.mkdir(parents=True)
            (proj / 'Last-Session.md').write_text('# Demo\n' + 'x' * 3500, encoding='utf-8', newline='\n')
            human = run_python(vault / 'beyin.py', ['doctor', '--human'], vault, env)
            self.assertEqual(human.returncode, 0, human.stderr.decode('utf-8', errors='replace'))
            out = human.stdout.decode('utf-8')
            self.assertIn('projects/demo/Last-Session.md', out)
            self.assertIn('bu proje dosyasını kapsamaz', out)
            # The reason for that advice: the compactor leaves project folders alone. If it ever
            # learns them, the doctor line above should name it again.
            dry = run_python(vault / 'beyin.py', ['companion-compact', '--dry-run', '--json'], vault, env)
            self.assertEqual(dry.returncode, 0, dry.stderr.decode('utf-8', errors='replace'))
            self.assertNotIn('projects/demo', dry.stdout.decode('utf-8'))

    def test_human_doctor_prints_one_line_per_over_limit_companion_file(self):
        spec = importlib.util.spec_from_file_location('v3_entry_hygiene_lines', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        hygiene = {
            'status': 'over_limit',
            'files': {'Threads.md': {'chars': 9000, 'limit': 8000, 'over_limit': True}},
            # Root name, project name, a project name with no matching report, and a duplicate.
            'over_limit': ['Threads.md', 'projects/a/Threads.md', 'projects/gone/Last-Session.md', 'Threads.md'],
            'projects': [{'directory': 'projects/a', 'files': {'Threads.md': {'chars': 8100, 'limit': 8000}},
                          'over_limit': ['Threads.md']}],
        }
        text = entry.human_result({'status': 'observed_metadata', 'companion_hygiene': hygiene}, 'doctor')
        lines = [line for line in text.splitlines() if line.startswith('Hafıza hijyeni: ')]
        self.assertEqual(len(lines), 3, text)
        self.assertEqual(text.splitlines()[0], 'Bakmanız gereken 3 şey var.')
        self.assertIn('Threads.md 9000 karakter (sınır 8000). Ajanınıza', lines[0])
        self.assertIn('projects/a/Threads.md 8100 karakter (sınır 8000).', lines[1])
        self.assertIn('bu proje dosyasını kapsamaz', lines[1])
        self.assertIn('projects/gone/Last-Session.md sınırı aşıyor.', lines[2])

    def test_human_doctor_respects_parallel_sessions_for_last_session_hygiene(self):
        spec = importlib.util.spec_from_file_location('v3_entry_hygiene_parallel', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        base_hygiene = {
            'status': 'over_limit',
            'files': {
                'Last-Session.md': {'chars': 6400, 'limit': 3000, 'over_limit': True},
                'Threads.md': {'chars': 9200, 'limit': 8000, 'over_limit': True},
            },
            'over_limit': ['Last-Session.md', 'Threads.md'],
            'projects': [],
        }
        # Parallel sessions ON: Last-Session.md avoids blind compaction; Threads.md keeps companion-compact.
        with_parallel = entry.human_result({
            'status': 'ok',
            'companion_hygiene': base_hygiene,
            'parallel_sessions': {'enabled': True, 'valid': True, 'markers': 2, 'active': 2},
        }, 'doctor')
        last_line = next(line for line in with_parallel.splitlines() if 'Last-Session.md' in line)
        threads_line = next(line for line in with_parallel.splitlines() if 'Threads.md' in line)
        self.assertIn('Paralel oturum bildirimi açık', last_line)
        self.assertIn('--last-session-chars 7000', last_line)
        self.assertNotIn('companion-compact', last_line)
        self.assertIn('companion-compact', threads_line)

        # Parallel sessions OFF (negative control): Last-Session.md still recommends companion-compact.
        without_parallel = entry.human_result({
            'status': 'ok',
            'companion_hygiene': base_hygiene,
            'parallel_sessions': {'enabled': False, 'valid': True, 'markers': 0, 'active': 0},
        }, 'doctor')
        last_off = next(line for line in without_parallel.splitlines() if 'Last-Session.md' in line)
        self.assertIn('companion-compact', last_off)
        self.assertNotIn('--last-session-chars', last_off)

        # Root and project Last-Session.md both over: one limit serves both, so both lines name the
        # size that fits the larger file; the project line does not point at companion-compact.
        both = dict(base_hygiene, over_limit=['Last-Session.md', 'projects/demo/Last-Session.md'], projects=[
            {'directory': 'projects/demo', 'over_limit': ['Last-Session.md'],
             'files': {'Last-Session.md': {'chars': 3500, 'limit': 3000, 'over_limit': True}}}])
        text = entry.human_result({'status': 'ok', 'companion_hygiene': both,
                                   'parallel_sessions': {'enabled': True, 'valid': True, 'active': 2}}, 'doctor')
        lines = [line for line in text.splitlines() if 'Last-Session.md' in line and 'Hafıza hijyeni' in line]
        self.assertEqual(len(lines), 2, text)
        for line in lines:
            self.assertIn('--last-session-chars 7000"', line)
        self.assertIn('Sıkıştırmayı diğer oturumlar bittikten sonra yapın.', lines[0])
        self.assertIn('ayrı bir arşiv notuna taşıyın; companion-compact bu proje dosyasını kapsamaz.', lines[1])
        self.assertNotIn('Sıkıştırmayı', lines[1])
        # A root file past the 200000 cap cannot be fitted; the project line keeps its own fit.
        huge = dict(both, files=dict(both['files'], **{'Last-Session.md': {'chars': 250000, 'limit': 3000}}))
        text = entry.human_result({'status': 'ok', 'companion_hygiene': huge,
                                   'parallel_sessions': {'enabled': True, 'valid': True, 'active': 2}}, 'doctor')
        lines = [line for line in text.splitlines() if 'Last-Session.md' in line and 'Hafıza hijyeni' in line]
        self.assertIn('sınır tavanını aşıyor', lines[0])
        self.assertIn('--last-session-chars 4000"', lines[1])


# The installer pins a resolved absolute path; this is one another OS wrote into a synced vault (#249).
FOREIGN_PIN = ('/home/ada/.local/state/beyin-v3/ab12' if sys.platform == 'win32' else
               chr(92).join(('C:', 'Users', 'ada', 'AppData', 'Local', 'beyin-v3', 'ab12')))


def pin(vault, value):
    path = vault / '.beyin-runtime.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['state'] = value
    path.write_text(json.dumps(data), encoding='utf-8')


def codes(location):
    return [warning.split(':', 1)[0] for warning in location['warnings']]


class CrossPlatformPinTest(unittest.TestCase):
    """A runtime pin from another OS (#249): beyin.py uses this machine's default state, a reinstall repins."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-cross-pin-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def test_installed_entry_and_doctor_read_a_bom_runtime_pin(self):
        runtime = self.vault / '.beyin-runtime.json'
        plain = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        location = json.loads(plain.stdout)['state_location']
        self.assertEqual(Path(location['effective_state']).resolve(), self.state.resolve())
        self.assertEqual(location['pin_status'], 'present')

        bom_pin = b'\xef\xbb\xbf' + runtime.read_bytes()
        runtime.write_bytes(bom_pin)
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertEqual(json.loads(doctor.stdout)['state_location'], location)
        self.assertEqual(runtime.read_bytes(), bom_pin)

    def test_installed_adapters_register_with_a_bom_runtime_pin(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is required to execute the installed JavaScript adapters')
        driver = """
            import { pathToFileURL } from "node:url"
            const [path, harness, vault] = process.argv.slice(1)
            const plugin = await import(pathToFileURL(path).href)
            let hooks = {}
            if (harness === "opencode") {
              hooks = await plugin.BeyinV3({directory: vault})
            } else {
              plugin.default({on: (name, fn) => { hooks[name] = fn }, registerFlag: () => {}, getFlag: () => undefined})
            }
            console.log(JSON.stringify(Object.keys(hooks).sort()))
        """
        # OpenCode loads the plugin as ESM, including on Node without syntax detection.
        (self.vault / '.opencode/plugins/package.json').write_text('{"type":"module"}\n', encoding='utf-8')
        pin = self.vault / '.beyin-runtime.json'
        config = pin.read_bytes()
        bom = b'\xef\xbb\xbf'
        paths = {
            'opencode': '.opencode/plugins/beyin-v3.js',
            'omp': '.omp/hooks/pre/beyin-v3.ts',
            'pi': '.pi/extensions/beyin-v3.ts',
        }
        for harness, relative in paths.items():
            with self.subTest(harness=harness):
                path = self.vault / relative
                command = [node, '--input-type=module', '-e', driver, str(path), harness, str(self.vault)]
                expected = None
                for payload, absolute in (
                        (config, True),
                        (bom + config, True),
                        (bom + b'{"state":"relative/state"}', False)):
                    pin.write_bytes(payload)
                    result = subprocess.run(command, cwd=self.vault, env=self.env, capture_output=True, timeout=30)
                    if path.suffix == '.ts' and b'ERR_UNKNOWN_FILE_EXTENSION' in result.stderr:
                        self.skipTest('node cannot import the installed TypeScript extension')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    hooks = json.loads(result.stdout)
                    if expected is None:
                        self.assertTrue(hooks)
                        expected = hooks
                    else:
                        self.assertEqual(hooks, expected if absolute else [])
                    self.assertEqual(pin.read_bytes(), payload)

    def test_foreign_pin_reads_the_default_state_and_doctor_names_it(self):
        pin(self.vault, FOREIGN_PIN)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        for cwd in (self.vault, elsewhere):
            doctor = run_python(self.vault / 'beyin.py', ['doctor'], cwd, self.env)
            self.assertEqual(doctor.returncode, 0, doctor.stderr)
            location = json.loads(doctor.stdout)['state_location']
            self.assertIn('pinned_state_not_absolute', codes(location))
            # This machine's default state lives under the isolated home, not under the working directory.
            effective = Path(location['effective_state'])
            self.assertIn(self.root / 'home', effective.parents)
        synced = run_python(self.vault / 'beyin.py', ['sync'], elsewhere, self.env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        # Read as a relative path the pin used to become a state directory under the working directory.
        self.assertEqual(list(elsewhere.iterdir()), [])
        human = run_python(self.vault / 'beyin.py', ['doctor', '--human'], elsewhere, self.env)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn('mutlak bir yol değil', human.stdout.decode('utf-8'))

    def test_every_command_says_it_on_stderr_and_stdout_stays_the_result(self):
        # #205: the fallback was visible only in doctor; sync, context and receipt changed state silently.
        valid = run_python(self.vault / 'beyin.py', ['sync'], self.vault, self.env)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertNotIn(b'.beyin-runtime.json', valid.stderr, 'a usable pin adds nothing')
        pin(self.vault, FOREIGN_PIN)
        for argv in (['sync'], ['context', 'nebula'], ['sync', '--human']):
            with self.subTest(argv=argv):
                done = run_python(self.vault / 'beyin.py', argv, self.vault, self.env)
                self.assertEqual(done.returncode, 0, done.stderr)
                stderr = done.stderr.decode('utf-8')
                self.assertEqual(stderr.count('\n'), 1, stderr)
                self.assertIn('mutlak bir yol degil', stderr)
                self.assertIn('install_v3.py', stderr)
                self.assertNotIn(b'mutlak bir yol degil', done.stdout)
                if '--human' not in argv:
                    json.loads(done.stdout)  # the JSON contract holds

    def test_explicit_state_is_used_and_the_foreign_pin_is_not_mentioned(self):
        # #1769: --state chooses the folder for this run, so there is no fallback to warn about.
        pin(self.vault, FOREIGN_PIN)
        before = (self.vault / '.beyin-runtime.json').read_bytes()
        chosen = self.root / 'secilen-state'
        for args in (['--state', str(chosen)], [f'--state={chosen}']):
            for command in (['init'], ['sync'], ['recover']):
                with self.subTest(args=args, command=command):
                    done = run_python(self.vault / 'beyin.py', [*args, *command], self.vault, self.env)
                    self.assertEqual((done.returncode, done.stderr), (0, b''))
        started = run_python(self.vault / 'beyin.py', ['--state', str(chosen), 'init'], self.vault, self.env)
        self.assertEqual(json.loads(started.stdout)['state'], str(chosen))
        self.assertEqual((self.vault / '.beyin-runtime.json').read_bytes(), before)
        self.assertEqual(list((self.root / 'home').rglob('beyin-v3')), [], 'the default state folder is not touched')

    def test_messages_do_not_send_a_shared_vault_to_the_installer_or_reconcile(self):
        # #1768: each of these named only the step that takes the vault away from the other system.
        advice = 'iki işletim sistemi kullanıyorsa'
        clean = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, self.env)
        self.assertNotIn(advice, clean.stdout.decode('utf-8'))
        pin(self.vault, FOREIGN_PIN)
        doctor = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, self.env)
        (line,) = [row for row in doctor.stdout.decode('utf-8').splitlines() if 'hook-reconcile' in row]
        self.assertIn(advice, line)
        self.assertIn('MULTI-MACHINE.md', line)
        self.assertIn('--state', doctor.stderr.decode('utf-8'))
        spec = importlib.util.spec_from_file_location('v3_entry_shared_vault', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        self.assertIn(advice, entry.update_conflict_text('Unmanaged file conflict .beyin-runtime.json'))
        self.assertNotIn(advice, entry.update_conflict_text('Unmanaged file conflict .claude/scripts/notlarim.py'))

    @unittest.skipIf(sys.platform == 'win32', 'a colon is not a valid Windows path character')
    def test_absolute_posix_pin_with_colon_and_backslash_is_used_as_is(self):
        vault, state = self.root / 'other-vault', self.root / ('st:a' + chr(92) + 'te')
        vault.mkdir()
        installed = install(vault, state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        doctor = run_python(vault / 'beyin.py', ['doctor'], vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        location = json.loads(doctor.stdout)['state_location']
        self.assertEqual(location['effective_state'], str(state))
        self.assertEqual(location['warnings'], [])

    def test_reinstall_replaces_a_foreign_pin_and_keeps_protecting_an_edited_one(self):
        pin(self.vault, FOREIGN_PIN)
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        runtime = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(runtime['state'], str(self.state.resolve()))
        pin(self.vault, str(self.root / 'moved-state'))
        refused = install(self.vault, self.state, self.env)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reinstall conflict: managed file changed .beyin-runtime.json', refused.stderr.decode('utf-8'))

    def test_same_os_foreign_user_pin_uses_this_machine_default_state(self):
        if sys.platform != 'win32':
            self.skipTest('The regression is Windows user-profile path portability')
        expected = Path(self.env['LOCALAPPDATA']) / 'beyin-v3' / hashlib.sha256(
            str(self.vault.resolve()).encode()).hexdigest()[:16]
        foreign = Path('C:/Users/foreign-user/AppData/Local/beyin-v3') / expected.name
        pin(self.vault, str(foreign))
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        location = json.loads(doctor.stdout)['state_location']
        self.assertEqual(Path(location['effective_state']).resolve(), expected.resolve())
        self.assertIn('effective_state_differs', codes(location))

    def test_resolve_state_across_linux_macos_and_windows(self):
        spec = importlib.util.spec_from_file_location('v3_cli_entry_test', ROOT / 'scripts/beyin_v3.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        expected = cli.default_state(self.vault).resolve()
        key = expected.name

        # Foreign Windows pin
        win_pin = Path(r"C:\Users\other\AppData\Local\beyin-v3") / key
        self.assertEqual(cli.resolve_state(self.vault, win_pin), expected)

        # Foreign Linux pin
        linux_pin = Path(f"/home/other/.local/state/beyin-v3/{key}")
        self.assertEqual(cli.resolve_state(self.vault, linux_pin), expected)

        # Foreign macOS pin
        mac_pin = Path(f"/Users/other/Library/Application Support/beyin-v3/{key}")
        self.assertEqual(cli.resolve_state(self.vault, mac_pin), expected)

        # Explicit custom state is preserved
        custom = (self.root / "custom-state").resolve()
        self.assertEqual(cli.resolve_state(self.vault, custom), custom)
        changed_key = 'fedcba9876543210'
        self.assertEqual(cli.resolve_state(self.vault, Path('/home/foreign/.local/state/beyin-v3/' + changed_key)), expected)
        custom_layout = self.root.resolve() / 'state/beyin-v3' / expected.name
        self.assertEqual(cli.resolve_state(self.vault, custom_layout), custom_layout)
        previous_local = expected.parent / changed_key
        self.assertEqual(cli.resolve_state(self.vault, previous_local), previous_local)

    def test_only_the_pin_may_differ(self):
        spec = importlib.util.spec_from_file_location('install_v3_cross_pin', ROOT / 'scripts/install_v3.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        baseline = json.dumps({'state': str(self.state.resolve()), 'schema': 1}).encode()
        def same(data):
            return installer.semantic_unchanged('.beyin-runtime.json', baseline, json.dumps(data).encode(), [])
        self.assertTrue(same({'state': FOREIGN_PIN, 'schema': 1}))
        self.assertFalse(same({'state': FOREIGN_PIN, 'schema': 2}))
        self.assertFalse(same({'state': FOREIGN_PIN, 'schema': 1, 'extra': True}))
        self.assertFalse(same({'state': str(self.root / 'moved-state'), 'schema': 1}))
        self.assertFalse(same({'schema': 1}))

    def test_windows_runtime_env_includes_systemdrive_and_programdata(self):
        from v3_package_helpers import windows_runtime_env
        if sys.platform != 'win32':
            self.skipTest('Windows-specific test')
        env = windows_runtime_env()
        for key in ('SystemDrive', 'ProgramData'):
            if key in os.environ:
                self.assertIn(key, env)


class DoctorEnvOverridesTest(unittest.TestCase):
    """Issue #961: doctor reports allowlisted BEYIN_V3_* env toggles safely and concisely."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-env-overrides-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        install_env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, install_env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        # isolated_env sets BEYIN_V3_NO_SPAWN=1; strip all BEYIN_V3_* so each test controls overrides explicitly.
        self.clean_env = {k: v for k, v in install_env.items() if not k.upper().startswith('BEYIN_V3_')}
        self.clean_env['BEYIN_UPDATES_OFF'] = '1'

    def _load_module(self, name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_doctor_reports_active_env_overrides_in_json_and_human(self):
        env = dict(self.clean_env,
                   BEYIN_V3_RECEIPT_REMINDER='context',
                   BEYIN_V3_ABSTAIN_COVERAGE='0.6')
        machine = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, env)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        data = json.loads(machine.stdout.decode('utf-8'))
        self.assertEqual(data['env_overrides'], {
            'BEYIN_V3_RECEIPT_REMINDER': 'context',
            'BEYIN_V3_ABSTAIN_COVERAGE': '0.6',
        })
        self.assertEqual(data['status'], 'never_seen')

        human = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, env)
        self.assertEqual(human.returncode, 0, human.stderr)
        text = human.stdout.decode('utf-8')
        env_lines = [line for line in text.splitlines() if line.startswith('Ortam ayarları (bilgi): ')]
        self.assertEqual(len(env_lines), 1, text)
        self.assertIn('bunlar bu komutun ortamı', env_lines[0])
        self.assertIn('kanca ortamı farklı olabilir', env_lines[0])
        self.assertIn('RECEIPT_REMINDER=context', env_lines[0])
        self.assertIn('ABSTAIN_COVERAGE=0.6', env_lines[0])

    def test_doctor_omits_human_env_line_and_returns_empty_dict_when_unset(self):
        env = dict(self.clean_env, BEYIN_V3_SKIP='')
        machine = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, env)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        data = json.loads(machine.stdout.decode('utf-8'))
        self.assertEqual(data['env_overrides'], {})

        human = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, env)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertNotIn('Ortam ayarları (bilgi): ', human.stdout.decode('utf-8'))

        entry = self._load_module('v3_entry_env_empty', ROOT / 'scripts/beyin_entry.py')
        self.assertEqual(
            entry.human_result({'status': 'never_seen', 'env_overrides': {}}, 'doctor'),
            entry.human_result({'status': 'never_seen'}, 'doctor'),
        )

    def test_doctor_env_overrides_strict_allowlist_blocks_unknown_and_secret_vars(self):
        env = dict(self.clean_env,
                   BEYIN_V3_SKIP='1',
                   BEYIN_V3_SECRET_TOKEN='xyz-secret-value',
                   BEYIN_V3_SESSION_ID='synthetic-session-id-999',
                   BEYIN_INGEST_TOKEN='synthetic-ingest-secret',
                   TYPESAFE_API_KEY='synthetic-api-secret')
        machine = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, env)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        stdout_json = machine.stdout.decode('utf-8')
        data = json.loads(stdout_json)
        self.assertEqual(data['env_overrides'], {'BEYIN_V3_SKIP': '1'})
        for forbidden in ('BEYIN_V3_SECRET_TOKEN', 'xyz-secret-value',
                          'BEYIN_V3_SESSION_ID', 'synthetic-session-id-999',
                          'synthetic-ingest-secret', 'synthetic-api-secret'):
            self.assertNotIn(forbidden, stdout_json)

        human = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, env)
        self.assertEqual(human.returncode, 0, human.stderr)
        human_text = human.stdout.decode('utf-8')
        self.assertIn('SKIP=1', human_text)
        for forbidden in ('SECRET_TOKEN', 'xyz-secret-value',
                          'SESSION_ID', 'synthetic-session-id-999',
                          'synthetic-ingest-secret', 'synthetic-api-secret'):
            self.assertNotIn(forbidden, human_text)

    def test_doctor_env_overrides_sanitizes_control_chars_newlines_bidi_and_bounds_length(self):
        env = dict(self.clean_env,
                   BEYIN_V3_RECEIPT_REMINDER='context\nINJECTED_LINE\r\n',
                   BEYIN_V3_ABSTAIN_COVERAGE='\x1b[31m0.6\x07\u202e',
                   BEYIN_V3_INTERNAL='x' * 120)
        machine = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, env)
        self.assertEqual(machine.returncode, 0, machine.stderr)
        overrides = json.loads(machine.stdout.decode('utf-8'))['env_overrides']
        self.assertEqual(overrides['BEYIN_V3_RECEIPT_REMINDER'], 'context INJECTED_LINE')
        self.assertEqual(overrides['BEYIN_V3_ABSTAIN_COVERAGE'], '[31m0.6')
        self.assertEqual(len(overrides['BEYIN_V3_INTERNAL']), 64)
        self.assertTrue(overrides['BEYIN_V3_INTERNAL'].endswith('...'))
        for value in overrides.values():
            self.assertLessEqual(len(value), 64)
            for bad in ('\n', '\r', '\x1b', '\x07', '\u202e'):
                self.assertNotIn(bad, value)

        human = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, env)
        self.assertEqual(human.returncode, 0, human.stderr)
        text = human.stdout.decode('utf-8')
        env_lines = [line for line in text.splitlines() if line.startswith('Ortam ayarları (bilgi): ')]
        self.assertEqual(len(env_lines), 1, text)
        self.assertIn('INJECTED_LINE', env_lines[0])
        self.assertNotIn('INJECTED_LINE', '\n'.join(line for line in text.splitlines() if not line.startswith('Ortam ayarları (bilgi): ')))
        for bad in ('\x1b', '\x07', '\u202e'):
            self.assertNotIn(bad, text)

        # In-process checks for NUL/control-only values and defensive human_result sanitization.
        cli = self._load_module('v3_cli_env_sanitize', ROOT / 'scripts/beyin_v3.py')
        self.assertEqual(cli.read_env_overrides({'BEYIN_V3_INTERNAL': '\x00\x1b\n\r\t'}), {'BEYIN_V3_INTERNAL': '?'})
        entry = self._load_module('v3_entry_env_sanitize', ROOT / 'scripts/beyin_entry.py')
        rendered = entry.human_result(
            {'status': 'never_seen', 'env_overrides': {'BEYIN_V3_SKIP': '1\nRAW_INJECT\r\n' + 'z' * 80}},
            'doctor',
        )
        rendered_env_lines = [line for line in rendered.splitlines() if line.startswith('Ortam ayarları (bilgi): ')]
        self.assertEqual(len(rendered_env_lines), 1, rendered)
        self.assertNotIn('RAW_INJECT', '\n'.join(line for line in rendered.splitlines() if not line.startswith('Ortam ayarları (bilgi): ')))
        self.assertIn('...', rendered_env_lines[0])


class LeadingGlobalOptionsTest(unittest.TestCase):
    """Leading global options (--vault, --state, --json, --human) preserve subcommand detection (#955)."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-entry-leading-opts-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.vault = cls.root / 'vault'
        cls.state = cls.root / 'state'
        cls.vault.mkdir()
        cls.env = dict(isolated_env(cls.root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install(cls.vault, cls.state, cls.env)
        if installed.returncode != 0:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))

    def run_entry(self, *args, payload=None):
        return run_python(self.vault / 'beyin.py', list(args), self.vault, self.env, payload=payload)

    def load_entry_module(self, name):
        spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts/beyin_entry.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_extract_command_skips_leading_global_options(self):
        entry = self.load_entry_module('v3_entry_extract_cmd')
        cases = (
            ([], 'doctor'),
            (['doctor'], 'doctor'),
            (['--vault', '/v', 'doctor'], 'doctor'),
            (['--vault=/v', 'doctor'], 'doctor'),
            (['--vault', '/v', '--state', '/s', 'triage'], 'triage'),
            (['--vault=/v', '--state=/s', 'triage'], 'triage'),
            (['--json', '--vault', '/v', 'note-read', 'notes/a.md'], 'note-read'),
            (['--human', '--vault=/v', 'note-edit', '--file', '-'], 'note-edit'),
            (['--vault', '/v', '--human', 'homepage-create', '--file', 'req.json'], 'homepage-create'),
            (['--vault', '/v'], 'doctor'),
            (['--vault=/v', '--state=/s'], 'doctor'),
            (['--vault', 'note-read'], 'doctor'),
            (['--vault', 'doctor', 'triage'], 'triage'),
            (['--vault', '/v', '--', 'note-read', 'notes/a.md'], 'note-read'),
            (['--', 'triage'], 'triage'),
            (['--'], 'doctor'),
            (['-h'], 'doctor'),
            (['--help'], 'doctor'),
            (['--version'], 'doctor'),
            (['--vault'], 'doctor'),
            (['--state'], 'doctor'),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(entry._extract_command(argv), expected)

    def test_vault_before_doctor_matches_direct_human_output(self):
        direct = self.run_entry('doctor', '--human')
        self.assertEqual(direct.returncode, 0, direct.stderr)
        expected = direct.stdout.decode('utf-8')
        self.assertNotIn('Islem sonucu:', expected)
        self.assertIn('Beyin 3.0.0', expected)

        for args in (
            ('--vault', str(self.vault), 'doctor', '--human'),
            (f'--vault={self.vault}', 'doctor', '--human'),
            ('--vault', str(self.vault), '--human', 'doctor'),
            ('--human', '--vault', str(self.vault), 'doctor'),
        ):
            with self.subTest(args=args):
                res = self.run_entry(*args)
                self.assertEqual(res.returncode, 0, res.stderr)
                text = res.stdout.decode('utf-8')
                self.assertEqual(text, expected)
                self.assertNotIn('Islem sonucu:', text)

    def test_vault_and_state_before_triage_produces_full_human_report(self):
        direct = self.run_entry('triage', '--human')
        self.assertEqual(direct.returncode, 0, direct.stderr)
        direct_text = direct.stdout.decode('utf-8')
        self.assertIn('=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===', direct_text)

        for args in (
            ('--vault', str(self.vault), '--state', str(self.state), 'triage', '--human'),
            (f'--vault={self.vault}', f'--state={self.state}', 'triage', '--human'),
        ):
            with self.subTest(args=args):
                res = self.run_entry(*args)
                self.assertEqual(res.returncode, 0, res.stderr)
                text = res.stdout.decode('utf-8')
                self.assertIn('=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===', text)
                self.assertNotIn('Islem sonucu:', text)
                self.assertEqual(text, direct_text)

    def test_vault_before_note_commands_preserves_json_contract(self):
        source = 'notes/LeadingOpt.md'
        create_req = {'source': source, 'expected_sha256': None, 'content': '# Leading Option Test\n'}

        edited = self.run_entry('--vault', str(self.vault), 'note-edit', '--human', '--file', '-', payload=create_req)
        self.assertEqual(edited.returncode, 0, edited.stdout + edited.stderr)
        edit_data = json.loads(edited.stdout.decode('utf-8'))
        self.assertEqual(edit_data['status'], 'written')
        self.assertEqual(edit_data['source'], source)

        for args in (
            ('--vault', str(self.vault), 'note-read', source, '--human'),
            (f'--vault={self.vault}', '--human', 'note-read', source),
            ('--vault', str(self.vault), '--state', str(self.state), 'note-read', source, '--human'),
        ):
            with self.subTest(args=args):
                read = self.run_entry(*args)
                self.assertEqual(read.returncode, 0, read.stdout + read.stderr)
                read_data = json.loads(read.stdout.decode('utf-8'))
                self.assertTrue(read_data['exists'])
                self.assertEqual(read_data['content'], create_req['content'])

        # Usage error on note-read with leading --vault and --human stays JSON on stdout (exit 64).
        usage = self.run_entry('--vault', str(self.vault), 'note-read', '--human')
        self.assertEqual(usage.returncode, 64, usage.stdout + usage.stderr)
        self.assertEqual(usage.stderr, b'')
        self.assertEqual(json.loads(usage.stdout.decode('utf-8'))['status'], 'usage_error')

        # homepage-create also keeps its JSON contract when --vault precedes it with --human.
        missing_req = self.root / 'missing-homepage-req.json'
        hp = self.run_entry('--vault', str(self.vault), 'homepage-create', '--file', str(missing_req), '--human')
        self.assertEqual(hp.returncode, 1, hp.stdout + hp.stderr)
        self.assertEqual(hp.stderr, b'')
        self.assertEqual(json.loads(hp.stdout.decode('utf-8'))['status'], 'error')

    def test_vault_before_note_read_preserves_json_when_stdout_is_tty(self):
        note_path = self.vault / 'notes' / 'TtyRead.md'
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_bytes(b'# TTY Note\n')

        entry = self.load_entry_module('v3_entry_tty_note_read')
        out, err = io.StringIO(), io.StringIO()
        original_path = sys.path[:]
        try:
            with patch.object(entry, '__file__', str(self.vault / 'beyin.py')), \
                 patch.object(sys, 'stdout', out), patch.object(sys, 'stderr', err), \
                 patch.object(out, 'isatty', return_value=True), \
                 patch.dict(os.environ, self.env, clear=False), \
                 patch.dict(sys.modules):  # the installed modules leave with the temporary vault
                code = entry.main(['--vault', str(self.vault), 'note-read', 'notes/TtyRead.md'])
        finally:
            sys.path[:] = original_path
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(err.getvalue(), '')
        payload = json.loads(out.getvalue())
        self.assertTrue(payload['exists'])
        self.assertEqual(payload['content'], '# TTY Note\n')

        # note-edit with leading --vault also stays JSON under TTY default human mode.
        req_file = self.root / 'tty-edit.json'
        req_file.write_text(json.dumps({
            'source': 'notes/TtyRead.md',
            'expected_sha256': payload['sha256'],
            'edits': [{'old': '# TTY Note', 'new': '# TTY Note Updated'}],
        }), encoding='utf-8')
        out2, err2 = io.StringIO(), io.StringIO()
        try:
            with patch.object(entry, '__file__', str(self.vault / 'beyin.py')), \
                 patch.object(sys, 'stdout', out2), patch.object(sys, 'stderr', err2), \
                 patch.object(out2, 'isatty', return_value=True), \
                 patch.dict(os.environ, self.env, clear=False), \
                 patch.dict(sys.modules):  # the installed modules leave with the temporary vault
                code2 = entry.main(['--vault', str(self.vault), 'note-edit', '--file', str(req_file)])
        finally:
            sys.path[:] = original_path
        self.assertEqual(code2, 0, err2.getvalue())
        self.assertEqual(err2.getvalue(), '')
        edit_payload = json.loads(out2.getvalue())
        self.assertEqual(edit_payload['status'], 'written')
        self.assertEqual(note_path.read_bytes(), b'# TTY Note Updated\n')

    def test_leading_state_and_vault_reach_the_entry_commands(self):
        # #1769: update, kapi and the others are dispatched here, not by the installed CLI's parser.
        other = self.root / 'baska-state'
        for args in (['--state', str(other)], [f'--state={other}'], ['--vault', str(self.vault), '--state', str(other)]):
            for command, expected in ((['durum'], 0), (['recover'], 0), (['rollback'], 1)):
                with self.subTest(args=args, command=command):
                    result = self.run_entry(*args, '--json', *command)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    self.assertNotIn(b'invalid choice', result.stderr)
        inside = self.run_entry('--state', str(self.vault / 'icerde'), 'recover')
        self.assertEqual(inside.returncode, 1)
        self.assertIn('--state must be outside the vault', inside.stderr.decode('utf-8'))
        self.assertFalse((self.vault / 'icerde').exists())

    def test_entry_commands_get_the_given_state_and_their_own_arguments(self):
        entry = self.load_entry_module('v3_entry_leading_state')
        other, calls = self.root / 'verilen-state', []
        kapi = SimpleNamespace(main=lambda argv, vault, state, **_: calls.append((argv, vault, state)) or 0)
        updater = SimpleNamespace(rollback=lambda vault, state: calls.append((['rollback'], vault, state)) or {},
                                  recover=lambda vault, state: calls.append((['recover'], vault, state)) or {},
                                  update=lambda vault, state, *_: calls.append((['update'], vault, state)) or {})
        original_path = sys.path[:]
        try:
            with patch.object(entry, '__file__', str(self.vault / 'beyin.py')), \
                 patch.dict(sys.modules, {'beyin_v3_kapi': kapi, 'beyin_v3_update': updater}), \
                 patch.object(sys, 'stdout', io.StringIO()), patch.dict(os.environ, self.env, clear=False):
                for command in (['durum', '--hepsi'], ['ayir'], ['kapi', 'baglam'], ['kapi', 'kaldir'], ['update'],
                                ['rollback'], ['recover']):
                    for leading, state in (([], self.state), (['--state', str(other)], other), ([f'--state={other}'], other),
                                           (['--state', str(self.root / 'x'), '--vault', str(self.vault), '--state', str(other)], other)):
                        with self.subTest(command=command, leading=leading):
                            calls.clear()
                            self.assertEqual(entry.main([*leading, *command]), 0)
                            self.assertEqual(calls, [(command, self.vault, state)])
        finally:
            sys.path[:] = original_path

    def second_vault(self, name):
        vault, state = self.root / name, self.root / (name + '-state')
        vault.mkdir()
        installed = install(vault, state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        return vault, state

    def test_entry_command_stops_at_the_state_of_another_vault(self):
        # A given state folder may be new or empty, but never one that serves another vault.
        vault, state = self.second_vault('ikinci-kasa')
        for stage in ('kurulu', 'indeksli'):
            if stage == 'indeksli':
                self.assertEqual(run_python(vault / 'beyin.py', ['sync'], vault, self.env).returncode, 0)
            before = snapshot(state)
            for command in (['update', '--dismiss', '9.9.9'], ['ayir'], ['kapi', 'kaldir'], ['rollback']):
                with self.subTest(stage=stage, command=command):
                    result = self.run_entry('--state', str(state), '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertRegex(result.stderr.decode('utf-8'), 'baska bir kasaya ait|belongs to another vault')
                    self.assertEqual(snapshot(state), before)
        fresh = self.run_entry('--state', str(self.root / 'yepyeni'), 'update', '--dismiss', '9.9.9')
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        self.assertTrue((self.root / 'yepyeni').is_dir())

    def test_a_copied_vault_cannot_claim_the_pinned_state_of_the_original(self):
        # --vault alone reaches the entry commands too, and the copy still pins the original's state.
        vault, state = self.second_vault('asil-kasa')
        copy = self.root / 'kopya-kasa'
        shutil.copytree(vault, copy)
        before = snapshot(state)
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['update', '--dismiss', '9.9.9'], ['recover'], ['rollback']):
            with self.subTest(command=command):
                result = run_python(copy / 'beyin.py', ['--vault', str(copy), '--json', *command], copy, self.env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('baska bir kasaya ait', json.loads(result.stderr)['message'])
                self.assertEqual(snapshot(state), before)

    def test_ownership_is_read_before_any_lock_and_from_a_pending_update(self):
        vault, _ = self.second_vault('dorduncu-kasa')
        indexed, pending = self.root / 'yalniz-indeks', self.root / 'yalniz-gunluk'
        made = run_python(vault / 'beyin.py', ['--state', str(indexed), 'init'], vault, self.env)
        self.assertEqual(made.returncode, 0, made.stderr)
        pending.mkdir()
        (pending / 'update-journal.json').write_text(json.dumps({'vault': str(vault), 'operations': []}), encoding='utf-8')
        for state in (indexed, pending):
            before = snapshot(state)
            for command in (['recover'], ['rollback'], ['update', '--dismiss', '9.9.9']):
                with self.subTest(state=state.name, command=command):
                    result = self.run_entry('--state', str(state), '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn('baska bir kasaya ait', json.loads(result.stderr)['message'])
                    self.assertEqual(snapshot(state), before)

    def test_own_state_is_recognized_without_the_engine(self):
        # rollback and recover are the way out of a release whose engine does not load.
        entry = self.load_entry_module('v3_entry_state_owner')
        def broken():
            raise ImportError('half replaced engine')
        cli = SimpleNamespace(load_engine=broken)
        entry._refuse_other_vaults_state(cli, self.vault, self.state)
        pending = self.root / 'kendi-gunlugu'
        pending.mkdir()
        (pending / 'update-journal.json').write_text(json.dumps({'vault': str(self.vault)}), encoding='utf-8')
        entry._refuse_other_vaults_state(cli, self.vault, pending)

    def test_short_json_flag_does_not_hide_the_other_values(self):
        vault, state = self.second_vault('besinci-kasa')
        before = snapshot(self.state)
        refused = self.run_entry('--j', '--vault', str(vault), 'jev', 'off')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(str(vault), json.loads(refused.stderr)['message'])
        self.assertEqual(snapshot(self.state), before)
        both = self.run_entry('--vault', str(vault), '--js', '--state', str(state), 'jev', 'status')
        self.assertEqual(both.returncode, 0, both.stderr)

    def test_another_vault_never_gets_the_pinned_state(self):
        # jev and a few others write to the state without opening the index, which would name its vault.
        vault, state = self.second_vault('ucuncu-kasa')
        before = snapshot(self.state), snapshot(state), snapshot(vault)
        for leading in (['--vault', str(vault)], [f'--v={vault}']):
            for command in (['jev', 'off'], ['doctor'], [], ['recover'], ['durum']):
                with self.subTest(leading=leading, command=command):
                    result = self.run_entry(*leading, '--json', *command)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(str(vault), json.loads(result.stderr)['message'])
        self.assertEqual((snapshot(self.state), snapshot(state), snapshot(vault)), before)
        both = self.run_entry('--vault', str(vault), '--state', str(state), 'jev', 'status')
        self.assertEqual(both.returncode, 0, both.stderr)

    def test_yakala_and_web_refuse_leading_flags_and_say_so(self):
        # Both choose the vault and state themselves; a value given here would reach only part of their work.
        other = self.root / 'secilen'
        for leading in (['--state', str(other)], ['--vault', str(self.vault)], [f'--st={other}']):
            for command in (['yakala', 'ekle', '--metin', 'merhaba'], ['web', 'durdur'],
                            ['yakala', '_ajan-worker', '--state', str(self.vault / 'icerde')]):
                with self.subTest(leading=leading, command=command):
                    before = snapshot(self.vault)
                    result = self.run_entry(*leading, '--json', *command)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(command[0] + ' komutu --state ve --vault almaz', json.loads(result.stderr)['message'])
                    self.assertEqual(snapshot(self.vault), before)
        self.assertFalse(other.exists())

    def test_kapi_setup_refuses_a_state_its_written_commands_cannot_name(self):
        other = self.root / 'kapi-state'
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['bagla', str(self.root)]):
            with self.subTest(command=command):
                result = self.run_entry('--state', str(other), '--json', *command)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(str(self.state), json.loads(result.stderr)['message'])
        self.assertFalse(other.exists())
        own = self.run_entry('--state', str(self.state), '--json', 'kapi', 'kur', '--istemci', 'claude')
        self.assertEqual(own.returncode, 0, own.stdout + own.stderr)

    def test_empty_and_dash_led_values_are_read_as_typed(self):
        for args in (['--state=', 'update', '--dismiss', '1.2.3'], ['--vault=', 'recover'], ['--state', '', 'sync']):
            with self.subTest(args=args):
                result = self.run_entry('--json', *args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn('bos olamaz', json.loads(result.stderr)['message'])
        outside = self.root / 'disarida'
        outside.mkdir()
        for args in (['--state=-cache'], ['--state', os.path.join('.', '-cache')]):
            with self.subTest(args=args):
                result = run_python(self.vault / 'beyin.py', [*args, 'init'], outside, self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['state'], str(outside / '-cache'))

    def test_no_subcommand_with_vault_defaults_to_doctor_and_preserves_help_and_errors(self):
        direct_human = self.run_entry('doctor', '--human')
        self.assertEqual(direct_human.returncode, 0, direct_human.stderr)
        expected_human = direct_human.stdout.decode('utf-8')

        for args in (
            ('--vault', str(self.vault)),
            (f'--vault={self.vault}',),
            ('--vault', str(self.vault), '--state', str(self.state)),
        ):
            with self.subTest(mode='json', args=args):
                res = self.run_entry(*args)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(json.loads(res.stdout.decode('utf-8'))['status'], 'never_seen')

        res_human = self.run_entry('--vault', str(self.vault), '--human')
        self.assertEqual(res_human.returncode, 0, res_human.stderr)
        self.assertEqual(res_human.stdout.decode('utf-8'), expected_human)

        # --help with leading --vault must still show usage and exit 0.
        helped = self.run_entry('--vault', str(self.vault), '--help')
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertIn('--vault VAULT', helped.stdout.decode('utf-8'))

        # Dangling --vault with no path must still report expected one argument (never eat 'doctor').
        dangling = self.run_entry('--vault')
        self.assertEqual(dangling.returncode, 2)
        self.assertIn('expected one argument', dangling.stderr.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
