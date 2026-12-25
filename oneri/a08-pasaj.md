# Verdict

For people asking about long, multi-topic notes, the hook now sends the matching sentences and nearby conditions with fewer repeated facts.
At the default 5,000-character budget, the answer appeared in 64 of 64 synthetic prompts, up from 61, and estimated tokens per answer fell 62% from 882 to 339.
I recommend merging for ordinary notes, with the existing behavior retained for private queries and opt-in session deduplication.

## Measurement

Run from the worktree root with Python 3.11 and a POSIX shell.

```sh
d=$(mktemp -d /tmp/pasaj.XXXXXXXX)
git show b29a5981a22f:template/.claude/scripts/beyin_v3_passage.py > "$d/before.py"
HOME="$d" TMPDIR="$d" python3.11 -I -B bench/passage_delivery.py --baseline "$d/before.py" --repeat 7
```

The harness syncs four temporary vaults of 20 Markdown notes each. Indexed bodies are
2,000, 5,000, 10,000 or 20,000 characters. Each vault gets the same 15 Turkish questions
and one English question, covering prose, tables, identifiers, inflections, copied facts,
competing notes, headings, adjacent paragraphs and a price with a later exception.
Each hit requires the complete labeled answer in a record's text in the final Claude
prompt JSON. The test also checks that the delivered projection matches that JSON.

| Character budget | Hits out of 64 | Estimated tokens per hit | Total estimated tokens | Total UTF-8 bytes | Median ms/query |
|---|---|---|---|---|---|
| 1,000 | 21 → 64 | 1,079.4 → 300.1 | 22,667 → 19,207 | 59,522 → 47,229 | 3.229 → 2.955 |
| 2,000 | 60 → 64 | 639.0 → 338.6 | 38,340 → 21,672 | 112,026 → 53,399 | 2.741 → 2.675 |
| 5,000 | 61 → 64 | 881.9 → 338.6 | 53,796 → 21,672 | 162,696 → 53,399 | 3.716 → 3.654 |

The offline estimate counts each punctuation mark and each four-byte chunk of a word,
rounding up per word. It covers the entire hook text including header, JSON and citations.
Cost per hit divides all sends, including misses, by successful prompts. Total estimated
tokens fell 60% at 5,000 and 43% at 2,000. At 1,000 they fell only 15% as many more answers fit.

Per budget, duplicate copies of labeled answers fell from four to zero. The old path
called split_blocks 96 times on 888,000 characters. The new path used cached offsets,
with zero splits and 387 passage-tokenizer calls on 17,193 characters, up from zero such
calls. These count different operations. Repeated filler benefits the per-query cache.
Timing alternates versions over seven warm 64-query batches, excluding sync, cold build,
instrumentation and process startup. Timing varied across runs. No reliable speedup claimed.

## Implementation and review

- `template/.claude/scripts/beyin_v3_passage.py` keeps admission and source ranking intact.
  For ordinary notes over 1,800 characters it scores sentences and rows inside the top
  two blocks by query-term rarity. The best body hit can outrank a title-only match.
  A compact heading path and short follow-ons share the 150-character reservation.
  The packer spends remaining space on second hits, then neighbouring context in rank order.
- Exact duplicates require matching project, status, heading and expanded text. Records
  with structured facts are exempt. Review duplicate suppression under very tight budgets.
  An earlier source can fit while its optional second passage drops during a later repack.
  Distant qualifications and paraphrased duplicates remain hard for lexical windows.
- Review source offsets, heading boundaries and the last evidence variant. The advisor
  retains its original card. Chat traces, tasks, private-audience retrieval, literal-name
  fallback and session deduplication keep their previous selection rules. No index migration.
- `bench/passage_delivery.py` measures the two paths. `tests/v3_passage_focus_test.py`
  covers clipping, sharing, neighbours, duplicate facts, privacy and evidence.
  All 11 new tests passed on Python 3.11, 3.12, 3.13 and 3.14. Repeat with
  `python3.11 -B -m unittest discover -s tests -p v3_passage_focus_test.py`.
  On 3.11, passage (54), extensions (7), continuity evidence (4), advisor evidence
  integration (7) and passage index SameNotesTest (13) also passed individually.

## Next steps by value

