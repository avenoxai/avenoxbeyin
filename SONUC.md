# Installer engine (k06-kurucu): reviewed, not taken

Base: `cdbe06c6` (maint/train-20261225-3390). Result: **stop after the report.** The gain for a user is small, the risk is
not, and the old code could not be deleted. No product code changed.

## What is in

- `docs/v3/INSTALLER-GUARANTEES.md`: what is kept, finished and undone, in which order, on which systems. Linked in docs/v3/README.md.
- `patches/update-after-stopped-rollback.patch`: only a patch, not applied (defect 1 below).

## Numbers (Linux, 4 cores, Python 3.13, median)

| Complete command | Today | With the engine (calculated) |
| --- | ---: | ---: |
| Fresh install, 300 notes | 1.06 s | about 0.72 s |
| `update --package` (no download) | 2.87 s | about 2.51 s |
| `rollback` | 1.12 s | about 0.62 s |

- Commands: 5 runs. The right column subtracts the transaction part measured with the proposal's own benchmark (10 pairs):
  install 0.54 to 0.19 s, update 0.54 to 0.18 s, undo 0.59 to 0.09 s. No converted command was built.
- 1.6 s of the update is the trial run of the new package (`_preflight`), which the engine does not touch.
- Lines today: installer 3,225 and updater 1,719. The engine adds 343. The code for old journals has to stay, so little could go.
- The update backup would shrink from 32 to 14 MB.

## The attack: real plan 3.34.0 to 3.39.0, 19 cases, both writers

Today's code holds in 18, the engine in 2. The 19th (linked scripts folder) was refused by the planner before either writer ran.
Both hold: a locked file that comes free later; no hard links with slow replace. The engine breaks in 16:

- **By design of its own archive format:** it does not see a journal of today's code; it cannot undo an update made by 3.34.0; a
  rollback that stops after the updater itself went back leaves a mixed vault, and the 3.34.0 `recover` says `noop`.
- **User edits:** own hook added after an update or after a first install, changed file mode (rollback and `recover`), CRLF.
- **Systems (simulated):** drive without modes, network drive that refuses folder fsync, read-only flag, path near 259
  characters (its temp name is 31 characters, today's 22), stale temp file held by a scanner, other letter case of the vault path.
- **Policy:** the search index stays after a rollback; a reinstall uses up the way back to the previous release.

Most of the second half can be repaired, by adding back the lines that the engine saves. The first group cannot.

## Kill test by an independent subagent, on today's installer (the engine was already out)

- 3,892 SIGKILLs: 3.34.0, 3.36.0, 3.37.0 to 3.39.0 and back, 3,712; half-done vaults of 3.30.0 to 3.33.0 and 3.35.0, 180.
- Every replace, unlink and chmod was hit, the other writes sampled. The vaults held notes, own hooks, own skill, own text.
- No vault stuck, no user content lost, the version stamp never ahead. The 180 old half-done vaults were all finished or undone.
- **Defect 1 (48 cases):** rollback to 3.36.0 or older stopped half way, then `beyin.py update`: AttributeError, no hint.
  `recover` works. The patch fixes it; checked with a real 3.34.0 vault before and after.
- **Defect 2, open:** rollback stopped, the user adds a hook to `.claude/settings.local.json`, `rollback` again: the file stays whole,
  with the new hook commands under the old version. The next update stops and names `--restore-changed`, which works.
  Cause: `beyin_v3_update.py:1562` does not merge as the normal rollback does. Not patched: it needs a decision on the merge.

## Full suite (at `2c762522`, before the last documentation and patch commit)

3.11 and 3.13: 649 of 651 modules pass. The same two fail on the untouched base (checked on 3.13), outside this task:
`v3_outside_secret_refusal_test` (`hafta` is not in its command list) and `v3_extras_kapak_codex_sandbox_test`.

## Not checked, left out

- Real Windows and macOS, power loss, kills during uninstall or a move, V2 migrations, journals of 3.34.0, 3.36.0 and
  3.37.0 left half done by their own rollback. 3.38.0 is not released, so no journal of it was tried.
- The patch has not run through the full suite. Step 2 (replacing code) was not started.
- The attack and kill scripts are not in the repository: they need the released packages and the rejected engine.
