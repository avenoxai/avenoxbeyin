# Review for 3.39.0: emreocell, #2865 to #2875 (11 pull requests)

Base: `maint/train-20261225-3390` at cd111340. **Last number reviewed: #2875** (nothing later was open at the start).
**11 taken, 0 closed.** Contributor commits are unchanged, each merged with `--no-ff`. None was already repaired on the base:
every new test fails there (3.13) and passes after the merge.

## Apply before the release
- **`patches/2865.patch` (important, privacy).** #2865 alone opens a note that was kept out until now: `tags:` with an
  indented `#gizli` below it, without a dash. YAML calls that a comment, the writer means a tag. After the update the note
  would be in the index, in `context` and in the web-kopru summary, without a warning. Reproduced on base and merge.
  With the patch it stays out, with the hint to write `visibility: private`; `# eski` and `#iş` are free.

## Decisions
| PR | Who meets it |
|---|---|
| #2865 (+ patch) | a blank line or `# yorum` between tags: the whole note was missing |
| #2866 (+ commit) | tasks sorted into folders below `tasks/`, missing in the summary for the web AI |
| #2867 | `20.12.2026` in audit, inbox age and recap; the audit called the old note the new one |
| #2868 | a forked session: one sentence counted as two proofs for a rule |
| #2869 | anyone who runs `moc` in a task folder |
| #2870 | asking "18500" where the note says 18.500 |
| #2871 | a long title written as `title: >-`; the link was called `>-` |
| #2872 (+ patch) | a phone number copied from a web page or a mail signature |
| #2873 (+ patch) | "Öğrenilen: yok, rutin iş." on its own line stopped the session |
| #2874 | a sentence with a file name added to a note was blocked |
| #2875 | the heading `## Aktifler`; recap said that nothing is open |

## Ours
- Commit, extras/web-kopru: `tasks/MOC.md` is no task there either (the same mistake as #2869), with a test.
- `patches/2872.patch`: `+90 532.123.45.67`, `+90532.123.45.67`, `0532 123.45.67` are masked too (seen by fariskaya). Small.
- `patches/2873.patch`: "yok, lakin", "yok, yine de", "however" and two spaces before "ama" keep the lesson. Small.
- Each patch applies alone and all three together. No shared helper: no three lines repeat; #2867 uses sync's own date reader.

## What gets worse, and was left
- `05/06/2026` is 5 June in these three places now, as in sync since 3.38.0. Month first is wrong everywhere, but the same everywhere.
- "yok, sadece ..." is no lesson any more. "yok, sadece rutin iş" is far more common than a lesson in that form.
- An amount with non-breaking spaces and ten digits or a leading plus (`+12 500 000 TL`) is masked. With normal spaces it was before.
- A handwritten `tasks/MOC.md` without `kind: task` is no open task any more.
- web-kopru also walks `node_modules` below `tasks/`. 1500 tasks in subfolders take 3.9 s instead of 0.4 s.
- `## Aktiflerden çıkanlar` counts as open.

## Same mistake nearby, not changed
- doctor's "Son bilgi damıtması" does not read `20.12.2026`; `review_at` in that form is reported as invalid, so it is seen.
- `touch -r a.py not.md` is still a false alarm of kesin-sinirlar.

## Independent breaker (one subagent)
40,000 headers, 700,000 Bash commands, 350 fork scenarios, 12,000 dates: no body or comment lost, no message lost, no usable
way around the guard. It found the `#gizli` regression and part of the list above.

## Tests (Linux, 3.11 and 3.13)
- 21 modules by `run_v3_tests.py --changed` and 82 more around the changed code: all pass but one.
- **That one fails on the base too:** `v3_cli_context_test`, `test_unmatched_terms_do_not_use_clipped_text`. The clipped text now
  holds the word the test expects to be cut. Maybe #2755 (it moves the clip to the match); not traced. Needs a look before 3.39.0.
- With all three patches in a scratch checkout: sync, parser, privacy, homepages, spaced property, backfill, learning modules pass.
- No name used without import in tests/. The Rüya package differs from 3.38.0, whose package is known, so the upgrade works.

## Not checked
- Real Windows and macOS, Python 3.12 and 3.14, the full suite, a session really forked in Claude Code (#2868).
- Nothing asked for an approval. No comment written. Replies: `replies/<PR>.md` and `replies/issue-<issue>.md` (11 and 11).
