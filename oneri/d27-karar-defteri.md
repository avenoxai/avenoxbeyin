# Decision memory

## Verdict

Turkish-speaking Beyin users can now recover the reason for a decision, check its validity and spot a proposed reversal when it matches a recorded alternative.
Both search paths put the right decision first on 10 of 10 synthetic prompts, up from 2 of 10, and kept all 6 controls correct.
I recommend merging now for the recall gain, accepting a 15.59 ms increase across 16 hook prompts while the follow-up fell from 3.65 to 0.89 ms.

## Measurement

I compared `b29a5981a` with the candidate on macOS and Python 3.11 using the same 15 synthetic Markdown files.
Three decisions compete with nine meeting notes and three active tasks.
Each batch includes ten Turkish questions or proposed actions, three ordinary lookups and three troubleshooting questions.
The hook uses strict Codex passage retrieval and local `context` uses explicit search with the term dictionary, both limited to one result.
The separate read-only Claude turn asks “Bunu neden seçtik, hâlâ geçerli mi?” after “stok sayımı” in the same session.

| Path | Correct first result, before → after | Median ms | Markdown reads | Bytes |
| --- | --- | --- | --- | --- |
| Hook, 16 prompts | 2/10 → 10/10, controls 6/6 → 6/6 | 53.99 → 69.58 | 15 → 16 | 3,008 → 4,270 |
| Local context, 16 prompts | 2/10 → 10/10, controls 6/6 → 6/6 | 95.23 → 94.23 | 240 → 240 | 53,104 → 53,104 |
| Follow-up, one prompt | empty → correct newsletter decision | 3.649 → 0.885 | 1 → 1 | 326 → 326 |

One warm-up preceded 11 timed repetitions per row. A separate pass counted vault Markdown `Path.read_bytes` calls.
The follow-up verified the prior source and cut passage searches from one to zero.
The hook read one more file and averaged about 0.97 ms extra per prompt in this run.
These are warm in-process medians on a shared machine. The small local context difference could be noise.

Run from the candidate worktree in a POSIX shell.

```sh
d=$(mktemp -d /tmp/beyin-karar.XXXXXXXX)
export HOME="$d" TMPDIR="$d" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export BEYIN_V3_NO_SPAWN=1 BEYIN_UPDATES_OFF=1 BEYIN_JEV_DISABLE=1
cp -R template/.claude/scripts "$d/before"
for f in beyin_v3.py beyin_v3_passage.py beyin_v3_continuity.py
do
  git --no-pager show "b29a5981a:template/.claude/scripts/$f" > "$d/before/$f" || exit 1
done
python3.11 -B tests/v3_decision_memory_test.py --measure "$d/before"
python3.11 -B tests/v3_decision_memory_test.py --measure
python3.11 -B tests/v3_decision_memory_test.py
```

## Implementation and review

- `template/.agents/skills/beyin/SKILL.md` tells the agent to save a confirmed lasting choice in the same turn with
  `note-create`, respect privacy and opt-outs, leave unknowns explicit and link a completion receipt when appropriate.
  Capture depends on the agent following the guide. No transcript scanner or new command runs.
- `docs/v3/KARARLAR.md` walks through newsletter scheduling, an expired SQLite trial and a change to video autoplay in Turkish.
  `docs/v3/MARKDOWN.md` and `docs/v3/README.md` point to the workflow. I exercised the examples in a disposable installation.
- In `template/.claude/scripts/beyin_v3.py`, a decision carries its reason and alternatives in the body, plus
  `decided_at` and optional inclusive `valid_until`. Read-time state labels expired or uncertain evidence.
  The new note stores `supersedes`. Review the same-project, visibility and source checks before `history` shows direct
  `replaced_by` IDs. An absent link cannot prove that a choice still stands.
- `beyin_v3.py` and `beyin_v3_passage.py` promote one relevant decision before truncation. Check short questions,
  more specific competing titles and declined actions in `aliases`. Unrecorded paraphrases can still miss.
- `beyin_v3_continuity.py` reuses previously shown evidence for a narrow follow-up with one verified decision in scope.
  Review ambiguity, session isolation and the existing 20-minute lifetime.
- `tests/v3_decision_memory_test.py` contains the benchmark and 10 regression tests, passing on Python 3.11 and 3.14.
  In total, 141 tests passed on Python 3.11 across seven modules run individually with `python3.11 -B tests/<module>.py`.
  The six companion modules were `v3_passage_test` (54), `v3_runtime_test` (31), `v3_continuity_test` (6),
  `v3_continuity_topic_test` (16), `v3_supersedes_gate_test` (15) and `v3_rehber_test` (9).

