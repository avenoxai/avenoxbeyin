# Verdict
Across 30 commits, Beyin developers would have run a median of 7 modules on save and 22 before push, down from 646 in CI. The POSIX plans selected both existing checks whose failures I reproduced, with median estimated test times of 12.8 seconds on save and 170.4 seconds before push. Merge the opt-in selector now and keep full CI mandatory.

## Measurements
Run from the repository root. The commands below preview plans and inspect local history. They never run the full suite.
```sh
python3.11 -B scripts/select_v3_tests.py save --files template/.claude/scripts/beyin_v3_update.py
python3.11 -B bench/replay_v3_selection.py b29a5981a --system posix --watch v3_ingest_server_test.py v3_file_writes_test.py
python3.11 -B bench/replay_v3_selection.py b29a5981a --system windows
python3.11 -B -m unittest discover -s tests -p v3_select_tests_test.py
```
Replay uses `git rev-list -30 --parents b29a5981a`, including side branches, against each first parent. It reads 1,484 distinct blobs with no checkout. Each snapshot supplies its own imports and platform timing record. Thirteen older docs snapshots lack records, so each module costs the runner default of 5 s. Merges repeat some changes.

| Across 30 snapshots | Save | Push including save | Full CI |
|---|---:|---:|---:|
| POSIX module launches, total | 270 | 1,028 | 17,891 |
| POSIX median serial seconds | 12.8 | 170.4 | 4,133.1 |
| Windows median modules | 3 | 19 | 646 |
| Windows median serial seconds | 11.2 | 171.1 | 10,951.4 |
| Edited modules selected, POSIX | 59 | 194 | 286 |
| Edited modules selected, Windows | 36 | 163 | 286 |

Serial seconds sum historical worker costs. CI runs in parallel. The reported 25-minute wall time was never remeasured.
For a harder comparison, hide edited test paths and plan on the parent tree using only other changed paths. All 173 eligible existing test edits were reachable, but POSIX save picked 5 and push 44 (Windows 4 and 15). Co-editing is a noisy proxy for failures. One 470-file merge accounts for 152 labels, and 13 more at d38f6f2bf mostly adopt a new test server helper absent in the parent. On the remaining eight, POSIX push picked seven, missing the 152.2 s updater suite. Normal push picked 22 of 23 edited modules outside that merge.

### What actually broke
Two previously present checks broke without their tests changing. At aa83e04e2 the phone recipe dropped a placeholder required by `v3_ingest_server_test.py` (save, POSIX with bash and curl). At 8395e0773 a renamed writer fell outside the allowlist in `v3_file_writes_test.py` (push, explicitly prioritized). Below are the relevant predicates on parent, broken revision and repair. Both gave True, False, True. The snippet first evaluates these predicates, then runs the indicated local product functions on synthetic data.
The original release check is a counterexample. At 8395e0773 the downloader went from four values back to two. Even a complete run of the old test would have accepted four. The new test exercises the published workflow contract. The selector now picks it on save.
I also ran small synthetic checks of the archived functions with checkout support modules. These probes failed on the parent and passed on the repair. The strengthened privacy (8983f4106), redaction (db21b216f) and raw-session (49e663c2d) tests were selected on POSIX save. Their new assertions did not exist beforehand. The separate projection fix 4d0c508ae had no new assertion, so I claim no catch there.
```sh
python3.11 -B - <<'PY'
from bench.replay_v3_selection import git
import ast, re
for rev in ('aa83e04e2^','aa83e04e2','0b7cd6a53'):
    doc = git('show', rev+':docs/v3/INGEST-SERVER.md').decode()
    recipe = re.search(r'^yakala\(\) \{$.*?^\}$', doc, re.S|re.M)[0]
    test = git('show', rev+':tests/v3_ingest_server_test.py').decode()
    print(rev, re.search(r"for shown, value in \(\('([^']+)'", test)[1] in recipe)
for rev in ('8395e0773^','8395e0773','b29a5981a'):
    tree = ast.parse(git('show', rev+':tests/v3_file_writes_test.py'))
    allowed = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and n.targets[0].id=='NEW_FILE_ONLY')
    code = ast.parse(git('show', rev+':template/.claude/scripts/beyin_v3_update.py'))
    writer, = [n.name for n in code.body if isinstance(n,ast.FunctionDef) and n.name.startswith('_download')
               and any(isinstance(t,ast.Attribute) and t.attr=='write_bytes' for t in ast.walk(n))]
    print(rev, 'beyin_v3_update.py:'+writer in allowed)

import json, sqlite3, sys, tempfile
from pathlib import Path
root = Path('template/.claude/scripts').resolve()
sys.path.insert(0,str(root))
state = Path(tempfile.mkdtemp(dir='/tmp'))
db = state / 'synthetic.sqlite'
with sqlite3.connect(db) as c:
    c.execute('create table receipts(payload text)')
    c.execute('insert into receipts values(?)',(json.dumps(dict(harness='claude',session='demo',created_at='2026-01-01T00:00:00+00:00')),))
c.close()
for fix, suffix, check in [
    ('49e663c2d','_hook_main',lambda m: len(m['_get_session_receipts'](db,'claude','demo',1767225600.0000007))==1),
    ('4d0c508ae','_projections',lambda m:m['_coverage_threshold'](0,0,10.0000007)<=10),
    ('8983f4106','',lambda m:m['_unread_privacy_wish']({'hassas':'evet'})=='hassas'),
    ('db21b216f','_secrets',lambda m:'SyntheticMarker' not in m['redact']('parola%3D\n\nSyntheticMarker42',state)[0])]:
    for rev in (fix+'^',fix):
        name='beyin_v3'+suffix+'.py'
        env={'__file__':str(root/name),'__name__':'probe'}
        exec(compile(git('show',rev+':template/.claude/scripts/'+name),name,'exec'),env)
        print(rev,check(env))
PY
```

