# Verdict

For users who enable `--context-dedupe on`, the hook kept the right note available on 180 of 180 synthetic Turkish follow-ups, up from 65. Compared with release defaults, repeated deliveries fell from 120 to zero and estimated context tokens fell 29%, with no consistent speedup. Merge behind the existing opt-in setting and keep the default unchanged until broader conversations confirm the result.

## Measurement

Run from the worktree root with Python 3.11–3.14. The comparison reads three changed runtime modules and their launcher from local git and runs both versions with the same synthetic data.

```sh
python3 -B tests/measure_conversations.py --compare b29a5981a22f2de6767c211796bf9a8ff88cdf76 --dedupe
python3 -B tests/v3_conversation_test.py
```

The offline replay drives Claude UserPromptSubmit through the real in-process hook with worker spawning disabled and a warmed passage index. Each conversation starts with an empty session. The 36 short Markdown notes share subject details across courses, shops, software and trips. Five scenarios across twelve subjects give 60 conversations of 5–8 turns, 384 turns total.

| Measure | Release default | Release dedupe on | New dedupe on |
| --- | ---: | ---: | ---: |
| Follow-ups with right note in context / 180 | 65 | 65 | 180 |
| Right note first when missing | 8/135 | 8/135 | 105/105 |
| Correct explicit / 108, switches / 36 | 108, 36 | 108, 36 | 108, 36 |
| Quiet turns with no output / 60 | 60 | 60 | 60 |
| Ordinals pointing to the second source / 12 | 0 | 0 | 12 |
| Notes delivered / repeated | 434 / 120 | 314 / 0 | 224 / 0 |
| Strict search calls | 348 | 348 | 312 |
| Injected UTF-8 bytes | 179,795 | 126,859 | 126,972 |
| Estimated tokens | 45,003 | 31,751 | 31,830 |
| Median ms for 64 hooks | 1,184.7 | 1,329.3 | 1,223.2 |

A hit means the labeled path was shown earlier or now. Repeats count already-seen paths in the new note list. A pointer has no note body. The denominator for missing notes depends on earlier deliveries. The token proxy sums bytes divided by four rounded up per turn. Against dedupe alone, the new behavior costs 79 more estimated tokens for 115 additional successful follow-ups.

For timing, the runner takes every sixth conversation, covering all five scenarios twice. It rotates the three variants over seven fresh replays each. An earlier run measured 724.0, 626.8 and 688.7 ms respectively. The ordering changed on the shared machine. The repeat confirmed the retrieval, repeat and token counts, but it did not establish a latency improvement.

## Implementation and review

- `template/.claude/scripts/beyin_v3_hook_main.py` receives the session, harness, current prompt, working directory and sometimes an explicit project. The queue keeps prompt presence and editor write hashes. It has no general stream of opened files or earlier prompt text. Codex's IDE selection is stripped before retrieval.
- `beyin_v3_continuity.py` stores positions of prompt words in shown source names or titles, mention order, a folder hash and weight alongside existing verified ranges. It saves no raw prompt, note body or working directory. The weight starts at four and drops by one every five minutes and on each implicit change of detail. Up to three references live for 20 minutes. A bare continuation does not extend that window.
- The latest verified receipt can break a tie if it cites one candidate in this session after the anchor. A user's ordinal takes priority. A new detail uses one local strict search with the subject, under the same project and visibility checks. Derived queries never go to the advisor.
- `beyin_v3_dedupe.py` shares one snapshot across selection and rendering and rereads before writing. A bare continuation with whole notes already present and no new receipt needs no source read or render. SessionEnd clears both caches. Compaction resets delivery history so a verified note can return. The existing ledger expires after 24 hours. Both caches prune on write and stay in runtime state.
- Review `focused` closely. A complete multiword name can suppress partial matches. Useful complementary evidence may share only a subset of the prompt words. The first matching name word is a heuristic. A numbered list in an unseen assistant response cannot establish order.
- Turkish usage and limits are in `docs/v3/PREFERENCES.md` and `docs/v3/EVIDENCE.md`. Fixtures, runner and regression tests are in `tests/conversation_cases.py`, `tests/measure_conversations.py` and `tests/v3_conversation_test.py`.

## Next steps by value

1. **Measure mistakes on unseen language (M).** Expected gain is a credible estimate of wrong-topic and missing-evidence rates before any default change. Freeze the current rules, then independently label 60 new conversations with ambiguous subjects, date-based filenames, multiword details and deliberate topic changes.
2. **Reduce repeated verification work (M).** Expected gain is lower latency on detail turns. Profile source reads in `_current` and strict lookup on a large synthetic vault, then share a verified snapshot within one hook while retaining the final live visibility check.
3. **Cover client-specific context loss (L).** Expected gain is fewer false suppressions after silent compression. Capture synthetic lifecycle fixtures for clients without compaction events and determine whether they expose a reliable context generation ID.

