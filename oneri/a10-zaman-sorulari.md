# Verdict

Turkish users now get short, dated lists of work, open tasks, meetings and decisions, with superseded decisions labeled. Across 120 synthetic questions spanning six months, correct first sources rose from 6 to 120 in both modes and vault file opens fell by 94%. I recommend merging now, with real-client and cross-platform validation still outstanding.

## Measurement

The fixture in `bench/time_questions.py` uses 20 question patterns across July–December 2026.
Each month has a different Thursday as "today", a different project and different names.
One synthetic vault holds 84 Markdown notes and tasks plus 24 rendered receipts, including private references.
Six questions supply a project explicitly. The test module separately checks session references and abstention.
The store returns at most three sources. A complete answer has the exact source order, dates and expected
evidence fragments, plus a visible predecessor's filename and "geçersiz" in all 18 applicable cases.

| Retrieval | Correct first / 120 | Exact order / 120 | Complete / 120 | Median ms / 120 | Vault opens / 120 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Local before | 6 | 0 | 0 | 3106.91 | 8970 |
| Local after | 120 | 120 | 120 | 650.64 | 567 |
| Strict before | 6 | 0 | 0 | 1479.08 | 9108 |
| Strict after | 120 | 120 | 120 | 732.44 | 567 |

Originally, the work, resume and pending examples returned three notes repeating the questions.
The October meeting and scoped decision examples returned nothing.
Each timing is the median of seven warm sweeps of `MemoryStore.context_for` on Python 3.11 with UTC fixed.
The rerun took 79% less time locally and 50% less in strict mode. An earlier run measured 70% and 38%.
Machine load varied. The counts were stable. A separate scoring pass counts Python open calls under the vault.
Sync, interpreter startup, SQLite's internal I/O and model generation are outside these measurements.

Run at the worktree root with the same benchmark for both revisions.

```sh
base=$(mktemp -d /tmp/beyin-time.XXXXXX)
git archive b29a5981a template/.claude/scripts | tar -xf - -C "$base"
export HOME="$base" TMPDIR="$base" BEYIN_V3_NO_SPAWN=1 BEYIN_UPDATES_OFF=1
python3.11 -IB bench/time_questions.py --engine "$base/template/.claude/scripts"
python3.11 -IB bench/time_questions.py --engine "$base/template/.claude/scripts" --strict
python3.11 -IB bench/time_questions.py
python3.11 -IB bench/time_questions.py --strict
```

## Implementation and review

- In `template/.claude/scripts/`, `beyin_v3_time.py` parses Turkish questions, selects relevant event types
  and sorts current evidence newest first. "Geçen hafta" means Monday through Sunday. "Son 7 günde"
  includes today. A month without a year uses the latest such month that has started.
  Explicit dates, journal headings, dated filenames and metadata supply dates. Undated open tasks come last.
- `beyin_v3.py` routes recognized questions and reuses trusted supersession links. A replacement can name
  one separately verified, visible predecessor. Its old body is omitted. Check visibility on both ends.
- `beyin_v3_projections.py` filters receipt dates before the candidate cap, then checks current sources.
  `beyin_v3_passage.py` distinguishes user exclusions from raw passage defaults. Review mixed projects,
  private or changed references, excluded data files and the shared opening receipt reader.
- `beyin_v3_continuity.py`, `beyin_v3_hook_main.py` and `beyin_v3_companion.py` keep handoffs on resume
  and suppress unrelated latest receipts. "Bununla ilgili" needs a project or verified previous evidence.
- `scripts/beyin_v3.py` and `scripts/beyin_entry.py` return timeline metadata and render dated bullets
  with source paths for human output. No migration, write to user notes or added dependency is required.
- Main risks are intent misclassification, free-text meeting cues, and linear scans of indexed records and
  receipt payloads. A changed or oversized receipt may be skipped. A receipt is labeled as an agent claim.

## Verification

All 112 selected tests passed on macOS with Python 3.11. The 14 time tests also passed on 3.12, 3.13 and 3.14.
The two final regression cases failed before their fixes. An excluded CSV could supply a claim and
an impossible date exposed internal date bounds. The latter now prompts for a valid date.

