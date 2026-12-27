"""The installed human entry preserves source text in redirected output."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python


class InstalledHumanUtf8Test(unittest.TestCase):
    def test_recap_preserves_turkish_emoji_and_source_in_cp1252_redirects(self):
        with ScratchDirectory(prefix='v3-entry-utf8-') as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            source = 'notes/Çığ 😀.md'
            summary = 'İş tamamlandı; çığ ve şüphe 😀'
            path = vault / source
            path.parent.mkdir()
            path.write_text('# Kaynak\n', encoding='utf-8')
            receipt = run_python(vault / 'beyin.py',
                                 ['receipt', '--event-id', 'utf8-recap', '--summary', summary,
                                  '--ref', source], vault, env)
            self.assertEqual(receipt.returncode, 0, receipt.stderr)

            env = dict(env, PYTHONIOENCODING='cp1252:replace')
            command = [sys.executable, str(vault / 'beyin.py'), 'recap', '--human']
            for mode in ('pipe', 'file'):
                with self.subTest(mode=mode):
                    if mode == 'pipe':
                        done = subprocess.run(command, cwd=vault, env=env,
                                              capture_output=True, timeout=60)
                        output = done.stdout
                    else:
                        target_path = root / 'recap.txt'
                        with target_path.open('wb') as target:
                            done = subprocess.run(command, cwd=vault, env=env, stdout=target,
                                                  stderr=subprocess.PIPE, timeout=60)
                        output = target_path.read_bytes()
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn(summary.encode('utf-8'), output)
                    self.assertIn(source.encode('utf-8'), output)

    def test_redirected_errors_are_utf8_without_human(self):
        with ScratchDirectory(prefix='v3-entry-stderr-') as tmp:
            root = Path(tmp)
            vault, state, folder = root / 'vault', root / 'state', root / 'klasör'
            vault.mkdir()
            folder.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            env = dict(env, PYTHONIOENCODING='cp1254')
            env.pop('PYTHONUTF8', None)
            for args, code, expected in ((['serach'], 2, 'çalıştırın'),
                                         (['ingest-server', '--token-file', folder], 2, 'token dosyası'),
                                         (['rollback'], 0, 'Dikkat: bu kasada önceki')):  # last: it uninstalls
                with self.subTest(command=args[0]):
                    done = run_python(vault / 'beyin.py', args, vault, env)
                    self.assertEqual(done.returncode, code, done.stderr)
                    self.assertIn(expected, done.stderr.decode('utf-8'))

    def test_bridge_management_reports_turkish_project_roots_in_cp1252_redirects(self):
        with tempfile.TemporaryDirectory(prefix='v3-bridge-utf8-') as tmp:
            root = Path(tmp).resolve()  # macOS reaches it through a link, and OpenBot refuses links
            vault, state, project = root / 'vault', root / 'state', root / 'Projelerim İş'
            vault.mkdir()
            project.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            env = dict(env, PYTHONIOENCODING='cp1252')
            for harness, action in (('claude', '--install'), ('opencode', '--print-config'),
                                    ('openbot', '--install'), ('openbot', '--uninstall')):
                with self.subTest(harness=harness, action=action):
                    done = run_python(vault / 'beyin.py', ['bridge', '--harness', harness,
                                      '--project-root', project, action], vault, env)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn('Projelerim İş', done.stdout.decode('utf-8'))

    @unittest.skipUnless(sys.platform == 'linux', 'only Linux keeps a folder name that is not UTF-8')
    def test_bridge_reports_a_folder_name_that_is_not_utf8(self):
        with tempfile.TemporaryDirectory(prefix='v3-bridge-bytes-') as tmp:
            root = Path(tmp)
            vault, state, project = root / 'vault', root / 'state', root / os.fsdecode(b'proje\xfe')
            vault.mkdir()
            project.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            env = dict(env, LC_ALL='C')
            env.pop('PYTHONIOENCODING', None)
            for action in ('--print-config', '--install', '--uninstall'):
                with self.subTest(action=action):
                    done = run_python(vault / 'beyin.py', ['bridge', '--harness', 'openbot',
                                      '--project-root', project, action], vault, env)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn('proje\\udcfe', done.stdout.decode('utf-8'))
                    json.loads(done.stdout)

    def test_an_embedded_bridge_call_leaves_the_callers_stream_alone(self):
        with tempfile.TemporaryDirectory(prefix='v3-bridge-embedded-') as tmp:
            root = Path(tmp)
            vault, state, project = root / 'vault', root / 'state', root / 'proje'
            vault.mkdir()
            project.mkdir()
            env = isolated_env(root / 'home')
            self.assertEqual(install(vault, state, env).returncode, 0)
            script = root / 'embed.py'
            script.write_text(
                'import sys\n'
                'sys.path.insert(0, sys.argv[1])\n'
                'import beyin_v3_cli\n'
                'beyin_v3_cli.main(["--vault", sys.argv[2], "--state", sys.argv[3], "bridge", "--harness", "claude",\n'
                '                   "--project-root", sys.argv[4], "--print-config"], return_result=True)\n'
                'sys.stderr.write(sys.stdout.encoding + "/" + sys.stdout.errors)\n', encoding='utf-8')
            done = run_python(script, [vault / '.claude/scripts', vault, state, project], vault,
                              dict(env, PYTHONIOENCODING='cp1254:replace'))
            self.assertEqual(done.stderr.decode('utf-8'), 'cp1254/replace', done.stdout)


if __name__ == '__main__':
    unittest.main()
