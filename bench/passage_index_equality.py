"""Do two releases give every prompt the same notes? Compares the passage search of two script folders.

    git worktree add /tmp/old <old release>
    python bench/passage_index_equality.py --old /tmp/old/template/.claude/scripts

Builds synthetic vaults, asks both releases the same prompts over the same database and compares the whole
answer: notes, order, text, citations, counts, delivery evidence, the wider versions and the advisor's order.
Between four rounds notes are edited, deleted, moved and made private; the last round leaves the database
unsynced. Every difference is counted, the first five of each vault are printed, and any makes the exit code 1.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile

NEW = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
# (kind, notes, prompts, seed)
VAULTS = [
    ('mix', 40, 150, 1),
    ('mix', 150, 240, 2),
    ('code', 80, 200, 3),
    ('repeat', 150, 200, 4),
    ('short', 400, 240, 5),
    ('real', 120, 160, 6),
]
SYL = 'ka le mi so ta ru be no vi da zo pe lu ha si gü şe çı ör ağ iz un ey kı tü ba ce do fe go'.split()
TR = (
    "toplantı karar proje sürüm yedekleme sunucu müşteri ödeme teslim rapor takım plan bütçe analiz veri tabanı kurulum güncelleme "
    "hata test yayın sözleşme fatura kitap okuma egzersiz sağlık yemek tarif seyahat bilet otel aile çocuk okul ders sınav proje "
    "hafıza not arama dizin önbellek güvenlik gizlilik anahtar parola ağ yönlendirici ekran klavye boy kilo ev araba bahçe"
).split()
SUF = [
    '',
    '',
    '',
    'lar',
    'ler',
    'ları',
    'leri',
    'da',
    'de',
    'dan',
    'den',
    'nın',
    'nin',
    'ı',
    'i',
    'u',
    'ü',
    'ım',
    'im',
    'um',
    'sı',
    'si',
    'larımız',
    'lerimiz',
    'daki',
    'deki',
    "'nin",
    "'ı",
]
EN = "the of and to in we should deploy release index cache server request handler token session user error retry timeout queue worker sync vault note search ranking passage result config update rollback".split()


def lex(r, n):
    return [''.join(r.choice(SYL) for _ in range(r.randint(2, 4))) for _ in range(n)]


class G:
    def __init__(s, kind, seed):
        s.r = random.Random(seed)
        s.kind = kind
        s.words = lex(s.r, 12000 if kind != 'real' else 90000)

    def w(s):
        r = s.r
        x = r.random()
        if s.kind == 'real':
            if x < 0.10:
                return r.choice(TR) + r.choice(SUF)
            if x < 0.16:
                return r.choice(EN)
            return s.words[int(len(s.words) ** r.random()) - 1] + (r.choice(SUF) if x < 0.6 else '')
        if x < 0.35:
            return r.choice(TR) + r.choice(SUF)
        if x < 0.50:
            return r.choice(EN)
        i = min(len(s.words) - 1, int(r.paretovariate(0.6)) - 1)
        return s.words[i] + (r.choice(SUF) if x < 0.8 else '')

    def sent(s):
        r = s.r
        ws = [s.w() for _ in range(r.randint(5, 16))]
        x = r.random()
        if x < 0.04:
            ws.insert(2, f"{r.choice(['ADR','D','CVE','INC'])}-{r.randint(10,999)}")
        elif x < 0.07:
            ws.insert(1, r.choice(['claude-mem', 'e-posta', 'wi-fi', 'foo-bar']) + r.choice(['', "'yi"]))
        elif x < 0.10:
            ws.insert(1, r.choice(s.words[:300]) + r.choice(['.com', '.md', '.io', '.com.tr']))
        elif x < 0.11:
            ws.insert(1, '🚀')
        return ' '.join(ws).capitalize() + r.choice('...?!')

    def code(s):
        r = s.r
        return (
            '```python\n'
            + '\n'.join(
                f"{'    '*r.randint(0,2)}{r.choice(s.words[:900])}_{r.choice(EN)} = {r.choice(EN)}({r.randint(0,9999)}, '{r.choice(s.words)}')  # {s.w()}"
                for _ in range(r.randint(4, 25))
            )
            + '\n```'
        )

    def note(s, i, size):
        r = s.r
        title = ' '.join(s.w() for _ in range(r.randint(1, 4))).strip("'").replace("'", '')
        st = r.choice(['active'] * 8 + ['archived', 'done'])
        fm = [
            '---',
            f'title: "{title} {i if r.random()<.5 else ""}"',
            f'status: {st}',
            f'tags: [{r.choice(TR)}, {r.choice(EN)}]',
        ]
        if r.random() < 0.03:
            fm.append('visibility: private')
        if r.random() < 0.05:
            fm.append('aliases: ["' + r.choice(s.words) + '"]')
        if r.random() < 0.1:
            fm += [f'project: {r.choice(["kuzey","guney"])}']
        if r.random() < 0.05:
            fm += ['type: task', 'due_at: 2026-10-01']

        if s.kind == 'real':
            fm.append(
                'aliases: ['
                + ', '.join(
                    '"' + s.w().strip("'").replace("'", '') + ' ' + s.w().replace("'", '') + '"' for _ in range(3)
                )
                + ']'
            )
        fm.append('---')
        out = ['\n'.join(fm)]
        n = 0
        while n < size:
            x = r.random()
            if x < 0.2:
                b = '#' * r.randint(1, 4) + ' ' + ' '.join(s.w() for _ in range(r.randint(1, 5)))
            elif x < (0.6 if s.kind == 'code' else 0.25):
                b = s.code()
            elif x < 0.35:
                b = '\n'.join('- ' + s.sent() for _ in range(r.randint(2, 8)))
            elif s.kind == 'repeat' and x < 0.9:
                b = s.rep[r.randrange(len(s.rep))]
            else:
                b = ' '.join(s.sent() for _ in range(r.randint(1, 9) if s.kind != 'real' else r.randint(3, 14)))
            out.append(b)
            n += len(b)
        return '\n\n'.join(out) + '\n'


def make(kind, notes, dest, seed=1):
    g = G(kind, seed)
    dest = Path(dest)
    r = g.r
    g.rep = [' '.join(g.sent() for _ in range(4)) for _ in range(12)]
    folders = ['knowledge', 'projects/kuzey', 'projects/guney', 'notes', 'daily', '📦 900-Archive', '🧠 500-Knowledge']
    for i in range(notes):
        size = int(min(400000, r.lognormvariate(8.2, 1.05)))
        if kind == 'short':
            size = r.randint(20, 500)
        f = dest / r.choices(folders, [6, 3, 2, 6, 1, 1, 3])[0] / f'{r.choice(g.words[:2000])}-{i}.md'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(g.note(i, size), encoding='utf-8')


def prompts_for(kind, vault, n, seed=7):
    g = G(kind, seed)
    r = g.r
    files = sorted(Path(vault).rglob('*.md'))
    out = []
    texts = [p.read_text(encoding='utf-8') for p in r.sample(files, min(len(files), 200))]
    for i in range(n):
        t = r.choice(texts)
        ws = t.split()
        x = r.random()
        if x < 0.45:
            k = r.randrange(max(1, len(ws) - 12))
            q = ' '.join(ws[k : k + r.randint(2, 12)])
        elif x < 0.6:
            q = ' '.join(g.w() for _ in range(r.randint(1, 10)))
        elif x < 0.65:
            q = r.choice(files).stem + r.choice([' nedir', ' hakkında ne biliyoruz', ''])
        elif x < 0.70:
            q = f"{r.choice(['ADR','D','CVE','INC'])}-{r.randint(10,999)} " + g.w()
        elif x < 0.74:
            q = 'https://' + r.choice(g.words[:300]) + '.com/a?id=' + r.choice(ws) + ' ' + g.w() + ' ' + g.w()
        elif x < 0.80:
            q = r.choice(['claude-mem ', 'e-posta ', 'boyum ', 'evim ', 'foo-bar ', 'kilom ']) + g.w() + ' ' + g.w()
        elif x < 0.84:
            q = r.choice(g.words[:300]) + r.choice(['.com', '.md', '.io']) + ' ' + g.w() + ' ' + g.w()
        elif x < 0.86:
            q = r.choice(['tamam devam', 'evet', '', ' ', '???', 'ne var', 'ABC2 bak', '.env göster'])
        elif x < 0.88:
            q = r.choice(files).stem.split('-')[0].capitalize() + "'yi aç"
        elif x < 0.95:
            k = r.randrange(max(1, len(t) - 1))
            q = t[k : k + r.choice([1200, 1600, 4000, 12000])]
        else:
            q = '\n'.join(r.choice(texts)[:3000] for _ in range(r.choice([2, 6, 20])))
        out.append(q)
    return out


CHILD = r'''
import sys, json
sys.path.insert(0, sys.argv[1])
import beyin_v3 as b, beyin_v3_passage as p
p.BUILD_SECONDS = 1e6
p.CACHE_MAX_BYTES = 1 << 40          # old arm: the size cliff is not the thing compared here
store = b.MemoryStore(sys.argv[2], sys.argv[3], read_only=True)
errors = []
for row in json.load(open(sys.argv[4], encoding='utf-8')):
    q, kw = row
    try:
        r = p.context_for(store, 'claude', q, **kw)
        out = [r, getattr(r, 'evidence', None), getattr(r, 'wider', None), getattr(r, 'extensions', None),
               [s['id'] for s in r.sources], p.loose_ranking(store, q, kw.get('project'))]
    except Exception as exc:
        out = ['ERROR', type(exc).__name__, str(exc)]
    print(json.dumps(out, ensure_ascii=True, sort_keys=True, default=repr))
'''


def compare(old_code, new_code, kind, notes, count, seed):
    root = Path(tempfile.mkdtemp(prefix='passage-equality-'))
    rng = random.Random(seed)
    vault = root / 'vault'
    make(kind, notes, vault, seed)
    questions = prompts_for(kind, vault, count, seed + 1000)
    options = [{}] * 12 + [
        {'project': 'kuzey'},
        {'audience': 'private'},
        {'audience': 'public'},
        {'statuses': ['archived']},
        {'limit': 1},
        {'limit': 32, 'budget_chars': 60000},
        {'budget_chars': 900},
        {'limit': 0},
    ]
    rows = [(q, rng.choice(options)) for q in questions]
    names = [f.stem.rsplit('-', 1) for f in sorted(vault.glob('projects/kuzey/*.md'))]
    for at in range(0, len(rows) if names else 0, 12):  # a project's own note asked for by its name
        word, number = rng.choice(names)
        rows[at] = (rng.choice(["Kuzey'in ", 'kuzey ']) + word + rng.choice(['', ' ' + number]), {'project': 'kuzey'})
    if rng.random() < 0.5:
        (root / 'state').mkdir()
        (root / 'state/retrieval.json').write_text(
            json.dumps(
                {
                    'strict_floor': rng.choice([0, 0.05, 0.2, 0.4]),
                    'strict_keep': ['daily/'] if rng.random() < 0.5 else [],
                }
            )
        )
    total = bad = delivered = errors = 0
    batches = 4
    for batch in range(batches):
        if batch:
            files = sorted(vault.rglob('*.md'))
            for f in rng.sample(files, min(len(files), 3 + batch * 7)):
                x = rng.random()
                if x < 0.3:
                    f.unlink()
                elif x < 0.5:
                    f.write_text(
                        f.read_text(encoding='utf-8').replace('---\n', '---\nvisibility: private\n', 1),
                        encoding='utf-8',
                    )
                elif x < 0.7:
                    f.rename(f.with_name('tasindi-' + f.name))
                else:
                    f.write_text(
                        f.read_text(encoding='utf-8') + '\n\n## Yeni\n\nyedekleme zirkon kararı ' + str(batch),
                        encoding='utf-8',
                    )
        if batch != 3:  # batch 3: files changed, index not synced yet
            subprocess.run(
                [
                    sys.executable,
                    '-c',
                    f"import sys;sys.path.insert(0,{old_code!r})\nfrom beyin_v3_sync import SyncEngine\nSyncEngine({str(vault)!r},{str(root/'state')!r}).sync()",
                ],
                check=True,
            )
        part = rows[batch::batches]
        (root / 'q.json').write_text(json.dumps(part), encoding='utf-8')
        procs = []
        for code, name in ((old_code, 'old'), (new_code, 'new')):
            state = root / ('state-' + name)
            keep = {f.name: f.read_bytes() for f in state.glob('passages.*')} if state.exists() else {}
            shutil.rmtree(state, ignore_errors=True)
            shutil.copytree(root / 'state', state)
            for n, data in keep.items():
                (state / n).write_bytes(data)
            procs.append(
                subprocess.Popen(
                    [sys.executable, '-c', CHILD, code, str(state), str(vault), str(root / 'q.json')],
                    stdout=open(root / (name + '.out'), 'w'),
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for proc in procs:
            err = proc.communicate()[1]
            if proc.returncode:
                raise SystemExit(err[-3000:])
        old, new = ((root / (n + '.out')).read_text().splitlines() for n in ('old', 'new'))
        assert len(old) == len(new) == len(part)
        for (q, kw), a, b in zip(part, old, new):
            total += 1
            errors += a.startswith('["ERROR')
            delivered += '"abstained": false' in a
            if a != b:
                bad += 1
                if bad <= 5:
                    print('DIFFERENT', kind, seed, kw, repr(q[:200]), '\n OLD', a[:600], '\n NEW', b[:600])
    print(
        f'{kind} notes={notes} seed={seed} prompts={total} delivered={delivered} old_errors={errors} different={bad}',
        flush=True,
    )
    shutil.rmtree(root)
    return bad


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--old', required=True)
    parser.add_argument('--new', default=str(NEW))
    parser.add_argument('--vault', nargs=4, action='append', metavar=('KIND', 'NOTES', 'PROMPTS', 'SEED'))
    parser.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) // 2))
    args = parser.parse_args()
    vaults = [(kind, *map(int, rest)) for kind, *rest in args.vault or VAULTS]
    with ThreadPoolExecutor(args.jobs) as executor:
        bad = sum(
            executor.map(
                lambda vault: compare(str(Path(args.old).resolve()), str(Path(args.new).resolve()), *vault), vaults
            )
        )
    sys.exit(bool(bad))
