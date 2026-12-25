# Verdict

Claude Code and Codex users can now see a past fix and its source when they report the same error in the same project.
The 60-day replay went from zero proactive reminders to 36 correct reminders in 40 opportunities, with no false alarms in 400 traps and at most one line per session.
Merge the narrow detector after reviewing the client display and session retention trade-offs below.

## Evidence

The synthetic timeline starts on 1 March 2026. It creates 130 Markdown files over 60 days, syncing new evidence before that day's prompts.
There are 440 human turns in 408 sessions. Both clients run the real lifecycle hook against a local SQLite index with worker spawning disabled.
The benchmark credits a reminder only when its single line contains the expected verbatim solution and the right source.
A wrong solution counts both as a false alarm and a miss. The 32 second reports in the same sessions are traps.
There are 32 hand-paired development incidents and 360 traps, then eight incidents and 40 traps by a separate author.
The extra validation files run in separate vaults and do not enter the 440-turn score.

| Run | Correct | False | Precision | Recall |
| --- | ---: | ---: | ---: | ---: |
| Release candidate | 0 | 0 | undefined | 0% |
| First literal error/fix pair, once per session | 39 | 298 | 11.6% | 97.5% |
| First replay including the unseen last eight days | 36 | 1 | 97.3% | 90% |
| Final replay | 36 | 0 | 100% | 90% |

All 40 fixes were already in model context on the release candidate. This measures an earlier user-visible cue, not an improvement in search recall or model answers.
The first false alarm repeated a fix the user had already tried. The next independent set exposed under-recognition of colloquial past-tense reports and a deliberately induced failure.
After those findings I revised the language rules. Treat both revised scores as regression results.
The four misses in the main replay are three generic exceptions without a distinct object and one prose note without a labelled fix.

## Reproduce

```sh
d=$(mktemp -d /tmp/beyin-proactive.XXXXXXXX)
git archive -o "$d/base.tar" b29a5981a template/.claude/scripts
tar -xf "$d/base.tar" -C "$d"
python3.11 -B bench/proactive.py --cold --runtime "$d/template/.claude/scripts"
python3.11 -B bench/proactive.py --cold
python3.11 -B tests/v3_proactive_test.py
```

## Implementation and review

- `template/.claude/scripts/beyin_v3_hook_main.py` matches a current failure against the complete diagnostic, including case and object.
  The evidence must be a single complete note with a labelled past action among the records actually delivered, in the active project.
  It quotes a bounded, screened line in the client's `systemMessage`. Model context, retrieval, ranking, receipts and notes are unchanged.
- `template/.claude/scripts/beyin_v3_usage.py` checks the delivered revision and vetoes wrong/stale feedback before claiming a unique session key in a non-waiting transaction.
  Review the lifetime choice. One 24-hex session digest per interruption persists in the local usage database across compaction and resume.
  No prompt, fix or new path is saved there. Lock contention, unreadable policy or a failed claim means silence.
- `docs/v3/RUNTIME.md` shows the Turkish note format. `bench/proactive.py`, `tests/fixtures/proactive_*.json` and `tests/v3_proactive_test.py` contain the replay, challenges and regression tests.

## Next in order of value

1. **Validate usefulness in the client (S).** Expected gain is a defensible precision estimate for real phrasing. First run a consented, offline pilot scoring the first 100 displayed lines as useful, wrong or redundant without collecting note text.
2. **Promise due today (M).** Catch explicit commitments without reminding users of every due task. Start with already delivered open tasks due on the local calendar day, a named recipient and an explicit first-person promise. Match the recipient in the current prompt. Skip waiting, reassigned and superseded tasks.
3. **Repeat mistake (M).** Prevent one known bad action before execution. Start with a current project correction that quotes both the forbidden command and a verified alternative. Match literal command arguments in a request to run it. Skip quotations, reviews and negation.
4. **Decision conflict (L).** Surface a dated reason before a rollback. Start with the newest active project decision for a single setting and a literal request to set a different value. Cite the date and source. Skip ties, hypotheticals and explicit reversals.

All future cues must compete for the same claim. Prefer an exact active failure, then a forbidden action, then a dated conflict, then a promise. Abstain on ambiguous evidence.

## Rejected and unchecked

- Literal matching alone fired on examples, reports about other people and failed experiments. Fuzzy diagnostic matching would merge different modules, paths or columns.
- A second search could bypass the delivered evidence boundary. The existing context-deduplication ledger expires and resets on compaction, so it cannot enforce this cap.
- No personal data, live client UI, network, model evaluation, full suite, Windows or Linux run. Client display of `systemMessage` and real-world precision remain unverified.
