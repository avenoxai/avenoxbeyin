# Review for 3.35.0

Base: `origin/maint/taban-20261225b` (`a0f2ee1c`). All nine pull requests are by bakiabaci. "Red" means that the pull request's own test fails on the base; every one passes after the merge on Python 3.11 and 3.13.

| PR | Decision | Reason | Proof |
| --- | --- | --- | --- |
| #1975 | take with a correction | A decision written as a list reached `Kararlar.md` empty. The base already solved the wrapped half, so the conflict keeps its one-line rule and takes the list from the PR; two expectations of its test were adapted in the merge. Correction: a dated thread update below the list is not part of the decision (`7b3130d5`, `f4012d90`). | red 25 subtests; correction red, then green |
| #1997 | take | `audit` ignored `updated:` and called the current note the old one. Same key order as the core search. | red 3; 3000 random date mixes, no date lost |
| #1999 | take with a correction | Tags and code examples counted as rules. Correction: an example inside a rule, or never closed, hid all later rules; an empty bullet is no rule (`06fdea62`, `eedba5dc`). | red 3; correction red, then green |
| #2001 | take with a correction | `card.text` overwrote the previous handoff with an empty card. Correction: the error printed the unknown name as it came, even a secret or a sentence (`46c9bc43`). One of our tests sent unknown fields and was changed. | red 6; correction red, then green |
| #2008 | take with a correction | An updated task was still reported as inactive. Correction: a timestamp of today became the bare day and ranked lower; an impossible date stayed (`d47cb865`, `fba0482d`). | red 1; correction red, then green |
| #2014 | take with a correction | `--source` was ignored and every candidate of the session was closed for good. Correction: an empty `--source ""` still did that, now it is refused (`8bd47f34`). | red 1; correction red, then green |
| #2016 | take with a correction | Dividers and comments counted as closed topics. Correction: a comment or divider inside a topic split it in two (`49de8cd3`). | red 1; 3000 generated files with known answers: base 487 exact, PR 1188, with the fix 3000; correction red, then green |
| #2022 | take with a correction | An ANSI or UTF-16 note was called a broken link. Correction: the same for every read error of a file that exists, such as a cloud file not on this computer (`feee9b0a`). | red 1; correction red, then green |
| #2026 | take with a correction | One locked file cost the report of the other. Correction: a lock that starts after planning did the same, and a refused backup was reported as written (`8c7ea8b2`). | red 3; correction red, then green |

Closed: none. For the owner: none. Four independent subagents tried to break the nine decisions, a fifth the corrections.

## Behaviour changes for the release notes

- `checkpoint` refuses an unknown field in the request, the card or a thread item. Before, it skipped it.
- `companion-compact` ends with exit code 0 and `needs_attention` when a file is locked. Before, exit code 1.
- `audit` prefers `updated_at` over `modified` when a note has both.

## Known limits left as they are

- `companion-compact`: if a file is locked again while a conflict is being undone, the command still ends with an error, as in the base. No text is lost.
- `audit` does not read `25.12.2026`; the core search does.
- `checkpoint` still skips unknown fields inside `learn` and `receipt`.
- `task-update` does not touch a task dated only by `updated:` or `modified:`.
- `learn --list` does not filter by `--source`.
- `journey` and `triage` still count commented examples under active threads (already so in the base).

## Not checked

- Real Windows and macOS. Locks and cloud files were simulated with exceptions.
- The full suite on Python 3.11; there only the changed modules and their neighbours ran.
- The full suite was not repeated after the last commit, which changes one line of one test. That module was run again on 3.11 and 3.13.
- `tests/scripts_test.py`, `tests/antigravity_test.py`, the shell and PowerShell tests, and CI.
- An update from an installed 3.33.0 or 3.34.0 vault, beyond what the suite covers.
- How often the everyday problems occur for real users.
