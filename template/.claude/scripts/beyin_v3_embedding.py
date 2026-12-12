"""Optional embedding candidate source, shadow only: settings, endpoints, budget, call log, status.

Default off. Nothing imports this module unless the state directory holds `embedding.json`
(the hook, `context --embedding`), the user runs `beyin.py embedding ...`, or doctor finds a
settings file or a kill switch. `beyin.py embedding off|shadow` is the only writer of the file.

This slice (#1195) has two modes, `off` and `shadow`. Shadow computes candidates, measures and
logs them; it never changes what the hook delivers or what `context` returns, and it never
changes what Jev is sent, its cache or its time budget. There is no `on`: a file that asks for
it is invalid and reads as off. The vector index, the ranking and the measurement live in
beyin_v3_embedding_index.py.

Nothing is sent before the user builds the index with `beyin.py embedding index --folder ...
--apply PLAN_ID` (only notes under the chosen folders). Two endpoints, chosen by command and
saved in the file, never by a key found in the environment:
- `openrouter` (default): POST https://openrouter.ai/api/v1/embeddings, model baai/bge-m3,
  key OPENROUTER_API_KEY (read only for this endpoint), pinned to zero-retention providers;
- `local`: a user-run OpenAI-compatible server on a loopback host, no key.

The key is read at call time, never stored, logged or echoed. Errors carry fixed codes only.
"""
from contextlib import contextmanager
import ipaddress
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
import statistics
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_NAME = 'embedding.json'
# The settings format. A file without it (the never-released draft of #1177) or with another
# value is invalid and reads as off: a later release that changes the format bumps it, and this
# release then sends nothing instead of guessing.
VERSION = 1
DISABLE_FILE = 'embedding.disabled'
DISABLE_ENV = 'BEYIN_EMBEDDING_DISABLE'
LOG_NAME = 'embedding-calls.jsonl'
LOG_LIMIT = 512000
# {"day": "YYYY-MM-DD" (local), "calls": n}, rewritten atomically under BUDGET_LOCK before every
# request, so concurrent requests cannot overshoot the daily cap.
BUDGET_NAME = 'embedding-budget.json'
BUDGET_LOCK = 'embedding-budget.lock'
ENV_FILE_LIMIT = 65536
MODES = ('off', 'shadow')
ENDPOINTS = ('openrouter', 'local')
OPENROUTER_URL = 'https://openrouter.ai/api/v1/embeddings'
OPENROUTER_MODEL = 'baai/bge-m3'
KEY_VARIABLE = 'OPENROUTER_API_KEY'
# Zero-retention pin (#1195): bge-m3 is served by Parasail and DeepInfra, both on OpenRouter's
# ZDR list. Measured live 2026-12-11: `only` restricts the endpoints whether or not fallbacks are
# allowed (`only: ["parasail"]` with fallbacks answered 429 three times out of three, never
# DeepInfra; an unmeetable `only` answers 404). With `allow_fallbacks: false` an overloaded
# Parasail failed the request (HTTP 429) instead of trying DeepInfra; with fallbacks inside
# `only` every request was answered. `order` tries DeepInfra first, Parasail when it fails. The
# response names the provider; any other name (or none) discards the answer. Not a setting.
OPENROUTER_ALLOW = ('parasail', 'deepinfra/fp32')
OPENROUTER_ORDER = ('deepinfra/fp32', 'parasail')
OPENROUTER_PROVIDERS = ('Parasail', 'DeepInfra')


def openrouter_routing():
    """The `provider` object of every OpenRouter embeddings request (a fresh copy)."""
    return dict(zdr=True, only=list(OPENROUTER_ALLOW), order=list(OPENROUTER_ORDER), allow_fallbacks=True)


PROVIDER_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}')
LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '::1')
LOCAL_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}')
DEFAULTS = dict(
    # One prompt request: `context --embedding`, and the hook's measurement, which runs in a
    # detached process after the hook answered (beyin_v3_embedding_index.measure_turn), so the
    # hook never waits for it. 2.5 s is the hook's agreed p95 budget; live (2026-12-11) query p95
    # was ~1.2 s with single requests up to 3.5 s, and 1.5 s cut 9 of 32. The request leaves at
    # most SEND_WINDOW (3 s) after the hand-off, so even the upper limit (5 s) ends before the
    # 10 s soft deadline and the 12 s lifetime.
    query_timeout=2.5,
    # One index request (at most BATCH notes).
    index_timeout=20.0,
    # Requests one `embedding index --apply` may send; the rest stays pending for the next run.
    max_calls_per_run=64,
    # All requests (index and query) per local calendar day; past it nothing is sent.
    max_calls_per_day=2000)
LIMITS = dict(query_timeout=(0.2, 5.0), index_timeout=(1.0, 60.0), max_calls_per_run=(1, 1000),
              max_calls_per_day=(1, 100000))
BATCH = 32
# Characters of one note sent to the endpoint: "title\ntext", cut here. One vector per note.
NOTE_CHARS = 6000
MIN_QUERY_CHARS = 12
QUERY_CHARS = 2000
RESPONSE_LIMIT = 16 * 1024 * 1024
# The body read for one request is capped while it is read, before any parsing, by the number of
# texts it carries: one bge-m3 vector (1024 floats) is about 25 KB of JSON, MAX_DIM floats about
# 200 KB. A prompt request may therefore answer with at most 64 KiB + 256 KiB.
RESPONSE_BASE = 64 * 1024
RESPONSE_PER_TEXT = 256 * 1024


