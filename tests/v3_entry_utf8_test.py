"""The installed human entry preserves source text in redirected output."""
import json, os, subprocess, sys, unittest
from v3_entry_test import InstalledCase
from v3_package_helpers import run_python

class InstalledHumanUtf8Test(InstalledCase):
    def test_recap_preserves_turkish_emoji_and_source_in_cp1252_redirects(self):
        root, vault, env = self.root, self.vault, self.env
        source, summary = 'notes/Çığ 😀.md', 'İş tamamlandı; çığ ve şüphe 😀'
        path = vault / source
        path.parent.mkdir()
        path.write_text('# Kaynak\n', encoding='utf-8')
        receipt = run_python(vault / 'beyin.py', ['receipt', '--event-id', 'utf8-recap', '--summary', summary,
                              '--ref', source], vault, env)
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        env = dict(env, PYTHONIOENCODING='cp1252:replace')
        command = [sys.executable, str(vault / 'beyin.py'), 'recap', '--human']
        for mode in ('pipe', 'file'):
            with self.subTest(mode=mode):
                if mode == 'pipe':
                    done = subprocess.run(command, cwd=vault, env=env, capture_output=True, timeout=60)
                    output = done.stdout
                else:
                    target_path = root / 'recap.txt'
                    with target_path.open('wb') as target:
                        done = subprocess.run(command, cwd=vault, env=env, stdout=target,
                                              stderr=subprocess.PIPE, timeout=60)
                    output = target_path.read_bytes()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(summary.encode(), output)
                self.assertIn(source.encode(), output)

    def test_redirected_errors_are_utf8_without_human(self):
        folder = self.root / 'klasör'
        folder.mkdir()
        env = dict(self.env, PYTHONIOENCODING='cp1254')
        env.pop('PYTHONUTF8', None)
        for args, expected in ((['serach'], 'çalıştırın'), (['ingest-server', '--token-file', folder], 'token dosyası')):
            done = run_python(self.vault / 'beyin.py', args, self.vault, env)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn(expected, done.stderr.decode('utf-8'))

    def test_redirected_backup_help_is_utf8_on_any_code_page(self):
        for encoding in ('cp1252', 'cp1254'):  # English and Turkish Windows
            env = dict(self.env, PYTHONIOENCODING=encoding)
            env.pop('PYTHONUTF8', None)
            for args, expected in ((['yedek', '--help'], 'Şifreli yedek'), (['yedek', 'kur', '--help'], 'Kasa dışında')):
                done = run_python(self.vault / 'beyin.py', args, self.vault, env)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(expected, done.stdout.decode('utf-8'))

    def test_bridge_management_reports_turkish_project_roots_in_cp1252_redirects(self):
        vault, project, env = self.vault, self.root / 'Projelerim İş', self.env
        project.mkdir()
        env = dict(env, PYTHONIOENCODING='cp1252')
        for harness, action in (('claude', '--install'), ('opencode', '--print-config'),
                                ('openbot', '--install'), ('openbot', '--uninstall')):
            with self.subTest(harness=harness, action=action):
                done = run_python(vault / 'beyin.py', ['bridge', '--harness', harness,
                                  '--project-root', project, action], vault, env)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('Projelerim İş', done.stdout.decode())

    @unittest.skipUnless(sys.platform == 'linux', 'only Linux keeps a folder name that is not UTF-8')
    def test_bridge_reports_a_folder_name_that_is_not_utf8(self):
        vault, project, env = self.vault, self.root / os.fsdecode(b'proje\xfe'), self.env
        project.mkdir()
        env = dict(env, LC_ALL='C')
        env.pop('PYTHONIOENCODING', None)
        for action in ('--print-config', '--install', '--uninstall'):
            with self.subTest(action=action):
                done = run_python(vault / 'beyin.py', ['bridge', '--harness', 'openbot',
                                  '--project-root', project, action], vault, env)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('proje\\udcfe', done.stdout.decode())
                json.loads(done.stdout)
    def test_an_embedded_bridge_call_leaves_the_callers_stream_alone(self):
        root, vault, state, env = self.root, self.vault, self.state, self.env
        project = root / 'proje'
        project.mkdir()
        script = root / 'embed.py'
        script.write_text('import sys\n' 'sys.path.insert(0, sys.argv[1])\n' 'import beyin_v3_cli\n'
            'beyin_v3_cli.main(["--vault", sys.argv[2], "--state", sys.argv[3], "bridge", "--harness", "claude",\n'
            '                   "--project-root", sys.argv[4], "--print-config"], return_result=True)\n'
            'sys.stderr.write(sys.stdout.encoding + "/" + sys.stdout.errors)\n', encoding='utf-8')
        done = run_python(script, [vault / '.claude/scripts', vault, state, project], vault,
                          dict(env, PYTHONIOENCODING='cp1254:replace'))
        self.assertEqual(done.stderr.decode(), 'cp1254/replace', done.stdout)
