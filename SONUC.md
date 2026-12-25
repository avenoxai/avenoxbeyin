# Result: review for 3.35.0

Branch `claude/release-3-35-0-review-3wl1sj`, from `origin/maint/taban-20261225b` (a0f2ee1c). Decisions and proof per pull request are in `REVIEW.md`, answers in `replies/`.

## What is in

- All seven pull requests, merged with `--no-ff` and unchanged: #1960 #1964 #1966 #1968 #1977 #1979 #2024.
- Taken as they are: #1964, #1968. Taken with a correction: the other five.
- Seven corrections of ours, each a separate commit with a test that fails without it: 5328d64b (#1960), c6719494 (#1966), d3bd9021 and 49121ad2 (#1977), 42b90f39 and 9c7927ca (#1979), d497faa0 (#2024).
- 14 replies: seven pull requests, seven issues.

## What is left out

- No pull request was closed and none needs the owner's taste.
- Known remaining gaps are listed in `REVIEW.md`. The one to read first: some phone number spellings, and an IBAN pasted with non-breaking spaces, can still be sent, as on the base.
- `template/.claude/hooks/*` and `.beyin-preferences.json` are untouched. There is no new dependency.

## Tests

- Full offline suite on Python 3.13, on the final code (9c7927ca): 529 modules, 526 passed, 3 failed.
  - `v3_ruya_package_test`: caused by a `__pycache__` folder that our own direct run of `test_corpus` had left in `extras/ruya/research`. With the folder removed it passes on 3.11 and 3.13 (21 tests, 1 skipped). The whole suite was not run again.
  - `v3_extras_kapak_codex_sandbox_test`: 1 test (`test_a_signal_while_the_run_winds_down_after_an_error_still_stops_the_agents`) fails in the same way on the base.
  - `v3_uninstall_user_text_test`: 1 test (`test_uninstall_plans_under_the_lock_a_concurrent_install_needs`, `SimpleNamespace` has no `DatabaseError`) fails in the same way on the base.
- `test_corpus` on the final code: 41 tests pass on 3.11 and 3.13. The other affected modules (web-kopru, weekly, schedule, Jev guards) also passed on both.
- Speed with 3000 linked notes: 14.15 s on the base, 14.39 s with our corrections (before the last two commits).

## Good to know

- The replies were pushed early so that nothing could be lost, so `replies/` is in two commits before this last one.
- One subagent was stopped at a permission prompt; its last speed script was skipped. A second one finished that review.
