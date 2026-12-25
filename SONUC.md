# Result: the two branches for 3.37.0 joined

Base `maint/train-20261225-3370` (7f2b7742), joined with `claude/merge-three-branches-3-37-0-ctsjd` (7fe2f2b1, "second") in one merge commit, ef3f1273. VERSION and release notes are untouched. Synthetic data only.

## Which side won
28 files conflicted. Rule: the second branch's rewritten lines, with the contributor's guards put on them.
- Base: BOM (`utf-8-sig`), `~` in paths, NFC/NFD names, conflict check before compact, cp857 and mac-turkish pages in Yakala. The `~` guards of the hook moved to `beyin_v3_hook_main.py`, where that code now lives.
- Second: one shared `write_file`. The base's own retry loops in eight modules are gone; the contributor's eight tests stay and now look at the shared helper (fb12db50).
- Second: a task header with `#` comments is updated in place and keeps them, where the base refused (74212554). Removed fields lose their own comment.
- Second: login forms in Yakala are cut form by form; the base's second reading of the page is gone (e4ddf837).

## Repaired after the merge, each with a test unless noted
- 01b37a96 the session marker waits a moment again on Windows (#2235). 23e7634a the question before a first-install rollback also works with a BOM (#2219).
- 1ceb682d the Rüya package of 3.36.0 can be upgraded. An existing test of the package failed on the base too. **If the 3.36.0 candidate still changes in `extras/ruya`, its line in `PUBLISHED` of `upgrade.py` must change with it.**
- b501684b a doubled output guard in gecistirme (no new test). d9c29c21 adapts a contributor test to a third return value.

## Attacks (two independent testers; joined tree against base, second and 3.35.0)
Privacy: 24,000 headers, 36,000 texts, 5 installs end to end. Repaired:
- 16795804 `isPrivate: true`, `kişisel: sadece ben`, or `durum: çok gizli` in a decomposed (macOS) header, beside a line that is newly readable, opened a note that 3.35.0 kept out. From second.
- ba246378 a password after `[REDACTED]\n` in one line was no longer masked. From second.
- 2c3a0920 a skill with an indented `özel: true` appeared in the local panel. From second.
- e55ecc85 text beside a login box outside the forms of an ASP.NET page was captured. My own mistake in e4ddf837.

Data: no regression. Updates from 3.34.0 (20) and 3.35.0 (40), rollback, uninstall, 455 kills, 266 rounds of two processes, 600 rounds of task-update against an editor: no note, own hook or own setting lost. Repaired:
- f92c861e a first-install rollback that was stopped, with a file edited since, had no way out (old, but the time in which it can happen had grown). Running the installer again now finishes it.

## Numbers
Median ms of 9 runs, Linux, Python 3.13, warm, order main / base / second / **joined**:

| | 300 notes | 3,000 notes |
|---|---|---|
| Prompt | 360 / 353 / 207 / **189** | 608 / 570 / 387 / **414** |
| Session start | 340 / 351 / 209 / **192** | 526 / 475 / 308 / **334** |
| Edit | 99 / 104 / 71 / **82** | 111 / 102 / 64 / **64** |
| Stop | 82 / 81 / 58 / **68** | 91 / 81 / 54 / **57** |
| Sync | 283 / 309 / 158 / **164** | 413 / 481 / 219 / **225** |
| Search | 443 / 377 / 188 / **221** | 953 / 1012 / 714 / **806** |
| Doctor | 810 / 778 / 385 / **424** | 975 / 1035 / 825 / **750** |

The gain survives. Small differences to second are noise: a profile counts the same calls for a prompt (642,350 to 642,347) and 0.1 % more for a search.

- Full offline suite on f92c861e (only this file came later), on 3.11 and on 3.13: 627 modules, 9,927 tests, 232 skipped, one failure in both: `v3_extras_kapak_codex_sandbox_test`, the same test as on the untouched base. The four other test files (antigravity, entrypoint, release_baseline_download, scripts) pass on both.
- `evaluate_v3.py` passes on 3.11 and 3.13 with exactly the base's results.

## Patches
None: no edit needed an approval. One command of the data tester did and was dropped (marker lines quoted inside `AGENTS.md`).

## Left out on purpose, or left for the maintainer
- Kept from second: `kaynak_guveni: dusuk` does not hide a note, and `sync` names the source of a homepage cell it could not read, also a private one (the open homepage names it already).
- Old, not changed: a first install stopped before a note is edited names no next step (`beyin.py rollback` works); text between Beyin's marker lines goes, even in a code example; a BOM in `v3-install.json` stops update and uninstall; compact writes into an archive whose conflict is half resolved.
- The commit that raises VERSION needs a line in `PACKAGES` of `tests/v3_ruya_package_test.py` and new test counts in `docs/v3/README.md`. Second's draft of the release sentences: `git show 7fe2f2b1:SONUC.md`.

## Not checked
- Real Windows and macOS, Python 3.12 and 3.14, tests that skip as root, a full disk, real clients and live sites.
- The repairs after the attacks have tests, but no second independent attack. Not attacked: usage panel, `devices --sync-once`, a real git merge between two machines, a BOM in `device.json`.
