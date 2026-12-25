b29a5981 test: the download that writes a new file is _download_release now

## REPORT

**Verdict**

`beyin.py hafta` now gives a twelve-line Turkish account of the last seven days, with the same information in a collapsible cockpit card. It distinguishes notes delivered to an agent from notes cited in finished work and explicitly explains the limits of that evidence. The implementation passed all five new feature checks and 286 tests across twelve relevant test modules, with three skips.

**Before and after**

| Synthetic measurement | Before | After |
|---|---|---|
| Five feature checks | 0 passed | 5 passed |
| Weekly report | Unknown command | 12 Turkish lines |
| Week containing 101 receipts | Recap returns 100 | All 101 counted |
| Lesson in the oldest receipt | Omitted from recap results | Shown |
| Top three citation counts | Manual calculation | 100, 2, 1 |
| Twelve deliveries, no weekly citation | No weekly distinction | One distinct note, zero citations |
| Empty week | No weekly report | 12 lines, one suggestion |
| Note made private after sync | No weekly report | Title and linked lesson withheld |
| Repeated source checks for 100 references | 101 in first implementation | 2 |
| Installed empty-week vault and state changes | — | Zero |

Repeat the feature checks from the repository root after applying the patch.

```sh
cd tests
python3 -B -m unittest v3_hafta_test \
  v3_web_test.WebPrivacyTest.test_week_card_shares_cli_lines_and_rechecks_exclusions \
  v3_web_test.WebReviewNavigationTest.test_board_and_cockpit_show_every_task_the_server_sends
```

I ran these same five tests against the fetched checkout with only the test changes present. Three assertions failed and two commands exited with an unknown-command error.

Repeat the wider regression run from the repository root.

```sh
for t in hafta web recap recap_range recap_human ilk_kullanim_mesaj \
  entry_stdout_contract usage_feedback i1161_recap_privacy \
  learning_journey entry journey
do
  python3 -B -m unittest discover -s tests -p "v3_${t}_test.py" || exit 1
done
```

**Implemented**

- One shared report for the installed command, `--json` and authenticated `/api/hafta`.
- Today and the previous six local calendar days, excluding future receipts.
- Citation frequency, distinct recorded deliveries and their overlap, three ranked notes, the latest declared lesson, latest explicitly dated decision, earliest-due open task and one conditional suggestion.
- Existing receipt privacy, live source, visibility, trust, freshness, supersession and usage eligibility rules.
- Read-only index access, no new database, no hook changes, dependencies or network calls.
- The cockpit loads the card separately after its existing requests finish.
- Documentation in `docs/v3/RUNTIME.md`.

**Risks and limits**

A citation is evidence that a source was referenced. It cannot establish that the note improved the answer. The device-local delivery history is bounded, and its overlap with citations does not establish event order.

The report uses the last synchronized index. Newly added notes require synchronization. Changed sources are withheld until verified. Decisions must have explicit dates and `kind: decision`. Open tasks are current, including tasks carried over from earlier weeks.

A large receipt history still incurs a scan. On a separate synthetic fixture with 101 receipts citing one note, the warm in-process median was 52.4 ms for `hafta` and 46.9 ms for the existing bounded recap. I make no general speedup claim.

**Next steps, in order of value**

1. **Dated helpfulness evidence — M.** Enable a genuine weekly positive-feedback count. First establish an opt-in, bounded event representation alongside the existing feedback transaction, with deletion and privacy tests.
2. **Decision coverage — M.** Include explicitly dated companion decisions. Start with synthetic `Last-Session.md` cards and prove that archived, private and duplicated decisions cannot leak or inflate counts.
3. **Large-history performance — M.** Reduce report latency for long-lived vaults. First benchmark 10,000 historical receipts with only 100 in the current week, then evaluate an indexed timestamp projection.

**Rejected**

- Treating lifetime `ok` or citation counters as weekly figures, because their individual timestamps are unavailable.
- Treating delivery as success or estimating time saved.
- Parsing transcripts, adding telemetry, or requiring an external service.
- Limiting the calculation to the newest 100 receipts, which demonstrably loses evidence.
- Creating a persistent weekly summary containing potentially stale private text.

**Unchecked**

Linux and Python 3.12.14 were exercised. Windows, macOS, Python 3.11/3.13/3.14, a real-browser visual inspection and the entire repository suite were not run. Browser behavior was exercised through the existing JavaScript DOM harness and authenticated HTTP tests.

The complete 522-line patch passed `git diff --check` and `git apply --check` in a clean detached worktree at `FETCH_HEAD`. No push, pull request or GitHub comment was made.

## PATCH