## Next steps by value

1. **M** — Estimate missed reversals and false reminders on unseen wording. First, collect independent synthetic Turkish
   paraphrases and near misses for the three cases, then score first results without editing the aliases.
2. **S** — Identify how much of the observed 0.97 ms per hook prompt can be recovered. First, profile matching on
   1,000 synthetic notes with zero decisions and then with 100 decisions, holding prompts and cache warmth fixed.
3. **M** — Reduce missed or invented decisions across clients. First, replay a proposal, confirmation, opt-out and
   one-time exception in isolated Claude Code and Codex sessions and compare the resulting Markdown.

## Tried and rejected

- Tasks and receipts alone lose the distinction between a lasting choice and completed work. A separate note survives task closure.
- Writing a reverse link into the old note needs two edits and can reveal a private successor. Deriving it on read leaves prior text intact.
- A broad two-word boost displaced the troubleshooting result for “Otomatik oynatma hatası neden değişti?”.
  A more specific matching title now wins. Reordering alone also missed short questions below the passage threshold.

## Not checked

No full suite, real vaults, live model capture, Windows, Linux, Python 3.12 or 3.13, cold-start or large-vault measurements.
The small synthetic cases were used during development. They measure retrieval and source selection, not generated answer quality.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted lane displaced correct answers to ordinary lookups.

## Independent measurement

I compared the pre-lane runtime (`b29a5981a`), the submitted lane (`5e5e2a560`) and the repairs on Python 3.11.14.
My 44 synthetic Markdown files covered shipping labels, class recordings, basket discounts and shuttle routes.
Four decisions competed with 16 working notes, four open tasks and 20 unrelated notes.
I scored the first source for 20 Turkish decision prompts and 12 controls, with one warm-up and five timed batches.

| Measure | Author, before → lane | Mine, before → lane → repaired |
| --- | --- | --- |
| Strict first result | 2 → 10 of 10 | 16 → 19 → 19 of 20 |
| Explicit context first result | 2 → 10 of 10 | 15 → 20 → 20 of 20 |
| Controls, each path | 6 → 6 of 6 | 8 → 8 → 12 of 12 |
| Strict batch median | 53.99 → 69.58 ms for 16 | 42.06 → 50.80 → 48.08 ms for 32 |
| Explicit batch median | 95.23 → 94.23 ms for 16 | 117.66 → 128.25 → 129.99 ms for 32 |
| Claude follow-ups | 0 → 1 of 1 | 0 → 2 → 2 of 3 |

I also reproduced the author's 2/10 → 10/10 on both paths with the original fixtures.
All three new strict wins came from proposed actions matching recorded aliases. Reworded actions already scored 4/4.
In rendered Codex prompts with 750 characters available, the correct decision reached the agent 16 → 19 → 19 times.
At 2,000 characters it reached the agent 19 → 19 → 19 times. Only the order improved.
The repaired hook added 899 rendered characters across 32 turns at that budget. The guide grew by 1,098 characters.
Timings varied between runs. I would expect users to notice which source fits in a short answer more than the delay.

## Repairs and verification

- On 52 files I added 16 questions about buttons and faults. Strict accuracy fell 16 → 5 and explicit fell 16 → 4.
  Both recovered to 16/16. Ranking now respects extra matching words in a title or passage, even around a quoted action.
  A plain note covering the entire fault can beat a partial decision match. An expired decision cannot use that shortcut.
- A fourth delivered source could hide a second decision beyond the three saved references. Follow-ups now check uniqueness
  across the original delivery and verify the saved evidence. Old references without that check abstain until a fresh turn.
- A new passage module with the old core raised TypeError on every query. Both mixed versions now retain passage evidence.
  Upgrade and rollback preserved a Turkish BOM/CRLF note byte for byte. The private test note stayed out of context.
- History skips the graph when sync certifies no replacement links. On 240 files the median fell from 1.041 to 0.334 ms
  versus 0.189 ms before the lane. Vaults with links still require graph resolution.
- I shortened the guide and clarified why the first line should name only the chosen option.
  Five new regression tests passed, with 135 tests passing in seven targeted modules overall.

## Open

Strict search missed “Tüneli seçmemizin sebebi neydi?” and the follow-up “Niye böyle yapıyorduk?” failed.
Handwritten choices such as “Kayak yerine yüzme” can match either option. Windows and live agent capture remain untested.

## Best next step

Run a blind Turkish conversation test from confirmation through paraphrased follow-up, scoring the cited reason the user sees.
