# Verdict

Turkish users of explicit note search get the right note first on 264 of 300 damaged questions, up from 160, while false expansions on 300 clean questions fall from 39 to 8.
At 5,000 notes the median candidate search drops from 22.03 ms to 0.05 ms with zero additional index bytes, though full retrieval shows no consistent speedup.
Merge the non-strict search change now and keep automatic hook context exact.

## What I measured

Python 3.11.14, macOS, synthetic data only, release candidate b29a5981a22f2de6767c211796bf9a8ff88cdf76.
Run from this checkout, one command at a time. The baseline file is an unmodified copy of the runtime.

```sh
d=$(mktemp -d /tmp/beyin-repair.XXXXXXXX)
export TMPDIR="$d" HOME="$d" PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0
git show b29a5981a22f2de6767c211796bf9a8ff88cdf76:template/.claude/scripts/beyin_v3.py > "$d/before.py"
python3.11 bench/query_repairs.py --base "$d/before.py" --quality
python3.11 bench/query_repairs.py --base "$d/before.py" --size 300
python3.11 bench/query_repairs.py --base "$d/before.py" --size 5000
python3.11 -m unittest tests.v3_typo_tolerance_test
```

The 300-note pool combines both Turkish fixtures (180 records) and 120 topic notes.
Quality uses explicit retrieval with one verified immutable pool per arm, normal scoring and packing, and five slots.
All 600 questions are distinct. Damage affects the longest word or accents of 100 fixture questions and 200 short topic queries.
Clean controls comprise 116 fixture questions excluding noisy_input, 120 literal topics and 64 other words.
An expansion on clean input counts as false even if ambiguous or omitted from the delivered output.

| Metric | Before | After |
| --- | ---: | ---: |
| Damaged recall@1 | 160/300 (53.3%) | 264/300 (88.0%) |
| Damaged recall@5 | 186/300 (62.0%) | 288/300 (96.0%) |
| Clean questions with any added guess | 39/300 | 8/300 |
| Clean questions with a displayed correction | 12/300 | 3/300 |
| Labelled clean hits at 1 / 5 | 212 / 235 of 236 | 212 / 235 of 236 |

Top-one hits by damage, before → after. Missing spaces 0 → 40/40, extra spaces 0 → 39/40,
spoken names 3 → 25/30, versions 5 → 7/10, swaps 52 → 53/60, deletions 53 → 53/60,
ASCII 35 → 35/40 and substitutions 12 → 12/20. Existing Turkish folding already covers the ASCII cases.
The largest gains are on purpose-built spacing and speech examples. These development figures do not predict production prevalence.

### Cost

Seven warm calls per arm per query, alternating order. Times are wall-clock medians in milliseconds.
Full calls include SQLite, eligibility and source freshness. The larger pool adds four seeded random words per filler note.

| Notes | Exact KDB Gemini | Damaged Kedebeyi gemni | Candidate work only | SQLite bytes each | Token cache bytes each |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 300 | 38.965 → 38.397 | 46.828 → 46.211 | 1.5143 → 0.0312 | 335872 | 61058 |
| 5000 | 776.842 → 916.767 | 725.156 → 729.509 | 22.0313 → 0.0465 | 3993600 | 946856 |

The damaged call moved by −0.62 ms and +4.35 ms overall. Shared-machine noise dwarfs the helper time.
Candidate timers cover the two old difflib calls versus one new repair call, excluding the common vocabulary union and ranking.
The old calls visited 2,842 / 40,446 vocabulary entries. The new call made 88 set probes at either size.
Both exact queries made zero repair calls. No new SQL, file reads or persisted dictionary. The engine still verifies every eligible source.

## Implementation and review

- `template/.claude/scripts/beyin_v3.py` probes missing, extra and moved letters and up to two Turkish sound changes against eligible stems. It reads “Kedebeyi” as ke-de-be-yi (KDB).
- A merged query can match a literal pair in a title or body. A spoken digit needs an adjacent name. An already known “altı” stays literal, even for Opus. A split name can use an indexed joined spelling.
- Review the temporary phrase counts, ambiguity weights, clipped diagnostics and scope of the vocabulary after freshness, project, trust, status and audience filtering. Only local query counts change. The existing runtime hash invalidates the old count cache once.
- `tests/v3_typo_tolerance_test.py` covers correctness, isolation and bounded lookups. `bench/query_repairs.py` reproduces the comparison. `docs/v3/RUNTIME.md` explains the behavior in Turkish.

## Next steps in value order

1. **M** Improve the five remaining spoken misses. Collect independently authored synthetic readings for unseen brands and competing Turkish words, freeze the labels, then test a broader sound model against the clean rate.
2. **M** Recover edits that change stemming, including Nevşehir and çamaşır. Compare unstemmed candidates from eligible titles against the six missed single-topic deletion/swap examples and add negative pairs first.
3. **L** Reduce full retrieval latency. Profile source verification and ranking separately on the same 5,000 records, then evaluate reusing existing source signatures with mandatory revalidation before delivery.

## Tried and rejected

An unrestricted first pass produced 259/300 damaged top-one hits but expanded 38/300 clean questions.
Protecting the ends of inflected stems and short words alongside exact clues avoided guesses such as kime → Ekim.
I kept substitutions opt-in via near-name because a single letter can distinguish kural from kurul.
A persisted global vocabulary would duplicate data and require invalidation and audience partitioning.

## Not checked

No personal vault, live speech, full suite, other operating systems, release packaging, cold-start timing or 5,000-note quality sweep.
The synthetic controls still include errors such as orman → roman. The unchanged aggregate clean recall does not prove identical ordering.
