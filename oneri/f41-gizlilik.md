# Verdict

After `sync`, Turkish users can keep notes out of ordinary search and agent context with `etiketler: [özel]` or `tags: "#ev #gizli"`. Beyin recognized all 4,096 synthetic private cases, up from 1,280, and kept all 4,096 public controls visible. I recommend merging the tag fix now, though diagnostics still show aggregate counts and I did not perform an adversarial audit.

## Measurements

On Python 3.11, compared with `b29a5981a`, 2,816 more indexed rows received the intended private classification.
The synthetic Markdown corpus was 890,622 UTF-8 bytes. Each note had separate title, body and subtag canaries.
Eight field spellings × eight roots × two BOM choices × two line endings × two separators × eight YAML/JSON layouts
gave 4,096 pairs. In each public control the privacy word was below an ordinary tag root. Every row started public.

| 8,192 calls to effective_visibility | Before | After |
| --- | ---: | ---: |
| Private cases recognized | 1,280 | 4,096 |
| Public controls retained | 4,096 | 4,096 |
| Tag corpus, calls to the spelling cache | 22,528 | 15,360 |
| Tag corpus, median ms | 6.269 | 6.174 |
| Ordinary rows, calls to the spelling cache | 14,748 | 3,278 |
| Ordinary rows, median ms | 3.530 | 1.773 |

One process, warmed caches, 11 alternating rounds, no file or SQL reads in the timed section.
One in five ordinary rows had two tags. The small tag-corpus time difference is within machine noise.
These figures measure the visibility function alone. The separate sync test verified zero source rereads on a cache hit.

Run from the worktree root. Each test command runs one module. The benchmark needs the baseline commit locally.

```sh
d=$(mktemp -d /tmp/beyin-tags.XXXXXXXX)
export HOME="$d" TMPDIR="$d" USERPROFILE="$d" XDG_STATE_HOME="$d" PYTHONDONTWRITEBYTECODE=1
export BEYIN_V3_NO_SPAWN=1 BEYIN_UPDATES_OFF=1
python3.11 -I -B tests/v3_privacy_tags_test.py
python3.11 -B tests/v3_privacy_frontmatter_test.py
python3.11 -I -B - <<'PY'
from pathlib import Path
from statistics import median
from time import perf_counter_ns
import importlib.util, sys, subprocess, tempfile
sys.path.insert(0, 'tests')
from v3_privacy_tags_test import examples, core
cases = list(examples())
print('Markdown bytes', sum(len(text.encode()) for text, *_ in cases))
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'before.py'
    path.write_bytes(subprocess.check_output(['git','show','b29a5981a22f2de6767c211796bf9a8ff88cdf76:template/.claude/scripts/beyin_v3.py']))
    spec = importlib.util.spec_from_file_location('before', path)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
rows = [r for _,r,_,_ in cases]
plain = [dict(id=i, source=f'{i}.md', title='Toplantı', text='Not', visibility='internal',
              **({'tags':['ev','iş']} if i%5==0 else {})) for i in range(len(rows))]
def run(m, batch):
    return [m.effective_visibility(r) for r in batch]
for batch in (rows,plain):
    times = {old:[],core:[]}
    for m in times:
        got = run(m, batch)
        if batch is rows:
            print('private recognized', got[1::2].count('private'), 'public retained', got[::2].count('public'))
        else:
            assert got.count('internal') == len(plain)
        first = m._folded_token.cache_info()
        run(m,batch)
        last = m._folded_token.cache_info()
        print(m.__name__, 'fold calls', last.hits+last.misses-first.hits-first.misses)
    for i in range(11):
        for m in ((old, core) if i%2==0 else (core, old)):
            start = perf_counter_ns()
            run(m,batch)
            times[m].append(perf_counter_ns()-start)
    print('median ms', [round(median(t)/1e6,3) for t in times.values()])
PY
```

## Implementation and review

- `template/.claude/scripts/beyin_v3.py` shares one tag matcher between new metadata and stored rows.
  It caches original and folded field names, reads values afresh and folds just the tag root. No schema change.
- `template/.claude/scripts/beyin_v3_sync.py` recognizes explicit privacy hashtags before YAML drops a comment.
  Review the deliberate policy change from warning to private for top-level `etiket`, `etiketler` and grouped hashtags.
  This wins even over `visibility: public`. A topic tagged `özel` may disappear from search until retagged.
- `docs/v3/MARKDOWN.md` describes the change. Run `sync` after upgrading to recover information absent from old rows.
  Keep using `visibility: private` across devices. Older clients may interpret a Turkish tag as ordinary metadata.
- All five tests in `tests/v3_privacy_tags_test.py` failed by assertion with the two baseline modules and passed
  on Python 3.11–3.14 with the change. They cover the corpus, bridge and Jev gates,
  old SQLite rows, recap, the in-process web board, edits, rename and move, history, cached sync, opening snapshot,
  Claude/Codex/Hermes shared context, journey totals, triage and receipt references. Source bytes and comments survived.
- All 49 tests in `tests/v3_privacy_frontmatter_test.py` passed, including the expanded CLI, doctor and Yakala
  derived-page fixtures. Also passed 12 spaced-property tests, three trust-marker cases and two cached-rule cases.

## Next steps by value

1. **S** Reduce mixed-version surprises. Add the two new tag examples and the canonical line to the upgrade notice.
2. **M** Minimize note counts in automatic outputs. Separate the owner's diagnostic summary from the agent-facing
   summary in `agent_sync_warnings` and agree on which consumers still need an aggregate before changing that contract.
3. **M** Keep derived views consistent across releases. Reuse the paired cases as fixtures for a packaged offline
   upgrade test that opens a prebuilt synthetic index, runs sync and checks each view against the expected public IDs.

## Rejected

Splitting every Turkish label into words hid `özel gün #ev` in the first draft. A regression now preserves the label.
Treating every nested field as a note policy would hide ordinary repository metadata such as `github.private`.
No source rewrite or background migration is needed for this change.

## Not checked

No adversarial testing, timing-channel analysis, live clients, network listener, external services, other operating systems
or full suite. The generated grid covered parsing and row decisions. A smaller set exercised complete local views.
Owner sync warnings still name files, agent diagnostics still report aggregate counts and private history is retained.
This change does not promise that note existence is hidden everywhere or erase earlier copies from logs or backups.
