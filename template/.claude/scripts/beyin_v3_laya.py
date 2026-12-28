"""Loopback adapter for laya-serve. Each question needs a separate state because
the server silently cuts long rows. Validate every size before sending any row.
Laya (Apache-2.0) runs separately. See https://github.com/NandhaKishorM/laya.
"""
from functools import cache
import hashlib
import http.client
import json
import math
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CONTRACT = 'laya-adapter-v1'
# Never request typed-decisions. The server could download it on first use.
CHECKPOINTS = ('multilingual', 'english')
KNOWN_CHECKPOINTS = CHECKPOINTS + ('typed-decisions',)
# Avoid port 8000, where another development server might receive notes.
DEFAULTS = dict(base_url='http://127.0.0.1:8765', model='multilingual', timeout=8.0)
# Literal addresses only: localhost is refused so a hosts file cannot point it elsewhere.
LOOPBACK = ('127.0.0.1', '::1')
MAX_TOKENS = dict(multilingual=1024, english=512)
# Tokenizer estimates for laya 0.3.20. Recheck after changing QUESTIONS.
# Dense text can exceed the estimate, so _answer rejects rows at MAX_TOKENS.
STATE_UNITS = dict(multilingual=1700, english=760)
# Leave room for the claim, quotes and JSON escaping.
CONTEXT_CHARS = dict(multilingual=1200, english=400)
MIN_PROMPT_UNITS = 60
MAX_REQUESTS = 48
RESPONSE_LIMIT = 1000000

# Keep the instructions short and in English. The smaller checkpoint fits 192 instruction tokens.
QUESTIONS = {
    'topical': ('noul', 'The request names a concrete subject that stored notes could help with. '
                        'It is not a greeting, thanks or a short confirmation.'),
    'note': ('noul', 'Opening the note would really help answer the request. Sharing a word is not enough.'),
    'retrieval': ('score', 'How directly does the candidate support the query?'),
    'retrieval_part': ('score', 'How directly does the candidate support the query part?'),
    'evidence_review': ('score', 'Do the quotes in the candidate support the whole claim in the query, as the check asks?'),
    'memory_review': ('score', 'How does the candidate record relate to the anchor record in the query, as the check asks?'),
    'relation': ('choice', 'How does the evidence relate to the claim? Use only the evidence.'),
    'support': ('choice', 'How does the evidence relate to the proposal claim?'),
    'commitment': ('choice', 'What commitment to the proposal claim does the speaker express in the evidence?'),
    'kind': ('choice', 'What kind of information is the proposal claim, in its evidence context?'),
    'prior': ('choice', 'How does the proposal claim, as qualified by the evidence, relate to the prior record?'),
}
# Cache fingerprint part: new wording or caps never reuse answers cached under the old ones.
REVISION = hashlib.sha256(json.dumps([CONTRACT, QUESTIONS, STATE_UNITS, MIN_PROMPT_UNITS],
                                     sort_keys=True).encode()).hexdigest()[:16]


class AnswersInvalid(ValueError):
    """Only a fixed diagnostic code, never response content."""
    def __init__(self, issue):
        super().__init__('answers_invalid')
        self.issue = issue


def validate(block):
    if not isinstance(block, dict) or set(block) - set(DEFAULTS):
        raise ValueError('config_invalid')
    config = dict(DEFAULTS, **block)
    try:
        endpoint(config['base_url'])
    except ValueError:
        raise ValueError('config_invalid') from None
    timeout = config['timeout']
    if (config['model'] not in CHECKPOINTS or type(timeout) not in (int, float)
            or not math.isfinite(timeout) or not 0 < timeout <= 10):
        raise ValueError('config_invalid')
    return config


def _root(base_url):
    if not isinstance(base_url, str):
        raise ValueError('endpoint_invalid')
    parsed = urllib.parse.urlsplit(base_url)
    if (parsed.scheme not in ('http', 'https') or parsed.hostname not in LOOPBACK or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or parsed.path.rstrip('/') not in ('', '/v1')):
        raise ValueError('endpoint_invalid')
    try:
        parsed.port
    except ValueError:
        raise ValueError('endpoint_invalid') from None
    return parsed.scheme + '://' + parsed.netloc


