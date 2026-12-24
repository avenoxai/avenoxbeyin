"""How long the Claude Code hooks took in this vault, for doctor (#1534). Read only.

The source is Claude Code's own transcripts: they already exist, include interpreter start-up and
killed hooks, and cost the hook nothing. Shapes seen in 2.1.107 to 2.1.358: `hook_success` and
`hook_cancelled` carry `durationMs`. A prompt hook that delivered context leaves only
`hook_additional_context`, so the gap since the prompt is used, an upper bound. A prompt hook that
delivered nothing leaves no record. The format is undocumented: what is not recognised is skipped.
Only numbers leave this module, never transcript text, ids or paths.
"""
import base64
from datetime import datetime
import json
import re
import statistics
import time

from beyin_v3_chat_backfill import _key, _transcripts, _vault_keys, claude_projects_root, project_dirs
from beyin_v3_hook import HOOK_BUDGET

DAYS = 7
MAX_FILES = 200           # newest first
MAX_BYTES = 32 << 20      # for one report, over all files
HEAD_BYTES = 256 << 10    # a session's opening is at the start of its file
TAIL_BYTES = 2 << 20      # its latest prompts are at the end; the middle of a larger file is skipped
MAX_GAP_MS = 60_000       # longer than any installed hook limit: the computer slept, not the hook
EVENTS = {'UserPromptSubmit': 'prompt', 'SessionStart': 'session_start'}
# Each hook's context is recorded when that hook ends, without naming it: only Beyin's own text counts.
OUR_TEXT = re.compile(r'Receipt session=[0-9a-f]{24}|beyin\.py|\bBeyin\b|\bV3 (?:source|automatic)\b')
ENCODED = re.compile(r'-EncodedCommand\s+([A-Za-z0-9+/=]+)', re.I)


def _chunks(path, size, budget):
    """The whole file, or its two ends without the lines cut in the middle; never more than `budget` bytes."""
    with path.open('rb') as handle:
        if size <= min(HEAD_BYTES + TAIL_BYTES, budget):
            yield handle.read(size)
            return
        head = min(HEAD_BYTES, budget // 2)
        yield handle.read(head).rpartition(b'\n')[0]
        tail = min(TAIL_BYTES, budget - head)
        handle.seek(size - tail)
        yield handle.read(tail).partition(b'\n')[2]


def _our_command(command):
    encoded = ENCODED.search(command)  # the installed Windows form
    if encoded:
        command = base64.b64decode(encoded.group(1)).decode('utf-16le')
    return 'beyin_v3_hook.py' in command


def _samples(chunk, vault_keys, since, now, seen):
    """Yield (name, milliseconds, upper_bound) for each measurable hook run in one stretch of a transcript."""
    asked = None  # when the prompt still waiting for its context was recorded
    for line in chunk.split(b'\n'):
        if b'"type":"assistant"' in line:
            asked = None
            continue
        hook = b'"hook_' in line and (b'"UserPromptSubmit"' in line or b'"SessionStart"' in line)
        if not hook and (b'"type":"user"' not in line or b'"tool_use_id"' in line):
            continue
        try:
            record = json.loads(line)
            at = datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00')).timestamp()
            where = _key(record['cwd'])
            if (record.get('isSidechain') or record.get('isMeta') or not since <= at <= now + 60
                    or not any(where == key or where.startswith(key + '/') for key in vault_keys)):
                continue
            if record['type'] == 'user':
                asked = at
                continue
            found = record['attachment']
            name, kind, took = EVENTS[found['hookEvent']], found['type'], found.get('durationMs')
            bound = kind == 'hook_additional_context'
            if bound:
                if name != 'prompt' or asked is None or not OUR_TEXT.search('\n'.join(found['content'])):
                    continue
                took = (at - asked) * 1000
            elif not _our_command(found['command']) or kind == 'hook_cancelled' and found.get('timedOut') is not True:
                continue  # another tool's hook, or one the user interrupted
            if name == 'prompt':
                asked = None
            if type(took) in (int, float) and 0 <= took <= MAX_GAP_MS and record['uuid'] not in seen:
                seen.add(record['uuid'])  # a forked session repeats earlier records
                yield name, took, bound
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            continue


def _figures(samples):
    times = sorted(took for took, _ in samples)
    return {'count': len(times), 'median_ms': round(statistics.median(times)),
            'p95_ms': round(times[-(-len(times) * 95 // 100) - 1]), 'max_ms': round(times[-1]),
            'upper_bound': any(bound for _, bound in samples)}


def summary(vault, now=None):
    now = time.time() if now is None else now
    since, keys = now - DAYS * 86400, _vault_keys(vault)
    recent = [row for row in reversed(_transcripts(project_dirs(vault, claude_projects_root()))) if row[0] >= since]
    found, seen, budget, partial = {}, set(), MAX_BYTES, len(recent) > MAX_FILES
    for _, _, path, size in recent[:MAX_FILES]:
        partial = partial or size > min(HEAD_BYTES + TAIL_BYTES, budget)
        if budget <= 0:
            break
        try:
            for chunk in _chunks(path, size, budget):
                for name, took, bound in _samples(chunk, keys, since, now, seen):
                    found.setdefault(name, []).append((took, bound))
        except OSError:
            continue
        budget -= min(size, HEAD_BYTES + TAIL_BYTES)
    if not found:
        return {'status': 'no_data', 'days': DAYS}
    result = {name: _figures(samples) for name, samples in found.items()}
    slow = any(figures['p95_ms'] >= HOOK_BUDGET * 1000 for figures in result.values())
    return {'status': 'ok', 'days': DAYS, 'partial': partial, 'slow': slow, **result}
