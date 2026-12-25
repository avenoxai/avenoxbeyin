# Verdict

Claude Code and Codex users can fix five kinds of doctor findings with `beyin.py onar`, approve hook changes once and undo with `beyin.py onar --undo`.
Across seven synthetic trials, median repair time fell 93% from 739 ms to 52 ms, and file reads fell from 214 to 20.
I recommend merging now, with the five findings chosen from test coverage because real-world frequency is unknown.

## Measurements

Run `python3.14 -B bench/onar.py` from the checkout. It uses only disposable installations and a synthetic home.
Each fixture has 100 private Markdown notes, three damaged reports, one stale Claude Code command and missing Codex registrations.
The baseline runs doctor, moves the three bad reports aside and runs hook-reconcile.
The new path runs `onar --yes`. Both paths must clear the five findings in a fresh doctor result.
The benchmark checks undo separately. Setup, verification, Python startup and time spent reading or answering prompts are excluded.
One warm-up pair precedes seven pairs in alternating order. These are in-process medians on this shared machine.

| Work | Before | After |
| --- | ---: | ---: |
| CLI calls plus manual moves | 2 + 3 | 1 + 0 |
| Elapsed milliseconds | 738.64 | 51.50 |
| File read calls | 214 | 20 |
| Bytes read | 40,430,264 | 7,137,616 |
| SQLite statements | 77 | 3 |

Read counts cover successful Path.read_bytes and Path.read_text calls under the fixture, with text counted as UTF-8.
Statements come from SQLite trace callbacks. Neither counter measures OS-level disk traffic.

## What ships

- `scripts/beyin_v3.py` shares doctor's JSON reader, hook path and registration checks, installer ownership checks and the hook merge with hook-reconcile.
- `template/.claude/scripts/beyin_v3_onar.py` uses the updater lock, private state backups and checked atomic file writes. A no-op keeps the last undo available.
- `scripts/beyin_entry.py` adds the Turkish prompt, three-line result, help and a doctor hint. `docs/v3/KOMUTLAR.md` covers use and undo.
- `onar --plan` previews. Without asking, onar sets aside malformed hook-health.json, hook-error.json and receipt-gaps.json. The last follows the receipt gate.
- One yes covers stale paths and missing registrations for local Claude Code and Codex hooks. Only a previously observed client gets missing entries back. Pipes and JSON never imply approval.
- Everything else stays manual, including valid errors, notes, preferences, privacy rules, conflicts, global hooks, changed runners, queues and SQLite rebuilds.
- `onar --undo` restores original bytes or absence. Newer edits survive, and the backup remains under state/onar with a .kept suffix. A changed hook makes undo partial with exit 1.
- Review the two settings-file merges and the write order. The journal precedes the first change. A failed batch can require undo. The updater lock cannot exclude arbitrary external editors.

Selection used repository coverage as a proxy. Of 651 pre-existing tests/v3*.py files, 140 mention doctor.
Among those, 17 mention hook-health.json, 15 hook-error.json, 7 receipt-gaps.json, 12 hook_paths and 9 hook-reconcile.
These overlapping counts indicate relevant code paths. They cannot establish a field-frequency ranking.

## Verification

All 15 onar tests passed on Python 3.11 and 3.14. They include an installed CLI round trip, byte-for-byte recovery, denied consent, a write failure, a changed runner and later edits.
The focused doctor language (18), help (2) and hook reconciliation (2) tests also passed on Python 3.14.

```sh
python3.11 -B tests/v3_onar_test.py -q
python3.14 -B tests/v3_onar_test.py -q
python3.14 -B tests/v3_doctor_human_language_test.py DoctorHumanLanguageUnitTest -q
python3.14 -B tests/v3_ilk_kullanim_mesaj_test.py HelpTest.test_the_listed_commands_are_the_ones_the_parser_has HelpTest.test_help_is_a_short_turkish_list_and_the_full_one_stays_reachable -q
python3.14 -B tests/v3_hook_reconcile_test.py HookReconcileTest.test_hook_reconcile_noop_when_valid HookReconcileTest.test_reconcile_writes_a_deleted_hook_file_again_with_beyins_entries_only -q
```