### Planning time
Seven paired updater plans on Python 3.11, excluding interpreter startup and Git, took a median 3.837 s cold and 0.061 s warm. Both read 853 Python files (19,293,330 bytes), with 853 vs zero AST parses. The warm path still hashes the bytes to catch same-size edits. Reproduce with a fresh cache per pair.
```sh
python3.11 -B - <<'PY'
import sqlite3, tempfile, statistics, time
from scripts import select_v3_tests as s
from unittest.mock import patch
folder = s.Path(tempfile.mkdtemp(dir='/tmp'))
connect, times = sqlite3.connect, [[], []]
for i in range(7):
    with patch.object(s.sqlite3, 'connect', lambda p, **kw: connect(folder / str(i), **kw)):
        for series in times:
            start = time.perf_counter()
            links = s.worktree(s.runner.ROOT)
            plan = s.plan(links, {'template/.claude/scripts/beyin_v3_update.py'}, s.runner.recorded_seconds()['posix'], 'save')
            series.append(time.perf_counter() - start)
print([statistics.median(t) for t in times], len(links), sum(s.Path(p).stat().st_size for p in links))
PY
```

## Implementation and review
`scripts/select_v3_tests.py` reads NUL-delimited Git changes, including untracked files and both sides of renames. Save compares to HEAD and push to the local upstream ref. Override with `--base REV` or `--files PATH ...`. Add `--run` for isolated serial workers. CI bypasses selection and uses the unchanged runner. Turkish examples are in CONTRIBUTING.md.
Review the 13/173 s budgets (7 s planning margin) and the test order. Edited tests come first, then direct imports and literal paths, smoke checks and transitive dependents. Push preserves save. Oversize edits are reported. The ignored SQLite cache contains Python paths plus content and reference hashes. Computed imports and generated paths can escape the graph. Shared helpers can flood it (613 modules reachable for one updater edit).
`bench/replay_v3_selection.py` measures historical selection. `tests/v3_select_tests_test.py` passed on Python 3.11 through 3.14. Two separate one-module fixtures verified actual worker exit codes 0 and 1.

## Where the confidence comes from
At b29a5981a, 647 modules define 9,932 test functions. Grouping by second underscore token gives modules / POSIX seconds. Capture (yakala) 75/155, privacy (secret, secrets, sensitive, privacy) 27/142, prompts (hook, bridge, context, search, jev, passage, strict) 71/416, receipt and checkpoint 25/144, install/update/uninstall 22/582, extras 28/444, other 399/2,255.
An AST scan found 98 assertIn/assertEqual sites in 50 modules pairing a literal of four or more words with stdout/stderr, nine identical test-body pairs ignoring locations, and 945 explicit subprocess run/Popen/call/check_call/check_output sites in 305 modules. Count process launches separately, since helpers and loops change the total.

## Next steps in order of value
1. **M**. Get updater feedback into both local rings. Time the offline cases of `v3_update_test.py` (whole module 152 s POSIX, 482 s Windows), then split them from install/rollback fixtures.
2. **S**. Close the demonstrated projection gap. Extend v3_receipt_coverage_test.py with edits at +0.7 µs and +1 ms and verify the first fails before 4d0c508ae.
3. **S**. Save ten launches in v3_entry_test.py:55. Keep the non-ASCII cp1252 CLI pair and check the other five damaged stamps in both modes through the installed entry's main() with captured streams.
4. **S**. Remove five duplicate executions after confirming equivalent import setup. Compare EscapeReviewTest in v3_yakala_escape_modifiers_test.py:18 and v3_yakala_review_test.py:353 including the fixture.
5. **S**. Avoid a locale-dependent failure in v3_cli_json_test.py:43. Assert exit 2, empty stdout and a missing command diagnostic without requiring argparse's exact English sentence.

## Rejected and unchecked
I rejected running every reachable test because it nearly rebuilds the full suite. Matching test filenames to script stems also misses both cross-file failures. I kept process isolation for state, encoding and lock tests, and left all existing assertions intact.
I did not run the full suite, push, run CI, test on native Windows/Linux or execute complete historical test modules. Timing records can drift and targets are estimates. Historical probes used local support modules. Git provides no complete failure ledger.