def response_limit(texts):
    return min(RESPONSE_LIMIT, RESPONSE_BASE + RESPONSE_PER_TEXT * max(1, int(texts)))


MIN_DIM, MAX_DIM = 16, 8192


class EmbeddingError(RuntimeError):
    """A fixed diagnostic code; never response text or a key. `sent`: the request left this process."""

    def __init__(self, code, sent=False):
        super().__init__(code)
        self.code = code
        self.sent = sent


# ------------------------------------------------------------------ settings

def kill_source(state):
    """'file' (embedding.disabled), 'env' (BEYIN_EMBEDDING_DISABLE=1, this process only) or None."""
    if (Path(state) / DISABLE_FILE).exists():
        return 'file'
    return 'env' if os.environ.get(DISABLE_ENV) == '1' else None


def killed(state):
    return kill_source(state) is not None


def configured(state):
    return (Path(state) / CONFIG_NAME).exists()


def _supplied(state):
    path = Path(state) / CONFIG_NAME
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16000:
        raise ValueError('config_invalid')
    try:
        supplied = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError('config_invalid') from None
    if not isinstance(supplied, dict):
        raise ValueError('config_invalid')
    return supplied


def local_url(base):
    """The embeddings URL of a loopback OpenAI-compatible server, or ValueError.

    Only http(s) to localhost, 127.0.0.1 or ::1; no credentials, query or fragment. A base
    ending in /v1 gets /embeddings, any other base /v1/embeddings (as Jev's local endpoint).
    """
    if not isinstance(base, str) or not base.strip() or len(base) > 512:
        raise ValueError('local_base_url_invalid')
    try:
        parsed = urllib.parse.urlsplit(base.strip())
        parsed.port
    except ValueError:
        raise ValueError('local_base_url_invalid') from None
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('local_base_url_invalid')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('local_base_url_invalid')
    if parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError('local_endpoint_not_loopback')
    base = base.strip().rstrip('/')
    return base + '/embeddings' if base.endswith('/v1') else base + '/v1/embeddings'


def local_block(block):
    if not isinstance(block, dict) or set(block) != {'base_url', 'model'}:
        raise ValueError('config_invalid')
    local_url(block['base_url'])
    if not isinstance(block['model'], str) or not LOCAL_MODEL.fullmatch(block['model']):
        raise ValueError('local_model_invalid')
    return dict(block)


def validate(supplied):
    """Defaults applied, every value checked; `url` and `model` resolved for the endpoint."""
    if not isinstance(supplied, dict):
        raise ValueError('config_invalid')
    if 'version' not in supplied or type(supplied['version']) is not int:
        raise ValueError('config_invalid')
    if supplied['version'] != VERSION:
        raise ValueError('config_version_unsupported')
    if set(supplied) - set(DEFAULTS) - {'version', 'mode', 'endpoint', 'local', 'env_file'}:
        raise ValueError('config_invalid')
    config = dict(DEFAULTS, **supplied)
    if config.get('mode') not in MODES:
        raise ValueError('mode_unsupported' if config.get('mode') == 'on' else 'config_invalid')
    if config.get('endpoint') not in ENDPOINTS:
        raise ValueError('endpoint_unknown')
    if 'local' in config:
        config['local'] = local_block(config['local'])
    for name, (low, high) in LIMITS.items():
        value = config[name]
        if name.startswith('max_'):
            if type(value) is not int or not low <= value <= high:
                raise ValueError('config_invalid')
        elif type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('config_invalid')
    if 'env_file' in config and (not isinstance(config['env_file'], str) or not Path(config['env_file']).is_absolute()):
        raise ValueError('config_invalid')
    if config['endpoint'] == 'openrouter':
        config.update(url=OPENROUTER_URL, model=OPENROUTER_MODEL)
    else:
        if 'local' not in config:
            raise ValueError('config_invalid')
        config.update(url=local_url(config['local']['base_url']), model=config['local']['model'])
    return config


CODES = ('config_invalid', 'config_version_unsupported', 'mode_unsupported', 'endpoint_unknown',
         'local_base_url_invalid', 'local_endpoint_not_loopback', 'local_model_invalid')


def load_config(state, kill=None):
    """Validated settings; the kill switch reads as mode off without touching the file."""
    if not configured(state):
        raise ValueError('embedding_not_configured')
    config = validate(_supplied(state))
    config['saved_mode'] = config['mode']
    if killed(state) if kill is None else kill:
        config['mode'] = 'off'
    return config


# Codes that stop a run before a request leaves: the user switched embedding off or changed it.
STOP_CODES = ('embedding_kill_switch', 'embedding_off', 'configuration_changed', 'embedding_not_configured')


def recheck(state, config):
    """None while `config` may still send, else a STOP_CODES code. Read from disk and the
    environment at every call, so a kill switch, `embedding off` or a changed endpoint takes
    effect before the next request of a running command, not only at its start."""
    if killed(state):
        return 'embedding_kill_switch'
    if not configured(state):
        return 'embedding_not_configured'
    try:
        live = validate(_supplied(state))
    except (ValueError, OSError):
        return 'configuration_changed'
    if live['mode'] != 'shadow':
        return 'embedding_off'
    if any(live[name] != config.get(name) for name in ('endpoint', 'url', 'model')):
        return 'configuration_changed'
    return None