## Tried and rejected

- Deduplication alone removed repeats but missed 115 follow-ups. Replaying every earlier snippet would spend tokens without identifying the right subject.
- Keeping every partial name match delivered 338 notes versus 224 with the same follow-up coverage. Kept the narrower rule with tests for multiple named requests.
- No transcript parsing or inference from an edit alone. Neither proves what the agent used, and retaining raw inputs would increase privacy risk.

## Verification and limits

97 targeted tests passed on Python 3.14. These include all 19 conversation tests, all 45 context deduplication tests in batches, 27 continuity tests across four modules, the deduplication evidence test and five hook tests covering receipts, input shapes, synthetic prompts and compaction. All 19 conversation tests also passed on Python 3.11.

I did not run the full suite, the entire general hook module, native Windows or Linux tests, or concurrent same-session stress tests. No live clients, real vaults or external services were used. The controlled labels measure source availability. They cannot establish model answer quality or exact tokenizer counts. Delivery history is bounded and fails open on corruption, missing IDs or write failures, so repeat suppression is not guaranteed after state loss.


# Second opinion of another lane

MERGE

Merge the repaired worktree with conversation tracking still opt-in. The default user gets no retrieval gain.
For someone who enables it, a short Turkish follow-up can save having to type the name again.
The lane's near-perfect coverage and token savings do not generalize.

## Independent replay

I compared b29a5981a with the submitted lane and these repairs on Python 3.11.14.
I reproduced RAPOR's counts on its 384 turns. For my data I checked unique answer text
in the actual Claude hook output so far, including earlier deliveries in the same session.

| Measure | Release default | Release dedupe | Lane on | Repaired on |
| --- | ---: | ---: | ---: | ---: |
| Author's paths available / 180 | 65 | 65 | 180 | 180 |
| Author's estimated tokens | 45,003 | 31,751 | 31,830 | 39,090 |
| My answers available / 96 follow-ups | 44 | 44 | 48 | 68 |
| Of those, detail questions / 48 | 22 | 22 | 24 | 34 |
| Right source first when still needed on detail turns | 4/42 | 4/42 | 10/48 | 16/42 |
| My repeated paths | 48 | 0 | 0 | 0 |
| My estimated tokens | 100,716 | 87,896 | 53,447 | 91,840 |
| My median ms per warm hook | 6.10 | 6.56 | 7.16 | 6.89 |

I used 49 notes, 64 fresh sessions and 176 turns about rehearsals, animal care, gardens and teams.
Notes ranged from short entries to roughly 2,000 characters, with dated filenames, reversed names
and overlapping names. Half the 96 follow-ups simply asked for elaboration. I also tried 16
lowercase topic switches with “peki zeytinlik?” and every version missed all 16.
Timing is the median of four rotated in-process runs with workers off. I see no useful speedup.
Tokens use RAPOR's per-turn UTF-8 bytes/4 rounded up. Dedupe alone removed all repeats.
The repairs cost 4.5% over release dedupe on my replay and 23% on the author's.

In a second, fresh set of 32 four-turn hall-booking conversations, the answer reached 5/64 detail
turns with release dedupe, 30/64 with the lane and 45/64 after repairs. All three returned only
other halls on three turns. No private marker from the eight private notes appeared.

## Repairs and checks

- Removed explicit-result pruning and replaced the test that required it. A perfect match for
  “Çavdar prova çizelgesi” had hidden the cancellation in “Çavdar prova”.
- Considered lower-ranked peers when identifying a subject. Bakır Ada no longer gets Bakır Kale's
  uniform in the regression case. Dated notes can use a visible leading Markdown heading.
- Kept ordinary lookup working during a partial update. The first answer survived 10/16 combinations
  of old/new hook, continuity, ledger and setting before repair and 16/16 after. A same-state
  upgrade, rollback, compaction and session end left all 49 source notes unchanged.
- Updated Turkish guidance. All 96 focused tests passed on 3.11, including simulated Windows
  sharing violations. The 23 conversation tests also passed on 3.14. Native Windows remains untested.

## Open question and next step

“Depozito ne kadar acaba?” missed all eight halls. Multiword requests can bring several competing
answers, so source availability overstates what a user can rely on. I did not measure model answers.
Next, score the first answer-bearing passage on a blind set of naturally phrased Turkish questions
with same-name distractors and missing answers before considering a default change.
