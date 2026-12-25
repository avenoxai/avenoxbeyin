# Crash recovery for Beyin V3

## Verdict

Git users retrying an interrupted `note-edit` get better protection against accidentally tracking private backups or finding unreadable ones.
Both versions recovered the exact note every time, while affected kill points fell from 21 of 78 to 0 of 68 on macOS with hard links and to 2 of 68 with links disabled.
Merge the smaller writer now for safety, accepting two extra flushes and a first-edit median of 12.2 ms versus 8.7 ms on the tested volume.

## What I measured

I used CPython 3.14 on macOS with local hard links, a private Turkish note with a BOM and CRLF, one evidence note,
an existing index and no previous writer folder. The command was `SyncEngine.note_edit` with a key and write tracking.
The replacement still contains its anchor, so a second application would be visible.

| Measurement | Original | Revised |
|---|---:|---:|
| Process kills, one fresh vault per point | 78 | 68 |
| Wrong source bytes or failed recovery | 0 | 0 |
| Empty local .gitignore surviving retry | 2 | 0 |
| Unreadable file under backups/*.json | 19 | 0 |
| Python stream writes, including buffered JSON chunks | 22 | 5 |
| fsync calls including directories | 7 | 9 |
| SQLite INSERT / DELETE statements | 11 / 3 | 11 / 3 |
| First edit median, 21 fresh vaults after one warmup | 8.714 ms | 12.229 ms |

The counts cover different traces and include buffered writes with identical disk states. They do not estimate failure rates.
The clock includes the command only, without tracing, setup or interpreter startup. No speedup claimed.
Run separately from the repository root. Runs with residual problems intentionally exit 1 after reporting them.

```sh
d=$(mktemp -d /tmp/beyin-before.XXXXXXXX)
for f in beyin_v3_notes.py beyin_v3_note_metadata.py
do
  git show b29a5981a:template/.claude/scripts/"$f" > "$d/$f"
done
TMPDIR="$d" python3.14 -I -B bench/note_edit_crash.py "$d"
TMPDIR="$d" python3.14 -I -B bench/note_edit_crash.py
TMPDIR="$d" python3.14 -I -B bench/note_edit_crash.py --no-links "$d"
TMPDIR="$d" python3.14 -I -B bench/note_edit_crash.py --no-links
HOME="$d" TMPDIR="$d" python3.14 -B tests/v3_note_review_test.py
```

`bench/note_edit_crash.py` first traces the real successful operation. It then kills one child per observed boundary
and checks each trace prefix against that run. It covers file creation, writes, flushes, close, permission and namespace
changes, fsync, SQL changes and both sides of commit. Each interruption gets a fresh engine, the same request and a
second retry. Checks cover old or new source bytes, exact decoded backup and evidence, the ignore rule, a body-free
retry record, single publication, SQLite integrity, matching source hash and private visibility.
With `os.link` disabled, POSIX reserves an empty destination before rename. Killing in that gap still left one empty
ignore file and one empty unreferenced backup in separate cases. In both cases the retry had a valid undo copy.

## Write order, crash windows and recovery

I = `scripts/install_v3.py`. Other names abbreviate `template/.claude/scripts/beyin_v3_*.py`.
The first four commands already share `update.locked` and `update._apply`. J is state/update-journal.json with old
and new bytes or absence. A kill before an atomic replacement leaves the prior target and possibly a temp file.
After replacement the new target is visible. With J present, recovery verifies the vault, adjusts for hook ownership,
sweeps updater temps beside vault targets and skips completed changes. It applies only to expected bytes and stops
on a third version. A multi-file operation can be visible in part. Each row follows the actual order.

| Command and entry | Writes and kill windows | Recovery |
|---|---|---|
| Install, I `_install` | Rebind, cache cleanup, part choices and changed or deleted file copies may precede J. Then J → managed files → v3-install.json → verification and migration → version → last-update.json → clear J → exclusions and companion. | Before J rerun with the same flags. With J the installer resumes, then runs `_finish_resumed_install`. After J a fresh run may be needed for the final steps. |
| Update, `update.update` | Local package preflight precedes J. Same managed order. Cutover receipt can precede refreshed J. The stamp follows verification. A kill between backup and unlink leaves both. Cache and notices follow. | `recover` or another update resumes J, matching an existing cutover receipt. Rollback can cancel. Reinstall preserves the earlier upgrade's preimages. Explicit repair options delegate to I. |
| Rollback, `update.rollback` | Reads pending J or last-update. Can preserve a conflicting J separately. Launcher and Kapı removal may precede inverse J. Then optional index removal → restores, modes and times → version last → drop consumed backup → clear J. | Before inverse J rerun rollback. A pending rollback continues in its recorded direction. It can keep later edits and set the old journal aside. A normal rollback refuses unmergeable edits. Cancelling preserves an unrelated prior backup. |
| Uninstall, I `follow_edits` | Changed copies and launcher or Kapı removal can outlive a pre-J kill. J → unlink mirrors → restore or delete managed files → remove manifest → runtime pointer last → drop backup and J → empty-folder cleanup. | Rerun `--uninstall` to replan subsequent edits and resume. Plain recovery stops on conflicts. After J only cleanup or reporting may remain. Notes and state stay. |
| Checkpoint, `checkpoint.run_checkpoint` | Card → Threads → optional compact and sync → receipt → learning rows → optional chat trace. A kill keeps the completed prefix. Step errors can also leave later steps completed. | Resend the same request and session. Live or archived markers prevent repeats and trigger index repair. Receipt intent and event ID, learning IDs and a pinned trace day plus paragraph or completion marker govern retries. No global undo. |
| Compact, `compact._compact_files` | Lock, preflight, private move or full/delta archive → decisions → carried open items → live note last. A kill before the last step leaves the card live. Backup-only cases keep it live too. | Rerun compact. Verified moves and backups are reused within the scan window. Keys and existing items suppress repeated additions. An external save can trigger conditional undo of this run's appends. A kill cannot run that undo. |
| Note-edit, `notes._apply` | Ignore and lock → stage source → backup for an existing note → optional pending key → publish → directory flush → sync and readback → homepage work → seal key. Old direct creates could expose empty ignore or partial JSON. | Before publication retry against the original hash. After publication matching keyed retries verify and repair the projection. Completed keys reject later changes. Without a key reread and sync. A pending pre-publication retry can leave two valid copies. |

## Shared mechanism and implementation

Use one protocol per file under the command's existing lock. Stage and flush the payload beside its destination,
publish once with either exclusive creation or checked replacement, then verify by rereading the source and projection.
For multiple files publish prerequisites first and mark completion last. On retry compare current bytes with the
expected old and new versions. Apply only to old, verify new without writing it again, and preserve any third version.
Retain the command's existing evidence, such as J, the note hash or a verified archive record. This keeps private text local.

- `beyin_v3_notes.py` uses the existing `create_note` for the ignore rule and `atomic_note(expected_exists=False)` for backups.
  Both use `publish_new`. Backup JSON and names stay compatible. New backups use private stages. Fresh and replayed
  writes share one projection check. One digest feeds the journal, write log and verification. Publication is recorded
  before optional logging so a later exception reports a partial write.
- `beyin_v3_note_metadata.py` cleans a temporary name only after exclusive creation succeeds. Review the first-writer
  race, preservation of existing rules, and the additional POSIX backup directory flush before replacing the note.
- Production shrinks by five lines across these two modules. The shared lock setup also runs for readers and other
  cooperating writers. The two extra flushes are for the new ignore file once and the backup directory on each edit.
- `tests/v3_note_review_test.py` distinguishes backup and source directory flushes. Six targeted checks fail on the
  original. Seven focused checks passed on CPython 3.11–3.14. On 3.14 I also ran the review, policy and publication
  modules (one filesystem case skipped), ten note-edit cases, three homepage cases and the no-link edit case.

## Next steps by value

1. **M** Close both remaining reservation windows. Extract the OS-exclusive rename used by
   `yakala._agent_rename_noreplace` for `publish_new`, preserve standalone Yakala and rerun `--no-links`.
   Keep the portable fallback on filesystems that support neither operation. Target zero failed points where rename is supported.
2. **M** Avoid one large backup write per ordinary upgrade. Prototype promoting the finalized J to last-update by
   same-directory replacement. First test legacy mixed runtimes, cancellation and the distinct merged reinstall backup.
3. **S** Reuse the projection comparison in checkpoint. Start with its replay tests and retain the fast matching-row path.
   Expected gain is one fewer independent interpretation of a repaired note.

## What I rejected

I rejected a new SQLite journal for all seven paths. It would copy private material across storage boundaries and
make offline installer recovery depend on the runtime it is replacing. Replacing existing backups by name would also
weaken exclusive creation. I kept the two key states because a committed key must reject a later manual revert.

## What I did not check

Only the keyed existing-note engine path was killed exhaustively. No CLI startup, power-loss, kernel write splitting, SQLite page fault,
concurrent editor during a kill, actual linkless filesystem, Windows or Linux run.
Abandoned stages can remain and this change does not repair existing empty rules or broken backups. No full suite.
