# Verdict

Turkish speakers who label links in their own words can now retrieve a short note even when it shares no search terms with the question.
On two synthetic bilingual vaults, correct first answers rose from 4/40 to 22/40 and correct abstentions from 18/30 to 30/30, with all 26 exact titles still first.
Merge the narrow fallback now, allowing for a one-time passage cache rebuild and no proven latency gain.

## Measurement

Four independent writers worked in pairs from topic briefs. Each question writer saw neither the notes nor their labels.
Work has 12 topics, 6 distractors and a directory, home has 8 everyday topics and a directory.
Every note has an English body and one incoming Turkish label. Work questions are half English, home questions all Turkish.
The controls include translation, illustration and programming requests sharing vocabulary with the notes.
These are favorable conditions for a link-based method. The two sets were used during development.
The first home run scored 10/16. Supporting singular Turkish past tense recovered two more.
A success requires the answer sentence in the first returned source. A directory, even with the right link, earns nothing.

| Strict Codex context | Work before → after | Home before → after |
|---|---:|---:|
| First answer | 4 → 10 / 24 | 0 → 12 / 16 |
| Of those with no shared query stem in the target title or body | 0 → 6 / 15 | 0 → 12 / 16 |
| Correctly empty | 16 → 18 / 18 | 2 → 12 / 12 |
| Exact title first | 18 → 18 / 18 | 8 → 8 / 8 |
| Returned records across all questions | 53 → 31 | 39 → 20 |
| Cold sync plus passage build, ms | 20.77 → 19.70 | 26.53 → 24.80 |
| Warm 60 or 36 prompt batch, ms | 97.04 → 83.07 | 87.02 → 83.95 |
| Warm Markdown reads | 53 → 37 | 39 → 32 |
| Warm Markdown bytes | 35,489 → 11,024 | 16,180 → 7,719 |
| Cached spans and postings, bytes | 9,706 → 10,067 | 3,357 → 3,484 |

Python 3.11.14, alternating versions, nine-run wall medians. Fresh states for cold runs, settled signatures for warm.
The benchmark zeroes the race window on immutable fixtures. Counts come from a separate untimed pass.
Cold SQL statements stayed at 831 and 423, Markdown reads at 57 and 27. Warm SQL stayed at 541 and 313.
SQLite files stayed at 45,056 and 24,576 bytes. The extra 488 bytes of payload fit in existing pages.
With 128 extra unrelated notes per vault, quality and read counts held. Warm batches took 280.66 → 294.61 ms
and 135.56 → 139.51 ms. The clock was noisy. Resolving a successful label scans the in-memory filenames once.

Run from this worktree against the release candidate. Add `--detail` for each result.

```sh
d=$(mktemp -d /tmp/beyin-labels.XXXXXXXX)
git show b29a5981a:template/.claude/scripts/beyin_v3_passage.py > "$d/before.py"
TMPDIR="$d" python3.11 -I -B bench/link_recall.py --before "$d/before.py"
TMPDIR="$d" python3.11 -I -B bench/link_recall.py --before "$d/before.py" --extra 128
TMPDIR="$d" python3.11 -I -B tests/v3_passage_labels_test.py
```

## Implementation and review

- `template/.claude/scripts/beyin_v3_passage.py` indexes each standalone wikilink label as one span
  during `sync --passages` or the usual lazy build. Existing postings and offsets bind it to its target.
  Adjacent labels cannot supply one term each. Prose paragraphs stay intact. Plain sync is unchanged.
- Direct answers, named requests and project matches win. Only a unique admitted label sharing two
  topical terms can expand. Extra topic words require a recall cue. No new files, settings or prompts.
- Review the source and target checks. Both pass the strict pool and final byte verification.
  Hidden namesakes block bare-name resolution. Only the destination supplies text, evidence and citations.
  The private audience does not expand. No receipt mining or change to explicit search.
- Cache version 5 rebuilds old passages once. List segmentation can change block frequencies.
  Generic past-tense endings can misclassify intent. A stale descriptive label can point to a valid but irrelevant note.
- `docs/v3/RUNTIME.md` gives a Turkish example. `bench/link_recall.py` contains both fixtures.
  All 13 new tests in `tests/v3_passage_labels_test.py` failed on the original module and passed here.

## Next steps by value

1. **M, more coverage in existing vaults.** Measure labelled Markdown links and section links on a fresh blind set.
   Use the existing lint parser to resolve relative paths and require a unique heading before returning its section.
2. **S, less upgrade waiting.** Measure the rebuild cost on a large synthetic cache, then prototype invalidating
   only documents containing labelled links. Compare their results byte for byte with a fresh full build.
3. **M, better precision estimates.** Collect a third independently written synthetic set with ambiguous labels,
   generic commands in past tense and sparse links. Freeze it before changing the intent rule.

## Tried and rejected

- Pooling link text let two unrelated links answer one question. Ranking individual rows as ordinary prose
  put a directory ahead of a real inventory answer. Only the fallback now follows a label.
- An unrestricted Turkish past-tense ending read the noun “kaydı” as a verb in a microphone question.
  Requiring the ending at the end of the request fixed it.
- Keeping destination words in each row used more space without improving first answers.

## Not checked

No personal vault, network, full suite, Windows or Linux run, end-to-end client startup, remote advisor or LLM answer grading.
No claims for vaults without labelled links, long targets, inline links, or a general Turkish-English dictionary.