def inspect(state):
    """Safe inspection: no key read, no exception details. No file: valid and off, no config."""
    if not configured(state) and not (Path(state) / CONFIG_NAME).is_symlink():
        return dict(valid=True, mode='off', saved_mode='off', diagnostics=[], config=None)
    try:
        config = load_config(state)
    except ValueError as exc:
        return dict(valid=False, mode='off', diagnostics=[str(exc) if str(exc) in CODES else 'config_invalid'])
    except OSError:
        return dict(valid=False, mode='off', diagnostics=['config_invalid'])
    return dict(valid=True, mode=config['mode'], saved_mode=config['saved_mode'], diagnostics=[], config=config)


def _environment(config):
    """KEY_VARIABLE from env_file, then the environment (which wins); only for `openrouter`.

    The line syntax is beyin_v3_jev_client._environment's. A local endpoint reads no variable,
    so a key in the environment never reaches a loopback server.
    """
    if config.get('endpoint') != 'openrouter':
        return {}
    values = {}
    if config.get('env_file'):
        path = Path(config['env_file'])
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > ENV_FILE_LIMIT:
            raise ValueError('env_file_invalid')
        for line in path.read_text(encoding='utf-8').splitlines():
            match = re.fullmatch(r'\s*(?:export\s+)?(' + KEY_VARIABLE + r')\s*=\s*(.*?)\s*', line)
            if match:
                value = match[2]
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                values[match[1]] = value
    if KEY_VARIABLE in os.environ:
        values[KEY_VARIABLE] = os.environ[KEY_VARIABLE]
    return values


def key_of(config):
    try:
        return _environment(config).get(KEY_VARIABLE) or None
    except (ValueError, OSError, UnicodeDecodeError):
        return None


def ready_to_send(config):
    """None, or why no request may leave: mode, or the key the endpoint needs."""
    if config['mode'] != 'shadow':
        return 'embedding_off'
    if config['endpoint'] == 'openrouter' and not key_of(config):
        return 'credentials_missing'
    return None


def _replace(source, target, windows=None):
    """os.replace, retried briefly only for a Windows sharing violation (WinError 5/32/33): there
    a reader holding the target open for a moment (another request reading the budget file, a
    process reading embedding.json before each request) makes the replace fail. Four retries,
    225 ms in all, as beyin_v3_hook._safe_replace. On POSIX a PermissionError is raised at once."""
    attempts = 5 if (os.name == 'nt' if windows is None else windows) else 1
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if attempt == attempts - 1 or getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(0.015 * (2 ** attempt))


def _write_private(folder, name, value):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.is_symlink():
        raise ValueError('config_invalid')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as handle:
        temporary = handle.name
        os.chmod(temporary, 0o600)
        json.dump(value, handle, ensure_ascii=False)
    try:
        _replace(temporary, path)
    except BaseException:
        # A refused replace must not leave its copy in the state folder.
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def set_mode(state, mode, endpoint=None, base_url=None, model=None):
    """The only writer of embedding.json: strict validation, atomic 0600 write.

    `endpoint` is saved explicitly in the file; without one the saved endpoint stays, and a new
    file gets `openrouter`, the default. A corrupted or newer file is an error and stays
    untouched. `off` without a file writes nothing: the feature stays unconfigured.
    Returns the dict written, or None when nothing was written.
    """
    if mode not in MODES:
        raise ValueError('mode_unsupported' if mode == 'on' else 'mode_invalid')
    supplied = _supplied(state)
    if supplied:
        validate(supplied)  # refuse to rewrite an invalid or newer file
    if endpoint is not None and endpoint not in ENDPOINTS:
        raise ValueError('endpoint_unknown')
    endpoint = endpoint or supplied.get('endpoint') or 'openrouter'
    if (base_url is not None or model is not None) and endpoint != 'local':
        raise ValueError('local_option_requires_local_endpoint')
    if mode == 'off' and not supplied:
        return None
    if endpoint == 'local':
        block = dict(supplied.get('local') or {})
        if base_url is not None:
            block['base_url'] = base_url
        if model is not None:
            block['model'] = model
        if set(block) != {'base_url', 'model'}:
            raise ValueError('local_endpoint_requires_base_url_and_model')
        supplied['local'] = local_block(block)
    supplied.update(version=VERSION, mode=mode, endpoint=endpoint)
    validate(supplied)
    _write_private(Path(state), CONFIG_NAME, supplied)
    return supplied


# ------------------------------------------------------------------ HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise EmbeddingError('redirect_rejected')


def _opener(url):
    """The remote endpoint: redirects are refused. (Loopback URLs never reach urllib; see
    _local_transport.)"""
    return urllib.request.build_opener(_NoRedirect())


def _read_capped(response, limit):
    """At most `limit` bytes, enforced while reading and before anything is parsed."""
    raw = response.read(limit + 1)
    if len(raw) > limit:
        raise EmbeddingError('response_too_large', sent=True)
    return raw


def _pinned_connection(scheme, host, port, address, timeout, connect_timeout=None):
    """An http.client connection to `host` that connects to `address` (the one that was checked),
    not to whatever the name resolves to next. The connection itself may get a shorter wait
    (`connect_timeout`) than the socket's later reads and writes (`timeout`). Imported here: the
    hook never loads http.client or ssl for this module."""
    import http.client
    wait = timeout if connect_timeout is None else connect_timeout

    def connected():
        sock = socket.create_connection((address, port), wait)
        sock.settimeout(timeout)
        return sock
    if scheme == 'https':
        import ssl

        class Pinned(http.client.HTTPSConnection):
            def connect(self):
                self.sock = self._context.wrap_socket(connected(), server_hostname=self.host)
        return Pinned(host, port, timeout=timeout, context=ssl.create_default_context())

    class Pinned(http.client.HTTPConnection):
        def connect(self):
            self.sock = connected()
    return Pinned(host, port, timeout=timeout)


