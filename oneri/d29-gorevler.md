# Verdict

Users can confirm completed work from linked receipts, and unchanged stale tasks stop repeating in session openings.
In a synthetic six-week replay, accepting all 24 proposals cut finished tasks still listed as open from 30 to 6 (80%) and left all 18 unfinished tasks open.
I recommend merging with confirmation required, despite an extra 71 ms for the 42-receipt review in the latest run.

## Evidence

I compared the parent `b29a5981a` with the driver’s commit `be423cec8` using the same Python 3.11 replay.
Each of six weekly cohorts contained eight dated tasks. Four finished with an explicit claim,
one finished with ambiguous prose, two had misleading receipts, and one had no receipt.
Controls included negation, a similar ID, a different project, a fenced example, reopening and a private secondary ref.
Ground truth was independent of matching. The replay accepted every proposal without checking truth first.

| Day 42 or subsequent openings | Parent | Changed |
|---|---:|---:|
| Finished tasks still open before confirmation, full recap lists | 30 | 30 |
| Correct / incorrect proposals | 0 / 0 | 24 / 0 |
| Finished tasks still open after confirmation | 30 | 6 |
| Unfinished tasks still open | 18 | 18 |
| Finished tasks in the first three opening slots after review | 3 | 2 |
| Finished task appearances over seven openings | 21 | 9 |
| Appearances of the first stale task in each run | 7 | 1 |
| Questions across those openings | 0 | 7 |

The changed run asked about a different task each time. Quieting never counted as completion.
The 80% recall reflects the fixture’s explicit claims. Without confirmations, all 30 remain open.

| Warm operation | Median ms before / after | SQL statements | Receipt JSON decodes | Record JSON decodes |
|---|---:|---:|---:|---:|
| 42-day review, 42 receipts | 65.164 / 136.301 | 22 / 35 | 42 / 70 | 189 / 164 |
| Opening before review | 13.769 / 8.030 | 5 / 5 | 0 / 0 | 49 / 49 |

One warm-up and nine wall-clock samples per operation, plus one separate instrumented call.
Times exclude seeding, sync, CLI startup, confirmation writes and usage recording.
The opening clock varied across runs. I claim no speedup. Extra review work checks claims and live references.

Run from the worktree root on a POSIX shell with Python 3.11 or later.

```sh
base=$(mktemp -d /tmp/beyin-task-review.XXXXXX)
mkdir "$base/old"
git archive --format=tar -o "$base/before.tar" b29a5981a:template/.claude/scripts
tar -xf "$base/before.tar" -C "$base/old"
export HOME="$base" TMPDIR="$base" PYTHONDONTWRITEBYTECODE=1 BEYIN_UPDATES_OFF=1 BEYIN_V3_NO_SPAWN=1
python3.11 bench/task_review.py --runtime "$base/old"
python3.11 bench/task_review.py
python3.11 tests/v3_task_review_test.py
```

## Implementation and review

- The Beyin skill, `beyin_v3_rehber.py` and `docs/v3/MARKDOWN.md` teach agents to check for an existing task,
  capture an explicit request or confirmed commitment with owner and criterion, and use `task-create`.
  The agent works from the conversation. No transcript scanner runs.
- `beyin_v3_sync.py` requires an exact first line such as `Task-Done: rapor-1@2`, an outcome on a later
  line, the matching task path in refs, and a current, dated, active internal task. The claim is an agent assertion.
  `beyin_v3_projections.py` shares the opening’s live reference and privacy checks across the batch.
- `scripts/beyin_v3.py`, `scripts/beyin_entry.py` and `beyin_v3_recap.py` surface proposals at receipt time
  and for displayed recap receipts. The agent presents the outcome and asks before submitting the proposed
  `task-update`. Review the writer’s revision and immutable receipt checks under lock, preservation of prior
  evidence and body, and the existing strict completion checks. The user’s consent is enforced by agent guidance.
- In `beyin_v3.py`, `beyin_v3_companion.py` and `beyin_v3_usage.py`, an unqueried opening asks at most
  one question once both inactivity and any overdue interval reach 14 days. Only actual delivery records
  the version digest locally. Search, triage and explicit recap retain the task. Edits rearm it.
  Busy or reset usage state, concurrent starts or eviction after 2,000 entries can allow another question.
