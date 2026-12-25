# Verdict

Yakala now saves shorter cards that give Hatırla users fewer unrelated results for searches like “köprü notu”.
Across 24 fixture searches, unrelated results fell from 90 to zero, the right card stayed first every time, and card bodies shrank 15.6%.
Merge the card changes now and keep the module split separate.

## What I measured

Compared `b29a5981a` with `658ef33e9` offline on Python 3.11. One warm-up and nine timed runs per version, fresh temporary vaults each time.
I saved the same six sources in four vaults. Two used explicit titles and reasons, two omitted both. Within each pair, one linked a knowledge note at completion.
These are overlapping failure counts in a balanced fixture set. They do not estimate frequency in real vaults.

| Ranked failure | Before / 24 | After / 24 | What the reader sees |
|---|---:|---:|---|
| Empty fields contribute searchable words | 18 | 0 | “not yok” and “bilgi notu yok” match unrelated topics |
| A source fact is absent from search previews before finishing | 16 | 16 | Article, video, post and PDF text stays in private `.ham`. The fact becomes searchable through the summary |
| Generic card title | 8 | 8 | URL, `rapor.pdf` or “Post by @ornek on X” in `baslik` |
| Same address or short selection twice before finishing | 6 | 2 | Repeated URL removed, short plain text can still be both title and quote |
| Processing advice disappears from the card | 4 | 4 | The mail thread reminder is in the command response only |

The tests supply the article lead about a bridge opening, Turkish YouTube transcript, short X post about completion criteria,
rescheduled meeting mail, one-page PDF with a text layer and plain text about context loss.
`bench/yakala_quality.py` uses fixtures from `v3_yakala_{test,web_source_test,pdf_warning_test}.py`. HTML and helper replies are local stand-ins.
Card writes, extraction logic, finishing, SQLite sync and Hatırla search are real. Each fixed one-line summary is a verbatim source fact.
All 24 retained the fact in the private untrusted raw block and finished summary, source URL, file link or original text, and capture time with offset.
Mail, files and plain text stayed private. Capture time does not establish publication time.

| Measure | Before | After |
|---|---:|---:|
| Finished fact queries returning the correct card and fact first | 24/24 | 24/24 |
| Separate topic + “notu” queries returning the correct card first | 24/24 | 24/24 |
| Other results in those 24 searches, six slots each | 90 | 0 |
| UTF-8 bytes of passages returned by those searches | 20,226 | 3,554 |
| Body bytes / whole Markdown card bytes | 4,240 / 12,100 | 3,578 / 11,438 |
| Hits on “not yok” / “bilgi notu” across four vaults | 12 / 18 | 0 / 0 |
| Median ms for 24 capture + process + finish cycles, excluding sync | 259.73 | 267.68 |
| Median ms for 24 topic + “notu” searches | 127.60 | 116.37 |

Saving took 3.1% longer on the repeat run. Shared-machine timings varied, so I would make no speed claim.

Run from the worktree root with Python 3.11–3.14. The optional argument selects only the baseline Yakala module.

```sh
d=$(mktemp -d /tmp/yk-quality.XXXXXXXX)
export HOME="$d" TMPDIR="$d" XDG_STATE_HOME="$d/state" BEYIN_V3_NO_SPAWN=1
git show b29a5981a:template/.claude/scripts/beyin_v3_yakala.py > "$d/beyin_v3_yakala.py"
python3.11 -I -B bench/yakala_quality.py "$d"
python3.11 -I -B bench/yakala_quality.py
for m in quality extra_links pano ekle_items standalone_cli; do
  python3.11 -B -m unittest discover -s tests -p "v3_yakala_${m}_test.py" || break
done
```

Across those five modules, 101 tests passed and seven Windows clipboard tests were skipped. Eight focused `YakalaUnitTest` cases also passed.
All five new tests failed against the baseline and passed on Python 3.11, 3.12, 3.13 and 3.14.

## Implementation and review

- `template/.claude/scripts/beyin_v3_yakala.py` omits empty reasons and missing-link prose. An empty finish updates status and time only.
- An untitled link starts with sections and keeps the full address under `Kaynak`. A real extracted title can add an H1.
  Review old cards with duplicated URL headings, hand-edited headings and long URLs. Consumers assuming every card has an H1 or `## Neden` must allow absence.
- A later capture or summary cannot supply a missing initial batch request. Review the shared section boundary with Web Clipper.
- No migration or change to indexing or permissions. Existing placeholders can still match. Literal user text resembling a placeholder survives.
- `tests/v3_yakala_quality_test.py` checks owner and internal retrieval, batch intent, literal text, reprocessing and sources.
  Popup and extra-link assertions now distinguish a missing reason from a real one. `docs/v3/YAKALA.md` explains the optional section.

## Next steps by value

