#!/usr/bin/env python3
"""Where in the pipeline is the right note lost, and what lets a needless one in? Reads the vaults run_delivery.py left.

    python3 bench/usefulness/trace_loss.py --repo CHECKOUT --name train --half dev --work W --delivery results/delivery --out results/causes/train-dev.json
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import unicodedata

HERE = Path(__file__).resolve().parent
LABELS = dict(not_indexed='not indexed', not_eligible='indexed, but out of the prompt pool', no_topic='no search term left in the question',
              no_common_word='no common word', one_word='gate: only one common word', floor='gate: below the weight floor', rank='ranked below place 5',
              budget='in the top 5, cut by the budget', companion='taken for "where were we", companion text instead', other='found by the search, not in the hook text',
              passage='note delivered, the part with the answer not')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('--repo', '--work', '--delivery', '--out'):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--half', choices=('dev', 'held'), required=True)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(args.repo.resolve() / 'template/.claude/scripts'), str(HERE)]
    import beyin_v3 as core
    import beyin_v3_passage as passage
    from beyin_v3_companion import relevant
    from build_vault import SIZES, questions

    nfc = lambda text: unicodedata.normalize('NFC', text)  # noqa: E731
    rows = {}
    for line in (args.delivery / f'{args.name}-{args.half}.jsonl').read_text('utf-8').splitlines():
        row = json.loads(line)
        rows[row['id']] = row
    lost, needless = [], []
    for size in SIZES:
        folder = args.work.resolve() / f'{args.name}-{size}'
        store = core.MemoryStore(folder / 'state', folder / 'vault', read_only=True)
        records, unchanged = store._signed_records()
        eligible, _ = store._eligible('internal', None, records=records, unchanged=unchanged)
        superseded = store._superseded_ids(records)
        config = passage.settings(store.state_dir)
        pool = passage.pool(store, eligible, None, config['exclude'], superseded=superseded)
        index = passage.build(store.state_dir, pool, write=False)
        by_source, in_pool = {nfc(r['source']): r for r in records}, {r['id'] for r in pool}
        adjust = {r['id']: -store.CLOSED_TASK_PENALTY for r in pool if core._is_closed_task(r)}
        for q in questions(size):
            row = rows.get(q['id'])
            if row is None:
                continue
            terms, compounds = passage._query_terms(q['question'], core.STOPWORDS)
            topic, links = passage._link_topic(q['question'], terms)

            def search(floor, shared, limit=10 ** 6):
                return passage.search(index, terms, limit, floor, min_shared=shared, ignored=core.STOPWORDS, rank_adjustments=adjust,
                                      compounds=compounds, cases=passage._query_cases(q['question'], terms, core.STOPWORDS),
                                      dotted_names=passage._query_dotted_names(topic), link_terms=links)

            if q['kind'] in ('noneed', 'unanswerable') and row['delivered']:
                hits = {p[0]['source']: (round(w, 2), sorted(t for t in terms if f' {t} ' in p[4])) for w, p in search(config['floor'], 2, 5)}
                needless.append(dict(id=q['id'], kind=q['kind'], question=q['question'], terms=sorted(terms), companion=relevant(q['question']), notes=[
                    dict(source=s, related=s in row['related'], **(dict(rank=hits[s][0], shared={t: index.source_df.get(t, 0) for t in hits[s][1]}) if s in hits else {}))
                    for s in row['delivered']]))
            if not q['target'] or q['kind'] == 'private' or row['answerable']:
                continue
            record = by_source.get(nfc(q['target'][0]))
            place = None
            if row['found']:
                cause = 'passage'
            elif record is None:
                cause = 'not_indexed'
            elif record['id'] not in in_pool:
                cause = 'not_eligible'
            elif not terms or terms <= passage.ACK_WORDS:
                cause = 'no_topic'
            else:
                loose, two, admitted = ([p[0]['id'] for _, p in search(*rule)] for rule in ((0.0, 1), (0.0, 2), (config['floor'], 2)))
                place = (loose.index(record['id']) + 1) if record['id'] in loose else None
                cause = ('no_common_word' if place is None else 'one_word' if record['id'] not in two else 'floor' if record['id'] not in admitted else
                         'rank' if admitted.index(record['id']) >= 5 else 'companion' if relevant(q['question']) else 'budget' if '"truncated": true' in row['text'] else 'other')
            shared = [] if record is None else sorted({t for p in index.passages if p[0]['id'] == record['id'] for t in terms if f' {t} ' in p[4]})
            lost.append(dict(id=q['id'], kind=q['kind'], names_shared=q['names_shared'], cause=cause, question=q['question'], evidence=q['evidence'],
                             terms={t: index.source_df.get(t, 0) for t in sorted(terms)}, shared=shared, loose_place=place, silent=not row['delivered']))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(dict(lost=lost, needless=needless), ensure_ascii=False, indent=1), encoding='utf-8')
    kinds = ('fact', 'suffix', 'tr_en', 'en_tr', 'replaced')
    print('| cause | ' + ' | '.join(kinds) + ' | all |\n|---|' + '---|' * (len(kinds) + 1))
    count = Counter((item['cause'], item['kind']) for item in lost)
    for cause, label in LABELS.items():
        line = [count[cause, kind] for kind in kinds]
        if sum(line):
            print(f'| {label} | ' + ' | '.join(map(str, line)) + f' | {sum(line)} |')


if __name__ == '__main__':
    main()
