b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** The train made installed hooks substantially faster while adding 37,724 lines across the repository. This patch removes 504 lines net, eliminates a second filesystem lookup per ordinary signed note and halves receipt scans on a successful Stop. All 154 installed hook outputs matched in the idle replay, and both failures in the full suite passed on rerun.

## Cumulative review

I reviewed `9943e8c0` (v3.33.0) through `b29a5981`, including merged branches. There are 1,964 commits, 524 merge commits and 76 repeated non-merge subjects. Repeated subjects alone are insufficient evidence of duplicate code.

| Measure | v3.33.0 | Train | Patched |
|---|---:|---:|---:|
| Product Python lines | 95,201 | 104,111 | 104,113 |
| Product Python bytes | 4,831,945 | 5,361,085 | 5,360,910 |
| Test Python lines | 189,632 | 217,765 | 217,273 |
| V3 test modules | 526 | 647 | 640 |

The train changed 676 files, +58,135/−20,411. Tests account for 28,259 net added lines. The patch changes 14 files, +127/−631. Its line savings come from tests and obsolete timing entries. Production saves 175 bytes and adds two lines.
Repeat with `git log --oneline v3.33.0..FETCH_HEAD`, `git diff --shortstat v3.33.0 FETCH_HEAD`, `git diff --shortstat FETCH_HEAD` and, in each tree, `wc -lc scripts/*.py template/.claude/scripts/*.py` and `wc -lc tests/*.py`.

## Installed performance

Linux, Python 3.12.14, 1,000 synthetic notes, warm caches, 31 measured runs. Wall-clock medians in milliseconds.

| Operation | v3.33.0 | Train | Patched |
|---|---:|---:|---:|
| SessionStart | 799.5 | 503.7 | 506.9 |
| UserPromptSubmit | 923.6 | 572.7 | 573.8 |
| PostToolUse | 228.2 | 149.9 | 130.1 |
| Stop | 202.7 | 111.2 | 88.0 |
| Search | 1,145.0 | 695.5 | 618.6 |
| Sync | 700.6 | 293.5 | 266.3 |
| Doctor | 1,602.8 | 1,101.9 | 919.4 |

The whole-prompt median is effectively unchanged by this patch. Separate runs fluctuate considerably, including operations untouched by the patch. The operation counts and isolated timings below provide the stronger evidence.
Use the train’s benchmark from the patched checkout, with `$r` pointing to each source worktree and a fresh `$w` for each.
`python3 bench/hook_speed.py prepare --source "$r" --work "$w" --notes 1000`
`python3 bench/hook_speed.py measure --work "$w" --notes 1000 --profiles warm --runs 31 --only SessionStart,UserPromptSubmit,PostToolUse,Stop,search,sync,doctor`

## What changed and why

- `eccd5cf7` and the signed passage path left two metadata lookups for ordinary notes. Reuse the no-follow signature stat. On 40 settled notes the count falls from 80 to 40. Links, unusual paths, exclusions, trust and the final delivered-byte verification retain their checks.
- `01125f01` made Stop scan receipt payloads again to detect edits after a receipt. The first scan already orders matching timestamps. Keep them, compare the latest against the edit, and preserve the microsecond tolerance from `49e663c2` and `4d0c508a`. Two SELECTs become one. All learning evidence remains available.
- `9b1ab193`, `44b5a8d1` and `fb12db50` converged seven writers on the same retry implementation. Seven separate Windows mocks survived. Fold their useful first-save, readback, refusal, cleanup, ledger and existing-anchor assertions into the shared tests. Keep Hatırla’s distinct MoveFileExW coverage.
- Risks include the changed private helper return type and a receipt arriving in the interval formerly occupied by the second SELECT. That arrival can cause one extra reminder. Windows change-time retrieval can cost extra on unsettled notes. No persistent format or write path changes.

## Isolated measurements

