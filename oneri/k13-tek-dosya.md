b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** Keep the current distribution as the default and pursue a locally compiled, home-folder zipapp as an optional installation mode. It removes 85 runtime files from the vault and allows a 1.21 ms activation of an already built release, with broadly similar median hook latency. Reject a source-only zipapp because it makes normal prompts 4.25 times slower.

## Measurements

Linux x86-64, CPython 3.12.14, synthetic vault with 300 generated notes, additional retrieval and privacy fixtures, real installed Claude hook commands and workers.

```sh
python3 -B bench/distribution.py 30
python3 -B bench/distribution.py --updates
python3 -B -m unittest tests.v3_distribution_test
```

Each cell shows median / p95 wall time in milliseconds, 30 runs per cell, randomized order.

| Hook and cache | Current tree | Source .pyz | Local bytecode .pyz |
|---|---:|---:|---:|
| PostToolUse warm | 73 / 159 | 415 / 537 | 79 / 112 |
| PostToolUse cold | 92 / 132 | 421 / 588 | 91 / 144 |
| UserPromptSubmit warm | 210 / 240 | 894 / 1066 | 214 / 309 |
| UserPromptSubmit cold | 229 / 310 | 876 / 997 | 218 / 266 |

Cold means runtime file pages evicted with `posix_fadvise` and verified absent with `mincore`. Interpreter, notes and SQLite remain warm. The installed bytecode cache exists in both profiles.

All 360 timed responses matched across layouts after normalizing vault paths and receipt clocks. Every prompt retrieved the expected Turkish answer. No response contained the private marker.

| Distribution | Measured size |
|---|---:|
| Current release ZIP fixture | 1,576,648 bytes |
| Installed runtime, 85 Python files | 4,569,649 bytes |
| Existing cache after prompt, 33 files | 2,431,132 bytes |
| Source archive | 4,579,871 bytes |
| Local archive with source and bytecode | 10,226,970 bytes |

The existing cache already delivers most of the possible startup gain. With its compiled files removed before every trial, cold tree medians were 277 ms for PostToolUse and 565 ms for UserPromptSubmit, ten runs each.

One separate Linux `strace` sample of a warm prompt including workers counted 90 runtime opens across 62 distinct paths for the tree and 91 opens across three paths for either archive. A single archive still gets reopened repeatedly.

Repeat those two supplementary measurements with the following optional Linux instrumentation.

```sh
PYTHONPATH=bench python3 -B - <<'PY'
from distribution import *
with tempfile.TemporaryDirectory() as tmp:
    for v in ['tree','source','local']:
        b = setup(Path(tmp), v)
        event = 'UserPromptSubmit'
        sample(b, event, 'warm')
        paths = set(map(str, b.runtime()))
        log = Path(tmp)/'opens'
        command = b.command
        b.command = lambda e: f'exec strace -f -qq -e openat -o {log} sh -c ' + shlex.quote(command(e))
        sample(b, event, 'trace')
        hits = [line.split('"')[1] for line in log.read_text().splitlines() if '"' in line and line.split('"')[1] in paths]
        print(v, len(hits), len(set(hits)))
        b.command = command
        if v == 'tree':
            for event in ['PostToolUse','UserPromptSubmit']:
                values = []
                for i in range(10):
                    for p in b.runtime():
                        if p.suffix == '.bin': p.unlink()
                    evict(b.runtime())
                    values.append(sample(b, event, f'fresh{i}')[0])
                print(event, statistics.median(values))
PY
```

## Update and rollback

Five offline cycles with a synthetic release changing one module.

| Operation | Median |
|---|---:|
| Current complete update | 2,708.56 ms |
| Current complete rollback | 815.78 ms |
| Compile and build replacement archive | 904.03 ms |
| Activate prepared archive | 1.21 ms |
| Select previous archive | 0.70 ms |

The actual update planned 120 paths and changed two, including the version marker. The installer already avoids rewriting every unchanged file.

Archive activation alone excludes release validation, synthetic probes, configuration merges, migration and journal maintenance. The numbers establish a cheap atomic runtime switch, not a complete 1 ms update.

## Implementation and risks

The patch adds an isolated benchmark and tests. Production behavior stays unchanged.

- One immutable `.pyz` per release, a stable launcher and a small atomically replaced `current` file in the synthetic home. Workers retain their release path. Tests cover failed replacement, delayed workers and rollback.
- Three archive-specific adaptations handle source hashing, signature invalidation and passage index creation. They operate exclusively on benchmark copies.
- A clean install contained 129 vault files. Moving the 85 runtime files leaves 44, mostly configuration, skills, launchers and companion material. The ordinary visible vault changes less because `.claude` is already hidden on many systems.
- Home placement avoids synchronizing executable code and interpreter-specific caches between devices. A copied vault requires a local runtime installation.
- Windows antivirus could benefit from fewer distinct files or spend more time inspecting a 10 MB archive. Linux open counts support neither prediction conclusively. Never require antivirus exclusions.
- Debugging remains possible with retained source and named modules, but direct file editing, some traceback tooling and filesystem-based self-inspection become harder.
- Local unchecked bytecode is experimental. Production needs trusted source validation, protected home storage, interpreter-specific builds and recovery from corrupt archives.

## Next steps, in value order

1. **M — Measure Windows Defender and synced folders.** Potentially avoid dozens of distinct runtime file inspections per prompt. Start with the same three layouts on NTFS and OneDrive using Defender performance recording.
2. **S — Reuse update preflight compilation.** Potentially avoid most of the measured 904 ms duplicate build cost. Start with the checked `.pyc` files already produced by `_preflight`.
3. **L — Optional home runtime.** Remove 85 managed vault files and make runtime rollback nearly instantaneous. Start with CLI, worker and release-probe parity, then retain existing transaction handling for user-facing files.
4. **M — Investigate archive reopening.** Potentially reduce 91 opens toward one per process. First profile a read-only in-memory archive importer against the same answer checks.

Rejected direct replacement of a live archive because delayed imports can mix releases. Rejected flattening into one generated Python module because it disrupts lazy imports, module identity and debugging. Rejected shipping universal bytecode because interpreter versions differ.

**Verification.** Both tests passed under Linux CPython 3.12.14 and 3.13.5, including from a clean detached worktree after `git apply --check`. `git diff --check` passed. Unchecked areas include Windows, macOS, Python 3.11/3.14, antivirus, power-loss durability, full CLI and adapter compatibility, and the complete product suite.

# PATCH