- All 13 new tests passed on Python 3.11–3.14. The due-priority, receipt-head and recap modules passed,
  plus selected strict completion, usage feedback, human recap and guide tests. A real local hook received
  synthetic session starts. No live account or personal vault was used.

## Next steps in value order

1. **M** Reduce review overhead. Pass already authorized event rows directly from `recent_receipts` to
   the matcher, retaining the independent live check at acceptance. Target the 28 extra receipt decodes.
2. **S** Improve adoption. Test the Turkish guide on 20 scripted conversations with explicit and hypothetical
   commitments. Measure correct captures and marker use before changing the wording.
3. **M** Reduce repeated declined proposals in explicit recap. Record an explicit decline against the task
   version and receipt digest in local usage state, then suppress just that pair until either changes.

## Tried and rejected

Matching prose or titles cannot distinguish the negative and cross-project examples. Six ambiguous completions
therefore stay open. Checking each candidate separately took 386 SQL statements. Batching and sharing the
task snapshot reduced that to 35. Automatic closure from an agent claim would discard the user’s judgment.

## Not checked

No full suite, live agents, Windows or Linux host runs, concurrent opening stress test, or real-world adoption study.
The replay measures the day-42 backlog and seven subsequent openings, not six weeks of live user decisions.
Very large evidence or ref batches can exceed the bounded verifier and receive no proposal.


# Second opinion of another lane

MERGE

Merge the repaired version for individual review. Accepting every suggestion closed three unfinished tasks.

## Independent replay

I compared b29a5981a with be423cec8 and the repaired worktree on Python 3.11.14.
My three batches covered a workshop booking, sapling deliveries and instrument repairs.
Each had 11 tasks aged 6, 21 or 33 days, ten receipts and six completed tasks.
Of the 18 completions, nine had usable markers, six used ordinary Turkish and three cited a private note.
Controls included stale revisions, wrong paths, missing receipts and explicit failures.

| Measure | RAPOR.md | My replay |
|---|---:|---:|
| Tasks / receipts | 48 / 42 | 33 / 30 |
| Correct / incorrect suggestions | 24 / 0 | 9 / 3 |
| Finished still open after accepting all | 30 → 6 (80% fewer) | 18 → 9 (50% fewer) |
| Unfinished still open after accepting all | 18 → 18 | 15 → 12 |
| Finished appearances in seven openings after review | 21 → 9 | 21 → 10 |
| First stale task appearances / questions | 7 → 1 / 0 → 7 | 7 → 1 / 0 → 7 |
| Warm review median, ms | 65.2 → 136.3 | 21.0 → 29.5 submitted → 34.2 repaired |
| Warm opening median, ms | 13.8 → 8.0 | 4.0 → 6.0 submitted → 5.3 repaired |

My timings pool two sets of 11 warm reads per version, reversing order, excluding sync and writes.
The 42-day Turkish recap grew from 5,874 to 7,022 to 7,647 characters. Seven openings grew from 5,271 to 5,448.
In the repaired replay, checking each outcome left all 15 unfinished tasks open and nine finished tasks open.
Without approval all 18 finished tasks stayed open and filled 19 of 21 opening slots. Quieting mostly rotated reminders.
Removing all markers yielded zero proposals. The seven-day window found only three correct and one incorrect.

## Repairs and checks

All three false claims said “İşlem başarısız oldu” below a valid marker. The matcher still trusts the marker.
Daily recap now shows the deadline and short outcome beside the question, points to longer text in full,
and asks for review instead of saying nothing needs attention. Range questions follow the matching receipt.
The guide tells agents to leave contradictory claims open. The CLI does not independently verify consent.
An upcoming legacy `due:` task vanished on opening two. It now stays visible without a stale question.
Free-text or missing prior evidence no longer displaces overdue reminders with unusable proposals.
I bounded path checks, removed the new SQLite JSON dependency and guarded mixed-version reads.
62 targeted tests passed, including five new regressions. Private text and its path stayed out of the replay.
An upgrade, rollback and second upgrade preserved CRLF text, a Turkish comment, prior evidence and completion.
Windows itself and real agent behavior remain untested. Context delivery cannot prove the user saw the question.

## Best next step

Run a blinded Turkish dialogue trial and count how often agents seek and receive approval before closing a task,
especially when a valid marker contradicts the outcome.
