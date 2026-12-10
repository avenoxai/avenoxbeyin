"""Stdio transport for the chat surface (sohbet): newline-delimited JSON-RPC that speaks both MCP
generations from one process.

The 2026-07-28 revision has no handshake: every request names its protocol version in
params._meta and is answered on its own. The 2025 revisions (2024-11-05 through 2025-11-25) open
with initialize. Desktop clients probe with server/discover and fall back to initialize only when
the probe fails, and older hosts know only the handshake, so one process serves both, and a
modern request is answered even after a legacy initialize (the spec allows a dual-era process).

This module knows nothing about Beyin. The tools module hands serve() a server object with
name, version, instructions, tools() and call(name, arguments, context); everything here is
framing, version handling and stream discipline. A stray byte on stdout, an unhandled first
message or a hang on shutdown shows up in the client as "server disconnected" with no detail, on
a machine nobody can debug, so the loop never dies on one bad message, keeps stdout for protocol
lines only, and leaves on end of input or a termination signal.
"""
import json
import os
import re
import signal
import sys
import threading
import traceback

MODERN = ('2026-07-28',)
LEGACY = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
SUPPORTED = MODERN + LEGACY
# A request with no version tag and no initialize before it is answered under the newest legacy
# revision: it costs nothing and covers a client that sends tools/list before the handshake.
FALLBACK_LEGACY = LEGACY[0]
# structuredContent exists from 2025-06-18 on; JSON-RPC batches only in 2025-03-26.
STRUCTURED_FROM = '2025-06-18'
BATCH_VERSION = '2025-03-26'

VERSION_KEY = 'io.modelcontextprotocol/protocolVersion'
CLIENT_INFO_KEY = 'io.modelcontextprotocol/clientInfo'
SERVER_INFO_KEY = 'io.modelcontextprotocol/serverInfo'

MAX_LINE = 1024 * 1024
CACHE_TTL_MS = 300_000
CAPABILITIES = {'tools': {'listChanged': False}}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNSUPPORTED_VERSION = -32022

# Shown to the model and, through the client, to the user. The traceback goes to stderr only:
# an exception message can carry a vault path or note text, and a reply must not.
GENERIC_FAILURE = 'Beyin bu isteği tamamlayamadı; ayrıntı sunucu günlüğüne yazıldı.'


class ToolError(Exception):
    """The tool ran and failed in a way the user can act on. Becomes a tool result with
    isError true; str(exc) is the message shown (Turkish)."""


class InvalidArguments(ValueError):
    """Unknown tool, or arguments that fail validation. Becomes JSON-RPC error -32602."""


class Shutdown(Exception):
    """Raised from call() to end the process after this reply. str(exc) is returned as an
    isError tool result, flushed, and serve() returns 0."""


class _ProtocolError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class _Terminated(BaseException):
    """Raised by the signal handler while the loop waits for input. BaseException so that no
    handler on the way up mistakes it for a failed request."""


def _error(identifier, code, message, data=None):
    body = {'code': code, 'message': message}
    if data is not None:
        body['data'] = data
    return {'jsonrpc': '2.0', 'id': identifier, 'error': body}


