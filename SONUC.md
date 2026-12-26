# New search core: result

**The goal was not reached, so the core stays out.** On the sealed questions it misses one of the conditions: answers sent, by 2 of 160.
It is ready as `patches/search-core.patch`, off unless `BEYIN_SEARCH=new` is set. Nothing old was deleted, no default changed.

## Sealed questions (new, by two blind authors; looked at once, through the installed hook)
160 prompts need a note, 160 need none; 757 notes.

| | Today | New | Goal |
|---|---|---|---|
| right note in the first three | 70.6 % | 71.9 % | reached |
| answer in the text sent | 69.4 % | 68.1 % | **missed (2 questions)** |
| useless notes in all | 577 | 281 | reached (48.7 %) |
| right note first / silent though a note was needed | 50.6 / 12.5 % | 60.6 / 24.4 % | |
| a useless note where none was needed | 50.0 % | 19.4 % | |
| characters sent, private notes | 2057, 0 | 1105, 0 | |

Time of a prompt in a new process: 300 notes 249-258 -> 238-255 ms (equal), 20,000 notes 1185 -> 266 ms; command 7.4 -> 0.35 s.

## Where which side won (open set, 149 + 108 prompts)
First three 60.4 -> 66.4 %, answer 59.7 -> 63.8 %, useless notes 823 -> 408.
- New wins 18 questions, mostly rambling prompts, facts that changed, words written by ear. Today wins 9: follow-ups, text without Turkish letters.
- None needed: code tasks 21 -> 3 of 21, chatter 10 -> 3 of 15; questions about a fact that no note holds only 27 -> 18 of 30.
- Older sets of the repository (311): first three 90.7 -> 90.4 %, answer 92.3 -> 91.0 %: slightly worse. `evaluate_v3_passages`, short budget: 0.714, its test wants 0.78.

## What is in the patch
- One index of passages in `search.sqlite3`; triggers mark changed notes in the `metadata` table that every release has. A lost or damaged index
  no longer stops a sync, of an older release either (the open fault about a lost `search_dirty`).
- Kept because the open set got worse without it: everyday and code words weigh little; more certainty for code prompts and for prompts that ask nothing
  of the person's own; a passage that holds two thirds of the question is enough; one wrong letter; short roots; note name and folder;
  weak notes left out; second passage of a note.
- In only because tests of the repository ask for it, no gain on the open set: D-68 and codes after a date, 18.500, project name + note name, second stems, the rule for pasted text.
- Left out, no gain: suffix stemmer (oneri a02), near and prefix forms, word distance, headings as passages, fitted weights, the gate of two shared words. a03 and a08 were not measured.

## Attack by an independent subagent
No private text got out. Repaired and run again: a damaged page stopped every sync; secrets in task fields shown in spite of the filter; lost rows
never noticed; private notes changed what others got; long locks during the first build. Then: 45 s of syncs, an older release and prompts at once, 0 wrong answers.
Open:
- While a 20,000-note index is first built (48 s) prompts use today's search: 1.3-4.2 s. Near the end, with up to 2 % of the notes waiting, one prompt brought other notes instead of the right one.
- Some general questions still bring notes. `context "C++"` and `context "3"` find nothing.
- `claude-mem kurulmalı mı` and `klasör hakkında ne var` stay silent, today's search answers.

## Next idea
Paraphrases were not solved by any word rule. Let the agent itself send a second query in other words when the first is silent.
Smaller: five notes instead of four gave 64.4 instead of 62.4 % answers on the open set for 13 % more useless notes. It needs new sealed questions; these are used up.

## Checked
Full suite with the patch, switch off: 655 modules on 3.11 and 3.13, one failure on both, `v3_extras_kapak_codex_sandbox_test`; it fails without the patch too.
New tests: `tests/v3_search_core_test.py` (24). With the switch on, about 20 older modules fail; most check the old mechanism or how many notes come.

## Left for the maintainer
`patches/search-core.patch` (applies on this branch). I advise not to apply it yet, except to try it.

## Not checked
Windows and macOS; Python 3.12 and 3.14; the advisor (Jev) end to end; the sealed set through the command; a full disk; a stop in the middle of a sync.
Older release: its scripts were run in turn and at once on the same state folder; a rollback through the updater and a real second computer were not.
The updater does not remove `search.sqlite3` on a rollback: it holds words of notes and has to go into its list before the core becomes the default.
