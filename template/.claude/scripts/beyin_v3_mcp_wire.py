"""Stdio transport for the chat surface (sohbet): newline-delimited JSON-RPC that speaks both MCP
generations from one process.

The 2026-07-28 revision has no handshake: every request names its protocol version in
params._meta and is answered on its own. The 2025 revisions (2024-11-05 through 2025-11-25) open
with initialize. Desktop clients probe with server/discover and fall back to initialize only when
the probe fails, and older hosts know only the handshake, so one process serves both, and a
modern request is answered even after a legacy initialize (the spec allows a dual-era process).

This module knows nothing about Beyin. The tools module hands serve() a server object with
name, version, instructions, tools(), call(name, arguments, context) and optionally
opened(context), which hears once per client identity who is on the other end; everything here is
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
# A 1 MiB batch of cheap requests can still ask for a lot of work and a large reply, so a batch
# has an item limit, and output has a byte limit per line (a batch is one line).
MAX_BATCH = 32
MAX_OUTPUT = 4 * 1024 * 1024
# opened() is called once per distinct client identity; a client that invents a new identity on
# every request must not turn that into a write per request.
MAX_IDENTITIES = 16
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


_LABEL_UNSAFE = re.compile(r'[^A-Za-z0-9_./-]')


def _label(value):
    """A client-chosen method or tool name, reduced to something safe to put in a log line."""
    return _LABEL_UNSAFE.sub('?', value[:64]) if isinstance(value, str) else '?'


def _log_failure(what, exc):
    """Name an unexpected failure on stderr without its message.

    Host apps keep a server's stderr in their own log files, outside anything Beyin controls,
    and an exception message can quote note text, a token or a vault path. The exception types
    (with their causes) and the frames as file name, line and function are enough to find the
    bug; the message and the directories are left out."""
    chain, seen, current = [], set(), exc
    while current is not None and id(current) not in seen and len(chain) < 5:
        seen.add(id(current))
        chain.append(type(current).__module__ + '.' + type(current).__qualname__)
        current = current.__cause__ or current.__context__
    lines = [f'beyin sohbet: {what}: ' + ' <- '.join(chain)]
    for frame in traceback.extract_tb(exc.__traceback__)[-12:]:
        lines.append(f'  {os.path.basename(frame.filename or "?")}:{frame.lineno} {frame.name}')
    _stderr('\n'.join(lines))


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
        self.announced = set()
        # True while the loop sits in a blocking read or write, where a signal may cut it short.
        self.interruptible = False
        self.stop_requested = False

    # -- process lifetime -------------------------------------------------------------------

    def on_signal(self, signum, frame):
        # Interrupting a tool call could leave a half-written note or a held lock behind, so a
        # signal during a request only asks the loop to stop after its reply. While the loop is
        # blocked reading input, or writing to a client that has stopped reading, there is
        # nothing left to protect, and raising here is the only way out of the blocked call.
        self.stop_requested = True
        if self.interruptible:
            raise _Terminated()

    def run(self):
        try:
            while not self.stop_requested:
                line = self.read_line()
                if line is None:
                    return 0
                data, stop = self.handle_line(line)
                if data is not None and not self.write(data):
                    return 0
                if stop:
                    return 0
            return 0
        except _Terminated:
            return 0

    def read_line(self):
        self.interruptible = True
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
            self.interruptible = False

    def write(self, data):
        self.interruptible = True
        try:
            # An unbuffered pipe may take part of a large line per call.
            view = memoryview(data)
            while view:
                written = self.stdout.write(view)
                if not written:
                    return False
                view = view[written:]
            self.stdout.flush()
        except (OSError, ValueError):
            # The client closed our output; nobody is left to answer.
            return False
        finally:
            self.interruptible = False
        return True

    def encoded(self, reply):
        """One reply as protocol bytes without the newline. A reply that cannot be encoded or is
        over the output limit becomes an internal error for the same request id."""
        identifier = reply.get('id') if isinstance(reply, dict) else None
        try:
            data = _encode(reply)[:-1]
        except Exception as exc:  # TypeError, ValueError, RecursionError: the loop must outlive them
            _log_failure('yanıt JSON olarak yazılamadı', exc)
            return _encode(_error(identifier, INTERNAL_ERROR, GENERIC_FAILURE))[:-1]
        if len(data) > MAX_OUTPUT:
            _stderr(f'beyin sohbet: yanıt {len(data)} bayt, sınır {MAX_OUTPUT}; gönderilmedi')
            return _encode(_error(identifier, INTERNAL_ERROR, 'Yanıt boyut sınırını aşıyor.'))[:-1]
        return data

    # -- framing ----------------------------------------------------------------------------

    def handle_line(self, line):
        """Return (data, stop): the bytes to send (one line, newline included) or None."""
        if isinstance(line, _Oversized):
            reply = _error(_recover_id(line.head, line.tail), INVALID_REQUEST, 'İleti 1 MiB sınırını aşıyor.')
            return self.encoded(reply) + b'\n', False
        if not line.strip():
            return None, False
        try:
            message = json.loads(line.decode('utf-8-sig'), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return self.encoded(_error(None, PARSE_ERROR, 'Geçersiz JSON.')) + b'\n', False
        if isinstance(message, list):
            return self.handle_batch(message)
        reply, stop = self.handle_message(message)
        return (None if reply is None else self.encoded(reply) + b'\n'), stop

    def handle_batch(self, items):
        if self.legacy_version != BATCH_VERSION or not items:
            return self.encoded(_error(None, INVALID_REQUEST, 'Her satırda tek bir JSON-RPC iletisi olmalı.')) + b'\n', False
        if len(items) > MAX_BATCH:
            return self.encoded(_error(None, INVALID_REQUEST,
                                       f'Toplu istekte en fazla {MAX_BATCH} ileti olabilir.')) + b'\n', False
        parts, total, stop = [], 0, False
        for item in items:
            if self.stop_requested:
                stop = True
                break
            if total >= MAX_OUTPUT:
                # Nothing more runs once the reply is full; each remaining request is told so.
                reply = _unrun(item)
            else:
                reply, stop = self.handle_message(item)
            if reply is not None:
                parts.append(self.encoded(reply))
                total += len(parts[-1]) + 1
            if stop:
                break
        if not parts:
            return None, stop
        return b'[' + b','.join(parts) + b']\n', stop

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
        except Exception as exc:
            _log_failure(f'{_label(method)} isteği işlenemedi', exc)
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
        meta = params.get('_meta')
        meta = meta if isinstance(meta, dict) else {}
        if method == 'initialize':
            return self.initialize(params, meta), False
        if VERSION_KEY in meta:
            version = meta[VERSION_KEY]
            if not isinstance(version, str) or version not in SUPPORTED:
                # Echo only a short string: anything else came from the client unchecked and
                # can be arbitrarily large or deeply nested.
                shown = version if isinstance(version, str) and len(version) <= 64 else None
                raise _ProtocolError(UNSUPPORTED_VERSION, 'Unsupported protocol version',
                                     {'supported': list(SUPPORTED), 'requested': shown})
        elif method == 'server/discover':
            version = MODERN[0]
        else:
            version = self.legacy_version or FALLBACK_LEGACY
        modern = version in MODERN or method == 'server/discover'
        if method in ('server/discover', 'tools/list', 'tools/call'):
            client = self.client_for(meta, version in MODERN)
            self.announce(client, version, meta)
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
            result, stop = self.call(params, meta, version, client)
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

    def initialize(self, params, meta):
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
        self.announce(self.legacy_client, self.legacy_version, meta)
        result = {'protocolVersion': self.legacy_version, 'capabilities': CAPABILITIES,
                  'serverInfo': self.server_info()}
        if self.server.instructions:
            result['instructions'] = self.server.instructions
        return result

    def client_for(self, meta, modern):
        info = meta.get(CLIENT_INFO_KEY)
        if isinstance(info, dict):
            return {'name': _short(info.get('name')), 'version': _short(info.get('version'))}
        if modern:
            # A modern request stands alone: identity it does not carry is unknown, never
            # borrowed from a legacy handshake another caller may have made on this process.
            return {'name': None, 'version': None}
        return dict(self.legacy_client)

    def announce(self, client, version, meta):
        """Tell the server, once per distinct client identity, who it is talking to. Called at
        discovery, initialize, tools/list and tools/call, whichever comes first for that
        identity, so a client that only ever discovers still leaves a start record. Optional,
        and nothing it does can break the loop."""
        key = (client['name'], client['version'])
        if key in self.announced or len(self.announced) >= MAX_IDENTITIES:
            return
        self.announced.add(key)
        try:
            hook = getattr(self.server, 'opened', None)
            if callable(hook):
                hook({'client': dict(client), 'protocol': version, 'meta': dict(meta)})
        except (Exception, SystemExit) as exc:
            _log_failure('opened() hata verdi', exc)

    def call(self, params, meta, version, client):
        name, arguments = params.get('name'), params.get('arguments')
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not name:
            raise _ProtocolError(INVALID_PARAMS, 'Araç adı eksik.')
        if not isinstance(arguments, dict):
            raise _ProtocolError(INVALID_PARAMS, 'Araç argümanları bir nesne olmalı.')
        context = {'client': dict(client), 'protocol': version, 'meta': dict(meta)}
        try:
            value = self.server.call(name, arguments, context)
            text, structured = _tool_value(value)
        except InvalidArguments as exc:
            raise _ProtocolError(INVALID_PARAMS, str(exc) or 'Geçersiz araç argümanları.') from None
        except ToolError as exc:
            return _failure(str(exc) or GENERIC_FAILURE), False
        except Shutdown as exc:
            return _failure(str(exc) or GENERIC_FAILURE), True
        except (Exception, SystemExit) as exc:
            # SystemExit too: engine code reached through argparse exits on a bad argument, and
            # that must not end the conversation.
            _log_failure(f'{_label(name)} aracı hata verdi', exc)
            return _failure(GENERIC_FAILURE), False
        result = {'content': [{'type': 'text', 'text': text}], 'isError': False}
        if structured is not None and _structured_allowed(version):
            result['structuredContent'] = structured
        return result, False


def _unrun(item):
    """The reply for a batch item that was not run because the batch reply is already full."""
    if (isinstance(item, dict) and 'id' in item and type(item.get('id')) in (str, int)
            and isinstance(item.get('method'), str)):
        return _error(item['id'], INVALID_REQUEST, 'Toplu yanıt sınırı doldu; bu istek çalıştırılmadı.')
    return None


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

_WINDOWS = os.name == 'nt'


def _private_copy(fd):
    """A duplicate of a standard descriptor that only the protocol uses. Python documents a
    duplicated standard descriptor as inheritable on Windows, and an inherited copy would keep
    the client's pipe alive inside any child the engine starts, so inheritance is cleared
    explicitly. Windows also needs binary mode, or CRLF translation corrupts the framing; a
    failure there is raised, not ignored."""
    private = os.dup(fd)
    try:
        os.set_inheritable(private, False)
        if _WINDOWS:
            import msvcrt
            msvcrt.setmode(private, getattr(os, 'O_BINARY', 0x8000))
    except BaseException:
        os.close(private)
        raise
    return private


def _claim_stdout():
    """The protocol's private handle on the real stdout. File descriptor 1 is then pointed at
    stderr, so a print, a C extension or a child process the engine starts cannot write into the
    protocol. Returns (stream, owned)."""
    stream = sys.stdout
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return getattr(stream, 'buffer', stream), False
    private = _private_copy(fd)
    try:
        os.dup2(sys.stderr.fileno(), fd)
    except (AttributeError, OSError, ValueError):
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, fd)
        os.close(null)
    # Only now: anything printed before the loop started (site customisation, an import) is
    # still in the old stream's buffer, and flushing it must reach stderr, not the protocol.
    try:
        stream.flush()
    except (OSError, ValueError):
        pass
    # Unbuffered, so closing it never blocks on a client that stopped reading.
    return os.fdopen(private, 'wb', buffering=0), True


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
    private = _private_copy(fd)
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
    try:
        if stdout is None:
            stdout, own = _claim_stdout()
            if own:
                owned.append(stdout)
        if stdin is None:
            stdin, own = _claim_stdin()
            if own:
                owned.append(stdin)
    except (ImportError, OSError, ValueError) as exc:
        # Without private binary pipes every reply could be corrupted; better a clear refusal
        # in the client's server log than a conversation that breaks halfway.
        _log_failure('standart akışlar hazırlanamadı, sunucu başlamadı', exc)
        for stream in owned:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        return 1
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
