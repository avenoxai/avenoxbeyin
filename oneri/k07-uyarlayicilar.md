b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** Ship the shared registration engine with Kiro and Antigravity as the proof. All nine generated client files remained byte-identical, and the hook-path diagnostic used 45% less CPU time. The implementation removes 40 production lines overall while giving installation, diagnosis and repair a common description of each hook client.

## Measurements

Linux x86-64, Python 3.12.14, synthetic vault, median of nine batches of 50 calls.

| Measurement | Before | After |
|---|---:|---:|
| Warm `hook_paths` CPU time | 6.874 ms | 3.769 ms |
| Command parses per inspection | 32 | 11 |
| Command fields inspected | 26 | 26 |
| Plugin entries inspected | 4 | 4 |
| Missing-runner diagnostics | 16 | 16 |
| Generated client files | 908 lines | 908 lines, identical |
| CLI reconciliation `rewrite` | 109 lines | 49 lines |
| `scripts/beyin_v3.py` | 5,324 | 5,206 |
| `scripts/install_v3.py` | 3,225 | 3,135 |
| Shared adapter engine | 0 | 168 |
| All production Python lines | 104,111 | 104,071 |

Client accounting separates installer code from generated output. Shared rows count once.

| Client | Installer lines before → after | Generated lines before → after | Dedicated runtime/planner lines |
|---|---:|---:|---:|
| Claude Code | 52 → 46 shared with Codex | 71 → 71 | shared |
| Codex | included above | 77 → 77 | shared |
| Antigravity | 23 → 15 | 37 → 37 | shared |
| Kiro | 12 → 3 | 42 → 42 | 85 → 85 |
| Hermes | 8 → shared loop | 21 → 21 | 671 → 671 |
| OpenCode | 7 → shared loop | 252 → 252 | 270 → 270 |
| OMP | 7 → shared loop | 192 → 192 | 224 → 224 |
| Pi | 7 → shared loop | 216 → 216 | 233 → 233 |
| Plugin loop, combined | 29 → 3 | included above | — |
| OpenBot | 0 → 0 | 0 → 0 automatic | 421 → 421 |
| DSH | 0 → 0 | 0 → 0 automatic | manual |

Shared hook runtime remains 3,337 lines. The patch adds 122 test lines and 33 net documentation lines, for +115 lines across the repository.

## Repeat

Run from the patched checkout. The benchmark also asserts byte equality and identical command manifests.

```bash
git worktree add --detach ../adapter-old b29a5981
python tests/v3_adapters_test.py
python - ../adapter-old <<'PY'
from pathlib import Path
from runpy import run_path
from unittest.mock import Mock,patch
import sys,statistics,tempfile,time,timeit
sys.path.insert(0,'tests')
from v3_package_helpers import clean_environ,isolated_env
with tempfile.TemporaryDirectory() as t, clean_environ(**isolated_env(Path(t)/'home')):
    v,s=Path(t).resolve()/'Örnek Kasa',Path(t).resolve()/'s'
    v.mkdir()
    roots=[Path(sys.argv[1]).resolve(),Path.cwd()]
    installs=[run_path(str(r/'scripts/install_v3.py'))['install'] for r in roots]
    plans=[i(v,s,plan_only=True) for i in installs]
    def files(p):
        return {n:b for n,b in p['planned'].items() if '/hermes-plugin/' in n or
                n.endswith(('/hooks.json','/settings.local.json','/beyin-v3.json','/beyin-v3.js','/beyin-v3.ts'))}
    assert len(files(plans[0]))==9 and files(plans[0])==files(plans[1])
    assert plans[0]['manifest']['commands']==plans[1]['manifest']['commands']
    print({n:len(b.splitlines()) for n,b in files(plans[0]).items()})
    installs[1](v,s)
    for r in roots:
        f=run_path(str(r/'scripts/beyin_v3.py'))['hook_paths']
        with patch.dict(f.__globals__, _hook_arguments=Mock(wraps=f.__globals__['_hook_arguments'])):
            print(f(v,s),f.__globals__['_hook_arguments'].call_count)
        print(20*statistics.median(timeit.repeat(lambda:f(v,s),timer=time.process_time,number=50,repeat=9)))
PY
wc -l scripts/*.py template/.claude/scripts/*.py | tail -1
(cd ../adapter-old && wc -l scripts/*.py template/.claude/scripts/*.py | tail -1)
python scripts/run_v3_tests.py --jobs 5
```

## Implementation and evidence

- `docs/v3/ADAPTERS.md` contains the Turkish comparison table covering events, fields, output, locations and Windows quoting.
- Four JSON clients share declarations, serialization, command quoting and handler traversal. Kiro and Antigravity use the engine through install, doctor and repair. Four plugin clients share release-local planner loading. Manual clients remain explicit.
- A synthetic `Probe` event reaches all three operations through data alone. The parser-count regression test fails before optimization. Eight baseline hashes cover POSIX and simulated Windows registrations.
- Actual install and reinstall matched 49,287 bytes each. Moved-vault repair matched 48,367 bytes. Uninstall retained the same three user files, including a subsequent user edit.
- Nine installed Kiro/Antigravity command executions matched stdout byte for byte. Public markers appeared and private markers stayed absent. Synthetic ZIP upgrade, rollback and reinstall preserved registrations.
- New tests passed on Python 3.11.18, 3.12.14, 3.13.5 and 3.14.10. All three previous-release comparisons passed against the resolved v3.26.0 commit.
- Full run covered 648 modules and 10,042 tests with 184 skips. Four modules initially failed. Recovery and installation integrity passed after fixture correction and a stable-tree rerun. The process-tree module passed under a child-process collector. The remaining source-snapshot assertion also fails on pristine Python 3.12.14 and passes on the other three versions.
- `git diff --check` and clean-worktree `git apply --check` passed for the 1,044-line patch.

## Risk, next steps and exclusions

The main risk is changing command ownership, quoting or timeout placement during future migrations. The engine preserves these distinctions. Its diagnostic cache expires after each file inspection.

1. **M — Share the identical JS runtime-state reader.** Expected saving about 42 lines. Freeze the three generated plugin bodies before extracting their common fragment.
2. **S — Exercise native Windows installation and relocation.** Expected gain is confidence in PowerShell quoting and Codex approval preservation. Start with a Turkish vault path containing an apostrophe and spaces.
3. **M — Profile cold prompt startup.** Expected gain is identifying larger user-visible latency savings. Start with separate interpreter, import, index and retrieval timings on a synthetic vault.

Rejected flattening plugin event bodies because their session boundaries and privacy rules differ. Retained legacy renderers and the global bridge outside this migration. No live clients, native Windows, macOS or Bun execution were available. The measured speedup applies to diagnostics only. Answer quality and prompt latency were not measured.

# PATCH

