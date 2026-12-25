# Verdict

Agents sharing a vault now preserve editor saves and pending receipt retries in the races we reproduced.
All nine new regression tests went from failing to passing, and the repeated POSIX overlap benchmark dropped from 182.53 ms to 1.03 ms median with one fewer lock attempt.
I recommend merging now, with the remaining gap between the final check and rename and the lack of Windows testing noted.

## Evidence

I compared the same tests against release candidate `b29a5981a` and the driver's `9ee1da27b` on macOS.
All data was synthetic. The scheduler runs an actor to a seeded file or database boundary,
executes its competitor there and resumes the first actor. No sleep determines a test outcome.
Seeds 0, 1 and 5 cover three positions each for a keyed edit and a receipt retry.

| Python 3.11 repeat | Before | After |
| --- | ---: | ---: |
| Scheduler module | 0/7 pass | 7/7 pass |
| Note publication module, including two new fallback cases | 9/11 pass | 11/11 pass |
| Overlapping read, 11 samples | 182.530 ms median | 1.032 ms median |
| Acquisition calls per overlapping read | 2 exclusive | 1 shared |
| Uncontended read, 11 samples | 1.257 ms median | 0.915 ms median |
| Acquisition calls per uncontended read | 1 exclusive | 1 shared |

One 6,144-byte CRLF note, warm engine, actual flock calls. Reader A releases its shared hold just
after B's first attempt. B used to enter a 50 ms polling sleep whose wall time varied under load.
The first three 11-sample overlap medians were 131.578, 163.238 and 142.212 ms before and
0.952, 0.754 and 0.604 ms after. Uncontended results moved both ways. No general speedup claimed.

### Reproduce from the repository root

The two baseline test commands intentionally return nonzero. Run the commands separately.

```sh
base=$(mktemp -d /tmp/beyin-before.XXXXXXXX)
mkdir -p "$base/tests" "$base/home"
export HOME="$base/home" TMPDIR="$base" PYTHONDONTWRITEBYTECODE=1 BEYIN_V3_NO_SPAWN=1 BEYIN_UPDATES_OFF=1
git archive b29a5981a template/.claude/scripts | tar -x -C "$base"
cp tests/v3_writer_schedule_test.py tests/v3_note_publish_test.py "$base/tests/"
python3.11 -B "$base/tests/v3_writer_schedule_test.py" -v
python3.11 -B "$base/tests/v3_note_publish_test.py"
python3.11 -B tests/v3_writer_schedule_test.py -v
python3.11 -B tests/v3_note_publish_test.py
python3.11 -B bench/note_read_contention.py "$base"
python3.11 -B bench/note_read_contention.py
```

Both changed test modules passed on Python 3.11, 3.12, 3.13 and 3.14. The final 3.11 run
also passed all 31 runtime and 14 published-intent tests, 10 targeted note-edit tests and
8 targeted sync tests. Earlier focused runs covered index locks, read-only clients,
retry keys, queue binding, receipt privacy and real child-process recovery.

## Implementation and review

[The lock map](docs/v3/CONCURRENCY.md) covers acquisition order, publication, recovery, queues,
optional writers, stale owners and starvation. Production files are under `template/.claude/scripts/`.

* `beyin_v3.py` claims an empty index with one conditional insert and rereads the winning root
  in the transaction. Previously a losing first opener could use another vault's index.
* `beyin_v3_notes.py` shares an existing reader lock on POSIX. Windows byte locks stay exclusive.
  The last source comparison now follows retry-journal flush and pruning, with no extra note read.
  Review equal-size saves on coarse volumes and writer fairness under continuous readers.
* `beyin_v3_sync.py` rechecks the live task or replay after staging, adding one existing-source
  read. Interrupted creates still require absence. A changed replay is preserved for review.
  Two syncs can commit the same recovery. A per-attempt suffix prevents the slower cleanup
  deleting a later retry. A committed entry disappearing between listing and open is benign.
  The pending check now lists the journal once instead of probing one fixed name.
  It accepts old names. Older submitters only probe fixed names, so drain before downgrading.
* `beyin_v3_note_metadata.py` holds the no-link reservation open and checks identity, metadata
  and emptiness before replacing or cleaning up. This protects both in-place and rename saves.

## Next steps by value

1. **Recover an edit in the final syscall gap (L).** Preserve the displaced version even if an
   editor saves after the last check. First prototype atomic exchange with a private retained
   preimage and a seeded save inside the rename wrapper. Keep the portable fallback explicit.
