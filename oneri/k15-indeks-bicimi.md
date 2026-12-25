b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict — No to shipping this format yet.** The prototype reduced median warm lookup at 20,000 notes from 1,809 ms to 88 ms, with identical answers across all 63 benchmark prompts. The strongest finding is that reading and checking every record dominates prompt latency, while rebuilding the immutable map after one changed note costs an additional 11.35 seconds.

## Measurements

Linux 6.18, Python 3.12.14, four-core CPU quota, 16 GiB memory, overlay filesystem. Synthetic Turkish and English Markdown, using the repository's seeded `hook_speed` generator.

**Query wall time in milliseconds, including Python startup and exit**

| Notes | SQLite cold median / p95 | Map cold median / p95 | SQLite warm median / p95 | Map warm median / p95 | Warm speedup |
|---:|---:|---:|---:|---:|---:|
| 300 | 154.5 / 204.5 | 71.5 / 152.6 | 97.6 / 126.2 | 71.0 / 97.8 | 1.37× |
| 3,000 | 830.2 / 957.6 | 81.6 / 270.9 | 327.3 / 433.9 | 75.9 / 255.0 | 4.31× |
| 20,000 | 4,901.5 / 5,966.3 | 99.9 / 916.9 | 1,808.8 / 2,601.9 | 87.6 / 1,047.6 | 20.65× |

**Index sizes in MiB**

| Notes | memory.sqlite3 | passages.sqlite3 | SQLite query total | Map + checksum | Projected installed total with map |
|---:|---:|---:|---:|---:|---:|
| 300 | 1.527 | 0.426 | 1.953 | 0.344 | 1.871 |
| 3,000 | 14.238 | 4.129 | 18.367 | 3.382 | 17.620 |
| 20,000 | 95.141 | 28.348 | 123.488 | 22.719 | 117.859 |

The map needs 81.6% fewer query-file bytes at 20,000 notes. Sync and receipts still require the main database, so replacing `passages.sqlite3` saves only 4.6% overall.

**Build wall time in milliseconds**

| Notes | Shared initial sync | SQLite build | Map build | Shared one-edit sync | SQLite refresh | Map refresh |
|---:|---:|---:|---:|---:|---:|---:|
| 300 | 325.5 | 268.6 | 231.5 | 283.0 | 85.0 | 225.6 |
| 3,000 | 2,058.9 | 2,176.9 | 1,924.5 | 1,848.7 | 308.2 | 1,875.1 |
| 20,000 | 14,276.0 | 14,232.4 | 12,718.2 | 13,639.4 | 1,886.9 | 13,234.8 |

Build columns are additional to shared sync. Each build was timed once per size in the final run, SQLite first. At 20,000 notes, approximately seven median warm queries recover the extra cost of one map rebuild.

**Repeat with** `python3 bench/measure_prompt_map.py`

- 21 distinct seeded questions per size, alternating backend order, four fresh processes per question.
- Cold means index pages evicted with `POSIX_FADV_DONTNEED` and zero residency verified with `mincore`. Interpreter files and Markdown remain warm. Warm means the immediately following fresh process.
- The workload measures strict retrieval and actual `prompt_context` rendering, with a 5,000-character budget. It excludes lifecycle startup, sync waiting, optional advice, feedback, continuation, project triggers and hook deadlines.
- All 63 comparisons matched rendered text, delivered records and evidence. 34 prompts delivered records. A further 65 mixed-corpus comparisons checked ranking, excerpts, evidence and alternate budgets.
- The warm signed-record read and eligibility check alone took 78.4, 249.2 and 1,565.6 ms respectively, including startup, median of five processes.

## Implementation and risk

The existing SQLite passage index already has binary postings. The experiment moves eligibility and frequency computation to sync, then reads a sorted UTF-8 term table, delta-varint postings, fixed-width passage offsets and independently compressed record payloads through read-only `mmap` and `struct`.

The mapped query process disables the SQLite module entirely. Both paths share the product ranker, clipping, evidence and renderer. Installed hooks remain unchanged.

The writer invalidates a four-byte checksum marker before sync, atomically replaces the map using the existing Windows retry helper, then publishes its checksum. A failed replacement leaves the old map unavailable. Readers recheck the marker and original source bytes before delivery. Corrupt, truncated, stale or mismatched maps abstain.

The prototype assumes a single coordinated writer and the default internal, unscoped pool. Homepages are refused. Other writers, exclusion changes and forget operations would need coordinated invalidation before deployment. Full-file CRC32 detects accidental damage and reads every mapped page.

## Next steps in order of value

1. **M — Make existing SQLite retrieval selective.** Target most of the measured 1.57-second scan cost at 20,000 notes. First persist eligible document IDs, passage counts and task metadata with a generation, then fetch payloads only for admitted candidates.
2. **L — Incremental immutable segments.** Target the 11.35-second refresh penalty. First split the map into independently replaceable document groups and benchmark one changed note with a generation manifest.
3. **M — Validate production lifecycle parity.** First replay private supersession, exclusions, forget, project rules, concurrent sync and Windows sharing violations against both backends. This is required before enabling either optimization.

## Rejected and unchecked

- Rejected immediate replacement of SQLite. Large query gains coexist with expensive refreshes, modest installed storage savings and additional consistency obligations.
- Rejected cached note delivery without source verification and in-place modification of mapped files.
- Did not measure a fully cold operating system, real user data, Windows/macOS performance, Python 3.11/3.14, concurrent writers or the complete repository suite.
- Python 3.12 targeted run passed 310 tests with three skips. Python 3.13 passed 191 with three skips in a smaller run. Two new tests were also verified to fail against the original product scripts.
- Repeat prototype tests with `python3 -m unittest discover -s tests -p v3_prompt_map_test.py`.
- `git diff --check` and `git apply --check` against a clean `FETCH_HEAD` worktree passed. The complete patch is 831 lines.

# PATCH

