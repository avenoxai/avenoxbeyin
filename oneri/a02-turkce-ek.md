# Verdict

For Turkish users searching inflected nouns, model versions and coding verbs, strict passage search ranked the right note first on 38 of 38 synthetic questions, up from 19.
On 3,007 synthetic pairs, strict search terms matched 90.1% of positives, up from 78.9%, and false joins fell from 29 to 7.
I recommend merging for accuracy, with no claim of faster searches.

## Measurements

I compared release candidate `b29a5981a` with the finished worktree on macOS using CPython 3.11.
The generator inflects 147 nouns forward and supplies separate name, verb and contrast groups.
I inspected samples across every family, including başlığımda, şehrimi, renkleriyle, Codex’in, kontrol ettiğimiz and sorunlardan versus soru.
These are targeted examples used during development. They give no estimate of how often each form occurs in real prompts.

| Measure | Before | After |
| --- | ---: | ---: |
| Equal raw token sets, 2,517 positives | 1,870 (74.29%) | 2,269 (90.15%) |
| Equal raw token sets, 490 negatives | 7 | 7 |
| Equal nonempty strict query term sets, positives | 1,987 | 2,269 |
| Equal nonempty strict query term sets, negatives | 29 | 7 |
| Softening, vowel loss, first-person forms | 138/168, 112/154, 182/294 | 167/168, 152/154, 248/294 |
| Plural chains, vowel buffers | 588/588, 89/102 | 588/588, 89/102 |
| Code loans, compound verbs | 0/60, 0/72 | 60/60, 72/72 |
| Passage top one, unwanted deliveries on silent controls | 19/38, 2/21 | 38/38, 0/21 |
| Whole-note fallback, same metrics | 18/38, 2/21 | 37/38, 0/21 |
| Stem calls, suffix comparisons per pair batch | 6,785, 37,201 | 6,339, 9,399 |
| Passage SQL statements, delivered records per vault batch | 415, 23 | 494, 38 |
| Fallback SQL statements, delivered records | 59, 22 | 59, 37 |

The existing strict path already handled 95/95 names. All 22 avoided strict false joins involved model versions.
The pair metric tests equality in isolation. Actual retrieval can also use second stems, frequency and ranking.
The vault held 38 targets, 38 distractors and one private note with overlapping terms. Neither path delivered private text.
The fallback still missed the aquarium question about camının. Both versions preserved the distinction between requests and completed actions, missing all 57 bare infinitive stress pairs.

Each timing is the median of seven batches in milliseconds. Each pair batch starts with an empty stem cache.
Each vault batch runs all 59 prompts with a warm index. SQL tracing and suffix counting run outside the timers.

| Batch | Baseline first | Candidate second | Candidate first | Baseline second |
| --- | ---: | ---: | ---: | ---: |
| 3,007 pairs | 11.26 | 16.67 | 17.58 | 19.81 |
| Passage search | 307.4 | 698.8 | 1,326.7 | 1,549.2 |
| Whole-note search | 358.4 | 841.2 | 1,164.8 | 1,262.4 |

The timing winner flipped when I reversed the order. The shared machine was noisy.
Suffix comparisons fell 75%, but serving more answers used 79 additional SQL statements per passage batch. A latency gain is unproven.

### Reproduce from the repository root

```sh
d=$(mktemp -d /tmp/beyin-tr.XXXXXXXX)
export TMPDIR="$d" HOME="$d"
git show b29a5981a:template/.claude/scripts/beyin_v3.py > "$d/beyin_v3.py"
git show b29a5981a:template/.claude/scripts/beyin_v3_passage.py > "$d/beyin_v3_passage.py"
python3.11 -I -B bench/turkish_morphology.py --runtime "$d"
python3.11 -I -B bench/turkish_morphology.py
python3.11 -I -B tests/v3_turkish_test.py
python3.11 -I -B -c 'import sys, unittest; sys.path[:0]=[".", "tests"]; unittest.main(module=None, argv=["test", "tests.v3_passage_test"])'
```

Repeat the two benchmark commands in reverse order for the last two columns. Add `--detail` to show missed pairs and questions.
The baseline loads both old modules with the unchanged adjacent helpers.
All 77 Turkish tests and 54 passage tests passed, as did the focused explicit-query, particle, identifier and short-digit modules.

## Implementation and review

- `template/.claude/scripts/beyin_v3.py` keeps the existing Unicode fold and one-stem scoring. Two-letter suffix buckets preserve rule order. Rounded possessives use the last vowel. A small table restores harmonic inner forms before generic stripping can misread kilide as kili + de.
- The search tokenizer recognizes attached cases, version numbers after listed names, coding loans and positive compound auxiliaries. Coverage uses the same normalization. Review the vocabulary choices and the treatment of shared etmek, especially when the remaining noun is generic.
- `template/.claude/scripts/beyin_v3_passage.py` changes the tokenizer probe so a stale passage index rebuilds. Whole-note counts already depend on the core file hash. The ordinary SQLite postings tables do not use FTS5. No Markdown, record schema, eligibility or visibility rules changed.
- `tests/v3_turkish_test.py` covers the changed behavior. `bench/turkish_pairs.py` and `bench/turkish_morphology.py` contain the reproducible labels, vault and counters.

