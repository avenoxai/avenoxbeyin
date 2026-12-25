# Verdict

Obsidian users can run `python3 beyin.py obsidian` once to get a Turkish dashboard for tasks, decisions and recent work. Across eight synthetic searches, unwanted dashboard matches fell from five to zero while all four control queries kept the correct source first. Merge the opt-in example now and verify it in Obsidian before making it the default.

## Measurements

Run `python3.11 bench/obsidian.py` from the checkout. It creates two temporary vaults, runs V3 sync, then alternates nine warmed batches of eight explicit local retrievals per vault. The baseline copies the previous optional `Calisma-masasi.md` example. The other vault uses only `Beyin.base`. The retrieval engine is identical in both.

| Metric | Markdown example | Native Base |
| --- | ---: | ---: |
| Searches returning the dashboard | 5/8 | 0/8 |
| Expected source first on four control queries | 4/4 | 4/4 |
| Indexed dashboard payload in SQLite | 2,453 bytes | 0 bytes |
| Private decision returned | 0/8 | 0/8 |
| Median batch, first run | 11.714 ms | 9.470 ms |
| Median batch, repeat | 20.994 ms | 14.820 ms |

The four controls target one task and one decision with two queries each. The other queries use words common in a dashboard. Removing a spurious match can leave an empty answer. These timings exclude CLI startup, sync and Obsidian rendering. The counts repeated exactly. The clock varied too much to promise a general speedup.

The same fixture has 70 receipts over 14 days, 14 generated daily pages, one outcomes page and four ordinary Markdown files. Applying the suggested graph regex to those paths leaves 4 of 89, including the personal journal, and 0 of 70 hash names. This models the manual filter. The previous guide also offered an unanchored filter. The new one preserves nested namesakes and `knowledge/v3/journey.md`.

## Implementation and review

- `scripts/beyin_entry.py` dispatches a static example before opening the index. `template/.claude/scripts/beyin_v3_obsidian.py` ships in the existing release allowlist. Exclusive creation preserves an existing `Beyin.base`. The command leaves settings, Markdown and receipts untouched.
- `docs/v3/examples/obsidian/` contains the matching Base, optional `Pano.md` with three named embeds and Turkish instructions. The optional page uses `generated: true` to keep its instructions out of retrieval. Keep personal writing in a separate note. The command creates only the Base.
- Review the file and property filters first. The example deliberately covers direct children of `tasks`, `notes` and `knowledge`. It skips tags and unfamiliar keys because they can carry privacy markers. Bases cannot enforce index exclusions or resolve superseded records. Treat this as a local view. The recent-work tab links only generated daily indexes in the default and flat layouts. It stays empty with daily output off.
- `scripts/install_v3.py` and `template/📋 Templates/` give new person forms list aliases and use quoted Obsidian insertion dates in the templates. Nested `facts` still requires source mode. `SETUP.md` distinguishes legacy setup tokens from native date variables. The shared template quotes dashboard and rules dates and replaces three broken folder links with note targets. All four dashboard links resolve.
- The release test in `tests/v3_obsidian_home_test.py` installs a local ZIP under a synthetic home, compares the example bytes and snapshots the tree around help, creation and a rerun with edits. Tests exercise V3 writers, private receipt withholding and all three daily layouts. A small Python model checks the predicates against fixtures.

## Verification

All 25 focused checks below passed. Run each command individually from the root with an empty temporary HOME and TMPDIR.
```sh
python3.11 tests/v3_obsidian_home_test.py
python3.11 tests/v3_obsidian_guide_test.py
python3.11 tests/v3_person_notes_test.py
python3.14 tests/v3_stdlib_imports_test.py
python3.14 tests/v3_ilk_kullanim_mesaj_test.py HelpTest.test_help_is_a_short_turkish_list_and_the_full_one_stays_reachable HelpTest.test_the_listed_commands_are_the_ones_the_parser_has
python3.14 tests/v3_user_docs_test.py UserPagesTest.test_links_and_anchors_lead_somewhere ShownCommandsTest.test_the_everyday_commands_run_in_a_fresh_vault
python3.14 tests/v3_journey_test.py JourneyMonthlyCountsTest.test_excludes_rules_history_mtime_fallback_undated
```