def loopback_addresses(url):
    """The URL's host resolved (the only resolution of a request); every address must be
    loopback. [address, ...] in the resolver's order, or raise."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if host not in LOOPBACK_HOSTS:
        raise EmbeddingError('local_endpoint_not_loopback')
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80),
                                   proto=socket.IPPROTO_TCP)
        addresses = [info[4][0].split('%')[0] for info in infos]
        checked = [ipaddress.ip_address(address) for address in addresses]
    except (OSError, ValueError):
        raise EmbeddingError('local_endpoint_unresolved') from None
    if not checked or not all(address.is_loopback for address in checked):
        raise EmbeddingError('local_endpoint_not_loopback')
    return addresses


# A loopback connection is made by the kernel in well under a millisecond, and refused at once
# on macOS and Linux. Windows refuses one only after retrying for about 2 s (Windows CI: the ::1
# attempt of `localhost` used up a 2 s request before 127.0.0.1 was tried). So while another
# checked address remains, one attempt waits at most this long; the last gets the rest.
LOCAL_CONNECT_TRY = 0.25


class _Write:
    """Whether a request body was written, decided once under a lock: the transport claims the
    write right before it, embed() cancels it when it stops waiting. So a transport thread that
    embed() gave up on (it may still be connecting) can never write the body afterwards, and
    embed() knows for certain whether the request is counted."""

    def __init__(self):
        self.lock, self.state = threading.Lock(), None

    def claim(self):
        with self.lock:
            if self.state is None:
                self.state = 'written'
            return self.state == 'written'

    def cancel(self):
        """True when nothing was written (and now never will be)."""
        with self.lock:
            if self.state is None:
                self.state = 'cancelled'
            return self.state == 'cancelled'


def _local_transport(url, body, timeout, addresses=None, write=None):
    """A loopback endpoint through http.client. `addresses` are the ones embed() resolved and
    checked (resolved here when called directly); the connection goes only to one of them, in
    the resolver's order (`localhost` is ::1 first on macOS; a server bound to 127.0.0.1 only is
    reached on the next one), never to a name resolved again and never to a non-loopback
    address. The body is written only after a connection is up and `write` (a _Write) allows it:
    when no connection comes up, the request never left this process
    (`local_endpoint_unreachable`, not counted in the budget). http.client
    reads no proxy settings and follows no redirects; no Authorization header is ever sent."""
    parsed = urllib.parse.urlsplit(url)
    addresses = list(addresses) if addresses is not None else loopback_addresses(url)
    if not addresses or not all(ipaddress.ip_address(a).is_loopback for a in addresses):
        raise EmbeddingError('local_endpoint_not_loopback')
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    connection = None
    deadline = time.monotonic() + timeout
    for position, address in enumerate(addresses):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Every address but the last gets at most LOCAL_CONNECT_TRY to connect (see there).
        wait = remaining if position == len(addresses) - 1 else min(LOCAL_CONNECT_TRY, remaining)
        candidate = _pinned_connection(parsed.scheme, parsed.hostname, port, address, timeout, wait)
        try:
            candidate.connect()
        except OSError:
            candidate.close()
            continue
        connection = candidate
        break
    if connection is None:
        raise EmbeddingError('local_endpoint_unreachable')
    try:
        if write is not None and not write.claim():
            raise EmbeddingError('deadline_exceeded')  # embed() stopped waiting: never written
        connection.request('POST', parsed.path or '/', body=json.dumps(body).encode(),
                           headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise EmbeddingError('redirect_rejected', sent=True)
        if response.status >= 400:
            raise urllib.error.HTTPError(url, response.status, 'error', response.headers, None)
        return json.loads(_read_capped(response, response_limit(len(body.get('input') or ()))))
    finally:
        connection.close()


def _transport(url, body, key, timeout):
    if urllib.parse.urlsplit(url).hostname in LOOPBACK_HOSTS:
        return _local_transport(url, body, timeout)
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST', headers=headers)
    with _opener(url).open(request, timeout=timeout) as response:
        return json.loads(_read_capped(response, response_limit(len(body.get('input') or ()))))


_REAL_TRANSPORT = _transport
# Refusals raised before the body left this process: the reserved request is given back.
NOT_SENT = ('local_endpoint_unreachable', 'local_endpoint_not_loopback', 'local_endpoint_unresolved',
            'send_window_passed')


def _bounded(transport, url, body, key, timeout):
    """Bound caller latency even when a server dribbles bytes between socket timeouts."""
    output = queue.Queue(maxsize=1)

    def call():
        try:
            output.put((True, transport(url, body, key, timeout)))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            output.put((False, exc))
    threading.Thread(target=call, daemon=True).start()
    try:
        success, value = output.get(timeout=timeout)
    except queue.Empty:
        raise EmbeddingError('deadline_exceeded') from None
    if not success:
        raise value
    return value




def _code(exc):
    if isinstance(exc, EmbeddingError):
        return exc.code
    if isinstance(exc, urllib.error.HTTPError):
        # 429 keeps Jev's name. Live (2026-12-11) every 429 was OpenRouter relaying "The engine is
        # currently overloaded" from the provider, not a limit of the user's key.
        return ({401: 'http_unauthorized', 402: 'http_payment_required', 403: 'http_forbidden', 404: 'http_not_found',
                 429: 'http_rate_limited'}.get(exc.code) or ('http_server_error' if 500 <= exc.code <= 599 else 'http_error'))
    if isinstance(exc, (TimeoutError, socket.timeout)) or (
            isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, (TimeoutError, socket.timeout))):
        return 'deadline_exceeded'
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return 'response_invalid'
    return 'request_failed'


def _vectors(raw, count):
    data = raw.get('data') if isinstance(raw, dict) else None
    if not isinstance(data, list) or len(data) != count:
        raise EmbeddingError('response_invalid', sent=True)
    out, dim = [None] * count, None
    for item in data:
        index = item.get('index') if isinstance(item, dict) else None
        vector = item.get('embedding') if isinstance(item, dict) else None
        if type(index) is not int or not 0 <= index < count or out[index] is not None or not isinstance(vector, list):
            raise EmbeddingError('response_invalid', sent=True)
        if dim is None:
            dim = len(vector)
        if len(vector) != dim or not MIN_DIM <= dim <= MAX_DIM:
            raise EmbeddingError('response_invalid', sent=True)
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in vector):
            raise EmbeddingError('response_invalid', sent=True)
        norm = math.sqrt(sum(v * v for v in vector))
        if not norm:
            raise EmbeddingError('response_invalid', sent=True)
        out[index] = [v / norm for v in vector]
    return out


def _usage(raw):
    usage = raw.get('usage') if isinstance(raw, dict) else None
    result = {}
    if isinstance(usage, dict):
        tokens = usage.get('prompt_tokens', usage.get('total_tokens'))
        if type(tokens) is int and 0 <= tokens <= 10 ** 9:
            result['input_tokens'] = tokens
        cost = usage.get('cost')
        if type(cost) in (int, float) and math.isfinite(cost) and 0 <= cost <= 1000:
            result['cost'] = float(cost)
    return result


def request_body(config, texts):
    """What one request carries: the model, the texts and, for OpenRouter, the provider pin."""
    body = dict(model=config['model'], input=list(texts))
    if config['endpoint'] == 'openrouter':
        body['provider'] = openrouter_routing()
    return body


def embed(state, config, texts, *, purpose, timeout, transport=None, path=None, send_by=None):
    """(unit vectors, details) for `texts` (at most BATCH) in one request, logged as counters.

    details: latency_ms and, when reported, input_tokens, cost and reported_provider. Raises
    EmbeddingError with a fixed code. Mode, key and budget are checked before anything is sent;
    the request is counted in the daily budget before it leaves, failed ones too; one whose body
    was never written is given back (a last-moment stop, the send window, and for the local
    endpoint no connection or a connection still pending when the wait ended; see _Write). A
    remote request is counted once it is handed to urllib. `send_by`
    (epoch seconds): nothing is sent after it (`send_window_passed`).
    """
    started = time.monotonic()
    row = dict(purpose=purpose, mode=config['mode'], endpoint=config['endpoint'], texts=len(texts),
               chars=sum(len(t) for t in texts if isinstance(t, str)), http_requests=0, degraded=False, path=path)
    held = False
    write = None
    try:
        if not texts or len(texts) > BATCH or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise EmbeddingError('payload_invalid')
        reason = ready_to_send(config) or recheck(state, config)
        if reason:
            raise EmbeddingError(reason)
        used = _budget_calls(state)
        if used is None:
            raise EmbeddingError('budget_unavailable')
        if used >= config['max_calls_per_day']:
            raise EmbeddingError('daily_budget_exhausted')
        sender = transport or _transport
        write = None
        if config['endpoint'] == 'local':
            # The one resolution of this request: refused here before the budget is touched
            # (a hosts-file `localhost` that points elsewhere), and the real transport connects
            # only to these checked addresses.
            addresses = loopback_addresses(config['url'])
            if sender is _REAL_TRANSPORT:
                write = _Write()

                def sender(url, body, key, timeout, _addresses=tuple(addresses)):
                    return _local_transport(url, body, timeout, _addresses, write)
        reserved = reserve(state, config['max_calls_per_day'], wait=min(0.5, timeout))
        if reserved is not None:
            raise EmbeddingError(reserved)
        held = True
        # Checked again right before the request: a kill switch or `embedding off` that arrived
        # while this process waited (another batch, the budget lock) stops it here.
        reason = recheck(state, config)
        if reason:
            raise EmbeddingError(reason)
        if send_by is not None and time.time() > send_by:
            raise EmbeddingError('send_window_passed')
        body = request_body(config, texts)
        row['http_requests'] = 1
        raw = _bounded(sender, config['url'], body, key_of(config), timeout)
        details = _usage(raw)
        row.update(details)
        if config['endpoint'] == 'openrouter':
            reported = raw.get('provider') if isinstance(raw, dict) else None
            if isinstance(reported, str) and PROVIDER_NAME.fullmatch(reported):
                row['reported_provider'] = details['reported_provider'] = reported
            if reported not in OPENROUTER_PROVIDERS:
                # The pin was not honoured (or the field is gone): the vectors are discarded.
                raise EmbeddingError('provider_mismatch', sent=True)
        vectors = _vectors(raw, len(texts))
        details['latency_ms'] = round((time.monotonic() - started) * 1000, 3)
        return vectors, details
    except Exception as exc:
        row.update(degraded=True, code=_code(exc))
        if row['code'] in NOT_SENT or (write is not None and write.cancel()):
            # The local body was never written (no connection; or still connecting when the
            # wait ended, and now it never will be).
            row['http_requests'] = 0
        if held and not row['http_requests']:
            # Reserved, then refused before the body left this machine (kill switch or `embedding
            # off` seen at the last check, send window, no loopback connection): not a request,
            # so not counted against today's budget.
            release(state)
        if isinstance(exc, urllib.error.HTTPError):
            try:
                exc.close()
            except Exception:
                pass
        raise EmbeddingError(row['code'], sent=bool(row['http_requests'])) from None
    finally:
        row['latency_ms'] = round((time.monotonic() - started) * 1000, 3)
        if row['http_requests']:
            log_call(state, row)


# ------------------------------------------------------------------ locks and the daily budget

def _lock(handle):
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle):
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def file_lock(path, wait=0.0):
    """An exclusive lock on `path` (0600), retried for `wait` seconds; contention raises
    BlockingIOError on every platform (msvcrt raises a plain OSError, read the same way)."""
    path = Path(path)
    if path.is_symlink():
        raise BlockingIOError('lock_unsafe')
    end = time.monotonic() + max(0.0, wait)
    with path.open('a+b') as handle:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        while True:
            try:
                _lock(handle)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise BlockingIOError('busy') from None
                time.sleep(0.01)
        try:
            yield
        finally:
            try:
                _unlock(handle)
            except OSError:
                pass


def _today():
    return time.strftime('%Y-%m-%d', time.localtime())


def _budget_calls(state):
    """Requests counted today: 0 when the file is missing or holds another day's valid count;
    None (fail closed: nothing is sent, `budget_unavailable`) when it is a link, unreadable,
    corrupt or of an unknown shape. Deleting the file resets today's count."""
    path = Path(state) / BUDGET_NAME
    try:
        if path.is_symlink():
            return None
        if not path.exists():
            return 0
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not (isinstance(data, dict) and isinstance(data.get('day'), str) and type(data.get('calls')) is int
            and data['calls'] >= 0):
        return None
    return data['calls'] if data['day'] == _today() else 0


