# Verdict

On Python 3.14, the Claude Code hook returned the same context with 10.8% less median waiting time for 300 synthetic notes and 22.0% less for 3,000. Python 3.13 gains of 5.5% and 2.4% were small compared with timing noise, and both versions missed the 40% target. I recommend merging now because the hook and worker made 33% and 15% fewer calls on Python 3.14 while preserving the timeout fallback.

## Measurements

macOS, CPython 3.14.10 and 3.13.11, release candidate b29a5981a versus this tree.
Each row pools two independent batches of 13 fresh processes per side, alternating which side goes first.
The hook and its normal worker ran together. Each batch used two new synthetic homes, two syncs,
a warm passage index and the existing compiled code cache. The prompt asked about a Turkish decision.
Each answer had to include the matching internal note, omit the matching private note and avoid pending sync.
All responses matched within each batch after removing the clock. Times run from exec to answer, excluding shutdown.

| Python | Notes | Before ms | After ms | Reduction | Faster pairs / 26 | Batch medians in ms, before → after |
|---|---:|---:|---:|---:|---:|---|
| 3.14 | 300 | 170.06 | 151.73 | 10.8% | 25 | 163.73 → 140.78, 228.74 → 157.93 |
| 3.14 | 3,000 | 318.58 | 248.51 | 22.0% | 21 | 360.34 → 259.88, 292.41 → 241.96 |
| 3.13 | 300 | 156.53 | 147.92 | 5.5% | 15 | 164.12 → 225.20, 154.11 → 146.80 |
| 3.13 | 3,000 | 224.76 | 219.27 | 2.4% | 20 | 215.62 → 188.96, 230.47 → 225.38 |

The first small 3.13 batch regressed. Under shared load, the small pooled 3.13 gains are inconclusive.
Repeat each live command twice, individually, pooling the printed samples before taking each median.
The last two commands run seven separate profiling rounds. The outer flags only isolate the driver.
The driver replaces itself with the live hook to stay within two processes. Each run leaves its new fixture in /tmp.

```sh
python3.14 -I -B -S bench/hook_startup.py --before b29a5981a --notes 300 --runs 13
python3.14 -I -B -S bench/hook_startup.py --before b29a5981a --notes 3000 --runs 13
python3.13 -I -B -S bench/hook_startup.py --before b29a5981a --notes 300 --runs 13
python3.13 -I -B -S bench/hook_startup.py --before b29a5981a --notes 3000 --runs 13
python3.14 -I -B -S bench/hook_startup.py --before b29a5981a --notes 300 --runs 7 --profile
python3.14 -I -B -S bench/hook_startup.py --before b29a5981a --notes 3000 --runs 7 --profile
```

## Where the time went

The profiling driver disables spawning for the foreground, then drains exactly its event in a fresh worker.
Separate passes measure wall time, -X importtime self times and cProfile calls including builtins.
H means foreground and W means worker. Each cell shows before → after. Timings are medians in ms.
Import, regex and application times overlap. Profiling adds overhead and the isolated wall runs include exit.

| Metric | 300 H | 300 W | 3,000 H | 3,000 W |
|---|---:|---:|---:|---:|
| Isolated wall | 214 → 161 | 463 → 90 | 312 → 417 | 268 → 292 |
| Import entries | 173 → 118 | 182 → 129 | 173 → 118 | 182 → 129 |
| Import self time | 232 → 44 | 234 → 68 | 106 → 114 | 118 → 171 |
| Regex compiles | 74 → 40 | 77 → 37 | 74 → 40 | 77 → 37 |
| Regex compile time | 39.3 → 9.7 | 25.8 → 7.7 | 22.7 → 21.1 | 17.3 → 7.8 |
| SQLite opens | 8 → 8 | 10 → 10 | 8 → 8 | 10 → 10 |
| SQLite connect time | 3.6 → 1.8 | 2.5 → 1.5 | 1.4 → 2.9 | 2.3 → 2.4 |
| _prompt_lookup or _sync | 105 → 47 | 32 → 37 | 299 → 524 | 140 → 136 |
| stat + lstat calls | 1,202 → 744 | 958 → 794 | 6,602 → 3,444 | 3,658 → 3,494 |
| Total calls | 164,650 → 116,824 | 120,422 → 74,664 | 594,318 → 519,490 | 220,322 → 174,562 |

Even an identical empty interpreter took 114 → 59 ms at 300 and 41 → 83 ms at 3,000.
With -S those controls took 60 → 36 and 45 → 62 ms. The isolated 3,000-note wall times worsened.
Counts give firmer evidence. Combined calls fell 32.8% and 14.8%. Compiled-module loader calls
fell from 19 to 16 in H and 23 to 22 in W. Each retained two source compilations for bootstrap.

## Implementation and review

Files below are in template/.claude/scripts/ with the beyin_v3 prefix omitted. Groups share some files by hunk.

1. **Local SQLite URIs** in _files, _hook_done, _hook_main, _passage_store, _usage and core.
   Python 3.14 Path.as_uri pulled in urllib.request, HTTP, email and TLS on both paths.
   Quote local path bytes directly. Review drive letters, percent signs, mode=ro and fallback for UNC or older installs.
