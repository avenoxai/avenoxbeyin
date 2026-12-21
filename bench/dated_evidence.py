"""Measure dated evidence in disposable Turkish notes. Run from a source checkout."""
from datetime import date
import json
import re
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import isolated_env, run_python

QUESTION = 'Limon fırını için ne teslim edildi, açılış tarihi ve rota seçimi belli mi?'
DELIVERY = 'Yeni ekmek kutusu teslim edildi.'
OPEN = 'Dağıtım güzergâhı henüz açık.'
TARGET = 'Deneme açılışı için 11 Mayıs hedeflendi.'
CLOSED = 'İskele güzergâhı seçildi.'
OLD = 'Ekmek kutusu henüz hazırlanmadı.'
LABELS = {'box': DELIVERY, 'open': OPEN, 'date': TARGET, 'closed': CLOSED, 'old': OLD}


def note(case):
    remark = ' Ayrıca açılış tarihi konuşuldu.' if case == 'mention' else ''
    sections = [
        ('2032-04-08', 'teslim planı', DELIVERY + remark),
        ('2032-04-09', 'rota seçimi', OPEN),
        ('2032-04-05', 'teslim planı', OLD),
    ]
    if case != 'early':
        sections.append(('2032-04-10', 'açılış tarihi', TARGET))
    if case in ('revised', 'reversed'):
        sections.insert(0, ('2032-04-12', 'rota seçimi', CLOSED))
    if case == 'reversed':
        sections.reverse()
    filler = ' Taş değirmen ununa her sabah ölçülü su ekleniyor.' * (1 if case == 'short' else 42)
    return '# Limon fırını\n' + ''.join(
        f'## {day} · Limon fırını {title}\n{body}{filler}\n' for day, title, body in sections
    )


def labels(text):
    return [name for name, sentence in LABELS.items() if sentence in text]


# This benchmark knows the three topics requested, not their answers. It
# simulates checking a single named note that the reader can already open.
TOPICS = ('teslim planı', 'rota seçimi', 'açılış tarihi')
HEADING = re.compile(r'## (\d{4}-\d{2}-\d{2}) · Limon fırını (.+)')


def check_sections(source, topics):
    """Fixture grammar only. Never select by file position or break same-day ties."""
    by_topic = {}
    lines = source.splitlines()
    for i, line in enumerate(lines[:-1]):
        match = HEADING.fullmatch(line)
        if not match or match[2] not in topics:
            continue
        day = date.fromisoformat(match[1])
        body = lines[i + 1].partition('.')[0].strip()
        by_topic.setdefault(match[2], {}).setdefault(day, set()).add(body)
    result = []
    for topic, versions in by_topic.items():
        latest = max(versions)
        sentences = versions[latest]
        if len(sentences) == 1 and '' not in sentences:
            result.append(f'{latest} · {topic}: {next(iter(sentences))}.')
    return '\n'.join(result)


def retrieve(case):
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        vault = base / 'vault'
        vault.mkdir()
        env = isolated_env(base / 'home')
        source = note(case)
        (vault / 'atlas.md').write_bytes(source.encode())

        def run(*args, payload=None):
            result = run_python(ROOT / 'scripts/beyin_v3.py',
                                ['--vault', vault, '--state', base / 'state', '--json', *args],
                                base, env, payload)
            result.check_returncode()
            return json.loads(result.stdout)

        if run('sync')['status'] != 'succeeded':
            raise RuntimeError('fixture sync failed')

        def evidence(rows):
            return '\n'.join(row['text'] for row in rows if row['source'] == 'atlas.md')

        def lookup(q):
            direct = run('context', q, '--no-sync', '--limit', '5', '--budget-chars', '5000')
            job = run('hook', 'run', 'prompt-context', '--harness', 'codex', '--budget-ms', '3800',
                      payload={'prompt': q, 'session_id': 'probe'})
            if job['timed_out']:
                raise RuntimeError('prompt-context timed out')
            header, _, block = job['context'].partition('\n')
            if header and not header.startswith('V3 source-backed context'):
                raise ValueError('Unknown prompt-context format')
            rows = json.loads(block)['records'] if block else []
            return {'cli': evidence(direct['records']), 'job': evidence(rows)}

        combined = lookup(QUESTION)
        needs_date = any('açılış tarihi' not in body for body in combined.values())
        focused = lookup('Limon fırını açılış tarihi') if needs_date else {}
        one_word = lookup('açılış')
        for mode, text in combined.items():
            # Scores are separate. Neither the search nor the source check
            # is allowed to inspect the gold sentences.
            extra = focused[mode] if 'açılış tarihi' not in text else ''
            merged = text + '\n' + extra
            verified = check_sections(source, TOPICS) if merged.strip() else ''
            yield mode, text, one_word[mode], merged, verified


if __name__ == '__main__':
    print('case mode | combined | single word | plus focused date | source check')
    for case in ('early', 'late', 'short', 'revised', 'reversed', 'mention'):
        for mode, *texts in retrieve(case):
            print(case + ' ' + mode, *map(labels, texts), sep=' | ')
