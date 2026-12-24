# Review of maint/train-20261224f (#1831), head d5aedfa4

**Result: fix first.** Two corrections are needed: 52c1f7c4 (update and links) and 86bbb66c (second stem). Everything else
I read can be merged. `tests/v3_train_review_test.py` holds 7 tests that fail on this head; with the corrections below
all 7 pass, and so do the parked-topic, recall-deadline and archive-reuse modules (Python 3.13). Synthetic data only.

| Commit | Verdict |
|---|---|
| 52c1f7c4 withdrawn module | **fix first** (P1, P2; P5 can wait) |
| 86bbb66c second stem in two counts | **fix first** (P3) |
| bcadb052 archive folder | merge; P4 is small and can follow |
| cb24979a, 0d9357e9 daily cleaning | merge |
| 83f22f81 parked topic whole | merge |
| 428b4751, 1a619318 elevated shell | merge |
| cec3298d uncut copies | merge |
| ca47f758 repeated notes | merge |
| f57a16df, 4b66d060, 45d1e9a9 | merge (read; own test modules only, see the suite below) |
| 5d7bcd30, b178ceef exam; f1a6c806 | merge (exam files are not in the package; f1a6c806 only read, its numbers not repeated) |

## Problems
**P1, serious. An update can stop half way with no way out.** `scripts/install_v3.py:1977-1995`. Install 3.32.0, move
`.claude/scripts/beyin_v3_codex_sources.py` out of the vault, leave a link to it, update. The plan accepts the link, 115 files
are written, then `_destination` refuses: "transaction target escapes root". The version stays 3.32.0 with new modules;
a second update, `recover`, `rollback` and `--uninstall` all fail until the link is removed by hand.

**P2, serious but rare. The update deletes links the user made, also of modules that still ship.** Same lines. `planned` is
keyed by the resolved target, so a linked module looks withdrawn. Move `beyin_v3_exclusions.py` to `Kasa/ortak/`, link it,
update from 3.32.0: the link is deleted, then `doctor` and `rollback` end in ModuleNotFoundError. Without the new rule the same
vault updates and rolls back. It happens for a module whose bytes did not change; a changed one is refused before any write.
A link to the withdrawn module itself is deleted too (its target stays), and a rollback leaves a file where the link was.
*Correction for P1 and P2*, after `path = vault / name` in that loop. It also covers a folder of that name, which now stops
every update with IsADirectoryError:

    if withdrawn.fullmatch(name) and (path.is_symlink() or path.is_dir()):
        preserved_excluded.append(name)
        continue

**P3, medium. The two counts skip the checks the search makes for a second stem.** `beyin_v3_companion.py:1374` and `:1947`
use `_case_roots`; the search uses `_query_cases`, which also asks for the written root, stopwords and a stem already asked for.
- Lost note: "nerede kalmıştık, kulübesini vernik astar" in a large vault. kulübe and kulüp share a stem, so the quick answer
  `Kulüp.md` counts as the named note and the search ends. f1a6c806 also brought the note that says "Kulübesini marangoz ölçtü".
- Topic nobody asked for: "... salon için kumaş hangisini aldık" also brings the parked topic that says "hangi renk".
- One word counts twice: "site ve sitesini, depo kira" brings the topic "site bekliyor" beside the one with depo and kira.

*Correction:* use `_query_cases(topic, words, STOPWORDS)` in both places and count a second stem only where its test accepts the text.

**P4, small. `Arşiv` itself is matched by its exact bytes.** `beyin_v3_compact.py:135`. On Linux a folder `Arşiv` in NFD form
(from a Mac), `arşiv` or `ARŞİV` is not found, so a second one is opened (as in 3.32.0). New: beside an `Archive` folder the
backups now go there, although the document says `Arşiv` wins. *Correction:* compare NFC, casefolded names for all three.

**P5, small. "Removed" is reported although the file stays.** `install_v3.py:1988`. A second machine that installed over synced
files has the module itself as `original`; the update writes it back, lists it under `removed` and drops the record.
*Correction:* plan None when `original` equals the installed bytes.

## What was checked
- **Update:** published 3.31.0 (checksum verified) and 3.32.0 to a package built from this head, rollback, forward, uninstall.
  Untouched, read-only and CRLF module: deleted, rollback brings bytes and mode back. Edited module, dangling link and the
  user's own `beyin_v3_benim.py`: never touched. The package loses exactly one file and gains none.
- **Stopped update or rollback**, killed after 5 different writes, then `recover` or `rollback`: 32 of 40 combinations on this
  head (20 from 3.31.0, 12 from 3.32.0; my time limit cut the rest) and 40 of 40 on 50538a2d. All ended whole, no pending journal.
- **Daily cleaning:** 4 random sequences of edits, deletions, hiding, project prompts and warm-ups (30 and 420 notes, 170 prompts):
  delivered notes identical to 2519ec07, counts equal a full count, no valid note missing, no hidden or deleted note served.
  No loop: `passage_warm_due` waits by its own log (read in the code; the module's tests cover it).
- **Parked topics:** 64 combinations of client, budget (300 to 16000) and vault size with a topic of 900 lines: never over the
  budget, never twice. A private Threads.md, also one made private after the last sync, is not shown.
- **cec3298d:** 180 recall questions against 2519ec07: 58 texts differ, all in a large vault, each only in the first character
  of a line, which is now the right one.
- **ca47f758:** 784 turns in 4 random sessions: 263 notes held back, every one had been given word for word before; compared with
  the turn without the filter nothing new was lost; repeats 0 (167 before, in the first two sessions). At most 2 rounds; each round
  drops a record, so it ends. Extra time not measurable: about 3 ms per turn both ways. The ledger stays under its limit (249 of 262 KB).
- **Elevated shell:** every Exception from the Windows call gives no warning and no failure (simulated); the output is plain ASCII.
- **scripts/evaluate_v3.py:** 16 of 16 cases on 3.11 and 3.13, same as 2519ec07 apart from the runtime hash.
- **Full suite on this head, Linux, 3.11.x and 3.13.18:** still running when this was pushed (526 modules, the slowest first); 9 done on each, none failed. A later commit adds the result.

## Not verified
Windows and macOS by hand (only GitHub's own jobs), a real case-insensitive file system, the exam with a real model, the other
commits of #1831 that you did not list, and 3.30.0 or older as a start.
