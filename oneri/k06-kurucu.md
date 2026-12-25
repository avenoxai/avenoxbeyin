b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

A single reversible transaction can handle fresh installation, update, recovery and undo in 343 lines. The prototype reduced median update time by 68% and update backup size by 57%, while matching the existing writer's managed files byte for byte. I recommend migrating the transaction layer first and retaining the existing release and ownership policies until equivalent behavior is proven.

## Measurements

Linux, Python 3.12.14, ten alternating pairs, median elapsed seconds.

| Operation | Existing | Prototype | Reduction |
|---|---:|---:|---:|
| Fresh installation | 0.377980 | 0.158389 | 58.1% |
| Update | 0.306752 | 0.097851 | 68.1% |
| Undo update | 0.371694 | 0.049398 | 86.7% |
| Fresh backup | 15.40 MiB | 11.46 MiB | 25.6% |
| Update backup | 30.78 MiB | 13.28 MiB | 56.9% |

Repeat with `python3 -B bench/install_compare.py 10`.

Both writers received the current installer's real read-only release plan. The synthetic previous release differed in one runtime module and one AGENTS.md block. Four of 122 files changed, including the version and install record.

The benchmark compares transaction construction, locking, writing and undo. It excludes the shared policy planner, downloads, package verification, migration and installation epilogue. Existing rollback handles additional policies. These are transaction-stage measurements.

| Source | Lines | Bytes |
|---|---:|---:|
| Existing installer | 3,225 | 205,897 |
| Existing updater | 1,719 | 91,617 |
| Prototype engine | 343 | 13,169 |

Repeat with `wc -lc scripts/install_v3.py template/.claude/scripts/beyin_v3_update.py bench/install_engine.py`.

The existing files include substantial unrelated policy. A narrower reference is 401 lines across installer 2521–2572 and updater 773–867, 1011–1046, 1240–1272 and 1535–1719. The prototype also reuses existing locking, filesystem, mode, integrity and marker helpers. No production lines have been deleted yet.

## Crash proof

Run `python3 -B tests/v3_install_engine_test.py -v` and `python3 -B tests/v3_install_engine_test.py --kill`.

| Interrupted operation | Finish | Direct cancellation |
|---|---:|---:|
| Fresh install | 49 | 49 |
| Update | 34 | 34 |
| Undo fresh install | 22 | — |
| Undo update | 39 | — |
| Resume interrupted update | 17 | — |
| Cancel interrupted update | 18 | — |

**262 real process kills passed on each of Python 3.12.14 and 3.13.5.** All 13 focused tests passed on both interpreters.

The worker intercepts successful creation, writes, chmod, timestamp restoration, fsync, replacement, removal and lock database opening. Multi-byte writes are deliberately split. The parent kills no unrelated process.

The tests inspect every stopped tree against independently specified old/new bytes and modes, reject premature version publication, edit a private note after each stop, finish or cancel, repeat recovery and exercise the remaining backup.

The installed CLI returned only the public match when public and private synthetic notes shared a search phrase, across install, update and undo.

Five existing test modules also passed with 90 successes and one filesystem-dependent skip. Disabling the prototype's file rechecks in memory caused three focused tests to catch the regression.

## Implementation and risk

- `File` declares desired bytes, accepted previous hash and mode. `Block` owns only the marked region. Absence and deletion are explicit.
- A read-only plan retains hashes for all targets and deduplicated payloads for changed targets. One uncompressed ZIP stores the plan and payloads in private external state.
- Atomic renames encode transaction direction. The completed pending archive itself becomes the backup. Recovery derives progress from actual files, with no per-file progress writes.
- Apply rechecks preimages under the updater lock and before replacement. The version goes last after verification. Undo reverses the same operations, preserves surrounding edits and restores original modification times for exact replacements.
- Completed undo refuses conflicting managed edits before changing direction. Cancellation preserves conflicting files, the abandoned record and the preceding successful backup.
- Before the intent rename, retry the request. Afterward, use recovery. Repeating undo after a completed cancellation would consume the earlier backup.
- The experiment lives entirely in `bench/` and `tests/`. The shipping installer, updater and release format remain unchanged. The experimental archive format has no production reader.

## Migration in order of value

1. **S — Consolidate operation construction.** Remove the two competing conversions to journal operations. First extract a common declaration adapter from installer 2521 and updater 1245, preserving the current plan ABI and JSON journal.
2. **M — Introduce the reversible store.** Target the measured 68% update-stage saving and 57% smaller backup. First ship readers for both formats, teach doctor and hook entry points to recognize pending work, and retain recovery from the external package.
3. **M — Switch ordinary upgrades incrementally.** Gain one apply/recovery/undo implementation. First shadow-compare resulting bytes, permissions, ownership and rollback on synthetic supported release pairs, then enable clean installations and uncomplicated upgrades.
4. **L — Retire special-case transaction code.** Gain the remaining maintenance reduction. First move JSON/TOML merges, seed ownership, same-version backup preservation, hook handoffs, migration and privacy-sensitive downgrade decisions behind tested policy adapters. Delete the old writer only after compatibility coverage.

## Rejected and unchecked

I rejected whole-vault snapshots because they copy unrelated private notes, and mutable per-file progress counters because every counter write introduces another recovery boundary. I also rejected switching production immediately because older installed updaters consume the incoming installer's plan.

The prototype assumes trusted declarations and dedicated private state. It refuses linked destinations and Windows read-only targets. It does not implement every legacy reconciliation path, one-time seed policy, moved-vault support, old-reader privacy gates, stale-index removal, external integrations or arbitrary shared-settings merges. Empty directories can remain after undo.

I tested process death on Linux. Windows, macOS, Python 3.11 and 3.14 runtime behavior, power-loss durability, network filesystems, simultaneous external editors and the full repository suite remain unchecked. Python 3.11 grammar validation passed.

The complete 886-line diff passed `git apply --check` in a clean detached worktree at FETCH_HEAD. I applied it there, compared the files byte for byte and reran the prototype tests.

# PATCH

