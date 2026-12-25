b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

**Ship this as an opt-in experiment for Claude and Codex.** The clean-room hook reduced median waiting by 62%, 40% and 17% respectively, while loading 58% less Beyin Python source. I would keep the current default until continuity, deferred reminders and index freshness have acceptable replacements.

## Measurements

Linux, Python 3.12.14, synthetic Turkish Markdown, installed runtime, warmed passage index, fresh Python process per invocation. Two warmups followed by 50 alternating repetitions per implementation and size.

| Notes | Old median | New median | Reduction | Old p95 | New p95 |
|---:|---:|---:|---:|---:|---:|
| 300 | 212.75 ms | 81.07 ms | 61.9% | 323.25 ms | 127.39 ms |
| 3,000 | 408.03 ms | 244.80 ms | 40.0% | 516.67 ms | 337.65 ms |
| 20,000 | 1,550.05 ms | 1,285.70 ms | 17.1% | 1,791.48 ms | 1,576.79 ms |

A second set of 50 processes per implementation and size measured CPU and imported source bytes independently of wall timing.

| Notes | Old CPU median | New CPU median | Old Beyin bytes | New Beyin bytes |
|---:|---:|---:|---:|---:|
| 300 | 106.44 ms | 79.37 ms | 1,191,002 | 494,796 |
| 3,000 | 231.49 ms | 272.96 ms | 1,191,002 | 494,796 |
| 20,000 | 911.67 ms | 1,211.71 ms | 1,191,002 | 494,796 |

- All measured Python source, including standard-library files observed after probe startup, fell from 2,379,011 to 1,172,997 bytes at every size.
- Bytes count unique executed `.py` source sizes, including cached modules. They do not measure disk traffic, bytecode size or RSS.
- Foreground CPU excludes detached workers. The larger-vault CPU regression is real in these samples. Total lifecycle CPU remains unmeasured.
- Both implementations cited the intended note in **150/150 timed calls** and 150/150 instrumented calls. This establishes a narrow retrieval check, not general answer-quality equivalence.
- The old hook ran its normal worker. Waiting for outstanding queue acknowledgements occurred outside the timing window.

Repeat from the patched checkout:

```sh
git worktree add --detach ../beyin-original b29a5981
python3 -B tests/v3_prompt_benchmark.py ../beyin-original 50
python3 -B tests/v3_prompt_only_test.py -v
```

## Implementation and risk

- 185-line module plus 10 lines of dispatch. The existing 67-line guarded launcher remains shared.
- Append `--prompt-only` as the final argument of the Claude or Codex `UserPromptSubmit` Python command only. Keep the other lifecycle registrations unchanged.
- Run `python beyin.py sync --passages` for initial population. Existing Stop workers consume the compatible metadata queue and perform synchronization.
- Reuses strict search, source freshness checks, visibility, trust, project scope, rendering, feedback warnings and the existing acknowledgement ledger.
- The ordinary path opens the index read-only, disables passage writes, launches no worker and writes no prompt text to the queue.
- Special client envelopes reuse the existing parser. Privacy opt-outs immediately update suppression markers, including chat trace and session goals. Those exceptional paths load additional code.
- Newly excluded directories suppress the entire result if a selected source falls inside them. This deliberately sacrifices recall until sync.
- Seven new integration tests failed against the baseline and passed on Python 3.12 and 3.13. The targeted 3.12 suite ran 41 tests with two skips. The three previous-release comparisons subsequently passed after fetching their tag.
- Verified `git diff --check FETCH_HEAD` and `git apply --check` against a clean detached worktree. Patch is 466 lines.
- Automatic approval review rejected an optional edit to `docs/v3/MODULE-BOUNDARIES.md` as prohibited. I omitted that edit. Usage is documented in the module.

## Missing behavior compared with today's prompt hook

These judgments apply only when the experimental flag is enabled. Other events and default registrations retain their existing implementation.

