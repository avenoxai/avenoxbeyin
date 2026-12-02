"""Optional embedding candidate source: settings, OpenRouter client, call log and status.

Default off. Nothing imports this module unless the state directory holds `embedding.json`
(or the doctor/status paths find the kill switch), so a vault that never enabled it behaves
byte for byte as before. `beyin.py embedding status|off|shadow|on` is the only writer of the
file. The index and the ranking live in beyin_v3_embedding_index.py.

What an embedding is used for (docs/v3/EMBEDDING.md):
- per-turn hook: candidates for the Jev advisor's loose pool only. A note found by meaning
  alone is never delivered without a Jev score at or above the rescue threshold;
- `context --jev`: extra candidates in the manual pool, scored by Jev the same way;
- `context --embedding`: explicit, user-initiated, ungated semantic results, marked as such.

The key is read from the environment (or `env_file`) at call time, never stored, logged,
cached or echoed. Errors carry fixed codes only, never response text.
"""
import hashlib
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
DISABLE_FILE = 'embedding.disabled'
DISABLE_ENV = 'BEYIN_EMBEDDING_DISABLE'
LOG_NAME = 'embedding-calls.jsonl'
LOG_LIMIT = 512000
# One provider. The decision against a local/loopback provider is recorded in
# docs/v3/decisions/embedding-candidates.md; the explicit `provider` field lets a later
# release add one and lets this release reject a value it does not know (fail safe: off).
PROVIDERS = ('openrouter',)
OPENROUTER_ENDPOINT = 'https://openrouter.ai/api/v1/embeddings'
KEY_VARIABLE = 'OPENROUTER_API_KEY'
DEFAULT_MODEL = 'baai/bge-m3'
DEFAULTS = dict(mode='off', provider='openrouter', model=DEFAULT_MODEL,
                # The hook embeds the prompt while it gathers lexical candidates, then waits at most
                # this long (and never past the point that leaves Jev one second of the turn).
                # Measured from this machine on 2026-12-02, one new process per request as in the
                # hook: usually 450-900 ms, but in slow periods 28% of 270 hook requests exceeded
                # 1.5 s and single requests took up to 5.9 s. 2.0 is the cap the hook can afford.
                query_timeout=2.0,
                # One indexing request (32 texts, ~3 s measured). A slow API ends the index step,
                # never the sync; INDEX_CONCURRENCY requests run at once.
                index_timeout=20.0,
                # Wall-clock seconds one index update may start new requests for (sync, context,
                # background worker); the rest waits for the next update.
                index_seconds=30,
                # HTTP requests one index update may make (32 texts each).
                max_calls_per_sync=32,
                # All requests (index + queries) in the last 24 hours; past it nothing is sent.
                max_calls_per_day=2000)
LIMITS = dict(query_timeout=(0.1, 2.0), index_timeout=(1.0, 60.0), index_seconds=(1, 600), max_calls_per_sync=(1, 1000),
              max_calls_per_day=(1, 100000))
MODES = ('off', 'shadow', 'on')
MODEL = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}')
BATCH = 32
RESPONSE_LIMIT = 16 * 1024 * 1024
MIN_DIM, MAX_DIM = 16, 8192
# Same bound as the Jev hook path (beyin_v3_jev.AUTO_MIN_CHARS): a one or two word prompt
# carries no reliable topic, and acknowledgements never reach the provider.
MIN_QUERY_CHARS = 12
MAX_QUERY_CHARS = 2000
NOTICE = ('embedding is {mode}: eligible internal/public note text (title, whole note and its passages) is sent '
          'to OpenRouter ({endpoint}, model {model}) when the index is built or a note changes, and every eligible '
          'prompt of a hook turn that Jev can judge, of context --jev and of context --embedding is sent to embed it. '
          'Private, local-only (remote_allowed: false), sensitive, daily/ and secret-matching text is never sent.')


