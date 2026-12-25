# Verdict

For daily Beyin users, a fresh install cut disk use after a simulated year from 105.9 MB to 84.2 MB with nearly unchanged peak memory. It kept all 153,665 acknowledgements with 2,526 fewer loose files. Merge now, with the smaller SQLite layout applying only to new ledgers.

## Measurement and reproduction

Run from the worktree on a POSIX machine with Python 3.11. Each command uses synthetic data only.

```sh
b=$(mktemp -d /tmp/beyin-before.XXXXXXXX)
git archive b29a5981a22f template scripts VERSION --output="$b/base.tar"
tar -xf "$b/base.tar" -C "$b"
python3.11 -ISB bench/footprint.py "$b"
python3.11 -ISB bench/footprint.py
python3.11 -ISB bench/footprint.py --cards
```

- Fresh install, default daily layout, normal Claude hooks, separate local state. Eight sessions/day × 25 prompts, one receipt/session, five new Turkish notes/day. One note delivered per prompt, one reference per receipt.
- 73,000 prompts + 73,000 Stops + 5,840 starts/ends + 1,825 observed writes = 153,665 acknowledgements. Both versions counted all of them.
- The benchmark batches historical rows and files, simulates marker age, and runs real checkpoint handling, sync, pruning, passage warming and hook calls. It models retained usage and 30-day write evidence. It does not replay 153,665 processes.
- macOS, Python 3.11.14, SQLite 3.50.4. Decimal MB. Logical bytes are file lengths. Allocated bytes sum st_blocks × 512, excluding directory metadata. Allocation varies with filesystem and SQLite page history.

### Installed footprint just after the last daily sweep

| Area | Before | After |
|---|---:|---:|
| Vault + state, allocated MB | 105.85 | 84.17 |
| Vault + state, logical MB | 75.56 | 63.97 |
| State, allocated MB / files | 79.47 / 3,089 | 57.79 / 563 |
| State, logical MB | 66.70 | 55.11 |
| Vault, allocated MB / files | 26.38 / 5,239 | 26.38 / 5,239 |
| Vault, logical MB | 8.85 | 8.86 |
| memory.sqlite3, MB | 34.62 | 23.30 |
| Of which ledger pages, MB / keys | 26.64 / 150,718 | 15.34 / 153,244 |
| Loose hook-done, allocated MB / files | 12.07 / 2,947 | 1.72 / 421 |
| Passage DB + token counts, logical MB | 3.06 + 0.63 | 3.06 + 0.63 |
| Usage DB + write log, logical MB | 4.77 + 0.18 | 4.77 + 0.18 |
| Latest rollback + install manifest, logical MB | 16.14 + 6.92 | 16.14 + 6.92 |

Fresh installation alone used 28.51 MB allocated. Small-file overhead matters. The remaining 421 JSON markers held 46,984 bytes. The 128 topic references held 28,416 bytes in 524,288 allocated bytes.

Obsidian's visible Markdown count stayed at **5,120**. The total includes nine starter/instruction files, 1,825 notes (1.66 MB), 2,920 receipts (1.14 MB), 365 daily pages (0.87 MB) and one outcomes page (13,525 bytes). This counts Markdown outside dot paths.

For a quieter new vault, setting `daily_layout` to `off` before the first receipt would skip the 366 generated views, leaving 4,754 visible Markdown files in this model. The receipts themselves remain.

### Seven-run medians at year end

| Phase | Before | After |
|---|---:|---:|
| Doctor acknowledgement summary only | 324 ms | 83 ms |
| Prompt body | 266 ms | 570 ms |
| Worker drain | 2,317 ms | 2,145 ms |
| Peak prompt RSS | 58.3 MB | 57.7 MB |
| Peak worker RSS | 63.0 MB | 63.7 MB |

Each warm pair uses separate interpreters, excludes startup and initial hook import from timing, and runs serially. RSS is per-process high-water memory, including the interpreter. Beyin has no persistent server.

The foreground was slower in the reported pair despite identical SQL and file replacement counts. A second set of seven-run medians gave 170 / 151 ms for the prompt, 1,235 / 860 ms for the worker and 151 / 33 ms for the acknowledgement summary (before / after). No prompt speedup claimed. The other disk samples were 105.25 / 83.69 MB, with the same file counts.

## Growth and write activity

