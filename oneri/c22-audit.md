# Verdict
For people auditing large vaults, `beyin.py audit` now returns the same ranked findings without storing every qualifying pair.
On 20,000 synthetic notes, the final seven runs had a median of 12.285 seconds and peaked at 174.7 MB, though one earlier run took 22.051 seconds.
I recommend merging now because all 400 reports from 200 random vaults matched the original, including counts and ordering.

## Measurements
I used Python 3.14.10 on shared macOS hardware. Each row covers seven fresh `beyin.py audit --json` processes with default flags.
Times include startup, Markdown reads and JSON output. They exclude fixture creation. RSS is the largest child peak in decimal MB.
The mixed fixture uses six ubiquitous Turkish terms, 24 sampled words and a near-copy every hundredth note.
Every pair clears the five-word minimum. The mixed fixture produces one finding per hundred notes.

| Fixture | Version | Median s | Peak MB | Pairs counted | Findings |
| --- | --- | ---: | ---: | ---: | ---: |
| 1,500 mixed | original | 1.660 | 218.1 | 1,124,250 | 15 |
| 1,500 mixed | changed | 0.499 | 83.1 | 1,124,250 | 15 |
| 20,000 mixed | changed | 12.285 | 174.7 | 199,990,000 | 200 |
| 20,000 cards | changed | 5.063 | 230.7 | 199,990,000 | 0 |

On the same 1,500 notes this was a 3.33× speedup and a 62% reduction in peak RSS.
Cards share one form but carry distinct titles and field values. All 199,990,000 pairs were counted as template skips.
Both 20,000-note rows used batches of three and four to stay below the command time budget.
The seven mixed wall times in seconds were 10.750, 12.733, 17.253, 9.047, 5.159, 12.285 and 12.498.
I interrupted an earlier batch before two minutes. Its five finished runs took 15.232, 17.079, 14.567, 19.880 and 22.051 seconds.
Across all twelve completed runs the median was 13.650 seconds. The 20-second goal holds for the median, with one slower run.

On 100 mutually overlapping notes with `--limit 5`, full pair evaluations fell from 4,950 to 7.
The two reports were identical, including all 4,950 counted findings. The old join kept 4,950 index pairs and all findings.
The new join keeps at most five findings for that query and no set of evaluated pairs.
The reported 8,000-note failure came from the task description. I did not attempt a large original run that could exhaust the host.

### Reproduce from this worktree
```sh
export TMPDIR="$(mktemp -d /tmp/beyin-audit.XXXXXXXX)"
export HOME="$TMPDIR" PYTHONDONTWRITEBYTECODE=1
git show b29a5981a:template/.claude/scripts/beyin_v3_audit.py > "$TMPDIR/before.py"
python3.14 bench/audit_speed.py 1500 --audit "$TMPDIR/before.py"
python3.14 bench/audit_speed.py 1500
python3.14 bench/audit_speed.py 20000 --runs 3
python3.14 bench/audit_speed.py 20000 --runs 4
python3.14 bench/audit_speed.py 20000 --cards --runs 3
python3.14 bench/audit_speed.py 20000 --cards --runs 4
python3.14 -m unittest tests.v3_audit_differential_test
python3.14 -m unittest tests.v3_audit_test
python3.14 tests/v3_audit_read_errors_test.py
PYTHONPATH="$TMPDIR" python3.14 - <<'PY'
from tests import v3_audit_differential_test as t
import before
current = t.audit.audit_memory
def compare(*args, **kwargs):
    actual = current(*args, **kwargs)
    assert actual == before.audit_memory(*args, **kwargs)
    return actual
t.audit.audit_memory = compare
t.AuditDifferentialTest('test_random_vaults_match_exhaustive_join').debug()
PY
```

## Implementation and review
- `template/.claude/scripts/beyin_v3_audit.py` replaces the per-word walk of every matching note and the redundant pair set.
  Sparse postings store IDs. Frequent terms use Python integer bitsets. Binary addition counts shared stems for many notes at once.
  Ordering by decreasing vocabulary size fixes the containment denominator for each row. Each unordered pair appears once.
- The lower `min_shared` gate still counts comparisons. The overlap gate narrows candidates. A bounded heap keeps the best findings.
  Review the upper bound on partner size, status chronology, rounded-score ties and the path ordering used to stop early.
- The same bitsets handle repeated card layouts. Cards with different layouts, captures, explicit links and supersedes can still require individual checks.
  Review that template suppression follows eligibility, including asymmetric status flips. Scanning, trust and privacy filters are unchanged.
- `tests/v3_audit_differential_test.py` checks each of 200 seeded vaults at full and restricted limits against exhaustive combinations.
  All 78 tests in the three modules passed. I also compared those reports directly with the original module from Git. Work-count tests cover dense ties, status flips, links and repeated cards.