class EmbeddingError(RuntimeError):
    """A fixed diagnostic code; never response text or a key."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------ settings

def killed(state):
    return os.environ.get(DISABLE_ENV) == '1' or (Path(state) / DISABLE_FILE).exists()


def configured(state):
    return (Path(state) / CONFIG_NAME).exists()


def _supplied(state):
    path = Path(state) / CONFIG_NAME
    if not path.exists():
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


def validate(supplied):
    """Defaults applied, every value checked. Unknown provider -> provider_unknown (off)."""
    if not isinstance(supplied, dict) or set(supplied) - set(DEFAULTS) - {'env_file'}:
        raise ValueError('config_invalid')
    config = dict(DEFAULTS, **supplied)
    if config['provider'] not in PROVIDERS:
        raise ValueError('provider_unknown')
    if config['mode'] not in MODES:
        raise ValueError('config_invalid')
    if not isinstance(config['model'], str) or not MODEL.fullmatch(config['model']):
        raise ValueError('config_invalid')
    for name, (low, high) in LIMITS.items():
        value = config[name]
        if name.startswith('max_') or name == 'index_seconds':
            if type(value) is not int or not low <= value <= high:
                raise ValueError('config_invalid')
        elif type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('config_invalid')
    if 'env_file' in config and (not isinstance(config['env_file'], str) or not Path(config['env_file']).is_absolute()):
        raise ValueError('config_invalid')
    config['endpoint'] = OPENROUTER_ENDPOINT
    return config


def load_config(state):
    """Validated settings; the kill switch reads as mode off without touching the file."""
    config = validate(_supplied(state))
    config['saved_mode'] = config['mode']
    if killed(state):
        config['mode'] = 'off'
    return config


def inspect(state):
    """Safe inspection: no key read, no exception details."""
    try:
        config = load_config(state)
    except ValueError as exc:
        code = str(exc) if str(exc) in ('config_invalid', 'provider_unknown') else 'config_invalid'
        return dict(valid=False, mode='off', diagnostics=[code])
    except OSError:
        return dict(valid=False, mode='off', diagnostics=['config_invalid'])
    return dict(valid=True, mode=config['mode'], saved_mode=config['saved_mode'], provider=config['provider'],
                model=config['model'], endpoint=config['endpoint'], diagnostics=[], config=config)


def _environment(config):
    values = {}
    if config.get('env_file'):
        path = Path(config['env_file'])
        if not path.is_absolute() or not path.is_file():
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


def set_mode(state, mode, provider=None, model=None):
    """The only writer of embedding.json: strict validation, atomic 0600 write.

    A corrupted file is an error and stays untouched. Valid hand-added keys are kept. The
    provider is always written explicitly, so another release can validate it.
    """
    if mode not in MODES:
        raise ValueError('mode_invalid')
    supplied = _supplied(state)
    validate(supplied)  # refuse to rewrite an invalid file
    if provider is not None:
        if provider not in PROVIDERS:
            raise ValueError('provider_unknown')
        supplied['provider'] = provider
    supplied.setdefault('provider', DEFAULTS['provider'])
    if model is not None:
        if not isinstance(model, str) or not MODEL.fullmatch(model):
            raise ValueError('embedding_model_invalid')
        supplied['model'] = model
    supplied['mode'] = mode
    validate(supplied)
    folder = Path(state)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / CONFIG_NAME
    if path.is_symlink():
        raise ValueError('config_invalid')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as handle:
        os.chmod(handle.name, 0o600)
        json.dump(supplied, handle, ensure_ascii=False)
        temporary = handle.name
    os.replace(temporary, path)
    os.chmod(path, 0o600)
    return supplied


# ------------------------------------------------------------------ HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise EmbeddingError('redirect_rejected')


def _transport(endpoint, body, key, timeout):
    """POST to the fixed HTTPS endpoint: redirects refused, configured HTTPS proxy kept (as Jev)."""
    if urllib.parse.urlsplit(endpoint).scheme != 'https':
        raise EmbeddingError('endpoint_invalid')
    request = urllib.request.Request(endpoint, data=json.dumps(body).encode(), method='POST',
                                     headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        raw = response.read(RESPONSE_LIMIT + 1)
        if len(raw) > RESPONSE_LIMIT:
            raise EmbeddingError('response_too_large')
        return json.loads(raw)


def _bounded(transport, endpoint, body, key, timeout):
    """Bound caller latency even when a server dribbles bytes between socket timeouts."""
    output = queue.Queue(maxsize=1)

    def call():
        try:
            output.put((True, transport(endpoint, body, key, timeout)))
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
        return ({401: 'http_unauthorized', 402: 'http_payment_required', 403: 'http_forbidden',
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
        raise EmbeddingError('response_invalid')
    out, dim = [None] * count, None
    for item in data:
        index = item.get('index') if isinstance(item, dict) else None
        vector = item.get('embedding') if isinstance(item, dict) else None
        if type(index) is not int or not 0 <= index < count or out[index] is not None or not isinstance(vector, list):
            raise EmbeddingError('response_invalid')
        if dim is None:
            dim = len(vector)
        if len(vector) != dim or not MIN_DIM <= dim <= MAX_DIM:
            raise EmbeddingError('response_invalid')
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in vector):
            raise EmbeddingError('response_invalid')
        norm = math.sqrt(sum(v * v for v in vector))
        if not norm:
            raise EmbeddingError('response_invalid')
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


def embed(state, config, texts, *, purpose, timeout, transport=None, path=None):
    """Unit vectors for `texts` (at most BATCH) in one request, logged as counters.

    Raises EmbeddingError with a fixed code. The daily request budget is checked before the
    key is read, so an exhausted budget sends nothing.
    """
    started = time.monotonic()
    row = dict(purpose=purpose, mode=config['mode'], provider=config['provider'], texts=len(texts),
               http_requests=0, degraded=False, path=path)
    try:
        if not texts or len(texts) > BATCH or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise EmbeddingError('payload_invalid')
        if calls_today(state) >= config['max_calls_per_day']:
            raise EmbeddingError('daily_budget_exhausted')
        key = key_of(config)
        if not key:
            raise EmbeddingError('credentials_missing')
        body = dict(model=config['model'], input=list(texts))
        row['http_requests'] = 1
        raw = _bounded(transport or _transport, config['endpoint'], body, key, timeout)
        vectors = _vectors(raw, len(texts))
        row.update(_usage(raw))
        return vectors
    except Exception as exc:
        row.update(degraded=True, code=_code(exc))
        if isinstance(exc, urllib.error.HTTPError):
            try:
                exc.close()
            except Exception:
                pass
        raise EmbeddingError(row['code']) from None
    finally:
        row['latency_ms'] = round((time.monotonic() - started) * 1000, 3)
        if row['http_requests'] or row['degraded']:
            log_call(state, row)


# ------------------------------------------------------------------ call log

_LOG_KEYS = {'purpose', 'mode', 'provider', 'texts', 'http_requests', 'degraded', 'code', 'latency_ms',
             'input_tokens', 'cost', 'event', 'path', 'outcome', 'candidates', 'new_to_pool', 'sent', 'rescued',
             'kept', 'notes', 'pending', 'purged'}


def log_call(state, row):
    """Counters only: never prompt text, note text, vectors, ids or keys."""
    row = {k: v for k, v in row.items() if k in _LOG_KEYS and (
        v is None or type(v) is bool or (type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1e12)
        or (isinstance(v, str) and re.fullmatch(r'[a-z_]{1,64}', v)))}
    try:
        path = Path(state) / LOG_NAME
        if path.is_symlink():
            return
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            lines = path.read_text(encoding='utf-8').splitlines()
            path.write_text('\n'.join(lines[len(lines) // 2:]) + '\n', encoding='utf-8')
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags, 0o600), 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(dict(row, at=round(time.time(), 3))) + '\n')
        os.chmod(path, 0o600)
    except OSError:
        pass


def _rows(state, seconds=86400):
    try:
        lines = (Path(state) / LOG_NAME).read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    now, rows = time.time(), []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and type(row.get('at')) in (int, float) and 0 <= now - row['at'] <= seconds:
            rows.append(row)
    return rows


def calls_today(state):
    return sum(int(row.get('http_requests') or 0) for row in _rows(state) if row.get('purpose') in ('index', 'query'))


def recent(state):
    rows = _rows(state)
    summary = dict(query_calls=0, index_calls=0, http_requests=0, texts=0, degraded=0, codes=[], cost=0.0,
                   query_median_latency_ms=None, query_p95_latency_ms=None, hook_turns=0, hook_rescued=0)
    latencies = []
    for row in rows:
        purpose = row.get('purpose')
        if purpose in ('index', 'query'):
            summary[purpose + '_calls'] += 1
            summary['http_requests'] += int(row.get('http_requests') or 0)
            summary['texts'] += int(row.get('texts') or 0)
            summary['cost'] += float(row.get('cost') or 0)
            if row.get('degraded'):
                summary['degraded'] += 1
                if row.get('code'):
                    summary['codes'].append(row['code'])
            elif purpose == 'query' and type(row.get('latency_ms')) in (int, float):
                latencies.append(row['latency_ms'])
        elif row.get('event') == 'auto_context':
            summary['hook_turns'] += 1
            summary['hook_rescued'] += int(row.get('rescued') or 0)
    summary['codes'] = sorted(set(summary['codes']))
    summary['cost'] = round(summary['cost'], 8)
    if latencies:
        ordered = sorted(latencies)
        summary['query_median_latency_ms'] = statistics.median(ordered)
        summary['query_p95_latency_ms'] = ordered[max(0, math.ceil(len(ordered) * .95) - 1)]
    return summary


# ------------------------------------------------------------------ prompt gate

def query_gate(state, query):
    """None when the prompt may be embedded, else a fixed reason. Same bars as Jev's hook path."""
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
    return query.strip()[:MAX_QUERY_CHARS]