- The acknowledgement ledger keeps every key for replay safety and grows indefinitely. Receipt files, their SQL records, citations, session checkpoints, daily paths and unresolved gap details have no age cap. A stalled worker can accumulate queued files. Invalid markers stay for recovery.
- The passage index scales with eligible notes and has no total byte budget. The separate token-count cache has a 64 MiB limit. The latest version of each live note stays. Old versions have a 10-per-record and 30-day limit. SQLite reuses free pages and can keep its high-water size until vacuumed.
- The write log and receipt evidence keep 30 days. The usage DB retains up to 20,000 delivery keys and 2,000 recent sessions plus up to 2,000 per-note counters and lifetime citation keys. Topic references keep at most 128 sessions. The error snapshot holds one event and the timeout log holds up to 200 entries over seven days.
- Base case uses new files only. No note-edit backups or companion archives accrued. The install manifest and latest update rollback are included above. Additional state rebinds can leave full index backups.
- In the separate `--cards` case, eight Last-Session edits/day plus nightly compaction kept all 2,920 cards. Twelve monthly Markdown archives added 12 visible files and 1.33 MB, the live file ended at 2,162 bytes, and 2,920 hidden undo files added an estimated 13.73 MB. Estimate uses base64 length of each previous text and the first real backup's JSON overhead. Neither archive nor backup count has an expiry.

### What changes on a warm matching prompt

- The foreground atomically publishes a queued event and a topic reference, and records delivery in note-usage.sqlite3. The worker commits sync/checkpoint metadata in memory.sqlite3, replaces hook-health.json, then moves the queue file to hook-done. The number of file replacements was unchanged.
- No visible vault file changed in this sample. Daily and outcomes pages change with rendered content. Receipt gaps can change on a Stop and the next prompt. Optional parallel sessions check `.presence/` on real prompts and throttle each synced session marker to once per five minutes. Keep state outside OneDrive/iCloud. The economical profile batches work but still queues events.
- Work from a separate instrumented warm pair. Prompt SQL stayed at 71 statements and sampled note-usage journal lengths varied between 41,552 and 53,864 B. Worker SQL fell from 534 to 525 statements. Full receipt scans fell from five to four and checkpoint scans from two to one, avoiding 2,920 payload decodes and 2,920 checkpoint rows per drain.
- Worker memory.sqlite3 rollback journal length at COMMIT fell from 37,960 to 17,440 B. Python fsync calls per prompt/worker pair fell from four to two on macOS. Two explicit flushes saved per drain would mean 307,330 fewer calls/year at one drain per event. SQLite's native flushes are excluded. Journal lengths do not measure physical writes.

## Implementation and review

- `template/.claude/scripts/beyin_v3_hook_done.py` stores a new ledger as a single SQLite primary-key tree (`WITHOUT ROWID`). The same three text columns support previous writers. Existing tables stay as they are. For those upgrades the marker reduction alone saves about 10.35 MB of file blocks here, less the space needed for 2,526 more database rows.
- Loose JSON moves into the ledger after 24 hours once the historical edit-time backfill has committed. The seven-day fallback stays until then. A daily sweep, up to 256 files per successful drain, leaves about one to two days in steady state. Review the commit-before-unlink ordering and duplicate replay on both schemas.
- `beyin_v3_sync.py` updates sync metadata in place and skips equal values, including the growing list of daily paths. Verify that changed provenance and exclusions still persist. `beyin_v3_projections.py` collects missing sessions during coverage calculation. Review project fields, sessions without prompts and edit thresholds.
- `beyin_v3_hook_main.py` still atomically replaces the worker health snapshot. Only this diagnostic skips forced flushes. A power loss may leave it and the resulting prompt warnings stale or absent until another drain. Queue, errors and SQLite durability are unchanged. `docs/v3/RUNTIME.md` documents marker retention.

On Python 3.11, 85 targeted tests passed. Run each module separately with `python3.11 -BS tests/<name>.py`. Modules were `v3_hook_done_test` (20), `v3_perf_small_wins_test` (9), `v3_receipt_coverage_test` (31), and `v3_sync_warm_test` (22). Three additional `v3_hook_test` cases covered retry/deduplication, degraded sync health and a crash between sync and acknowledgement.

## Next steps in value order

