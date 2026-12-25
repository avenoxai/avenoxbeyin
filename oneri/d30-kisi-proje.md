# Verdict

Turkish users can now ask `context --entities` about a person or project and see recent conversations, open tasks, decisions and source notes together.
After tuning, the view found all 18 names with no extras across 28 synthetic notes, and a separate 120-note lookup dropped from 119 Markdown reads to 11 and from 31.52 to 6.39 ms median.
Merge it as an opt-in local view, with source checks for ambiguous names and task ownership.

## Measurements

Run from the worktree root with Python 3.11. All data is synthetic and the benchmark creates its own temporary vault.

```sh
python3.11 bench/context_entities.py
```

The old command had no name directory. The recognition baseline extracts capitalized spans of one to three words, splitting at apostrophes.
Score each corpus separately by exact unique full name after Turkish and accent folding. A fragment counts as a false positive.

| Corpus | Capitalization precision | View precision | Recall before and after |
| --- | ---: | ---: | ---: |
| Development, 12 notes | 9/44 (20.5%) | 9/9 (100%) | 9/9 |
| Challenge, 16 notes | 9/36 (25.0%) | 9/9 (100%) | 9/9 |

The independently written challenge first scored 8/9 precision and recall. A month filter split Eylül Kaya into Kaya.
The final numbers include that fix. Both sets are now regression fixtures. Neither is an untouched estimate of real-world accuracy.

For retrieval, compare ordinary explicit context with the new mode using the same read-only index, five rows and 8,000 characters.
The question was “Ayşe ile en son ne konuşmuştuk?” with eight older calls, three current facts, 108 unrelated notes and one private note.
The script counts work separately, then alternates order over 11 timed pairs. Medians exclude startup, sync and rendering.

| Metric | Ordinary context | Entity view |
| --- | ---: | ---: |
| Median retrieval | 31.52 ms | 6.39 ms |
| Markdown files opened | 119 | 11 |
| Markdown bytes read | 15,603 | 917 |
| SQL statements | 1 | 1 |
| Compact result bytes | 1,997 | 1,420 |
| Current facts in five rows | 3/3 | 3/3 |
| Latest conversation first | No | Yes |

Both paths still read the indexed payloads. The directory without a query verifies all eligible sources. The read reduction applies to named lookups.

## Implementation and review

- `scripts/beyin_v3.py` adds local-only `context --entities`. Omit the query for a directory or supply a name or Turkish question. Jev is incompatible.
- `template/.claude/scripts/beyin_v3.py` filters possible hits after visibility, trust and scope. Review that every retained source still passes path and hash checks, and supersession uses the full index.
- `template/.claude/scripts/beyin_v3_entities.py` derives names from titles, links, project metadata and capitalized spans in two distinct admitted notes. It strips Turkish case endings, groups dated evidence by name and reuses context budgeting and citations. No new persistent state or hook work.
- `scripts/beyin_entry.py` groups terminal output by name and section. `docs/v3/KOMUTLAR.md` covers use and limits.
- Review mixed-person notes first. An unnamed action can inherit the title, equal spellings can conflate people, and the fallback date can be the note's update date. Check the cited source before acting.

All commands below passed individually. The feature module has 11 tests, including a fresh install, exclusion before counting, source edits, same first names and bounded output.

```sh
python3.11 tests/v3_context_entities_test.py
python3.14 tests/v3_context_entities_test.py
python3.11 tests/v3_context_default_path_test.py
python3.11 tests/v3_context_json_audience_test.py
python3.11 tests/v3_user_docs_test.py UserPagesTest ShownCommandsTest.test_the_everyday_commands_run_in_a_fresh_vault
```

## Next steps in value order

1. **M** Reduce wrong task ownership. Label individual evidence rows in a fresh mixed-person corpus, then compare the current fallback with requiring an explicit owner when a note has several names.
2. **S** Make inferred dates easier to judge. Carry the winning date field through each row and mark note-level dates in the terminal.
3. **M** Reduce directory latency in large vaults. First measure parsing versus source verification on a larger synthetic index, then evaluate caching candidate spans per source revision while retaining live admission checks.

