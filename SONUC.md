# Data-safety review before 3.34.0

Read: the whole difference v3.33.0 → `maint/taban-20261225c` (146 files). Run: 3.33.0 with real use → update → use →
rollback → use → update → use. Verdict: **the update and the rollback themselves lost nothing.** The problems were in
commands and in the installer's new "put deleted files back". All of the ones below were reproduced, then fixed.

## Fixed, most harmful first (R = new since 3.33.0)
1. A code block opened on a list line (`` - ```sh ``) hid every topic below it: `companion-compact` moved live topics to the archive. A step now also reaches the right topic.
2. A line that a person added to a session's card was overwritten by that session's next checkpoint. The edited card now stays below the new one.
3. R: deleted `CLAUDE.md` or `config.toml` came back without the person's own text; a later uninstall deleted the last copy and called it kept. A `settings.json` deleted alone stays deleted, and after the next install or update no longer blocks uninstall.
4. R: rollback after such a repair deleted the files again, reported success and left a vault that did not start.
5. `## Kapanması gereken işler` (open work) was treated as closed: hidden at session start, archived. Same in web-kopru.
6. R, `secret_filter` on: a word list in a note's header was saved as `[REDACTED]`; a conflict copy masked the person's own field; sending again a receipt that 3.33.0 had stored was refused.
7. R: rüya could no longer accept or reject a proposal deferred before the update.
8. The ingest server answered "accepted" for an empty note; web-kopru left out a malformed note block without a word (now `skipped_blocks`); R: silme-kapısı let `env -S 'bash -c' - 'rm …'` through.
9. Stale test: its stand-in for `sqlite3` lacked a name that the updater lock now uses. The product was fine.

Several fixes have follow-up commits: independent testers broke the first version, and the later version closes that.

## Numbers
- 28 commits besides this one. For each fix a test was seen to fail without it.
- Five vaults (plain; Turkish path + own `CLAUDE.md` + BOM; excluded adapters + read-only file; CRLF git; symlink): all notes of all four phases found, 0 conflicts, doctor clean; repeated on the package with the fixes (before commit 28).
- Stopped at every file replacement: update, rollback and install about 40 points each; recover, rollback, update and installer finish it. 213 confirmed writes during 10 concurrent update/rollback rounds: none lost.
- Each of the 27 changed modules swapped alone between versions: no wrong write. 18,146 note headers through both versions: none became less private.
- Subagents: 4 searched, 3 others attacked the fixes in several rounds. Steps written into 9,000 generated Threads files: 27,000 of 27,000 in the right topic (base: 12,731 right, 2,074 wrong, the rest refused). The very last commit (28, place numbers in the secret filter) is a tester's own patch and was not attacked again.
- Full suite on Linux, Python 3.13: 532 modules, 8,827 tests, one failure: `v3_extras_kapak_codex_sandbox_test` (`..._winds_down_after_an_error_...`). It fails the same way on the untouched base in this container; cause not looked into. A restart of the machine split the run: 450 modules ran one commit before the last fix, the other 82 and the secret-filter tests on the last fix.

## Left out, and why
- An agent that rewrites its own card by hand between checkpoints leaves one extra copy per rewrite. Beyin cannot tell the agent's edit from a person's, and keeping text is safer. Watch this after release.
- A deleted file comes back as it was at the last install; what was typed into it later is not recorded anywhere.
- `secret_filter` on: a list of words numbered 1 to 5 or more is still masked; an unlabelled phrase in shuffled rows with fewer numbers, or none, is not. 3.33.0 masked neither. `facts` is unchanged.
- Notes and tasks that the queue had applied before the update but not acknowledged can get a needless conflict copy (filter on). Nothing is lost.
- Older than 3.34.0 and rare: a write with the clock a year ahead shortens the `session-undo` list (notes and backups stay); cancelling a stopped reinstall can block the later return to 3.33.0; one stop point where moving a damaged journal away needs manual repair.
- For the release notes: a note with an indented `remote-allowed: false` leaves the index in 3.34.0 (`sync` names it).

## Not checked
- Windows and macOS (Linux only), Python 3.14. On 3.11 and 3.12 only the test files of the core fixes ran.
- Kills inside a SQLite commit, inside `recover` itself, power loss.
- The yakala agent worker, the desktop listener, rebuilding the research index, real cover-image runs, `devices --sync-once`.
