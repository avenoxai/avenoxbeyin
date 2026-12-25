# Result: finished proposals from maint/oneri-1 (for 3.39.0)

Base b29a5981 (3.38.0 train). Branch `claude/oneri-proposals-review-gtrrjy`. All numbers are from my own synthetic vaults, on Linux.

## What a person sees in the first five seconds of the panel
The word "Bugün" and the date, one box "Notlarında ara", then "Sıradaki işler": at most five tasks, with "Bugün" or "3 gün gecikti" under each title.
Below that come the last three pieces of work. No technical numbers.
On a phone (375 px) the menu is one row, and all five tasks are on the first screen; before, the menu and buttons filled it.
Typing searches by itself. `/`, arrow keys, Enter and Esc work. The old start page is still there as "Kokpit".

## In
| Piece | Decision | What changed against the proposal | Number |
|---|---|---|---|
| g50 | smaller | Only the Stop reminder waits for a running subagent; no change to the context-full reminder | 6 sessions: too early 6 before, 0 now; asked after the work 6 of 6 |
| f41 | smaller | `etiketler` and `etiket` behave exactly like `tags`; no special parser | 11 notes, 6 private: 6 shown before, 0 now |
| k16 | smaller | One defect fixed (bold letters copied from social media are found) and 6 generated laws | 636 characters folded differently the second time, now 0 |
| k11 | smaller | `beyin.py hafta` without a fixed form, advice or web card | 3,000 notes: about 0.7 s (`recap`: 0.9 s) |
| k19 | smaller | "Bugün" page inside the existing panel and colours; no second style, drawing, or incomplete "Kararlar" tab | first task row: 240 ms before, 79 ms now; 3,000 notes: 149 ms |
| k09 | one sentence | JEV.md: a session note can drop out of the results with `--jev` (I reproduced it) | |

`hafta` keeps shown and cited apart and says "Bu sayılar bir notun işe yaradığını göstermez". A note that was only shown is never named.

## Where I took neither side
"Latest decision" order (k09, h51): **left out**. On 32 new questions the first result was right this often:
| Questions | Today | Proposal | My narrow word rule | My narrow date rule |
|---|---|---|---|---|
| current state (12) | 5 | 7 | 6 | 7 |
| "son teslim tarihi" and similar (8) | 7 | 0 | 7 | 7 |
| what was it before (6) | 4 | 0 | 4 | 4 |
| "yeni" as an ordinary word (6) | 6 | 6 | 6 | 6 |

The narrow rules solve the deadline mistake but gain only 1 or 2 of 12, and each lost one right answer. The right note was always among the first five.

## Left out, or for later
- k13 (single file): **not worth a part.** Start took 33 ms as today, 159 ms as a source archive, 36 ms with bytecode. It would only pay if Windows Defender proves slow with many files.
- k08 (Kısa Rüya): **no.** It only finds exact patterns (`ayar = değer`, a repeated identical sentence). In an ordinary note with two conflicting days and a decision it found only the open checkbox.
- k09: removal of the unused `memory_review` and one search less in shadow mode are correct but tiny; no user notices them.
- k16: keeping number spelling in JSON headers, and rare line separators in titles. Too much code in the privacy path.
- h51, worth keeping: "Neden bu not? Bu oturumda gizle"; one chat without old notes; following one note link on request.
- h52, worth keeping: teach a correction once, with its limits. The agenda demo should not be merged.
- Only as a patch: nothing. No permission window opened.

## Attack by an independent subagent
12 findings, no leak through `hafta`, no crash after update or rollback. Fixed with tests: rejected and draft decisions listed as decisions; a replaced note not counted as a source; a damaged usage row stopping `hafta`; dated tasks lost after 500; `due:` ignored; "no task" claimed too firmly; lost keyboard focus; "Bugün" after midnight; tags `["ev, gizli"]` and `#ev;#gizli`. Two wordings corrected as well.
Open, also in the base: a folder excluded just now stays visible in the panel until the next sync, although WEB.md says otherwise; `kind: Task` with a capital letter is missing in the panel; a tag in brackets or with an invisible character does not hide.

## Please know before release
- Notes with `etiketler: özel` or `gizli` disappear from search after the update. `sync` names each one. After a rollback they are visible again (MARKDOWN.md says so).
- The passage cache is rebuilt once after the update.

## Tests
Full suite on 3.13: base 647 modules, 1 failure. This branch 651 modules, 2 failures:
- `v3_extras_kapak_codex_sandbox_test` (a signal test): the same failure on the base, there also when run alone.
- `v3_outside_secret_refusal_test`: mine, `hafta` was missing in its list of commands. Fixed in the test and passing;
  after that I changed two test files only and did not repeat the full suite.
`evaluate_v3.py` passes. The new and touched test files also pass on 3.11.

## Not checked
Real Windows and macOS, Python 3.12 and 3.14, Firefox and Safari, a real screen reader, a live Claude session with subagents (only the installed hook commands with made-up events), the real `beyin.py update` command (the attacker used the installer), Jev with a real provider. No real users.
