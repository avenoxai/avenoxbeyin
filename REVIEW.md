# Review for 3.35.0

Base: `origin/maint/taban-20261225b` at a0f2ee1c. Every contributor commit is merged unchanged with `--no-ff`. "Fails on base" means the contributor's tests were run against the base code on Python 3.11 and 3.13.

| PR | Decision | Reason | Proof |
|---|---|---|---|
| #1960 | take with a correction | A skipped extra note and an unreadable block were dropped without a word. A block whose closing tag is missing was still silent: now reported (5328d64b). | 2 tests fail on base; our test fails without our fix |
| #1964 | take | The scheduler could not find Python under a path with Turkish letters. | Its test skips on Linux. Simulated with pwsh 7.5.5 (cp1254 writer, cp437 console): old code misses the path, new code finds it |
| #1966 | take with a correction | One old damaged transcript stopped the weekly review for good. A session resumed during the scan could be passed over: file time is now read again (c6719494). | 1 test fails on base; our test fails without our fix |
| #1968 | take | A Jev preview saved with a BOM could not be sent. | 1 test fails on base (JSONDecodeError) |
| #1977 | take with a correction | Numbers written with +90 went to the remote model. Added 0090 and non-breaking spaces (d3bd9021), and one index rebuild so numbers leave older indexes (49121ad2, `INDEX_POLICY` 13). | 1 test fails on base; both our tests fail without their fix |
| #1979 | take with a correction | Links to names with Turkish capitals or a dot did not resolve, so their lines were withheld. Added split letters (NFD), no match on the first half of a dotted name (42b90f39), and attachments beside a note of the same name work as before (9c7927ca). | 2 tests fail on base; our three tests fail without their fix |
| #2024 | take with a correction | A note that is not UTF-8 was shared with broken letters. `ayristir` had the same gap for incoming files (d497faa0). | 1 test fails on base; our test fails without our fix |

#1966 conflicted with the base in `weekly.py` `_scan`. The merge keeps the base's `[kaydetme]` handling and the contributor's try/except.

## Known and left as it is

- Phone numbers still sent, as on base: `905321234567` without a plus, `+90/532/...`, `+9005321234567`, and separators such as an en dash or a thin space. An IBAN pasted with non-breaking spaces is also still sent. Rare false alarms: `+90 2026-12-24 10:30`, a 14-digit barcode starting with 0090.
- Links: when a private and a public note share a name apart from Turkish capitals, or share a dotted name, a public note derived from that name can now be sent (base withheld it). Only the public note's own text goes out, and names in plain ASCII already behaved so.
- `_` in a link still matches any character. `[[iş akışı]]` still does not find `İş Akışı`. `Survey.targets` still tries the first half of a dotted name. "Related notes" may still miss a backlink to a dotted name (read in the code, not run).
- Weekly review: the skipped damaged file is not counted in the output. A file damaged after `start` still blocks, as on base.
- Jev previews in UTF-16 or ANSI still end in a traceback with nothing sent, as on base.
- web-kopru: one stray byte leaves all of a note, `Core.md` included, out of the summary, and it is named as skipped. An unreadable folder is reported as `not_found`.

## For the release

Once 3.34.0 is published, its Rüya package digest belongs in `extras/ruya/upgrade.py` `PUBLISHED`, and in `PACKAGES` of `tests/v3_ruya_package_test.py` when `VERSION` is raised. Computed from this base: `13082d8f71fb5c13a6241d24a9262eba966ac1b607dfb2f2f40cf61b0b95e98d`. It holds only if `extras/ruya` does not change again before 3.34.0.

## What was not checked

- No real Windows or macOS machine. #1964 was not run on Windows PowerShell 5.1 or with Task Scheduler.
- Two suite failures that are the same on the base were not looked into further (see `SONUC.md`).
- The full suite ran on 3.13 only. On 3.11 the affected test modules ran.
- No real vault, and nothing was sent to a real remote model.
- The first corpus reviewer was stopped at a permission prompt that nobody could answer. Its last step, a speed script, was skipped. A second reviewer finished the attack. Its two findings that we fixed (49121ad2, 9c7927ca) were tested but not attacked again by a subagent.
- Link speed was measured before those last two commits: 14.15 s on base, 14.39 s with our corrections, for 3000 linked notes. Not measured on larger vaults.
- The E5 worker and `notes_auto` were not exercised by the reviewers.
