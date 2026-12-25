# Verdict

On the synthetic holdout, explicit search ranked the right note first on 276 of 348 questions, up from 145.
The gains came from generated scenarios, while the independently written Turkish subset slipped from 46 to 45 of 60.
I recommend merging for the targeted search improvement, with no consistent speedup and no change to automatic hook ranking.

## Measurement

[The one-page scoring map](docs/v3/ranking-current.md) reconstructs the three paths at `b29a5981a`. The driver froze the change at `6532c074f` before I ran the holdout once.
Development had 612 eligible notes and holdout had 624. Each had 360 questions, comprising 288 generated lookups, 60 frozen Turkish lookups and 12 unanswered controls.
Each split has 24 projects in 12 pairs. Different projects, subjects and seeds share question templates. The first 60 cases from each matching `context_turkish*` fixture supply the independent slice.
Targets were assigned before scoring. We check eligibility once on immutable synthetic sources, run production ranking before packing and assert identical explicit candidate sets.
Counts below are hits at 1 / 3 / 5, then mean reciprocal rank through 5, with misses worth zero. The 12 negatives are separate.

| Method | Development | Holdout |
|---|---|---|
| Explicit before | 145 / 257 / 289 · .5871 | 145 / 253 / 287 · .5813 |
| **Explicit after** | **280 / 326 / 345 · .8756** | **276 / 326 / 345 · .8731** |
| BM25F | 138 / 243 / 259 · .5401 | 143 / 234 / 250 · .5379 |
| BM25F + proximity | 145 / 246 / 264 · .5555 | 147 / 240 / 254 · .5508 |
| BM25F + rare coverage | 144 / 253 / 266 · .5590 | 145 / 245 / 261 · .5556 |
| BM25F + both | 149 / 253 / 267 · .5674 | 148 / 245 / 260 · .5605 |
| Both + old product bonuses | 173 / 257 / 290 · .6281 | 170 / 257 / 280 · .6140 |
| Both + revised product bonuses | 220 / 271 / 293 · .7125 | 200 / 271 / 283 · .6747 |
| Plain non-strict before | 67 / 163 / 230 · .3466 | 55 / 152 / 212 · .3085 |
| Plain non-strict after | 67 / 260 / 285 · .4497 | 56 / 262 / 282 · .4257 |
| Strict fallback, unchanged | 180 / 263 / 279 · .6352 | 190 / 272 / 297 · .6742 |
| Passage search, unchanged | 231 / 278 / 287 · .7338 | 240 / 288 / 308 · .7669 |

The holdout gained 132 first places and lost one (+37.6 percentage points net). Generated hits went from 99 to 231 of 288. Headings went from 1 to 22, tasks 2 to 24 and typos 0 to 24, each out of 24. Direct names stayed 24/24. Tags and folders stayed 0/24.
All negatives mention a known project. Every non-strict method returned a result on all 12 in each split. Both strict methods returned none. Passage numbers exclude wrapper retries and packing.
BM25F reranks the same admitted notes with title, aliases, ATX headings, tags, folder and body weights 4, 4, 2, 2, 1.5 and 1. Body includes facts and task actions.
Normalize TF per field against its mean (b=.25, body .75), pool, then saturate once (k1=1.5) with document IDF and shared spelling weights.
Multiply by `1 + .25 × (proximity + coverage)`. Proximity is inverse minimum distance between distinct matched stems in one field. Coverage is the fraction of rare query stems matched. A stem is rare when `0 < df/N ≤ .10`.

### One rule removed at a time

The independent score replica exactly matched every development ordering. These deltas remove one component of the old explicit score with fixed admission. Positive means removal helped.

| Removed | Δ first / top five | Decision |
|---|---|---|
| Repeated term credit | 0 / +4 | Two wins, two losses. Keep for focused notes over mentions. |
| IDF | +15 / +10 | Interacts with length. Removing it from the revised function costs 3 / 8. |
| Length normalization | +64 / +36 | Delete the corpus mean. Retain a penalty for very long hubs. |
| Spelling vote split | 0 / 0 | Only 2 of 37 expanded queries split votes. Insufficient evidence to delete. |
| URL discount | −10 / −13 | Keep |
| Named day | −9 / −7 | Keep |
| Dotted identifier | −16 / 0 | Keep |
| Full name bonus | +56 / −4 | Replace. Removal loses 20 former first places. |
| Specificity suppression | −34 / −4 | Keep. Disabling it still fails the small-vault piano test. |
| Due tie priority | 0 / 0 | MRR falls to .5756. Keep. |
| Closed penalty | 0 / −3 | Keep |
| Recency | 0 / 0 | Two more top-three hits without it. Keep the freshness contract. |
| ID | 0 / 0 | Stable input order effectively reverses ID ties. Keep deterministic ordering. |

In plain retrieval, replacing the +50 due bonus with a tie gave 74 vs 67 first places but lost 24 existing hits. Provider behavior stays intact.

### Repeat from the repository root

```sh
export TMPDIR=/tmp PYTHONHASHSEED=0
d=$(mktemp -d /tmp/beyin-rank.XXXXXXXX)
git show b29a5981a:template/.claude/scripts/beyin_v3.py > "$d/original.py"
python3.11 -B bench/ranking.py --before "$d/original.py" dev
python3.11 -B bench/ranking.py --before "$d/original.py" speed
python3.11 -B bench/ranking.py --before "$d/original.py" controls
python3.11 -B bench/ranking.py --before "$d/original.py" holdout
```