2. **Foreground imports** in _projects, _bridge, _hook_main and _corrections. Project identity now lives with
   project lookup. Ordinary prompts skip bridge, chat and editing code. Check Antigravity workspace and opt-out handling.
3. **Deferred work** in _sync, _homepages, _projections, _skills, _passage, _companion, _hook_main and core.
   Delay writer, HTML and process imports and compile unused patterns on demand. Review first task write after path loading.
4. **File signatures** in beyin_v3.py. A single no-follow stat verifies the ordinary leaf and its signature.
   Check reparse points and Windows change time. Folder checks and the final source read still apply.

## Verification and limits

tests/v3_hook_startup_test.py passed on Python 3.11 through 3.14 for Claude, Codex, worker, correction and URI cases.
The new probes caught eager imports, and v3_folder_memory_test.py counted two leaf stats before and one after.
Passed the adjacent import, folder memory, prompt signature (three skips), URL noise, companion returning,
skills and correction cue modules. Also passed 24 background warm cases and selected hook timeout, refused spawn,
bridge, synthetic turn, homepage, hook ledger and usage feedback cases. No full suite or three-process warm test.
No Windows or Linux run, cold cache timing, real personal vault, live Codex timing or mixed-version install test.

## Next steps in value order

1. **Reduce worker startup (L)**. Target 30–60 ms. First separate the unchanged scan from queue draining and
   replay changed, newly private and locked fixtures against both paths. Preserve the detached timeout fallback.
2. **Reduce per-note work (M)**. Target 10% fewer foreground calls at 3,000 notes. First count repeated metadata
   normalization by record in _eligible and compare the eligible IDs after each private or revoked edit.
3. **Check launcher flags (S)**. Potential single-digit ms per process on quieter hosts. Start with -S in a
   disposable installed launcher and compare sibling imports, UTF-8 I/O, path isolation and Windows startup.

## Tried and rejected

-I omits the adjacent script path the bootstrap protects. -E ignores user Python environment settings.
The -S control was inconsistent. Kept launch flags unchanged. The sealed cache already reused compiled modules.
Inline sync would lose the worker's ability to finish after the hook returns the previous index.
No sync interval, private-note filter or delivery check was relaxed to meet the target.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted hook lost both context and the
queued event when the projects module was still at the baseline version. It exited with status 0.

## Time to a Claude Code prompt answer

Each cell gives notes, median milliseconds before → after, and faster pairs.
The baseline was b29a5981a throughout. The implementation is in 837ec93d2, one commit below HEAD.

| Python | Author, submitted | My run, submitted | My run, repaired |
|---|---|---|---|
| 3.14 | 300, 170.06 → 151.73, 25/26 | 96, 180.75 → 147.11, 8/11 | 96, 153.80 → 125.05, 14/15 |
| 3.14 | 3,000, 318.58 → 248.51, 21/26 | 1,800, 179.05 → 160.88, 8/11 | 1,800, 203.82 → 175.30, 12/15 |
| 3.13 | 300, 156.53 → 147.92, 15/26 | — | 96, 121.11 → 108.02, 9/15 |
| 3.13 | 3,000, 224.76 → 219.27, 20/26 | — | 1,800, 162.61 → 150.99, 12/15 |
| 3.11 | — | 96, 134.98 → 123.48, 8/11 | 96, 103.22 → 100.28, 7/15 |
| 3.11 | — | — | 1,800, 154.66 → 146.51, 5/15 |
| 3.11 repeat | — | — | 1,800, 158.51 → 141.30, 13/15 |

I used a separate macOS driver, fresh interpreters, alternating order, separate synthetic homes,
two syncs, a warm passage index and one untimed prompt per side. I timed exec through stdout
flush with the normal worker and verified its acknowledgements. Each batch had its own baseline.
Turkish prompts asked for a pottery workshop day or a route stop. Notes varied in length across
17 folders. Context matched byte for byte after masking the clock (542 and 533 bytes respectively).
No matching private text appeared, and the hook added no extra text to the prompt.

On 3.14 the repaired hook saved about 29 ms per prompt (18.7% and 14.0%). That is a real but
small saving beside an agent reply. No batch reached 40% median savings. On 3.11 the larger vault lost 10 of 15
pairs on the first run and only two on repeat. I would promise no speedup there.

## Repair and checks

I reproduced the failure with the baseline projects file. The bridge fallback retried the same
missing imports. I kept project identity in the bridge, deferred its Windows command formatter's
subprocess import and removed the test's ban on loading the bridge. A new test failed before
the fix and now verifies that an older resolver supplies the queued project without prompt text.
The mixed installation returned the right note and queued the correct project after repair.

On 3.11 I reused an old index, made the matching note private with identical size and restored
mtime, then rolled back without syncing. Both versions withheld it and preserved all 96 files.
Targeted checks passed for startup (3.11–3.15), signatures, links, timeouts, project selection
and interrupted writes. Three Windows-only checks skipped. I compared Windows URI spellings
with PureWindowsPath, but native Windows file access and cold-start latency remain unverified.

## Best next step

Repeat the paired 1,800-note test with Python 3.11 on Windows NTFS, including the same-size privacy edit.
