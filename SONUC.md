# Command line made smaller (for 3.40.0)

Base: `maint/train-20261225-3390` at `1c3a951f4`. No command, setting, option, message or default was added or removed.

| File | before | after | |
| --- | --- | --- | --- |
| `scripts/beyin_v3.py` | 5,248 | 4,493 | −14.4 % |
| `scripts/beyin_entry.py` | 3,616 | 3,187 | −11.9 % |
| both | 8,864 | 7,680 | **−1,184 lines, −13.4 %** |

**The aim of 15 % is not reached** (146 lines short). What is left in both files is one branch per command with rules of its own, and
Turkish text. The next lines could only go by joining lines or by removing a behaviour (see "For the owner").
## What is in (normal commits, no patch under `template/.claude/` was needed)
- Entry: tables for human texts (reasons, header fixes, Jev, homepages, conflicts), shared helpers for lists, names and warnings.
- CLI: one helper each for switches, `on|off` options, saved settings in `preferences`, reports in `doctor`, hook paths, reading input,
  "sync first" in recap/journey/context, the vault an index or record names. `hook-reconcile` writes through one plan.
- Repeated tuples of names are constants, the Jev notices one table; comments that only retold an old issue are gone.
- One compatibility branch is gone: `beyin.py` no longer captures the printed output of a CLI from **3.8.1 or older** (`return_result`
  came with 3.9.0). A search for dead functions, keys and options found none.

## Checks
- Same commands and installed hooks (Claude, Codex) in three synthetic vaults (new; damaged settings and notes; 3.20.0 updated):
  2,355 outputs and exit codes, all equal (run before the last two small commits). Files equal too, except random ids, times and random queue file names.
- Function fuzz, old against new: entry, 2,200 inputs per function; CLI, 2,200 to 3,000 for 29 functions, results, errors and files.
  Whole commands on the final code with random damage to settings: 25,680 calls (`preferences` 4,777, `doctor` 4,017, `context` 1,607, the
  others 757 to 870 each, so below the 2,000). Equal, but for one `free_bytes` of SQLite that did not come back in a second run.
- The whole argument parser (363 options, help, defaults) and 3,000 random command lines: equal on 3.13.
- Full suite on 3.13, final code: 675 modules, 3 failed: `v3_extras_kapak_codex_sandbox_test`, `v3_hook_previous_release_test`,
  `v3_web_search_race_test`. The same three tests fail on the untouched base in this container. No test was changed.
- One independent subagent attacked privacy, lost text, updates and rollbacks of 3.4.0 to 3.38.0, updates that stop half way and mixed
  files: no leak, no lost text. It found three differences: one is fixed (a batch `ingest` on a damaged index blamed a record; 2,000
  batches are equal now), two are listed below. One of its test runs called `update --check`, which asked GitHub for the latest version; the vault was synthetic.

## Known differences
- New `beyin.py` beside a CLI from 3.8.1 or older (an update or rollback that stopped between the two files): `--human` prints JSON.
- New CLI beside modules from 3.31.0 or older, files mixed by hand: `preferences` failed before and fails now, with another error name.
- Entry only, and only for values that no release writes (for example an excluded folder with an empty name, or a setting that is an
  object where the engine writes text, a skipped Git check without a reason): the text differs, or the result prints as JSON.
- `doctor`: if the reader of the `validity` part fails, its key `truncated` comes after the other keys. Same content.

## For the owner (nothing of this is done)
| Proposal | lines saved | who would notice | patch |
| --- | --- | --- | --- |
| Command `receipt-forget-preview`: `receipt-forget` without `--apply` shows the same and more | 8 | scripts that call the old name | `patches/sahip/01-receipt-forget-preview.patch` |
| `ingest-server` (HTTP capture; Yakala covers phones) | about 600 with its module | people who set up their own capture client | no |
| `journey` (monthly counts; `recap` stays) | about 930 with its module | people who read the monthly page | no |
| `chat-trace backfill` (old Claude Code sessions) | about 870 with its module | new users with old sessions, once | no |
| Detection of a state folder in a Windows Store container (`state_split`) | about 180 | Windows users with two state folders lose the warning: keep unless it is known to be gone | no |
| One state path resolver: the engine, the CLI, `beyin_v3_yakala.py` and `beyin_v3_yakala_notice.py` each have one | about 100 | nobody, but each file must also run beside files of another release | no |

## Left out on purpose
- A bug found, not changed: "file name is not valid utf-8" gets the text for a wrongly encoded note, though the name is the problem.
- `_guard_scripts_folder` stays in both files: it runs before anything can be imported.
- `state_inside_vault` repeats `beyin_v3_managed.within`: a privacy guard that must also work beside older modules.
- `_backup_hook_file` repeats `_backup_file` of the bridge: that one makes owner-only copies only since 3.25.1.

## Not checked
- Windows, macOS and Python 3.14: nothing was run there. 3.11: only the fuzz (150 to 400 inputs); 3.12: the files compile.
- Commands `main` of the entry as a function, terminals (all output went through pipes), real vaults, real clients, network calls.
- `patches/sahip/01` has not seen the full suite.
