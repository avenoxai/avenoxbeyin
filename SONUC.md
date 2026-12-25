# Review for 3.39.0: #2787 to #2853 (34 pull requests, all from bakiabaci)

Base: `maint/train-20261225-3390` at c39a58d1. **Last number reviewed: #2853.** Heads unchanged on GitHub at the end.
**12 taken, 22 to close.** 15 are merged on this branch; three of them go back out with the patch below.

## Apply before the release
- **`patches/2837.patch` (required).** It takes #2837, #2845 and #2847 back, tests included. I merged them, then the breaker
  found, and I confirmed, that they hide every card and topic below an ordinary code block closed at the left margin of a
  list item or with a tab. The next steps then write duplicates. They also drop the words between two `%%` from copied
  decisions. History was not rewritten, and the files are under template/.claude/, so it is a patch.

## Taken
| PR | Who meets it |
| --- | --- |
| #2833 | "sözleşmesini", "görüşmesine" in a note: the question "sözleşme ne zaman" did not find it. The best of the wave |
| #2821 | recall window: new words and Enter twice copied the passage of the previous search |
| #2803 | web search: Enter twice listed results twice or mixed two searches |
| #2823 | a card deleted while it waits stopped the agent and the jobs behind it |
| #2819 | an empty `visibility:` was hidden by the search but shown by triage and recap (+ our test fix for macOS) |
| #2801 | usage panel: late answers, and an old project filter that worked unseen |
| #2841 | a 1 s limit took 12 s while a child of the tool held the pipe; now 1.5 s |
| #2795 | Codex with a raised context size and Turkish text: about 28 % of the turns too big were cut. Not at the default 5000 |
| #2817 | `journey` at 3,000 notes and 3,000 receipts: 2.2 s, now 1.1 s; at 300: 0.22 s, now 0.16 s |
| #2791 | Jev on: the best local note withheld for a secret was ranked last |
| #2835 #2811 | plainly correct; the Windows lock gets shorter, cover images use the helper that is already there |

Our commits: the usage panel no longer opens a port in use on Windows (the useful line of #2829); two test corrections
(the one in `v3_checkpoint_test.py` leaves again with the patch).

## To close
- Withdrawn: #2837 #2845 #2847. A real problem stays on the base: compaction can split a comment and leave an open `<!--`
  in the live file (483 of 770 made-up files with many comments). The reply invites a small PR for only that.
- Already safe or already told: #2787 #2793 (doctor names it) #2807 #2809 (tried: rerun and rollback work) #2827 #2853.
- Needs two events in almost the same moment, small result: #2799 #2829 (two of three parts) #2831 #2843 #2849 #2851.
- Did not happen: #2839 (6 processes, 25 rounds, no error), #2805 (OMP 19.8.14 waits for session_start itself).
- Nobody meets it, or too much code for it: #2797 (off by default) #2813 #2825.
- #2815: 6 scans become 1, but that is 0.04 s of 2.2 s, for a rewrite of the function that hides private notes.
- Better to wait: #2789 (web server) and #2839 (search core). In #2789 command and page agree today, until the next sync.

## For other open work
- #2833 changes `_stem`, which the new search core also uses: its version probe needs a word like "sözleşmesini".
- #2833 lets the passage index build itself again once after the update.

## Tests (Linux, Python 3.11 and 3.13, with the patch applied)
- 294 affected modules on each version, 11,200 test runs, 232 skipped. One failure, on both versions: `v3_extras_kapak_codex_
  sandbox_test`, the signal test. It fails the same way on the plain base in this container.
- Every PR's own test fails on the base and passes merged, except #2835 (Windows only, skipped here).
- The 12 taken also pass with the temporary folder behind a link. Names used but not imported in tests/: none.
- Search bench of the core branch, 257 open questions: no answer changed.
- Independent breaker: found the three above. In the 12 taken only one small thing: leaving the web search view while a
  search runs leaves the list empty on return.

## Not checked
- Real Windows, macOS, browser, Tk window, Jev, OMP or Codex session; Python 3.12 and 3.14; the full suite.
- No shared helper proposed: after the withdrawal no three lines repeat. Closed race PRs were judged from code and tests.
