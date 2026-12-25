# Result: faster test suite

Branch `claude/test-suite-performance-j2vof2`, base e02fdd44 (maint/taban-20261225). Numbers, commits and
risks are in `TEST-SPEED.md`.

## What is in
- Runner: longest module first, parts of equal time from recorded seconds (separate for Windows).
- Test helpers: identical first installations are copied inside one test process; about 150 test files use them.
- Line ending gates: file contents are converted once.
- Product, four files under `template/.claude/scripts/`: `beyin_v3_companion.py` (014694c7),
  `beyin_v3_update.py` (d4986e60), `beyin_v3.py` and `beyin_v3_sync.py` (f906835b).
- CI, a separate commit (89b6e742): the suite in 2 parts on Linux and macOS, 4 on Windows, lower limits.

## Tests run
- Three full runs on 3.11 and three on 3.13, alternating, on 0d6ebb3d: all green, 528 modules, 8,717
  tests, 208 skips each. Later commits only add the two report files.
- Test ids: 8,720 before and after, identical on both versions. The base also has 208 skips.
- Planted faults: 22 of 22 caught on the base and on 0d6ebb3d, by exactly the same tests.
- Seven more faults I tried were missed by the base tests and by the new ones, so they prove nothing about
  this branch. They were one line each in update (downgrade, package schema), yakala, skills, parts,
  mutation and hatirla. They may be equivalent changes or gaps in the tests; I did not look further.

## Left out, and why
- Windows and macOS runs, and the changed workflows: not run. The YAML was parsed and the split checked to
  hold every module exactly once. The first CI run is the real test of the shards and the lower limits.
- Python compiles the main script again on every command (50-80 ms). A fix changes how scripts start.
- Compiling the secret patterns costs about 70 ms in commands that load them. Left alone: sensitive code.
- Process counts for the whole suite before the change: not counted. A nearly final version started 11,507
  processes, 895 of them installer runs.
- Windows TEMP on the faster `D:` disk may help, but would lose the coverage of short folder names.

## Left for the maintainer
Nothing. No edit was refused or left waiting for approval, so there is no diff to apply by hand and no
pushed commit depends on a missing change. The product edits above went through without a prompt. If
files under `template/.claude/` need your approval, review 014694c7, d4986e60 and f906835b.
