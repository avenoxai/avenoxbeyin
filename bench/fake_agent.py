"""Stands in for a client in the offline test of agent_tasks.py. It copies the quoted text of the note whose
title is in the request, so it can do a few wording tasks. Its scores say nothing about the brain."""
import json
from pathlib import Path
import re
import sys


def evidence(extra):
    if extra.startswith('Önce kasa/notes/'):
        return [path.read_text(encoding='utf-8') for path in Path('kasa/notes').glob('*.md')]
    lines = [json.loads(line) for line in extra.splitlines() if line.startswith('{"records":')]
    return [record['text'] for line in lines for record in line['records']]


def run(prompt):
    request, _, extra = prompt.partition('\n\n')
    file, key = re.findall(r'`([^`]+)`', request)
    for note in evidence(extra):
        quoted = re.findall(r'"([^"]+)"', note)
        if quoted and note.splitlines()[0].removeprefix('# ') in request:
            path = Path(file)
            data = dict(json.loads(path.read_bytes()), **{key: quoted[-1]})
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    run(sys.stdin.buffer.read().decode('utf-8'))
