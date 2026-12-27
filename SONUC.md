# Companion family: smaller, same behaviour

Base `1c3a951f` (head of `maint/train-20261225-3390` at the start). Result: **11,250 -> 9,624 lines (-1,626, -14.5 %)**.
The aim of 15 % is missed by about 60 lines. Two second passes found only live logic, compatibility and guards.

| Module | Before | After | | Module | Before | After |
|---|---|---|---|---|---|---|
| companion | 3611 | 3142 | | journey | 885 | 646 |
| compact | 1882 | 1721 | | hygiene | 1025 | 875 |
| recap | 917 | 722 | | learning | 898 | 828 |
| triage | 1258 | 956 | | homepages | 774 | 734 |

## Patches
`patches/01` to `patches/13`, `git apply` in this order on the branch head. Each has What / Why safe / Untested on top.
01 code-block reader, 02 companion doubles, 03 compact, 04 companion comments, 05 companion opening, 06 recap, 07 triage,
08 journey, 09 hygiene, 10 learning, 11 homepages, 12 companion second pass, 13 second pass on four modules.
**Newer base:** at `a88805934` a merge leaves 8 conflict spots: companion 2, triage 2, journey 2, recap 1, hygiene 1.
Keep #3037 (private folders in `inbox_report`), #3080 (triage) and #2982 (journey dates) when you resolve them.

## Proof
- Functions, old against new, 2,000 or more random inputs each: equal except for the differences below. A few private helpers
  changed their parameters and were compared through their callers. The tool found 20 of 30 random planted errors.
- Six synthetic vaults, 1,195 commands and 670 hook events: equal bytes (times and random ids normalised).
- Update, use, rollback, use; updates stopped at 3 points; 33 mixes of base and new files: fine, user files untouched.
- Independent attack (privacy, lost text, vaults of 6 old releases, half-finished updates of 5): no finding.
- Full suite on 3.13, 675 modules, second run: 4 failed. `v3_extras_kapak_codex_sandbox_test`, `v3_hook_previous_release_test`
  and `v3_web_search_race_test` fail on the base too. `v3_uninstall_user_text_test` was cut off (memory full) and passes alone.
  The first run had 7 extra failures while memory was full; all 7 pass when repeated.
- 3.11: 181 modules that touch these files pass (one only when repeated alone).

## Known differences
- triage: a vault root that cannot be listed gives lower counts (still `partial`); one that cannot be searched gives
  `partial` instead of `PermissionError`; a subfolder that cannot be checked makes the digest `partial`.
- learning: no hint beside a `beyin_v3_projections.py` older than 3.26.0; the receipt stays.
- triage: the fallback for projections of 3.25.1 and older is gone; those mixes already failed on the base.
- companion: project rules need `candidate_project_folders` (since 3.13.0) beside it.
- Helpers and formatters no longer accept half-empty reports that no product code builds. `receipt_learning` lost `inline`.

## Left out
- One shared reader for all modules: the two code-fence grammars really differ, and a new shared name breaks a
  half-finished update, where files of two releases lie side by side.
- `publish_new` in homepages: it exists only since 3.30.0, so sync could stop with an error in such an update.

## For the owner (not applied; each patch goes on top of 01 to 13)
- `patches/sahip/archive-links`: -102 lines and a test file of 343. Relative links in archived text stay as written.
- `patches/sahip/longest-topic`: -57 lines and a test file of 126. No "longest topic" hint for a long Threads.md.
- `patches/sahip/receipt-label`: -240 lines. A label inside a comment, `<details>` or inline code would count as a lesson.
- Without a patch, lines estimated: doctor's project-rule query diagnosis 90, delta backups 80, separate Codex identity block 65,
  `journey --write` 65 and `--details` 60, inner compaction lock (before 3.13) 50, `folder_questions` 45, `lift_identity` 45.

## Not checked
- Real Windows and macOS, a really full disk, files swapped while they are read, 3.12 and 3.14.
- Not every patch state had the full suite: 01 to 05 together, 06 to 08 and 12 had the modules that name them; 09 to 11 were tested
  as files; the full suite ran once all 13 were in. The patches were not tested on the newer base.
- During the attack 20 synthetic vaults asked GitHub for the newest release (update check left on); no note content was sent.
