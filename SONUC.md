# Writing side reduction (for 3.40.0)

Base: `origin/maint/train-20261225-3390` at f993dc9ca. No feature, command, setting or message added.

| Module (`beyin_v3_*.py`) | before | after |
|---|---|---|
| sync | 3,525 | 3,349 |
| projections | 2,315 | 2,165 |
| retention (comments only) | 782 | 742 |
| notes | 1,265 | 1,209 |
| mutation | 1,017 | 886 |
| managed | 1,008 | 959 |
| writelog | 1,006 | 972 |
| devices | 1,127 | 1,082 |
| checkpoint | 1,046 | 983 |
| **Total** | **13,091** | **12,347** |

That is 5.7 %, **not the 12 to 20 % you aimed at**: 375 lines of code and 369 of comments. What is left is behaviour, or
protection that I could not prove to be covered twice.

## Patches
`patches/01` to `08` hold code, one module each. `09` holds only comments and docstrings of all nine modules (syntax trees
equal). Apply them in order with `git apply`. No test changes; the add and revert of one test removal cancel out.

## Proof
- Old against new, two processes: at least 2,000 inputs for nearly every changed function, 0 differences (exceptions below).
- 115 commands and hooks in each of three vaults (fresh, created by 3.5.0, nasty) plus a two-device Git cycle: output, notes
  and databases equal. Only the commit id in a conflict marker differs, because the vault's commit holds the scripts.
- After each code patch the test modules that name the module passed (for `03` 47 of 161). Full suite on 3.13 with all
  patches: 674 of 675 modules pass;
  `v3_extras_kapak_codex_sandbox_test` fails, as you said it does on the base.
- An independent subagent attacked the result: seven old releases updated and rolled back, 3,184 crash and outside-edit cases,
  random vault histories. It found that a half-finished update left the text of a forgotten receipt in the mutation queue, and
  that dropping the move of flat view rows could archive a person's diary. Both are taken back; its reproductions now
  behave like the base.

## For the owner (not done, no patch ready)

- **Mutation queue**, about 930 lines plus its CLI, 2 test modules and a section of MULTI-MACHINE.md. Off by default; scripts
  that queue writes would notice. Records still waiting hold note text, so it needs a release that asks for a last `--replay`,
  and `receipt-forget` must still clean the queue file. That is why there is no patch.
- **Levels of `devices`**, up to about 1,090 lines: opt-in, used by people with several computers on one Git remote.
- **`except ImportError` fallbacks** for `beyin_v3_files` and `beyin_v3_patterns`, about 50 lines here. Since 3.37.0 the
  installer writes new files first. Most other modules follow the same rule, so change it everywhere or nowhere.
- Small: `_safe_replace` and `_retry_sharing` in sync (6 lines, only for a rollback to 3.36.0 or older); the other names
  `text` and `expected_source_hash` in note requests (12 lines, clients that send them would notice).

## Left out on purpose
- Names newly shared between modules (vault link walk, unlock, spelling walk): they fail while an update is half done.
- Second loop of `_adopt_stale_receipt_views` and the proof of the 3.10 to 3.12 view format: files can still reach both.

## Not checked
- Windows, macOS and Python 3.14 (nothing ran there); 3.11 only for some modules, 3.12 not at all.
- Fewer than 2,000 direct calls: mutation replay (1,320 per seed), note journal (1,359), `log_writes` (166, code unchanged).
- A half-finished update was run at a few stops, most from 3.38.0; elsewhere only names were compared. From 3.12.0 or older the
  mutation module cannot load until `beyin_v3_notes.py` is updated as well.
- A failing SQLite commit, read-only folders, true parallel writers. Internal: `SyncEngine.snapshot_context` is gone and `restore_journals` needs its store; no caller here.
- Older than this work: a named pipe under a receipt view's name, or at a path a checkpoint cites, makes both versions hang.
