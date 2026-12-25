# Test suite speed (base e02fdd44, maint/taban-20261225)

Status: interim. The proof runs are still going; numbers marked (open) are not final.

| Measured | Before | After |
|---|---|---|
| Full suite, Linux container, 4 CPUs, 4 jobs, Python 3.11 | 2,371 s | 1,577 s (one run) |
| Test ids, 3.11 and 3.13 | 8,720 | 8,720, identical list |
| Planted faults caught | 21 | the same 21 |
| Disk flushes, new index up to the first sync | 47 | 23 |
| Full green runs, 3.11 / 3.13 | - | 1 of 3 / 0 of 3 (open) |

CI before (run 51674182809): Linux and macOS jobs 30-44 min, each of two Windows parts 36-51 min; a
release dispatch ran the whole suite on Windows in one job, 72-86 min. CI after: not measured, no run yet.

## What each commit brings
- 773db9bf, b064228e: longest module first; `--shard` splits by recorded seconds, not by module count.
- 014694c7 (product): the section label pattern is compiled on first use, 40 ms less per command and hook.
- d4986e60 (product): the update preflight keeps compiled modules for its four probes.
- d32c8fc3, e8b28f9f, 0d6ebb3d: an identical first installation is copied, not run again.
- 8d7e4587: the line ending gates convert each file content once instead of 1,400 times.
- f906835b (product): the tables of a new index are created in one transaction.
- 89b6e742 (CI): two parts on Linux and macOS, four on Windows; the release workflow gets the same parts
  in a job of its own, and publishing waits for it. Limits go down: 30 min, Windows 45.

## Risks and limits
- Windows was only reasoned about, never run: path reuse after a delayed delete (falls back to a new
  path), long paths, copy cost, and the four-part split, whose Windows seconds are estimated from CI logs.
- A copied installation is reused only inside one test process, for the same command, environment, day and files.
- Fixed sleeps were left alone: their total is small and they assert that nothing happens in that time.
