# Verdict

When Beyin detects a change between two notes in a prompt, it shows the newer fact first and lets Turkish users confirm either version with one word.
On the synthetic development sets, the auditor caught 116 of 120 changes, up from zero, with no false alarms on 120 near misses.
I recommend merging now as an advisory feature, with a measured rendering cost of about 0.47 ms extra per two-note prompt.

## Measurement

I compared release candidate `b29a5981a` with the driver’s commit `61b08a158` on Python 3.11.14.
Each pair has its own synthetic vault with dates 2025-02-10 and 2025-05-20.
Audit hits count only status contradictions and fact changes, with the replacement direction checked separately.
The prompt experiment deliberately supplies both records in stale-first order to isolate the final projection.
It does not measure retrieval recall, a live model's answers, startup, sync or the cost of saving a choice.

| Result | Before | After |
| --- | ---: | ---: |
| Main set, correctly directed audit findings | 0/100 | 100/100 |
| Conversational challenge, correctly directed findings | 0/20 | 16/20 |
| False alarms across both sets | 0/120 | 0/120 |
| Newer source first in stale-first prompts | 0/120 | 116/120 |
| Compatible pairs reordered | 0/120 | 0/120 |
| Audit Markdown reads and bytes | 480 / 37,642 | 480 / 37,642 |
| Overlap comparisons, both sets | 56 | 56 |
| Prompt records delivered, both sets | 480 | 480 |
| Audit median, 200 main pairs | 201.078 ms | 302.033 ms |
| Prompt projection median, 200 main pairs | 25.539 ms | 118.673 ms |
| Audit median, 40 challenge pairs | 26.613 ms | 85.258 ms |
| Prompt projection median, 40 challenge pairs | 4.452 ms | 23.071 ms |

Each timing is the median of nine warmed sweeps on a shared machine. Counting reads was a separate pass.
The main set added 0.47 ms per two-record prompt and 0.50 ms per two-note audit. This is a quality gain with a latency cost.
Both sets are development data. A separate author wrote the challenge blind. Initially it scored only 3/20 changes
and 0/20 false alarms. I then extended parsing for multiword states, date values, schedules and explicit switches.
The revised 16/20 score is in-sample. The remaining misses are H010, H011, H026 and H035.
These involve tracking tasks in a tool, stopping a weekly publication, abandoning a storage destination
and moving a screening to a different venue. The grammar could not reliably link the paraphrases.

From the worktree root, with Python 3.11 on PATH, repeat using

```sh
work=$(mktemp -d /tmp/beyin-facts.XXXXXX)
export HOME="$work" TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
git archive b29a5981a template/.claude/scripts | tar -x -C "$work"
python3.11 -B bench/knowledge_changes.py --runtime "$work/template/.claude/scripts"
python3.11 -B bench/knowledge_changes.py
python3.11 -B tests/v3_fact_changes_test.py
```

## Verification

All 19 tests in `v3_fact_changes_test` passed on Python 3.11, 3.12, 3.13 and 3.14.
Python 3.11 also passed 66 audit tests, 37 usage/feedback tests, 16 context packing tests and all
30 tests across the supersedes cycle, gate and diagnostics modules.
Python 3.14 passed all 40 CLI context tests and 54 prompt signature tests, with three skipped on this host.
Six focused `v3_hook_test` cases passed on 3.14. I limited this module to prompt delivery, client parity,
opt-out and synthetic inputs to respect the two-minute and two-process caps.
The integration tests use a synthetic vault and real hook subprocesses with background workers disabled.
They cover both choices, expiry, delivery replay, changed revisions, project boundaries, private and stale
sources, citation order, prompt clipping and byte-identical Markdown after confirmation.

## Implementation and review

- Under `template/.claude/scripts/`, `beyin_v3_changes.py` groups exact subjects, fields, roles, units and project scopes.
  Inline dates take precedence over note dates. Without complete dates a unique change cue can establish order.
  Tied dates, mixed assertions, incompatible scopes, examples and questions are reasons to abstain.
- `beyin_v3_audit.py` extracts claims during its existing scan, bypassing the five-shared-word gate for this feature.
  `beyin_v3.py` exposes resolved edges to reuse the existing ambiguity and cycle checks. Body links are advisory.
  Trusted frontmatter supersession still removes the old note before delivery. Its hidden target is never added back.
- `beyin_v3_hook_main.py` and `scripts/beyin_v3.py` compare already delivered records. Review the alignment of citations,
  scores and excerpts after ordering, and the budget check before adding a question. `scripts/beyin_entry.py` shows both paths.