## Next steps by value

1. Validate prioritization (S). Improve coverage of real support cases by classifying a maintainer-supplied, anonymized sample by doctor finding code.
2. Handle missing indexes (M). Save one manual sync for new installs. First isolate index-only builds in a temporary state with identical exclusions, then prove undo cannot discard later SQLite writes.
3. Reduce repeat reads after interactive approval (M). Save one install-record parse per accepted prompt. First measure that path separately and test replacing the manifest during consent.

## Rejected approaches

Calling hook-reconcile wholesale can also rewrite launchers, adapters, state pins and the install record. Those changes exceed the single hook approval.
Full sync can replay pending source writes, refresh views and drain events. Restoring five files cannot undo that work.
Resetting damaged preferences can re-enable automatic context. A valid hook failure must remain visible.

## Unchecked

No full suite, live clients, personal vaults, network, native Windows or Linux runs, or power-loss testing.
The benchmark measures the combined five-finding scenario. It does not predict savings for a single problem or measure how often each occurs.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. At a968a071d, approving one stale path
could overwrite a working command, and undo ignored later changes in hook ownership.

## Five findings together

| Median | Author, 100 notes | My first run, 37 notes | My final run, 241 notes |
| --- | ---: | ---: | ---: |
| Doctor + three moves + hook-reconcile | 738.64 ms | 317.54 ms | 228.15 ms |
| onar --yes | 51.50 ms | 53.23 ms | 35.59 ms |
| Reduction | 93% | 83% | 84% |
| Successful Path reads, old → new | 214 → 20 | 227 → 20 | 295 → 20 |
| onar with simulated approval | unmeasured | 91.11 ms | 71.31 ms |

I used Python 3.11, one warm-up and five alternating trials per path, in process.
The baseline used the pre-lane CLI from HEAD~2. I mixed public and private Turkish
gardening notes, broke three reports differently, removed Claude registrations
and gave Codex a stale state path. A fresh doctor cleared all five findings.
Undo restored all five files byte for byte. The private marker stayed out of repair output.

## What a user would feel

Once doctor had run, the old steps took 90.85 ms against 71.31 ms with immediate
approval on 241 notes. Avoiding three manual moves is the meaningful saving.
On 11 choir notes with one stale Codex path, I timed seven installed CLI runs
per path including Python startup. Hook-reconcile took 174 ms, onar --yes 182 ms,
and onar --plan followed by --yes 367 ms. Human output fell from 425 to 136
characters for the direct repair. I found no speed advantage for that single fault.

## Repairs in this worktree

- Match stale commands individually. Keep a valid sibling interpreter and leave
  custom launchers or ambiguous wrappers for manual review, even on the same event.
- Preserve explicit false values at both hook levels instead of adding registrations.
- Respect later ownership and receipt-gate changes during undo. Keep skipped backups.
- Skip the second hook scan for report-only writes while rechecking report policy.
  With one damaged report and eight sewing notes, seven paired trials went from
  66.00 to 53.41 ms and 23 to 14 reads, halving bytes read from 14 MB to 7 MB.

All 21 repair tests passed on Python 3.11 and 3.14. The 18 doctor language tests
and a reconciliation no-op passed on 3.11. A synthetic pre-lane install, upgrade,
repair and version rollback preserved the private note, custom hook and user field.
The old CLI lacks onar, so the surviving journal needs a newer CLI for undo.

## Open

A shared Windows command survived on macOS. Native Windows, live clients and
fault frequency remain untested. External editors can still race the final write.

## Best next step

Run the installed single-fault repair and undo on Windows with a Turkish path
and both command fields present, checking that the other platform's command survives.
