# Review of d25, d26, d27, d29, d30 (knowledge that stays true)

Base 7c712981, for 3.39.0. None of the five is taken as offered. Three small pieces came out of them.
Product code: 60 lines net of the 250 allowed, plus 2 in the skill text and 1 in the patch.

## Left for the maintainer: apply this first
`patches/queue-replay-reads-again.patch`. **Without it this branch has a failing test**, `v3_mutation_queue_test.py`.
My repair 292e8c73 reads a queued note too early, so an edit made in that moment counts as applied and not as
a conflict. The patch reads it again before comparing. With it the queue module passes on 3.13 and 3.11, and so
do the 13 other modules that name the queue (3.13). It is a patch because template/.claude/ was closed by then.

## What is in
1. **Dates instead of a contradiction finder** (from d25 and d27; 3e704c48, repaired in 292e8c73).
   The prompt shows the date of a note that has only `created`. `note-create` writes today when no day is given.
   The skill shows how to write a decision, replace a note with `supersedes`, and trust the newer date.
2. **"Öğrenilen: yok, rutin iş" is no lesson** (from d26; eb6bb1aa, repaired in 292e8c73).
3. **A receipt that cites an open task names it** (from d29; 53f6650a, repaired in 292e8c73). It never says the task is done.

## Numbers (my own invented Turkish texts, 60 cases per piece, half traps; base and result measured on 7c712981 and the patched head)
| Proposal | Base | As offered | What is in now |
|---|---|---|---|
| d25 changed facts found, of 30 | 0 | 1 | 0, by choice |
| d25 false alarms, of 30 traps | 0 | 8 | 0 |
| newer note can be told, of 50 dated pairs | 20 | not measured | 50 |
| d26 repeated lessons found, of 15 | not measured | 2 | not taken |
| d26 false proposals, of 15 traps | not measured | 8 | not taken |
| "yok, <reason>" taken for a lesson, of 45 | 41 | not measured | 13 |
| real lessons lost, of 45 | 0 | not measured | 0 |
| d27 decision first in the prompt, of 30 | 29 | 29 | 29 |
| d29 "close this task" proposals, of 30 finished | 0 | 0 | none made; all 60 open tasks are named |
| d30 last talk with a person found, of 30 | 30 | 30 | 30 |

Search judge, set `open`, same before and after: first 47.0 %, first three 60.4 %, answer 59.7 %, 3175 characters, 0 private notes.

## Left out, and why
- **d25**: 8 of its 9 claims were wrong, for 381 lines of grammar and a question in the prompt.
- **d26**: more false proposals than right ones.
- **d27** ranking, `valid_until`, `decision_state`, `replaced_by`: the base already finds the decision. I did not measure its follow-up questions.
- **d29** marker and quieting: agents do not write the marker unasked, and a quieted reminder disappears unseen (that part judged by reading).
- **d30**: the base already does it. Its name list holds 28 of 30 ordinary words beside the 30 names, for 324 lines.

## The attack (one independent subagent)
No lost text, no private note exposed, update and rollback clean. Nine findings; repaired with tests: a stale value won after
`note-edit` (skill text only), real lessons after "yok," were dropped, a queued copy became a false conflict, a retry the next
day blocked its key, replaced and untrusted tasks were named, impossible or unusual date fields. Not repaired:
- An update that stops halfway can leave the new command beside the old sync module: `note-create` then ends in a TypeError and writes nothing.
- A mistyped `supersedes` path gives no warning (old behaviour). The skill says to copy the path exactly.
- A note created by the queue itself or from an approved observation gets no `created_at`.
- A secret in the id of a hand-written task is shown raw by prompt and `context` (old behaviour).

## Tests
- Full suite on 3.13, on a1b1a406 without the patch: 656 modules, 2 failed. One is the queue test above. The other,
  `v3_extras_kapak_codex_sandbox_test.py`, fails the same way on 7c712981 when run alone, so it is not from this branch.
- The new tests fail without the code. The touched ones pass on 3.11 with the temporary folder behind a link.

## Not checked
Windows and macOS (nothing ran there), 3.12 and 3.14, the full suite with the patch applied, the `closed` search set,
whether agents really follow the new skill text, dates for notes in registered workspaces.