## Tried and rejected

- Capitalization alone admitted headings, dates and document names. Requiring a title, local link, project field or corroboration removed that noise on these fixtures.
- Opening every visible file for a named question made the first version slower than ordinary context. Screening indexed text before reopening files cut most of that work.
- Assigning unnamed lines to the only confirmed name moved Onur's task to Duru when a second source was outside the lookup. Unconfirmed names now also inform attribution.

## Not checked

No personal vaults, independent post-fix holdout, large-vault stress run, Windows or Linux checks, Python 3.12 or 3.13 runs, full suite or end-to-end timing.
The timings cover a single warm lookup and the recognition score measures names, not the correctness of every inferred relationship.


# Second opinion of another lane

MERGE AFTER CHANGES (named)

Merge the opt-in view with the attribution, text, privacy and limit fixes below, all applied here.
For a named question I got a better first screen. The installed command took slightly longer.
I would treat the directory as suggestions. Half its entries were wrong on fresh data.

## Independent measurements

Python 3.11.14 on macOS, synthetic data only. Arrows go from ordinary context to entities.
Warm retrieval used 11 alternating pairs, five rows and 8,000 characters on one read-only index.

| Measure | RAPOR | My review |
| --- | --- | --- |
| Exact name precision | 18/18 across 28 notes | 10/20 on 19 unseen notes, capitals alone 10/38 |
| Exact name recall | 18/18 | 10/12 for both methods |
| Named question, warm median | 31.52 → 6.39 ms on 120 notes | 16.85 → 11.52 ms on 188 notes |
| Markdown reads | 119 → 11 | 187 → 71, or 187 → 13 for just “Şule” |
| Compact result bytes | 1,997 → 1,420 | 1,938 → 1,396 |
| Current facts, latest call first | 3 → 3, no → yes | 2 → 3, no → yes |
| Installed human CLI with sync | unmeasured | 217.88 → 228.79 ms, seven alternating pairs |

The name set covered audio production, travel and errands. Scores held before and after my repairs.
The author's capital baseline also found 10 true names on my set but returned 28 extras. Bursa and USB fooled both.
Çağdaş and Nazlı appeared just once and were missed. The author's two fixtures still scored 9/9 each.
I asked “Şule’yle yaptığımız son görüşmede ne konuşuldu?” with 9 older calls, 3 facts, 174 fillers,
one private note and one made private after sync. Only the view surfaced the yellow button request.
The original lane also found all three facts on this question, in 14.50 ms versus 22.13 ms before repairs.
On 85 notes all in project Irmak, both opened 85 files and warm retrieval rose from 6.86 to 9.87 ms.

## Required fixes made and tested

- “Emre Kaya” no longer also selects “Kaya”. In my test, “Emre Gazi” no longer returned “Emre Gül”.
- A named action takes precedence over task participants. An unnamed action with competing people stays off their lists.
  I replaced the assertion assigning “Belgeyi imzala” to Duru by title despite Bora also being present.
- Preserve inline values such as `100` and `500` in evidence, ignore them for recognition and read dates after checkboxes.
- Neither private marker appeared. A query-dependent stale count could disclose matches in formerly public text.
  Named results now return null for that partial count. The directory still reports a total.
- Named searches default to five rows. With sync, compact CLI JSON fell from 5,001 to 1,456 bytes.
  The directory retains 20 rows. Turkish help documents both limits and the uncertainty.

31 focused tests passed, including installation, public JSON and ordinary context. All 188 input hashes held.
The pre-lane engine, revised engine and pre-lane engine again read one index with identical SQLite and note hashes.
I did not exercise the installer rollback, Windows or the full suite.

## Open risk and best next step

Repeated sentence starters outranked Şule. Unlinked names, shared names and inferred task ownership remain fallible.
Next, test requiring a second kind of evidence for repeated sentence-initial words on a new labelled Turkish corpus.