## Next steps by value

1. **Short roots (M).** Recover part of the 84 remaining case misses. First compare cam, ses and yol against ambiguous forms in both directions using only eligible records for frequency evidence.
2. **Accent collisions (M).** Reduce the seven remaining false joins. First test a marked-spelling tie-break for göl/gol and yaş/yas while retaining ASCII keyboard recall.
3. **Latency (S).** Determine how much extra work comes from serving more answers. First time the unchanged-hit subset separately and count passage posting reads per query.

## Tried and rejected

Counting etmek as independent evidence returned a package inspection for a delivery question. The final tokenizer removes that vote after a recognized head.
Unrestricted consonant changes and shorter stem floors risk merging card/cart, kod/kot or göl/Golden. I kept the restricted alternations and existing short-root fallback.

## Not checked

No real vaults, network, models, full suite, Windows or Linux runs. I did not measure large-vault rebuild time, cold hook startup or generated answer quality. The lists cover common examples and leave unseen loans, models and ambiguous forms unresolved.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted lane alone more than doubled unwanted answers on my controls.
Against the baseline, the repair found eight more answers and lost one. A user asking about “Sahil kiramı” now finds “Sahil kira”, and “Kontrol ettim” no longer brings back “Kontrol etmedim”.

## Measurements

I reran the author's labels and wrote a separate synthetic set. Columns compare b29a5981a, a7453c331 and the reviewed tree on CPython 3.11.14.

| Strict search | Baseline | Submitted | Repaired |
| --- | --- | --- | --- |
| Author, passage first hits | 19/38 | 38/38 | 37/38 |
| Mine, passage first hits | 23/32 | 26/32 | 30/32 |
| Author, whole-note first hits | 18/38 | 37/38 | 36/38 |
| Mine, whole-note first hits | 21/32 | 24/32 | 28/32 |
| Author, unwanted answers on either path | 2/21 | 0/21 | 0/21 |
| Mine, unwanted answers on either path | 4/24 | 9/24 | 0/24 |
| Author, equal positive term sets | 1,987/2,517 | 2,269/2,517 | 2,197/2,517 |
| Mine, equal positive term sets | 72/128 | 118/128 | 122/128 |
| Author, false joins | 29/490 | 7/490 | 7/490 |
| Mine, false joins | 9/38 | 9/38 | 3/38 |
| Mine, passage records / text characters | 32 / 986 | 41 / 1,270 | 31 / 990 |

My 82-note vault had 32 target/sibling pairs, 16 extra distractors and two private notes. Adding 118 unrelated notes left the results unchanged.
Questions covered home, travel, chores, coding and adjacent versions. Controls stressed negation and unrelated actions. These targeted rates cannot predict everyday frequency or model token cost.

On 18 prompts returning identical records, median warm passage batches took 98.8 / 95.3 / 91.7 ms across six runs in both orders. Order mattered more than the apparent speedup.
RAPOR reports 415 → 494 SQL statements on 59 prompts. Its baseline omits adjacent `beyin_v3_sync.py`, skipping one metadata check per prompt. Including that file in all three runs gave 474 / 494 / 493.

## Repairs and checks

- Removed the broad auxiliary rewrite. It broke “Kararı verdik mi?” against “Karar verdik” and made unrelated actions share a vote. Strict search now ignores “etmek” only with at least two other terms. A short “test etmek” still needs both words.
- Separated “denge” from “denk” while keeping “dengi” with “denk”. Updated the passage cache probe.
- Replaced tests that required the rewrite or copied implementation details with retrieval regressions and a stale-index rebuild test. The cache fixture now keeps the Unicode version constant.
- The tradeoff is 72 fewer exact compound pairs on the author's set and one missed question, “Ödeme yapmak gerekiyor mu?”.
- All 169 focused tests passed. Upgrade, rollback and re-upgrade preserved Markdown bytes, including CRLF, decomposed Turkish and emoji. No private text appeared, including after a visibility change. I did not run Windows or the full suite.

## Open

“Mercan resmimi” lost a baseline hit on “Mercan resmi” because “resmi” can also mean official. “Python 3.13” missed 3.13.2.
In extra probes “Sonnet 4.2 maliyeti” returned a 4.1 note on the two shared words. Likewise, two matching nouns can still outweigh a negated verb.

## Best next step

Test a rule that excludes conflicting versions of the same named model, using neighboring versions with identical descriptions and explicit expectations for patch releases.
