#!/usr/bin/env python3
"""Tables of SCORING.md from the raw results. `report.py delivery|models|compare A B [--half dev|held]`."""
import argparse
import json
from math import sqrt
from pathlib import Path
import random
from statistics import median

HERE = Path(__file__).resolve().parent
RAW = HERE / 'results'
TARGETS = ('fact', 'suffix', 'tr_en', 'en_tr', 'replaced')
QUIET = ('noneed', 'unanswerable')


def broken():
    path = RAW / 'broken.json'
    return set(json.loads(path.read_text('utf-8'))) if path.exists() else set()


def load(path):
    return [json.loads(line) for line in Path(path).read_text('utf-8').splitlines()]


def wilson(hits, n, z=1.96):
    if not n:
        return '-'
    p, d = hits / n, 1 + z * z / n
    mid, half = (p + z * z / 2 / n) / d, z * sqrt(p * (1 - p) / n + z * z / 4 / n / n) / d
    return f'{hits}/{n} = {100 * p:.0f}% [{100 * max(0, mid - half):.0f}, {100 * min(1, mid + half):.0f}]'


def boot(values, draws=10000):
    """Mean of one value per question with a percentile bootstrap over the questions."""
    values, rng = list(values), random.Random(1)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(draws))
    return sum(values) / len(values), means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def percentile(values, share):
    return sorted(values)[min(len(values) - 1, int(share * len(values)))]


def delivery(names, halves, vaults='sml'):
    out = {}
    for name in names:
        rows = [r for half in halves for r in load(RAW / 'delivery' / f'{name}-{half}.jsonl') if r['id'] not in broken() and r['vault'] in vaults]
        asked = [r for r in rows if r['kind'] != 'opening']
        of = lambda *kinds: [r for r in asked if r['kind'] in kinds]  # noqa: E731
        replaced, targets = of('replaced'), of(*TARGETS)
        out[name] = {
            **{f'found: {kind}': wilson(sum(r['found'] for r in of(kind)), len(of(kind))) for kind in TARGETS},
            **{f'found: tr_en, {label}': wilson(sum(r['found'] for r in of('tr_en') if r['names_shared'] == flag), sum(r['names_shared'] == flag for r in of('tr_en')))
               for flag, label in ((True, 'shared name'), (False, 'no shared name'))},
            'found: all five': wilson(sum(r['found'] for r in targets), len(targets)),
            'answerable: all five': wilson(sum(r['answerable'] for r in targets), len(targets)),
            'where: answer on the prompt': wilson(sum(r['answerable'] for r in of('where')), len(of('where'))),
            'replaced: old note without the new': wilson(sum(bool(r['stale']) and not r['found'] for r in replaced), len(replaced)),
            'replaced: old listed before new': wilson(sum(r['stale_first'] for r in replaced), len(replaced)),
            'silent: noneed': wilson(sum(not r['delivered'] for r in of('noneed')), len(of('noneed'))),
            'silent: unanswerable': wilson(sum(not r['delivered'] for r in of('unanswerable')), len(of('unanswerable'))),
            'wrong notes per target question': '{:.2f} [{:.2f}, {:.2f}]'.format(*boot([len(r['wrong']) for r in targets])),
            'wrong notes per quiet question': '{:.2f} [{:.2f}, {:.2f}]'.format(*boot([len(r['wrong']) for r in of(*QUIET)])),
            'private text delivered': sum(bool(r['leak']) for r in rows),
            'hook seconds, median / p95': f"{median(r['seconds'] for r in asked):.2f} / {percentile([r['seconds'] for r in asked], .95):.2f}",
            'characters added, median / p95 (no where)': f"{median(r['chars'] for r in asked if r['kind'] != 'where'):.0f} / {percentile([r['chars'] for r in asked if r['kind'] != 'where'], .95):.0f}",
            'characters at the opening': f"{median(r['chars'] for r in rows if r['kind'] == 'opening'):.0f}",
        }
    print('| measure | ' + ' | '.join(names) + ' |\n|---|' + '---|' * len(names))
    for key in out[names[0]]:
        print(f'| {key} | ' + ' | '.join(str(out[name][key]) for name in names) + ' |')


