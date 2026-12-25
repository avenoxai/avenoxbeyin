# Result: robustness and the workshop (f40, f44, g47), for 3.39.0

Base cdbe06c6. Branch `claude/avenoxbeyin-proposal-review-6i2370`. All numbers are my own, on Linux with synthetic data.

## In
| Piece | Decision | What it is now | Number |
|---|---|---|---|
| f40 | smaller | Backup and `.gitignore` of the note writer go through the existing `write_file`; an empty `.gitignore` is filled again. 4 lines in, 9 out | Kills with a broken file left: 10 of 854 before, 0 of 320 now |
| f44 | not taken; one small fix instead | `sync` lists OneDrive's copy `Threads-DESKTOP-4F7K2QX.md`; the docs name `--daily-layout off` for services that cannot leave a folder out | Up to 24 handoff lines sat only in such copies, unnoticed |
| g47 | smaller | One option, `run_v3_tests.py --changed [BASE]`, instead of a second script with an import graph and a cache | see below |

## f40: the writer
- strace killed note-edit before every changing system call (4 cases: small, large, second edit, new note). The old writer lost no text in 854 kills either.
  It left 7 half backups and 3 empty `.gitignore` files, which would let Git pick up private backups.
- With an editor that saves during the write: 300 runs, 169 of them killed (in the others the edit was finished or refused). No saved line lost.
- The proposal's own patch also reached 0. I left out its rebuilding of the readback and hashes: no measured gain.

## f44: why not
My simulation, 30 days, 2 computers, 7 to 9 days on which they do not see each other:
| | Today | Proposal |
|---|---|---|
| Git (real repositories) | 9 to 12 conflicts (Threads.md, archive) | 0 |
| OneDrive (model of its rule) | 26 to 36 copies | 0 |
| Syncthing (model of its rule) | 36 to 38 copies | 0 |
No line vanished from disk in any run. The proposal does what it says, but:
- **A job started on the desktop cannot be closed on the laptop.** The checkpoint step fails, and the desktop shows the job as open at every start. Today this works.
- **One computer still on 3.37.0** saw only 25 of 57 (second run 32 of 65) of the other one's latest cards, without a message. A rollback to 3.37.0 has the same effect (read, not run).
- **What a person sees:** before `Companion/Threads.md`, after also `Companion/Cihazlar/<32 letters and digits>/Threads.md`, one folder per computer, one more when the state is renewed.
- Triage finds 0 open topics there (run). The progress report, the scheduled check and web-kopru read only the shared file too (read).
- **One step to turn it on:** exists, one command with two settings. **Default for new vaults:** no, for the reasons above.
- For later: closing a topic from any computer, readable folder names, all readers, and an old version that says something.

## g47: which tests
- Order: tests that name the changed file, then those that share the rarest words with the changed lines. Edited tests always run. 400 recorded seconds, in parallel.
- 184 repairs that I had not used for choosing the order: the edited test was found for 168 (91 %).
- Same time budget, 184 other repairs: 60 s: 77 % (proposal 60 %), 180 s: 87 % (76 %), 400 s: 91 % (87 %).
- 20 repairs of the last three days, each test run against the unrepaired code, all red (one by timeout, so weak): `--changed` 16, the proposal's `push` 13, its `save` 4.
  My option has more recorded time (400 s against 173 s), but uses the parallel workers.
- On this branch: 34 modules in 114 s on 4 CPUs. It is a guess; CI must go on running everything.

## Checks at the end
- Independent attack: no lost text. 3.37.0 install, update, edits, rollback, undo and second update kept all notes and backups.
  It found four faults of mine, all repaired: a test that failed on macOS, ordinary names such as `Kurulum-Laptop-Ayarlar.md` taken for copies,
  `--changed` counting other people's commits, and an incomplete sentence in the docs. The repairs had no second attack.
- Full suite, Python 3.13: 651 modules in 17 minutes, 2 failed. Both fail on the untouched base too (next section).
- The four changed test modules also pass on Python 3.11 with a temporary folder behind a link.

## Left as it is
- `v3_outside_secret_refusal_test` fails on the base too: somebody must decide whether the new command `hafta` falls under that check.
- `v3_extras_kapak_codex_sandbox_test` (a signal while the run winds down) fails here 5 of 5 times, on the base as well. I did not look for the cause.
- A kill in the middle of a backup leaves `.beyin-note-write/backups/.beyin-xxxxxxxx`; the clean-up does not look there (before: a broken `.json`, also for ever).
- An empty `.gitignore` in a read-only `.beyin-note-write/` now stops note-edit. Very rare.
- OneDrive copies are known only by the names Windows gives (`DESKTOP-`, `LAPTOP-`), not by a name a person chose. Doctor's list of leftover copies does not know them.

## Not checked
- Windows and macOS themselves, a real OneDrive or Syncthing, power loss, three computers.
- No patch files: no edit was refused.