1. **Earlier recall (M).** Up to 16/24 cards lack a visible fact before finishing. Start with an editable, user-written recall phrase in the existing Neden field. Measure retrieval before `bitti` with and without that phrase. Keep raw text local and unindexed.
2. **Recognizable names (S).** Eight generic titles remain. In Hatırla, preview the existing reason or selection beside a generic title only after owner eligibility checks. Test the title shown for untitled mail and files without copying text to metadata.
3. **Split the source (L).** Moving desktop and background-agent code leaves 252,029 of 834,877 bytes before wiring, a 69.8% reduction in the main file. First isolate shared locks, process launch, charset detection and the launcher path. Keep card I/O, extraction, CLI dispatch and busy states in core.
   - Baseline lines 3601–9931 hold desktop context, popup and listeners (299,072 B). Lines 10789–16039 hold the optional agent (283,776 B). Use lazy `beyin_v3_yakala_desktop.py` and `beyin_v3_yakala_agent.py` siblings.
   - `kur` copies one file on three platforms. Stage versioned siblings together before switching the launcher. Pass its path explicitly to child commands using `__file__`. Keep help, text capture, list, process and finish working with just the core. Test standalone, upgrade, rollback, Windows IPC and notice generation.
   - Adoption is unknown. Music identification (51,298 B) requires extra tools and upload consent for AudD. Batch dispatch (27,667 B) needs explicit selection. These are optional candidates inside the agent total. Keep permission checks on ordinary job load.
4. **Persistent scope (S).** All four mail selections lose the thread reminder. Start by rendering existing `yontem: secim` as “yalnız seçili metin” in the owner preview. No extra mail content needed.

## Tried and rejected

- Keeping the URL only in an H1 failed four same-page address cases including timestamps and fragments. Keeping the source line fixed them.
- Global stopwords would hide genuine Turkish notes. The regression fixture keeps a real “bilgi notu” discoverable. Copying raw text into searchable cards would cross the privacy boundary.
- No safe dead feature surfaced. Conservative AST name traversal from module initialization, `main` and the hook fallback `session_notice` reaches all 571 top-level definitions. This cannot prove runtime use.
- Six identical file helpers in `beyin_v3_files.py` and `_runtime_pin` in `beyin_v3_web.py` total 7,317 B of matching definitions. Removing these alone would break standalone use for little gain. The notice reader is generated. The two HTML parsers differ in form filtering and link extraction.

## Not checked

No live sources, real PDF or media tools, OCR, model-written knowledge notes, production usage, native Windows/Linux UI, full suite or actual module split. The six source examples repeat across four configurations.


# Second opinion of another lane

MERGE

Merge the repaired worktree. Rolling back the submitted version could erase part of a user's note.
New cards produce less clutter for some searches. Existing vaults can see no improvement at all.

## Independent check

I compared b29a5981a, the submitted 658ef33e9 and the repair on Python 3.11.14.
I used 18 distinct Turkish topics across six text selections, six mail selections and six local HTML fixtures.
The added prose ranged from 17 to 1,051 characters. Five cards had reasons and two summaries said “Aile notu”.
I ran capture, process, finish, SQLite sync and owner search. Each query had one target and six result slots.
I also reran the author's four six-card vaults and reproduced the reported counts and bytes.

| Measure | RAPOR before → lane, 24 queries | Mine before → lane → repaired, 18 queries |
|---|---:|---:|
| Other results for topic + “notu” | 90 → 0 | 90 → 34 → 34 |
| Correct card first for those queries | 24 → 24 | 18 → 17 → 17 |
| Returned passage bytes | 20,226 → 3,554 | 25,829 → 13,820 → 15,732 |
| Markdown body bytes | 4,240 → 3,578 | 7,883 → 6,794 → 7,354 |
| Whole card bytes | 12,100 → 11,438 | 14,274 → 13,185 → 13,745 |
| Median capture through finish, ms excluding sync | 260 → 268 | 110 → 107 → 101 |
| Median search batch, ms | 128 → 116 | 83 → 84 → 82 |

One warm-up and 12 timed runs per version, rotating all six orders. Timing ranges overlapped.
Passage bytes measure preview volume. I did not measure model tokens.

“Bisiklet notu” put a bus ticket first. The cycling email fell from first to third, then second after repair.
Removing just the two real “Aile notu” phrases restored 18/18 first and zero other hits in both new versions.
Topic alone and topic + “ne zaman” gave 18/18 first with no other hits throughout.
For topic + “notlarım”, other hits fell from 90 to zero. For topic + “neden”, they went from 90 to 85 to 90.
With 24 older finished cards already indexed, “notu” returned 90 other hits and 18/18 first in all versions.

## Repairs and checks

I wrote cards with each version and ran the actual older processor and batch preview against them.
Without the URL heading, title extraction replaced “# Kendi hesaplarım” inside a multiline reason.
Without the initial Neden heading, the older preview offered a later note as the original request.
I kept both headings and left missing values blank. Title extraction replaces only the generated URL heading.
I restored the original link and attachment formatting, updated the Turkish guide and corrected the tests.
Both rollback checks failed on the submission and passed after repair. All 75 focused tests passed.
Private mail and text stayed out of internal retrieval. A raw-only marker stayed out of owner search.
Upgrade and rollback preserved quoted text and privacy with a UTF-8 BOM and CRLF. Native Windows was untested.

## Remaining trade-off and next step

Untitled links can repeat their address. On the author's fixtures the repair saves 9.3% of body bytes,
versus 15.6% submitted, while keeping 24/24 first and zero unrelated “notu” results. Old cards are untouched.
Next, test ranking topic matches above “notu”-only matches in mixed-age vaults, preserving literal “bilgi notu” searches.