def reserve(state, limit, wait=0.5):
    """Count one request against today's budget before it is sent. None, or the refusal code."""
    folder = Path(state)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with file_lock(folder / BUDGET_LOCK, wait):
            calls = _budget_calls(folder)
            if calls is None:
                return 'budget_unavailable'
            if calls >= limit:
                return 'daily_budget_exhausted'
            _write_private(folder, BUDGET_NAME, dict(day=_today(), calls=calls + 1))
    except (OSError, ValueError):
        return 'budget_unavailable'
    return None


def release(state):
    """Give back one reserved request that never left this machine (see NOT_SENT)."""
    folder = Path(state)
    try:
        with file_lock(folder / BUDGET_LOCK, 0.5):
            calls = _budget_calls(folder)
            if calls:
                _write_private(folder, BUDGET_NAME, dict(day=_today(), calls=calls - 1))
    except (OSError, ValueError):
        pass


def calls_today(state):
    calls = _budget_calls(state)
    return float('inf') if calls is None else calls


# ------------------------------------------------------------------ call log

_LOG_KEYS = {'purpose', 'event', 'mode', 'endpoint', 'path', 'texts', 'chars', 'http_requests', 'degraded', 'code',
             'latency_ms', 'input_tokens', 'cost', 'reported_provider', 'outcome', 'candidates', 'compared',
             'in_strict', 'in_jev_pool', 'in_delivered', 'new', 'delivered', 'top1_delivered',
             'jev_mode', 'jev_scored', 'jev_verified', 'jev_judged', 'jev_accepted', 'rank_ms', 'results',
             'in_results', 'top1_in_results', 'embedded', 'pending', 'dropped', 'failed_requests'}