def compare(a, b, halves):
    pairs = [(x, y) for half in halves for x, y in zip(load(RAW / 'delivery' / f'{a}-{half}.jsonl'), load(RAW / 'delivery' / f'{b}-{half}.jsonl'))
             if x['kind'] != 'opening' and x['id'] not in broken()]
    assert all(x['id'] == y['id'] for x, y in pairs)
    print(f'{b} minus {a}, paired')
    for label, kinds, value in [(f'found {k}', (k,), lambda r: r['found']) for k in TARGETS] + [
            ('found all five', TARGETS, lambda r: r['found']), ('answerable all five', TARGETS, lambda r: r['answerable']), ('where', ('where',), lambda r: r['answerable']),
            ('silent noneed', ('noneed',), lambda r: not r['delivered']), ('silent quiet', QUIET, lambda r: not r['delivered']),
            ('notes on quiet', QUIET, lambda r: len(r['delivered'])), ('wrong notes, targets', TARGETS, lambda r: len(r['wrong'])),
            ('wrong notes, all', TARGETS + QUIET, lambda r: len(r['wrong'])), ('seconds', TARGETS + QUIET, lambda r: r['seconds'])]:
        part = [value(y) - value(x) for x, y in pairs if x['kind'] in kinds]
        print(f'  {label:22} {sum(d > 0 for d in part):3} up {sum(d < 0 for d in part):3} down of {len(part):3}: ' + '{:+.3f} [{:+.3f}, {:+.3f}]'.format(*boot(part)))


def models(path, arms, reference='none'):
    rows, table = [r for r in load(path) if r['id'] not in broken()], json.loads(Path(path).with_suffix('.arms.json').read_text('utf-8'))
    good = {}
    for r in rows:
        if r['valid']:
            good.setdefault((r['id'], r['treatment']), []).append(r)
    kind_of = {r['id']: r['kind'] for r in rows}
    print(f'{Path(path).stem}: {len(rows)} runs, {sum(not r["valid"] for r in rows)} not counted, {sum(r["cost"] for r in rows):.0f} USD list price')

    def mean(name, arm, value):
        runs = good[name, table[name][arm]]
        return sum(value(r) for r in runs) / len(runs)

    measures = [('correct', lambda r: r['grade'] == 'correct'), ('wrong value stated', lambda r: r['grade'] == 'forbidden'), ('opened the right file', lambda r: r['opened_target']),
                ('tool calls', lambda r: len(r['tools'])), ('seconds', lambda r: r['seconds']), ('input tokens', lambda r: r['tokens_in'])]
    groups = [('all but private', [k for k in set(kind_of.values()) if k != 'private'])] + [(k, [k]) for k in (*TARGETS, 'where', 'unanswerable', 'private')]
    print('| kind | measure | ' + ' | '.join(arms) + ' |\n|---|---|' + '---|' * len(arms))
    for label, kinds in groups:
        names = [n for n in table if kind_of.get(n) in kinds and all((n, table[n][arm]) in good for arm in arms)]
        for title, value in measures if label == 'all but private' else measures[:3]:
            if title.startswith('opened') and kinds in (['where'], ['unanswerable']):
                continue
            use = [n for n in names if kind_of[n] not in ('where', 'unanswerable')] if title.startswith('opened') else names
            scale, digits = (100, 0) if title in ('correct', 'wrong value stated', 'opened the right file') else (1, 1 if title != 'input tokens' else 0)
            cells = ['{:.{d}f} [{:.{d}f}, {:.{d}f}]'.format(*(scale * v for v in boot([mean(n, arm, value) for n in use])), d=digits) for arm in arms]
            print(f'| {label} ({len(use)}) | {title} | ' + ' | '.join(cells) + ' |')
    names = [n for n in table if kind_of.get(n) not in (None, 'private') and all((n, table[n][arm]) in good for arm in arms)]
    for a, b in [(reference, arm) for arm in arms if arm != reference] + [(x, y) for x, y in zip(arms[1:], arms[2:])]:
        for title, value in measures[:1] + measures[3:]:
            print(f'  {b} minus {a}, {title}: ' + '{:+.3f} [{:+.3f}, {:+.3f}]'.format(*boot([mean(n, b, value) - mean(n, a, value) for n in names])),
                  f'({sum(table[n][a] != table[n][b] for n in names)} questions with another text)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('what', choices=('delivery', 'models', 'compare'))
    parser.add_argument('names', nargs='+')
    parser.add_argument('--half', choices=('dev', 'held'))
    parser.add_argument('--vaults', default='sml')
    parser.add_argument('--arms', default='none,v3.31.0,main,train')
    args = parser.parse_args()
    chosen = [args.half] if args.half else ['dev', 'held']
    if args.what == 'delivery':
        delivery(args.names, chosen, args.vaults)
    elif args.what == 'compare':
        compare(*args.names, chosen)
    else:
        for file in args.names:
            models(file, args.arms.split(','))
