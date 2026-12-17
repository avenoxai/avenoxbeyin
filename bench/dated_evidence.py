"""Measure dated evidence in disposable Turkish notes. Run from a source checkout."""
import json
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
    sections = [
        ('2032-04-08', 'teslim planı', DELIVERY),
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


def retrieve(case):
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        vault = base / 'vault'
        vault.mkdir()
        env = isolated_env(base / 'home')
        (vault / 'atlas.md').write_bytes(note(case).encode())

        def run(*args, payload=None):
            result = run_python(ROOT / 'scripts/beyin_v3.py',
                                ['--vault', vault, '--state', base / 'state', '--json', *args],
                                base, env, payload)
            result.check_returncode()
            return json.loads(result.stdout)

        if run('sync')['status'] != 'succeeded':
            raise RuntimeError('fixture sync failed')

        def lookup(q):
            direct = run('context', q, '--no-sync', '--limit', '5', '--budget-chars', '5000')
            job = run('hook', 'run', 'prompt-context', '--harness', 'codex', '--budget-ms', '3800',
                      payload={'prompt': q, 'session_id': 'probe'})
            if job['timed_out']:
                raise RuntimeError('prompt-context timed out')
            return {'cli': '\n'.join(row['text'] for row in direct['records']), 'job': job['context']}

        return {q: lookup(q) for q in (QUESTION, 'Limon fırını açılış tarihi', 'açılış')}


if __name__ == '__main__':
    for case in ('early', 'late', 'short', 'revised', 'reversed'):
        for q, result in retrieve(case).items():
            print(case, q, {mode: labels(text) for mode, text in result.items()})