- `beyin_v3_usage.py` stores a digest of both exact versions and the field in the existing local usage database.
  Only the successful insert prompts. The next same-session, same-client reply within 30 minutes can be
  `yenisi` or `eskisi`. No note content or prompt is stored by the new table. No Markdown is changed.
  A changed source gets a new digest. The bounded history retains up to 2,000 questions.
- `docs/v3/QUICKSTART.md` explains the interaction. `tests/fixtures/knowledge_*.json` supply the benchmark and tests.

## Next steps by value

1. **M** Improve confidence in generalization. Freeze the rules and label another 100 unseen pairs, especially
   multi-clause reversals and conditional language. Report precision before changing the parser.
2. **M** Recover some of the four missed changes. Start with paired tests for locative tool use and an explicit
   cancellation with the same object, plus different-role negatives. Avoid guessing across unrelated roles.
3. **S** Reduce the measured projection overhead. Profile a warmed five-record turn and skip parsing plain lines
   without any supported predicate or field marker, then demand identical outputs on both fixtures.

## Rejected approaches

The old lexical overlap gate missed all labeled changes. Lowering it cannot establish a shared subject or direction.
I rejected modification times because checkout and sync can rewrite them. I also rejected automatically archiving
an entire note when one field changes, since other claims can still be valid.

## Not checked

No full suite, personal vault, live agent conversations, network services, Windows or Linux hosts.
The prompt feature needs both sources to survive retrieval and clipping. A one-result search cannot show a comparison.
No guarantee that a client relays the question verbatim. The CLI is read-only with respect to decisions.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted lane raised seven false alarms and could apply a replayed answer to a later question.

## Independent check

I compared b29a5981a, the submitted code at dce740d30 and the repairs on Python 3.11.14.
I wrote 24 changes and 24 compatible pairs in Turkish before testing. Each vault had the pair,
three unrelated notes and a private copy with a unique marker. Dates were 2024-03-19 and 2025-01-24.
The forced projection placed the older note first and the newer fourth. Strict search used a natural topic query.

| Measure | Author's sets, before → lane | My baseline | Submitted | Repaired |
| --- | --- | ---: | ---: | ---: |
| Correctly directed audit findings | 0 → 116/120 | 0/24 | 16/24 | 16/24 |
| Audit false alarms | 0 → 0/120 | 0/24 | 7/24 | 0/24 |
| Newer first in forced projection | 0 → 116/120 | 0/24 | 16/24 | 16/24 |
| Compatible pairs reordered | 0 → 0/120 | 0/24 | 7/24 | 0/24 |
| Newer first after strict search | Unmeasured | 10/24 | 18/24 | 18/24 |
| Projection ms per prompt | 0.13 → 0.59 | 0.120 | 0.271 | 0.266 |
| Audit ms per vault | 1.01 → 1.51 | 0.501 | 0.620 | 0.657 |

My timings are medians of three runs of seven warm sweeps. The author timed two notes.
All 240 forced records survived with matching citations. Each flagged prompt added about 201 characters
plus 143 if the hook asked for a choice. No private marker or private path appeared in audit or search.
Users got the newer source first on eight more searches. Both notes reached all 24 searches.
These are source ordering measurements. No live agent answered the questions.

## Repairs

- Kept the title and heading chain for all claims. Two libraries can have different reading-room hours.
  Removed the special qualifier list and corrected a test that assumed mismatched sections could be combined.
- Skipped clipped body text after a lost “Taslak” heading promoted a draft. Intact structured facts still qualify.
- Preserved existing status contradictions ahead of price changes even with a one-result limit.
- Expired earlier questions on distinct turns, including tied timestamps and feedback hints.
  Replayed replies cannot confirm the next revision. Uppercase “YENİSİ” works and public queries omit local choices.

All 24 fact-change, 66 audit and 37 feedback tests passed. I reproduced 116/120 and 0/120 on the author's sets.
An old → repaired → old → repaired run preserved both Markdown files, usable counters and the local choice.

## Limits and next step

The 48 pairs now inform the repairs. Misses included “410 liraya çıktı” and meeting-time changes.
In a separate 72-note vault, newer-first searches went from 4/12 to 12/12 submitted and 8/12 repaired.
Four long pairs lost promotion because only excerpts arrived. Distinct revision titles also cost four audit hits
(0/12 baseline, 12/12 submitted, 8/12 repaired). Windows remains untested.

Next, carry verified heading and draft context into passage retrieval and retest those four long pairs alongside clipped drafts.