def _encode(reply):
    # ASCII escapes keep the bytes independent of any console code page (Windows) and guarantee
    # that no newline inside a string can split a message.
    return json.dumps(reply, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('ascii') + b'\n'


def _reject_constant(name):
    raise ValueError(f'{name} is not JSON')


def _stderr(text):
    stream = sys.stderr or sys.__stderr__
    if stream is None:
        return
    try:
        stream.write(text if text.endswith('\n') else text + '\n')
        stream.flush()
    except (OSError, ValueError):
        pass


def _structured_allowed(version):
    return version in MODERN or version >= STRUCTURED_FROM


def _short(value, limit=200):
    return value[:limit] if isinstance(value, str) else None


# An oversized line is never parsed, but its request id can usually be read from either end, so
# the client gets an error it can match instead of waiting for a reply that never comes. Only an
# id that is the first member (after an optional "jsonrpc") or the very last member of the
# top-level object is taken; a nested "id" cannot sit in either position.
_ID_VALUE = rb'(-?\d{1,18}|"(?:[^"\\\r\n]|\\.){0,200}")'
_HEAD_ID = re.compile(rb'^\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"id"\s*:\s*' + _ID_VALUE + rb'\s*[,}]')
_TAIL_ID = re.compile(rb',\s*"id"\s*:\s*' + _ID_VALUE + rb'\s*\}\s*$')


def _recover_id(head, tail):
    for pattern, chunk in ((_HEAD_ID, head), (_TAIL_ID, tail)):
        match = pattern.search(chunk)
        if match:
            try:
                value = json.loads(match.group(1).decode('utf-8'))
            except (UnicodeDecodeError, ValueError):
                continue
            if type(value) in (str, int):
                return value
    return None


class _Loop:
    def __init__(self, server, stdin, stdout):
        self.server = server
        self.stdin, self.stdout = stdin, stdout
        self.legacy_version = None
        self.legacy_client = {'name': None, 'version': None}
        self.waiting = False
        self.stop_requested = False

    # -- process lifetime -------------------------------------------------------------------

    def on_signal(self, signum, frame):
        # Interrupting a tool call could leave a half-written note or a held lock behind, so a
        # signal during a request only asks the loop to stop after its reply. While the loop is
        # blocked on input there is nothing to finish, and raising here unblocks the read.
        self.stop_requested = True
        if self.waiting:
            raise _Terminated()

    def run(self):
        try:
            while not self.stop_requested:
                line = self.read_line()
                if line is None:
                    return 0
                reply, stop = self.handle_line(line)
                if reply is not None and not self.write(reply):
                    return 0
                if stop:
                    return 0
            return 0
        except _Terminated:
            return 0

    def read_line(self):
        self.waiting = True
        try:
            line = self.stdin.readline(MAX_LINE + 1)
            if len(line) <= MAX_LINE or line.endswith(b'\n'):
                return line or None
            head, tail = line[:512], line[-512:]
            while True:
                chunk = self.stdin.readline(65536)
                if not chunk:
                    break
                tail = (tail + chunk)[-512:]
                if chunk.endswith(b'\n'):
                    break
            return _Oversized(head, tail)
        finally:
            self.waiting = False

    def write(self, reply):
        try:
            data = _encode(reply)
        except (TypeError, ValueError):
            _stderr('beyin sohbet: yanıt JSON olarak yazılamadı\n' + traceback.format_exc())
            identifier = reply.get('id') if isinstance(reply, dict) else None
            data = _encode(_error(identifier, INTERNAL_ERROR, GENERIC_FAILURE))
        try:
            self.stdout.write(data)
            self.stdout.flush()
        except (OSError, ValueError):
            # The client closed our output; nobody is left to answer.
            return False
        return True

    # -- framing ----------------------------------------------------------------------------

    def handle_line(self, line):
        """Return (reply, stop). reply is a response, a list of responses (batch) or None."""
        if isinstance(line, _Oversized):
            return _error(_recover_id(line.head, line.tail), INVALID_REQUEST,
                          'İleti 1 MiB sınırını aşıyor.'), False
        if not line.strip():
            return None, False
        try:
            message = json.loads(line.decode('utf-8-sig'), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _error(None, PARSE_ERROR, 'Geçersiz JSON.'), False
        if isinstance(message, list):
            if self.legacy_version != BATCH_VERSION or not message:
                return _error(None, INVALID_REQUEST, 'Her satırda tek bir JSON-RPC iletisi olmalı.'), False
            replies, stop = [], False
            for item in message:
                reply, stop = self.handle_message(item)
                if reply is not None:
                    replies.append(reply)
                if stop:
                    break
            return (replies or None), stop
        return self.handle_message(message)

    def handle_message(self, message):
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, 'Geçersiz JSON-RPC iletisi.'), False
        if 'method' not in message and ('result' in message or 'error' in message):
            return None, False  # a response; this server never sends requests, so nothing awaits it
        identifier = message.get('id')
        valid_id = type(identifier) in (str, int)
        if message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
            return _error(identifier if valid_id else None, INVALID_REQUEST, 'Geçersiz JSON-RPC iletisi.'), False
        method, params = message['method'], message.get('params')
        if 'id' not in message:
            self.notify(method, params)
            return None, False
        if not valid_id:
            return _error(None, INVALID_REQUEST, 'İstek kimliği metin ya da tam sayı olmalı.'), False
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _error(identifier, INVALID_PARAMS, 'Parametreler bir nesne olmalı.'), False
        try:
            result, stop = self.dispatch(method, params)
        except _ProtocolError as exc:
            return _error(identifier, exc.code, exc.message, exc.data), False
        except Exception:
            _stderr(f'beyin sohbet: {method} isteği işlenemedi\n' + traceback.format_exc())
            return _error(identifier, INTERNAL_ERROR, GENERIC_FAILURE), False
        return {'jsonrpc': '2.0', 'id': identifier, 'result': result}, stop

    def notify(self, method, params):
        # Notifications never get a reply. notifications/initialized needs no bookkeeping: a
        # request that arrives before it is served anyway. notifications/cancelled is moot
        # because the loop is synchronous, so the request it names has already been answered.
        # roots/list_changed and anything else is ignored: this server asks clients for nothing.
        return None

    # -- methods ----------------------------------------------------------------------------

    def dispatch(self, method, params):
        if method == 'initialize':
            return self.initialize(params), False
        meta = params.get('_meta')
        meta = meta if isinstance(meta, dict) else {}
        if VERSION_KEY in meta:
            version = meta[VERSION_KEY]
            if not isinstance(version, str) or version not in SUPPORTED:
                raise _ProtocolError(UNSUPPORTED_VERSION, 'Unsupported protocol version',
                                     {'supported': list(SUPPORTED), 'requested': version})
        elif method == 'server/discover':
            version = MODERN[0]
        else:
            version = self.legacy_version or FALLBACK_LEGACY
        modern = version in MODERN or method == 'server/discover'
        cacheable, stop = False, False
        if method == 'server/discover':
            result = {'supportedVersions': list(SUPPORTED), 'capabilities': CAPABILITIES}
            if self.server.instructions:
                result['instructions'] = self.server.instructions
            cacheable = True
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {'tools': list(self.server.tools())}
            cacheable = True
        elif method == 'tools/call':
            result, stop = self.call(params, meta, version)
        else:
            raise _ProtocolError(METHOD_NOT_FOUND, f'Bilinmeyen yöntem: {method[:100]}')
        if modern:
            result = {'resultType': 'complete', **result}
            result['_meta'] = {SERVER_INFO_KEY: self.server_info()}
            if cacheable:
                result.update(ttlMs=CACHE_TTL_MS, cacheScope='private')
        return result, stop

    def server_info(self):
        return {'name': self.server.name, 'version': self.server.version}

    def initialize(self, params):
        if self.legacy_version is not None:
            raise _ProtocolError(INVALID_PARAMS, 'Bağlantı zaten başlatıldı.')
        asked = params.get('protocolVersion')
        if not isinstance(asked, str):
            raise _ProtocolError(INVALID_PARAMS, 'initialize bir protocolVersion bekliyor.')
        # An unknown or newer version gets our newest legacy one; the client decides whether it
        # can live with that (2025 lifecycle rules).
        self.legacy_version = asked if asked in LEGACY else FALLBACK_LEGACY
        info = params.get('clientInfo')
        if isinstance(info, dict):
            self.legacy_client = {'name': _short(info.get('name')), 'version': _short(info.get('version'))}
        result = {'protocolVersion': self.legacy_version, 'capabilities': CAPABILITIES,
                  'serverInfo': self.server_info()}
        if self.server.instructions:
            result['instructions'] = self.server.instructions
        return result

    def client_for(self, meta):
        info = meta.get(CLIENT_INFO_KEY)
        if isinstance(info, dict):
            return {'name': _short(info.get('name')), 'version': _short(info.get('version'))}
        return dict(self.legacy_client)

    def call(self, params, meta, version):
        name, arguments = params.get('name'), params.get('arguments')
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not name:
            raise _ProtocolError(INVALID_PARAMS, 'Araç adı eksik.')
        if not isinstance(arguments, dict):
            raise _ProtocolError(INVALID_PARAMS, 'Araç argümanları bir nesne olmalı.')
        context = {'client': self.client_for(meta), 'protocol': version, 'meta': dict(meta)}
        try:
            value = self.server.call(name, arguments, context)
            text, structured = _tool_value(value)
        except InvalidArguments as exc:
            raise _ProtocolError(INVALID_PARAMS, str(exc) or 'Geçersiz araç argümanları.') from None
        except ToolError as exc:
            return _failure(str(exc) or GENERIC_FAILURE), False
        except Shutdown as exc:
            return _failure(str(exc) or GENERIC_FAILURE), True
        except (Exception, SystemExit):
            # SystemExit too: engine code reached through argparse exits on a bad argument, and
            # that must not end the conversation.
            _stderr(f'beyin sohbet: {name} aracı hata verdi\n' + traceback.format_exc())
            return _failure(GENERIC_FAILURE), False
        result = {'content': [{'type': 'text', 'text': text}], 'isError': False}
        if structured is not None and _structured_allowed(version):
            result['structuredContent'] = structured
        return result, False


class _Oversized:
    __slots__ = ('head', 'tail')

    def __init__(self, head, tail):
        self.head, self.tail = head, tail


def _tool_value(value):
    """Check what call() returned before anything is sent, so a bad value becomes one failed
    tool call rather than an unencodable reply."""
    if not isinstance(value, dict) or not isinstance(value.get('text'), str):
        raise TypeError('call() must return {"text": str, "structured": dict | None}')
    structured = value.get('structured')
    if structured is not None:
        if not isinstance(structured, dict):
            raise TypeError('structured must be a dict or None')
        json.dumps(structured, ensure_ascii=True, allow_nan=False)
    return value['text'], structured


def _failure(text):
    return {'content': [{'type': 'text', 'text': text}], 'isError': True}


# -- streams and signals ------------------------------------------------------------------------

def _binary_mode(fd):
    if os.name == 'nt':
        try:
            import msvcrt
            msvcrt.setmode(fd, os.O_BINARY)
        except (ImportError, OSError, ValueError):
            pass


def _claim_stdout():
    """The protocol's private handle on the real stdout. File descriptor 1 is then pointed at
    stderr, so a print, a C extension or a child process the engine starts cannot write into the
    protocol. Returns (stream, owned)."""
    stream = sys.stdout
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return getattr(stream, 'buffer', stream), False
    try:
        stream.flush()
    except (OSError, ValueError):
        pass
    private = os.dup(fd)  # not inheritable (PEP 446): child processes never see it
    _binary_mode(private)
    try:
        os.dup2(sys.stderr.fileno(), fd)
    except (AttributeError, OSError, ValueError):
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, fd)
        os.close(null)
    return os.fdopen(private, 'wb'), True


