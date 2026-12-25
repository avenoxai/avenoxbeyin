# Review for 3.37.0: #2279 to #2425 (35 pull requests)

Base 89447c60 (`claude/release-3-37-0-review-pqmko6`; it has no SONUC.md, so its replies/ and patches/ set the line).
**20 taken, 15 closed.** Contributor commits are unchanged, each merged with `--no-ff`.

## Taken
| Family | Pull requests | Who meets it |
| --- | --- | --- |
| `~` in a path (PowerShell or quotes leave it as typed) | #2281 #2283 #2355 #2371 #2373 | someone giving a package, vault, state or trial folder by hand |
| `~` in our own tools, one or two words each | #2357 #2375 #2377 #2379 | us, at release time |
| Turkish letters in two parts (Mac, PDF) in Rüya | #2317 #2323 #2325 #2327 #2341 #2345 | vaults moved between Mac and Windows; #2323 matters most (missed cancellations) |
| BOM | #2395 #2411 #2413 | an agent writing the manifest on Windows; hooks behind PowerShell (#345) |
| Guard: `~/vault/a.py` was not seen | #2415 | Claude Code Write with a `~` path |
| Flaky test | #2409 | everybody's CI |

## Closed
- #2279 #2295 #2297 #2315: the crash needs `-X utf8` to be left out; every documented command and the scheduled task has it.
  Checked for `chat_setup.py` and `e5.py`. #2297 also adds a usage text to a path that already stops safely.
- #2329 #2331 #2333 #2391 #2393: a link without a target in place of Beyin's own file. Nobody creates that, no threat.
- #2293: undocumented `RUYA_CONFIG`; the installer and scheduler refuse it, and `ruya.py` reads it too, so half a fix.
- #2343: both compared targets are written by the same model in the same run.
- #2353: repeats f7c647ae on the base; `--vault '~/kasa' --state '~/durum'` installs correctly there.
- #2401: the measuring tool writes and reads that file itself, without a BOM.
- #2421: about 27 more lines; a broken hook entry already stops the upgrade before any change and the file is named.
- #2425: all seven forms do pass the guard, but agents do not write them in daily work and the pack is no security boundary.
  If you would rather have them, it merges on its own; only the reply texts change.

## Our corrections (one normal commit, extras/ and tests/)
- `duvar.py` and `kisalt.py` read an event with a BOM (same gap as #2411 and #2413).
- After #2415, a Codex patch to `~/a.py` inside the vault passed where it was blocked before; blocked again. Write is not affected.
- The test of #2413 failed on Linux, because `rm` below `/tmp` is free there; it now names a path outside `/tmp`.

No new file in patches/: nothing here needed a change under template/.claude/. No shared helper either: after closing
the four `-X utf8` ones, the three repeated lines come in only with #2281 and #2283.

## Tests (Linux, Python 3.11 and 3.13)
- Each PR's own test run on the plain base (3.13): all failed there, except #2409, which was not tried on the base.
- 45 modules on both versions, all OK at the end: every test file of the merges, all `v3_ruya_*`, and the entry, panel,
  kapak, kanit, silme-kapisi, kesin-sinirlar, uzun-cikti and secret modules of the changed code.
- `v3_ruya_package_test` fails when `extras/ruya` holds `__pycache__`, which another existing test leaves behind without
  `PYTHONDONTWRITEBYTECODE=1`. CI sets it. The same on the base, not touched.

## Second opinion
One independent subagent attacked the joined result: no path for private text to leave; 60,000 random ordinary (NFC)
texts gave the same results before and after. It found the last two corrections above. Left as they are, both rare:
- A Rüya card already open at the upgrade, from a file name in two-part letters, can miss one cancellation that is
  also written that way. Cards made afterwards are right.
- Two-part notes count as changed once in the first daily selection after the upgrade.

## Not checked
- Real Windows, macOS, Python 3.12 and 3.14; a real Codex patch with `~`; `update --package` with a real package.
- The full suite. In `v3_ruya_package_test` one test was skipped.
- Numbers outside the list. #2409 has no linked issue, so there is no issue reply for it.