2. **Prevent split locks on uninstall (M).** In `scripts/install_v3.py:remove_emptied_folders`,
   inject a writer after the current probe. Remove only known unchanged lock artifacts while
   holding ownership, accounting for Windows open handles. Preserve late user files.
3. **Shorten receipt contention (M).** Save one writer acquisition per verified replay.
   Start with a read transaction for a matching row and marker, then reacquire IMMEDIATE
   and recheck on a miss. Race this against forget before removing the current submit lock.
4. **Retire the inner compaction lock (S).** Save one OS lock and its separate 10 s timeout
   once old compactors are gone. First prove every supported target has one vault lock domain.
5. **Replace OpenBot's exclusive-create claim (S).** Avoid permanent busy state after a crash.
   Start with an owner-death test and switch to a persistent OS-locked handle.

## Tried and rejected

Skipping both ignored metadata inserts made warm opens succeed under a writer, but broke
busy handling for state compaction and incompletely initialized or incompatible indexes.
I kept the writable-open probe. All 15 index-lock tests passed after that correction.
Holding the vault lock while a sync waits inside SQLite would invert the note writer's order.
Recovery keeps its nonblocking try and defers if busy.

## Not checked

No full suite, Windows or Linux execution, real cloud or network filesystem, forced power loss,
or sustained writer starvation test. Coarse timestamps and missing hard links were simulated.
An unlocked reader can briefly see an empty fallback reservation. A crash between publication
and its journal update can still make an immediate manual undo ambiguous. The tests cover
specific interleavings and do not establish atomicity across files, databases or machines.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted lane let an older client
publish a conflicting receipt, exposed a private filename and replayed a refused edit.
The code is in 9ee1da27b. I compared it with b29a5981a on macOS, Python 3.11.14.

## Independent measurements

Medians in ms. The author's note was 6,144 bytes. Mine were Turkish knitting
and greenhouse notes of 168 bytes (LF) and 98,841 bytes (CRLF), in that order.

| Check | Author, before → lane | Mine, before → lane → repaired |
| --- | --- | --- |
| Overlapping read | 182.53 → 1.03 | 98.71 → 1.01 → 0.69 and 182.22 → 2.34 → 2.36 |
| Lock attempts | 2 exclusive → 1 shared | 2 exclusive → 1 shared → 1 shared |
| Solo read | 1.26 → 0.92 | 0.51 → 0.81 → 0.67 and 1.75 → 1.60 → 1.40 |
| Original scheduler + publication tests | 9/18 → 18/18 | 9/18 → 18/18 before extending the tests |

Two warm engines read the same note. I paused A at the byte read until B tried
flock (13 pairs per size), checked contents and hashes, and timed 21 solo reads.
With only a simultaneous start and no patched calls, the slower reader took
at least 40 ms in 49/50 pairs before, 0/50 in the lane and 0/50 after repair.
Two agents avoid a noticeable pause. A person reading alone gains little.
At journal pruning, equal-size edits to four recipes survived 0/4 → 4/4 → 4/4.
For 73,812-byte task edits, medians of three 15-edit runs in rotated order
were 9.86 → 8.83 → 8.78 ms. Cleanup took 0.25 ms. Run-to-run noise exceeded the difference.

## Repairs verified here

- After an interrupted receipt, the old engine published a different summary before
  reporting a conflict. Restoring the fixed journal name made it refuse before writing.
  The attempt ID now lives in JSON. A nonblocking SQLite transaction protects the
  comparison and unlink. This removes the directory scan and preserves identical retries.
- A directory swap or failed final read now cancels the queued task change. Restoring
  the original and syncing used to mark it done. Private recovery conflicts omit the path.
- Note and task writers compare bytes again after a Windows sharing wait. Simulated
  saves survived waits 1, 3 and 6. Unbound indexes containing only receipts or history
  now require migration. Tests name the interleavings and bound the actual reader lock.
- 86 focused tests passed on 3.11. All 14 scheduler tests also passed on 3.12 and 3.14.

## Open risks and next step

All three builds lost 4/4 saves injected after the last check inside the rename wrapper.
The backup held the earlier text. How often this happens in practice is unknown.
Busy cleanup can leave an intent until the next sync. An old running writer still
ignores attempt IDs. Native Windows, network volumes and sustained writer starvation remain untested.

Next, prototype an atomic exchange that retains the displaced file privately and
require all four late recipe saves to be recoverable before enabling it.
