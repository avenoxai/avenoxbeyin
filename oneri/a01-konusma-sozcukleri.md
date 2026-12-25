# Verdict

For Turkish dictation, Beyin put the intended note in the top three on 115 of 120 synthetic requests, up from 108.
It correctly stayed silent on 28 of 30 unanswerable prompts, up from 16, and wrong-only results fell from 23 to 4 across all 150 prompts.
I recommend merging now for relevance, with real-world recall and hook latency still to be confirmed.

## What I measured

`bench/spoken_tr.py` reads 150 individually written Turkish prompts from `bench/spoken_tr_dev.tsv` and `bench/spoken_tr_holdout.tsv`.
The 90 development cases include seven extended digressions of 35–60 words, added after selecting the rule.
The 60 independently written holdout prompts stayed out of tuning. Both sets search the same synthetic vault.
Only the first three TSV fields generate notes. The prompt field never enters the index.
There are 120 targets, 120 same-title notes for other names, 120 same-name notes on adjacent topics and 96 conversational notes.
The notes include randomly placed surrounding prose. The default seed is 317.

| Strict passage context, limit 3 | Before b29a5981a | After 850015199 |
|---|---:|---:|
| Intended note first | 103/120 | 111/120 |
| Intended note in first three | 108/120 | 115/120 |
| Correct silence | 16/30 | 28/30 |
| Wrong notes only | 23/150 | 4/150 |
| Silence despite an answer | 3/120 | 3/120 |
| Holdout top three | 46/50 | 47/50 |
| Holdout correct silence | 5/10 | 8/10 |
| Holdout wrong notes only | 6/60 | 2/60 |
| Index words requested, summed across prompts | 1,695 | 1,306 |
| Candidate passages scored | 7,677 | 837 |
| Warm query construction and ranking, 150 prompts | 78.70 ms | 27.66 ms |

Wrong-only means a nonempty top three without the target, including any injection on a no-answer prompt.
All seven gained hits and twelve gained silences were improvements on individual prompts. No correct top-three hit or correct silence was lost.
For the opening example, three voice memos gave way to the right customer offer first and a different customer's offer second.
The stems for customer, sent and offer occurred in 16, 1 and 4 sources respectively. Yesterday's occurred in 84.

Timings are medians of nine batches on Python 3.11.14 with warm postings, excluding file I/O and sync.
Both versions also matched the ordered IDs from a freshly synced Markdown and SQLite vault on every prompt.
On the example alone, full strict context took 14.55 ms off and 13.84 ms on in nine alternating pairs on the same store.
The shared machine was noisy. The reliable saving is 89% fewer candidate passages. I would make no hook speed claim.
Across prose seeds 0–4, top-three hits rose from 104–111 to 114–116 and wrong-only results fell from 20–27 to 4 each time.
With surrounding prose removed, hits went from 115 to 120 and wrong-only results from 11 to 2.

### Repeat from the worktree root

```sh
old=$(mktemp -d /tmp/spoken-before.XXXXXXXX)
export TMPDIR="$old"
for f in beyin_v3.py beyin_v3_passage.py beyin_v3_sync.py; do
  git show "b29a5981a:template/.claude/scripts/$f" > "$old/$f"
done
python3.11 -I -B bench/spoken_tr.py --scripts "$old" --check
python3.11 -I -B bench/spoken_tr.py --check
python3.11 -I -B bench/spoken_tr.py --alternatives
PYTHONPATH=tests python3.11 -s -B -m unittest tests.v3_spoken_query_test
```

Replace `--check` in both measurements with `--short` or `--seed 0` through `--seed 4` for the sensitivity checks.

## Implementation and review

- `template/.claude/scripts/beyin_v3.py` makes a search copy for strict whole-note fallback and hook coverage.
  It requires 5–120 whitespace-separated words, at most 1,500 characters, one conversational cue and at least two filler or request words.
  It matches exact folded surfaces before stemming and preserves uppercase terms such as BI. Explicit search and stored text are unchanged.
- `template/.claude/scripts/beyin_v3_passage.py` shares the cleanup across early abstention, strict ranking and the advisor's loose order.
  With at least two supported clues it keeps terms present in at most one tenth of eligible sources, rounded down with a minimum of one.
  Alternate roots remain available. Compounds and explicit identifiers keep their normal scoring. No new index reads or schema changes.
- Review the single-word boundary. Stripping a multiword request down to one ordinary clue causes silence. A literal code such as D-68 still works.
  A common customer name can lose weight when two incidental terms are rare. Lowercase names that sound like fillers can disappear from the search copy.