1. **M — Existing ledgers.** Recover about 11 MB per 150,000 legacy keys. Add a size estimate to `state-compact --dry-run`, then copy and compare all three columns inside one transaction before a table swap and explicit vacuum. Test interruption and old readers.
2. **M — Undo history.** Reduce the 13.7 MB/year and 2,920 tiny files in the handoff scenario. First prototype a versioned, compressed pack for closed months with per-entry hashes. Require byte-exact restores through session undo and retain the originals until verified.
3. **M — Repeated receipt work.** Up to three more full payload scans per worker could go. Trace the remaining four callers and share decoded rows only within one sync and one visibility policy. Test a note becoming private mid-sync.
4. **S — Capacity warnings.** Catch stalled workers and oversized caches without expiring history. Start with doctor reporting passage and undo bytes plus oldest queue age. Try advisory thresholds of 100 MiB per category and 24 hours pending. Only offer rebuilding derived caches, preserving user records and undo files.

## Rejected

- Deleting older IDs would allow replay. Moving all markers after a day unconditionally would truncate historical edit recovery. Reusing an old health file would misreport the last worker and time.
- A runtime-only simulation missed about 28.5 MB of installation and rollback files. The reported totals include a real temporary install.

## What I did not check

No full suite, Windows/Linux run, live Obsidian, cloud sync traffic, SSD wear, forced power loss, large attachments, optional adapters or parallel agent load. These estimates omit Python bytecode and caches outside vault/state. Real note sizes, number of tool events, delivery rate and unresolved sessions change the result.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The last commit added only RAPOR.md, so I used b29a5981a (HEAD~2) as the baseline.

## Independent measurements

| Before → after | Author, 365 days | My light vault, 120 days | My busy vault, 300 days |
|---|---:|---:|---:|
| Acknowledgements kept | 153,665 | 4,560 | 113,400 |
| Allocated MB, fresh ledger | 105.85 → 84.17 | 4.10 → 2.88 | 36.25 → 19.30 |
| Allocated MB, existing ledger | unmeasured | 4.10 → 3.21 | 36.25 → 27.56 |
| Ledger pages, MB, fresh | 26.64 → 15.34 | 0.75 → 0.46 | 19.53 → 11.37 |
| Loose markers | 2,947 → 421 | 266 → 38 | 2,646 → 378 |
| Doctor acknowledgement summary, ms | 324 → 83 | 22.5 → 2.9 | 146 → 34 |

I used Python 3.11.14 and SQLite 3.50.4 on macOS. My totals count allocated file blocks in the vault and state after sweeping.
The author's totals also include an install, rollback files and simulated usage history. Compare savings within each column.
I generated one Turkish pottery note and one receipt per day. The light vault had two daily sessions of eight prompts, the busy one six of thirty.
Each session had one edit. I batched older keys and aged nine days of JSON, then ran checkpoint recording, sync, pruning and real hooks.
I verified every original key, harness and event across SQLite and JSON. All 840 notes and receipts stayed byte-identical.

The light user saves about 1 MB and 20 ms on one doctor check. The main benefit is fewer files to copy.
On the busy vault, seven alternating fresh-process pairs gave median prompt times of 105 → 108 ms and worker times of 218 → 205 ms.
The author reported 266 → 570 and 2,317 → 2,145 ms. I see no reliable prompt speedup.
My peak RSS medians were 47.25 → 47.45 MB for prompts and 50.64 → 50.04 MB for workers, also nearly flat.
Both prompt outputs were 2,010 bytes. The only difference in a captured pair was the synthetic receipt timestamp.

## Repairs and checks

- A temporary read denial during edit recovery still set the completion flag. The next sweep discarded the two-day-old edit's timestamp and session.
  The scan now retries on file or directory I/O errors before saving partial results or enabling early pruning. It skips links.
- I restored durable health writes. Prompts use that file for warnings. Skipping the flush saved 0.047 ms per write at the median over 20 pairs and no space.
  I replaced the test requiring skipped flushes with a disk-error retry test. The gap test now permits either SQL row order.
- Both regression tests failed before repair. All 92 targeted tests passed afterward, including privacy, crash recovery and warm sync.
- A Turkish note made private and its receipt disappeared from context on three syncs. A manual CRLF edit to the generated view survived.
- The baseline runtime read both ledger formats, rejected a replay, appended a new event and compacted it after rollback.

## Still open

Existing ledgers keep their larger index. In my busy upgrade logical size grew from 22.15 to 22.30 MB despite lower allocation.
The nine-day backlog took twelve batches instead of three. A persistent read failure can force repeated backfill scans.
I simulated a sharing error. Native Windows and physical power loss remain untested.

## Best next step

Run the locked-marker upgrade and rollback on Windows with a real file handle held through the first scan, then verify edit time and replay after release.
