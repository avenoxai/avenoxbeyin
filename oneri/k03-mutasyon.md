b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

The original tests missed **all ten selected high-risk mutations**, and the patched tests catch all ten.
Across 713 mutations, the new assertions caught 47 previously surviving changes involving privacy, durable writes, receipts and rollback.
Removing one redundant receipt scan reduced CPU time for long synthetic receipts by approximately 43%, while short receipts showed no measurable improvement.

## Measurements

Linux, Python 3.12.14, synthetic vaults, four-core CPU quota, parallel isolated workers.

| Measurement | Result |
|---|---:|
| Product files examined | 7 |
| Functions mutated | 27 |
| Distinct first-order mutations | 713 |
| Caught by initial test selection | 510 |
| Additionally caught by existing tests after expanding selections | 66 |
| Confirmed survivors before changes | 136 |
| Timeout, counted separately | 1 |
| Survivors caught by new assertions | 47 |
| Redundant survivor removed | 1 |
| Remaining survivors | 88 |
| Matched high-risk sample, before | 0/10 caught |
| Matched high-risk sample, after | 10/10 caught |
| Python 3.12 regression suite | 400 passed, 11 skipped |
| Python 3.13 focused regression suite | 34 passed |
| Patch validation | 788 lines, clean `git apply --check` |

The 47 additional detections comprise 10 privacy, 8 note-write, 11 receipt, 9 session-undo and 9 updater mutations.
The full baseline ran in batches, followed by targeted test-map expansion and survivor replay. I did not rerun every already-killed mutant after changing the tests.
The timeout was `_bound_homepage` L597 with its EOF condition inverted, producing an infinite read loop.
One existing release-cache test needed the product scripts directory on its isolated Python import path. It then caught L1696.

## Reproduction

Apply the patch, then copy only `bench/mutate_core.py` into a clean worktree at `b29a5981` for the baseline.

`python3 -B bench/mutate_core.py --list`

`python3 -B bench/mutate_core.py -j 4 > mutations.log`

Repeat the matched ten in both trees with the following command.

`python3 -B bench/mutate_core.py -j 2 --only _header_says_private:956:58 --only _note_says_private:1005:57 --only staged_note:411:16 --only _apply:1183:20 --only _sync_private_refs:430:34 --only _sync_private_refs:449:48 --only protected_receipt_refs:531:16 --only _rollback_restore:829:24 --only _rollback_restore:832:24 --only _rollback_restore:834:20`

The matched runs took 451.5s before and 254.7s after under concurrent load. Early test failure accounts for much of the difference.
Use `--suite 'receipt_cli synced_links' --only _receipt_event:2291:12` on the baseline to reproduce an example of a mapping omission. `--suite` replaces the default selection and accepts repetition.
The shipped map incorporates the main expanded selections. Supplementary checks also used `mutation_queue`, `write_log`, `homepage_boundaries`, `user_launcher`, `vault_rebind`, `person_notes`, `ilk_kullanim_kurucu`, `line_endings` and additional updater tests.

For the CPU benchmark, run from `template/.claude/scripts` in each tree.

`python3 -B -m timeit -p -r 7 -n 50 -s 'import beyin_v3_sync as s; e=s.SyncEngine.__new__(s.SyncEngine); e.root=s.Path.cwd(); path=s._hash("a")+".md"; raw=s.render_receipt(dict(event_id="a",refs=["b.md"],harness="manual",summary="ok\n"*8192)).encode()' 'e._receipt_event(path,raw=raw)'`

Three measurements gave 2.75/3.01/2.80 ms before and 1.61/1.67/1.60 ms after. Two-line controls ranged from 136–155 µs before and 138–161 µs after.

## Implementation and risk

