# Speed: c20, c21, g45, g46 (base cdbe06c6, for 3.39.0)

## What is in
1. `834da5c6` c20, smaller. Due tasks, reviews, companion files and homepages are found through two small SQLite indexes and
   the proof that sync already kept. Left out: the new signature table (4 ms at 3,000 notes, noise at 20,000), the checkpoint
   refactor, the bench file.
2. `309cef46` own finding, the largest cost. A session opening read every note from disk. Now it uses the signatures as the
   prompt search does and reads only the notes it shows. If one of those changed, it reads everything as before.
3. `7ad17491` c21, code nearly as proposed. One walk for one edited note. A disk without a change time (exFAT, FAT) is always read:
   before, an edit that kept size and time was missed there, also one that made a note private. The doc text is one sentence.
4. `2a605edb` repair after the attack: one odd old row in the index had cost the whole opening.

c20's report timed the opening on the Antigravity path only. On Claude Code and Codex the whole vault was still read.
Merge: one conflict, an import line in beyin_v3_sync.py; both sides kept (PRIVACY_TAG_KEYS from the base, _has_change_time from c21).

## Numbers
Own vaults (tasks, reviews, private notes, 12 receipts), installed product, new process, median of 9, ms, Linux, Python 3.13.
Measured before `2a605edb`, which adds only a try block.

| Command or hook | base | c20 | c20 + opening | c21 alone | all |
|---|---:|---:|---:|---:|---:|
| Session start, 300 | 291 | 250 | 219 | 277 | 225 |
| Session start, 3,000 | 1029 | 864 | 579 | 1212 | 576 |
| Session start, 20,000 | 4198 | 3462 | 1642 | 4214 | 1633 |
| sync after one edit, 300 | 181 | 179 | 172 | 174 | 168 |
| sync after one edit, 3,000 | 396 | 345 | 345 | 303 | 274 |
| sync after one edit, 20,000 | 1242 | 1137 | 1132 | 797 | 695 |
| sync, no edit, 20,000 | 803 | 692 | 692 | 795 | 682 |
| Prompt, 3,000 | 610 | 517 | 553 | 539 | 590 |
| Prompt, 20,000 | 1904 | 1664 | 1654 | 1862 | 1768 |
| doctor, 3,000 | 1301 | 1147 | 920 | 1295 | 916 |

- The prompt gets hardly faster; its differences are mostly noise (300: 232 to 239). PostToolUse and Stop are unchanged (60 to 95).
- doctor at 20,000: 5538 to 3271. Memory of sync after one edit at 20,000: 244 to 150 MB.
- With one `supersedes` link at 3,000: opening 800 to 478, sync after one edit 302 to 265. Every record is still decoded there.
- The price: on a disk without a change time every sync reads all notes, 82 to 929 ms at 3,000 (in process, simulated).

## Left for the maintainer
- `patches/g45-one-scope-reader.patch`: search and the project commands share one reader for `.beyin-projects.json`, 116 lines less.
  No speed gain. Its edit opened a permission window, so it is only a patch. Its project and workspace tests pass.
- The base already fails two tests here: `v3_outside_secret_refusal_test` (the new command `hafta` is not declared there; this will
  stop a release) and `v3_extras_kapak_codex_sandbox_test` (stop signal). Not touched.

## Left out and why
- g46: no. The scan is limited to 32 MB and took 97 of 1262 ms in a doctor run with 60 sessions of 5 MB. Without it, people with slow
  prompts would no longer be told unless they knew the new option. My transcripts gave no samples, so the 97 ms is a low estimate.
- g45, the rest: the changed emergency writers (not simpler), the code map tool in bench, one unused function in flush.py.
- Next cost, not done: the prompt waits for its sync process (about 180 ms at 3,000), then decodes every record (about 90 ms in the
  profile). Both are spread over many small parts, no simple repair.

## Checked
- Full suite on 3.13 at `92f34043`: 652 modules, only the two failures of the base. After `2a605edb`: the 47 opening, hook and privacy modules, all pass.
- New and changed tests on 3.11 and 3.12 with the temporary folder behind a link; the last repair on 3.11 and 3.13.
- Random edits (kept times, old dates, swaps, links, nested git, exclusions, private flips): the warm index equals `sync --full`.
- One independent subagent, about 2,000 more steps against the base, plus update, rollback and update again with VACUUM: no leak,
  no missed note, no lost text; one regression, repaired in `2a605edb`.

## Not checked
Real Windows, macOS, NTFS, APFS, exFAT and OneDrive; Python 3.14; the first index build in a large vault; a cold disk cache.
