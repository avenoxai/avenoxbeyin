# Search core for 3.39.0: result

**The new core is not the default.** On the closed 40 % it finds fewer notes than the present search, so nothing old was deleted
(0 lines removed). It is faster in large vaults and sends far fewer useless notes. It is ready to apply, switched off.

## What is in
- `bench/search_eval.py` and `bench/search_eval/`: 400 synthetic questions over 700 notes, 40 % closed, plus the repository's own sets.
  It runs the real hook and the real `context` command in new processes. Use it for every later search change.
- `patches/search-core.patch` (**only a patch**: files under `template/.claude/` could not be edited here without an approval window).
  It holds `beyin_v3_search.py` (379 lines, one scoring function), small calls in three files, and 15 tests. Switch: `BEYIN_SEARCH=new`.
  Index in `memory.sqlite3`; triggers note every change of `records`, also one by an older release. Privacy is filtered in the query.

## Numbers, present search → new core (%)
| | first | first three | answer sent | only useless notes | nothing needed, yet notes sent |
|---|---|---|---|---|---|
| hook, open (149 + 108) | 47.0 → 54.4 | 60.4 → 61.7 | 59.7 → 57.7 | 30.2 → 9.4 | 76.9 → 39.8 |
| **hook, closed (89 + 54), looked at once** | 46.1 → 49.4 | **64.0 → 59.6** | **57.3 → 50.6** | 24.7 → 9.0 | 75.9 → 50.0 |
| command, open | 36.9 → 55.7 | 55.7 → 65.1 | 60.4 → 61.1 | 34.2 → 32.9 | about 100 both |
| command, closed | 43.8 → 50.6 | 59.6 → 61.8 | 59.6 → 58.4 | 36.0 → 37.1 | 100 both |
| hook, repository sets (311) | 83.3 → 78.5 | 90.7 → 91.3 | 92.3 → 91.3 | 2.9 → 2.3 | - |
- Hook, closed: silent although a note was needed 9.0 → 31.5; text sent 3,065 → 2,033 characters (about 1,020 → 680 tokens).
- New process at 300 / 3,000 / 20,000 notes: hook 284 / 389 / 1,085 → 283 / 320 / 310 ms; command 346 / 1,076 / 5,784 → 282 / 302 / 442 ms.
- Cost at 20,000 notes: `memory.sqlite3` 91 → 213 MB; the first syncs take 12 s each until the index is full.
- No private note was sent by either. Neither finds any of the 24 open questions asked in entirely different words.

## The proposals
- **k01** (95 % vs 75 %, no useless notes, 149 vs 508 tokens, 1 ms vs 108 ms): few useless notes (right silence 98 %), little text and
  a 1 ms query survive. 95 % does not: 0 % on the open questions, because it wants every word. Its index is rebuilt in each process: 0.2 / 1.9 / 13.3 s.
- **a04**: useless notes on "nothing needed" 76.9 → 58.3, but first three 60.4 → 57.7, and 75 instead of 90 on the repository sets.
- **a06**: no gain (command, first 36.2 vs 36.9). **a05, a09, d28**: same totals as today. For a09 and d28 that is no verdict: the
  notes hold no links and only six archive notes.
- **Together**: they conflict in `beyin_v3_passage.py`, so no joint run. a04 changes only the hook and a06 only the command; a04 + a06 is not better.
  None was put on top of the new core; its own versions of spelling repair and of silence were measured there instead.
- **Winner today: the present search, alone**, for finding. The new core wins on silence, large vaults and the explicit search's first place.

## Left out, because the ablation showed no gain
Paragraph splitting, separate headings, overlap, sound matching, prefix cutting, coverage weights, carrying over the previous question.
Second Turkish stems: +0.7 found, +3 useless. Kept: short roots (+1.4), note name (+5 to 6), present question reader (+3).

## Tests
- Switch off: 648 modules, 1 failure (`v3_extras_kapak_codex_sandbox_test`), which the untouched base has too.
- Switch on: 18 of the 158 search modules fail.
- **Worse for a person**: `turkish` ("depo adresi neydi", grouped numbers), `short_subject`, `project_request`, `strict_identifier` (D-68/D68),
  `search_dotted_name`, `title_match`, `strict_long_prompt`, `context_dedupe` (1), `passage_extensions` (surrounding section missing).
- **Only the old mechanism** (its cache, its patched functions, its read counts): `passage`, `passage_index`, `passage_frequencies`, `passage_build_bound`,
  `passage_background_warm`, `prompt_signature`, `recall_deadline`, `strict_fallback`, `folder_memory`. I read the messages of most, not every case.

## The attack (independent agent): 11 faults
- Fixed with a test: words of private notes in spelling suggestions, a lost table that stopped every sync, a weak note after an undeliverable one,
  emptied index, wrong headings, replaced note during a sync. Fixed, not attacked again: memory on very long words, `# # #` lines,
  retired dictionary, text after 1,000,000 characters (now 3.6 million), unknown visibility and binary rows.
- **Still open**: if `search_dirty` is lost and the user then goes back to an older release, that release cannot sync until the triggers are dropped.

## Not checked
Windows, macOS, Python versions other than this machine's, real vaults and conversations, network drives, a full disk.
All questions and notes were written by one author. The limits were tuned on the open set, and the closed set shows it.

## Next
Close the losses under "worse for a person", then write new closed questions: this closed set is used up.
