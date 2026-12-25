# Test suite speed (base e02fdd44, maint/taban-20261225)

| Measured in a Linux container, 4 CPUs, 4 jobs | Before | After |
|---|---|---|
| Full suite, Python 3.11 | 2,371 s (one run) | 1,577 / 1,617 / 1,396 s |
| Full suite, Python 3.13 | not measured | 1,676 / 1,632 / 1,429 s |
| Result of those runs | 0 failed | six of six green, 8,717 tests and 208 skips each |
| Skipped tests | 208 | 208 |
| Test ids from discovery, 3.11 and 3.13 | 8,720 | 8,720, identical list |
| Planted faults caught | 22 | the same 22 |
| Disk flushes, new index up to the first sync | 47 | 23 |

One machine is about a third faster (3.11, mean 1,530 s). The larger gain in CI should come from the split.
The "before" run used a measuring wrapper around the same runner entry point; "after" is the runner itself.

| CI | Before (run 51674182809; dispatch 51653369650, 51577688650) | After: calculated, not run |
|---|---|---|
| Linux, macOS | whole suite in one job, 30-44 min; dispatch 28-40 | 2 parts, about 15 min of tests each |
| Windows | 2 parts, 36-51 min; dispatch one job, 72-86 | 4 parts, about 17-18 min of tests each |

## What each commit brings
- 773db9bf, b064228e: longest module first; `--shard` splits by recorded seconds, not by module count.
- 014694c7 (product): the section label pattern is compiled on first use, 40 ms less per command and hook.
- d4986e60 (product): the update preflight keeps compiled modules for its four probes.
- d32c8fc3, e8b28f9f, 0d6ebb3d: an identical first installation is copied, not run again.
- 8d7e4587: the line ending gates convert each file content once instead of 1,400 times.
- f906835b (product): the tables of a new index are created in one transaction.
- 89b6e742 (CI): the parts above, in the release workflow in a job of its own; publishing waits for it.
  Limits go down: Linux and macOS 45 to 30 min, Windows 90 to 45.

## Risks and limits
- Windows and macOS were not run. Only reasoned about for Windows: path reuse after a delayed delete (falls
  back to another path), long paths (bytecode is then left out: slower, not wrong), copy cost, the gain from
  fewer flushes, and the split, whose Windows seconds are CI log times scaled by the Linux gain.
- More CI jobs: a pull request goes from 7 to 14, a dispatch suite from 6 to 16. The account has 5 macOS slots.
- A copied installation is reused only inside one test process, for the same command, environment, day and
  files. The first one is always a real installer run.
- The seconds file goes stale slowly. That makes parts uneven; no module can be lost, and an unknown one runs.
- Fixed sleeps were left alone: their total is small and they assert that nothing happens in that time.
- `PYTHONUNBUFFERED=1` makes one kapak signal test fail, on the base too. CI does not set it.