def endpoint(base_url):
    """The inference URL on a literal loopback address; TYPESAFE_BASE_URL never applies."""
    return _root(base_url) + '/v1/systemone'


def size_units(text):
    """Charge extra for digits and characters above U+024F, including CJK and emoji."""
    return len(text) + sum(1 for c in text if c.isdigit()) + sum(len(c.encode('utf-8')) for c in text if ord(c) > 0x24F)


def _units(value):
    return size_units(json.dumps(value, ensure_ascii=False))


def plan(purpose, body, model):
    """One (request, original id) pair per question. Only the prompt may be shortened."""
    if model not in CHECKPOINTS:
        raise ValueError('config_invalid')
    state, questions, cap = body['state'], body['questions'], STATE_UNITS[model]
    requests = []

    def ask(sub_state, template, outer, criteria=None):
        kind, text = QUESTIONS[template]
        question = dict(type=kind, instructions=text)
        if criteria is not None:
            question['criteria'] = criteria
        requests.append((dict(model=model, state=sub_state, questions=dict(q=question)), outer))

    if purpose == 'auto_context':
        prompt = state['request']

        @cache
        def size(end):
            return _units(prompt[:end]) - 2  # JSON quotes are already in the empty request

        def share(room):
            low, high = 0, len(prompt)
            while low < high:
                middle = (low + high + 1) // 2
                if size(middle) <= room:
                    low = middle
                else:
                    high = middle - 1
            return prompt[:low]

        ask(dict(request=share(cap - _units(dict(request='')))), 'topical', 'topical')
        for key, note in state['notes'].items():
            room = cap - _units(dict(request='', note=note))
            if room < MIN_PROMPT_UNITS:
                raise ValueError('laya_state_too_large')
            ask(dict(request=share(room), note=note), 'note', key)
    elif purpose == 'answer_check':
        for key, item in state['items'].items():
            ask(dict(claim=item['claim'], evidence=item['evidence']), 'relation', key, questions[key]['criteria'])
    elif purpose == 'memory_assessment':
        base = dict(proposal=state['proposal'], evidence=state['evidence'])
        for name in ('support', 'commitment', 'kind'):
            ask(base, name, name, questions[name]['criteria'])
        for ident, prior in state['prior'].items():
            ask(dict(base, prior=prior), 'prior', 'relation_' + ident, questions['relation_' + ident]['criteria'])
    else:
        # retrieval, memory_review, evidence_review: one request per (facet, candidate).
        query, facets = state['query'], state['facets']
        whole = facets == [query]
        for i, card in enumerate(state['candidates']):
            candidate = {k: card[k] for k in ('title', 'statement', 'scope', 'domains') if k in card}
            for j, facet in enumerate(facets):
                outer = 'f%d_c%d' % (j, i)
                if purpose != 'retrieval':
                    ask(dict(query=query, check=facet, candidate=candidate), purpose, outer, questions[outer]['criteria'])
                elif whole:
                    ask(dict(query=query, candidate=candidate), 'retrieval', outer, questions[outer]['criteria'])
                else:
                    ask(dict(query=query, part=facet, candidate=candidate), 'retrieval_part', outer, questions[outer]['criteria'])
    if sorted(outer for _, outer in requests) != sorted(questions):
        raise ValueError('payload_invalid')
    if len(requests) > MAX_REQUESTS:
        raise ValueError('budget_exceeded')
    if any(_units(sub['state']) > cap for sub, _ in requests):
        raise ValueError('laya_state_too_large')
    return requests


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('redirect_rejected')


def _opener():
    # No proxy of any kind, even when HTTP_PROXY, ALL_PROXY or system settings name one.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def post(url, body, key, timeout):
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    request = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                                     headers=headers, method='POST')
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(RESPONSE_LIMIT + 1)
    except urllib.error.HTTPError as exc:
        exc.close()  # the caller maps only the status code; the body is never read
        raise
    if len(raw) > RESPONSE_LIMIT:
        raise ValueError('response_too_large')
    return json.loads(raw)


