# Verdict

Beyin users can open Bugün to see tasks due today or overdue, decision notes updated last week and examples of notes sent to agents yesterday.
On 612 synthetic records, median server time for the opening view fell from 350 to 32 ms and Markdown read calls fell from 712 to 60.
Merge now with Doctor on demand and yesterday’s history clearly marked as partial.

## Measurement

From the repository root, run `python3.14 -I -B bench/web_morning.py` in an isolated temporary environment.
The script creates 500 notes, 100 tasks, 12 decisions, 8 receipts and 3 recorded deliveries in a disposable vault.
It uses a synthetic home, disables spawning and updates, and leaves Git off the fixture PATH.
Each plan gets one instrumented warm-up and nine timed runs, reversing the order on alternate rounds.
The old plan calls Doctor, the full board and receipts. The new plan calls Today and the short receipt list.
Both use the real in-process methods and UTF-8 JSON encoding. The server serializes work.
The shared session/status request, HTTP transport, assets, browser paint and fixture creation are outside the measurement.

| Plan | First median ms | Repeat median ms | Calls | SQL statements | Markdown reads | JSON bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Old opening | 182.68 | 350.15 | 3 | 110 | 712 | 56,941 |
| Bugün | 18.91 | 31.59 | 2 | 23 | 60 | 1,777 |
| Bugün plus Doctor | 185.93 | 321.43 | 3 | 111 | 672 | 1,956 |
| One search for “Bülten” | 97.96 | 179.65 | 1 | 5 | 612 | 7,861 |

Work counts matched across both runs. Reads count successful `Path.read_bytes()` calls on Markdown, including repeats.
Opening took about 90% less time in both runs. Most of the gain comes from deferring Doctor.
Both paths counted the same 50 open tasks. The new view adds up to 11 directly previewable titles.
Search still reads all 612 sources. Its server time excludes the 180 ms typing pause. Enter skips that pause.

## Implementation and review

- [Turkish design](docs/v3/WEB.md) and [offline prototype](docs/v3/bugun.html) use one search box, four questions,
  expandable sources and a single column on phones. Try `bulten`, Escape and the theme button. All examples are fictional.
- `template/.claude/scripts/beyin_v3_web.py` adds authenticated GET `/api/bugun` and a five-item receipt projection.
  The same full supersession graph and internal visibility and freshness checks run before counts and limits.
  Today comes first, then oldest overdue, then other active work. Missing or invalid deadlines are counted separately.
  The previous Monday through Sunday uses decision update dates. An update does not establish when a decision was made.
- Review the read-only join of `turns` and `turn_versions`. A delivery must match ID, path, revision and content hash
  and still be trackable and visible. New turns can replace older evidence. Missing or busy counters omit the section.
  No prompt, session identifier or historical body is returned. Delivery alone cannot establish use in an answer.
- `beyin_v3_web_ui.py` renders the agenda independently of receipts, rechecks previews by ID, and keeps one search
  in flight plus the latest pending query. Doctor runs when expanded. The existing loopback, session, CSP, CSRF
  and read-only write checks are unchanged. No new runtime dependency, hook, persistent cache or write route.

## Verification

75 selected tests passed on Python 3.14 and 19 focused tests passed on Python 3.11 on macOS.
The existing Node test harness runs the shipped JavaScript, including `tests/v3_web_task_board_test.js`.
Run from the repository root with HOME and TMPDIR pointing to a new temporary directory.

```sh
python3.14 -I -B tests/v3_web_test.py WebGuardTest WebPrivacyTest WebReceiptsCoreTest WebWriteTest \
  WebRuntimeChangeTest WebReadOnlyTest WebAssetTest WebLifecycleTest WebReviewTest WebTaskSummaryTest \
  WebTitleTest WebReviewNavigationTest WebInstalledEntryTest.test_standalone_web_status_follows_a_bom_runtime_pin \
  WebInstalledEntryTest.test_release_package_carries_the_web_files_through_the_updater_allowlist \
  WebInstalledEntryTest.test_no_runtime_path_imports_the_web_view
python3.11 -I -B tests/v3_web_test.py WebAssetTest WebReviewNavigationTest WebReadOnlyTest WebTaskSummaryTest \
  WebPrivacyTest.test_receipts_enforce_live_privacy_exclusions_and_missing_sources_before_sync
```

