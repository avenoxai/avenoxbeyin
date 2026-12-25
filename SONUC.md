# Review for 3.39.0: #2718 to #2731 (14 pull requests, all from Kutadelios)

Base: `maint/train-20261225-3380` at b29a5981. **Last number reviewed: #2731.** Eight were open at the start, #2726 to
#2731 were there at the second look (21:00 UTC). Later ones are untouched.
**7 merged, 7 to close.** Contributor commits are unchanged. Every merged one has a test that fails on the base.

## Apply before the release
- **`patches/2721.patch`.** Without it #2721 has a side effect: older Java sites (public offices, universities) put a new
  `;jsessionid=...` into the address on every visit, so the same page would get a second card. The base kept one.

## Merged
| PR | Who meets it |
| --- | --- |
| #2719 | pinned identity items fill their share exactly: the "truncated" mark was missing; one character |
| #2720 | Rüya outside Turkey: after a clock change the first report lost finished runs; counts now as `trial.claim` does |
| #2721 | two pages that differ only in `;id=41` / `;id=42` shared one card, the note landed under the wrong one (+ patch) |
| #2722 | a one-line note written on Windows got mixed line ends from a queued update |
| #2726 | `+02:60` was silently read as `+03:00`; nobody types it often, but it is one token and plainly correct |
| #2727 | task-create and task-update wrote a file that sync cannot read, then failed; one line, the best of the round |
| #2730 | `companion-compact` said "within the limit" when the limit is switched off |

Our commit: `extras/ruya/upgrade.py` knows the 3.37.0 package. #2720 changes the package, so without this line nobody
with the 3.37.0 one could upgrade. For the release: `PACKAGES` in `tests/v3_ruya_package_test.py` needs its line for the
new VERSION as usual, and a 3.38.0 package that differs from 3.37.0 needs its own line in `PUBLISHED`.

## To close
- #2718: exactly 3800 ms counts as slow. The error is far below a millisecond and needs one prompt in twenty to matter.
- #2723: tried with tasks at 09:00, 11:00 and 16:00 on one day. The board shows them in that order today, with the change
  16:00 comes first and 09:00 last.
- #2724: needs two nested `Packages` folders; that was the contributor's own test folder. The normal case works already.
- #2725: Beyin creates all three folders with the same permission, so the parent is refused first, and doctor says that.
  The write already fails safely. About 25 more lines and two more warnings.
- #2728: right by the Markdown rule, but a list's code block is often closed without indentation. Tried: two real tasks
  after such a block are found today and both are lost with the change.
- #2729: needs about 150 identical characters twice in one note; the note and the summary are right anyway.
- #2731: a client that splits on LF usually has the CR in the old and the new text. That edit works today and would be
  refused (tried). The case it repairs only leaves one different line end.

No shared helper is proposed: no lines repeat across these changes.

## Tests (Linux, Python 3.11 and 3.13), all green at the end
- After the first four: 134 modules on each version (all Yakala, companion, Rüya and mutation ones, and the note writers).
  Three first failed on both only because of how I started them (import path, a missing variable); started right they pass.
- After #2726, #2727 and #2730: the 133 modules that touch tasks, recap or the Turkish output, on each version.
- `patches/2721.patch` passes `git apply --check`. `v3_yakala_test` passes with it on both versions, tried in memory
  because the file is under template/.claude/. The other Yakala modules did not run with it.
- Names used but not imported in tests/: none.

## Independent breaker (two rounds, compared with the base)
- It found the `;jsessionid` case. No other regression, no lost text, no private text in a message.
- 1,089 queued updates that the base had left pending are recognised, bytes unchanged. 400 simulated Rüya trials: base
  lost 283 of 1,205 runs, now none. 1,320 task writes: all that worked on the base still work, byte for byte.

## Known, old, left as it is
- A task that quotes a whole Git conflict in a code block is refused, before and now; the message says "resolve the merge".
- `pinned_view` still shows no mark when the room is 1 to 26 characters short.
- A run killed between journal and rename by an older version can still write its unreadable task at the next sync.

## Not checked
- Real Windows and macOS, Python 3.12 and 3.14, the full suite, real sites, a real Rüya run.
- None of the 14 has an issue of its own: they only refer to #113, #1239, #1464, #1534 and #1680, older reports by others
  about other problems. So there is no `replies/issue-<n>.md`; #1534 and #1680 stay open.
- Nothing asked for an approval. No comment was written on GitHub.
