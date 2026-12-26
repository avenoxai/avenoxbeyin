"""What the Yakala tests share: the module itself, a new vault, offline names, loopback pages and stand-in helpers."""
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

from local_server import ThreadingHTTPServer
from v3_package_helpers import ScratchDirectory, inherited_env, isolate_user_state, run_installer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

WINDOWS = os.name == 'nt' and sys.platform == 'win32'
NO_TOOLS = dict.fromkeys(('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg'))
PUBLIC = '8.8.8.8'  # the address the fake resolvers give a "public" test name


class YakalaCase(unittest.TestCase):
    """A new vault for each test; the state folder is only named."""

    def setUp(self):
        self.make_vault(tempfile.TemporaryDirectory(prefix='yakala-'))

    def make_vault(self, folder):
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()

    def start(self, *patchers):
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self, name, content=''):
        """A file outside the vault, to be captured."""
        path = self.root / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))
        return path

    def link(self, path, target, folder=False):
        try:
            path.symlink_to(target, target_is_directory=folder)
        except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
            self.skipTest('symlinks unavailable: ' + str(exc))

    def edit(self, path, body=None, **fields):
        """The person, or a sync, changes frontmatter fields (and the body) of a card."""
        meta, old = yakala.read_card(path)
        yakala.write_card(path, {**meta, **fields}, old if body is None else body)

    def isle(self, card_id, tools=NO_TOOLS, **options):
        """`yakala isle` for one card with these helper tools -> (its entry, its `.ham/` record or '')."""
        with patch.object(yakala, 'tools', return_value=tools):
            entry, = yakala.process(self.vault, [card_id], **options)['kartlar']
        return entry, (self.vault / entry['ham']).read_text(encoding='utf-8') if entry.get('ham') else ''