Median CPU milliseconds over 51 repetitions, train → patch. The 2,000-note eligibility pass took 28.883 → 25.891 (−10.4%). An edit and successful Stop took 2.700 → 2.100 with one receipt, and 22.200 → 11.218 with 5,001 receipts (−49.5%).
Run the following for each `$r` using Python 3.12.
```bash
PYTHONPATH="$r/template/.claude/scripts" python3 -B - <<'PY'
import json, statistics, tempfile, time
from pathlib import Path
from beyin_v3_sync import SyncEngine
from beyin_v3_hook import receipt_reminder
with tempfile.TemporaryDirectory() as d:
    v,s=Path(d)/'v',Path(d)/'s'
    v.mkdir()
    for i in range(2000):
        (v/f'{i}.md').write_text(f'# Plan {i}\nNebula kalibrasyon.',encoding='utf8')
    e=SyncEngine(v,s)
    e.sync()
    time.sleep(2.1)
    e.sync()
    rows,check=e.store._signed_records()
    assert check and len(rows)==2000
    def select():
        assert e.store._eligible(records=rows,unchanged=check)==(rows,0)
    def stop():
        for event in ('PostToolUse','Stop'):
            assert receipt_reminder({'session_id':'my-session'},s,'claude',event,gate=True) is None
        assert not list((s/'receipt-reminders').glob('*.edited'))
    def measure(f):
        f()
        times=[]
        for i in range(51):
            t=time.process_time_ns()
            f()
            times.append((time.process_time_ns()-t)/1e6)
        print(f.__name__,statistics.median(times),sorted(times)[48])
    measure(select)
    with e.store._connect() as db:
        row=dict(harness='claude',session='my-session',created_at='2035-01-01T00:00:00Z',summary='ok')
        db.execute('INSERT INTO receipts VALUES (?,?)',('own',json.dumps(row)))
    measure(stop)
    with e.store._connect() as db:
        other=json.dumps(dict(row,session='other',summary='x'*512))
        db.executemany('INSERT INTO receipts VALUES (?,?)',((str(i),other) for i in range(5000)))
    measure(stop)
PY
```

## Verification

- Both new operation-count tests failed on the train with two calls instead of one. They pass on the patch.
- `python3.13 scripts/run_v3_tests.py --jobs 5` completed in 4,138.5 seconds, exceeding the planned time. 10,027 tests, 183 skipped, 638 of 640 modules passed initially. The two failing modules passed all 151 tests on rerun with a Linux child reaper. The cover-generator timeout failure reproduced on the clean train because PID 1 leaves zombies. The secret-filter CPU threshold passed unchanged on rerun.
- Installed replay used `bench/hook_speed.py prepare --notes 300`, then `install --source "$r"` and `answers --prompts 100 --seed 9 --label "$label"` for each tree, all with the same `--work` and `--notes 300`. `diff base avenoxbeyin` found one difference in 159 events, the doctor worker PID. A loaded replay also differed on 30 sync deadline warnings and their resulting budgets.
- A separate fixed-index comparison matched 201 rendered answers and 216 Stop decisions and marker sets byte-for-byte. Private, subsequently privatized and externally redirected synthetic markers stayed absent.
- `git diff --check FETCH_HEAD` and `git apply --check` in a clean detached `b29a5981` worktree passed. The patch is 1,096 lines.
- Unchecked environments include native Windows, macOS, Python 3.11 and 3.14, cold caches and real client installations. All data was synthetic.

## Next steps, in order

1. **M — Doctor.** SQLite tracing showed three ordered full payload scans plus another unordered scan on the train. Share one ordered snapshot, starting with completion, validity and supersedes checks. Expected gain is up to three full scans per doctor invocation. Preserve private-row filtering.
2. **S — Turkish open work.** `85a48239` through `2a3a6732` keep “Kapanması gereken işler” open in companion. Triage still drops its `### Ödeme` item after `702b4deb`. Share the heading predicate, starting with that fixture. Expected gain is recovering omitted open items.
3. **S — Shorter guidance.** The healthy doctor fixture grew from 818 to 1,066 characters and repeats first-session guidance. Consolidate the opening and per-client diagnosis. Stop grew from 847 to 1,040 characters after `be7978e2`. Retain the instruction preserving the user's final answer.
4. **S — Doctor imports.** Audit hooks showed two engine executions. Start at `scripts/beyin_v3.py:627` and reuse the canonical module when its path matches. Expected gain is one engine execution per doctor invocation.

I rejected removing final freshness checks, privacy gates, standalone updater recovery or Hatırla’s special retry. I also retained the JSON PreCompact answer restored by `ef6ca82a` and the deleted-task ID refusal restored by `ff4444ea`. Changing either would revive an already resolved contradiction.

# PATCH