- All five new tests in `tests/v3_spoken_query_test.py` failed against the parent and passed on Python 3.11–3.14.
  The final 3.11 rerun passed 164 tests, one module or class at a time, including Turkish, particles, identifiers, long prompts, short subjects,
  PassageContextTest, StrictRetrieveTest and QueryTermCoverageTest. Synthetic private and stale sources stayed excluded.

## Next steps in order of value

1. **Measure transfer (S).** Estimate the gain on the maintainer's 40 harder prompts. Run both revisions locally with the same labels and retain only aggregate paired outcomes.
2. **Recover long requests (M).** Target the two remaining wrong answers on positive prompts, rows 7 and 14. Compare a nearby name and topic pair against scattered rare terms using existing postings. Keep the same floor and require no new false injections.
3. **Reduce false injections (S).** Target the two remaining no-answer failures, rows 144 and 147. Add fresh synthetic continuation and absent-topic pairs before testing whether one conversational cue plus only common matches warrants silence.

## Tried and rejected

On the 90 development cases, cleanup alone scored 66/70 hits, 18/20 correct silences and four wrong-only results.
Keeping just two known terms by rarity, latest position or repetition scored 55, 45 and 53 hits respectively.
Two-word selection often discarded the customer or the differentiating detail. The selected rule scored 68 hits, 20 correct silences and two wrong-only results.

## Not checked

No real vault, audio transcription, external service, full suite, installed agent hook, Windows or Linux run.
The named synthetic notes make the baseline much easier than the reported 9–15 hits in 40 real prompts. These numbers cannot predict that vault's absolute recall.


# Second opinion of another lane

MERGE AFTER CHANGES (remove rarity pruning and preserve subject words)

The changes are in this worktree. The useful gain is fewer irrelevant notes.
On my larger vault the submitted lane lost six top-three hits, including a school bus fee.
The repair recovered five. It still missed one answer the parent found.

## Paired measurements

I compared b29a5981a, 850015199 and the repaired tree on Python 3.11.14.
Each row counts strict context at limit three. Wrong-only includes any result on an absent topic.

| Measure | Parent | Submitted | Repaired |
|---|---:|---:|---:|
| Author, 456 notes, top three / 120 | 108 | 115 | 113 |
| Author, correct silence / 30 | 16 | 28 | 26 |
| Author, wrong-only / 150 | 23 | 4 | 6 |
| Author, candidates scored | 7,677 | 837 | 3,528 |
| Mine, 40 notes, top three / 40 | 40 | 35 | 39 |
| Mine, 40 notes, correct silence / 20 | 7 | 20 | 20 |
| Mine, 160 notes, first / 40 | 37 | 31 | 38 |
| Mine, 160 notes, top three / 40 | 39 | 33 | 38 |
| Mine, 160 notes, correct silence / 20 | 8 | 20 | 20 |
| Mine, 160 notes, wrong-only / 60 | 12 | 2 | 0 |
| Mine, 160 notes, candidates scored | 437 | 143 | 215 |

I reproduced the author's counts. All 150 repaired rankings agreed with synced Markdown and SQLite.
I wrote 36 Turkish challenges, then 24 more prompts after the repair. Both synthetic vaults used the same 60.
They covered chores, school, pets, names, digressions and absent topics. The larger one added 120 diary entries.
On the later 16 answerable prompts in that vault, hits were 15, 14 and 14 respectively.

## Repairs and checks

- Two rare words about an emergency bag could displace every word of the school fee question.
  I restored ordinary ranking in strict and advisor searches and replaced a test that required a typed miss.
- Cleanup now distinguishes “sunu” from “şunu”, keeps names like Barış Bakar and Ben Soltan,
  and preserves a single topic when the passage tokenizer already ignored the surrounding particles.
- 156 focused tests passed. No private or stale note surfaced. Markdown bytes were unchanged.
  I synced the same vault under the parent, repair and parent again. All 60 original rankings returned on rollback.
  SQLite passed integrity checks at each step.
- The read-only hook projection on 160 notes rendered 37,714 / 26,591 / 28,305 characters across 60 turns.
  I did not measure tokens. In 240 alternating pairs the median saving was 0.5 ms with cleanup enabled.

## Open

Removing “diye” lost a carpet cleaner lookup whose only other match was “halı”.
Keeping it added a false injection on the author's lavender oil question. Lowercase names can still disappear.
An update invalidates fast source checks until sync. Windows, installed hook startup and real dictation remain untested.

## Best next step

Blindly score the parent and repair on a fresh set of naturally dictated, labeled questions from one vault,
tracking each lost answer alongside each avoided injection.
