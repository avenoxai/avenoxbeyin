b29a5981 test: the download that writes a new file is _download_release now

## REPORT

### Verdict

The three highest-ranked functions accounted for 4,512 lines and 1,535 branches, and all three have been decomposed into named operations. Across the product, excess function length fell 38.4% and excess branch count fell 9.2%, with identical results in 8,443 generated differential cases on each of two Python versions. I recommend the refactoring, with particular review of installer state transfer and CLI dispatch, and make no claim of faster execution or better retrieval.

### Measurements

The analyser scanned 164 tracked Python modules under `scripts/`, `template/.claude/scripts/` and `extras/`, excluding tests.

| Original rank and function | File commits | Score | Lines before → after | Branches before → after |
|---|---:|---:|---:|---:|
| 1. `scripts/beyin_v3.py:3076 main` | 477 | 8200.48 | 2245 → 79 | 705 → 29 |
| 2. `scripts/beyin_entry.py:1636 human_result` | 338 | 4978.36 | 1258 → 39 | 508 → 11 |
| 3. `scripts/install_v3.py:1613 _install` | 231 | 3161.40 | 1009 → 214 | 322 → 77 |

| Product-wide metric | Before | After |
|---|---:|---:|
| Functions | 5689 | 5771 |
| Longest function | 2245 | 1312 |
| Most branches in a function | 705 | 263 |
| Most branches within the three changed modules | 705 | 88 |
| Sum of lines exceeding 150 per function | 9286 | 5719 |
| Sum of branches exceeding 12 per function | 7557 | 6861 |
| Functions exceeding 150 lines | 42 | 48 |
| Functions exceeding 12 branches | 523 | 562 |

The last two counts increased because some extracted helpers still exceed the thresholds. Production code grew by 421 net lines and 82 functions.

Baseline findings include 140 functions with identical substantial bodies across modules, 151 apparently unset parameters in 132 functions, 1,620 potentially silent handlers, 10 broad silent handlers around possible writes, 19 single-use forwarding wrappers and two functions reached only through a detected forwarder.

The ten possible write failures warrant individual inspection. Some concern optional evidence or disposable state. Static analysis alone cannot establish that user data was lost.

### Reproduction

From the patched checkout, using an unused sibling directory for the baseline, run:

```sh
git worktree add --detach ../base b29a5981
python3 bench/code_health.py ../base --top 13
python3 bench/code_health.py --top 13
python3 bench/code_health.py --only write_risk --sort changes
python3 tests/compare_refactor.py ../base
python3 -m unittest discover -s tests -p v3_code_health_test.py
python3 scripts/evaluate_v3.py
python3 scripts/run_v3_tests.py --jobs 5
```

- Linux Python 3.12.14 and 3.13.5 each matched all 8,443 generated observations.
- 8,311 formatting cases cover paired doctor findings and command/status combinations.
- 102 CLI observations cover Turkish filenames, private content, stale edits, context variants, receipts, replay and failures. The private marker stayed absent from responses and its original bytes survived.
- 30 installer observations cover exclusions, conflicting changes, deleted files, restoration and uninstall. Both versions shipped the same payload for comparison. Results, file hashes and modes matched.
- All five new tests passed on both interpreters. The structural regression test failed for each original module. A clean application of the patch passed 132 focused tests.
- The 16 frozen evaluation scenarios produced byte-identical reports, 100% recall@5 and zero privacy canaries.
- The full suite started before the new tests were added. It ran 647 modules in 1,926.8 seconds, with 9,852 passes, 184 skips and two failures out of 10,038 tests.
- Both failures reproduced on clean `b29a5981`. The Codex process-tree timeout test encountered an unreaped zombie under container PID 1. A temporary Linux child subreaper allowed all 70 tests in that module to pass. The source snapshot test counted two `is_relative_to` calls on Python 3.12, where it expected one. All five tests in that module passed on Python 3.13.

### Implementation and risks

- `bench/code_health.py` uses AST bodies, local decision counts, call sites and full-history non-merge commit counts at current paths. It supports JSON, finding filters and separate risk/churn ordering.
- Risk is branches plus one point per started 15 lines, three per silent handler, twenty extra per possible silent write, three for a duplicate body, and one per unset parameter or wrapper finding. Multiply by `log2(2 + file commits)`. These weights are explicit review priorities, without statistical calibration.
- `_Command` owns invocation state and separates setup, preferences, diagnostics, context, command families, completion and failure. The existing `finally` write log remains. Future commands must be routed consistently. Preferences still spans 397 lines including nested helpers.
- `_DoctorReport` separates eight report sections. Command-specific formatting retains precedence over status fallbacks. The main risk is an unexpected formatter returning `None`.
- `_InstallRecord` and `_InstallFiles` separate ownership, recovery, legacy policy, exclusions, planning, validation and manifest creation. The transaction and lock ordering remain intact. Mutable planning state and restoration order deserve review.
- `git diff --check` passed. The 1,264-line patch below was produced with `GIT_DIFF_OPTS=--unified=1 git diff --binary FETCH_HEAD`, checked with `git apply --check` in a clean `b29a5981` worktree, applied in another clean worktree and compared byte-for-byte.

### Next ten, in baseline rank order

| Rank | Target | Expected gain | Effort | First concrete step |
|---|---|---|---|---|
| 4 | `beyin_v3_bridge._main` | Easier client compatibility changes | M | Separate configuration loading and replay captured synthetic events across harnesses. |
| 5 | `companion.context` | More predictable context allocation | L | Extract `share` allocation and freeze boundary-budget outputs. |
| 6 | `beyin_v3.hook_reconcile` | Lower risk of overwriting unrelated hooks | L | Separate the write plan and compare preserved configuration bytes. |
| 7 | `hook_main.main` | Easier deadline and fallback tuning | L | Replay synthetic events with a controlled clock. |
| 8 | `yakala.popup` | More testable capture behavior | M | Extract clipboard prefill and selection handling from GUI creation. |
| 9 | `beyin_entry.main` | Consistent startup and exits | M | Freeze embedded, human and JSON exit behavior in a matrix. |
| 10 | `sync.SyncEngine._sync` | Lower transaction and deletion risk | L | Extract ownership reconciliation with unreadable-source fixtures. |
| 11 | `checkpoint.run_checkpoint` | Easier privacy and partial-write review | M | Generate mixed requests and compare dry-run and live results. |
| 12 | `compact._compact_files` | Safer archive and backup changes | L | Compare planned and actual archive hashes before extraction. |
| 13 | `beyin_v3.hook_paths` | More consistent stale-path diagnosis | S | Extract adapter inspection with Windows and POSIX path fixtures. |

### Rejected and unchecked

I rejected automatic duplicate removal because some standalone modules deliberately carry their own implementation. I also rejected deleting apparently unused defaults, changing optional exception handling, and imposing the analyser's thresholds as mandatory CI gates. Dynamic calls, external consumers, renamed file history and indirect writes limit the analyser's precision.

Windows, macOS, Python 3.11 and 3.14 were not exercised. The generated comparisons do not cover every migration, interruption, concurrent filesystem operation or live coding-agent integration.

## PATCH