- `bench/audit_speed.py` builds isolated vaults and runs the installed entry point with no external dependencies.

## Next steps by value
1. **M** Avoid up to one full evaluation per pair of distinct captured pages. Group Yakala cards by canonical URL, then count cross-page skips after the eligibility gate.
2. **S** Avoid parsing Markdown links in bodies that have no opening bracket. Measure calls on the mixed fixture, then compare the shortcut with the core link reader on the existing link cases.

## Rejected
- Dropping frequent words or sampling could lose containment matches and change the comparison count.
- Growing dense bitsets on every insert used much more peak memory in profiling. Building them once from posting lists worked better.
- Indexing every small card family bypassed the pair rule used by the existing template tests. Small families now use the direct evaluator.

## Not checked
I did not run the full suite, use real vaults or test Windows or Linux. I used Python 3.14 and did not run 3.11–3.13.
These figures apply to the stated fixtures. Large requested limits, very long unique vocabularies or many exceptional pairs can still exceed the targets.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. Compared with the original, an audit of 1,320 similar notes
saved 669 ms. On 147 varied notes it took 4 ms longer, too little to notice.

## Independent measurements

I compared b29a5981a (original), 45d2a2a72 (lane) and the repaired auditor in the same synthetic vaults.
Each cell gives median seconds / maximum child RSS in decimal MB for fresh `beyin.py audit --json` processes.
RAPOR used Python 3.14 and seven runs. I used macOS Python 3.11.14 and three interleaved runs per version, five at 147.

| Fixture | Original | Lane | Repaired |
| --- | ---: | ---: | ---: |
| RAPOR, 1,500 mixed | 1.660 / 218.1 | 0.499 / 83.1 | — |
| Review, 1,320 garden logs | 0.987 / 195.9 | 0.309 / 74.2 | 0.318 / 74.7 |
| Review, 147 varied | 0.179 / 67.8 | 0.185 / 67.3 | 0.183 / 68.8 |
| Review, 1,160 varied | 0.374 / 72.5 | 0.291 / 72.5 | 0.289 / 72.6 |
| RAPOR, 20,000 mixed | — | 12.285 / 174.7 | — |
| Review, 20,047 garden logs | — | 3.131 / 226.1 | 3.085 / 227.0 |

My seed was 492813. Logs share a Turkish planting sentence, add 12–38 crop tags and repeat every 41st body.
The varied notes use rotating subjects. All fixtures include a private decoy, and public notes use BOM and CRLF.
At 1,320 the repaired audit used 62% less peak memory and ran 3.10× faster, close to RAPOR's 62% and 3.33×.
At 20,047 it counted 200,931,081 pairs and 488 findings. I avoided the original's unbounded pair set at this size.
The larger vocabulary makes the 227 MB peak worth flagging. The author's 174.7 MB is specific to that fixture.
Runtime varied across batches. The earlier 1,320-note comparison was 1.373 s original and 0.399 s lane.

## What I repaired

- Sparse indexes for timestamps and layouts replace a full-width bitset per rare key. With 24,000 distinct
  status dates, peak traced allocations inside the pair rules fell from 42.0 to 6.1 MB, excluding note storage.
- Distinct Yakala pages count as skips only after eligibility. A date bound orders ties when every partner is older.
- A supersedes reference needs a surviving path or stem to force checks. Ambiguous filenames still get individual checks.

| Repair fixture | Full evaluations at limit 5, lane → repaired | Default CLI median seconds, lane → repaired |
| --- | ---: | ---: |
| 320 distinct saved pages | 51,040 → 0 | 0.462 → 0.245 |
| 360 dated revisions with reversed filenames | 32,407 → 17 | 0.392 → 0.178 |
| 300 stale supersedes references | 44,850 → 7 | 0.409 → 0.174 |

## Verification and limits

RAPOR reported 400 matching reports. Its checked-in oracle shares the changed evaluator, so I also ran the original
module directly. Both versions matched it on 300 more reports from 60 library vaults, including targets and zero limits.
CLI output matched byte for byte across versions tested, even on switching back. Private decoys stayed hidden and note bytes stayed intact.
All four new regression tests failed on the lane. All 80 focused tests passed on Python 3.11.14 and 3.14.10.
I did not run Windows, an installer upgrade, or the full suite. Large limits and mixed layouts can still cost quadratic work.
On 2,740 identical layouts the repaired median rose from 0.420 to 0.444 s. Two layouts differing by one heading
still required 40,000 individual evaluations for 400 cards, although all 79,800 pairs were suppressed.

**Best next step** Group those cross-layout comparisons by shared headings and fields, using the 400 cards as the acceptance test.
