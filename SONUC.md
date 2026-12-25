# Result: one way to write a file

Branch `claude/file-write-resilience-4jjo91`, on top of `fda80860` (the coming 3.34.0).

## What changed

- New `template/.claude/scripts/beyin_v3_files.py` (146 lines): `write_file`, `replace_file`, `rename_file`, `remove_file`.
  It writes a temporary file beside the target, flushes it, replaces the target, keeps the permissions and
  removes the temporary file. A reader, a full disk or a kill sees the old file or the new one.
- On Windows errors 5, 32 and 33 it waits up to 0.95 s in six steps (before: 0.225 s in three modules, no wait
  elsewhere). A read-only file is not waited for. When it really fails, a short Turkish message says why.
- If the caller compared the file first, it compares again after each wait. An edit that a person saves
  meanwhile stays.
- Hooks where a prompt or a three-second limit is waiting try once, as before.
- A link is followed or replaced as before; each caller still decides.
- Every user of the module has a fallback, so an update that stops halfway still runs. Files that run alone
  (updater, Yakala, some extras) carry a copy; the test compares the copies.

## Numbers

- Calls that replace or rename another way: 90 before, 18 now, all on a list with a reason.
- Writes in place in the runtime, CLI and installer: 41 before, 24 now (V2 engine, temporary folders, new files).
- 60 files outside the tests: +1432/-929 lines. 30 test files: +1451/-126.
- `tests/v3_file_writes_test.py`: 25 tests, about 10 s. It runs 52 real write places against a short and a long
  hold, simulates a full disk, a read-only file and a kill between every two steps, and fails when new
  code replaces or renames a file another way.

## Independent checks

Four subagents tried to break the result. They found 15 problems, now fixed. The worst: an edit saved during a wait was
overwritten, Rüya could not save its vectors, and the bridge lost its context reminder.

## Tests run

- All 532 `tests/v3_*test.py` files (8839 tests) on Linux with Python 3.13, on the last code commit: 530 pass.
  The other two fail the same way on the base: `v3_extras_kapak_codex_sandbox_test` (one test) and
  `v3_uninstall_user_text_test` (one test).
- `v3_file_writes_test.py` also on Python 3.11, 3.12 and 3.14: passes. The other files ran only on 3.13.
- New modules beside those of v3.33.0, as after a stopped update: imports and sampled writes work.
- Some commits earlier: `scripts_test.py`, `antigravity_test.py`, `evaluate_v3.py`, two shell tests and the Rüya suites pass.
  `upgrade_transaction_test.sh` fails in steps 9 and 16, on the base too.

## Left out, and why

- V2 engine (`compile.py`, `flush.py`, `antigravity_hooks.py`, `render_*.py`): frozen; the installer knows its hashes.
- `beyin_v3_import_guard.py`: may use only `sys` and `os`; it writes a cache.
- `extras/ruya/upgrade.py` and `e5.py`: swap whole folders and can be run again.
- `triage_round.py`, `evaluate_v3_answers.py`: maintainer tools.
- Plain best-effort removals: the guard does not list them; one that fails loses nothing. It also does not check
  in-place writes in the extras, and it misses unusual forms (`open(p, mode)`, `r+` with `truncate`).

## Good to know

- JSON state files now have LF line ends on Windows too (text mode wrote CRLF). Both are read.
- `template/.claude/hooks/*` and the keys of `.beyin-preferences.json` are untouched; no new dependency.

## Not checked

- Real Windows and macOS, OneDrive, antivirus programs and network drives. All Windows errors are simulated on Linux; the Windows CI should run before a merge.
- One long command at the start was closed while it waited for permission. Its work was done in separate steps.