def _answer(raw, model):
    if not isinstance(raw, dict):
        raise AnswersInvalid('answers_not_object')
    routing = raw.get('routing')
    if not isinstance(routing, dict) or routing.get('model') != model:
        raise ValueError('laya_checkpoint_mismatch')
    usage = raw.get('usage')
    used = usage.get('input_tokens') if isinstance(usage, dict) else None
    if type(used) is not int or not 0 <= used < MAX_TOKENS[model]:
        raise ValueError('laya_state_truncated')
    answers = raw.get('answers')
    if not isinstance(answers, dict):
        raise AnswersInvalid('answers_not_object')
    if set(answers) != {'q'}:
        raise AnswersInvalid('answer_keys_mismatch')
    answer = answers['q']
    if isinstance(answer, dict) and answer.get('type') == 'choice':
        answer = dict(answer)
        values = answer.get('probabilities')
        # Laya reports entropy in confidence. Its calibrated choice confidence is max(p).
        if (isinstance(values, dict) and values and
                all(type(v) in (int, float) and math.isfinite(v) for v in values.values())):
            answer['confidence'] = max(values.values())
    return answer, used


def call(url, body, key, timeout, *, requests, model, sent, guard=None, send=None):
    """A single deadline covers all rows. Discard the batch on any failure."""
    deadline = time.monotonic() + timeout
    send = send or post
    answers, input_tokens = {}, 0
    for sub, outer in requests:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('deadline_exceeded')
        if guard is not None and not guard():
            raise ValueError('configuration_changed')
        remaining = deadline - time.monotonic()  # the guard reads files, that takes time too
        if remaining <= 0:
            raise ValueError('deadline_exceeded')
        sent.append(outer)
        answers[outer], used = _answer(send(url, sub, key, remaining), model)
        input_tokens += used
    return dict(model='laya:' + model, answers=answers, usage=dict(input_tokens=input_tokens, output_tokens=0))


def _read_health(url, timeout):
    request = urllib.request.Request(url, method='GET')
    with _opener().open(request, timeout=timeout) as response:
        return response.read(4097)


def _within(timeout, function, *args):
    """`function(*args)` in a daemon thread; TimeoutError once `timeout` seconds have passed.

    A socket timeout bounds each recv only, so a peer that sends a byte now and then would
    hold the caller as long as it likes. A timed-out worker may finish its single request in
    the background; nothing waits for it and nothing retries it.
    """
    output = queue.Queue(maxsize=1)

    def run():
        try:
            output.put((True, function(*args)))
        except Exception as exc:
            output.put((False, exc))
    threading.Thread(target=run, daemon=True).start()
    try:
        success, value = output.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError('deadline_exceeded') from None
    if not success:
        raise value
    return value


def health(base_url, timeout=1.0):
    """GET /health with a total deadline and a bounded response."""
    started = time.monotonic()
    result = dict(reachable=False)
    try:
        raw = _within(timeout, _read_health, _root(base_url) + '/health', timeout)
        result['reachable'] = True
        data = json.loads(raw) if len(raw) <= 4096 else None
        if not isinstance(data, dict):
            raise ValueError('response_invalid')
    except urllib.error.HTTPError as exc:
        exc.close()
        result.update(reachable=True, code='http_error',
                      http_status=exc.code if type(exc.code) is int and 100 <= exc.code <= 599 else None)
        return result
    except (urllib.error.URLError, OSError, ValueError, RecursionError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(exc, ValueError) and str(exc) == 'endpoint_invalid':
            result['code'] = 'endpoint_invalid'
        elif isinstance(reason, ConnectionRefusedError):
            result['code'] = 'provider_unreachable'
        elif isinstance(reason, TimeoutError):
            result['code'] = 'deadline_exceeded'
        else:
            result['code'] = 'response_invalid' if result['reachable'] else 'request_failed'
        return result
    except http.client.HTTPException:
        # Malformed HTTP still proves that the peer answered.
        result.update(reachable=True, code='response_invalid')
        return result
    status, device, loaded = data.get('status'), data.get('device'), data.get('loaded')
    result.update(status=status if isinstance(status, str) and re.fullmatch(r'[a-z_]{1,16}', status) else None,
                  device=device if isinstance(device, str) and re.fullmatch(r'[a-z0-9:_-]{1,32}', device) else None,
                  loaded=sorted({name for name in loaded if name in KNOWN_CHECKPOINTS}) if isinstance(loaded, list) else [],
                  latency_ms=round((time.monotonic() - started) * 1000, 3))
    return result
