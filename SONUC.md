# Faster Windows test run

Base `8e0038df` (3.37.0, #2714). Only `tests/`, `scripts/run_v3_tests.py` and `scripts/v3_test_seconds.json` change.

**Result (estimate, no Windows machine here):** 20,417 worker seconds before, about 11,200 after (-45 %).
If the disk fix has only half the effect I measured, about 15,400 (-24 %). With 4 workers: 85 minutes before, 47 to 64 after.
Linux, 3.13, 4 CPUs: the suite takes 1,176 s.

## What made Windows slow
Not process starts. A fit of the Windows seconds of #2714 against counted system calls (all 646 modules) gives about 25 ms
per SQLite flush (210,588 of them), 9 ms per `fsync`, 2 to 3 ms per file change. It explains 80 to 83 % of the differences.

## What changed
1. `tests/quick_disk/sitecustomize.py`: on Windows only, the runner starts tests with a Python that does not wait for the
   physical disk. `fsync` still fails for a bad or read-only handle as before. The product's own files are not touched.
2. `v3_package_helpers.py`: the next test gets the last installation back, compared and repaired, not a new copy.
3. 18 modules rewritten: one installation per class or table, commands in the test process (`tests/v3_in_process.py`) where
   the process is not the subject. Exit codes, encodings, environments and client hooks stay real processes.
4. `v3_test_seconds.json`: all 647 modules, 119 of them new. Windows = CI seconds (mean of 3.11 and 3.13) minus the counted
   flushes, or scaled by the counts for rewritten modules. Linux = old values, new and rewritten modules from my run x 1.64.

| module | Windows s (after: estimate) | Python starts | other processes | file changes |
|---|---|---|---|---|
| line_endings | 843 -> 575 | 1 -> 1 | 0 | 48,276 -> 45,751 |
| update | 757 -> 120 | 310 -> 70 | 24 | 81,201 -> 13,649 |
| install_plan_integrity | 707 -> 211 | 206 -> 14 | 0 | 63,762 -> 30,387 |
| extras_hivemind | 506 -> 309 | 531 -> 43 | 10,596 -> 7,738 | 51,047 -> 36,836 |
| uninstall_user_text | 415 -> 126 | 147 -> 19 | 0 | 48,806 -> 26,244 |
| hook_ownership | 319 -> 99 | 112 -> 22 | 12 | 27,430 -> 13,234 |
| update_recovery_exits | 286 -> 69 | 101 -> 33 | 0 | 23,729 -> 6,947 |
| instruction_block | 235 -> 68 | 71 -> 14 | 0 | 20,165 -> 10,165 |
| install_hook_ownership | 208 -> 35 | 58 -> 3 | 0 | 16,640 -> 5,284 |
| component_exclusion | 205 -> 76 | 65 -> 23 | 15 | 25,749 -> 13,017 |
| hook_bytecode_cache | 179 -> 17 | 154 -> 79 | 0 | 15,432 -> 2,484 |
| install_legacy | 173 -> 66 | 48 -> 15 | 8 | 19,634 -> 14,582 |
| parts_file | 167 -> 48 | 184 -> 27 | 42 | 20,673 -> 9,072 |
| hivemind_remote_exec | 91 -> 53 | 140 -> 8 | 4,072 -> 3,128 | 10,653 -> 8,945 |
| update_after_steps | 89 -> 14 | 42 -> 12 | 0 | 9,022 -> 1,989 |
| install_recipe_verified_package | 84 -> 20 | 26 -> 19 | 3 | 4,726 -> 2,763 |
| hivemind_ledger_provenance, _server_text | 43 -> 17 | 85 -> 20 | 1,400 -> 882 | 4,461 -> 3,374 |

## Proof
- Full suite, 647 modules, 10,031 tests: 3.13 `--jobs 4` and `--jobs 8`, 3.11 `--jobs 4` (before the installer commit) and
  `--jobs 8`. Only `v3_extras_kapak_codex_sandbox_test` fails, as on the base. The runner caps 8 jobs at the 4 CPUs here.
- Same tests and skips per module as the base: 10,027, plus 4 new ones for the helpers.
- 83 mutations of product lines, base against new: 77 fail the same tests, 1 is caught only by the new tests, 5 by neither:
  `defter_degismis` always None, `terminal_mi()` off, `receive.autogc=false` gone, `beyin_v3_exclusions.py:63`, `beyin_v3_update.py:1386`.

## Only a patch
Item 1 cures the symptom in tests. That the product flushes this often on Windows stays as it is.

## Left out
- `ruya_package`, `homepages`, `checkpoint`, `hermes`, `write_log_installed`: they gain from item 1, not rewritten.
- Hivemind git answers from a memory, one uninstall for many cases: faster, but they would have lost checks.
- TEMP on another drive: perhaps faster, but unproven, and it loses the short path (`RUNNER~1`) that is tested by chance today.

## Not checked, and already red
- No real Windows run. Under Wine (3.11) 8 rewritten installer modules end as on the base, 4 of them on the final state;
  the few failures are the same tests in both, mostly links, which Wine lacks. Hivemind and update modules: not under Wine.
- #2714 is red on Windows without this work: checkpoint, hook_bytecode_cache, file_writes, ilk_kullanim_birlikte,
  update_recovery_exits, damaged_file_messages, yakala_alias_identity, moved_vault_hooks (3.11), speed_equal_answer (3.13).
