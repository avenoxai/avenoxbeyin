# Verdict

People syncing one edited note in a large vault now wait for one walk, even if the edit comes last.
In a 20,000-note vault with a receipt, median sync time for that edit fell from 792 ms to 324 ms (59%).
Merge now for the measured speedup and the fix for private edits on filesystems without a usable change time.

## Measurement

macOS, Python 3.14.10, synthetic 200 folders × 100 short Markdown notes, one receipt and two generated views.
I timed `SyncEngine.sync()` including commit and homepage refresh, excluding startup, setup, editing and readback.
Both versions saw the same files, used separate SQLite indexes and alternated order across seven edits.
Each edit atomically replaced one file with equal-length text and restored mtime. I checked the indexed
SHA-256 and revision after every edit. An untimed sync with the clock advanced settled signatures between edits.
One more edit collected counters separately. Use a fresh temporary directory and the original checkout's scripts.

```sh
base=$(mktemp -d /tmp/beyin-sync.XXXXXXXX)
git archive b29a5981a template/.claude/scripts | tar -x -C "$base"
python3 -B bench/sync_one_edit.py --before "$base/template/.claude/scripts"
python3 -B bench/sync_one_edit.py --before "$base/template/.claude/scripts" --first
```

| One edit, last in the walk | Before | After |
|---|---:|---:|
| Wall median, ms | 792.04 | 323.52 |
| CPU median, ms | 691.82 | 259.81 |
| Walk, scandir calls / Markdown names considered | 412 / 40,004 | 207 / 20,002 |
| Metadata, stat / lstat | 80,022 / 2,128 | 20,020 / 1,917 |
| Of those, signature stats | 40,001 | 20,001 |
| SHA-256 calls / input bytes, including SQLite payloads | 40,012 / 10,058,583 | 20,013 / 5,029,945 |
| Edited Markdown reads / bytes | 3 / 147 | 2 / 98 |
| Frontmatter parses / record JSON decodes | 2 / 20,003 | 1 / 3 |
| Receipt source parses / projection calls | 0 / 1 | 0 / 1 |
| Homepage refresh calls / atomic view writes | 1 / 0 | 1 / 0 |
| SQLite trace callbacks, including triggers | 126 | 121 |

Counts are successful Python calls, including supporting directories and views. Reads count `Path.read_bytes`.
The two remaining note reads parse the file and independently validate the bytes before indexing.

## Implementation and review

- `template/.claude/scripts/beyin_v3_sync.py` removes the speculative second inventory. One sorted
  `os.walk` uses scandir and handles edits, generated files, copies, exclusions and unreadable directories in order.
  Each hit still needs a plain path, fresh file metadata, matching owner and indexed payload hash.
  Only newly read signatures are compared for writing. Retained warnings still follow the source.
- `beyin_v3.py` carries the Windows device number so one fresh stat can check both receipt aliases and freshness.
  Review hard links and the slow path for reparse points. Weak clocks now force reads as they do in retrieval.
- Under the same SQLite writer lock, a verified edge-free map stays edge-free if all written rows have
  aligned IDs and no supersedes edges. Any edge or missing proof keeps the existing diagnostic path.
  Review this assumption if a future sync step adds another writer to the records table.
- `docs/v3/MARKDOWN.md` explains freshness in Turkish. `bench/sync_one_edit.py` reproduces the comparison.

## Next steps by value

1. **M, reduce large-note CPU and memory.** Avoid transferring and hashing every indexed body on a hit.
   First bind signature rows to the existing map generation with invalidation on signature writes as well as
   record and owner changes. Prove rollback, stale metadata and homepage-policy equivalence before lazy loading.
2. **M, avoid graph rebuilds for vaults with edges.** First profile a vault with one supersedes link and add
   an indexed edge table updated by the same transaction. Recheck missing targets on moves and deletions.
3. **L, reduce the remaining 20,000 metadata probes.** Prototype a platform change journal with a persisted
   cursor and volume identity. Require a full walk on overflow, gaps, unsupported volumes or cloud ambiguity.

## Tried and rejected

Directory timestamps cannot prove unchanged child content. The replacement test restores the parent timestamp too.
I replaced the initial two-walker prototype with one walk so additions and malformed files also avoid a restart.
I kept fresh stats instead of cached DirEntry metadata and kept receipt rendering because privacy and manual
view edits can change independently of receipt timestamps. The measured case already wrote zero views.

## Not checked

No full suite, native Windows, Linux, live OneDrive, real Git checkout or network filesystem.
The scan remains linear. A provider that silently restores every trusted stat field, including the change
time and file ID, is indistinguishable from an unchanged file without reading it. Use `sync --full` there.
The existing separate receipts-directory cache is unchanged. The timings cover a warm index and small files.
