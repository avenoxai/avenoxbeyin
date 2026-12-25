# Verdict

When users name a note and ask for details it leaves out, Beyin can now put a linked answer second.
On 36 synthetic Turkish questions, the answer appeared in 35 rendered prompts for each of Claude Code and Codex, up from 9, but fell to 7 when every tested link pointed to the wrong event.
I recommend merging now for the retrieval gain, with no extra SQL statements or Markdown reads on the measured queries.

## What I measured

From the worktree root, run each command separately. The benchmark creates a temporary vault and disables just the new promotion for its baseline.

```sh
box=$(mktemp -d /tmp/beyin-graph.XXXXXXXX)
HOME="$box" TMPDIR="$box" python3.11 -IBS bench/link_graph.py
HOME="$box" TMPDIR="$box" python3.11 -IBS bench/link_graph.py --wrong-links
HOME="$box" TMPDIR="$box" python3.11 -IBS tests/v3_link_graph_test.py
```

The fixture syncs 171 Markdown notes for 12 events, with shared seasonal indexes, minutes, links to older arrangements, tags, parent fields and some cross-folder attachments.
It has 180 undirected edges and 24 synthetic SQLite receipts with 72 co-cited pairs.
For example, “Mercan Kampı erken kayıt indirimi ne kadar?” names the overview. Only the contract states the discount.
I scored the exact answer sentence in delivered text with five slots and 5,000 characters, before any client rendering.
These are retrieval results. No language model answered the questions.

| Questions | Count | Explicit top 3 before → after | Strict passages top 3 before → after |
| --- | ---: | ---: | ---: |
| Wikilink | 12 | 1 → 11 | 1 → 11 |
| Relative Markdown link | 12 | 1 → 12 | 1 → 12 |
| Child with up or parent | 12 | 3 → 12 | 3 → 12 |
| Two hops through a checklist | 12 | 1 → 1 | 1 → 1 |
| Individually reworded questions | 12 | 1 → 8 | 1 → 8 |
| Title, direct answer or misleading link | 36 | 36 → 36 | 36 → 36 |
| Paraphrase with no answer word overlap | 12 | 0 → 0 | 0 → 0 |
| Total | 108 | 43 → 80 | 43 → 80 |

Top two rose from 40 to 80 on both paths. Top five rose from 54 to 84 explicit and 51 to 82 strict.
All first results stayed the same. No previously delivered answer fell in rank within the five slots.
For the 36 direct links, top-three hits went from 5 to 35 on both paths.
I also ran those 36 through the read-only hook's `prompt_context` and `fit_client` in process with the normal 5,000-character budget.
For each of Claude Code and Codex, 9 → 35 rendered prompts contained the exact answer sentence.
The one direct miss was Deniz Festivali. An unrelated event's team leader was named Deniz, giving that note more matching words.
As a negative control I added a link 17 positions ahead to each copy of the 96 fictional notes in context_turkish_holdout.json.
All 64 top-five ID lists were unchanged on each path.
In a separate stress test, I rotated every direct answer link by four events, keeping its topic and link type.
Top three dropped from 5 to 3 of 36 on each path and rendered answers from 9 to 7 per client. Eight previously delivered answers slipped in explicit search and seven in passages.
This measures the cost of systematically wrong links. It says nothing about their frequency in real vaults.

### Latency and work

Warm in-process Python 3.11, median of 15 alternating runs per arm. SQL trace and Markdown read counters ran separately.
The passage run used settled source signatures. The machine was shared, so small clock differences are inconclusive.

| Request | Before ms | After ms | SQL statements, Markdown reads and bytes, same on both arms |
| --- | ---: | ---: | --- |
| Discount, explicit | 15.345 | 15.163 | 1 / 171 / 16,963 |
| Discount, strict | 3.651 | 3.786 | 11 / 5 / 593 |
| Title only, explicit | 13.306 | 13.347 | 1 / 171 / 16,963 |
| Title only, strict | 3.517 | 3.549 | 9 / 5 / 539 |

Discount added one link parse and 185 path normalizations. Title only added zero of either.
Replaying the new step alone took 0.069 ms explicit and 0.072 ms strict, rising to 1.038 and 1.023 ms with 5,000 in-memory paths.
The larger replay added unrelated filenames only. It measures lookup cost, not a 5,000-file vault.

## Implementation and review

The runtime diff adds 110 lines and removes 26. The standalone benchmark and regression tests ship no runtime code.

- `template/.claude/scripts/beyin_v3.py` shares path maps with supersession and citation checks. Plain LF prose skips the lint import. Explicit search reranks before dictionary expansion.
- `template/.claude/scripts/beyin_v3_passage.py` reranks admitted passages before the limit and existing evidence packing. The fallback, loose advisor pool and snapshots keep their previous ordering.
- A unique winning name match must leave at least two detail terms uncovered. Candidates compete on missing terms covered, then total coverage. The first directly linked contender with best coverage ties the second score and takes that slot.
- Review the eligible pool passed to link resolution. A visible namesake outside the hits must still count for ambiguity. A hidden one must have no effect. Link paths never open files. No new persistent state or sync step.
- A stale but still eligible link can displace an equally specific answer. The link can promote only one hit and never changes admission. Body links of winners over 16,384 characters are skipped. Parent fields can still contribute.
- `tests/v3_link_graph_test.py` failed on the original ranking. All four tests now pass on Python 3.11–3.14, including a hidden namesake and a decomposed filename. Also passed 21 title, 23 passage context, 14 status and supersession, and 5 Markdown link tests on 3.11.

## Next steps in order of value

1. **Receipt co-citation (M).** Potential to recover up to 11 more two-hop answers here. First build a synthetic test with a renamed, withheld, forgotten or newly private co-reference and prove it is indistinguishable from absence before considering a second signal.
2. **Paraphrases (M).** All 12 remain out of reach. First test query terms in the visible label of the seed's link against unrelated labels on an independent fixture. Measure abstentions as well as gains before relaxing any admission rule.
3. **Lookup cost (S).** Potential savings around 1 ms per triggered search at 5,000 paths. First measure folding just basenames, then normalizing complete paths only for matching names, including duplicate and decomposed filenames.

## What I tried and rejected

Offline probes took the top lexical hit as seed and offered one slot to the highest-scoring remaining admitted source, breaking ties by lexical order.
They used a 200-result, 200,000-character pool. All 48 direct and two-hop answers were admitted on both paths.

| Second-slot rule | Direct top 3 of 36, explicit / strict | Two-hop top 3 of 12, explicit / strict |
| --- | ---: | ---: |
| Lexical order | 5 / 5 | 1 / 1 |
| Highest degree | 2 / 2 | 1 / 1 |
| Shared folder and tags | 15 / 15 | 3 / 3 |
| First adjacent hit | 30 / 27 | 1 / 1 |
| Receipt co-citations | 11 / 11 | 12 / 9 |
| Personalized PageRank | 36 / 36 | 1 / 1 |

Four PageRank iterations with 25% restart for every seed immediately after sync took 2.729 ms median over nine runs and produced 3,771 in-memory scores.
One extra direct hit did not justify persisting those scores or maintaining separate graphs across visibility, freshness and scope changes.
Receipts deliberately co-cite the indirect answer in every event. That optimistic result needs independent validation.
My first link rule moved all 12 current notices down from second to third behind older links. Comparing total coverage restored all 12.

## What I did not check

No personal vaults, live agents, installed hook subprocesses, Windows or Linux runs, or full suite. The repeated event structure favors accurate links.
The control corpus has synthetic unrelated links. It cannot estimate how often real users maintain correct links, or how often two equally specific notes disagree.
