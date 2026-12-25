# Verdict

People opening a synced Markdown vault get their companion, tasks and review reminders with far less waiting.
At 20,000 notes, the opening decoded 4 notes instead of 40,004 and still verified the same four Markdown files.
Merge now for the opening speedup, with a small disk cost and no promise of faster end-to-end search.

## Measurements

Synthetic Turkish Markdown, one due task, one review, one receipt, no supersedes edges. macOS, Python 3.13.11, SQLite 3.50.4.
Each cell is **before → after** for b29a5981a versus this tree. Seven warm runs per path after warm-up, single process.
Median wall milliseconds include new database connections. Process startup, vault generation, the two settling syncs and passage warm-up are excluded.

| Path | 300 | 3,000 | 20,000 |
|---|---:|---:|---:|
| Opening | 8.67 → 4.55 | 82.11 → 6.85 | tbd |
| Prompt | 10.07 → 9.90 | 112.00 → 119.07 | tbd |
| Signed records alone | 2.85 → 1.95 | 25.74 → 26.39 | tbd |
| Edit | 0.87 → 0.93 | 1.02 → 0.92 | tbd |
| Stop | 0.30 → 0.64 | 0.90 → 0.67 | tbd |
| Warm sync | 9.73 → 10.00 | 71.91 → 64.42 | tbd |
| memory.sqlite3 bytes/note | 2553 → 2608 | 2079 → 2133 | tbd |
| passages.sqlite3 bytes/note | 451 → 451 | 358 → 358 | 348 → 348 |

Opening combines source-verified review_health with Claude companion.context(ambient_snapshot=False), as for a native session start.
Prompt runs prompt_context on the read-only store with a warm passage index. Edit writes the checkpoint and one editor log row.
Stop reads matching receipts and records the checkpoint. Sync runs SyncEngine.sync. An additional trace drains three queued events after a real edit.
All timings exclude instrumentation. SQLite trace counts include transaction boundaries and trigger callbacks.
Returned bytes count UTF-8 text and BLOBs crossing into Python. SQLite page reads and numeric columns are outside that count.

| Work at 20,000 | Before | After |
|---|---:|---:|
| Opening SQL callbacks / returned rows | 14 / 80,004 | 34 / 40 |
| Opening returned bytes / decoded notes | 31,300,031 / 40,004 | 8,413 / 4 |
| Prompt callbacks / decoded notes | 64 / 20,000 | 64 / 20,000 |
| Edit / Stop callbacks | 21 / 10 | 17 / 6 |
| Warm sync callbacks / returned bytes | 115 / 33,305,241 | 109 / 18,496,004 |
| Changed-note drain callbacks / decoded notes | 184 / 20,003 | 174 / 20,003 |

## Repeat

From the worktree, prepare an isolated baseline once. Run each measurement separately for N=300, 3000 and 20000.

```sh
work=$(mktemp -d /tmp/beyin-sql.XXXXXX)
git archive -o "$work/old.tar" b29a5981a template/.claude/scripts
tar -xf "$work/old.tar" -C "$work"
export TMPDIR="$work" HOME="$work"
N=300
python3.13 -ISB bench/sqlite_paths.py "$N" --scripts "$work/template/.claude/scripts" --plans
python3.13 -ISB bench/sqlite_paths.py "$N" --plans
python3.13 -ISB bench/sqlite_paths.py "$N" --probes
python3.13 -ISB tests/v3_sqlite_paths_test.py
```

## Implementation and review

All runtime changes are in template/.claude/scripts/. Review the exact SQL predicates in pairs with their partial index definitions.

- beyin_v3.py uses markdown_source_lookup for scoped snapshots only when sync certifies complete Markdown ownership in the same read transaction. Mixed or old stores keep the general lookup. Live source hashes, exclusions, scope, visibility, trust and homepage policy still apply.
- Only the existing independent generation can skip global supersession resolution. A directory-only certificate, any edge or an invalidated proof still requires all records, including private replacements.
- beyin_v3_sync.py adds records_dates and records_homepages inside the existing BEGIN IMMEDIATE. SQLite maintains these sparse indexes for old writers too. Readers need no migration or JSON extension. Existing databases pay two index builds on first sync.
- The signature cache moves from epoch 4 to 5. WITHOUT ROWID clusters rows by (id, source), so the prompt join searches the primary key in place of a transient covering index. UNIQUE(source) preserves replacement semantics and duplicate id claims still invalidate trust. Either release rebuilds only this cache on epoch mismatch.
- beyin_v3_projections.py uses the literal review predicate and reads checkpoint columns once per schema check. beyin_v3_homepages.py keeps escaped keys and legacy blobs in the candidate set and restores rowid order before write-back.
- tests/v3_sqlite_paths_test.py checks actual query plans, work, migration, ordering and privacy. bench/sqlite_paths.py prints statements with literals masked, EXPLAIN QUERY PLAN, sizes, answer digests and work counts.

## Next steps in value order

1. **Single-edit sync, M.** Target the 20,000 extra payload decodes after one edit. First capture the independent generation before the write and test invalidation by an old writer, custom triggers and a new private edge before trying incremental certification.
2. **Strict prompt, L.** Target the remaining 20,000 payloads and document rows per turn. First build a differential harness for stale counts, private replacements, inherited terms, ambiguous titles and homepage dependencies before deferring body reads.
3. **Receipt-heavy vaults, M.** Target the session substring scan and repeated full receipt reads. First benchmark 10,000 receipts with raw and hashed sessions, tied timestamps and withheld refs. An index must keep stable insertion order and work across rollback.

## Rejected

The default main database uses DELETE journaling, FULL synchronous, 4 KiB pages, a 2,000 KiB cache and incremental auto-vacuum.
I kept those settings and the sync transaction intact. WAL would change the sidecar and backup contract. Splitting sync would expose partial ownership.
Existing event history, source lookup and write-log indexes all had consumers. No index was dropped.

## Not checked

No full suite, live vault, remote service, Windows or Linux run, cold-cache comparison, power-loss test or large receipt backlog.
