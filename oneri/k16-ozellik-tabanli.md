b29a5981 test: the download that writes a new file is _download_release now

## REPORT

**Verdict.** The generated suite exposed three defects and the patch repairs all three, reducing failures from 299,825 to zero across one million seeded cases. Search recovered all ten synthetic notes written with styled capitals, compared with none before. The 150-line generator and shrinker runs 20,000 cases in 6.7 seconds by default.

### Measurements

Linux, Python 3.12.14, synthetic data only. Identical final test file and seeds on both revisions.

| Law | Cases | Before failures | After failures |
|---|---:|---:|---:|
| Header round trip and preservation | 150,000 | 99,939 | 0 |
| Private spelling and rewriting | 100,000 | 0 | 0 |
| Note edit locality | 250,000 | 0 | 0 |
| Passage coverage and offsets | 200,000 | 0 | 0 |
| Folding and Turkish suffixes | 250,000 | 199,886 | 0 |
| Masking and idempotence | 40,000 | 0 | 0 |
| SQLite receipt merge | 10,000 | 0 | 0 |
| **Total** | **1,000,000** | **299,825** | **0** |

The generator deliberately concentrates on difficult inputs. These percentages do not estimate real-world defect rates.

Repeat the full run with `BEYIN_LAW_SCALE=50 python3 -B tests/v3_generated_laws_test.py`. For the baseline, copy only the new test file into a clean checkout of `b29a5981`.

Repeat the short run with `python3 -B -m unittest discover -s tests -p v3_generated_laws_test.py`.

Full run took 239.456 seconds before and 314.554 seconds after, with concurrent workloads. Passing cases execute additional checks that failing cases never reach.

Additional verification:
- 684 existing tests across 15 related modules, zero failures, 11 skips.
- 80,640 additional YAML/JSON privacy cases varying key and value spellings independently, all remained private.
- All 1,114,112 individual Unicode code points checked for folding idempotence, 636 failures before, zero after.
- Ten synthetic notes containing mathematical bold capitals, ordinary Turkish queries found 0/10 before and 10/10 after.
- `git apply --check` succeeded in a clean worktree. Applied patch reproduced the original binary diff byte for byte.

### Implemented and risks

1. **JSON header preservation.** 49,971 failures. Preserve untouched top-level member spelling, repeated unknown names, nested formatting, numeric precision and escapes. Normalize privacy gates when required and verify the candidate against the canonical reading. Risk is extra parsing on writes. A small four-field JSON rewrite measured 14 µs before and 161 µs after.
2. **Header round trip.** 49,968 failures. Escape U+0085, U+2028 and U+2029 in serialized metadata so embedded `---` cannot terminate the header. Bodies remain untouched.
3. **Search folding.** 199,886 failures. Apply Unicode compatibility decomposition before case folding. Update the passage fingerprint so existing caches rebuild once. Risk is changed ranking for compatibility characters.
4. **Generated laws.** Deterministic seeds, greedy shrinking toward simpler choices, failure counts and reduced witnesses. Receipt tests use real files and SQLite, including repeated conflicting merges.

### Next steps, in order

1. **S — Faster JSON writes.** Expected gain around 0.1 ms per small rewrite. Profile reuse of the already parsed metadata and avoid the redundant canonical parse where equivalence can be established.
2. **M — Broader privacy proof.** Expected gain is coverage of interactions between duplicate aliases, tags and trust flags. Start by generating conflicting pairs and checking retrieval through both audiences.
3. **M — Stateful edit sequences.** Expected gain is detection of multi-edit and replay defects. Start with a reference string model and two sequential edits through `SyncEngine.note_edit`.

### Rejected

- External property-testing packages violate the standard-library constraint.
- Changing masking, receipt merging or suffix rules without a failing witness would add unnecessary product risk.
- Repeatedly applying the fold function would conceal the ordering defect and repeat work on every search.
- A million-case default would impose several minutes of waiting.

### Not checked

Windows, macOS and Python 3.11, 3.13 and 3.14 were not executed. The full repository suite was not run. Generated spelling coverage is finite, and the shrinker finds smaller witnesses without guaranteeing globally minimal ones. Header preservation retains the existing canonical fallback when a candidate cannot reproduce the intended reading.

## PATCH

