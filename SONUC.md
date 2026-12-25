# Review for 3.37.0: #2527 to #2707 (43 pull requests)

Base: `maint/train-20261225-3370` at 7f2b77425. **10 merged, 33 to close.** The heads on GitHub were unchanged at the end.
Every merged one was tried on the base first: the new tests of the eight bakiabaci ones fail there.

## Apply before the release
- **`patches/2553.patch` (important).** Without it #2553 (more rarely #2529) is a privacy regression: `şifre: Zeytin%2C99Agaci`
  (Mac letters), `https:\/\/ali:Zeytin%2099Agac@...` and `api\_key` were masked before and are visible now. With the patch,
  0 of 8050 made-up texts are worse than the base and 1017 are better. **If you do not apply it, leave out #2553.**
- `patches/2680.patch`: many unclosed CDATA parts took 13 s for 200 KB; now the time grows evenly. Both apply together.

## From other people
- **#2706, #2707 (fariskaya): merged as they are.** Good, also together: a new kind of problem is told once; a damaged index is reported.
- **#2656 (mertcakdogan): close.** Clean code, but the same number as #1867 and #1871, which you declined on purpose.

## Merged from bakiabaci
| PR | Who meets it |
|---|---|
| #2527 | pasted the API key into the model or address field |
| #2529 #2553 | JSON from tools that write `=` as `\u003d`; login addresses with `access_token%3D...` (+ patch) |
| #2680 | password on its own line or in CDATA in a settings file (+ patch) |
| #2575 | an agent names a source through a link into a sensitive folder; plain sync skips links already |
| #2563 | "no code in the vault": `sed -i`, `curl -o`, `wget -O` (+ commit: no false stop on macOS `sed -i ''`, sees `wget -qO`) |
| #2601 | `dd` to the wrong disk (+ commit: devices only, creating an image file stays free) |
| #2603 | `powershell -Command "Remove-Item ..."` from Bash on Windows (+ commit: only Remove-Item, 40 lines less) |

#2601 and #2603 touched the same lines; the conflict was solved by keeping both.

## To close
- Would break something that works today, each tried: #2565 (real Codex 0.180.0 does not start with the quoted name),
  #2573 (does not find Homebrew's linked `node`), #2676 (`safe.directory` and the global ignore list are lost),
  #2541 (three.js installed with pnpm is no longer served; #2635 has the same check, read only), #2545 #2547 (a vault in `C:\R&D`).
- Guard asks in ordinary work, tried: #2559 (`perl -pi -e 's/unlink/...'`), #2561 (`docker rm`), #2658 (`unlink`, emptying a log).
- Guard, nobody writes it or it can be undone: #2605 (124 lines for `python -c`), #2660, #2662 (`chmod`).
- Environment lists: #2607 #2619 #2651 #2653 #2664 #2666 #2668 #2567. The programs are the user's own or ours, so nothing is
  protected; the lists drop `LD_LIBRARY_PATH`, yt-dlp plugins, asdf/mise, npm and desktop variables. Judged by reading.
- Program paths: #2599 #2655 #2690 #2692 #2694. They need a planted program, or the case is closed already (#2690, #2692).
- Never happens for a user: #2539 #2635 (browsers send one header), #2591 (a folder named `__VAULT__`), #2595, #2611, #2645.
- #2531: `password:` with the value on the next line is masked today; the other forms do not occur in real notes.

No shared helper: after closing the environment and path families, the repeated lines no longer come in.

## Second opinion
One independent subagent attacked the joined result. It found the regression above, capitalised words stopping the delete
guard ("Git push --force kullanma" in a text) and `wget -qO`; the last two are fixed in a commit. Left as they are, rare:
- A few harmless texts are masked more, e.g. a GitHub search for `api_key%3A+language%3Apython`.
- `<password>` with more than 64 blanks before the value is no longer masked.
- `history()` can show the trail of a deleted, now private record whose source went through a link into a sensitive folder.
- `Remove-Item /tmp/a,C:/b` passes; `Remove-Item $env:TEMP\x` asks.
- After an upgrade right after a failed check, an open problem is said once more.

## Tests
- 194 modules on 3.11 and 3.13, all green. 55 of them again on both with the two patches applied, green.
- The changed tests also pass with a temporary folder behind a link (as on macOS).
- `tests/`: no missing import (one report in `v3_checkpoint_test.py:427` is a false alarm, also on main).

## Not checked
- Real Windows and macOS, Python 3.12 and 3.14, the full suite, a real PowerShell, a real pnpm install (its links were rebuilt by hand).
- #2706 names #267 only as background, #2707 has no issue: no issue reply for them. Nothing was written on GitHub.
