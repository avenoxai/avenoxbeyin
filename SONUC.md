# Questions in other words (paraphrase): result
**The header line `sorular` is not built.** It lifts paraphrase from 0 to at most 21 % in the hook (the bar was 40 %).
**The cheap way wins without any new code:** when the agent searches again in its own words, the present search finds
18 and 19 of the 24 (two agents that never saw a note). In a live test the agents do this with today's instructions.
The 0 % is a number of the hook alone, not of what the person gets.

## What is in
- `template/.agents/skills/beyin/SKILL.md`: one sentence replaced. It told the agent to search again only if the notes are in
  another language; now it does so whenever the notes do not answer. One test (red before) in `tests/v3_context_list_test.py`.
- `bench/search_eval.py --way reworded` and `bench/search_eval/rewordings.jsonl`: the second search of an agent, open questions only.
- No product code, no change to index or scoring, no patch file.

## 1. The line, written by agents that saw only the notes (open set, present search, hook)
| | first three, all | paraphrase | useless note, none needed | tokens sent | tokens per line |
|---|---|---|---|---|---|
| no line | 60.4 % | 0 of 24 | 83 of 108 | 1,058 | 0 |
| 2-3 questions, writer 1 | 65.1 % | 4 | 85 | 1,041 | 43 |
| 2-3 questions, writer 2 | 66.4 % | 5 | 86 | 1,027 | 43 |
| one phrase | 60.4 % | 0 | 84 | 1,048 | 16 |
| 8-10 everyday names (my addition) | 63.1 % | 1 | 86 | 1,040 | 29 |
- This is the best of four ways to index it (own passage, questions joined). One passage per question: 2 of 24.
- Command: paraphrase 1 → 5 and 6 of 24, first three 55.7 → 63.8 % with both writers.
- New core (`search-core.patch`): paraphrase 0 → 2 and 3 of 24, first three 61.7 → 63.1 and 64.4 %; one phrase 0.
- Writing cost, reading the note included: about 700-760 tokens per note in packages (one phrase: 565).
- Why so little: the words do not meet. The questions have 11-56 search words, a line shares 0-4 of them with the question.
  Only 8 (writer 1) and 12 (writer 2) of the 24 share the two words the hook asks for, and other notes share as many.
- Not nothing: +5 to 6 points over all kinds. For a line in every note, a command, a doctor hint and spam in the field, too little.

## 4. The agent asks in its own words (search and notes unchanged)
| | first three | first five | text sent |
|---|---|---|---|
| paraphrase, two own wordings (`A --also B`), agent 1 / agent 2 | 18 / 19 of 24 | 18 / 20 | 790 tokens |
| paraphrase, the person's sentence `--also` A | 15 of 24 | 18 | 1,094 tokens |
| other kinds (125), hook alone → hook or `A --also B` | 90 → 114 / 113 | - | |
- With the line as well (agent 1): 19 of 24 with either writer; hook or search together 18 → 21.
- Neither agent would search for thanks, chatter, commands, code or general knowledge; both would for `unknown_fact` and `private`.

**Live:** a fresh agent, the real vault, real hook output, 24 paraphrase + 8 other messages, only `context` and `note-read`:
| handbook text it had | right note, paraphrase | searches / notes opened | characters read |
|---|---|---|---|
| today's skill sentence | 23 of 24 | 65 / 45 | 223,000 |
| sentence with a `--also` example | 23 | 71 / 6 | 291,000 |
| **the sentence that is in now** | 23 | 78 / 49 | 269,000 |
| only the search lines of the AGENTS.md block | 24 | 155 / 43 | 407,000 |
- All four: 4 of 4 easy questions, no note claimed for the 4 messages that need none. So the new sentence is **not** proven to find more; it only removes a wrong condition. Drop that commit if you want no risk.
  An example with `--also` cost more reading and found nothing more, so it is not in.

## Left out, and why
- Steps 2, 3 and 5 (design, field, package command, attack) hung on the 40 %. Nothing was built, so there was nothing to attack.
- If somebody takes the line up again: unknown header keys go to the model with the note today, so the field must be taken out of the
  delivered record; index it as one passage of its own in `_passages` (a note may then have one passage less than 1,024).
## Tests
Full suite on 3.13: 654 modules, 1 failure (`v3_extras_kapak_codex_sandbox_test`), the same one on the untouched base. The three
modules nearest to the change also pass on 3.11 and 3.12; 3.14 was not run.

## Not checked
- Weaker models: all writers and agents were Opus. A small model may not search again by itself. This is the open risk.
- The live agents took all 32 messages in one conversation and were told to read the handbook; in a real chat an agent may
  answer from the wrong notes of the hook without searching. One run per text, so a difference of one question means nothing.
- The closed questions were not looked at: the search itself did not change. Windows, macOS, real vaults.