# ------------------------------------------------------------------ hook effect and status

HOOK_FIXES = {
    'jev_not_configured': 'beyin.py jev on --enable auto_context',
    'jev_config_invalid': 'fix or remove jev.json, then: beyin.py jev on --enable auto_context',
    'jev_off': 'beyin.py jev on --enable auto_context',
    'jev_kill_switch': 'remove jev.disabled / unset BEYIN_JEV_DISABLE',
    'jev_shadow': 'beyin.py jev on',
    'auto_context_disabled': 'beyin.py jev on --enable auto_context',
    'jev_thresholds_unverified': 'beyin.py jev on --provider openrouter (or typesafe)',
    'jev_key_missing': 'set the Jev provider key (see beyin.py jev status)',
    'context_mode_not_turn': 'beyin.py preferences --context-mode turn',
    'embedding_key_missing': 'set ' + KEY_VARIABLE,
}


def jev_ready(state):
    """(True, None) when the per-turn Jev path can apply loose candidates, else (False, reason).

    Reads jev.json only when it exists; the Jev client is imported only then.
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
    if mode['mode'] != 'on':
        return False, 'jev_shadow'
    if not client.thresholds(mode.get('provider'), mode.get('model'))['verified']:
        return False, 'jev_thresholds_unverified'
    try:
        present = bool(client._environment(client.load_config(state)).get(client.key_variable(mode.get('provider'))))
    except Exception:
        present = False
    if not present:
        return False, 'jev_key_missing'
    return True, None


def hook_effect(state, config, context_mode=None):
    if config['mode'] == 'off':
        return None
    ready, reason = jev_ready(state)
    if ready and context_mode not in (None, 'turn'):
        ready, reason = False, 'context_mode_not_turn'
    if ready and not key_of(config):
        ready, reason = False, 'embedding_key_missing'
    if ready:
        return dict(active=True, message='Hook turns offer up to %d notes found by meaning to Jev auto_context; '
                                         'only notes Jev scores at or above its rescue threshold are added.' % _pool())
    return dict(active=False, reason=reason, fix=HOOK_FIXES[reason],
                message='embedding is ' + config['mode'] + ' but has no effect on the per-turn hook (' + reason +
                        '): the hook behaves as without embedding and makes no embedding call. Fix: ' + HOOK_FIXES[reason])


def _pool():
    from beyin_v3_embedding_index import HOOK_POOL
    return HOOK_POOL


def status(state, context_mode=None):
    """What `embedding status` and doctor show. Whether a key exists, never the key."""
    info = inspect(state)
    result = dict(mode=info['mode'], saved_mode=info.get('saved_mode', 'off'), configured=configured(state),
                  config_valid=info['valid'], kill_switch=killed(state), key_variable=KEY_VARIABLE)
    if info['diagnostics']:
        result['diagnostics'] = info['diagnostics']
        if 'provider_unknown' in info['diagnostics']:
            result['warning'] = ('embedding.json names a provider this version does not know; embedding stays off. '
                                 'Supported: ' + ', '.join(PROVIDERS) + '.')
    if not info['valid']:
        return result
    config = info['config']
    result.update(provider=config['provider'], model=config['model'], endpoint=config['endpoint'],
                  budgets={k: config[k] for k in ('query_timeout', 'index_timeout', 'index_seconds', 'max_calls_per_sync', 'max_calls_per_day')})
    result['key_checked'] = config['mode'] != 'off'
    result['key_present'] = bool(key_of(config)) if result['key_checked'] else False
    if result['key_checked'] and not result['key_present']:
        result['warning'] = KEY_VARIABLE + ' is not set; embedding calls are skipped and results stay local.'
    try:
        from beyin_v3_embedding_index import index_stats
        result['index'] = index_stats(state, config)
    except Exception:
        result['index'] = dict(present=False, error='index_unreadable')
    result['last_24h'] = recent(state)
    result['last_24h']['budget_exhausted'] = calls_today(state) >= config['max_calls_per_day']
    if config['mode'] != 'off':
        result['notice'] = NOTICE.format(mode=config['mode'], endpoint=config['endpoint'], model=config['model'])
        try:
            result['hook_effect'] = hook_effect(state, config, context_mode)
        except Exception:
            result['hook_effect'] = dict(active=False, reason='jev_config_invalid', fix=HOOK_FIXES['jev_config_invalid'])
    return result


def fingerprint(config):
    """Index identity: provider, model and endpoint. Any change rebuilds the index."""
    return hashlib.sha256(json.dumps([config['provider'], config['model'], config['endpoint']]).encode()).hexdigest()
