# Result

Every hook event and command is faster and gives the same answers. Full numbers: [SPEED.md](SPEED.md).

**In:** 10 speed changes with one commit each, the benchmark `bench/hook_speed.py`, and `tests/v3_speed_equal_answer_test.py`.

**Numbers (warm, 3,000 notes, median of 30):** prompt 708→448 ms, session start 500→320, after an edit 115→63, stop 86→55, status 141→81, search 1003→694, sync 440→186, doctor 938→590, open 77→67.

**Checked:** 4,867 outputs byte for byte against the base (3,150 prompts, 630 edits): 0 differences. 528 of 529 test files pass; `v3_extras_kapak_codex_sandbox_test.py` also fails on the base.

**Left out, and why:**
- Passage search and `passages.json`: being replaced on `claude/note-search-index-54fylw`. Search is the largest remaining cost.
- A pattern change in `beyin_v3_passage.py` was committed and then reverted (`5f6f538d`) for the same reason.
- Changes that gained under 3 percent (listed in SPEED.md).
- Windows, macOS, Python 3.14, real vaults and a real slow disk were not tested.

**When merging:** branches that edit `beyin_v3_hook.py` will conflict, because its body moved to `beyin_v3_hook_main.py`.

There were no pull requests or issues to answer, so there is no `replies/` folder.
