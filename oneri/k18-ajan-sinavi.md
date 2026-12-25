b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

The new benchmark measures whether an agent actually makes the right file edit across 40 Turkish tasks. With the deterministic fake agent, hooks achieved 34/40 correct edits, explicit search achieved 30/40 and no brain achieved 0/40. **The experiment works, but real-model improvement remains unproven** because the installed Codex CLI returned HTTP 401.

## Measurements

Before this patch, the existing answer exam graded text responses across two arms. There was no equivalent three-arm file-edit experiment.

After this patch, two complete repetitions produced 240 trials, zero execution errors and identical grades for every task across repetitions.

| Arm | Named requests | Described requests | Total per repetition | Median time |
|---|---:|---:|---:|---:|
| No brain | 0/20 | 0/20 | 0/40 | 31.55 ms |
| Hooks | 20/20 | 14/20 | 34/40 | 390.75 ms |
| Search sentence | 20/20 | 10/20 | 30/40 | 33.30 ms |

- Hooks versus search produced four wins, zero losses and 36 ties per repetition.
- The production hook delivered the relevant note in 36/40 tasks.
- Both Codex and Claude hook adapters returned no records for `fisi`, `kutu`, `poster` and `bisiklet`.
- For `ayrac` and `arsiv`, the relevant note came first, but the fake agent selected another note.
- Timing includes agent execution and prompt-hook replay, excluding fixture creation and indexing. These are offline measurements.

Repeat with `python3 -B bench/agent_tasks.py --repeat 2`

Live attempt with `python3 -B bench/agent_tasks.py --agent codex --model gpt-5.5 --task baski --timeout 90`

Codex CLI 0.172.0-alpha.2 reported an existing ChatGPT login but returned HTTP 401. The runner excluded the incomplete comparison and exited with status 1. Claude was unavailable.

## Implementation and risk

- A synthetic bookstore project with four JSON files, 40 independently authored expected edits and 40 Markdown notes.
- Ten wording preferences, ten lessons from timing mistakes, ten ordered workflows and ten pricing decisions requiring arithmetic.
- Twenty requests name the note topic. Twenty describe the work without naming it.
- Fresh projects, rotating arm order, actual SQLite indexing and production `UserPromptSubmit` replay.
- File-based grading rejects unrelated modifications, missing files, malformed JSON, duplicate keys and incorrect values.
- JSONL results include evidence delivery, elapsed time, paired wins and losses, and a fixture fingerprint.
- Offline by default. No product changes or new dependencies.

The fake agent uses a simple lexical heuristic and understands the fixture's value grammar. Its scores establish repeatability and expose retrieval failures. Live agents can also manually read notes in the hooks arm. Live execution requires a clean logged-in profile because client filesystem read access is not completely isolated.

## Verification

- Confirmed the initial regression test failed without the runner.
- All eight new tests passed on Linux with Python 3.11.18, 3.12.14, 3.13.5 and 3.14.10, including from the applied patch.
- All 186 related hook, answer-exam, Codex measurement and dated-evidence tests passed.
- Repeat new tests with `python3 -B -m unittest discover -s tests -p v3_agent_tasks_test.py`
- `git diff --check FETCH_HEAD` passed.
- The complete 675-line patch passed `git apply --check` in a clean detached worktree at FETCH_HEAD.

## Next steps, in order

1. **Real paired evaluation — M.** Gain the first credible estimate of model improvement. Start with `--agent codex --model MODEL --task baski kilit sayim kutu` using a working login, then run all 40.
2. **Investigate the four retrieval misses — M.** Potential recovery of up to ten percentage points in this fixture. Compare their full prompts against focused Turkish queries before changing retrieval.
3. **Add negative controls — S.** Quantify distraction from irrelevant and obsolete notes. Start with ten tasks whose correct answer is already in the project.

## Rejected and unchecked

Rejected grading agent prose, handing the correct note directly to the agent, and tuning the fixture to eliminate observed misses. The initial all-title-matching pilot scored 40/40 in both intervention arms and exposed too little.

Unchecked areas include real model quality, native client hook registration, Windows and macOS execution, token costs and the complete repository test suite. No protected paths were changed and nothing was pushed.

# PATCH

