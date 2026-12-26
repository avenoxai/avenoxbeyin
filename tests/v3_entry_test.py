"""The installed beyin.py: what a person and a program get from it, in which folder it works, and for which vault."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, build_package, install, isolated_env, run_python, snapshot


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = load('v3_entry_subject', 'scripts/beyin_entry.py')


class InstalledCase(unittest.TestCase):
    """One installed vault for each test."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-entry-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()  # macOS reaches it through a link, and OpenBot refuses links
        self.home, self.env = self.root / 'home', isolated_env(self.root / 'home')
        self.vault, self.state = self.installed('vault', 'state')

    def installed(self, name, state):
        vault, state = self.root / name, self.root / state
        vault.mkdir()
        done = install(vault, state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return vault, state

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def beyin(self, *args, code=0, process=False, vault=None, cwd=None, env=None, payload=None, prepare=None):
        """beyin.py in this process, or in one of its own; its output as text."""
        vault = vault or self.vault
        script, cwd, env = vault / 'beyin.py', cwd or vault, env or self.env
        if process:
            done = as_text(run_python(script, args, cwd, env, payload))
        else:
            done = as_text(run_here(script, args, cwd, env, payload, prepare))
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done

    def pin(self, value):
        path = self.vault / '.beyin-runtime.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), state=value)), encoding='utf-8')


class EntryPresentationTest(InstalledCase):
    def test_human_doctor_and_machine_doctor_report_unverified_install(self):
        self.assertEqual(json.loads(self.beyin('doctor', process=True).stdout)['status'], 'never_seen')
        text = self.beyin('doctor', '--human', process=True).stdout
        self.assertIn('3.0.0', text)
        self.assertIn('oturum', text.lower())
        self.assertNotIn('"hook-health.json"', text)
        self.assertNotIn(str(self.state), text)

    def test_version_flag_prints_the_installed_version_without_opening_state(self):
        stamp = self.vault / '.beyin-version'
        shutil.rmtree(self.state)  # nothing may be read from or created in the state folder
        self.assertEqual(self.beyin('--version', process=True).stdout, 'Beyin 3.0.0\n')
        self.assertEqual(json.loads(self.beyin('--version', '--json').stdout), {'version': '3.0.0'})
        self.assertFalse(self.state.exists())
        stamp.unlink()
        missing = self.beyin('--version', code=1)
        self.assertEqual(missing.stdout, '')
        self.assertIn('bilinmiyor', missing.stderr)

    def test_version_flag_reports_a_damaged_stamp_as_unknown(self):
        legacy = dict(self.env, PYTHONIOENCODING='cp1252')  # a redirected Windows console
        stamps = {'bom': b'\xef\xbb\xbf3.22.0\n', 'second line': '3.22.0\nişaret\n'.encode('utf-8'),
                  'escape': b'3.22.0\x1b[31m\n', 'not a version': b'latest\n', 'prerelease': b'3.22.0-rc1\n',
                  'non-ascii digits': '٣.٢٢.٠\n'.encode('utf-8')}
        for name, stamp in stamps.items():
            (self.vault / '.beyin-version').write_bytes(stamp)
            run = run_python if name in ('second line', 'non-ascii digits') else run_here
            for args in (['--version'], ['--version', '--json']):
                with self.subTest(stamp=name, args=args):
                    done = run(self.vault / 'beyin.py', args, self.vault, legacy)
                    self.assertEqual((done.returncode, done.stdout), (1, b''), done.stderr)
                    self.assertNotIn(b'Traceback', done.stderr)
                    self.assertIn(b'bilinmiyor', done.stderr)
                    if '--json' in args:
                        self.assertEqual(json.loads(done.stderr)['error'], 'VersionUnknown')

    def test_human_mode_prints_unshaped_results_and_shows_usage_errors(self):
        self.note('Synthetic.md', '# Synthetic\n\nQuartz shape canary.\n')
        found = json.loads(self.beyin('context', 'Quartz shape canary', '--json', process=True).stdout)
        record = next(r['id'] for r in found['records'] if r['source'] == 'Synthetic.md')
        # history returns a list, which human_result cannot shape: it prints as JSON.
        human = self.beyin('history', record, '--human', process=True)
        self.assertEqual(json.loads(human.stdout)[0]['record_id'], record)
        usage = self.beyin('receipt', '--event-id', 'x', '--human', code=2)
        self.assertIn('--summary or --summary-file is required', usage.stderr)

    def test_human_mode_keeps_the_lists_and_settings_that_were_asked_for(self):
        listed = {'status': 'ok', 'action': 'list', 'workspaces': [{'id': 'liman'}], 'count': 1}
        archived = {'id': 'liman', 'status': 'archived', 'sources': ['notes/kira.md']}
        rules = {'id': 'liman', 'rules_file': 'projects/liman/Kurallar.md'}
        learned = {'candidates': [{'id': 'a1', 'candidate': 'Kira vadesi hatırlansın'}]}
        cases = (('learn', learned, 'Kira vadesi hatırlansın'),
                 ('workspace', listed, 'liman'),
                 ('workspace', rules, 'projects/liman/Kurallar.md'),
                 ('workspace', archived, 'notes/kira.md'),
                 ('chat-trace', {'enabled': False, 'config_valid': True}, '"enabled": false'),
                 ('chat-trace', {'status': 'dry_run', 'pending': [{'session': 'abc123'}]}, 'abc123'))
        for command, result, expected in cases:
            with self.subTest(command=command, expected=expected):
                self.assertIn(expected, entry.human_result(result, command))
        # A finished workspace action, a single staged candidate and an error keep their short lines.
        created = {'status': 'created', 'action': 'create', 'workspace': {'id': 'liman'}}
        failed = {'error': 'ValueError', 'message': 'yok'}
        for command, result, line in (('workspace', created, 'İşlem sonucu: created'),
                                      ('learn', {'status': 'candidate', 'candidate': 'x'}, 'İşlem sonucu: candidate'),
                                      ('workspace', failed, 'İşlem tamamlanamadı: yok')):
            with self.subTest(line=line):
                self.assertEqual(entry.human_result(result, command), line)

    def test_trust_review_names_only_the_clients_whose_hooks_changed(self):
        def shown(**extra):
            return entry.human_result(dict({'status': 'updated', 'from_version': '3.10.0', 'version': '3.11.0',
                                            'trust_review_required': True}, **extra), 'update')

        kiro = shown(trust_review_files=['.kiro/hooks/beyin-v3.json'])
        self.assertIn('.kiro/hooks/beyin-v3.json', kiro)
        self.assertIn('Kiro: Agent Hooks', kiro)
        self.assertNotIn('Codex', kiro)
        both = shown(trust_review_files=['.kiro/hooks/beyin-v3.json', '.codex/hooks.json'])
        self.assertLess(both.index('Codex: /hooks'), both.index('Kiro: Agent Hooks'))
        # An updater from before the file list names no client rather than a wrong one.
        self.assertIn('kullandığın istemcide güven incelemesini', shown())
        self.assertNotIn('Codex', shown())
        self.assertNotIn('Hook tanımı', shown(trust_review_required=False))

    def test_human_moc_and_lint_say_what_happened(self):
        def human(*args, **options):
            return self.beyin(*args, '--human', **options).stdout

        self.note('knowledge/bir.md', '# Bir\n')
        self.assertIn('oluşturuldu: knowledge/MOC.md (1 not', human('moc', process=True))
        # The second write returns status "updated", which is not a Beyin version update.
        self.note('knowledge/iki.md', '# Iki\n')
        self.assertIn('güncellendi: knowledge/MOC.md (2 not', human('moc'))
        self.assertIn('knowledge/iki.md', (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8'))
        self.assertIn('zaten güncel: knowledge/MOC.md (2 not', human('moc'))

        clean = human('lint', '--folder', 'knowledge', process=True)
        self.assertEqual(len(clean.splitlines()), 1, clean)
        self.assertIn('0 kırık, 0 belirsiz', clean)
        self.note('knowledge/sakli.md', '---\nvisibility: private\n---\n# Sakli\n')
        self.note('knowledge/bir.md', '# Bir\n\n[[olmayan-hedef]]\n[[sakli]]\n')
        text = human('lint', '--folder', 'knowledge')
        self.assertIn('1 kırık, 0 belirsiz', text)
        self.assertIn('  knowledge/bir.md:3 -> [[olmayan-hedef]]', text.splitlines())
        # A link to a withheld note is counted; its target is never named.
        self.assertIn('giden 1 bağlantı kırık sayılmadı', text)
        self.assertNotIn('sakli', text)

    def test_human_lint_limits_the_list_and_cleans_note_text(self):
        broken = [{'source': 'a.md', 'line': n, 'target': f'yok-{n}', 'raw': f'[[yok-{n}]]'} for n in range(1, 101)]
        broken[0]['raw'] = '[[yok\x1b[2J\nsahte satir]]'
        broken[1].update(target='iki', raw='[[iki#Baslik]]')  # the note exists, its heading does not
        result = {'status': 'issues_found', 'scanned_files_count': 4, 'total_links_count': 300,
                  'broken_links_count': 250, 'broken_links': broken, 'ambiguous_links_count': 1,
                  'ambiguous_links': [{'source': 'b.md', 'line': 7, 'target': 'plan', 'candidate_count': 2}],
                  'orphan_count': 3, 'withheld_targets_count': 0}
        lines = entry.human_result(result, 'lint').splitlines()
        self.assertIn('250 kırık, 1 belirsiz bağlantı, 3 yetim not', lines[0])
        self.assertIn('  a.md:1 -> [[yok?[2J / sahte satir]]', lines)
        self.assertIn('  a.md:2 -> [[iki#Baslik]]', lines)
        self.assertEqual(sum(line.startswith('  a.md:') for line in lines), 5)
        # The rest comes from the full count, not from the list JSON already cut at 100.
        self.assertTrue(any(line.startswith('+245 tane daha') for line in lines), lines)
        self.assertIn('  b.md:7 -> plan (2 aday)', lines)


def size(chars, limit):
    return {'chars': chars, 'limit': limit, 'over_limit': chars > limit}


class CompanionHygieneTest(InstalledCase):
    """The lines of `doctor --human` about companion files over their limit."""

    def lines(self, files, over_limit, projects, **result):
        hygiene = {'status': 'over_limit', 'files': files, 'over_limit': over_limit, 'projects': projects}
        text = entry.human_result(dict({'status': 'ok', 'companion_hygiene': hygiene}, **result), 'doctor')
        found = [line for line in text.splitlines() if line.startswith('Hafıza hijyeni: ')]
        self.assertEqual(text.splitlines()[0], f'Bakmanız gereken {len(found)} şey var.')
        return found

    def test_a_project_file_is_not_sent_to_the_compactor(self):
        line, = self.lines({'Last-Session.md': size(120, 3000)}, ['projects/demo/Last-Session.md'],
                           [{'directory': 'projects/demo', 'status': 'over_limit', 'over_limit': ['Last-Session.md'],
                             'files': {'Last-Session.md': size(3500, 3000)}}])
        self.assertIn('projects/demo/Last-Session.md 3500 karakter (sınır 3000)', line)
        self.assertIn('bu proje dosyasını kapsamaz', line)
        self.assertNotIn('çalıştırmasını söyleyin', line)
        # The same from an installed vault, and the reason for the advice: the compactor leaves project folders alone.
        self.note('projects/demo/Last-Session.md', '# Demo\n' + 'x' * 3500)
        line, = [line for line in self.beyin('doctor', '--human').stdout.splitlines() if 'demo/Last-Session.md' in line]
        self.assertIn('bu proje dosyasını kapsamaz', line)
        self.assertNotIn('projects/demo', self.beyin('companion-compact', '--dry-run', '--json', process=True).stdout)

    def test_one_line_for_each_file(self):
        # Root name, project name, a project name with no matching report, and a duplicate.
        names = ['Threads.md', 'projects/a/Threads.md', 'projects/gone/Last-Session.md', 'Threads.md']
        projects = [{'directory': 'projects/a', 'over_limit': ['Threads.md'],
                     'files': {'Threads.md': {'chars': 8100, 'limit': 8000}}}]
        root, project, gone = self.lines({'Threads.md': size(9000, 8000)}, names, projects)
        self.assertIn('Threads.md 9000 karakter (sınır 8000). Ajanınıza', root)
        self.assertIn('projects/a/Threads.md 8100 karakter (sınır 8000).', project)
        self.assertIn('bu proje dosyasını kapsamaz', project)
        self.assertIn('projects/gone/Last-Session.md sınırı aşıyor.', gone)

    def test_parallel_sessions_change_the_advice_for_last_session(self):
        files = {'Last-Session.md': size(6400, 3000), 'Threads.md': size(9200, 8000)}
        on = {'enabled': True, 'valid': True, 'markers': 2, 'active': 2}
        last, threads = self.lines(files, list(files), [], parallel_sessions=on)
        self.assertIn('Paralel oturum bildirimi açık', last)
        self.assertIn('--last-session-chars 7000', last)
        self.assertNotIn('companion-compact', last)
        self.assertIn('companion-compact', threads)
        off = {'enabled': False, 'valid': True, 'markers': 0, 'active': 0}
        last = self.lines(files, list(files), [], parallel_sessions=off)[0]
        self.assertIn('companion-compact', last)
        self.assertNotIn('--last-session-chars', last)

        # Root and project file both over: one limit serves both, so both lines name the size that fits the larger.
        over = ['Last-Session.md', 'projects/demo/Last-Session.md']
        projects = [{'directory': 'projects/demo', 'over_limit': ['Last-Session.md'],
                     'files': {'Last-Session.md': size(3500, 3000)}}]
        root, project = self.lines(files, over, projects, parallel_sessions=on)
        for line in (root, project):
            self.assertIn('--last-session-chars 7000"', line)
        self.assertIn('Sıkıştırmayı diğer oturumlar bittikten sonra yapın.', root)
        self.assertIn('ayrı bir arşiv notuna taşıyın; companion-compact bu proje dosyasını kapsamaz.', project)
        self.assertNotIn('Sıkıştırmayı', project)
        # A root file past the 200000 cap cannot be fitted; the project line keeps its own fit.
        root, project = self.lines({'Last-Session.md': size(250000, 3000)}, over, projects, parallel_sessions=on)
        self.assertIn('sınır tavanını aşıyor', root)
        self.assertIn('--last-session-chars 4000"', project)


class StdoutContractTest(InstalledCase):
    """Stdout carries only a successful result: a failure is a non-zero exit with its message on stderr."""

    def test_a_usage_error_and_a_failed_command_leave_stdout_empty(self):
        stray = self.root / 'not-installed'  # beyin.py itself fails there, before any command runs
        stray.mkdir()
        shutil.copyfile(self.vault / 'beyin.py', stray / 'beyin.py')
        cases = (  # the parser of the CLI, the parser of the entry point, the command, the entry point
            (self.vault, 2, ('recap', '--days', 'abc'), "argument --days: invalid int value: 'abc'"),
            (self.vault, 2, ('update', '--no-such-flag'), 'unrecognized arguments: --no-such-flag'),
            (self.vault, 1, ('recap', '--days', '0'), 'recap days must be 1..366 and limit must be 1..100'),
            (stray, 1, ('doctor',), 'Kurulum ayarı eksik'))
        before = snapshot(self.vault), snapshot(self.state)
        for vault, code, args, message in cases:
            for mode in ('--json', '--human'):
                with self.subTest(args=args, mode=mode):
                    done = self.beyin(*args, mode, code=code, vault=vault, process=True)
                    self.assertEqual(done.stdout, '')
                    self.assertIn(message, done.stderr)
                    if mode == '--json':
                        found = json.loads(done.stderr.strip().splitlines()[-1])
                        self.assertEqual(found['error'], 'SystemExit' if code == 2 else 'ValueError')
                        self.assertTrue(found['message'].startswith(message), found)
            if code == 2:
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)


class RedirectedOutputTest(InstalledCase):
    """Output into a pipe or a file is UTF-8, whatever encoding the console has."""

    def test_recap_preserves_turkish_emoji_and_source_in_cp1252_redirects(self):
        source, summary = 'notes/Çığ 😀.md', 'İş tamamlandı; çığ ve şüphe 😀'
        self.note(source, '# Kaynak\n')
        self.beyin('receipt', '--event-id', 'utf8-recap', '--summary', summary, '--ref', source, process=True)
        target, env = self.root / 'recap.txt', dict(self.env, PYTHONIOENCODING='cp1252:replace')
        command = [sys.executable, str(self.vault / 'beyin.py'), 'recap', '--human']
        for mode in ('pipe', 'file'):
            with self.subTest(mode=mode), target.open('wb') as file:
                done = subprocess.run(command, cwd=self.vault, env=env, timeout=60, stderr=subprocess.PIPE,
                                      stdout=subprocess.PIPE if mode == 'pipe' else file)
                self.assertEqual(done.returncode, 0, done.stderr)
                output = done.stdout if mode == 'pipe' else target.read_bytes()
                self.assertIn(summary.encode('utf-8'), output)
                self.assertIn(source.encode('utf-8'), output)

    def bridge(self, project, harness, action, env):
        args = ('bridge', '--harness', harness, '--project-root', project, action)
        return self.beyin(*args, env=env, process=True).stdout

    def test_bridge_management_reports_turkish_project_roots_in_cp1252_redirects(self):
        project = self.root / 'Projelerim İş'
        project.mkdir()
        env = dict(self.env, PYTHONIOENCODING='cp1252')
        for harness, action in (('claude', '--install'), ('opencode', '--print-config'),
                                ('openbot', '--install'), ('openbot', '--uninstall')):
            with self.subTest(harness=harness, action=action):
                self.assertIn('Projelerim İş', self.bridge(project, harness, action, env))

    @unittest.skipUnless(sys.platform == 'linux', 'only Linux keeps a folder name that is not UTF-8')
    def test_bridge_reports_a_folder_name_that_is_not_utf8(self):
        project = self.root / os.fsdecode(b'proje\xfe')
        project.mkdir()
        env = dict(self.env, LC_ALL='C')
        env.pop('PYTHONIOENCODING')
        for action in ('--print-config', '--install', '--uninstall'):
            with self.subTest(action=action):
                shown = self.bridge(project, 'openbot', action, env)
                self.assertIn('proje\\udcfe', shown)
                json.loads(shown)

    def test_an_embedded_bridge_call_leaves_the_callers_stream_alone(self):
        project, script = self.root / 'proje', self.root / 'embed.py'
        project.mkdir()
        script.write_text(
            'import sys\n'
            'sys.path.insert(0, sys.argv[1])\n'
            'import beyin_v3_cli\n'
            'beyin_v3_cli.main(["--vault", sys.argv[2], "--state", sys.argv[3], "bridge", "--harness", "claude",\n'
            '                   "--project-root", sys.argv[4], "--print-config"], return_result=True)\n'
            'sys.stderr.write(sys.stdout.encoding + "/" + sys.stdout.errors)\n', encoding='utf-8')
        done = run_python(script, [self.vault / '.claude/scripts', self.vault, self.state, project], self.vault,
                          dict(self.env, PYTHONIOENCODING='cp1254:replace'))
        self.assertEqual(done.stderr.decode('utf-8'), 'cp1254/replace', done.stdout)


# The installer pins a resolved absolute path; this is one another OS wrote into a synced vault (#249).
FOREIGN_PIN = ('/home/ada/.local/state/beyin-v3/ab12' if sys.platform == 'win32' else
               chr(92).join(('C:', 'Users', 'ada', 'AppData', 'Local', 'beyin-v3', 'ab12')))


def codes(location):
    return [warning.split(':', 1)[0] for warning in location['warnings']]


class CrossPlatformPinTest(InstalledCase):
    """A runtime pin from another OS (#249): beyin.py uses this machine's default state, a reinstall repins."""

    def location(self, **options):
        return json.loads(self.beyin('doctor', **options).stdout)['state_location']

    def test_installed_entry_and_doctor_read_a_bom_runtime_pin(self):
        runtime = self.vault / '.beyin-runtime.json'
        location = self.location()
        self.assertEqual(Path(location['effective_state']).resolve(), self.state)
        self.assertEqual(location['pin_status'], 'present')
        bom_pin = b'\xef\xbb\xbf' + runtime.read_bytes()
        runtime.write_bytes(bom_pin)
        self.assertEqual(self.location(), location)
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
        self.note('.opencode/plugins/package.json', '{"type":"module"}\n')
        pin = self.vault / '.beyin-runtime.json'
        config, bom = pin.read_bytes(), b'\xef\xbb\xbf'
        for harness, relative in (('opencode', '.opencode/plugins/beyin-v3.js'), ('omp', '.omp/hooks/pre/beyin-v3.ts'),
                                  ('pi', '.pi/extensions/beyin-v3.ts')):
            with self.subTest(harness=harness):
                plugin = str(self.vault / relative)
                command = [node, '--input-type=module', '-e', driver, plugin, harness, str(self.vault)]
                found = []
                for payload in (config, bom + config, bom + b'{"state":"relative/state"}'):
                    pin.write_bytes(payload)
                    result = subprocess.run(command, cwd=self.vault, env=self.env, capture_output=True, timeout=30)
                    if relative.endswith('.ts') and b'ERR_UNKNOWN_FILE_EXTENSION' in result.stderr:
                        self.skipTest('node cannot import the installed TypeScript extension')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    found.append(json.loads(result.stdout))
                    self.assertEqual(pin.read_bytes(), payload)
                self.assertTrue(found[0])
                self.assertEqual(found[1:], [found[0], []])

    def test_foreign_pin_reads_the_default_state_and_doctor_names_it(self):
        advice = 'iki işletim sistemi kullanıyorsa'  # #1768: a repin takes a shared vault away from the other system
        self.assertNotIn(advice, self.beyin('doctor', '--human').stdout)
        self.pin(FOREIGN_PIN)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        for cwd in (self.vault, elsewhere):
            location = self.location(cwd=cwd)
            self.assertIn('pinned_state_not_absolute', codes(location))
            # This machine's default state lives under the isolated home, not under the working directory.
            self.assertIn(self.home, Path(location['effective_state']).parents)
        self.beyin('sync', cwd=elsewhere, process=True)
        # Read as a relative path the pin used to become a state directory under the working directory.
        self.assertEqual(list(elsewhere.iterdir()), [])
        human = self.beyin('doctor', '--human', cwd=elsewhere)
        self.assertIn('mutlak bir yol değil', human.stdout)
        line, = [row for row in human.stdout.splitlines() if 'hook-reconcile' in row]
        self.assertIn(advice, line)
        self.assertIn('MULTI-MACHINE.md', line)
        self.assertIn('--state', human.stderr)
        self.assertIn(advice, entry.update_conflict_text('Unmanaged file conflict .beyin-runtime.json'))
        self.assertNotIn(advice, entry.update_conflict_text('Unmanaged file conflict .claude/scripts/notlarim.py'))

    def test_every_command_says_it_on_stderr_and_stdout_stays_the_result(self):
        # #205: the fallback was visible only in doctor; sync, context and receipt changed state silently.
        self.assertNotIn('.beyin-runtime.json', self.beyin('sync').stderr, 'a usable pin adds nothing')
        self.pin(FOREIGN_PIN)
        for argv in (['sync'], ['context', 'nebula'], ['sync', '--human']):
            with self.subTest(argv=argv):
                done = self.beyin(*argv)
                self.assertEqual(done.stderr.count('\n'), 1, done.stderr)
                self.assertIn('mutlak bir yol değil', done.stderr)
                self.assertIn('install_v3.py', done.stderr)
                self.assertNotIn('mutlak bir yol değil', done.stdout)
                if '--human' not in argv:
                    json.loads(done.stdout)  # the JSON contract holds

    def test_explicit_state_is_used_and_the_foreign_pin_is_not_mentioned(self):
        # #1769: --state chooses the folder for this run, so there is no fallback to warn about.
        self.pin(FOREIGN_PIN)
        before = (self.vault / '.beyin-runtime.json').read_bytes()
        chosen = self.root / 'secilen-state'
        for args in (['--state', chosen], [f'--state={chosen}']):
            for command in ('init', 'sync', 'recover'):
                with self.subTest(args=args, command=command):
                    done = self.beyin(*args, command, process=len(args) == 2)
                    self.assertEqual(done.stderr, '')
                    if command == 'init':
                        self.assertEqual(json.loads(done.stdout)['state'], str(chosen))
        self.assertEqual((self.vault / '.beyin-runtime.json').read_bytes(), before)
        self.assertEqual(list(self.home.rglob('beyin-v3')), [], 'the default state folder is not touched')

    @unittest.skipIf(sys.platform == 'win32', 'a colon is not a valid Windows path character')
    def test_absolute_posix_pin_with_colon_and_backslash_is_used_as_is(self):
        vault, state = self.installed('other-vault', 'st:a' + chr(92) + 'te')
        location = self.location(vault=vault)
        self.assertEqual((location['effective_state'], location['warnings']), (str(state), []))

    def test_reinstall_replaces_a_foreign_pin_and_keeps_protecting_an_edited_one(self):
        self.pin(FOREIGN_PIN)
        installed = install_here(self.vault, self.state, self.env, '--version', '3.0.0')
        self.assertEqual(installed.returncode, 0, installed.stderr)
        runtime = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(runtime['state'], str(self.state))
        self.pin(str(self.root / 'moved-state'))
        refused = install_here(self.vault, self.state, self.env, '--version', '3.0.0')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reinstall conflict: managed file changed .beyin-runtime.json', refused.stderr.decode('utf-8'))

    @unittest.skipUnless(sys.platform == 'win32', 'The regression is Windows user-profile path portability')
    def test_same_os_foreign_user_pin_uses_this_machine_default_state(self):
        expected = Path(self.env['LOCALAPPDATA']) / 'beyin-v3' / hashlib.sha256(
            str(self.vault.resolve()).encode()).hexdigest()[:16]
        self.pin(str(Path('C:/Users/foreign-user/AppData/Local/beyin-v3') / expected.name))
        location = self.location()
        self.assertEqual(Path(location['effective_state']).resolve(), expected.resolve())
        self.assertIn('effective_state_differs', codes(location))

    def test_resolve_state_across_linux_macos_and_windows(self):
        cli = load('v3_cli_entry_test', 'scripts/beyin_v3.py')
        expected = cli.default_state(self.vault).resolve()
        key, changed_key = expected.name, 'fedcba9876543210'
        for foreign in (Path(r'C:\Users\other\AppData\Local\beyin-v3') / key,
                        Path(f'/home/other/.local/state/beyin-v3/{key}'),
                        Path(f'/Users/other/Library/Application Support/beyin-v3/{key}'),
                        Path('/home/foreign/.local/state/beyin-v3/' + changed_key)):
            with self.subTest(foreign=foreign):
                self.assertEqual(cli.resolve_state(self.vault, foreign), expected)
        for kept in (self.root / 'custom-state', self.root / 'state/beyin-v3' / key, expected.parent / changed_key):
            with self.subTest(kept=kept):
                self.assertEqual(cli.resolve_state(self.vault, kept), kept)

    def test_only_the_pin_may_differ(self):
        installer = load('install_v3_cross_pin', 'scripts/install_v3.py')
        name, moved = '.beyin-runtime.json', str(self.root / 'moved-state')
        baseline = json.dumps({'state': str(self.state), 'schema': 1}).encode()
        for data, same in (({'state': FOREIGN_PIN, 'schema': 1}, True), ({'state': FOREIGN_PIN, 'schema': 2}, False),
                           ({'state': FOREIGN_PIN, 'schema': 1, 'extra': True}, False),
                           ({'state': moved, 'schema': 1}, False), ({'schema': 1}, False)):
            with self.subTest(data=data):
                self.assertIs(installer.semantic_unchanged(name, baseline, json.dumps(data).encode(), []), same)


class DoctorEnvOverridesTest(InstalledCase):
    """#961: doctor reports the allowlisted BEYIN_V3_* variables, and nothing else of the environment."""

    LINE = 'Ortam ayarları (bilgi): '

    def reported(self, **extra):
        """env_overrides and the raw JSON, then the human line about them and the whole human text."""
        env = {k: v for k, v in self.env.items() if not k.upper().startswith('BEYIN_V3_')}
        env.update(extra, BEYIN_UPDATES_OFF='1')
        raw, text = self.beyin('doctor', '--json', env=env).stdout, self.beyin('doctor', '--human', env=env).stdout
        lines = [line for line in text.splitlines() if line.startswith(self.LINE)]
        self.assertLessEqual(len(lines), 1, text)
        return json.loads(raw)['env_overrides'], raw, ''.join(lines), text

    def test_doctor_reports_active_env_overrides_in_json_and_human(self):
        active = {'BEYIN_V3_RECEIPT_REMINDER': 'context', 'BEYIN_V3_ABSTAIN_COVERAGE': '0.6'}
        overrides, raw, line, _ = self.reported(**active)
        self.assertEqual(overrides, active)
        self.assertEqual(json.loads(raw)['status'], 'never_seen')
        for part in ('bunlar bu komutun ortamı', 'kanca ortamı farklı olabilir', 'RECEIPT_REMINDER=context',
                     'ABSTAIN_COVERAGE=0.6'):
            self.assertIn(part, line)
        overrides, _, line, _ = self.reported(BEYIN_V3_SKIP='')
        self.assertEqual((overrides, line), ({}, ''))
        self.assertEqual(entry.human_result({'status': 'never_seen', 'env_overrides': {}}, 'doctor'),
                         entry.human_result({'status': 'never_seen'}, 'doctor'))

    def test_doctor_env_overrides_strict_allowlist_blocks_unknown_and_secret_vars(self):
        overrides, raw, line, text = self.reported(
            BEYIN_V3_SKIP='1', BEYIN_V3_SECRET_TOKEN='xyz-secret-value', BEYIN_V3_SESSION_ID='synthetic-session-id-999',
            BEYIN_INGEST_TOKEN='synthetic-ingest-secret', TYPESAFE_API_KEY='synthetic-api-secret')
        self.assertEqual(overrides, {'BEYIN_V3_SKIP': '1'})
        self.assertIn('SKIP=1', line)
        for forbidden in ('SECRET_TOKEN', 'xyz-secret-value', 'V3_SESSION_ID', 'synthetic-session-id-999',
                          'synthetic-ingest-secret', 'synthetic-api-secret'):
            self.assertNotIn(forbidden, raw)
            self.assertNotIn(forbidden.removeprefix('V3_'), text)

    def test_doctor_env_overrides_sanitizes_control_chars_newlines_bidi_and_bounds_length(self):
        overrides, _, line, text = self.reported(
            BEYIN_V3_RECEIPT_REMINDER='context\nINJECTED_LINE\r\n', BEYIN_V3_ABSTAIN_COVERAGE='\x1b[31m0.6\x07\u202e',
            BEYIN_V3_INTERNAL='x' * 120)
        self.assertEqual(overrides, {'BEYIN_V3_RECEIPT_REMINDER': 'context INJECTED_LINE',
                                     'BEYIN_V3_ABSTAIN_COVERAGE': '[31m0.6', 'BEYIN_V3_INTERNAL': 'x' * 61 + '...'})
        self.assertIn('INJECTED_LINE', line)
        self.assertEqual(text.count('INJECTED_LINE'), line.count('INJECTED_LINE'))
        for bad in ('\x1b', '\x07', '\u202e'):
            self.assertNotIn(bad, text)

        cli = load('v3_cli_env_sanitize', 'scripts/beyin_v3.py')
        self.assertEqual(cli.read_env_overrides({'BEYIN_V3_INTERNAL': '\x00\x1b\n\r\t'}), {'BEYIN_V3_INTERNAL': '?'})
        # The human text does not trust the report it is given.
        rendered = entry.human_result({'status': 'never_seen', 'env_overrides': {
            'BEYIN_V3_SKIP': '1\nRAW_INJECT\r\n' + 'z' * 80}}, 'doctor').splitlines()
        line, = [line for line in rendered if line.startswith(self.LINE)]
        self.assertIn('...', line)
        self.assertNotIn('RAW_INJECT', '\n'.join(row for row in rendered if row != line))


class LeadingGlobalOptionsTest(InstalledCase):
    """--vault, --state, --json and --human before the command (#955, #1769)."""

    def setUp(self):
        super().setUp()
        self.env['BEYIN_UPDATES_OFF'] = '1'

    def error(self, *args, code=1, **options):
        return json.loads(self.beyin(*args, code=code, **options).stderr)['message']

    def test_leading_scan_skips_leading_global_options(self):
        cases = (
            ([], None),
            (['doctor'], 'doctor'),
            (['--vault', '/v', 'doctor'], 'doctor'),
            (['--vault=/v', 'doctor'], 'doctor'),
            (['--vault', '/v', '--state', '/s', 'triage'], 'triage'),
            (['--vault=/v', '--state=/s', 'triage'], 'triage'),
            (['--json', '--vault', '/v', 'note-read', 'notes/a.md'], 'note-read'),
            (['--human', '--vault=/v', 'note-edit', '--file', '-'], 'note-edit'),
            (['--vault', '/v', '--human', 'homepage-create', '--file', 'req.json'], 'homepage-create'),
            (['--vault', '/v'], None),
            (['--vault=/v', '--state=/s'], None),
            (['--vault', 'note-read'], None),
            (['--vault', 'doctor', 'triage'], 'triage'),
            (['--vault', '/v', '--', 'note-read', 'notes/a.md'], 'note-read'),
            (['--', 'triage'], 'triage'),
            (['--'], None),
            (['-h'], None),
            (['--help'], None),
            (['--version'], None),
            (['--vault'], None),
            (['--state'], None),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(entry._scan_leading_argv(argv)[0], expected)

    def test_a_report_is_the_same_with_the_options_in_front(self):
        vault, state = ('--vault', self.vault), ('--state', self.state)
        joined = f'--vault={self.vault}', f'--state={self.state}'
        doctor = ((*vault, 'doctor', '--human'), (joined[0], 'doctor', '--human'), (*vault, '--human', 'doctor'),
                  ('--human', *vault, 'doctor'), (*vault, '--human'))  # doctor is the default
        triage = ((*vault, *state, 'triage', '--human'), (*joined, 'triage', '--human'))
        for command, title, spellings in (('doctor', 'Beyin 3.0.0', doctor),
                                          ('triage', '=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===', triage)):
            expected = self.beyin(command, '--human', process=command == 'triage').stdout
            self.assertIn(title, expected)
            self.assertNotIn('İşlem sonucu:', expected)
            for args in spellings:
                with self.subTest(args=args):
                    self.assertEqual(self.beyin(*args).stdout, expected)
        for args in (vault, joined[:1], (*vault, *state)):
            with self.subTest(mode='json', args=args):
                self.assertEqual(json.loads(self.beyin(*args).stdout)['status'], 'never_seen')
        self.assertIn('--vault VAULT', self.beyin(*vault, '--help', '--tum').stdout)
        # Without its value --vault does not take the default command for one.
        self.assertIn('expected one argument', self.beyin('--vault', code=2).stderr)

    def test_vault_before_note_commands_preserves_json_contract(self):
        source, content = 'notes/LeadingOpt.md', '# Leading Option Test\n'
        vault, state = ('--vault', self.vault), ('--state', self.state)
        edited = json.loads(self.beyin(*vault, 'note-edit', '--human', '--file', '-', process=True, payload={
            'source': source, 'expected_sha256': None, 'content': content}).stdout)
        self.assertEqual((edited['status'], edited['source']), ('written', source))
        for args in ((*vault, 'note-read', source, '--human'),
                     (f'--vault={self.vault}', '--human', 'note-read', source),
                     (*vault, *state, 'note-read', source, '--human')):
            with self.subTest(args=args):
                read = json.loads(self.beyin(*args, process=args[0] == '--vault').stdout)
                self.assertEqual((read['exists'], read['content']), (True, content))
        # Their errors stay JSON on stdout as well.
        missing = self.root / 'yok.json'
        for args, code, status in ((('note-read', '--human'), 64, 'usage_error'),
                                   (('homepage-create', '--file', missing, '--human'), 1, 'error')):
            with self.subTest(args=args):
                done = self.beyin(*vault, *args, code=code, process=True)
                self.assertEqual((json.loads(done.stdout)['status'], done.stderr), (status, ''))

    def test_note_commands_answer_in_json_in_a_terminal_too(self):
        def terminal():
            sys.stdout.isatty = lambda: True

        def answer(*args):  # from outside the vault, where a write is also checked for secrets
            done = self.beyin('--vault', self.vault, *args, cwd=self.root, prepare=terminal)
            self.assertEqual(done.stderr, '')
            return json.loads(done.stdout)

        note, request = self.note('notes/TtyRead.md', '# TTY Note\n'), self.root / 'tty-edit.json'
        read = answer('note-read', 'notes/TtyRead.md')
        self.assertEqual((read['exists'], read['content']), (True, '# TTY Note\n'))
        edit = {'source': 'notes/TtyRead.md', 'expected_sha256': read['sha256'],
                'edits': [{'old': '# TTY Note', 'new': '# TTY Note Updated'}]}
        request.write_text(json.dumps(edit), encoding='utf-8')
        self.assertEqual(answer('note-edit', '--file', request)['status'], 'written')
        self.assertEqual(note.read_bytes(), b'# TTY Note Updated\n')
        # Other commands do speak to a person there.
        self.assertIn('Beyin 3.0.0', self.beyin('doctor', prepare=terminal).stdout)

    def test_leading_state_and_vault_reach_the_entry_commands(self):
        # update, kapi and the others are dispatched here, not by the installed CLI's parser.
        other = self.root / 'baska-state'
        for args in (['--state', other], [f'--state={other}'], ['--vault', self.vault, '--state', other]):
            for command, code in (('durum', 0), ('recover', 0), ('rollback', 1)):
                with self.subTest(args=args, command=command):
                    done = self.beyin(*args, '--json', command, code=code, process=args[0] == '--vault')
                    self.assertNotIn('invalid choice', done.stderr)
        self.assertIn('--state must be outside the vault', self.error('--state', self.vault / 'icerde', 'recover'))
        self.assertFalse((self.vault / 'icerde').exists())

    def test_entry_commands_get_the_given_state_and_their_own_arguments(self):
        other, calls = self.root / 'verilen-state', []

        def record(name):
            return lambda vault, state, *_: calls.append(([name], vault, state)) or {}

        kapi = SimpleNamespace(main=lambda argv, vault, state, **_: calls.append((argv, vault, state)) or 0)
        updater = SimpleNamespace(**{name: record(name) for name in ('rollback', 'recover', 'update')})
        twice = ['--state', str(self.root / 'x'), '--vault', str(self.vault), '--state', str(other)]
        self.addCleanup(setattr, sys, 'path', sys.path[:])
        with patch.object(entry, '__file__', str(self.vault / 'beyin.py')), \
                patch.dict(sys.modules, {'beyin_v3_kapi': kapi, 'beyin_v3_update': updater}), \
                patch.multiple(sys, stdout=io.StringIO(), stderr=io.StringIO()), patch.dict(os.environ, self.env):
            for command in (['durum', '--hepsi'], ['ayir'], ['kapi', 'baglam'], ['kapi', 'kaldir'], ['update'],
                            ['rollback'], ['recover']):
                for leading, state in (([], self.state), (['--state', str(other)], other),
                                       ([f'--state={other}'], other), (twice, other)):
                    with self.subTest(command=command, leading=leading):
                        calls.clear()
                        self.assertEqual(entry.main([*leading, *command]), 0)
                        self.assertEqual(calls, [(command, self.vault, state)])

    def test_yakala_and_web_refuse_leading_flags_and_say_so(self):
        # Both choose the vault and state themselves; a value given here would reach only part of their work.
        other, before = self.root / 'secilen', snapshot(self.vault)
        for leading in (['--state', other], ['--vault', self.vault], [f'--st={other}']):
            for command in (['yakala', 'ekle', '--metin', 'merhaba'], ['web', 'durdur'],
                            ['yakala', '_ajan-worker', '--state', self.vault / 'icerde']):
                with self.subTest(leading=leading, command=command):
                    self.assertIn(command[0] + ' komutu --state ve --vault almaz',
                                  self.error(*leading, '--json', *command, code=2, process=leading[0] == '--vault'))
                    self.assertEqual(snapshot(self.vault), before)
        self.assertFalse(other.exists())

    def test_kapi_setup_refuses_a_state_its_written_commands_cannot_name(self):
        other = self.root / 'kapi-state'
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['bagla', self.root]):
            with self.subTest(command=command):
                self.assertIn(str(self.state), self.error('--state', other, '--json', *command, code=2, process=True))
        self.assertFalse(other.exists())
        self.beyin('--state', self.state, '--json', 'kapi', 'kur', '--istemci', 'claude', process=True)

    def test_empty_and_dash_led_values_are_read_as_typed(self):
        for args in (['--state=', 'update', '--dismiss', '1.2.3'], ['--vault=', 'recover'], ['--state', '', 'sync']):
            with self.subTest(args=args):
                self.assertIn('boş olamaz', self.error('--json', *args, code=2))
        outside = self.root / 'disarida'
        outside.mkdir()
        for args in (['--state=-cache'], ['--state', os.path.join('.', '-cache')]):
            with self.subTest(args=args):
                started = json.loads(self.beyin(*args, 'init', cwd=outside).stdout)
                self.assertEqual(started['state'], str(outside / '-cache'))


class OtherVaultsStateTest(InstalledCase):
    """A state folder serves one vault. A given one may be new or empty, but never that of another vault."""

    COMMANDS = (['update', '--dismiss', '9.9.9'], ['ayir'], ['kapi', 'kaldir'], ['rollback'], ['recover'])

    def setUp(self):
        super().setUp()
        self.env['BEYIN_UPDATES_OFF'] = '1'
        self.other, self.other_state = self.installed('ikinci-kasa', 'ikinci-kasa-state')

    def assert_refused(self, message, watched, *args, **options):
        before = [snapshot(folder) for folder in watched]
        done = self.beyin(*args, code=1, **options)
        self.assertRegex(json.loads(done.stderr)['message'], message)
        self.assertEqual([snapshot(folder) for folder in watched], before)

    def test_entry_command_stops_at_the_state_of_another_vault(self):
        indexed, pending = self.root / 'yalniz-indeks', self.root / 'yalniz-gunluk'
        self.beyin('--state', indexed, 'init', vault=self.other)
        pending.mkdir()
        journal = {'vault': str(self.other), 'operations': []}
        (pending / 'update-journal.json').write_text(json.dumps(journal), encoding='utf-8')
        for stage, state in (('installed', self.other_state), ('synced', self.other_state), ('index only', indexed),
                             ('pending update only', pending)):
            if stage == 'synced':
                self.beyin('sync', vault=self.other)
            for command in self.COMMANDS:
                with self.subTest(stage=stage, command=command):
                    self.assert_refused('başka bir kasaya ait|belongs to another vault', [state],
                                        '--state', state, '--json', *command, process=stage == 'installed')
        self.beyin('--state', self.root / 'yepyeni', 'update', '--dismiss', '9.9.9')
        self.assertTrue((self.root / 'yepyeni').is_dir())

    def test_a_copied_vault_cannot_claim_the_pinned_state_of_the_original(self):
        # --vault alone reaches the entry commands too, and the copy still pins the original's state.
        copy = self.root / 'kopya-kasa'
        shutil.copytree(self.vault, copy)
        for command in (['kapi', 'kur', '--istemci', 'claude'], ['update', '--dismiss', '9.9.9'], ['recover'],
                        ['rollback']):
            with self.subTest(command=command):
                self.assert_refused('başka bir kasaya ait', [self.state], '--vault', copy, '--json', *command,
                                    vault=copy)

    def test_another_vault_never_gets_the_pinned_state(self):
        # jev and a few others write to the state without opening the index, which would name its vault.
        folders, named = (self.state, self.other_state, self.other), re.escape(str(self.other))
        for leading in (['--vault', self.other], [f'--v={self.other}']):
            for command in (['jev', 'off'], ['doctor'], [], ['recover'], ['durum']):
                with self.subTest(leading=leading, command=command):
                    self.assert_refused(named, folders, *leading, '--json', *command, process=command == ['jev', 'off'])
        self.assert_refused(named, folders, '--j', '--vault', self.other, 'jev', 'off')  # --j is --json
        for json_flag in ([], ['--js']):
            self.beyin('--vault', self.other, *json_flag, '--state', self.other_state, 'jev', 'status')

    def test_ownership_is_read_without_the_engine_and_through_a_bom(self):
        # rollback and recover are the way out of a release whose engine does not load.
        def broken():
            raise ImportError('half replaced engine')

        def unreadable(state, vault, read_only=True):
            raise ValueError('corrupt store')

        no_engine = SimpleNamespace(load_engine=broken)
        no_store = SimpleNamespace(load_engine=lambda: SimpleNamespace(MemoryStore=unreadable))
        entry._refuse_other_vaults_state(no_engine, self.vault, self.state)
        for number, (cli, name) in enumerate(((no_engine, 'update-journal.json'), (no_store, 'last-update.json'))):
            for owner in (self.vault, self.other):
                with self.subTest(name=name, owner=owner.name):
                    state = self.root / f'{owner.name}-{number}'
                    state.mkdir()
                    (state / name).write_bytes(b'\xef\xbb\xbf' + json.dumps({'vault': str(owner)}).encode('utf-8'))
                    if owner == self.vault:
                        entry._refuse_other_vaults_state(cli, self.vault, state)
                    else:
                        with self.assertRaisesRegex(ValueError, 'başka bir kasaya ait'):
                            entry._refuse_other_vaults_state(cli, self.vault, state)


class PackagePathTest(InstalledCase):
    def test_update_check_expands_tilde_in_package_path(self):
        build_package(self.home / 'release-check.zip', '9.9.9', self.env)
        checked = self.beyin('--json', 'update', '--check', '--package', '~/release-check.zip', process=True)
        found = json.loads(checked.stdout)
        self.assertEqual((found['status'], found['version']), ('available', '9.9.9'))


if __name__ == '__main__':
    unittest.main()
