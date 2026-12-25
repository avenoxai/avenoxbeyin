# Verdict

Weekly reviewers now get two dated receipts and a template their own agent can use to update one note without another model call.
In a 60-day replay of 152 synthetic receipts, the trigger found all four expected pairs with no extra suggestions and cut median review time from 81.75 ms for two commands to 50.50 ms for one.
I recommend merging for explicit reviews, though standalone triage took 11.16 ms longer and exact matching misses paraphrases.

## What I measured

I replayed nine weekly reviews ending on days 4, 11, 18, 25, 32, 39, 46, 53 and 60.
The fixture uses dated Markdown, the real receipt renderer, sync, SQLite and in-process CLI calls.
It includes 60 routine checks, 60 one-offs, retry bursts, split projects, a private source, unknown sessions, a closed lesson and a recurring concept.
Only the UTC receipt window changes during replay. There is no model or simulated claim of user acceptance.

The RC had no paired suggestion. As a proxy, I took its top review row whenever that row counted at least two sessions. This identified two intended lessons and four same-day distractions.
Both new commands returned the exact expected pair on days 11, 25, 39 and 60 and stayed quiet in the other five windows.
Day 60 also pointed back to the earlier citation. A single 60-day lookback selected that pair too.
I tuned the tie-break on this fixture. Real-world accuracy remains unmeasured.

Day 60, Python 3.14, nine warm wall-clock samples per row. Work counts come from one separate instrumented run.

| Workflow | Median ms | SQL statements | Markdown opens | Bytes opened |
| --- | ---: | ---: | ---: | ---: |
| RC triage | 39.34 | 5 | 4 | 36 |
| RC learn --review | 61.73 | 17 | 62 | 11,084 |
| RC triage + learn --review | 81.75 | 22 | 66 | 11,120 |
| New triage | 50.50 | 19 | 15 | 1,803 |
| New learn --review | 65.17 | 17 | 62 | 11,084 |
| RC triage --digest-days 60 | 40.70 | 5 | 4 | 36 |
| New triage --digest-days 60 | 84.25 | 19 | 64 | 10,710 |

The 38% median reduction applies to someone who previously ran both commands to review the week and its lessons.
The old commands still gave only one pointer per group. Finding the second receipt manually was outside the timing.
Bytes opened sum file sizes at successful Markdown opens, including repeats. They measure neither physical I/O nor actual bytes consumed.
An earlier run gave 94.00 vs 41.55 ms for the same workflow, with identical work counts. The shared host is noisy.

All 93 tests in the six modules below passed individually on Python 3.14. The new module failed on the RC before implementation.
Run from this worktree with the local RC object available.

```sh
scratch=$(mktemp -d /tmp/beyin-replay-XXXXXXXX)
export HOME="$scratch" TMPDIR="$scratch" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export BEYIN_UPDATES_OFF=1 BEYIN_V3_NO_SPAWN=1 BEYIN_JEV_DISABLE=1
mkdir "$scratch/before"
git archive b29a5981a template/.claude/scripts scripts/beyin_v3.py scripts/beyin_entry.py | tar -xf - -C "$scratch/before"
python3.14 bench/receipt_distillation.py --repo "$scratch/before"
python3.14 bench/receipt_distillation.py
python3.14 tests/v3_distillation_trigger_test.py
python3.14 tests/v3_learning_review_test.py
PYTHONPATH=. python3.14 tests/v3_triage_test.py
python3.14 tests/v3_recap_test.py
python3.14 tests/v3_triage_review_test.py
PYTHONPATH=tests python3.14 -m unittest v3_triage_private_metadata_test
```

## Implementation and review

- In `template/.claude/scripts/beyin_v3_learning.py`, one explicit lesson must match exactly across the same set of non-concept refs, on separate UTC dates and in distinct known client sessions. Raw session IDs and their hook keys count together. A newer matching concept citation closes older occurrences. Rank by days, prior citation, then recency.
- `beyin_v3_projections.py` shortlists possible repeats from the newest 100 indexed receipts in the triage window. Review the order of checks carefully. Shortlisting can only remove candidates. Live visibility, protected references and canonical receipt verification still decide what can leave the process. Only opaque receipt paths and dates enter the proposal.
- `beyin_v3_triage.py`, `scripts/beyin_v3.py` and `scripts/beyin_entry.py` deliver one Turkish proposal in JSON and human output. Triage defaults to seven days and caps lesson review at 366. Explicit learning review stays weekly. No startup scan, new state, scheduled job, Rüya dependency or automatic edit.
- The agent checks the two events, current counterevidence, any prior citation, the index and same-scope notes. It proposes only missing information and asks once before writing. The template asks for claim, reason, validity and exception, primary source and two dated receipt links.
- After consent the agent reads and edits the matching note, creating one only if none fits. It updates the index, syncs and cites the original lesson, original sources and concept in a fresh receipt. The original receipts remain immutable. User inferences still require observation approval.
- `docs/v3/README.md` and `docs/v3/RUNTIME.md` describe the workflow. `tests/v3_distillation_trigger_test.py` exercises privacy changes, closure, bounds, the prior link, and an explicitly authored update retrieved through both Claude and Codex context paths. `bench/receipt_distillation.py` supplies the replay.

