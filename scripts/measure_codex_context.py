#!/usr/bin/env python3
"""Compare two local, single-turn codex exec --json captures without emitting their contents."""
import argparse
import json
from pathlib import Path
import re


TOKEN_FIELDS = ('input_tokens', 'cached_input_tokens', 'output_tokens')
# These are observable mentions in submitted commands, including unsuccessful reads.
MEMORY_PATH = re.compile(r'(?i)(?:\b(?:AGENTS|SKILL|Threads|Last-Session|Kurallar|Journal)\.md\b|850-Companion)')
READ_COMMAND = re.compile(r'(?i)(?:^|[\s\'"/;&|])(?:cat|head|tail|sed|rg|grep|Get-Content)(?:\s|$)')


def measure_run(path):
    counts = dict(command_executions=0, memory_read_commands=0, mcp_calls=0)
    turns = []
    started = threads = 0
    failed = False
    with path.open(encoding='utf-8-sig') as trace:
        for line in trace:
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError('invalid event')
            kind = event.get('type')
            threads += kind == 'thread.started'
            started += kind == 'turn.started'
            failed |= kind == 'turn.failed'
            if kind == 'turn.completed':
                turns.append(event.get('usage'))
            if kind == 'item.completed' and isinstance(event.get('item'), dict):
                item = event['item']
                if item.get('type') == 'command_execution':
                    counts['command_executions'] += 1
                    command = item.get('command')
                    if isinstance(command, str) and MEMORY_PATH.search(command) and READ_COMMAND.search(command):
                        counts['memory_read_commands'] += 1
                elif item.get('type') == 'mcp_tool_call':
                    counts['mcp_calls'] += 1

    usage = turns[0] if len(turns) == 1 and isinstance(turns[0], dict) else {}
    counters = {}
    for key in TOKEN_FIELDS:
        value = usage.get(key)
        counters[key] = value if type(value) is int and value >= 0 else None
    valid = (not failed and threads <= 1 and started <= 1 and len(turns) == 1
             and counters['input_tokens'] is not None and counters['output_tokens'] is not None)
    return dict(comparable=valid, usage=counters if valid else dict.fromkeys(TOKEN_FIELDS), **counts)


def hook_bytes(path):
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding='utf-8-sig'))
    if payload == {}:
        return 0
    if not isinstance(payload, dict) or not isinstance(payload.get('hookSpecificOutput'), dict):
        raise ValueError('unexpected hook output')
    context = payload['hookSpecificOutput'].get('additionalContext')
    if not isinstance(context, str):
        raise ValueError('missing hook context')
    return len(context.encode('utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('baseline', 'enabled'):
        parser.add_argument(name, type=Path, help='single native Codex JSONL turn')
        parser.add_argument('--' + name + '-hook', type=Path, help='optional captured SessionStart hook JSON')
    parser.add_argument('--vault', type=Path, help='optional vault for static AGENTS.md and memory SKILL.md sizes')
    args = parser.parse_args()
    for name in ('baseline', 'enabled', 'baseline_hook', 'enabled_hook', 'vault'):
        value = getattr(args, name)
        if value is not None:
            setattr(args, name, value.expanduser())
    report = {}
    for name in ('baseline', 'enabled'):
        try:
            run = measure_run(getattr(args, name))
            run['session_start_context_bytes'] = hook_bytes(getattr(args, name + '_hook'))
        except (OSError, ValueError, RecursionError):
            parser.exit(2, f'{name}: unreadable or malformed capture\n')
        report[name] = run
    before, after = report['baseline']['usage'], report['enabled']['usage']
    report['enabled_minus_baseline'] = {
        key: after[key] - before[key] if None not in (after[key], before[key]) else None
        for key in TOKEN_FIELDS}
    if args.vault is not None:
        sizes = {}
        for relative in ('AGENTS.md', '.agents/skills/beyin/SKILL.md'):
            path = args.vault / relative
            try:
                sizes[relative] = path.stat().st_size if path.is_file() else None
            except OSError:
                parser.exit(2, 'vault: cannot measure instruction file size\n')
        report['static_file_bytes'] = sizes
    print(json.dumps(report, indent=2))
    return 0 if report['baseline']['comparable'] and report['enabled']['comparable'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