| Missing or changed behavior | Would users notice? |
|---|---|
| Immediate sync, cadence claim, worker launch and bounded wait | Yes. Newly created or edited notes may wait until Stop or sync. |
| Prompt-time passage cache building, recovery and warming | Yes on cold or large vaults. Repeated searches can remain expensive. |
| Writable database initialization and rollback-journal recovery | Occasionally. An uninitialized or interrupted index yields silence until repaired. |
| Prompt-triggered checkpoint processing, skill mirroring, health refresh and acknowledgement maintenance | Eventually. These wait for another worker. |
| Previous-topic resolution, saved evidence, current-topic writes and project-change veto on inherited topics | Yes. “Bunu biraz daha detaylandır” loses automatic continuation. |
| Query-triggered project rule injection | Yes for configured project rules. Explicit search scope remains. |
| Optional Jev advisor and its additional search pool | Yes for users who enabled it. |
| Latest receipt summary, learning review and receipt-only delivery | Yes, especially across related tasks. |
| Deferred receipt and knowledge reminders, pending reminder cleanup and delivery | Yes. Context-mode reminders can remain pending. |
| Receipt write-count notices and missing-receipt coverage warnings | Yes for enabled users. |
| Session delivery deduplication, repeated-passage suppression and receipt deduplication | Yes when enabled. Repeated prompts can repeat notes. |
| Parallel-session presence and other-session notices | Yes for concurrent sessions. |
| Correction cue tracking and rule-change signatures | Later. Unsaved correction reminders can disappear. |
| Chat-trace turn counting, hints and receipt-based counter resets | Yes when enabled. Opt-out suppression remains. |
| Session goal capture and replay | Yes when enabled. Existing goals are untouched. |
| Previous-turn feedback hints, injection counters, feedback targeting and missed-delivery tracking | Yes for feedback users. Existing version warnings remain. |
| Unmatched-term reporting and explanatory abstention messages | Sometimes. Low-coverage results are silently withheld. |
| Cross-vault, sync-health, skill-conflict and receipt-view warnings | Yes when something is wrong. |
| Distinct timeout, lock, permission, malformed preferences and stale-index diagnostics, error files and once-per-session warnings | Yes during failures. The experiment returns `{}` quietly. |
| Metadata checkpoint for an explicit `[kaydetme]` or `[nosave]` turn | Mostly invisible. The experiment suppresses retrieval and that event entirely. |
| Nonstandard argument spellings, general worker modes, bridge metadata mode and harness-specific mappings | Yes if misconfigured. The flag supports native Claude and Codex prompts only. |
| Ordinary synthetic events remain queued, but optional notices on those events are omitted | Rarely. |
| Dedicated Hermes receipt-gate output and Antigravity, Pi, Kiro, OMP and OpenCode contracts | No for existing installations. They must keep their original commands. |

## Next steps, in priority order

1. **L — Remove the full-index search pass.** Largest potential gain at 20,000 notes. First profile `_signed_records`, `_eligible` and passage loading separately, then prototype candidate-first reads with identical privacy and ranking tests.
2. **M — Restore local continuity.** Expected improvement in follow-up answers. First measure the existing continuity resolver independently and retain only verified delivered-source references.
3. **M — Restore deferred reminders and freshness signals.** Expected prevention of silent workflow regressions. First add a bounded Stop-produced state snapshot containing pending notices and sync generation.
4. **S — Extract shared client parsing and rendering primitives.** Expected lower import cost on wrapped prompts and less duplicated behavior. First move the pure envelope helpers into a small shared module with differential tests.
5. **M — Investigate foreground CPU regression.** First compare read-only versus writable passage access using identical frozen fixtures and per-function profiles.

Rejected raw SQL ranking, trusting cached snippets without live verification, storing prompts for deferred processing and replacing the default hook immediately. Each would weaken an existing user-facing guarantee.

Not checked on Windows, macOS, Python 3.11 or 3.14, real agent sessions, real notes, adversarial concurrent source changes, the entire repository suite, cold-cache latency distributions or broad relevance benchmarks. No push, PR or GitHub comment.

# PATCH

