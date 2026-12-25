# Resuming work after compaction

## Verdict

Claude Code and Codex users can pick up their own work after compaction even when another session wrote the latest receipt. On a synthetic 1,000-note replay, Beyin restored all six facts once, up from one, and cut Markdown opens from 1,006 to 8. I recommend merging now for better recovery, though the timing runs showed no consistent speedup.

## Measurement

I replayed Claude's PreCompact and SessionStart with source=compact in fresh Python 3.11 processes.
The synthetic vault had 1,000 filler notes, a goal enabled, one edited file, a delivered topic note,
a receipt citing a third file and a newer receipt from a parallel session. Both trees used the same vault.
One warm-up preceded nine alternating runs per tree. Each time is its own median in milliseconds.
One separate untimed pair counted SQLite statements and opens of existing vault Markdown files.

| Metric | b29a5981a | This change |
| --- | ---: | ---: |
| Goal, decision, reason, next step, edited path, delivered note path | Goal only | All six, once each |
| Other session's receipt in the opening | Yes | No |
| UTF-8 context bytes | 770 | 681 |
| Markdown opens across both hooks | 1,006 | 8 |
| SQLite statements across both hooks | 57 | 73 |
| PreCompact, final | 102.83 | 120.08 |
| SessionStart, final | 359.82 | 341.72 |
| Whole pair, final | 481.52 | 464.69 |
| Whole pair, before the ledger fix | 1,006.91 | 871.24 |
| Whole pair, earlier development run | 468.44 | 475.79 |

The 99.2% drop in opens repeated. The final pair took 3.5% less time overall, with 17.25 ms added
before compaction and 16 more SQL statements across the pair. The timing varied with machine load.
The six markers test information delivered to the client. Answer quality was not scored.

```sh
base=$(mktemp -d /tmp/b16.XXXXXXXX)
git archive b29a5981a template/.claude/scripts | tar -xf - -C "$base"
TMPDIR="$base" HOME="$base" python3.11 -B bench/compact_resume.py --before "$base" --notes 1000
TMPDIR="$base" HOME="$base" python3.11 -B tests/v3_compact_resume_test.py
```

On macOS, all 15 tests in `tests/v3_compact_resume_test.py` passed on Python 3.11 and 3.14.
On b29a5981a the same module produced ten failures and two errors (missing handoff file and selector).
On Python 3.11 I also ran the full modules for compact own card (15), receipt head (7), continuity (6),
companion priority (16), opening room (5) and context deduplication (45, split into short invocations).
All 109 distinct tests passed after the fix.

## Implementation and review

Previously, PreCompact reset delivery and fill counters without saving the current work. A compact
opening could recover the session's own Last-Session card, rules, threads and optional goal. It could
repeat the goal already in the card, resurface ambient notes and show the vault's latest receipt from
a different session. The last retrieved topic and observed edits had no dedicated place in the opening.
Context fill remains an optional Stop reminder to update the card and receipt. It writes no summary.

All runtime changes are in `template/.claude/scripts/beyin_v3_*.py`.

- `hook_main` and `dedupe` put a 20-minute handoff in a separate `.compact.json` file in the existing
  session-delivery folder for Claude and Codex. It holds identifiers, hashes, a row number and times.
  No extra user text is saved. A matching compact start consumes it. An expired file can remain until
  cleanup. This works with deduplication off. The local opt-out `[kaydetme]` blocks the handoff.
- `projections` pins the newest matching receipt by timestamp among 32 recent rows, skipping payloads
  over 16 KiB. Replay checks the digest, rendered file, forget marker and existing visibility rules.
- `continuity` uses up to three edits observed before compaction and the last unchanged topic.
  An edit can arrive late if the worker drains before resume. The excerpt quotes the agent's claim,
  favoring explicit decision, reason and next-step lines in long receipts. It redacts before shortening.
  No transcript, prompt trace or model call is needed.
- `companion` fits whole lines after protected content. Hooks avoid repeating a matching card excerpt
  or complete goal line. The optional goal stays opt-in. No Markdown is rewritten by the handoff.
- `docs/v3/RUNTIME.md` describes the behavior in Turkish. The replay lives in `bench/compact_resume.py`.

Unpaired openings keep the old selection. Review the case where the handoff has no usable evidence.
A paired opening still skips the global receipt and general snapshot. Due tasks can use remaining space.
A busy index, revoked permission, changed source, timeout or full opening can leave fields out.
Recent writes may all be to the same file.
Check the live authorization paths and deadline before widening any limit. Three observations can
still require enumerating sources and checking revision history. The file-open count is fixture-specific.

