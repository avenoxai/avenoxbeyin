# 3.36.0 release candidate: result

Base: `origin/maint/train-20261225-3360` (10a6d4fc). Branch: `claude/test-fix-3.36-rc-o15drj`.

## In the branch, in this order

1. `fix(doctor)`: a companion file with open Git conflict markers was counted twice, and the second line advised `companion-compact`, which refuses such a file since #2137. Now one item. With a test.
2. `patches/`: four corrections for `template/.claude`, see below. Please apply them before the release.
3. The release commit: `VERSION`, `README.md`, `docs/v3/README.md`, `docs/v3/UPDATE.md`, the notes `docs/v3/releases/3.36.0.md`, the 3.36.0 line in `tests/v3_ruya_package_test.py`, and the label of the AGENTS.md block in `scripts/install_v3.py` (now `v3.21.0-v3.36.0`; it still ended at 3.30.0).

The Rüya digest of 3.35.0 was computed again from `origin/maint/train-20261225-3350` and from `main`. Both give `bde45dac...`, the line that `extras/ruya/upgrade.py` already had.

## Numbers

- Untouched base, 3.13: 535 modules, 9,178 tests, 1 failure: `v3_extras_kapak_codex_sandbox_test`, the one you named.
- Release commit (bc1cc455), 3.11 and 3.13: STILL RUNNING when this was written; the result follows in the next commit.

- `scripts/evaluate_v3.py`: passed, 16 of 16 cases. The 3.36.0 package builds.
- Names used but not imported in `tests/` (pyflakes): none.

## Only a patch (apply with `git apply`, one by one or all together)

| Patch | What a user sees without it |
| --- | --- |
| `2093.patch` | After a union merge and a compaction a session can no longer save its card: "checkpoint card end marker missing" every time. 3.35.0 has it too. 7 of 135 random histories hit it. |
| `2119.patch` | Doctor says all is well although the vault's hooks are gone, when the global bridge is installed. It calls a hook file that was moved to other settings deleted and advises a reinstall. New in 3.36.0. |
| `2147.patch` | An ASP.NET page with a member login box beside the article is not read. 3.35.0 read it. |
| `2145.patch` | Turkish letters are lost when the server names cp857 or macturkish. 3.35.0 read them. Rare. |

Each test in the patches fails without its fix. With all four applied, the affected test modules pass on 3.11 and 3.13; the full suite was not run with them. They add no new test method, so the count in the notes stays right. The `patches/` folder has to leave the tree before the release.

## Left out, and why

- A card with only `include_goal` is refused even when a goal is stored (3.35.0 wrote it). Writing it would replace the session's saved card with the goal text alone, so refusing is the safer side.
- The bridge does not keep `[kaydetme]` from a message sent while `auto_sync` is off (3.35.0 too). It only matters when the user turns `auto_sync` on again in the same session.
- `_gone` is defined twice in `scripts/install_v3.py`, also in 3.35.0. The later, stricter one is used. No effect found.
- No edit under `template/.claude` was tried, so no approval window opened for one.

## Checked where several changes met

- **Devices:** real Git repositories with a missing upstream (also Turkish, `&` and `'` in the branch name), an unpushed branch, two remotes, a detached HEAD, open and staged merge and rebase, stash pop, cherry-pick, `index.lock`, a case clash and a case rename. The printed commands were run for the upstream, merge, rebase, stash and case clash cases.
- **Update:** 3.35.0 to 3.36.0, back and forward; moves, repair, exclusions, uninstall; killed at 30 points. No loss.
- **Doctor, checkpoint, `[kaydetme]`:** installed vaults with the hooks of Claude, Codex and Antigravity; 135 random card histories without lost text.
- **Yakala:** about 100,000 random pages against 3.35.0, pages over 5 MB, 32 hostile patterns.

## Not checked

- Windows, macOS, Python 3.12 and 3.14, and any real client session.
- Kapı (#2149, #2151) only through its test module and by reading. The subagent for devices and Kapı stopped at an approval window for a shell command and was ended; the devices part was done by hand instead.
- Hermes and the context fill reminder only through their tests.
- The branch of the other session (privacy, data safety, search) is not merged here.
