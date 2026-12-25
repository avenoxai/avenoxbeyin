# Verdict

People who keep older drafts in Archive or Inbox now get more current answers to everyday searches.
In a two-year synthetic replay, noise in the first five results fell from 115 of 115 returned slots to 43 at month 24, while all 120 historical lookups still ranked the requested card first.
Merge the ranking change now, with the caveat that an archived reference can lose its place on a broad query.

## Measurement

From the repository root, use the release candidate as the control and run the same harness on both trees.

```sh
d=$(mktemp -d /tmp/beyin-replay.XXXXXXXX)
git archive -o "$d/before.tar" b29a5981a template/.claude/scripts
tar -xf "$d/before.tar" -C "$d"
export HOME="$d" TMPDIR="$d"
python3.11 -I -B bench/archive_replay.py "$d/template/.claude/scripts"
python3.11 -I -B bench/archive_replay.py
python3.11 -I -B tests/v3_archive_rank_test.py
```

The replay grows from 50 to 218 indexed Markdown records over January 2024 through December 2025.
At six checkpoints the real sync engine indexes changed decisions, short expired cards, occasional
“discussed” reminders, links, closed tasks, retired notes, private notes and trusted replacements.
Each checkpoint has a receipt citing six current decisions and local usage events for the older rules.
Four topics file old versions in archives, one in Inbox and one leaves them in ordinary notes.
Each gets a short Turkish query and a conversational one on both explicit and automatic passage search.
Noise is the count of returned slots outside that topic's current decisions and standing rule.
Each monthly agreement expires, even if the same value is later chosen again. Empty slots are excluded.

| Month | Explicit noise before → after | Passage noise before → after |
| --- | --- | --- |
| 1 | 8 → 8 / 58 | 8 → 8 / 55 |
| 3 | 24 → 13 / 60 | 25 → 16 / 58 |
| 6 | 60 → 20 / 60 | 55 → 20 / 56 |
| 12 | 60 → 21 / 60 | 54 → 19 / 55 |
| 18 | 60 → 23 / 60 | 54 → 19 / 55 |
| 24 | 60 → 24 / 60 | 55 → 19 / 55 |

At month 24 an actual current decision appeared in the first five on 0 → 9 of 12 queries per route.
At rank one the change was 0 → 5 explicit and 0 → 4 passage. Historical probes add the unique
serial of the first or previous monthly card at months 3–24. Both routes retained 60/60 at rank one.
At month 3 the standing rule appeared on 10 → 9 explicit and 9 → 7 passage queries.

## Implementation and review

In ordinary search, an older archive or inbox note gets half the word-match score when a newer working note matches exactly the same query words.
The rule compares ordinary notes with equal stored `project` values, including two missing values.
It uses the written `updated_at` day including normalized aliases. Same-day, undated and invalid dates
do not settle precedence. Asking for the archive or past restores ordinary ranking.
Review `beyin_v3.py` for BM25 and fallback, `beyin_v3_passage.py` for the winning passage before
the limit, `tests/v3_archive_rank_test.py` for regression cases and `docs/v3/MARKDOWN.md` for users.
Admission, visibility, source validation, task ordering rules and title bonuses remain in place.
No writes, metadata changes, scheduled jobs, new dependencies or database reads are required by the rule.
Different folder-mapped projects without explicit project fields can still compete in unscoped searches.

## Next steps in value order

1. Protect useful old references (M). Aim to recover the lost rule hits without recirculating reminders.
   At sync, resolve links using the audit resolver. Cache only unique, non-self edges by source revision.
   At read time count edges only from still eligible, current sources in the same audience and scope.
   First replay the archived Çınar rule with and without the reference and a private-only backlink.
2. Measure last intentional use (M). Restore cited or confirmed versions while keeping unused captures quiet.
   Store a last-positive timestamp keyed by the existing usage version digest on a verified receipt or
   explicit positive vote. Batch-read once for eligible candidates, treat missing evidence as unknown.
   First test an edit, a receipt replay and a run of automatic injections without any positive vote.
3. Triage old unfiled material (S). Reduce the remaining ordinary-folder noise without blanket decay.
   Start with a preview of old unlinked, uncited notes and ask the owner to file or retire them.
   Keep this off the prompt path. A status-retired note can be requested with its exact `--status`.
   A trusted `supersedes` edge remains binding even then. Inspect the original Markdown for history.

## Tried and rejected

An archive-only discount improved early results but left 25/25 noisy slots per route by month 24
in the initial five-topic stress test. Repeated trivial inbox entries had taken every place.
Blanket time decay would also discount old working rules. Machine-local usage `touched` mixes
automatic injections, citations and negative feedback, and the counter table is capped at 2,000.
State retention limits SQLite snapshots, not searchable notes. Companion compact moves older
handoff text into private monthly files. Neither should delete or republish material for search.

## Not checked

No personal vault, model answers, network, full suite, live client, release install or cross-OS run.
The replay intentionally stresses repeated vocabulary. Its rates do not predict an ordinary vault.
