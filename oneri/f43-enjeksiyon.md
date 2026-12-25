# Verdict

Claude Code and Codex now receive related notes, tasks and receipts as quotations at session start, preserving all 60 Turkish and English sample bodies exactly, up from 48.
Median Markdown formatting time fell from 113.8 to 22.3 µs per 60 notes, while quotes added two bytes per line and Unicode-heavy JSON took 3.5 µs longer per record.
I recommend merging the formatting change now, with the caveat that I used benign fixtures and did not test live models or resistance to attacks.

## Measurements

Compared `b29a5981a` with `6d84606c6` on macOS, Python 3.11.14. Run from the repository root.

```sh
base=$(mktemp -d /tmp/beyin-before.XXXXXX)
export HOME="$base" USERPROFILE="$base" TMPDIR="$base" BEYIN_V3_NO_SPAWN=1 PYTHONDONTWRITEBYTECODE=1
for f in beyin_v3.py beyin_v3_companion.py; do
  git show "b29a5981a:template/.claude/scripts/$f" > "$base/$f"
done
python3.11 -B bench/quoted_context.py "$base"
python3.11 -B bench/quoted_context.py
python3.11 -B tests/v3_quoted_context_test.py
```

| Work or result | Before | After |
|---|---:|---:|
| Lines starting with a Markdown quote | 12/204 | 204/204 |
| Bodies recovered exactly | 48/60 | 60/60 |
| Body bytes, UTF-8 | 3,647 | 4,055 |
| Warm body formatting, µs per 60 | 113.8 | 22.3 |
| First body with empty regex caches, plain / calendar emoji, µs | 1,303.5 / 11,379.2 | 0.4 / 0.5 |
| Single-line JSON with Unicode line separators in fields | 0/60 | 60/60 |
| Records recovered by JSON decoding | 60/60 | 60/60 |
| JSON bytes, UTF-8 | 25,262 | 26,742 |
| Warm JSON rendering, µs per 60 | 1,439.1 | 1,651.6 |

Medians of 15 repeats, 20 passes each when warm and one for empty caches. Cache clearing was outside the timer.
The clock measures formatting only. Both versions process 60 bodies with zero file reads in that step.
The original 12 quote markers were already in the notes. The old formatter changed the first bracket in 12 weekday labels.
JSON grew by 1,480 bytes on deliberately separator-heavy records and took about 3.5 µs more per record.

## Implementation and review

- `beyin_v3_companion.py` replaces header recognition and truncation inference with `quote_data`.
  It prefixes each source line before clipping, including blank lines, headings, links and code fences.
  Labels escape brackets and line breaks. Lookups and reports keep the actual path.
- `beyin_v3_hook_main.py` quotes both verified receipts and fallback summaries. Generated notices stay outside the quote.
  `beyin_v3_bridge.py` uses the same convention for the optional project summary and due tasks.
- `beyin_v3.py` escapes the three remaining Unicode line breaks in display JSON. Delivery tracking uses the same encoding.
  The hook repacks complete records against the client limit. A bilingual agenda previously lost 237 characters at
  the final Codex cut. It now fits in 9,994 UTF-8 bytes with the citation and closing JSON intact.
- Review tight budgets. Two bytes per line can displace text or a receipt. A changed Unicode mix can require
  a third render with a conservative character allowance. Stored Markdown, search ranking and visibility gates are unchanged.
- `docs/v3/DIS-ICERIK-GUVENLIGI.md` explains the display in Turkish. Companion identity and owner rules retain their layout.

The new test syncs 60 Markdown files plus private and untrusted controls into a temporary SQLite index.
It checks the strings inside Claude and Codex `additionalContext` and Antigravity `ephemeralMessage`.
Prompt tests use controlled records with titles, paths, task fields and Unicode separators.
The skill test checks that the preview marks names as data and omits body text. Explicit import copies the
skill unchanged to three client roots. Clients load those files separately from note recall.

## Verification

Across 13 modules, 154 tests passed and one opening test skipped a filename containing a line break.
That count includes `v3_quoted_context_test.py` above. I ran modules individually, limiting the longer hook,
bridge and deduplication modules to relevant cases to respect the process and time caps.

```sh
for m in companion_opening_framing companion_person_and_archive companion_routing_card task_due_priority \
         threads_parked speed_equal_answer pack_context companion_rebudget_bound companion_budget; do
  python3.11 -B "tests/v3_${m}_test.py"
done
python3.11 -B tests/v3_bridge_test.py -k project_context -k explicit_task_project_id -k default_budget_keeps \
  -k budget_cap_drops -k other_projects_due -k stale_superseded
python3.11 -B tests/v3_hook_test.py -k receipt_context_truncation -k undecodable_byte_in_receipt \
  -k receipt_read_failure -k restart_context -k session_start_receipt -k latest_receipt_follows \
  -k codex_claude_stdin_contexts_equal -k corrupt_receipt_never -k codex_annotation_search -k codex_ide_context_search
python3.11 -B tests/v3_context_dedupe_test.py -k single_line_display -k receipt_is_delivered \
  -k new_receipt_is_delivered -k receipt_returns_after -k client_guard_cut
```

