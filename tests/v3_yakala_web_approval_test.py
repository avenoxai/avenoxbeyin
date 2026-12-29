"""#717. Only a terminal can approve Defuddle. A cached approval works headlessly."""
from contextlib import nullcontext
import io
import json
import os
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import run_here
from v3_package_helpers import build_package, inherited_env
from v3_yakala_helpers import NO_TOOLS, ROOT, TerminalInput, YakalaCase, fake_dns, yakala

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
