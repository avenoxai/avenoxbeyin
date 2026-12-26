#!/usr/bin/env python3
"""Errors of the command line: --json keeps them JSON (#417), files are named, Turkish letters stay readable (#587)."""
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
from v3_in_process import run_here
from v3_package_helpers import (ROOT, ScratchDirectory, inherited_env, install, isolated_env, run_python, snapshot)

CLI = ROOT / 'scripts/beyin_v3.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402

PIN, PREFERENCES = '.beyin-runtime.json', '.beyin-preferences.json'
QUIET = {'BEYIN_V3_NO_SPAWN': '1', 'BEYIN_UPDATES_OFF': '1'}


def escaped(text):
    """The \\u-escaped form ensure_ascii=True wrote before #587."""
    return json.dumps(text)[1:-1].encode('ascii')


def load(path):
    spec = importlib.util.spec_from_file_location('error_reporting_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ErrorFixture(unittest.TestCase):
    def assertError(self, done, code, channel, text='', *, characters=False):
        """One JSON error on this stream and nothing on the other; characters: also readable as UTF-8 there."""
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        raw, other = (done.stderr, done.stdout) if channel == 'stderr' else (done.stdout, done.stderr)
        self.assertEqual(other, b'')
        error = json.loads(raw.decode('utf-8'))
        self.assertIn(text, error['message'])
        if characters:
            self.assertIn(text.encode('utf-8'), raw)
            self.assertNotIn(escaped(text), raw)
        return error

    def assertHelp(self, done):
        self.assertEqual(done.returncode, 0)
        self.assertIn(b'usage:', done.stdout)
        self.assertEqual(done.stderr.strip(), b'')


class SourceCliErrorTest(ErrorFixture):
    def setUp(self):
        temp = ScratchDirectory(prefix='v3-error-reporting-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.place = ['--vault', str(self.vault), '--state', str(self.state)]

    def run_cli(self, *args, run=run_here):
        return run(CLI, args, ROOT, inherited_env(**QUIET))

    def run_under(self, encoding, *args):
        """A real process whose streams have the legacy code page a piped Windows console gives Python."""
        return run_python(CLI, [*self.place, *args], ROOT, inherited_env(PYTHONIOENCODING=encoding, **QUIET))

    def test_usage_errors_are_json_with_exit_2_and_write_nothing(self):
        before = snapshot(self.vault)
        for args, says in ((['invalid-command'], 'invalid choice'), ([], 'command'),
                           (['sync', '--nonexistent-flag'], 'unrecognized arguments'),
                           (['receipt', '--file', 'test.json', '--event-id', 'ev-1'],
                            '--file cannot be combined with receipt flags'),
                           (['recap', '--days', 'abc'], 'abc'),
                           (['bridge', '--harness', 'claude', '--install'], '--project-root is required')):
            with self.subTest(args=args):
                run = run_python if args and args[0] in ('invalid-command', 'bridge') else run_here
                done = self.run_cli(*self.place, '--json', *args, run=run)
                self.assertEqual(self.assertError(done, 2, 'stderr', says)['error'], 'SystemExit')
        self.assertEqual(self.assertError(self.run_cli('--json', 'sync'), 2, 'stderr')['error'], 'SystemExit')
        # The documented stdout contract of the note commands takes precedence.
        done = self.run_cli(*self.place, '--json', 'note-read')
        self.assertEqual(self.assertError(done, 64, 'stdout')['status'], 'usage_error')
        human = self.run_cli(*self.place)
        self.assertEqual((human.returncode, human.stdout), (2, b''))
        self.assertIn(b'the following arguments are required', human.stderr)
        self.assertHelp(self.run_cli(*self.place, '--json', '--help'))
        self.assertEqual(snapshot(self.vault), before)
        self.assertFalse(self.state.exists())

    def test_note_read_says_whether_the_note_exists_and_must_exist_is_an_error(self):
        note, missing = 'Görüşmeler/Not.md', 'Görüşmeler/Yok.md'
        (self.vault / note).parent.mkdir()
        (self.vault / note).write_bytes('# Görüşme notu\n'.encode('utf-8'))
        for args, expected in (((missing,), (False, None)), ((note,), (True, '# Görüşme notu\n')),
                               (('--must-exist', note), (True, '# Görüşme notu\n'))):
            done = self.run_cli(*self.place, 'note-read', *args)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            answer = json.loads(done.stdout)
            self.assertEqual((answer['source'], answer['exists'], answer['content']), (args[-1], *expected))
            self.assertEqual(answer['sha256'] is None, args == (missing,))
        # Exit 1 and status error, the documented note error; exit 2 stays "conflict".
        error = self.assertError(self.run_cli(*self.place, 'note-read', missing, '--must-exist'), 1, 'stdout')
        self.assertEqual((error['status'], error['error']), ('error', 'FileNotFoundError'))
        self.assertEqual(error['message'], 'note not found: ' + missing)
        self.assertFalse((self.vault / missing).exists())

    def test_error_json_keeps_real_characters_as_utf8_under_a_legacy_code_page(self):
        for encoding in ('cp1252', 'ascii'):
            for args, code, channel, text in (
                    # Generic command error on stderr; note commands keep their JSON contract on stdout.
                    (('--json', 'task-update', '--file', self.root / 'Şifre-yok.json'), 1, 'stderr', 'Şifre-yok.json'),
                    (('note-edit', '--file', self.root / 'Müşteri.json'), 1, 'stdout', 'Müşteri.json'),
                    # Usage errors: argparse in --json mode, and the note usage error.
                    (('--json', 'recap', '--days', 'ş'), 2, 'stderr', "invalid int value: 'ş'"),
                    (('note-read', 'x.md', '--şifre'), 64, 'stdout', '--şifre')):
                with self.subTest(encoding=encoding, args=args[:2]):
                    self.assertError(self.run_under(encoding, *args), code, channel, text, characters=True)

    def degraded_vault(self):
        """One good record and one unparseable source in a Turkish folder, which every sync names."""
        (self.vault / 'ok.md').write_text('---\n{"id":"ok-1","kind":"fact","status":"active"}\n---\nfine\n',
                                          encoding='utf-8')
        (self.vault / 'Görüşmeler').mkdir()
        (self.vault / 'Görüşmeler' / 'Şema.md').write_text('---\n{"id": bad\n---\nbroken\n', encoding='utf-8')
        return 'Görüşmeler/Şema.md'

    def test_history_degraded_warning_keeps_real_characters(self):
        source = self.degraded_vault()
        for encoding in ('cp1252', 'ascii'):
            with self.subTest(encoding=encoding):
                done = self.run_under(encoding, 'history', 'ok-1')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(source.encode('utf-8'), done.stderr)
                self.assertNotIn(escaped(source), done.stderr)
                warning = json.loads(done.stderr.decode('utf-8'))['source_sync']
                self.assertEqual((warning['status'], warning['warning_count']), ('degraded', 1))
                self.assertEqual(warning['warnings'][0]['source'], source)
                # The stdout contract is unchanged: an ASCII JSON list.
                self.assertIsInstance(json.loads(done.stdout.decode('ascii')), list)

    def embedded(self, *args, encoding, errors='strict', wrapper=io.TextIOWrapper, **options):
        """main() as beyin.py calls it: what it returns, and the bytes on the caller's own two streams."""
        with closing(wrapper(io.BytesIO(), encoding=encoding, errors=errors)) as stdout, \
             closing(wrapper(io.BytesIO(), encoding=encoding, errors=errors)) as stderr, \
             patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
             patch.object(sys, 'stdin', io.StringIO()), patch.dict(os.environ, QUIET):
            answer = load(CLI).main([*self.place, *map(str, args)], **options)
            for stream in (stdout, stderr):
                stream.flush()
                self.assertEqual((stream.encoding, stream.errors), (encoding, errors))
            return answer, stdout.buffer.getvalue(), stderr.buffer.getvalue()

    def test_embedded_history_warning_uses_the_callers_stream_as_it_is(self):
        # Real characters only where the caller's stream already writes UTF-8; a legacy code page
        # gets the escaped (ASCII) form.
        source = self.degraded_vault()
        for encoding, expected in (('utf-8', source.encode('utf-8')), ('cp1252', escaped(source))):
            with self.subTest(encoding=encoding):
                (result, code), out, err = self.embedded('history', 'ok-1', encoding=encoding, errors='replace',
                                                         return_result=True)
                self.assertEqual(code, 0, result)
                self.assertIsInstance(result, list)
                self.assertEqual(out, b'')
                self.assertIn(expected, err)
                self.assertEqual(json.loads(err.decode('utf-8'))['source_sync']['warnings'][0]['source'], source)

    def test_embedded_error_returns_the_result_and_leaves_caller_streams_alone(self):
        for args, code, kind, says in ((('task-update', '--file', self.root / 'Şifre-yok.json'), 1,
                                        'FileNotFoundError', 'Şifre-yok.json'),
                                       (('--json',), 2, 'SystemExit', 'command')):
            with self.subTest(kind):
                (error, returned), out, err = self.embedded(*args, encoding='cp1252', errors='backslashreplace',
                                                            return_result=True)
                self.assertEqual((returned, error['error'], out, err), (code, kind, b'', b''))
                self.assertIn(says, error['message'])

    def test_stream_that_cannot_take_utf8_still_gets_valid_escaped_json(self):
        class FixedEncoding(io.TextIOWrapper):
            def reconfigure(self, **_):
                raise io.UnsupportedOperation('fixed encoding')
        code, out, err = self.embedded('task-update', '--file', self.root / 'Şifre-yok.json', encoding='ascii',
                                       wrapper=FixedEncoding)
        self.assertEqual((code, out), (1, b''))
        self.assertIn('Şifre-yok.json', json.loads(err.decode('ascii'))['message'])

    def test_hidden_and_reordering_characters_stay_escaped(self):
        # A bidi override, a line separator, a control character a terminal acts on (DEL, the C1 range with
        # the 8-bit CSI) or a lone surrogate would hide or reorder text, drive the terminal, or break UTF-8.
        value = {'message': 'Erişim \N{RIGHT-TO-LEFT OVERRIDE}engellendi\N{LINE SEPARATOR}'
                            ' \ud800 \U000e0001 \U0001f600 \x7f \x85 \x9b'}
        text = load(CLI).readable_json(value)
        self.assertEqual(json.loads(text), value)
        for shown in ('Erişim', '\U0001f600', '\\u202e', '\\u2028', '\\ud800', '\\udb40\\udc01', '\\u007f', '\\u0085',
                      '\\u009b'):
            self.assertIn(shown, text)
        self.assertFalse(any(0x7f <= ord(ch) <= 0x9f for ch in text), text)
        text.encode('utf-8')  # never a lone surrogate on the stream
        # argparse names an unknown option without repr(), so the raw character reaches the JSON.
        for option, shown in (('--a\N{RIGHT-TO-LEFT OVERRIDE}b', b'--a\\u202eb'),
                              ('--a\x9bb\x7fc', b'--a\\u009bb\\u007fc')):
            with self.subTest(option=ascii(option)):
                done = self.run_under('cp1252', 'note-read', 'x.md', option)
                error = self.assertError(done, 64, 'stdout')
                self.assertNotIn(option.encode('utf-8'), done.stdout)
                self.assertIn(shown, done.stdout)
                self.assertEqual(error['message'], 'unrecognized arguments: ' + option)


class BrokenFileErrorTest(unittest.TestCase):
    """Every reader of a settings file names the broken one; the bridge and Hermes read the pin themselves."""

    def setUp(self):
        temp = ScratchDirectory(prefix='v3-broken-file-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.vault, self.project, self.state = root / 'Beyin Kasası', root / 'Proje Örnek', root / 'state'
        self.vault.mkdir()
        self.project.mkdir()

    def call_bridge(self, *args, stdin=''):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            code = bridge.main(['--vault', str(self.vault), '--harness', 'codex', *args])
        return code, out.getvalue().strip(), err.getvalue()

    def test_unparseable_settings_name_the_file_and_keep_the_error_type(self):
        for name, read in ((PREFERENCES, preferences.read),
                           ('.beyin-daily-layout.json', preferences.read_daily_layout)):
            for raw, kind in ((b'{"auto_sync": }', json.JSONDecodeError), (b'{"a": "\xff"}', UnicodeDecodeError)):
                with self.subTest(name=name, raw=raw):
                    (self.vault / name).write_bytes(raw)
                    with self.assertRaises(kind) as caught:
                        read(self.vault)
                    self.assertIn(name, str(caught.exception))
        broken = b'{"auto_sync": }'
        (self.vault / PREFERENCES).write_bytes(broken)
        with self.assertRaisesRegex(json.JSONDecodeError, r'^\.beyin-preferences\.json is not valid JSON: '
                                                          r'Expecting value: line 1 column 15 \(char 14\)$'):
            preferences.save(self.vault, {'auto_sync': False})
        # A malformed user file is reported, never overwritten.
        self.assertEqual((self.vault / PREFERENCES).read_bytes(), broken)

    def test_bridge_and_hermes_name_an_unparseable_runtime_file(self):
        hermes = load(SCRIPTS / 'beyin_v3_hermes.py')
        project = ('--project-root', str(self.project))
        for raw, kind, expected in (
                (b'{"state": }', json.JSONDecodeError,
                 PIN + ' is not valid JSON: Expecting value: line 1 column 11 (char 10)'),
                (b'{"state": "\xff"}', UnicodeDecodeError,
                 "'utf-8' codec can't decode byte 0xff in position 11: invalid start byte (" + PIN + ' is not UTF-8)')):
            with self.subTest(raw=raw):
                (self.vault / PIN).write_bytes(raw)
                # A management call reports the error; a hook call stays quiet and never blocks the host.
                code, out, err = self.call_bridge(*project, '--print-config')
                self.assertEqual((code, out), (1, ''))
                self.assertIn('Bridge error: ' + expected, err)
                self.assertEqual(self.call_bridge(*project, stdin='{}'), (0, '{}', ''))
                # Hermes' register() logs the class of the exception.
                with self.assertRaises(kind) as caught:
                    hermes.make_hooks(self.vault)
                self.assertEqual(str(caught.exception), expected)
                with self.assertLogs(hermes.LOGGER, 'WARNING') as logged:
                    hermes.register(object(), vault=str(self.vault))
                self.assertIn('(' + kind.__name__ + ')', logged.output[0])

    def test_bridge_and_hermes_read_a_runtime_pin_saved_with_a_bom(self):
        # beyin.py accepts a pin saved by Notepad or PowerShell 5; these two readers refused it.
        (self.vault / PIN).write_bytes(b'\xef\xbb\xbf' + json.dumps({'state': str(self.state)}).encode('utf-8'))
        self.assertEqual(load(SCRIPTS / 'beyin_v3_hermes.py')._runtime(self.vault), self.state)
        code, out, err = self.call_bridge('--project-root', str(self.project), '--print-config')
        self.assertEqual(code, 0, err)
        # Every hook command names the state from the pin. On Windows a command is
        # powershell.exe -EncodedCommand <base64 of UTF-16LE>, so it is decoded first.
        commands = [decoded_command(hook['command']) for groups in json.loads(out)['hooks'].values()
                    for group in groups for hook in group['hooks']]
        self.assertTrue(commands, out)
        for command in commands:
            self.assertIn(str(self.state), command)
        seen = {}
        with patch.object(bridge, 'uninstall_bridge', lambda harness, **kw: seen.update(kw) or {}):
            self.assertEqual(self.call_bridge('--uninstall')[0], 0)
        self.assertEqual(Path(seen['state']), self.state)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_pipe_at_the_runtime_pin_never_blocks_the_bridge_or_hermes(self):
        os.mkfifo(self.vault / PIN)
        probe = ('import sys; sys.path.insert(0, sys.argv[1]); import importlib.util as u\n'
                 's = u.spec_from_file_location("h", sys.argv[1] + "/beyin_v3_hermes.py"); h = u.module_from_spec(s)\n'
                 's.loader.exec_module(h)\n'
                 'try:\n    h._runtime(sys.argv[2])\nexcept OSError:\n    print("hermes refused")\n'
                 'import beyin_v3_bridge as b\n'
                 'sys.exit(b.main(["--vault", sys.argv[2], "--harness", "codex", "--project-root", sys.argv[3]]))\n')
        try:
            done = subprocess.run([sys.executable, '-c', probe, str(SCRIPTS), str(self.vault), str(self.project)],
                                  input=b'{}', capture_output=True, timeout=30, env=inherited_env())
        except subprocess.TimeoutExpired:
            self.fail('a pipe at .beyin-runtime.json blocked the reader')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.decode('utf-8').split(), ['hermes', 'refused', '{}'])


class InstalledEntryErrorTest(ErrorFixture):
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

    def run_entry(self, *args, run=run_here, **env):
        return run(self.vault / 'beyin.py', args, self.vault, dict(self.env, **env))

    def broken(self, name, raw):
        path = self.vault / name
        original = path.read_bytes() if path.exists() else None
        path.write_bytes(raw)
        self.addCleanup(lambda: path.write_bytes(original) if original is not None else path.unlink())

    def test_usage_errors_are_json_with_exit_2_and_touch_nothing(self):
        before = snapshot(self.vault), snapshot(self.state)
        for args, says in ((('--json', 'invalid-command'), 'invalid choice'),
                           (('--json', 'update', '--nonexistent-flag'), 'unrecognized arguments'),
                           (('update', '--json', '--metadata-only'), ''), (('rollback', '--json', '--check'), ''),
                           (('recover', '--json', '--nonexistent-flag'), '')):
            with self.subTest(args=args):
                run = run_python if args[0] in ('rollback', 'recover') else run_here
                error = self.assertError(self.run_entry(*args, run=run), 2, 'stderr', says)
                self.assertEqual(error['error'], 'SystemExit')
        self.assertHelp(self.run_entry('--json', '--help'))
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_broken_runtime_file_is_named_in_json_and_human_mode(self):
        self.broken(PIN, b'{"state": }')
        says = PIN + ' geçerli JSON değil (Expecting value: line 1 column 11'
        done = self.run_entry('doctor', '--json', run=run_python, PYTHONIOENCODING='utf-8')
        self.assertEqual(self.assertError(done, 1, 'stderr', says, characters=True)['error'], 'ValueError')
        human = self.run_entry('doctor', '--human')
        self.assertEqual((human.returncode, human.stdout), (1, b''))
        self.assertIn(says, human.stderr.decode('utf-8'))

    def test_broken_preferences_file_is_named_by_the_installed_cli(self):
        self.broken(PREFERENCES, b'{"auto_sync": }')
        says = PREFERENCES + ' is not valid JSON: '
        error = self.assertError(self.run_entry('--json', 'preferences'), 1, 'stderr')
        self.assertEqual(error['error'], 'JSONDecodeError')
        self.assertTrue(error['message'].startswith(says), error)
        self.assertIn('--profile', error['hint'])
        # Doctor names the same file and its reason as one item and keeps reporting the rest.
        done = self.run_entry('--json', 'doctor')
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout.decode('utf-8'))
        [item] = [item for item in report['damaged_files'] if item['file'] == PREFERENCES]
        self.assertTrue(item['reason'].startswith('JSONDecodeError: ' + says), item)
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual((self.vault / PREFERENCES).read_bytes(), b'{"auto_sync": }')

    def test_entry_point_errors_keep_real_characters_under_a_legacy_code_page(self):
        def update(*args):
            return self.run_entry('--json', 'update', *args, run=run_python, PYTHONIOENCODING='cp1252')
        done = update('--package', self.root / 'Şifre-paket.zip')
        self.assertError(done, 1, 'stderr', 'Şifre-paket.zip', characters=True)
        self.assertError(update('--şifre'), 2, 'stderr', '--şifre', characters=True)
        # The entry point's own print_error escapes control characters a terminal acts on (C1, DEL).
        option = '--a\x9bb\x7fc'
        done = update(option)
        self.assertError(done, 2, 'stderr', option)
        self.assertNotIn(option.encode('utf-8'), done.stderr)
        self.assertIn(b'--a\\u009bb\\u007fc', done.stderr)


if __name__ == '__main__':
    unittest.main()