class InstalledCase(YakalaCase):
    """The same through a real installation: its entry, its hook and a neutral home."""

    def environment(self):
        return inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                             HOME=str(self.root / 'home'), APPDATA=str(self.root / 'appdata'))

    def setUp(self):
        self.make_vault(ScratchDirectory(prefix='v3-yakala-'))  # one path for all, so one installation is copied
        self.env = self.environment()
        result = run_installer(self.vault, self.state, self.env, timeout=120, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_script(self, script, *args, reply=''):
        result = subprocess.run([sys.executable, str(self.vault / script), *map(str, args)], input=reply,
                                capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.vault, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def entry(self, *args, reply=''):
        return json.loads(self.run_script('beyin.py', 'yakala', *args, reply=reply))

    def session_start(self, event='s1-1'):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': event, 'cwd': str(self.vault)}
        return self.run_script('.claude/scripts/beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                               '--harness', 'claude', reply=json.dumps(payload))


class CopiedCliCase(YakalaCase):
    """The hotkey listener runs a copy of the Yakala file alone from the state folder (#501)."""

    def setUp(self):
        super().setUp()
        self.root = self.root.resolve()
        self.vault, self.state = self.root / self.vault.name, self.root / self.state.name
        self.home, self.cwd = self.root / 'home', self.root / 'neutral'
        for folder in (self.state / 'yakala', self.home, self.cwd):
            folder.mkdir(parents=True)
        self.runner = self.state / 'yakala/beyin_v3_yakala.py'
        self.runner.write_bytes((SCRIPTS / 'beyin_v3_yakala.py').read_bytes())
        self.pin(str(self.state))
        self.env = dict(HOME=str(self.home), USERPROFILE=str(self.home), XDG_STATE_HOME=str(self.root / 'xdg'),
                        LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                        BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')

    def pin(self, state):
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': state}), encoding='utf-8')

    def run_cli(self, *args):
        env = inherited_env(PATH='', **self.env)
        env.pop('PYTHONPATH', None)
        env.pop('PYTHONHOME', None)
        # -I -S: neither the script folder, the current one nor PYTHONPATH can supply a sibling module.
        result = subprocess.run([sys.executable, '-I', '-S', str(self.runner), *map(str, args)], cwd=self.cwd, env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def command(self, *args):
        return json.loads(self.run_cli('--vault', self.vault, '--json', *args))


class TerminalInput(io.StringIO):
    """Synthetic human terminal input; real persistence and gate remain in use."""
    def isatty(self):
        return True


def approved_test_state(test):
    """Explicit synthetic consent for tests whose subject is an already-approved helper."""
    tmp = tempfile.TemporaryDirectory(prefix='approved-helper-state-')
    test.addCleanup(tmp.cleanup)
    state = Path(tmp.name)
    with patch('sys.stdin', TerminalInput('yes\n')), patch('sys.stderr', io.StringIO()):
        test.assertTrue(yakala._prompt_defuddle_approval(state))
    return state


def docx_bytes(body, extras=None, compression=zipfile.ZIP_DEFLATED):
    """A Word file with this `w:body` content and these further archive members."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=compression) as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/'
                                              'main"><w:body>' + body + '</w:body></w:document>')
        for name, data in (extras or {}).items():
            archive.writestr(name, data)
    return stream.getvalue()


def source_text(raw):
    """The captured text of a `.ham/` record, between its two markers."""
    return raw.split(':baslangic -->\n', 1)[1].rsplit('\n<!-- yakala-kaynak:', 1)[0]


def dns_rows(*addresses, port=443):
    """What socket.getaddrinfo answers for a name with these addresses."""
    return [(socket.AF_INET6 if ':' in address else socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))
            for address in addresses]


def fake_dns(*addresses):
    """Every name has these addresses, public by default."""
    return patch.object(socket, 'getaddrinfo', return_value=dns_rows(*addresses or (PUBLIC,)))


class PageHandler(BaseHTTPRequestHandler):
    """Base of the loopback pages: quiet, with the one-line answers they need."""

    def answer(self, body=b'', status=200, content_type='text/html; charset=utf-8', location=None):
        self.send_response(status)
        if location:
            self.send_header('Location', location)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def serve(test, handler, tls=None):
    """Serve `handler` on loopback until the test ends; returns the port."""
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    if tls:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    worker.start()
    test.addCleanup(worker.join, 5)
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_port


def internet(port, private=(), rebound=(), mixed=()):
    """Resolver and dialer: `*.example` names are public (8.8.8.8, dialled to the loopback `port`), names in
    `private` answer 10.0.0.5. Names in `rebound` answer public once and loopback after, names in `mixed`
    public once and then the public address together with a private one."""
    dns, connect, asked = socket.getaddrinfo, socket.create_connection, set()

    def answer(host, wanted, *args, **kwargs):
        if not str(host).endswith('.example'):
            return dns(host, wanted, *args, **kwargs)
        later, addresses = host in asked, [PUBLIC]
        asked.add(host)
        if host in private:
            addresses = ['10.0.0.5']
        elif later and host in rebound:
            addresses = ['127.0.0.1']
        elif later and host in mixed:
            addresses.append('10.0.0.7')
        return dns_rows(*addresses, port=wanted)

    def dial(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        return connect(('127.0.0.1', port) if address[0] == PUBLIC else address, timeout, source_address)
    return patch.object(socket, 'getaddrinfo', side_effect=answer), patch.object(socket, 'create_connection', side_effect=dial)


@contextmanager
def offline_completeness(test, url, text):
    """Exercise the real completeness parser with a synthetic HTTP response."""
    response = io.BytesIO(('<html><main><p>' + text + '</p></main></html>').encode('utf-8'))
    response.headers = Message()
    response.headers['Content-Type'] = 'text/html; charset=utf-8'
    opener = Mock()
    opener.open.return_value = response
    with patch.object(yakala, '_public_opener', return_value=opener), \
            patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')) as dial:
        yield
    opener.open.assert_called_once()
    test.assertEqual(opener.open.call_args.args[0].full_url, url)
    dial.assert_not_called()
    test.assertTrue(response.closed)


def helper_starts(answer):
    """Replace the process start under `_run`: `answer(argv, cwd, env)` gives (code, stdout, stderr) or raises."""
    if WINDOWS:
        return patch.object(yakala, '_run_to_files', side_effect=lambda command, timeout, cwd, env, *args, **kwargs:
                            answer([str(part) for part in command], cwd, env))

    def posix(command, **options):
        code, out, err = answer([str(part) for part in command], options.get('cwd'), options.get('env'))
        return subprocess.CompletedProcess(command, code, out.encode(), err.encode())
    return patch.object(yakala.subprocess, 'run', side_effect=posix)