def _loggable(key, value):
    if value is None or type(value) is bool:
        return True
    if type(value) in (int, float):
        return math.isfinite(value) and 0 <= value <= 1e12
    if not isinstance(value, str):
        return False
    if key == 'reported_provider':
        return bool(PROVIDER_NAME.fullmatch(value))
    return bool(re.fullmatch(r'[a-z0-9_]{1,64}', value))


def log_call(state, row):
    """Counters only: never prompt text, note text, vectors, record ids, paths or keys."""
    row = {k: v for k, v in row.items() if k in _LOG_KEYS and _loggable(k, v)}
    try:
        path = Path(state) / LOG_NAME
        if path.is_symlink():
            return
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            # Rotation by rename under the budget lock; a busy lock skips rotation this time.
            try:
                with file_lock(Path(state) / BUDGET_LOCK, 0.0):
                    if path.stat().st_size > LOG_LIMIT and not (Path(state) / (LOG_NAME + '.1')).is_symlink():
                        os.replace(path, Path(state) / (LOG_NAME + '.1'))
            except OSError:
                pass
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags, 0o600), 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(dict(row, at=round(time.time(), 3))) + '\n')
    except OSError:
        pass


def _rows(state, seconds=86400):
    lines = []
    for name in (LOG_NAME + '.1', LOG_NAME):
        path = Path(state) / name
        try:
            if not path.is_symlink():
                lines += path.read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeDecodeError):
            continue
    now, rows = time.time(), []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and type(row.get('at')) in (int, float) and -1 <= now - row['at'] <= seconds:
            rows.append(row)
    return rows


def _percentile(values, share):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * share) - 1)] if ordered else None