def _claim_stdin():
    """The protocol's private handle on the real stdin. File descriptor 0 is then pointed at the
    null device, so a child process cannot swallow protocol bytes. Returns (stream, owned)."""
    stream = sys.stdin
    if stream is None:
        return _Empty(), False
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return getattr(stream, 'buffer', stream), False
    private = os.dup(fd)
    _binary_mode(private)
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(null, fd)
    finally:
        os.close(null)
    return os.fdopen(private, 'rb'), True


class _Empty:
    def readline(self, limit=-1):
        return b''


_SIGNALS = ('SIGINT', 'SIGTERM', 'SIGHUP', 'SIGBREAK')


def _install_signals(loop):
    # Claude Code stops its server with SIGINT and Codex with SIGTERM, both with stdin still
    # open. signal.signal works only in the main thread; elsewhere (an in-process test driving
    # the loop from a worker) end of input is the only way out.
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous = {}
    for name in _SIGNALS:
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, loop.on_signal)
        except (OSError, RuntimeError, ValueError):
            pass
    return previous


def _restore_signals(previous):
    for number, handler in previous.items():
        if handler is None:
            continue
        try:
            signal.signal(number, handler)
        except (OSError, RuntimeError, ValueError):
            pass


def serve(server, *, stdin=None, stdout=None) -> int:
    """Run until end of input or a termination signal; return the process exit code.
    stdin and stdout are binary streams (defaults: the process's own, taken before
    sys.stdout is pointed at sys.stderr and sys.stdin at os.devnull)."""
    owned = []
    if stdout is None:
        stdout, own = _claim_stdout()
        if own:
            owned.append(stdout)
    if stdin is None:
        stdin, own = _claim_stdin()
        if own:
            owned.append(stdin)
    saved_out, saved_in = sys.stdout, sys.stdin
    null_in = open(os.devnull, encoding='utf-8')
    sys.stdout = sys.stderr if sys.stderr is not None else open(os.devnull, 'w', encoding='utf-8')
    sys.stdin = null_in
    loop = _Loop(server, stdin, stdout)
    previous = _install_signals(loop)
    try:
        return loop.run()
    finally:
        # Handlers go back first: a late signal must not raise inside this cleanup.
        loop.stop_requested = True
        _restore_signals(previous)
        sys.stdout, sys.stdin = saved_out, saved_in
        null_in.close()
        for stream in owned:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
