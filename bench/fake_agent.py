"""Offline transport test. Knows the note grammar but has no task list, arm flag or answer key."""
import json
from pathlib import Path
import re
import sys


def evidence(extra):
    if extra.startswith('Önce kasa/notes/'):
        for path in Path('kasa/notes').glob('*.md'):
            yield path.read_text(encoding='utf-8')
    else:
        for line in extra.splitlines():
            if line.startswith('{"records":'):
                for record in json.loads(line)['records']:
                    yield record['text']


def choose(request, notes):
    """Prefer a literal title, otherwise count shared word beginnings. Abstain on ties."""
    def words(text):
        return {w[:4] for w in re.findall(r'\w{4,}', text.lower())}

    query = words(request)
    best = (False, 0)
    chosen = None
    for note in notes:
        title = note.splitlines()[0].removeprefix('# ')
        score = (title in request, len(query & words(note)))
        if score > best:
            best, chosen = score, note
        elif score == best:
            chosen = None
    return chosen


def convert(value):
    if re.fullmatch(r'\d+ (dakika|saat|gün|milisaniye)', value):
        number, unit = value.split()
        scale = {'dakika': 60, 'saat': 3600, 'gün': 86400, 'milisaniye': .001}
        return int(int(number) * scale[unit])
    if ' > ' in value:
        return value.split(' > ')
    if value.endswith(' TL'):
        first, total = map(int, re.findall(r'\d+', value))
        return dict(ilk_kurus=100 * first, ek_kurus=100 * (total - first))
    return value


def run(prompt):
    task, _, extra = prompt.partition('\n\n')
    file, key = re.findall(r'`([^`]+)`', task)
    note = choose(task.partition(' Yalnız ')[0], evidence(extra))
    match = re.search(r'`([^`]+)`', note or '')
    if match:
        path = Path(file)
        data = json.loads(path.read_bytes())
        data[key] = convert(match[1])
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    run(sys.stdin.buffer.read().decode('utf-8'))