- The 223-line standard-library runner maps functions to focused unittest selections, checks clean controls, preserves UTF-8 byte offsets, invalidates same-size bytecode changes and runs each worker in a disposable copy.
- The ten matched mutations cover decomposed Turkish privacy headers, the exact header limit, staging and backup durability, unavailable receipt markers, conflicting device proofs, shortened receipts, and three interrupted archive recovery cases.
- Further tests cover the 501st receipt, backup permissions, managed-header removal, marker durability, rollback ownership, CRLF journal recovery and malformed homepages.
- The sole runtime change removes the repeated conflict-marker scan at `beyin_v3_sync.py` L2253. `parse` immediately invokes `_parse_header`, which performs the identical check on the same immutable text.
- Its new regression failed on the original implementation with two scans instead of one. It also verifies that unresolved conflicts still raise.
- The main maintenance risk is allowing the parser's conflict rejection to change later. The regression covers that contract.

## Remaining survivor judgments

Line numbers refer to the fetched revision. Grouped lines include all 88 residual mutations.

| File / function | Lines | Judgment |
|---|---|---|
| `beyin_v3` privacy normalization | 113,238,248,256,310 | Equivalent boolean handling, overwritten state or redundant assignments. No demonstrated behavioral gain from deletion. |
| `beyin_v3` privacy helpers | 141,220 | Untested dictionary and invalid-input compatibility paths. Keep. |
| `sync` privacy | 991 | Default argument overridden by current callers. Keep compatibility. |
| `sync` receipt protection | 3394,3398 | Missing tests for read-boundary and changing-file behavior. |
| `note_metadata` | 33,385–386,394–396,401–402,405,413,417,419,424,435 | Platform and filesystem behavior needs native coverage. |
| `note_metadata` | 42,372,379,426 | Missing reservation-permission and descriptor-lifetime assertions. |
| `note_metadata` | 55,360 | Temporary-name width has no specified boundary. Directory creation overlaps current callers but supports standalone use. |
| `notes._apply` | 1146,1149,1167 | Missing unchanged-write completion and evidence tests. Retain directory creation pending race analysis. |
| `projections` markers | 380–382,387–388,397 | Missing junction, schema, size-limit and serialization coverage. |
| `projections` synchronization | 406,409,415–416,431 | Missing legacy initialization, origin persistence, retry cleanup and cache-default cases. |
| `projections` publication | 473,476,517,522,539 | Size/race and authorization tests needed. Enlarging a query slice alone overlaps a batch without skipping a receipt. |
| `writelog` | 782,787,792,794,797,799 | Missing destination-link, Windows fallback, durability and concurrent-change tests. |
| `update` homepage | 569,596,599,625–626,628,648–649 | Header boundary, OS flags, ordering and diagnostic limits need coverage. Chunk size and surplus overlap are equivalent for current markers. |
| `update.rollback` | 1550,1600,1605,1608,1625,1627,1641,1652–1654 | Missing installer ownership, import cleanup, malformed settings and retained-registration assertions. |
| `update.rollback` | 1681–1683,1700,1705 | Remaining sort-key increases preserve ordering or introduce ties. Journal schema and moved-hook notices need explicit contract tests. |

## Next steps, in value order

1. **M — Native filesystem coverage.** Expected gain of roughly 10–15 additional meaningful detections. Start with the surviving ACL, reparse-point and Windows replacement sites on native machines.
2. **M — Receipt provenance and source races.** Expected gain of 6–10 detections. Start by changing the source between its size check and read, then verify publication remains withheld.
3. **S — Improve test selection.** Expected gain of up to 32 fewer false survivors in routine runs. Add fine-grained selections for the supplementary cross-checks, beginning with `rollback` and `_apply`.
4. **M — Interrupted update ownership.** Expected gain of 5–8 detections. Begin with a rollback introducing a new module while user-managed registrations remain installed.

I rejected deleting guards solely because they survived mutation, counting timeouts as successful detections, and adding mutant-specific production checks.
I did not run all 648 repository test modules, native Windows/macOS, Python 3.11/3.14, real cloud filesystems, power-loss hardware tests or end-to-end prompt benchmarks.
No user data, dependency, server, credentials, GitHub publication or prohibited file changes were involved.

# PATCH