## Next steps in order

1. **Recover paraphrases (M).** Expected gain is more useful pairs across wording changes. Start with independently labelled Turkish paraphrases, negations and project collisions, then compare agent-confirmed matches against the exact baseline.
2. **Avoid asking again after a decline (S).** Expected gain is one interruption per reviewed pair. Start with an explicit local dismissal keyed to both receipt hashes and expire it when the evidence changes.
3. **Bound the SQLite scan (M).** Expected gain is lower latency on multi-year vaults. Measure decoded rows on 10,000 imported receipts, then test an indexed UTC ordering against reordered imports and corrections.

## Tried and rejected

Ranking only by session count let same-day bursts win. Recency alone broke a tie in favor of a generic import message in the 60-day view. A prior concept citation now breaks that tie first.
Running a full learning review inside triage opened unrelated Markdown. The shortlist avoids that work. Fuzzy merging, background model calls and automatic promotion were left out because matching words cannot verify a claim or authorize an edit.

## Unchecked and residual risk

The SQL query still walks receipt history. Under heavy traffic the 100-row cap can hide older evidence. Triage caps before live checks, so near the boundary its selection can differ from explicit review. Declined pairs can reappear.
No personal vault, network, full suite, live model, Windows or Linux run. The test supplies the edited prose. It verifies storage and retrieval, leaving agent judgment and actual acceptance rates unmeasured.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted lane produced two false prompts.
I compared b29a5981a with 7c35653f1 and the repairs below. The last commit alone adds only RAPOR.md.

## Independent replay

I synced 366 synthetic greenhouse receipts over 84 days and replayed 12 weekly UTC windows.
Each day had a routine check and three one-offs. I labelled four exact repeats and two paraphrases as useful.
Controls included different source notes, a private source, a negation, a closed lesson, retries and a same-day burst.
Both commands agreed in all 12 windows. The RC had no pair feature. Its top-row proxy hit three useful weeks and three distractions.

| Measure | Author, 152 receipts | My replay, submitted | My replay, repaired |
| --- | ---: | ---: | ---: |
| Useful pairs found | 4/4 | 4/6 | 4/6 |
| Extra prompts | 0 | 2 | 0 |
| RC triage + review → new triage, ms | 81.75 → 50.50 | 22.96 → 10.38 | 22.96 → 10.57 |
| Triage alone, ms | 39.34 → 50.50 | 6.19 → 10.38 | 6.19 → 10.57 |
| Triage Markdown opens | 4 → 15 | 4 → 10 | 4 → 10 |
| Triage human output, characters | unreported | 839 → 1,791 | 839 → 1,253 |

My medians use 27 warm in-process samples per workflow on Python 3.11, rotating revision order across three runs.
The 54% saving requires dropping a command and its full lesson list. Running both went from 22.96 to 32.23 ms.
A person saves a second lookup because both dated links are ready. The 12 ms difference alone is hard to feel.
Triage JSON grew from 1,054 to 2,293 UTF-8 bytes. I measured no model tokens or user acceptance.

## Repairs and checks

- Count raw IDs and hook aliases together, including raw 24-hex IDs. Ignore empty, unknown and CLI placeholders and their keys.
- Suppress repeated “Yok, rutin işlem” answers that displaced a real lesson in a separate test. Keep ambiguous text in explicit review.
- Keep the agent procedure in JSON. Human output retains a short consent request, the template and dated links.
- Skip undated files during triage and defer receipt path hashing. With 240 undated receipts, receipt `Path.open` calls fell from 244 to 4 and median triage from 42.63 to 9.56 ms.
- Preserve earlier reader interfaces. Swapping in the RC learning, projections or triage module one at a time broke three of six command checks. All six now succeed, with suggestions unavailable on some older modules.

The RC-created vault used CRLF and UTC+03 timestamps. Private receipt pointers stayed hidden and file hashes matched through rollback.
33 focused tests passed on both Python 3.11 and 3.14, plus six recap tests on 3.11. The author's replay still found 4/4.
I checked CP1254, CP1252 and ASCII output streams. I did not run Windows or the full suite.

## Open

Both paraphrases were missed. The 100-row cutoff can conceal earlier evidence, and declines can reappear.
With 9,634 old rows added to SQLite, triage decoded all 10,000 receipts. RC, submitted and repaired medians were 7.92, 24.93 and 22.05 ms.

## Best next step

Have Turkish speakers label useful pairs in fresh synthetic histories before seeing any suggestions, then measure how many exact matching finds.