## Next steps in order

1. **S · Verify the actual UI.** Catch rendering or privacy mistakes before wider rollout. Open a disposable vault with the two shipped files, one active task, one private decision and a generated day. Check all embeds, sorts, source links and graph results in reading mode.
2. **M · Cover more real folders.** Let users include nested projects without broadening every query. Start with an explicit list of exact additional folder paths and fixtures for private siblings and templates.
3. **M · Recover tagged decisions safely.** Start with paired cases for ordinary tags, Turkish privacy aliases, mixed case and nested tags. Compare the desktop results with V3's privacy normalization before relaxing the filter.

## Rejected

The previous inline Markdown dashboard entered agent search as a note. A separate Base avoids that row. Renaming receipts would break their identity. Automatic graph settings or daily template edits could override the user's choices. A vault-wide view could list private material and raw receipt summaries.

## Unchecked

No Obsidian desktop, mobile, Dataview or Templates UI, no GUI timing, no live vault, no network and no full suite. The model cannot verify Obsidian's YAML parser, expression semantics or property type inference. Windows and Linux were not exercised here.


# Second opinion of another lane

MERGE

Keep the repaired dashboard opt-in. It saves people from reading query code when
they replace the old example. Running the command alone leaves old hits intact.
I reviewed both commits because HEAD adds only RAPOR.md.

## Markdown example → Base alone

| Measure | Author | My small vault | My larger vault |
| --- | --- | --- | --- |
| Dashboard returned | 5/8 → 0/8 | 5/12 → 0/12 | 5/12 → 0/12 |
| Correct source first | 4/4 → 4/4 | 6/6 → 6/6 | 6/6 → 6/6 |
| Indexed dashboard bytes | 2,453 → 0 | 2,453 → 0 | 2,453 → 0 |
| Empty searches | unreported | 1/12 → 6/12 | 1/12 → 6/12 |
| Median batch, ms | 11.71 → 9.47 | 18.35 → 18.50 | 391.19 → 377.18 |
| Graph paths before and after regex | 89 → 4 | 34 → 9 | 194 → 169 |

Python 3.11.14, nine alternating warmed batches of explicit local retrievals.
Each vault had two concert tasks, two decisions, one private scholarship decision,
a journal, 18 receipts over six days and either 3 or 163 unrelated workshop notes.
Six specific Turkish searches and six broad ones made up each batch. Two extra
probes for the private title and body returned it zero times in all four setups.
The graph regex kept the private filename. Timing ranges overlapped.

Both files together gave 5/12 dashboard hits. Neither file gave 0/12.
Across twelve searches, reported context fell from 14,695 to 2,345 characters.
All five removed hits became empty results. The installed CLI also lost five hits,
but starter notes still appeared on two of those searches. “Bu hafta bekleyen işler”
went from 2,064 characters of dashboard output to a 27-character no-match message.
No additional task surfaced. The author's fixture reproduced with four new empty answers.

## Repaired and verified

- Sync refused five decisions with nested private visibility. The filter model
  admitted 5/5 before repair and 0/5 after. The Base now checks visibility directly,
  skips object values and excludes inline tags on tasks and decisions. This also
  hides ordinary `facts` notes. The CLI warns that index exclusions do not apply.
- Documented and tested replacing only the old example, keeping personal text searchable.
  Restored the personalized dashboard title. Fixed an alias test that wrote invalid
  `[Baran Tekin] []`. It now checks sync success before checking both search modes.
- The benchmark measures control hits and empty answers. Optimization no longer skips sync.
  All 15 focused checks passed. Two local upgrade and rollback cycles from pre-lane
  code preserved the edited Base, an edited legacy person template and a CRLF note.

## Open

The Python model cannot prove rendering or privacy. Obsidian documents that
[`file.properties` may not refresh automatically](https://obsidian.md/help/bases/syntax).
Existing Bases stay user-owned and receive no filter updates. Redirected cp1252
output passed on macOS. Windows and the Obsidian UI remain untested.

## Best next step

In a disposable desktop vault, open all three embeds and change a visible decision
to private. Check that its title disappears immediately and stays absent after reopening.