Two runs, each the median of nine alternating warm batches of 15 development queries. Scoring alone went 0.235→0.181 and 0.312→0.228 ms/query. Full in-memory ranking went 8.550→8.531 and 13.144→14.080 ms/query. No end-to-end speed claim.
Per batch, length sums fell 9,180→895 and count entries visited for lengths fell 134,412→15,324. IDF still sees all scanned notes.

## Implementation and review

`template/.claude/scripts/beyin_v3.py` changes only non-strict ranking. BM25 uses `1.5 × (.75 + .25L/50)` in the denominator alongside TF. Only admitted notes need a length.
Name credit becomes `20 × (m/max(1,m,d))²` for m matched name stems and d original detail stems excluding attached links. A project name covering half the topic earns 5. Name alone still earns 20.
Review long manuals in long-note vaults, partial title lookups and score-sensitive balanced packing. No changes to admission, privacy, text, storage or hook scoring.
`bench/ranking{,_data}.py` contains the experiment. All five production regressions in `tests/v3_note_scoring_test.py` failed against the old core. Its sixth test checks BM25F. All six passed on Python 3.11–3.14.
97 tests passed on 3.11, running `python3.11 -B -m unittest tests.v3_NAME_test` separately for note_scoring, non_strict_rank, title_match, explicit_query_clues, search_dotted_name, task_due_priority, search_benchmark and unscoped_dominant_project.
Public API controls kept 175/177 explicit first places across titles, relevance, relevance control and search benchmark. Standalone Turkish stayed 53/60 first, fell 59→58 at five. Plain Turkish fell 50→49 first.

## Next steps in order

1. **Independent questions (M).** Estimate generalization beyond templates. Freeze 100 fresh Turkish question–source pairs from a second author, stratified by note length, before tuning again.
2. **Folder and tag evidence (S).** BM25F recovered six folder hits on holdout. Try a bounded bonus only on admitted notes and repeat the private-source checks.
3. **Waiting time (M).** Name matching dominated the development profile. Measure reusing each filename stem within one scan against the same 15-query batch.

## Rejected and unchecked

BM25F trailed the revised scorer even with product bonuses. Flat length scored 295 first on development but lets a long hub win the existing focused-note case. A linear name share reached 271 vs 280. A fixed four-point title bonus broke a direct lookup.
No personal data, full suite, native Windows/Linux runs, real hook delivery, optional project-weight ablations or generated-answer grading. Repeated templates make these stress-test counts unsuitable as estimates of typical user gains.


# Second opinion of another lane

MERGE AFTER CHANGES (shared title scale and regression test)

Both changes are in this worktree. I would merge the repaired scorer for explicit lookups.
The large gain is real on the author's templates. I found little change in everyday use.

## First result correct

| Synthetic trial | Before | Lane | Repaired |
| --- | ---: | ---: | ---: |
| Author's holdout as reported | 145/348 | 276/348 | — |
| My replay of that holdout | 145/348 | 276/348 | 276/348 |
| Independently written Turkish subset of that replay | 46/60 | 45/60 | 45/60 |
| My 83-note vault with short reminders | 17/36 | 19/36 | 23/36 |
| My 253-note vault with long background notes | 21/36 | 19/36 | 23/36 |
| Separate 36-note household vault | 18/25 | 18/25 | 18/25 |

I compared b29a5981a with 6532c074f and the repair on Python 3.11.14.
The replay used pre-packing scores. All 12 unanswered controls still returned results.
All 288 generated positives name a team with its own note. They account for all 132 gains.

My trials used explicit retrieve with five slots. I reused the same 36 Turkish queries at both sizes.
They cover 12 everyday questions, 12 named subjects and 12 overlapping titles, each with a near miss.
At 8,000 characters all versions put all 36 targets in the first three and delivered 20/24 complete
answer sentences. With balanced sharing at 2,400 characters that fell to 12/24 for all three.
In the household vault only two targets moved, both from third to second. Mean packed size stayed
at 1,568 characters. Median times over five rotating warm runs were 9.83, 9.85 and 10.16 ms.
I see no speed advantage. Characters are a proxy for token use.

## Repair and limits

The lane dropped overlapping titles from 11/12 to 6/12 at both sizes. It gave “Masal” and
“Masal Arşivi” equal credit because it excluded “Arşivi” from query details. Scaling all matched
names by the same denominator brought the score back to 10/12. “Merdiven ölçüleri neymiş” still favors the index.
The new generic and numeric title test failed in plain and explicit search before the fix.
I removed an exact 15-point assertion and checked the whole result list for the private note.
90 focused tests passed. Strict retrieval matched across versions. A private canary stayed hidden,
CRLF Markdown was byte-identical and the old reader recovered its original first results on rollback.
I did not run native Windows or live hooks.

Long answers remain vulnerable. At 950 characters in the larger vault, the Vadi parking answer
source fell from second to third and disappeared from the packed result (36/36 targets to 35/36).

## Best next step

Freeze a fresh Turkish set with long answers and several plausible distractors per question.
Measure whether the answer sentence reaches the user at tight and default budgets before tuning again.
