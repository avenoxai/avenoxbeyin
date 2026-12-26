# SONUC: a smaller rest (for 3.40.0)

Base: `f993dc9ca` (maint/train-20261225-3390). Behaviour is meant to be unchanged; all numbers are lines.

| Part | Before | After | |
|---|---|---|---|
| Engine modules of this task, without compile.py and flush.py | 14,452 | 13,466 | -6.8 % |
| evaluate_v3*, perf_v3, triage_round, bench/*.py | 5,608 | 3,533 | -37 % |
| All Python in the repository, tests included | 367,633 | 363,753 | -3,880 |

**The aim of 12 to 20 % is missed in the engine.** Per file: projects 685→573, lint 1226→1080, secrets 2314→2046, audit 867→781,
workspaces 999→939, jev 1319→1242, jev_client 1636→1541, web 1200→1138, hatirla 1150→1115, chat_backfill 824→801,
usage 472→460, chat_trace 482→473, web_ui 911→910; web_inventory, jev_contracts and secret_health unchanged.
Much of it is comments that retold old issues. More would have meant removing behaviour (list below).

## What is in
- **Commits:** perf_v3.py, triage_round.py, bench/eval_i1106_hybrid.py, learning_sources.py and turn_context.py are gone with their tests: no workflow and no
  current document used them (perf_v3 is named only in the 3.8.1 release note). evaluate_v3_usage/_search share their doubled code.
- **Patches, apply in this order** (each also applies alone): 01 chat-usage-audit, 02 web-hatirla, 03 jev, 04 secrets, 05 lint-workspaces-projects.
- **Compatibility branch removed (one):** projects no longer has the fallback for a 3.25.0 beyin_v3.py without `load_json`; it handles deep nesting itself.
  Beside that old file only the error name differs.
- **No privacy guard removed.** All 88 secret patterns are equal in text and flags.

## compile.py and flush.py: who runs them
Not in the V3 package; the V3 installer only knows their hashes and retires them. They still run in V2 vaults set up from a checkout
(SETUP.md, upgrade.sh, install.ps1, V2 hooks) and with `--keep-customized-legacy`. Every edit needs a new pinned hash, so both are untouched.

## Proof
- Full suite, Python 3.13, all patches: 671 modules, 1 failed (v3_extras_kapak_codex_sandbox_test, known). The base run had 3 more failures, all timing tests, on a loaded machine.
- Three synthetic vaults, 188 outputs each plus files: equal to the base. Differential tests per module: equal, and broken copies were caught.
- Attack by an independent subagent: 3 regressions, all fixed and re-run. Hatırla lost its own safe program search beside a yakala of 3.25.0 or older;
  `project-scope` failed after a half rollback to 3.12.0; a workspace registry that became a link during a save was replaced.
  The attack was not repeated on the fixed tree; suite, vaults, reproductions and the lint/web differentials were.

## For the owner (nothing here is done; sizes are estimates, there are no usage numbers)
| Remove | Lines | Who notices |
|---|---|---|
| The whole V2 install and upgrade path with flush.py, compile.py, V2 hooks and tests | ~12,500 | V2 vaults that update from a checkout; pin the last hashes first |
| Laya provider | ~450 | who runs that local model |
| Hermes reader in evaluate_v3_usage.py | ~330 | maintainers measuring Hermes; documented |
| Jev providers openai, anthropic, openai-compatible | ~250 | who set one of them |
| bench/hook_speed.py, passage_index_equality.py | ~816 | maintainers |
| hook_times in chat backfill | ~140 | readers of that report |
| Template-card rule in audit | ~130 | vaults with template cards |
| Resume and rollback report of `workspace provision` | ~120 | who was interrupted in the middle |
| jev-audit; hatirla-yaninda; Search tab of the web view | ~90; ~90; ~60 | their users |

No patches in patches/sahip/: none was cheap to make safely.
- **Old bug, not touched:** `moc` for a folder that a skipped scope entry blocks writes the MOC, then exits 1 ("Object of type object is not JSON serializable").

## Not checked, left out
- Windows, macOS, Python 3.14, live providers, a real Hatırla window. On 3.11 and 3.12 only 10 test modules.
- "Green alone" was run with the test modules that touch each patch; the full suite ran only with all five.
- A stopped update was tried at chosen files, not at every one. New web.py beside a yakala older than about 3.28.0, started directly without --state, gives an ImportError.
- Texts made only of escapes or token lines are scanned 4 to 6 % slower.
- `remove` and `prune` of project-scope read the file once instead of twice; the check before the write stays.
- One read-only shell command of the first attacker asked for approval; dropped, and a new attacker was started.
