"""Error reporting (#587): a missing note is said, a broken settings file names itself, and an
error a person reads keeps its Turkish characters as UTF-8 instead of \\u escapes.

The legacy code page cases set PYTHONIOENCODING, the same text layer a piped Windows console
(cp1254, cp1252) gives Python; the JSON must stay valid UTF-8 there and must not crash.
"""
from contextlib import closing, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_hook_reconcile_test import decoded_command
from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'scripts/beyin_v3.py'
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_preferences as preferences  # noqa: E402


def escaped(text):
    """The \\u-escaped form ensure_ascii=True wrote before #587."""
    return json.dumps(text)[1:-1].encode('ascii')


def load_cli():
    spec = importlib.util.spec_from_file_location('error_reporting_cli', CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SourceCliErrorTest(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory(prefix='v3-error-reporting-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()

    def run_cli(self, *args, encoding='utf-8'):
        # None: UTF-8 mode, as Python 3.15 and the global command start, below a shell with another code page.
        how = dict(PYTHONIOENCODING=encoding) if encoding else dict(PYTHONUTF8='1', LC_ALL='C')
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', **how)
        if not encoding:
            env.pop('PYTHONIOENCODING', None)
        return subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                               *map(str, args)], capture_output=True, stdin=subprocess.DEVNULL, env=env, timeout=60)

    def test_note_read_says_whether_the_note_exists_and_must_exist_is_an_error(self):
        note = self.vault / 'Görüşmeler' / 'Not.md'
        note.parent.mkdir()
        note.write_bytes('# Görüşme notu\n'.encode('utf-8'))
        missing = self.run_cli('note-read', 'Görüşmeler/Yok.md')
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertEqual(json.loads(missing.stdout),
                         {'source': 'Görüşmeler/Yok.md', 'exists': False, 'sha256': None, 'content': None})
        found = json.loads(self.run_cli('note-read', 'Görüşmeler/Not.md').stdout)
        self.assertEqual((found['exists'], found['content']), (True, '# Görüşme notu\n'))

        # Exit 1 and status error, the documented note error; exit 2 stays "conflict".
        refused = self.run_cli('note-read', 'Görüşmeler/Yok.md', '--must-exist')
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertEqual(refused.stderr, b'')
        error = json.loads(refused.stdout.decode('utf-8'))
        self.assertEqual((error['status'], error['error']), ('error', 'FileNotFoundError'))
        self.assertEqual(error['message'], 'note not found: Görüşmeler/Yok.md')
        self.assertFalse((self.vault / 'Görüşmeler/Yok.md').exists())
        present = self.run_cli('note-read', '--must-exist', 'Görüşmeler/Not.md')
        self.assertEqual(present.returncode, 0, present.stdout + present.stderr)
        self.assertEqual(json.loads(present.stdout), found)

    def test_error_json_keeps_real_characters_as_utf8_under_a_legacy_code_page(self):
        request = self.root / 'Şifre-yok.json'
        for encoding in ('cp1252', 'ascii'):
            with self.subTest(encoding=encoding):
                cases = (
                    # Generic command error on stderr.
                    (('--json', 'task-update', '--file', request), 1, 'stderr', 'Şifre-yok.json'),
                    # Note commands keep their JSON contract on stdout.
                    (('note-edit', '--file', self.root / 'Müşteri.json'), 1, 'stdout', 'Müşteri.json'),
                    # Usage errors: argparse in --json mode, and the note usage error (exit 64).
                    (('--json', 'recap', '--days', 'ş'), 2, 'stderr', "invalid int value: 'ş'"),
                    (('note-read', 'x.md', '--şifre'), 64, 'stdout', '--şifre'),
                )
                for args, code, channel, text in cases:
                    with self.subTest(args=args[:2]):
                        done = self.run_cli(*args, encoding=encoding)
                        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                        raw = done.stderr if channel == 'stderr' else done.stdout
                        other = done.stdout if channel == 'stderr' else done.stderr
                        self.assertEqual(other, b'')
                        self.assertIn(text.encode('utf-8'), raw)
                        self.assertNotIn(escaped(text), raw)
                        self.assertIn(text, json.loads(raw.decode('utf-8'))['message'])

    def degraded_vault(self):
        """One good record and one unparseable source in a Turkish folder: sync is degraded and
        names that source in its warnings."""
        (self.vault / 'ok.md').write_text('---\n{"id":"ok-1","kind":"fact","status":"active"}\n---\nfine\n',
                                          encoding='utf-8')
        (self.vault / 'Görüşmeler').mkdir()
        (self.vault / 'Görüşmeler' / 'Şema.md').write_text('---\n{"id": bad\n---\nbroken\n', encoding='utf-8')
        return 'Görüşmeler/Şema.md'

    def test_history_degraded_warning_keeps_real_characters(self):
        # The second site the report names (3.12.0 beyin_v3_cli.py:1766): the history command's
        # source_sync warning on stderr carries vault paths a person reads.
        source = self.degraded_vault()
        for encoding in ('cp1252', 'ascii'):
            with self.subTest(encoding=encoding):
                done = self.run_cli('history', 'ok-1', encoding=encoding)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(source.encode('utf-8'), done.stderr)
                self.assertNotIn(escaped(source), done.stderr)
                warning = json.loads(done.stderr.decode('utf-8'))['source_sync']
                self.assertEqual((warning['status'], warning['warning_count']), ('degraded', 1))
                self.assertEqual(warning['warnings'][0]['source'], source)
                # The stdout contract is unchanged: an ASCII JSON list.
                self.assertIsInstance(json.loads(done.stdout.decode('ascii')), list)

    def test_embedded_history_warning_uses_the_callers_stream_as_it_is(self):
        # beyin.py runs history in human mode through main(return_result=True): the warning still
        # goes to the caller's stderr, which keeps its encoding. Real characters only where that
        # stream already writes UTF-8; a legacy code page gets the escaped (ASCII) form.
        source = self.degraded_vault()
        cli = load_cli()
        for encoding, expected in (('utf-8', source.encode('utf-8')), ('cp1252', escaped(source))):
            with self.subTest(encoding=encoding):
                with closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='replace')) as stdout, \
                     closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='replace')) as stderr:
                    with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                         patch.object(sys, 'stdin', io.StringIO()), \
                         patch.dict(os.environ, BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'):
                        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                                                 'history', 'ok-1'], return_result=True)
                        stderr.flush()
                    self.assertEqual(code, 0, result)
                    self.assertIsInstance(result, list)
                    self.assertEqual((stdout.encoding, stderr.encoding, stderr.errors), (encoding, encoding, 'replace'))
                    self.assertEqual(stdout.buffer.getvalue(), b'')
                    raw = stderr.buffer.getvalue()
                    self.assertIn(expected, raw)
                    self.assertEqual(json.loads(raw.decode('utf-8'))['source_sync']['warnings'][0]['source'], source)

    def test_results_carry_turkish_letters_and_plain_ascii_in_another_encoding(self):
        note = self.vault / 'şişe.md'
        note.write_bytes('# Şişe\n\nSırlı çömlek 🏺 \u202eters\u202c 12\u00a0TL s\u0327\r\n'.encode('utf-8'))
        self.run_cli('sync')
        for command in (('note-read', 'şişe.md'), ('context', 'çömlek', '--no-sync'), ('context', 'çömlek', '--no-sync', '--list')):
            with self.subTest(command):
                shown, plain, mode = (self.run_cli(*command, encoding=encoding).stdout for encoding in ('utf-8', 'cp1254', None))
                self.assertEqual(mode, plain)
                self.assertIn('Sırlı çömlek 🏺 \\u202eters\\u202c 12\\u00a0TL s\\u0327', shown.decode('utf-8'))
                self.assertEqual(json.loads(plain.decode('ascii')), json.loads(shown))

    def test_hidden_and_reordering_characters_stay_escaped(self):
        # Turkish letters print as they are; a bidi override, a line separator, a control
        # character a terminal acts on (DEL, the C1 range with the 8-bit CSI) or a lone surrogate
        # would hide or reorder text, drive the terminal, or break UTF-8, so it stays escaped.
        value = {'message': 'Erişim \N{RIGHT-TO-LEFT OVERRIDE}engellendi\N{LINE SEPARATOR}'
                            ' \ud800 \U000e0001 \U0001f600 \x7f \x85 \x9b'}
        text = load_cli().readable_json(value)
        self.assertEqual(json.loads(text), value)
        self.assertIn('Erişim', text)
        self.assertIn('\U0001f600', text)
        for hidden in ('\\u202e', '\\u2028', '\\ud800', '\\udb40\\udc01', '\\u007f', '\\u0085', '\\u009b'):
            self.assertIn(hidden, text)
        self.assertFalse(any(0x7f <= ord(ch) <= 0x9f for ch in text), text)
        text.encode('utf-8')  # never a lone surrogate on the stream
        # argparse names an unknown option without repr(), so the raw character reaches the JSON.
        for option, shown in (('--a\N{RIGHT-TO-LEFT OVERRIDE}b', b'--a\\u202eb'), ('--a\x9bb\x7fc', b'--a\\u009bb\\u007fc')):
            with self.subTest(option=ascii(option)):
                done = self.run_cli('note-read', 'x.md', option, encoding='cp1252')
                self.assertEqual(done.returncode, 64, done.stdout + done.stderr)
                self.assertNotIn(option.encode('utf-8'), done.stdout)
                self.assertIn(shown, done.stdout)
                self.assertEqual(json.loads(done.stdout)['message'], 'unrecognized arguments: ' + option)

    def test_embedded_error_returns_the_result_and_leaves_caller_streams_alone(self):
        cli = load_cli()
        with closing(io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='backslashreplace')) as stdout, \
             closing(io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='backslashreplace')) as stderr:
            with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                 patch.object(sys, 'stdin', io.StringIO()):
                error, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                                        'task-update', '--file', str(self.root / 'Şifre-yok.json')],
                                       return_result=True)
            self.assertEqual((code, error['error']), (1, 'FileNotFoundError'))
            self.assertIn('Şifre-yok.json', error['message'])
            self.assertEqual((stdout.encoding, stderr.encoding), ('cp1252', 'cp1252'))
            self.assertEqual((stdout.buffer.getvalue(), stderr.buffer.getvalue()), (b'', b''))

    def test_stream_that_cannot_take_utf8_still_gets_valid_escaped_json(self):
        class FixedEncoding(io.TextIOWrapper):
            def reconfigure(self, **_):
                raise io.UnsupportedOperation('fixed encoding')

        cli = load_cli()
        with closing(FixedEncoding(io.BytesIO(), encoding='ascii')) as stdout, \
             closing(FixedEncoding(io.BytesIO(), encoding='ascii')) as stderr:
            with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                 patch.object(sys, 'stdin', io.StringIO()):
                code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                                 'task-update', '--file', str(self.root / 'Şifre-yok.json')])
                stderr.flush()
            self.assertEqual(code, 1)
            self.assertEqual(stdout.buffer.getvalue(), b'')
            error = json.loads(stderr.buffer.getvalue().decode('ascii'))
            self.assertIn('Şifre-yok.json', error['message'])