## Next steps by value

1. **Measure answer quality on mixed-language notes (M).** Quantify any change in correct citations and task interpretation.
   Start with a reference answer and source ID for one question per fixture, then compare blinded outputs.
2. **Recover more text on dense pages (M).** Reduce the two-byte line cost where it displaces useful evidence.
   First count visible source characters and omitted receipts at 1,500, 5,000 and 9,500 characters on synthetic task lists.
3. **Measure client startup separately (S).** Establish how much of the cold formatting saving users feel.
   Start with 15 fresh local SessionStart processes on the same pre-synced synthetic vault, alternating versions.

## Tried and rejected

The old heading matcher rewrote legitimate bracketed text, required a Unicode table and needed the uncut record.
Keeping it and adding more phrases would preserve that cost. A closing fence also needs space reserved at every cut.
Line quotes require neither a closing marker nor a second copy of the note.

## Limits

I used benign fixtures in place of the requested attack notes and did not probe for bypasses.
Quoting communicates provenance. Tool permissions remain the client's responsibility.
No personal vault, network, live assistants, full suite, Windows or Linux host testing, or end-to-end speed claim.


# Second opinion of another lane

MERGE

I would merge the reviewed tree with the repairs below. The submitted lane could drop a whole result.
Users keep literal headings such as `[Keman provası]` and get intact citations. I found no reliable startup speedup.

## Independent measurements

Python 3.11.14, synthetic Markdown and SQLite only. I compared b29a5981a with 6d84606c6 and the repaired tree.
My 84 notes used 12 Turkish subjects, seven layouts and 294 lines, including variable-length lists and nested quotes.
Each note had its own project. I checked the actual Claude and Codex opening strings after removing one quote level.

| Measure | Author, before → lane | My run, before → lane |
|---|---|---|
| Exact bodies | 48 → 60 of 60 | 72 → 84 of 84 per client |
| Lines marked as quotes | 12 → 204 of 204 | 12 → 294 of 294 |
| UTF-8 body bytes | 3,647 → 4,055 | 5,962 → 6,550 (+9.9%) |
| Warm formatting, µs per batch | 113.8 → 22.3 per 60 | 173.7 → 31.0 per 84 |
| Single-line JSON with Unicode breaks | 0 → 60 of 60 | 0 → 84 of 84 |
| JSON bytes with those breaks | 25,262 → 26,742 | 29,952 → 30,936 |
| Warm JSON, µs per batch | 1,439.1 → 1,651.6 per 60 | 1,531.4 → 1,603.0 per 84 |

All 84 short JSON records decoded exactly in both versions. Ordinary JSON stayed at 29,760 bytes.
Fresh Claude SessionStart medians were 138.8 / 133.9 / 136.1 ms for baseline / lane / repaired, rotating order
over 15 runs each on the same synced vault. An earlier 12-pair run reversed direction (181.2 → 204.5 ms).
Neither private nor untrusted controls appeared. The old runtime reopened the same index and all 84 bodies were unchanged.

## Regressions reproduced and repaired

- In 300 Codex prompts with 2–5 greenhouse notes (seed 142, budget 9,500), the byte cut broke 109 baseline JSON envelopes.
  The lane broke zero but fell back to 2,500 characters 35 times. One more measured retry cut that to zero.
  Mean delivered bytes rose from 8,917 to 9,734 within 10,000. All 300 separate Claude cases also decoded.
- A 1,500-row column of three-digit weights separated by U+2028 lost its only citation at a 5,000-character limit.
  Accounting for escape expansion restored the citation and 2,008 source characters in the Codex prompt.
- At 1,500 characters a 300-row stock list kept 94 rows in all versions. The lane lost the entire receipt summary.
  The repair omits metadata first and keeps both summary lines. At 5,000 and 9,500 the full receipt still fits.
  A separate 60-reference receipt hit the earlier 1,200-character cap. It went from 35 paths and no summary
  to 34 paths and the complete summary. The source, status and truncation notices retain their places.
- Bracketed names broke usage attribution and inflated the project rule estimate from 440 to 450 characters.
  The report now decodes displayed labels and the diagnostic counts their actual width.
- Tests now render each client separately. I removed duplicate skill preview and copy checks while retaining recall isolation.
  All 57 focused tests passed, including five new regression tests and a stronger long-receipt check.

## Open

Quotes still cost two bytes per line. Token counts, Windows execution and live model behavior remain unmeasured.
Quoting marks provenance. These measurements establish no protection against model misinterpretation.
Dense lists can still displace later notes. The last-resort prompt budget remains conservative after two measured retries.

## Best next step

Run a blinded citation check on questions whose answer sits near the cut in a dense Turkish note at 1,500 characters.
