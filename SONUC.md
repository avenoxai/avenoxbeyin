# 3.36.0 release candidate: result

Branch: `claude/test-fix-3.36-rc-o15drj`, now on the joined `maint/train-20261225-3360` (73a55210).

## In the branch

1. `fix(doctor)`: a companion file with open Git conflict markers was counted twice, and the second line advised `companion-compact`, which refuses such a file since #2137. Now one item. With a test.
2. The release commit: `VERSION`, `README.md`, `docs/v3/README.md`, `docs/v3/UPDATE.md`, the notes `docs/v3/releases/3.36.0.md`, the 3.36.0 line in `tests/v3_ruya_package_test.py`, and the label of the AGENTS.md block in `scripts/install_v3.py` (now `v3.21.0-v3.36.0`; it still ended at 3.30.0).
3. The base with my work, my four patches as commits and the later fixes. After it one commit of mine: the test count in the notes and in `docs/v3/README.md` is 9.185, no longer 9.179. **This one is not in the base yet.**

The Rüya digest of 3.35.0 was computed again from `origin/maint/train-20261225-3350` and from `main`. Both give `bde45dac...`, the line that `extras/ruya/upgrade.py` already had.

## Numbers

| Code | Python | Modules | Tests | Failed |
| --- | --- | --- | --- | --- |
| Base 10a6d4fc, untouched | 3.13 | 535 | 9,178 | 1 |
| Release commit bc1cc455 | 3.11 and 3.13 | 535 | 9,179 | 1 |
| Last code 4918d829 | 3.11 and 3.13 | 535 | 9,185 | 1 |

The one failure is always `v3_extras_kapak_codex_sandbox_test` (`uret.py ended before the slow job finished`), the module you named. It fails on the untouched base too.

- `scripts/evaluate_v3.py`: passed, 16 of 16 cases. The 3.36.0 package built from the release commit.
- Names used but not imported in `tests/` (pyflakes): none.

## Only a patch

Nothing any more. My four patches (#2093, #2119, #2145, #2147) are commits in the base now, and the last full runs contain them.

## Left out, and why

- A card with only `include_goal` is refused even when a goal is stored (3.35.0 wrote it). Writing it would replace the session's saved card with the goal text alone, so refusing is the safer side.
- `_gone` is defined twice in `scripts/install_v3.py`, also in 3.35.0. The later, stricter one is used. No effect found.
- No edit under `template/.claude` was tried, so no approval window opened for one.

## Checked where several changes met

- **Devices:** real Git repositories with a missing upstream (also Turkish, `&` and `'` in the branch name), an unpushed branch, two remotes, a detached HEAD, open and staged merge and rebase, stash pop, cherry-pick, `index.lock`, a case clash and a case rename. The printed commands were run for the upstream, merge, rebase, stash and case clash cases.
- These checks ran before the later fixes in the base; those went only through the full runs.
- **Update:** 3.35.0 to 3.36.0, back and forward; moves, repair, exclusions, uninstall; killed at 30 points. No loss.
- **Doctor, checkpoint, `[kaydetme]`:** installed vaults with the hooks of Claude, Codex and Antigravity; 135 random card histories without lost text.
- **Yakala:** about 100,000 random pages against 3.35.0, pages over 5 MB, 32 hostile patterns.

## Not checked

- Windows, macOS, Python 3.12 and 3.14, and any real client session.
- Kapı (#2149, #2151) only through its test module and by reading. The subagent for devices and Kapı stopped at an approval window for a shell command and was ended; the devices part was done by hand instead.
- Hermes and the context fill reminder only through their tests.
- The fixes that others added to the base after my release commit: tested by the full runs, not reviewed by me.