def recent(state):
    """The last 24 hours, summed: requests, cost, latency and the shadow measurement counters."""
    summary = dict(query_requests=0, index_requests=0, texts=0, chars=0, degraded=0, codes=[], cost=0.0,
                   reported_providers=[], query_median_latency_ms=None, query_p95_latency_ms=None,
                   shadow_turns=0, measured_turns=0, candidates=0, in_strict=0, in_jev_pool=0, in_delivered=0,
                   new=0, jev_judged=0, jev_accepted=0, delivered=0, busy_turns=0)
    latencies, providers = [], set()
    for row in _rows(state):
        purpose = row.get('purpose')
        if purpose in ('index', 'query'):
            summary[purpose + '_requests'] += int(row.get('http_requests') or 0)
            summary['texts'] += int(row.get('texts') or 0)
            summary['chars'] += int(row.get('chars') or 0)
            summary['cost'] += float(row.get('cost') or 0)
            if isinstance(row.get('reported_provider'), str):
                providers.add(row['reported_provider'])
            if row.get('degraded'):
                summary['degraded'] += 1
                if row.get('code'):
                    summary['codes'].append(row['code'])
            elif purpose == 'query' and type(row.get('latency_ms')) in (int, float):
                latencies.append(row['latency_ms'])
        elif row.get('event') in ('hook_shadow', 'context_shadow'):
            summary['shadow_turns'] += 1
            if row.get('code') == 'measure_busy':
                summary['busy_turns'] += 1
            if row.get('outcome') == 'measured':
                summary['measured_turns'] += 1
                for name in ('candidates', 'in_strict', 'in_jev_pool', 'in_delivered', 'new', 'jev_judged',
                             'jev_accepted', 'delivered'):
                    summary[name] += int(row.get(name) or 0)
        elif row.get('event') == 'index_apply':
            summary['last_index_apply'] = {k: row.get(k) for k in ('at', 'outcome', 'code', 'embedded', 'pending', 'dropped')
                                           if row.get(k) is not None}
    summary['codes'] = sorted(set(summary['codes']))
    summary['reported_providers'] = sorted(providers)
    summary['cost'] = round(summary['cost'], 8)
    if latencies:
        summary['query_median_latency_ms'] = statistics.median(latencies)
        summary['query_p95_latency_ms'] = _percentile(latencies, .95)
    return summary


# ------------------------------------------------------------------ prompt gate

def query_gate(state, query):
    """None when the prompt may be embedded, else a fixed reason (Jev's per-turn bars, the local
    secret scan). A prompt that matches the scan is never sent."""
    if not isinstance(query, str) or len(query.strip()) < MIN_QUERY_CHARS:
        return 'query_too_short'
    try:
        from beyin_v3 import STOPWORDS
        from beyin_v3_passage import ACK_WORDS, _query_terms
        terms, _compounds = _query_terms(query, STOPWORDS)
        if not terms or terms <= ACK_WORDS:
            return 'query_acknowledgement'
        from beyin_v3_secrets import redact
        _, count = redact(query, state)
    except (ImportError, ValueError, OSError):
        return 'query_check_failed'
    if count:
        return 'query_sensitive'
    return None


def query_text(query):
    """At most QUERY_CHARS characters of the prompt. Cut before stripping, so the text is always
    part of the first QUERY_CHARS characters, the part Jev's auto_context sends (AUTO_PROMPT)."""
    return query[:QUERY_CHARS].strip()


# ------------------------------------------------------------------ status

HOOK_FIXES = {
    'jev_not_configured': 'beyin.py jev shadow --enable auto_context',
    'jev_config_invalid': 'fix or remove jev.json',
    'jev_off': 'beyin.py jev shadow --enable auto_context',
    'jev_kill_switch': 'remove jev.disabled / unset BEYIN_JEV_DISABLE',
    'auto_context_disabled': 'beyin.py jev shadow --enable auto_context',
    'jev_key_missing': 'set the Jev provider key (beyin.py jev status)',
    'context_mode_not_turn': 'beyin.py preferences --context-mode turn',
    'index_missing': 'beyin.py embedding index --folder FOLDER',
    'index_stale': 'beyin.py embedding index --folder FOLDER (the endpoint or model changed)',
    'credentials_missing': 'set ' + KEY_VARIABLE,
    'jev_provider_local': 'Jev uses the local Laya server: its prompts stay on this machine, so the remote endpoint is never sent one; use embedding shadow --endpoint local',
    'budget_unavailable': 'delete the unreadable ' + BUDGET_NAME + ' (resets today\'s count)',
}


def prompt_left_with_jev(advice, jev_provider, endpoint):
    """Whether this hook turn may embed its prompt (#1195: only where Jev itself sent it).

    True only when Jev's auto_context call on this turn put a request carrying the prompt on the
    wire: not a cache hit, not a call refused or abandoned before sending (budget, credentials,
    configuration, source change, no connection), and an answer or an HTTP status came back.
    For the remote endpoint the Jev provider must be remote too (TypeSafe, Vercel, OpenRouter):
    a turn Jev kept on this machine (Laya) never sends the prompt to OpenRouter. For the local
    endpoint (also on this machine) a Laya request counts the same way.
    """
    if not isinstance(advice, dict) or advice.get('cache_hit') or not advice.get('http_requests'):
        return False
    if advice.get('degraded'):
        codes = [str(code) for code in advice.get('diagnostics') or []]
        if not any(code.startswith('http_') or code == 'answers_invalid' for code in codes):
            return False
    if endpoint == 'openrouter' and jev_provider == 'laya':
        return False
    return True


