# Verdict

People sharing one Beyin vault across computers can now resume work from each device without merging generated files.
In 30 simulated days, file-sync conflicts fell from 63 to 0 with two computers and from 125 to 0 with three, and the opening showed all 384 expected latest cards, up from 181.
Merge now as an opt-in for computers with separate local state.

## Measurements

Run one case at a time with Python 3.11+ in this checkout. The optional Git case needs Git on PATH.

```sh
python3 -B bench/device_handoff.py --machines 2 --layout single
python3 -B bench/device_handoff.py --machines 3 --layout per-device --git
```

Substitute the machine count and layout from each row. Omit `--git` for file sync.
`single` uses the release defaults, `off` switches off receipt views alone and `per-device` combines both options.
Each case uses seed 44, 30 days, independent SQLite indexes and the real checkpoint, receipt, compaction, sync and opening code.
Each computer makes 0–2 offline checkpoints per day on random topics. Each writes a new note, card, step and receipt.
At night the simulator exchanges changed Markdown in shuffled order against yesterday's common base.

| Model | PCs | Layout | Conflicts | Only in copies | Extra lines | Copies unindexed | Latest shown | Files / bytes changed | Sync ms |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Files | 2 | single | 63 | 46 | 461 | 34 | 70/120 | 325 / 466128 | 86.71 |
| Files | 2 | off | 38 | 46 | 461 | 34 | 70/120 | 226 / 301916 | 41.71 |
| Files | 2 | per-device | 0 | 0 | 0 | 0 | 120/120 | 225 / 257507 | 20.39 |
| Files | 3 | single | 125 | 84 | 948 | 76 | 111/264 | 433 / 577091 | 57.44 |
| Files | 3 | off | 82 | 84 | 948 | 76 | 111/264 | 304 / 388045 | 28.11 |
| Files | 3 | per-device | 0 | 0 | 0 | 0 | 264/264 | 303 / 333785 | 34.49 |
| Git | 2 | single | 21 | 23 | 430 | 17 | 120/120 | 230 / 412711 | 61.42 |
| Git | 2 | per-device | 0 | 0 | 0 | 0 | 120/120 | 225 / 257507 | 38.51 |
| Git | 3 | single | 49 | 42 | 1038 | 38 | 264/264 | 316 / 659782 | 53.32 |
| Git | 3 | per-device | 0 | 0 | 0 | 0 | 264/264 | 303 / 333785 | 35.64 |

- A file conflict is one incoming divergent version. The last arrival wins and the other version stays in a stamped conflict copy.
  Git first skips daily and outcomes and uses real `git merge-file -p`, with the documented union rule on live Last-Session.
  For each unresolved file the simulator applies the same keep-both resolution so the next day can run.
- Of 248 / 308 unique authored lines, **zero vanished from disk** in any run. “Only in copies” counts lines absent from
  canonical files including compact archives. “Extra” counts repeated authored lines across all copies, excluding generated views.
  Canonical duplicates, missing receipt IDs and missing or stale canonical note hashes in SQLite were all zero.
  Unindexed counts are distinct stamped note paths across replicas, excluding private archives, receipt files and generated views.
- Latest checks look for each machine's newest complete card body in every 5,000-character opening after every merge.
  Files and bytes count changed Markdown versions offered for exchange, before conflict resolution. Sync is the median of
  seven warm local syncs on the first machine after one warmup. The clock was noisy. Use counts for comparisons.
- File sync had 17 / 38 clashes each on daily, Last-Session and Threads, 8 / 5 on outcomes and 4 / 6 on archives.
  Git still had 17 / 38 Threads and 4 / 11 archive clashes. Keeping both versions left all baseline post-merge syncs degraded.

## Implementation and review

Run `python3 beyin.py preferences --daily-layout off --handoff-layout per-device` once, share the two settings, then sync.
The existing off mode rebuilds summaries on demand via recap. It retires owned views and preserves hand edits.
The new setting is independent. Git users who already exclude views can keep daily Markdown locally.

- `scripts/beyin_v3.py`, `scripts/beyin_entry.py` and `beyin_v3_preferences.py` expose the vault option and diagnostics.
- In `template/.claude/scripts/`, checkpoint and compact use `Companion/Cihazlar/<device>/` under the chosen identity.
  Every machine writes its own two notes, decision ledger and archive. The random ID already used for presence stays in local state.
  Existing shared notes remain untouched. Check shared privacy and parked topics, replay after archiving, and layout changes mid-write.
- `beyin_v3.py` and `beyin_v3_companion.py` verify all device notes in one bounded source snapshot and retain the real labels.
  `beyin_v3_recap.py` reads each Threads note separately. Review stale hashes, private headers, exclusions and budget accounting.
- Turkish setup and rollback are in `docs/v3/MULTI-MACHINE.md`, linked from DEVICES and PREFERENCES.
- Focused tests passed for the new layout, checkpoint, source snapshots, companion budgets, Turkish recap and damaged settings.

## Next steps by value

1. **M** Include device topics in triage and scheduled stale-topic reports so reminders cover every writer.
   Start by iterating the verified device directories in `scan_stale_threads`, keeping source paths on each topic.
2. **M** Reduce opening overhead in long-lived vaults with many retired device IDs.
   Replay 20 retired folders at a 2,000-character budget and rank verified cards by date before allocating detail.
3. **L** Keep the Markdown calendar available even on cloud services without exclusions.
   Render a read-only export to machine-local state from the existing privacy-filtered receipt renderer. Test withdrawal on privacy changes.

## Tried and rejected

Turning off receipt views alone left 38 / 82 conflicts. Git union combined live cards, but could not reconcile Threads
or compact archive records. A single shared lock cannot coordinate offline machines. The implementation never auto-resolves a human edit.

## Not checked

No live providers, network, repository-level rebase, cross-OS filesystem pair or full suite. The Git simulation uses local file merges.
Use unique receipt IDs and separate state. Copying state also copies the writer ID. Direct edits to the same note, concurrent
setting changes, and retries of one session on different devices can still collide or duplicate content. Installation and local
backup files still need exclusions. Switching back keeps device files on disk and stops including them in the default opening.
