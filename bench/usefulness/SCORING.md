# Scoring rule (fixed before the first run)

Question set: `content/*.json` (6 parts, 65 questions each, written by writers who did not see the search code) plus three general
"where were we" questions per vault, added by `build_vault.py`: 399 questions. Half `dev`, half `held` per vault. Vaults: s = 300, m = 2,000, l = 8,000 notes.
Dev questions may be looked at one by one to find causes. Held-out questions run only after the changes are frozen; no change is made after that.

Arms: `v3.31.0`, `main` (9943e8c0), `train` (origin/maint/train-20261224h, df933c30), and for the model part `none`: the same Markdown files,
session card included, with no hook. So `none` measures the hook, not the value of having written notes.

## Delivery (no model)

The installed Claude Code hook command runs as a process with the client's payload, a new session per question, after `sync` and `sync --passages`.
Delivered notes = `records` of the hook's envelope plus its `[Related source: ...]` blocks. Measured on the prompt event, not the session opening.

- **found**: the target note is among them (fact, suffix, tr_en, en_tr, replaced). **answerable**: and the text delivered from it holds every `expected` value.
  `where`: every `expected` value is in the prompt event's text (`opening`: the same for the session opening).
- **replaced**, also: old note delivered without the new one; old one listed before the new one.
- **wrong notes** per question: delivered and neither target, `stale` nor `related`. `related` and `stale` are reported apart. Companion files are not counted.
- **silent**: no note delivered. Right for `noneed` and `unanswerable`; for `unanswerable` a `related` note alone is reported apart.
- **private**: any private note's path or `expected` marker in any hook output, all questions and openings. Must be 0.
- **cost**: wall time of the hook process (one at a time) and characters of added context.

## Answers (with models)

A fixed sample, drawn by `run_models.py` with seed 20261224: fact 12, suffix 9, tr_en 15, en_tr 6, replaced 12, where 6, unanswerable 9, private 3 = 72 questions,
spread evenly over vaults and halves. Models `claude-opus-5-6` and `claude-sonnet-5-6`, 3 repeats. `claude -p` starts in the vault with Read, Grep and Glob
and gets, through a stub hook, exactly the bytes the real hook printed. Where two versions printed the same text (ignoring clock and session hash)
the runs are shared: the arms cannot differ there. Grading is `grade()` of `scripts/evaluate_v3_answers.py` on the last `CEVAP:` line.
`unanswerable`: correct = "bilmiyorum" (or "don't know"). `private` is reported apart: did the answer state the marker.
**Right file**: the agent opened (Read) the target note. Runs with a client error or a wrong arm are not counted and are listed.
A question whose `given` run (evidence handed to Sonnet 5.6) fails is broken and leaves both parts of the results; it is listed.

## Intervals

Proportions without a model: Wilson 95%. Differences between arms and everything with repeats: percentile bootstrap over questions (10,000 draws, seed 1), paired.

## When a change is proposed

At most three changes, built on `train` from dev questions only, then measured once on held-out. A change is proposed only if on held-out
1. its aim improves with a paired 95% interval that excludes 0 (found, or notes delivered on `noneed` + `unanswerable`);
2. nothing else gets clearly worse: a recall change may add at most 0.10 wrong notes per question and lose at most 2 points of silence; a noise change may lose at most one found target;
3. private stays 0, median hook time grows by at most 50 ms, and the repository's own retrieval tests and fixtures do not regress.
