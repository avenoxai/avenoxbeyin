# Verdict

Turkish users get fewer irrelevant notes in automatic turns, with unnecessary injections falling from 132 to 15 across 200 self-contained prompts. On 200 prompts that needed one specific note, recall fell from 94.5% to 89.5%, a cost of 10 useful hits for 117 interruptions avoided. Merge the 0.60 cutoff for automatic turns and keep explicit search available for indirect questions.

## Measurement

I wrote 100 positive and 100 negative prompts against 20 synthetic Markdown notes.
A separate writer produced another 20 notes and 100+100 prompts unseen during tuning.
Each topic has five prompts of each class. The two sets use separate SQLite vaults.
All 400 prompts are distinct. One duplicated Git command in development was reworded after the split check.
Controls range from acknowledgements to coding tasks, general questions and transformations quoting whole titles.
Labels measure source delivery, not the quality of a generated answer. The original real comparison was unavailable.

| Set | Correct source before → after | Any injection when none wanted |
| --- | ---: | ---: |
| Development | 100 → 97 / 100 | 76 → 7 / 100 |
| Held out | 89 → 82 / 100 | 56 → 8 / 100 |
| Same prompts, all 40 notes together | 188 → 178 / 200 | 136 → 15 / 200 |
| Separate #83 stress set, 152 notes | 77 → 77 / 84 | 11 → 1 / 40 |

Each hit requires the labelled filename in the delivered records. Every unwanted turn counts once, even with five notes.
The following curve pools development and held-out results. Zero replays the original delivery decision.

| Cutoff | Hits / 200 | Unnecessary turns / 200 |
| ---: | ---: | ---: |
| 0 | 189 | 132 |
| 0.40 | 185 | 63 |
| 0.50 | 184 | 33 |
| 0.55 | 181 | 19 |
| **0.60** | **179** | **15** |
| 0.65 | 171 | 12 |
| 0.70 | 167 | 10 |
| 0.75 | 166 | 9 |
| 0.80 | 153 | 4 |
| 0.90 | 138 | 1 |
| 1 | 110 | 1 |

I chose 0.60 on development before scoring the second set. With equal cost per miss and unwanted turn,
0.55, 0.60 and 0.65 made 12, 10 and 12 development errors. The score is not a probability.

### Reproduce from the repository root

```sh
base=$(mktemp -d /tmp/silence.XXXXXXXX)
git archive b29a5981a template/.claude/scripts | tar -x -C "$base"
python3.11 -B bench/silence_tr.py --repo "$base" --repeat 7
python3.11 -B bench/silence_tr.py --repeat 7
python3.11 -B bench/silence_tr.py --split mixed
python3.11 -B bench/silence_tr.py --stress
python3.11 -B tests/v3_prompt_silence_test.py
```

Warm in-process Claude prompt_context, 5,000 characters, independent sessions, default local lookup.
Seven batches of 400 calls each, excluding setup, sync, process startup, instrumentation and curve replay.
Median wall time was 1,410.5 → 1,076.9 ms per batch and process CPU 1,153.6 → 965.0 ms.
Runs were sequential on a busy machine. The timing difference is uncertain.
One untimed pass per arm counted 5,384 SQL statements, 8,372 Markdown read_bytes calls and 2,141,959 Markdown bytes in both.
Coverage calls fell from 321 to 194. Total injected UTF-8 bytes fell from 252,457 to 150,889.
No-memory prompts received 156 → 19 notes and 105,957 → 12,695 bytes, including the envelope.

## Implementation and review

- `template/.claude/scripts/beyin_v3_passage.py` retains the winning block's actual hits, including alternate roots.
  Four numbers on the in-memory result describe the first packed hit. They never enter the JSON or index.
- `beyin_v3_hook_main.py` scores coverage (denominator capped at seven), discounts common words and uses two
  wording signals for prior decisions and self-contained work. Below 0.60 it skips rendering, deduplication and topic evidence.
  Review the early return and the precedence of existing opt-in coverage diagnostics and inherited turns.
  It cannot add or reorder records. Existing identifier, named fallback, explicit project rescue and long-paste rules stand.
- `docs/v3/PREFERENCES.md` explains the trade-off. `bench/silence_tr*.json` and `bench/silence_tr.py` contain the cases and runner.
- `tests/v3_prompt_silence_test.py` covers actual suppression, preserved citations, private notes, overrides, cutoff and corpus balance.
  The three unwanted-turn examples all failed on the old hook. The main risk is hiding useful, indirect project references.

## Next steps in value order

1. Recover indirect references (M). Up to 10 new misses are recoverable here. Start with a fresh blind set of
   requests like “önceki kararı getir” and inflected possessives. Check unrelated words ending like past-tense verbs too.
2. Cut work on silent turns (M). The 137 suppressed records on negative prompts still incur final validation.
   Measure rejection before excerpt construction on the local-only path, keeping validation for every surviving record.
3. Improve candidate recall (L). Eleven targets never reached the old hook. Inspect which lost the second matching
   word under Turkish inflection before changing the index or the two-term minimum.

## Rejected and unchecked

At ≥97 development hits, top rank left 53 unnecessary turns, the top-two gap 49 and raw coverage 46.
Even a unique top hit can be a literal translation request. Raising the cutoff to 0.65 saved only two more
development interruptions and dropped four more answers. No new preference or external model was added.

I did not run the full suite, real vaults, end-to-end model answers, Windows or macOS/Linux cross-platform CI.
The whole-note fallback during index construction and optional advisor results without passage evidence retain their prior behavior.
