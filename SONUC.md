# Review for 3.37.0: Windows junctions, reparse points, hard links, symlinks (52 pull requests)

Base: `maint/train-20261225-3370` at 7f2b7742. **0 merged, 52 to close, 2 of them with a smaller patch of ours.**
Nothing under template/, scripts/, extras/ or tests/ changed on this branch; only `patches/`, `replies/` and this file.

## The question first: where does an ordinary link hurt?
A synthetic vault ran through 24 real commands (sync, triage, lint, context, note-create, note-edit, workspace ...), with
simulated junctions to another disk and into `900-Kasa`, on 3.11 and 3.13, plus reading the code behind every pull request.
- **Write outside the vault: nowhere in the current V3 code we tried.** Note, task and workspace writes check the resolved place first.
- **Index and automatic context: safe.** They never showed a note from behind a junction.
- **Private titles: `triage`.** It enters a junction inside a knowledge or task folder and prints the titles there.
- **Stops working: `triage`** ends with an error when the knowledge folder itself is a junction to another disk.
- **Text not saved: phone capture** is refused (400) when the inbox is a junction to another disk.

## Apply before the release (order does not matter)
- **`patches/2678.patch`**: the two `triage` cases, with the existing `_path_redirected`. Three conditions and two tests.
- **`patches/2637.patch`**: the capture goes to the next inbox or a new 000-Inbox. One condition and one test.
If you do not apply them, change the replies 2678, 2637, issue-2677 and issue-2636: they promise 3.37.0.
#2678 and #2637 are not merged: #2678 also skips OneDrive folders, #2637 adds one more copy of the helper.

## The reason for most of the rest: OneDrive
Many of them test `FILE_ATTRIBUTE_REPARSE_POINT`. OneDrive folders can carry that bit too. The tag in `os.lstat` is right:
CPython keeps it only for real links (read in the 3.14 source). `_path_redirected` uses the tag. `DirEntry.stat` does not filter it.
Simulated OneDrive vault, before and after the pull request:
#2535 no `beyin.py` command starts. #2523 no new workspace. #2549 inbox gone from triage. #2613 0 notes. #2678 0 tasks and
0 notes. #2543 Hermes plugin not loaded. #2593 Kiro hook silent. #2533 hook file refused. #2615 undo sees no note.
#2521 most link targets missing. #2579 private folder not listed. #2672 no cache.

## Decisions (all close)
| Reason | Pull requests |
| --- | --- |
| Beyin's own state folder or cache, no threat | #2537 #2551 #2571 #2587 #2647 #2649 #2672 #2674 #2701 #2703 #2705 |
| Rüya's internal files | #2581 #2583 #2585 #2621 #2623 #2629 #2631 #2633 #2643 #2670 #2684 #2688 |
| Beyin's own scripts, nobody links them; OneDrive risk | #2533 #2535 #2543 #2589 #2593 #2686 #2697 #2699 |
| Already refused, or only names and counts | #2521 #2523 #2549 #2555 #2557 #2577 #2579 #2613 #2615 #2617 #2641 |
| Would stop a link that works today | #2525 #2569 #2639 #2682 |
| Old V2 code | #2625 #2627 |
| Developer tool; cover tool (breaks `./folder`, tried) | #2609; #2597 |
| Our smaller patch instead | #2637 #2678 |
#2631 #2684 #2688 also want a link count of exactly 1; Google Drive on Windows reports 0 (#1163).
#2571 #2623 #2639 #2670 #2686 #2701 do not merge cleanly any more.

## Please check once on real Windows
The base has the same OneDrive question in `note_metadata.py:89`, `checkpoint.py:185`, `recap.py:91`, `update.py:395`. In the
simulation `note-edit` refuses every note in a OneDrive vault. We found no user report, so no blind patch. Test: one `note-edit` there.

## Left as it is
- `lint` prints a path and link text when a junction inside the vault leads into `900-Kasa`. No pull request here is about it.
- #2577: such a path can be stored as evidence; only the path. #2625: V2 compile would copy such notes for the model.
- `000-Inbox` itself as a junction to another disk is still refused.

## Tests and second opinion
- With both patches: all 17 ingest and triage modules, 3.11 and 3.13, green. The new tests fail on the base.
- One independent subagent attacked the decisions and our patches. It found the nested `triage` case; the patch was widened after it.
- Not checked: real Windows, macOS, OneDrive; 3.12 (subagent only) and 3.14; the full suite. The contributor tests need
  real `mklink` and were not run. The replies about Rüya, state folder and V2 rest on reading, not on a run.