New tests failed before implementation on the missing summary, eager Doctor call, unbounded receipt preview,
missing delivery list and duplicate Enter request. The final rerun includes the duplicate-request fix.
An offline script smoke test also exercised both prototype themes, Turkish folding, hidden detail matches and Escape.

## Next steps in order of value

1. **Reduce search reads (L).** Target tens of source reads per query instead of 612 on this fixture.
   First compare a signature-assisted candidate pass against the existing ranking, rehashing every returned file.
   Require identical results under edits, replacements, privacy changes and homepage dependencies before shipping.
2. **Explain selection (M).** Give a verifiable reason for future deliveries that have one.
   First attach a small reason code to the exact delivered version at selection time, without storing query text.
   Show a reason only when that version still passes the live gates. Leave old deliveries unexplained.
3. **Check phone use (S).** Reduce scrolling and missed actions. First try a 320 px viewport with long Turkish
   titles, both themes, keyboard focus return and a failed preview, then adjust spacing from the observed problems.

## Tried and rejected

- Waiting for all panels kept the agenda behind Doctor. Running Doctor alongside the new view cost nearly as much as before.
- Counting lifetime injections or treating receipt citations as selection evidence could misattribute a newer note.
  The exact-version join sacrifices coverage. The prototype’s fictional selection reason stays out of the live panel.
- A debounce alone still repeated a running search on Enter. The regression test reproduced three calls where two sufficed.

## Not checked

No full suite, real vault, live agent, browser rendering, physical phone, screen reader, Windows, Linux or Python 3.12/3.13 run.
The two installer subprocess scenarios were outside the selected web tests. The package allowlist test passed.
No claim about end-to-end paint time, answer quality or the completeness of yesterday’s history.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted panel showed titles from newly excluded folders.

## Opening cost

| Synthetic records (notes / tasks / decisions) | Old → Bugün, ms | Markdown reads | Bugün with Doctor, ms |
| --- | ---: | ---: | ---: |
| Author, 612 (500 / 100 / 12), repeat | 350.15 → 31.59 | 712 → 60 | 321.43 |
| Review, 41 (31 / 6 / 4) | 82.96 → 9.91 | 47 → 12 | 96.60 |
| Review, 788 (220 / 540 / 28) | 333.91 → 53.08 | 1,328 → 468 | 221.69 |
| Review, 860 (820 / 32 / 8) | 235.33 → 18.98 | 892 → 38 | 202.66 |

I compared the actual pre-lane server at `HEAD~2` with the repaired code on Python 3.11.14.
I used Turkish orchard and irrigation notes, mixed task states, 2/9/11 receipts and four recorded deliveries per vault.
My server medians cover five alternating warm runs including UTF-8 JSON. I counted successful Markdown `read_bytes` calls separately.
Open counts agreed at 5, 450 and 27. Before repairs, Bugün took 9.42, 52.17 and 17.03 ms.

Five warm sequential loopback HTTP runs including HTML, CSS, JS and status gave median openings of
71 → 14, 166 → 42 and 128 → 12 ms respectively. Both larger vaults saved over 100 ms and returned task titles without opening the board.
The small vault saved just 57 ms and response bodies grew from 41,097 to 46,508 bytes.
Most of the saving comes from deferring Doctor. Opening it can cost more than the old dashboard.

## Repairs and checks

- Before sync, exclusions left a task, a decision and yesterday's notes visible. The old preview also returned the body.
  Web reads now apply both exclusion lists before ranking and counting, withhold dependent homepage copies and fail closed on broken settings.
- The old privacy test used `now-private.md`, which tracking skipped by name. It now proves a note appears before being made private.
- With pauses and Enter, typing `sulama` issued six searches in the shipped JavaScript. Replaying them cost 5,160 reads on 860 records.
  I removed automatic searches. Enter or Ara issues one request for 860 reads. All 27 unrestricted search responses matched the baseline.
- A delayed dialog close can no longer clear a newer preview. Missing counter code now leaves the agenda available.
- 45 focused tests passed on each of Python 3.11 and 3.14, including Node UI tests and simulated Windows output.
  Legacy and locked counters omitted history. A simulated older writer replacing a turn cleared its binding. HTTP checks left all Markdown byte-identical.

## Still open

History is partial, each submitted search still scans the vault, and Doctor warnings require opening the section.
No model calls were added. Browser paint, native Windows and a complete installer rollback remain unmeasured.

## Best next step

Benchmark a narrower search against the full scan, requiring the same ranked results after edits and live exclusions.