class SettingsFileErrorTest(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory(prefix='v3-settings-error-')
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)

    def test_unparseable_settings_name_the_file_and_keep_the_error_type(self):
        cases = (('.beyin-preferences.json', preferences.read),
                 ('.beyin-daily-layout.json', preferences.read_daily_layout))
        for name, read in cases:
            for raw, kind in ((b'{"auto_sync": }', json.JSONDecodeError), (b'{"a": "\xff"}', UnicodeDecodeError)):
                with self.subTest(name=name, raw=raw):
                    (self.vault / name).write_bytes(raw)
                    with self.assertRaises(kind) as caught:
                        read(self.vault)
                    self.assertIn(name, str(caught.exception))
                    self.assertIsInstance(caught.exception, ValueError)
        broken = b'{"auto_sync": }'
        (self.vault / '.beyin-preferences.json').write_bytes(broken)
        with self.assertRaisesRegex(json.JSONDecodeError, r'^\.beyin-preferences\.json is not valid JSON: '
                                                          r'Expecting value: line 1 column 15 \(char 14\)$'):
            preferences.save(self.vault, {'auto_sync': False})
        # A malformed user file is reported, never overwritten.
        self.assertEqual((self.vault / '.beyin-preferences.json').read_bytes(), broken)


class RuntimeReaderErrorTest(unittest.TestCase):
    """The bridge and the Hermes plugin read .beyin-runtime.json themselves; a broken file is named."""

    def setUp(self):
        temp = ScratchDirectory(prefix='v3-runtime-reader-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.vault, self.project = root / 'Beyin Kasası', root / 'Proje Örnek'
        self.vault.mkdir()
        self.project.mkdir()

    def test_bridge_and_hermes_name_an_unparseable_runtime_file(self):
        import beyin_v3_bridge as bridge
        spec = importlib.util.spec_from_file_location('error_reporting_hermes',
                                                      ROOT / 'template/.claude/scripts/beyin_v3_hermes.py')
        hermes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hermes)
        args = ['--vault', str(self.vault), '--harness', 'codex', '--project-root', str(self.project)]
        cases = ((b'{"state": }', json.JSONDecodeError,
                  '.beyin-runtime.json is not valid JSON: Expecting value: line 1 column 11 (char 10)'),
                 (b'{"state": "\xff"}', UnicodeDecodeError,
                  "'utf-8' codec can't decode byte 0xff in position 11: invalid start byte"
                  ' (.beyin-runtime.json is not UTF-8)'))
        for raw, kind, expected in cases:
            with self.subTest(raw=raw):
                (self.vault / '.beyin-runtime.json').write_bytes(raw)
                # Management call: the error is reported and names the file.
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, 'stdin', io.StringIO()), redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(bridge.main(args + ['--print-config']), 1)
                self.assertEqual(out.getvalue(), '')
                self.assertIn('Bridge error: ' + expected, err.getvalue())
                # Hook call: still quiet, never blocks the host.
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, 'stdin', io.StringIO('{}')), redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(bridge.main(args), 0)
                self.assertEqual((out.getvalue().strip(), err.getvalue()), ('{}', ''))
                # Same exception type as before (Hermes' register() logs the class), file named.
                with self.assertRaises(kind) as caught:
                    hermes.make_hooks(self.vault)
                self.assertEqual(str(caught.exception), expected)
                with self.assertLogs(hermes.LOGGER, 'WARNING') as logged:
                    hermes.register(object(), vault=str(self.vault))
                self.assertIn('(' + kind.__name__ + ')', logged.output[0])

    def test_bridge_and_hermes_read_a_runtime_pin_saved_with_a_bom(self):
        # beyin.py accepts a pin saved by Notepad or PowerShell 5 (s64); these two readers refused it.
        import beyin_v3_bridge as bridge
        spec = importlib.util.spec_from_file_location('error_reporting_hermes_bom',
                                                      ROOT / 'template/.claude/scripts/beyin_v3_hermes.py')
        hermes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hermes)
        state = (self.vault.parent / 'state').resolve()
        (self.vault / '.beyin-runtime.json').write_bytes(
            b'\xef\xbb\xbf' + json.dumps({'state': str(state)}).encode('utf-8'))
        self.assertEqual(hermes._runtime(self.vault), state)
        args = ['--vault', str(self.vault), '--harness', 'codex', '--project-root', str(self.project)]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO()), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(bridge.main(args + ['--print-config']), 0, err.getvalue())
        # Every hook command names the state from the pin. On Windows a command is
        # powershell.exe -EncodedCommand <base64 of UTF-16LE>, so it is decoded first.
        config = json.loads(out.getvalue())
        commands = [decoded_command(hook['command']) for groups in config['hooks'].values()
                    for group in groups for hook in group['hooks']]
        self.assertTrue(commands, out.getvalue())
        for command in commands:
            self.assertIn(str(state), command)
        seen = {}
        with patch.object(bridge, 'uninstall_bridge', lambda harness, **kw: seen.update(kw) or {}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(bridge.main(['--vault', str(self.vault), '--harness', 'codex', '--uninstall']), 0)
        self.assertEqual(Path(seen['state']), state)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_pipe_at_the_runtime_pin_never_blocks_the_bridge_or_hermes(self):
        os.mkfifo(self.vault / '.beyin-runtime.json')
        probe = ('import sys; sys.path.insert(0, sys.argv[1]); import importlib.util as u\n'
                 's = u.spec_from_file_location("h", sys.argv[1] + "/beyin_v3_hermes.py"); h = u.module_from_spec(s)\n'
                 's.loader.exec_module(h)\n'
                 'try:\n    h._runtime(sys.argv[2])\nexcept OSError:\n    print("hermes refused")\n'
                 'import beyin_v3_bridge as b\n'
                 'sys.exit(b.main(["--vault", sys.argv[2], "--harness", "codex", "--project-root", sys.argv[3]]))\n')
        try:
            done = subprocess.run([sys.executable, '-c', probe, str(ROOT / 'template/.claude/scripts'),
                                   str(self.vault), str(self.project)], input=b'{}', capture_output=True,
                                  timeout=30, env=inherited_env())
        except subprocess.TimeoutExpired:
            self.fail('a pipe at .beyin-runtime.json blocked the reader')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.decode('utf-8').split(), ['hermes', 'refused', '{}'])


class InstalledEntryErrorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-entry-errors-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        cls.vault.mkdir()
        cls.env = dict(isolated_env(cls.root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install(cls.vault, cls.state, cls.env)
        if installed.returncode:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))

    def run_entry(self, *args, encoding='utf-8'):
        return run_python(self.vault / 'beyin.py', args, self.vault, dict(self.env, PYTHONIOENCODING=encoding))

    def broken(self, name, raw):
        path = self.vault / name
        original = path.read_bytes() if path.exists() else None
        path.write_bytes(raw)
        self.addCleanup(lambda: path.write_bytes(original) if original is not None else path.unlink())

    def test_broken_runtime_file_is_named_in_json_and_human_mode(self):
        self.broken('.beyin-runtime.json', b'{"state": }')
        for mode in ('--json', '--human'):
            with self.subTest(mode=mode):
                done = self.run_entry('doctor', mode)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertEqual(done.stdout, b'')
                stderr = done.stderr.decode('utf-8')
                self.assertIn('.beyin-runtime.json geçerli JSON değil (Expecting value: line 1 column 11', stderr)
                if mode == '--json':
                    self.assertEqual(json.loads(stderr)['error'], 'ValueError')

    def test_broken_preferences_file_is_named_by_the_installed_cli(self):
        self.broken('.beyin-preferences.json', b'{"auto_sync": }')
        done = self.run_entry('--json', 'preferences')
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout, b'')
        error = json.loads(done.stderr.decode('utf-8'))
        self.assertEqual(error['error'], 'JSONDecodeError')
        self.assertTrue(error['message'].startswith('.beyin-preferences.json is not valid JSON: '), error)
        self.assertIn('--profile', error['hint'])
        # Doctor names the same file and its reason as one item and keeps reporting the rest.
        done = self.run_entry('--json', 'doctor')
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout.decode('utf-8'))
        [item] = [item for item in report['damaged_files'] if item['file'] == '.beyin-preferences.json']
        self.assertTrue(item['reason'].startswith('JSONDecodeError: .beyin-preferences.json is not valid JSON: '), item)
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual((self.vault / '.beyin-preferences.json').read_bytes(), b'{"auto_sync": }')

    def test_entry_point_errors_keep_real_characters_under_a_legacy_code_page(self):
        package = self.root / 'Şifre-paket.zip'
        cases = ((('--json', 'update', '--package', package), 1, 'Şifre-paket.zip'),
                 (('--json', 'update', '--şifre'), 2, '--şifre'))
        for args, code, text in cases:
            with self.subTest(args=args[1:3]):
                done = self.run_entry(*args, encoding='cp1252')
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(done.stdout, b'')
                self.assertIn(text.encode('utf-8'), done.stderr)
                self.assertNotIn(escaped(text), done.stderr)
                self.assertIn(text, json.loads(done.stderr.decode('utf-8'))['message'])
        # The entry point's own print_error escapes control characters a terminal acts on (C1, DEL).
        option = '--a\x9bb\x7fc'
        done = self.run_entry('--json', 'update', option, encoding='cp1252')
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertNotIn(option.encode('utf-8'), done.stderr)
        self.assertIn(b'--a\\u009bb\\u007fc', done.stderr)
        self.assertIn(option, json.loads(done.stderr.decode('utf-8'))['message'])


if __name__ == '__main__':
    unittest.main()
