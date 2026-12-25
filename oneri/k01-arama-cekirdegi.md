b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** The 164-line experimental core found the right note in the first three results for 95.3% of answerable questions, compared with 74.6% for today's strict retrieval and 85.8% for explicit retrieval. It delivered substantially less irrelevant text and answered warm queries in about one millisecond. I would keep it experimental until persistent indexing, invalidation and production retrieval policies are solved.

## Measurements

Linux, Python 3.12.14, SQLite FTS5. Synthetic corpus with 800 Markdown notes, including 25 private notes, and 1,000 distinct questions across eight equally sized categories.

```bash
python3 tests/compare_passages.py
python3 -m unittest discover -s tests -p v3_passage_search_test.py
```

| Metric | Current strict | Current explicit | New FTS |
|---|---:|---:|---:|
| Correct note in top 3 / 875 | 653 | 751 | **834** |
| Correct excerpt containing answer / 875 | 653 | 751 | **834** |
| Unwanted notes delivered | 1,521 | 4,210 | **0** |
| Correct silence / 125 | 125 | 0 | **125** |
| Estimated tokens/question | 507.7 | 691.2 | **149.0** |
| Mean warm ms | 108.56 | 139.70 | **1.07** |
| P95 warm ms | 138.99 | 181.40 | **1.81** |
| Setup and first query ms | 573 | **207** | 578 |

Correct top-three results by category, each out of 125.

| Question | Strict | Explicit | FTS |
|---|---:|---:|---:|
| Title | 125 | 125 | 125 |
| Turkish without accents | 125 | 125 | 125 |
| Turkish suffixes | 124 | 125 | 125 |
| Evidence inside note | 100 | 60 | 125 |
| Error identifier | 125 | 125 | 125 |
| Conversational | 53 | **125** | 84 |
| Typographical error | 1 | 66 | 125 |
| Expected silence | 125 | 0 | 125 |

The comparison calls the existing `MemoryStore.context_for` with the hook's strict flag or the CLI's explicit and term-dictionary flags. All three arms use the existing renderer and a 5,000-character budget.

Tokens are estimated as rendered characters divided by four, rounded up. Unwanted notes are delivered IDs other than the single labelled target. Timing excludes common ingestion, process startup, synchronization, continuity and other hook work.

**Important limitation.** The warm speedup includes avoiding the current full-catalog eligibility work on every query. The prototype holds an in-memory snapshot and revalidates selected rows and files. A new process rebuilding it for each prompt would pay approximately 578 ms here.

The corpus deliberately shares project names, topics and background paragraphs. Each answer contains a distinctive code. This favors rarity-based excerpt selection. The generated questions also have regular title and typo patterns. I used synthetic results during development, so this is not an independent generalization test. Zero unwanted notes should not be extrapolated to real vaults.

## Implementation and risk

- New standalone `extras/passage_search.py`. No production behavior changed.
- FTS5 indexes overlapping original passages, folded titles, words and possible Turkish stems.
- One scoring function prioritizes complete title matches, contiguous phrases, passage coverage and then vocabulary rarity.
- A narrowly scoped title fallback handles conversational questions and one spelling edit with an unchanged anchor word.
- Private notes are excluded before indexing and by the SQL visibility predicate. Selected catalog records and source files are rechecked before delivery.
- The existing eligibility checks and context packer are reused. The new module does not import either existing ranking implementation.
- Principal risks are stale snapshots, overly aggressive suffix equivalence, ambiguous spelling corrections and losing relevant secondary notes when only the highest evidence tier survives.
- All 11 new tests passed on Python 3.12 and 3.13. The patch passed `git diff --check` and `git apply --check` in a clean detached worktree at FETCH_HEAD.

## Next steps, in order of value

1. **Persistent incremental FTS index — L.** Potentially retain most of the warm latency gain across fresh hook processes. First implement transactional indexing alongside existing record changes, including deletion and visibility changes.
2. **Independent relevance evaluation — M.** Establish whether the measured recall and noise improvements survive more realistic queries. First freeze a second synthetic corpus with competing answers, paraphrases, contradictory dates and absent facts about known projects.
3. **Conversational retrieval — M.** Up to 41 additional answers on this corpus. First evaluate ordered, nonadjacent title matches against the missing conversational cases and negative controls.
4. **Production compatibility — L.** Preserve existing safety and retrieval contracts. First run both engines against the same project, supersession, trust, exclusion, deadline and source-change fixtures.

I rejected unconditional fuzzy search because it can turn unknown identifiers into plausible wrong answers. I also rejected replacing the hook immediately because the measured warm result depends on snapshot reuse.

I did not verify Windows, macOS, Python 3.11 or 3.14, SQLite builds without FTS5, the entire repository suite, concurrent mutation, large vaults, memory consumption or end-to-end hook startup. No real user notes were used.

# PATCH

