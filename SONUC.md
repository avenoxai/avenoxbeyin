# Review of #2069 to #2087 for 3.36.0

Base: `553851e7` (head of `maint/train-20261225-3350`, taken once at the start). All ten are merged with `--no-ff`, without conflicts; the contributor's commits are unchanged.

| PR | Decision | Checked |
|---|---|---|
| #2069 archive month | take with a correction (`patches/2069.patch`) | month end, new year, Istanbul, New York, crash and retry |
| #2071 inbox file name | take | repeated hour at a clock change gives `-1`, no overwrite; no reader parses the name |
| #2073 oldest candidate | take | new year in two zones, extreme dates; no added start-up cost |
| #2075 audit total | take | 435 findings, `--limit 0/435/50000`, one-note mode, private notes not counted |
| #2077 preview marker | take | 2000 / 2001 characters, a secret across the cut |
| #2079 `[-]` in triage | take, one word added in QUICKSTART | `*`, `+`, `1)`, nested items, a link named `-` |
| #2081 `%%` in triage | take with a correction (`patches/2081.patch`) | see below |
| #2083 `%%` in lint | take with a correction (`patches/2083.patch`) | see below |
| #2085 quoted hook paths | take | README commands run in sh and bash: spaces, Turkish letters, apostrophe, parentheses |
| #2087 letter case of the path | take | real PowerShell 7.4.6 with a fake scheduler, also under tr-TR |

## Only a patch: do not release without these three
Apply in this order: `git apply patches/2069.patch patches/2083.patch patches/2081.patch`. 2081 needs the helper from 2083.
- 2069: in Turkey, 00:00 to 03:00 on the 1st, a retried checkpoint missed the new archive, put an old card back on top and archived it twice. Seen in a run (1 copy on the base, 2 after the merge, 1 with the patch).
- 2083, 2081: two unrelated `%%` ("Kur 50%%" ... "Faiz 20%%") hid all links or open topics between them; `- %% x %%` counted as a topic without a name.
- Our first version of this rule was itself wrong (it could hide open topics). The second agent found that; the rule is now simpler. When the pairs are unclear, nothing over several lines is hidden.
- `replies/2069.md`, `2081.md`, `2083.md` and `issue-2068.md`, `issue-2080.md`, `issue-2082.md` describe the state with the patches applied.

## Numbers
- Nine of the ten new tests fail on the base and pass after the merge. #2087's tests are skipped off Windows; an adapted copy failed on the base and passed after the merge.
- 74 related test modules on Python 3.11 and 3.13 (148 runs) passed on the merged tree, without the patches.
- With the patches, on a copy without a `.claude` folder: the new tests pass and fail without the correction. The tests that install a vault cannot run there. **After applying, run** v3_triage, v3_triage_companion_fences, v3_knowledge_lint, v3_journey, v3_recap, v3_checkpoint, v3_compact_archive_reuse and v3_compact_retention.
- Texts without `%%`: 2,500 random ones on each Python gave the same topics and links as the base.

## The same UTC mistake elsewhere (not changed; example: 1 January 01:00 in Turkey)
- `extras/ruya/ozet.py:620, 624, 631`: message times are UTC without saying so, `[2026-12-31T22:00]`. The worst one, because dated notes are written from it.
- `template/.claude/scripts/beyin_v3_mutation.py:541`: `not.sync-conflict-20261231-220000-....md` beside the user's note.
- `scripts/beyin_entry.py:78`: `Son kontrol: 2026-12-31T22:00:00+00:00`.
- `beyin_v3_web_inventory.py:206` (last scheduled check), `beyin_v3_projections.py:1405` (names in `daily/v3/.archive`), `extras/ruya/ozet.py:346` (`--listele`): small.
- Deliberate or harmless: recap's default window (`beyin_v3_projections.py:902`), the 7 day window in `beyin_v3_learning.py:222` (both documented), `beyin_v3_update.py:1223`, triage `generated_at`, hivemind.

## Left out, and why
- The places above: the task was to name them. Each is a small change of its own.
- `companion-compact` still carries `**Açık:** [-] ...` as open work (older; the contributor says so too).
- `docs/v3/PREFERENCES.md:363`: the path in the systemd `ExecStart` has no quotes and breaks with a space. Older; not tried with a real systemd.
- `extras/ruya` changed with #2087: list the 3.35.0 package in `upgrade.py` once it is out, as was done for 3.34.0.

## Not checked
- Windows and macOS, Windows PowerShell 5.1, cmd.exe, the real Task Scheduler, a real Claude Code session, the page in a browser.
- How Obsidian itself draws stray `%%`. The full suite was not run.
- Known limits: `%%` in the frontmatter of Threads.md can make the two topic counters differ; one line with about 90,000 comments took 40 s in lint.
- Two subagents broke the `.claude` rule in the scratch folder only: one left `.pyc` files there, one copied the tree. The repository was not touched and no approval window came up.
