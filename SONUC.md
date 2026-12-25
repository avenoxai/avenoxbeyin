# SONUC: 27 pull requests of bakiabaci for 3.39.0

Base `maint/train-20261225-3390` at c39a58d1. Taken 9, closed 18 (3 of them wait for other work). Every claim was run on the base first.

## Apply before the release (template/.claude/, so only a patch)
- `patches/2783.patch` **needed with #2783**: without it a code block that is never closed hides the rules below it and can show another project's rule. That is worse than 3.38.
- `patches/2765.patch` **needed with #2765**: Pi now asks for a work record in external projects, also after `[kaydetme]`; the patch keeps that mark.
- `patches/2761.patch` optional: one presence reader instead of two.

## Taken (merge order)
| PR | Result |
|---|---|
| #2755 | long note without headings: the asked line reached the agent in 0 of 50, now 50 of 50; search_eval one answer more, none lost |
| #2741 | `context-dedupe on`: the matching part after a drop 0 of 40, now 40 of 40 |
| #2783 | code of another project's rule reached the wrong project; fixed, with the patch above |
| #2765 | Pi in external projects never got the record reminder; one word, with the patch above |
| #2761 | `--parallel-sessions on`: triage counted this computer as another device (1, now 0) |
| #2763 | homepage stayed read-only after a late failure; edits reach the note now |
| #2747 | hidden `.draft-*` file stayed beside every skill draft on Mac and Linux; a postponed card stays postponed |
| #2739 | usage panel, 150,000 requests: 8.5 to 9.7 s, now 1.1 to 1.8 s. Our commit keeps the store version: with the bump, going back to 3.38 dropped the tool and session history |
| #2773 | `ihlal` mark kept when two findings merge. Our commit removes the atomic write part: half files are already made again |

## Closed
| PR | Why |
|---|---|
| #2753 | **wait, search core** (also a merge conflict). Real find (`veritabanını`), but about 47 of 58 changed words are verbal nouns (`çalışmasını`) that lose their verb. Hint: leave -mesi/-ması forms alone |
| #2759 | **wait, installer transaction**: window of milliseconds in a reinstall |
| #2781 | **wait, installer transaction**: a rerun works, a backup exists |
| #2733 | race is real, worst case one extra reminder; the lock slows edits (1.9 to 51 ms) and can drop the mark |
| #2735 | 23 ms at 3,000 files, 211 ms at 30,000, once a day in the background |
| #2737 | receipts are read only when listed by hand; 0.46 s at 3,000 notes; 160 lines more |
| #2743 | the remains are a hash and a status word and age out |
| #2745 | private text is checked again before it reaches the model |
| #2749 | would show the same proposal as two cards |
| #2751 | three rare events at once, and the message is not lost |
| #2757 | one file has one record; the change drops replaced notes from their month |
| #2767 | Pi keeps these values per extension instance (from the code) |
| #2769 | the opening is only computed twice; 60 lines more in two plugins |
| #2771 | 0.04 s at 60 runs, 0.9 s at 365, in the background |
| #2775 | needs an open code block inside a comment; rewrites the parser |
| #2777 | `[[note^id]]` is not Obsidian's form, so the warning is right (from knowledge) |
| #2779 | Beyin always writes the time zone |
| #2785 | 0.3 ms at 3,000 rows; the file grows by about 30 %; its own test fails after the merge |

## Checks
- 167 affected modules on 3.11 and 3.13: all pass (`v3_file_writes_test` failed only in a scratch folder named `tests`, passes elsewhere).
- 85 modules (rules, triage, bridges, Pi, Rüya) with all three patches applied, 3.11 and 3.13: all pass.
- New tests also with a TMPDIR behind a link (the macOS case). No name used without an import.
- The base moved on to c56dce9b meanwhile: this branch merges without conflict and the three patches apply; tests were not run on that state.
- One subagent attacked the joined result. It found the faults of #2783 and #2765 above, and a loss in our first patch; both patches were redone. 120,000 lists after that: none worse than 3.38. A harsher set (60,000 files, many blocks left open and mixed with indented ones): about 2 % each still lose or show a rule, without the patch 8 %.

## Known and left
- An open block followed by a block that starts with a bare or indented fence still counts as closed there.
- Codex in external projects gets no prompt event, so `[kaydetme]` does not stop its reminder; already so in 3.38.
- #2761: a presence file with a number of 400 digits stops the triage report. Beyin never writes one.
- #2747 changes the Rüya package: it needs its new version, its line in `PUBLISHED` and in `PACKAGES` of the package test.

## Not checked
Real Windows and macOS, Python 3.12 and 3.14, the full suite, real Pi, OpenCode, Codex and Obsidian, two real computers, the closed search set.
