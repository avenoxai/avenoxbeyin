from contextlib import nullcontext
import io
import json
import os
import socket
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from v3_package_helpers import inherited_env
from v3_yakala_helpers import (SCRIPTS, TerminalInput, YakalaCase, approved_test_state,  # noqa: F401 (for other tests)
                               fake_dns, yakala as y)
from unittest.mock import patch
import zipfile
from v3_in_process import run_here
from v3_package_helpers import build_package, inherited_env
from v3_yakala_helpers import NO_TOOLS, ROOT, TerminalInput, YakalaCase, fake_dns, yakala

# --- from v3_yakala_defuddle_consent_test.py ---
class DefuddleConsentTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.path = y._defuddle_approval_path(self.state)
        self.path.parent.mkdir(parents=True)
        self.record = {'schema': 1, 'approved': True, 'version': y.DEFUDDLE}
        self.start(patch.object(y, '_HelperNetwork', side_effect=lambda: nullcontext()), fake_dns(),
                   patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')),
                   patch('sys.stderr', io.StringIO()))

    def write(self, record):
        self.path.write_text(json.dumps(record), encoding='utf-8')

    def invoke(self, state):
        info = {}
        text = y.via_defuddle('https://example.com/article', {'npx': 'synthetic-npx'}, info, state=state)
        return text, info

    def assert_refused(self, stream):
        with patch('sys.stdin', stream), patch.object(y, '_run') as run:
            result, info = self.invoke(self.state)
            self.assertIsNone(result)
            self.assertIn('onay', info['uyari'])
        run.assert_not_called()

    def test_only_explicit_boolean_and_supported_integer_schema_grant(self):
        invalid = [[], None, True, 1, 'yes', {}]
        invalid += [dict(self.record, approved=v) for v in ('false', 'true', 1, 0, [], {}, None, False)]
        invalid += [dict(self.record, schema=v) for v in (True, 1.0, '1', 0, 2, None, [], {})]
        invalid += [{k: v for k, v in self.record.items() if k != missing}
                    for missing in ('approved', 'schema', 'version')]
        invalid += [dict(self.record, version='defuddle@0.0.0')]
        for record in invalid:
            with self.subTest(record=record):
                self.write(record)
                before = self.path.read_bytes()
                self.assertFalse(y._defuddle_approval_granted(self.state))
                self.assert_refused(TerminalInput('no\n'))
                self.assertEqual(self.path.read_bytes(), before)

    def test_malformed_unreadable_and_missing_records_deny(self):
        for raw in (b'{', b'\xff', b'', b'[' * 1100 + b']' * 1100, b' ' * 4097):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                self.assertFalse(y._defuddle_approval_granted(self.state))
        with patch.object(os, 'open', side_effect=PermissionError('synthetic unreadable file')):
            self.assertFalse(y._defuddle_approval_granted(self.state))
        self.path.unlink()
        self.assertFalse(y._defuddle_approval_granted(self.state))
        self.path.mkdir()
        self.assertFalse(y._defuddle_approval_granted(self.state))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO')
    def test_fifo_and_regular_file_replaced_by_fifo_never_block(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                if replace:
                    self.write(self.record)
                else:
                    os.mkfifo(self.path)
                code = ("import sys, os; from pathlib import Path; "
                        f"sys.path.insert(0, {str(SCRIPTS)!r}); "
                        "import beyin_v3_yakala as y\n"
                        "real_open = os.open\n"
                        "def replaced(path, flags):\n"
                        "    Path(path).unlink()\n"
                        "    os.mkfifo(path)\n"
                        "    return real_open(path, flags)\n"
                        + ("os.open = replaced\n" if replace else "")
                        + f"print(y._defuddle_approval_granted(Path({str(self.state)!r})))")
                result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                        text=True, env=inherited_env(), timeout=5)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, 'False'), result.stderr)
                self.path.unlink()

    def test_linked_approval_is_not_accepted(self):
        target = self.path.with_name('target.json')
        target.write_text(json.dumps(self.record), encoding='utf-8')
        self.link(self.path, target)
        self.assertFalse(y._defuddle_approval_granted(self.state))
        self.assertEqual(json.loads(target.read_text()), self.record)

    def test_approved_record_is_reused_without_reading_stdin_or_rewriting(self):
        self.write(self.record)
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        with patch('sys.stdin', None), patch.object(y, '_prompt_defuddle_approval', side_effect=AssertionError('cached')), \
                patch.object(y, '_run', return_value=(0, json.dumps({'content': 'article ' * 30}), '')) as run:
            self.assertIsNotNone(self.invoke(self.state)[0])
        run.assert_called_once()
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_missing_state_never_prompts_runs_or_selects_implicit_state(self):
        with patch('sys.stdin', TerminalInput('yes\n')), patch.object(y, '_run') as run, \
                patch.object(y, '_prompt_defuddle_approval') as prompt, \
                patch.object(y, 'resolve_state', side_effect=AssertionError('no implicit state')):
            result, info = self.invoke(None)
        self.assertIsNone(result)
        self.assertIn('state', info['uyari'])
        run.assert_not_called()
        prompt.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_noninteractive_input_is_never_read_even_if_yes_is_ready(self):
        for stream in (None, io.StringIO('yes\n'), Mock(isatty=Mock(return_value=False)),
                       Mock(isatty=Mock(side_effect=OSError('no terminal')))):
            with self.subTest(stream=type(stream).__name__):
                self.assert_refused(stream)
                if isinstance(stream, Mock):
                    stream.readline.assert_not_called()
                elif stream is not None:
                    self.assertEqual(stream.tell(), 0)
        closed = io.StringIO('yes\n')
        closed.close()
        with patch('sys.stdin', closed):
            self.assertFalse(y._prompt_defuddle_approval(self.state))
        self.assertFalse(self.path.exists())

    def test_interactive_denial_eof_interrupt_and_read_error_never_grant(self):
        for response in ('no\n', '', 'yesterday\n', 'yes please\n', '\n', 'yes' + ' ' * 130 + '\n'):
            with self.subTest(response=response):
                self.assert_refused(TerminalInput(response))
        for error in (EOFError(), KeyboardInterrupt(), OSError('read failure'), ValueError('closed stream')):
            with self.subTest(error=type(error).__name__):
                self.assert_refused(Mock(isatty=Mock(return_value=True), readline=Mock(side_effect=error)))
        self.assertFalse(self.path.exists())

    def test_interactive_explicit_consent_persists_original_schema(self):
        for reply in ('e\n', 'EVET\n', ' yes \n', 'Y\n'):
            with self.subTest(reply=reply), patch('sys.stdin', TerminalInput(reply)), \
                    patch.object(y, '_run', return_value=(0, json.dumps({'content': 'article ' * 30}), '')) as run:
                self.assertIsNotNone(self.invoke(self.state)[0])
                run.assert_called_once()
                self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), self.record)
                self.path.unlink()

    def test_cannot_save_consent_never_runs_helper(self):
        with patch('beyin_v3_sync.atomic', side_effect=PermissionError('read-only state')):
            self.assert_refused(TerminalInput('yes\n'))
        self.assertFalse(self.path.exists())

    def test_open_empty_or_partial_stdin_pipe_returns_without_waiting_for_eof(self):
        code = ('import sys; from pathlib import Path; '
                f'sys.path.insert(0, {str(SCRIPTS)!r}); '
                'import beyin_v3_yakala as y; '
                f'print(y._prompt_defuddle_approval(Path({str(self.state)!r})))')
        for pending in (b'', b'y', b'yes\n'):
            with self.subTest(pending=pending):
                read, write = os.pipe()
                with os.fdopen(read, 'rb') as stdin:
                    with os.fdopen(write, 'wb') as writer:
                        # Queue input before launch and keep the pipe open until the child exits.
                        writer.write(pending)
                        writer.flush()
                        result = subprocess.run([sys.executable, '-c', code], stdin=stdin, capture_output=True,
                                                env=inherited_env(), timeout=5)
                    self.assertEqual((result.returncode, result.stdout.strip()), (0, b'False'), result.stderr)
                    self.assertEqual(stdin.read(), pending)
        self.assertFalse(self.path.exists())