1. **Protect optional duplicate evidence (M).** Reduce misses during final repacking.
   Start with a copied second passage that fits at lookup and drops beside a long hook
   header. Compare actual delivered ranges before suppressing the other copy.
2. **Broaden the evaluation (S).** Quantify how often distant conditions get lost.
   Add unseen synthetic questions with unique filler and label both a rule and its exception.
3. **Support session deduplication (M).** Extend the savings to opted-in users.
   First replay two queries for the same revision using overlapping source ranges
   as the identity instead of the current leading-text fingerprint.

## Tried and rejected

Whole-section expansion spent spare room on unrelated text and missed answers when
the section did not fit. Keeping just one following sentence lost the student exemption
in all four sizes. Keeping complete short follow-ons within the reservation fixed it.
Dropping entire duplicate sources also lost distinct stock information, so comparison
now happens per passage. Separate timing runs were too noisy to compare fairly.

## Not checked

No full suite, personal data, network, provider tokenizer, model answers, Windows or Linux
runs. These measurements establish sentence presence on synthetic notes. Real-world
accuracy, cold-hook latency and provider billing remain unmeasured.


# Second opinion of another lane

MERGE AFTER CHANGES (preserve intact paragraphs and remove cross-source deduplication)

The submitted lane dropped a summer fire ban and a required permission letter
despite spare room. It also hid one of two branches quoting the same price.

## Results

Cells show hits out of 64 and the author's whole-prompt token estimate per hit, misses included.
Before is b29a5981a, two commits back. Submitted is 7d937d30f. Fixed includes my edits.

| Questions | Budget | Before | Submitted | Fixed |
| --- | ---: | ---: | ---: | ---: |
| Author | 5,000 | 61 / 881.9 | 64 / 338.6 | 64 / 552.7 |
| Mine | 5,000 | 64 / 840.4 | 48 / 385.5 | 64 / 480.2 |
| Author | 1,000 | 21 / 1,079.4 | 64 / 300.1 | 64 / 327.0 |
| Mine | 1,000 | 46 / 517.3 | 48 / 372.4 | 64 / 345.5 |

I reproduced the author's hit and token counts. That benchmark accepts one labeled
phrase in any record. I measured all three versions on four new 20-note vaults
with 2,400, 3,700, 7,200 and 14,200 character targets and varied numbered prose.
Each got 15 Turkish questions and one English question about ferries, camping,
rentals and other new topics. Half required both a rule and its qualification in
the correct source in the final Claude JSON. Submitted lost 16 of those 32 pairs.

At 5,000 the fix saved 43% of estimated tokens on my prompts (53,785 to 30,731)
with the same complete answers. At 1,000 it delivered 18 more complete answers.
Warm median ms/query over five alternating batches went 3.66 → 3.53 → 3.11 at
5,000 and 2.98 → 3.02 → 3.58 at 1,000. Users are unlikely to feel that difference.

Local replay from this worktree while the temporary files exist
```sh
d=/tmp/avenox-review.BpfC2o
HOME="$d" TMPDIR="$d" python3.11 -I -B "$d/review.py" fixed
HOME="$d" TMPDIR="$d" python3.11 -I -B "$d/stress.py"
```

## Repairs and checks

- Kept heading-only lists and whole matching paragraphs when they fit.
- Removed cross-source suppression. Equal wording can carry different titles,
  and a second passage can disappear during repacking. Four repeated answers
  return on the author's set. Tests now require each branch's evidence.
- 99 targeted tests passed on Python 3.11.14. The new tests check the hook JSON.
  No private marker appeared on internal runs. Private-audience and opt-in dedupe
  comparisons each matched the old output on 32/32 prompts. Old and new readers
  reused the same index in both directions and left the Markdown byte-identical.

## Open

In a separate 14-question camping test I moved an exception 0–360 characters
before or after a price among competing notes. Complete pairs went 14 → 3 → 14
at 5,000 but 10 → 3 → 7 at 1,000. Five of the seven remaining misses preceded
the price. A third excerpt size recovered two but added 1,182 estimated tokens
across my 64 tight prompts, so I left it out. Overlapping windows can still omit
conditions. Windows, cold startup, model answers and billed tokens remain untested.

**Next step** — Fit earlier sentences to the remaining 1,000-character budget.
Aim for at least 10/14 complete pairs while keeping all 14 prices.