## Next steps by value

1. **M** Recover the correct receipt even after 32 newer parallel writes. Start with a replay containing
   33 intervening receipts, then maintain a per-session receipt pointer during sync with the same live checks.
2. **M** Reduce waiting in vaults with deep edit histories. Instrument the existing write authorization
   for three files with 1,000 revisions each. Compare a source-key lookup against the full policy result.
3. **S** Quantify what users regain with no goal or receipt. Add a replay matrix for card-only, edit-only
   and topic-only sessions and count unique facts and duplicated lines under the smallest client budget.

## Tried and rejected

- Sharing the delivery file broke the clipped-notice test and allowed a notice to overwrite pending work.
  A separate handoff file now shares pruning and safe I/O with the ledger. The regression passes.
- A vault-wide receipt as a fallback surfaced the parallel session's claim. A missing claim is safer.
- Sampling edits before compaction missed queued writes. Saving an event-time boundary lets late drains count.
- A speed claim did not hold up. Alternating runs were more useful than timing each tree in one block.

## Not checked

No personal data, live clients, native summaries, answer generation, real concurrent worker races,
Windows or Linux runs, full suite or long-running soak. Other clients keep their existing behavior.
A client summary can still repeat facts. Unrecorded reasoning and unfinished steps cannot be recovered.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. I would hold the original lane.
The user gets the right workshop decision and next step instead of another session’s shopping update.
The saving in file opens is real. Both of my timing runs showed extra waiting.

## Independent replay

I compared b29a5981a with the two-commit lane on macOS and Python 3.11.
I synced 317 synthetic bird notes, an active decision and a private control before the replay.
A Turkish ceramics question and an editor hook supplied the topic and edit. I drained the queue,
enabled a goal, wrote a plain-language receipt and added a newer receipt from a parallel session.
Each hook ran in a fresh process with workers disabled. I alternated trees after one warm-up.
Times are separate medians. I counted opens and SQL in a separate untimed pair.

| Claude hook pair | Author, 1,000 fillers, 9 runs | Mine, 317 fillers, 7 runs after repairs |
| --- | ---: | ---: |
| Goal, decision, reason, next step, edit and topic paths | 1 → 6 | 1 → 6, each once |
| Parallel receipt shown | yes → no | yes → no |
| UTF-8 bytes | 770 → 681 | 854 → 689 |
| Markdown opens | 1,006 → 8 | 324 → 8 |
| SQL statements | 57 → 73 | 78 → 82 |
| PreCompact, ms | 102.83 → 120.08 | 56.73 → 68.36 |
| SessionStart, ms | 359.82 → 341.72 | 136.11 → 163.02 |
| Whole pair, ms | 481.52 → 464.69 | 193.19 → 231.33 |

Before repairs, five pairs gave 448.64 → 529.73 ms with the same facts, bytes and opens.
The lane skips the general snapshot when it has work to show. That also displaced a useful budget decision.

## Repairs and checks

- An empty Codex handoff hid the only active decision. With 19 fillers it now survives, at 24 opens versus 23 before the lane.
- A newly excluded topic still appeared by name and body as an overdue task before sync.
  Paired openings now check the live policy on related notes too. Public tasks survive and a timeout cannot reveal the excluded task.
- Long receipts lost bold labels and values on the next line. I fixed both and kept plain prose whole when the block fits the 1,200-character preview and the opening.
  With 12 fillers and no parallel writer, the baseline delivered 3 of 5 facts, the lane 2, and the repair 5.
- During a partial update the old renderer lost the rules and the old ledger missed all three resets. Both now work with the new hook.
- I added six regression tests and strengthened the exclusion test. All 74 targeted tests passed on Python 3.11, plus all 21 resume tests on 3.14.

## Still open

- With 43 fillers and a longer unlabelled Codex receipt, only the two paths survived. Context grew from 803 to 1,109 bytes.
- Older and newer hooks on a CRLF vault left Markdown byte-identical. A pair spanning versions still showed the global receipt.
  Rolling back between events left one pending file that the old reader ignored. The new reader accepts it for up to 20 minutes.
- The 32-row receipt window remains. I did not measure model tokens, answer quality, live worker races or Windows behavior.

## Best next step

Teach the receipt writer to label known decisions, reasons and next steps in long Turkish summaries, then replay the 43-note case against the same byte budget.