# --- from v3_yakala_web_approval_test.py ---
ARTICLE = 'Synthetic article text with no external data. ' * 8

FALLBACK = 'Synthetic standard-library fallback text. ' * 8

TOOLS = dict(NO_TOOLS, npx='synthetic-npx')

class WebApprovalTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.start(patch.object(yakala, '_HelperNetwork', side_effect=lambda: nullcontext()),
                   patch.object(yakala, '_fetch_html', return_value=None),
                   patch.object(yakala, 'via_stdlib', return_value=FALLBACK), fake_dns(),
                   patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')))

    def test_no_permission_or_no_tool_uses_fallback(self):
        path = yakala._defuddle_approval_path(self.state)
        for name, reply, prompt in [('denied', 'hayir\n', True), ('eof', '', True), ('missing', '', False),
                                    ('library', 'yes\n', False), ('version', 'no\n', True)]:
            if name == 'version':
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(dict(schema=1, approved=True, version='defuddle@0.0.0')), encoding='utf-8')
                before = path.read_bytes()
            card = yakala.capture(self.vault, url='https://example.com/' + name, state=self.state)
            state = None if name == 'library' else self.state
            with self.subTest(name=name), patch('sys.stdin', TerminalInput(reply)), patch('sys.stderr', io.StringIO()) as err, \
                    patch.object(yakala, '_run') as run:
                entry, raw = self.isle(card['id'], NO_TOOLS if name == 'missing' else TOOLS, state=state)
                run.assert_not_called()
                self.assertEqual('?' in err.getvalue(), prompt)
                self.assertEqual(entry['yontem'], 'http')
                self.assertIn(FALLBACK.strip(), raw)
                if state is None:
                    self.assertIn('state', entry['not'])
                if name == 'version':
                    self.assertEqual(path.read_bytes(), before)
                else:
                    self.assertFalse(path.exists())

    def test_zip_installed_cli_requires_a_terminal_then_reuses_consent(self):
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), APPDATA=str(self.root / 'appdata'),
                            XDG_STATE_HOME=str(self.root / 'xdg'), BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

        def run(script, *args, reply='', terminal=False):
            command = [sys.executable, str(script), *map(str, args)]
            child_env = dict(env, YAKALA_FIXTURE_TERMINAL='1' if terminal and os.name == 'nt' else '0')
            opts = dict(env=child_env, cwd=self.vault, capture_output=True, text=True, encoding='utf-8', timeout=60)
            if terminal and os.name != 'nt':
                import pty
                master, slave = pty.openpty()
                with os.fdopen(master, 'wb', buffering=0) as sender, os.fdopen(slave, 'rb') as receiver:
                    sender.write(reply.encode('utf-8'))
                    result = subprocess.run(command, stdin=receiver, **opts)
            else:
                result = subprocess.run(command, input=reply, **opts)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout), result.stderr

        package = build_package(self.root / 'candidate.zip', '3.1.1', env)
        with zipfile.ZipFile(package) as archive:
            archive.extractall(self.root / 'package')
        res = run_here(self.root / 'package/scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                       self.vault, env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        fixtures = self.root / 'fixtures'
        fixtures.mkdir()
        calls = fixtures / 'calls.jsonl'
        (fixtures / 'sitecustomize.py').write_text(
            'import json, socket, sys, os\nfrom pathlib import Path\nfrom contextlib import nullcontext\n'
            'import beyin_v3_yakala as y\n'
            'if os.environ.get("YAKALA_FIXTURE_TERMINAL") == "1": sys.stdin.isatty = lambda: True\n'
            'def helper(command, **kwargs):\n'
            f'    with Path({str(calls)!r}).open("a", encoding="utf-8") as log:\n'
            '        log.write(json.dumps(command) + "\\n")\n'
            f'    return 0, json.dumps({{"content": {ARTICLE!r}}}), ""\n'
            'def no_network(*args, **kwargs):\n    raise AssertionError("offline fixture")\n'
            'socket.create_connection = no_network\n'
            "socket.getaddrinfo = lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]\n"
            f'y.tools = lambda: {TOOLS!r}\n'
            'y._run = helper\ny._HelperNetwork = lambda: nullcontext()\ny._fetch_html = lambda *a, **kw: None\n'
            f'y.via_stdlib = lambda url, info=None: {FALLBACK!r}\n', encoding='utf-8')
        env['PYTHONPATH'] = os.pathsep.join((str(fixtures), str(self.vault / '.claude/scripts')))
        cli = self.vault / 'beyin.py'
        path = yakala._defuddle_approval_path(self.state)
        for name, reply, terminal, expected in [('piped', 'yes\n', False, 'http'), ('approved', 'e\n', True, 'defuddle'),
                                                 ('reused', '', False, 'defuddle')]:
            card = yakala.capture(self.vault, url='https://example.com/' + name, state=self.state)
            result, err = run(cli, 'yakala', 'isle', card['id'], '--ses-yok', reply=reply, terminal=terminal)
            self.assertEqual(result['kartlar'][0]['yontem'], expected)
            self.assertEqual('Onay veriyor musunuz?' in err, terminal)
            if name == 'piped':
                self.assertFalse(calls.exists() or path.exists())
            elif terminal:
                before = path.read_bytes()
                self.assertEqual(json.loads(before), dict(schema=1, approved=True, version=yakala.DEFUDDLE))
            else:
                self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.vault.rglob('defuddle-approval.json')))
        logged = [json.loads(line)[-2:] for line in calls.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(logged, [['--', 'https://example.com/' + name] for name in ('approved', 'reused')])

if __name__ == '__main__':
    unittest.main()
