# Result: pull requests for 3.35.0

**In:** all nine, #1975 #1997 #1999 #2001 #2008 #2014 #2016 #2022 #2026. Each is one `--no-ff` merge with the contributor's commit unchanged.

**Corrections:** eleven commits for eight pull requests, each with a test that fails without it, plus one test of ours that sent fields #2001 now refuses. #1997 needed none.

**Left out:** no pull request. The small gaps we left are listed in `REVIEW.md`.

**Replies:** 18 files in `replies/`, one per pull request and one per issue.

## Tests

- Full offline suite, `scripts/run_v3_tests.py`, Python 3.13: 529 modules, 8820 tests, 208 skipped, 4 tests failed.
  - `v3_write_log_installed_test`: caused by #2001. Our test sent unknown fields; corrected, passes on 3.11 and 3.13.
  - `v3_extras_kapak_codex_sandbox_test`: fails on the base too.
  - `v3_uninstall_user_text_test`: fails on the base too (`types.SimpleNamespace` has no `DatabaseError`).
  - `v3_secret_filter_test`: a timing test, failed under the load of the suite. Alone it passes on the base and on this branch.
- Every changed module and its neighbours pass on 3.11 and 3.13.

**The two failures on the base are open for 3.34.0.** We did not look for their cause.

## Please act

Issues #2021 and #2025 each have a spam comment with a malicious PowerShell command (by Cavernnopivot59 and CapitalStone). We ran nothing from them. Please delete them; both replies warn readers.
