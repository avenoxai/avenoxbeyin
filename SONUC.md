# Result: smaller product, same behaviour

Base `fda80860` (coming 3.34.0). 35 commits; each message carries its proof (callers, last release that needed it, tests).

## Numbers

| | Lines removed | Lines added |
|---|---|---|
| `template/` | 514 | 118 |
| `scripts/` | 122 | 28 |
| `extras/` | 41 | 14 |
| `bench/` | 109 | 0 |
| `tests/` | 329 | 155 |
| **Total** | **1115** | **315** |

Net 626 lines of product and tool code, about 0.5 %. There is little dead code: the size is in features, not in leftovers. Only the list below makes a real difference.

Prompt hook, 300-note test vault, 100 runs each on a shared machine: median 196 → 180 ms (match), 187 → 169 ms (no match), 150 → 131 ms (small talk). Measured before `difflib` went back to the top of its file (about 1 ms).

## What went

- **Core:** the unused `CLAUDE.md` import scanner (136 lines), sync fallbacks for older engines that could no longer load, four helpers only tests called. A large regex and `beyin_v3_recap` now load only when needed.
- **Yakala:** 56 repeated imports, four copies of the same Windows structures, a second DNS lookup, unused notification names.
- **CLI, installer, V2:** doctor notes that no release could produce, two identical reconcile loops, a function defined twice, unused constants and arguments, one unreferenced benchmark.
- **Triage, lint, recap, Jev, bridge, extras:** repeated checks, uncalled functions, ignored parameters.

## Ten features with the worst cost for their benefit (owner decides; none removed)

Lines are code / tests. Commits touched the feature since 26 Oct 2026, without merges; "fix" is the part whose title starts with fix.

| # | Feature | Code / tests | Commits (fix) | Evidence |
|---|---|---|---|---|
| 1 | Rüya (`extras/ruya`) | 13,810 / 9,542 | 92 (67) | Off, copied in by hand; the largest extra by far. `research/` alone is about 8,800 lines |
| 2 | Jev and Laya | 3,490 / 8,656 | 64 (52) | Off. Eight providers; Laya, Anthropic and compatible APIs are shadow-only (`JEV.md`) |
| 3 | V2 runtime, hooks, installers | 5,028 / 5,521 | 9 (7) | `SETUP.md` calls it legacy. V3 still needs the V2 file hashes and the migration |
| 4 | Yakala background agent | about 3,500 / 5,600 | at least 25 | Off (`YAKALA.md:607`). Largest part of a 16,000-line file |
| 5 | Yakala music recognition | about 960 / 825 | not separable | Audio matching needs an AudD key; `YAKALA.md:1015` says it was never measured live |
| 6 | Offline mutation queue | 983 / 1,491 | 26 (20) | Off, this machine only; the sync it was meant for is still an open design (`MULTI-MACHINE.md`) |
| 7 | Hermes patches | 2,254 patch lines, plus 865 / 1,618 | 27 (18) | The patches fit two exact Hermes builds; the plugin works without them |
| 8 | Chat trace and backfill | 1,247 / 1,689 | 37 (26) | Off; `CHAT-TRACE.md` calls it a prototype |
| 9 | Workspace homepages | 714 / 2,025 | 22 (18) | Opt-in, but sync, search, Jev, update and rollback all carry checks for it |
| 10 | Hivemind (`extras/hivemind`) | 2,987 / 2,892 | 26 (13) | Off; own encryption and a watcher service, for two people whose agents talk |

Suggested order: 5, 6 and the patches of 7 (few would notice), then 8 and 1. For maintainers only, no user effect: `scripts/triage_round.py` and `bench/eval_i1106_hybrid.py` (970 lines, 565 of tests).

## Left in, and why

- **Old state formats:** updates may skip versions, so any released 3.x vault can still appear.
- **Same helper in several files:** Yakala, the bridge and each extra must run alone; other copies cover interrupted updates.
- **`flush.py`, `compile.py`:** their hashes identify V2 installs.
- **`difflib` stays a top import:** loaded later, a file of that name in a vault could take its place.
- **Unused `now=`, `limit=` defaults:** test seams; removing them saves nothing.

## Checks

- Full V3 suite on the final code, Linux, Python 3.13: 531 modules, 2 failing tests. Both also fail on the untouched base: `v3_extras_kapak_codex_sandbox_test` (signal while winding down) and `v3_uninstall_user_text_test` (concurrent install).
- An independent agent tried to break each area and found no behaviour change: random vaults, old and new files mixed, updates and rollbacks from 19 releases. It corrected three commit messages and led to the `difflib` decision.

Not checked: Windows and macOS (the shared Windows structures in Yakala need a real Windows run), Python 3.14, live clients and paid services. On 3.11 and 3.12 only selected suites ran. The next release needs its usual Rüya line in `PACKAGES`.