def jev_sends(state, endpoint=None):
    """(True, None) when Jev's per-turn path is set up to send the prompt somewhere, else
    (False, reason). Necessary, not sufficient: on each turn prompt_left_with_jev decides from
    what Jev actually did. Used for status; reads jev.json only when it exists.
    """
    if not (Path(state) / 'jev.json').exists():
        return False, 'jev_not_configured'
    import beyin_v3_jev_client as client
    mode = client.inspect_config(state)
    if not mode.get('valid'):
        return False, 'jev_config_invalid'
    if mode['mode'] == 'off':
        return False, 'jev_kill_switch' if client.killed(state) else 'jev_off'
    if 'auto_context' not in mode.get('features', []):
        return False, 'auto_context_disabled'
    if mode.get('provider') == 'laya' and endpoint == 'openrouter':
        return False, 'jev_provider_local'
    if mode.get('provider') != 'laya':
        try:
            present = bool(client._environment(client.load_config(state)).get(client.key_variable(mode.get('provider'))))
        except Exception:
            present = False
        if not present:
            return False, 'jev_key_missing'
    return True, None


NOTICE_OPENROUTER = ('embedding is shadow: nothing you receive changes. Sent to {url} (model {model}, providers pinned to '
                     'zero-retention {allow}): the title and first {chars} characters of each eligible note under the '
                     'folders you index, only when you run `embedding index ... --apply`; and the prompt (at most {query} '
                     'characters) of hook turns on which Jev auto_context actually sent it to a remote provider, and of '
                     '`context --embedding`.')
NOTICE_LOCAL = ('embedding is shadow: nothing you receive changes. Sent only to the local server {url} (model {model}): '
                'the same note text and prompts as the remote endpoint; the same privacy rules apply.')


def status(state, context_mode=None):
    """What `embedding status` and doctor show. Whether a key exists, never the key."""
    source = kill_source(state)
    info = inspect(state)
    result = dict(mode=info['mode'], saved_mode=info.get('saved_mode', 'off'), configured=configured(state),
                  config_valid=info['valid'], kill_switch=source is not None, kill_switch_source=source,
                  modes=list(MODES), delivers=False)
    if info['diagnostics']:
        result['diagnostics'] = info['diagnostics']
        result['warning'] = 'embedding.json is not usable by this version (' + info['diagnostics'][0] + '); nothing is sent.'
    if not info['valid'] or info['config'] is None:
        return result
    config = info['config']
    endpoint = dict(kind=config['endpoint'], url=config['url'], model=config['model'])
    if config['endpoint'] == 'openrouter':
        endpoint.update(provider_pin=openrouter_routing(), accepted_providers=list(OPENROUTER_PROVIDERS),
                        key_variable=KEY_VARIABLE)
        result['key_present'] = bool(key_of(config))
        if config['saved_mode'] != 'off' and not result['key_present']:
            result['warning'] = KEY_VARIABLE + ' is not set; nothing is sent.'
    else:
        endpoint.update(loopback=True, key_required=False)
    result['endpoint'] = endpoint
    result['budgets'] = {k: config[k] for k in DEFAULTS}
    try:
        from beyin_v3_embedding_index import index_stats
        result['index'] = index_stats(state, config)
    except Exception:
        result['index'] = dict(present=False, error='index_unreadable')
    result['last_24h'] = recent(state)
    used = _budget_calls(state)
    result['budget_today'] = dict(day=_today(), calls=used, limit=config['max_calls_per_day'],
                                  exhausted=used is not None and used >= config['max_calls_per_day'])
    if used is None:
        result['budget_today']['unavailable'] = True
        result.setdefault('diagnostics', []).append('budget_unavailable')
        result['warning'] = BUDGET_NAME + ' is unreadable or corrupt; nothing is sent until it is fixed or deleted.'
    if config['saved_mode'] == 'shadow':
        result['notice'] = (NOTICE_OPENROUTER if config['endpoint'] == 'openrouter' else NOTICE_LOCAL).format(
            url=config['url'], model=config['model'], allow=', '.join(OPENROUTER_ALLOW), chars=NOTE_CHARS, query=QUERY_CHARS)
    if config['mode'] == 'shadow':
        try:
            result['hook_shadow'] = hook_shadow_state(state, config, result['index'], context_mode)
        except Exception:
            result['hook_shadow'] = dict(active=False, reason='jev_config_invalid', fix=HOOK_FIXES['jev_config_invalid'])
    return result


def hook_shadow_state(state, config, index, context_mode=None):
    """Whether hook turns measure embedding candidates now, and if not, why and how to fix it."""
    ready, reason = jev_sends(state, config['endpoint'])
    if ready and context_mode not in (None, 'turn'):
        ready, reason = False, 'context_mode_not_turn'
    if ready and not index.get('notes'):
        ready, reason = False, 'index_missing'
    if ready and not index.get('matches_config'):
        ready, reason = False, 'index_stale'
    if ready and ready_to_send(config):
        ready, reason = False, ready_to_send(config)
    if ready:
        return dict(active=True, message='On hook turns where Jev auto_context actually sent the prompt (not cached, not '
                                         'refused), a separate process started after the hook answered embeds it and logs '
                                         'how the embedding candidates compare; the delivered context does not change.')
    return dict(active=False, reason=reason, fix=HOOK_FIXES.get(reason, ''),
                message='embedding shadow makes no hook call now (' + reason + ').')
