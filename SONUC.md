# Client side smaller (for 3.40.0)

Base: f993dc9ca. **14,576 → 13,210 lines, −1,366 (−9.4 %). The aim of 12 to 20 % is not reached**: the rest is live code
with a caller, a platform or an older vault behind it. Going further means removing a behaviour (see "For the owner").

| File | before | after | | File | before | after |
|---|---|---|---|---|---|---|
| install_v3 | 3,160 | 2,559 | | hermes | 671 | 595 |
| hook_main | 3,139 | 2,882 | | shell_edits | 643 | 588 |
| bridge | 2,383 | 2,192 | | user_launcher | 507 | 495 |
| update | 1,721 | 1,625 | | openbot / omp | 421 / 224 | 402 / 222 |
| kapi | 1,389 | 1,332 | | pi / kiro | 233 / 85 | same |

Of the 1,366 lines 728 are code, 536 are comments and docstrings, 102 are blank.

## What is in
- Normal commits: the installer (8). Two skills and the person template now live only in `template/`; `build_v3_release.py` puts them in the package.
- `patches/01` to `21`, apply in number order: update 01-02, Kapı 03-04, OpenBot 05, OMP 06, Hermes 07, launcher 08, bridge 09-12, comments 13, shell_edits 14, hook 15-20, one comment 21.
- Compatibility removed: installer plans without `preimage_hashes` (no release since 3.25.2 makes them, an installed updater refuses older packages); Hermes turn file schema 1 (3.14.0, the first release with that file, already wrote 2).
- No check that protects private notes, secrets or the user's text was dropped; where two were one check, the commit says which one stays.

## Proof
- Old against new, at least 2,000 inputs per touched function (over 90,000 calls in all): equal. 1,187 commands and hooks in three vaults (new, updated from 3.0.2, customised): 0 differences.
- Stopped before **every** disk change, then recover / rollback / both: update from 3.38.0, 3.37.0, 3.36.0 (413, 413, 506 stops), rollback to them (518, 518, 690). Each ends exactly old or exactly new, user text kept. Installer: every 6th stop.
- In the first 6 to 8 stops no journal exists yet, so `rollback` goes back to the state before the previous update, as in the base.
- Full suite with all patches on 3.13 and on 3.11: 674 of 675 modules pass each time; `v3_extras_kapak_codex_sandbox_test` fails, as you said it does on the base.
- After every single patch, in order, the test modules that touch the changed file (2 to 59 per step): all green.
- An independent attacker (privacy, lost text, old vaults, mixed old/new modules) found no regression.

## Small differences, all intended
- A user of 3.38.0 who edited kapi, hermes, openbot, omp or user_launcher now gets the usual "managed file changed" refusal, because 3.40.0 changes these files.
- `install_bridge` called directly names an unsupported Antigravity event before damaged settings; a plan that restores a deleted file may hold a digest instead of null; `hook-health.json` vanishing during the read counts as missing; a transcript path with three leading slashes is now read.

## For the owner (nothing of this is done, no ready patches: none was cheap, tests hang on each)
- `BEYIN_V3_ABSTAIN_COVERAGE`: about 30 lines; noticed only by who sets it. It fits the goal "silence", so look first whether it should become the default.
- `install_v3.py --reconcile-hooks`: about 25; the same as `beyin.py hook-reconcile`; readers of the 3.11.0 notes.
- Copilot and Cursor payloads in the hook: about 20; users of these two clients.
- One safe file opener for all modules in `beyin_v3_files`: 40 to 60; nobody, but needs a fallback in a half updated engine.
- OpenCode plugin text shared by bridge and `opencode.py`: about 90; nobody, but the bridge then needs its neighbour.
- `_router_restore` replaced by `managed.reverted_text`: about 28; differs for CRLF and two blocks.

## Old bugs, not touched
- After a rollback a router file with one CRLF line is CRLF throughout (`_router_restore`).
- An uninstall stopped while it removes empty folders leaves some; the second run says "no installation found".
- `~/.local/beyin-launcher.json` holding `[]` gives a traceback in `user-launch claude`.
- Engine file damaged while an update is pending: `recover` refuses and points to `rollback`, which leaves a mixed engine.
- An API key that an agent writes into a receipt summary reaches later sessions of the same linked project unmasked.

## Not checked
- Windows and macOS (their branches were only read), Python 3.14, real clients, damaged neighbours of 3.36.0 and 3.37.0, stopped uninstall only as a sample.
- Slips: an early test tool cleared about 48 of its own scratch vaults with `shutil.rmtree` (since replaced); test vaults asked GitHub anonymously for the latest release, as the product does.