```sh
python3.11 -B tests/v3_time_questions_test.py
python3.11 -B tests/v3_receipt_head_test.py
python3.11 -B tests/v3_continuity_test.py
python3.11 -B tests/v3_recall_deadline_test.py
python3.11 -B tests/v3_strict_context_test.py StrictRetrieveTest
python3.11 -B tests/v3_passage_test.py ConfigAndCacheTest PassageContextTest
python3.11 -B tests/v3_supersedes_gate_test.py StatusGateTest SupersedesReportTest ResolutionOrderTest
python3.11 -B tests/v3_companion_budget_test.py
python3.11 -B tests/v3_cli_context_test.py ContextRefreshTest.test_context_reports_unmatched_terms_without_changing_admission ContextRefreshTest.test_private_only_match_returns_the_same_response_as_no_match
```

## Next steps in priority order

1. **Test unseen Turkish phrasing (S).** Expect fewer false routes and a credible generalization estimate.
   Freeze a separate set of paraphrases, commands containing "açık işler" and ambiguous month names before tuning.
2. **Measure large histories (M).** Expect fewer decoded rows for narrow weeks. Seed 10,000 receipts,
   count payload decodes, then compare a date-range SQLite lookup with the same live visibility checks.
3. **Improve meeting evidence (M).** Expect fewer missed attendees in multi-paragraph notes. Start with
   labeled synthetic meeting minutes where attendees occur after the introduction or across several bullets.

## Tried and rejected

Lexical overlap rewarded notes that repeated the prompt. The first date-aware pass got the first source
right but only 84 full source lists in order. Treating question lines as evidence still admitted distractors.
Dropping those lines fixed the fixture. File modification times were unsuitable because later edits
would move an October meeting into a different month.

## Unchecked

No full suite, Windows or Linux run, real vault, live assistant client, or end-to-end model answer evaluation.
The 120 generated questions reuse patterns. Their scores measure retrieval on this fixture only.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The gain is real, but the author's perfect score depends on phrasing.
The clearest user benefit was getting “15 cm” from a decision instead of its introductory paragraph.

## Evidence

I compared b29a5981a (base), 099802acc (submitted) and the repaired tree on Python 3.11.14.
Each cell gives correct first sources / complete answers. Complete requires the expected source order, dates and facts.

| Synthetic questions | Base | Submitted | Repaired |
| --- | ---: | ---: | ---: |
| Author's 120, either mode | 6 / 0 | 120 / 120 | 120 / 120 |
| My 42, either mode | 0 / 0 | 21 / 21 | 39 / 39 |
| Fresh 20, local | 3 / 0 | 13 / 8 | 15 / 12 |
| Fresh 20, strict | 1 / 0 | 12 / 8 | 14 / 12 |

RAPOR supplies the first row's base and submitted scores. It reports 8,970 local and 9,108 strict vault opens
falling to 567 per mode. I reproduced 567 per mode on the repaired tree.
My first vault held 164 notes/tasks and six receipts. I asked 14 variants each about beekeeping, bikes and a pond.
I used those misses to improve the parser. Three retest misses returned both same-day items in reverse order.
The fresh set used 11 telescope and jam records spanning New Year plus 21 unrelated bills. I did not tune on its 20 questions.

For my 42 questions, median warm sweep times over three runs were 661 → 221 → 50 ms locally and
248 → 140 → 52 ms in strict mode. Vault opens were 5,838 → 2,013 → 90 in both modes.
Strict packed characters rose from 0 to 12,171 to 20,840 as previously empty answers gained evidence.
These measure retrieval only. A few milliseconds per query matter less than finding the right line.
With 800 active tasks, strict “Açık işler neler?” still opened all 800 files and took 32 → 80 → 64 ms for a limit of three.

## Repairs and checks

- Six of ten control prompts triggered timelines, hiding an exact page match during an edit. Now zero do.
- Added Turkish verb, singular decision and polite request forms. Trailing dates and references still work.
- Kept question-shaped notes in note lists, preferred explicit decisions and filtered plans and canceled attendance lists.
  A later meeting in the same note can still qualify on its own evidence.
- All 68 focused tests passed, including the new regressions. Private notes and their claims stayed hidden in my probes.
  A base → repaired → base sync preserved all four source hashes, including CRLF input, and the old reader still worked.

## Open

“Geçen sene” and “hangi görevleri tamamladık” still missed. Two fresh questions found the meeting file but omitted
the attendees on the next line. Receipt searches still scan history. Windows and live client latency remain untested.

## Best next step

Select an explicit attendee line from the same dated meeting section and test it beside a canceled meeting.
