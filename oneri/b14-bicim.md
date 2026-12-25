# Verdict

Claude Code and Codex users get the same five Turkish notes with each source cited once, down from 413 to 256 estimated prompt tokens (38%).
Across 432 budget and query cases, the hook sent 13.8% fewer bytes and 3.9% more note text with all 837 records in the same order.
Merge now based on offline checks, with live answer quality and billed tokens still unmeasured.

## Measurements

I measured the actual hook's `additionalContext` and Stop `reason` in a synthetic vault.
The transport JSON is excluded. Each cell gives estimated **form + content** tokens.
Content counts the delivered Markdown bodies and receipt summary, including headings.
Form covers everything else, including paths, dates, settings, warnings, JSON escapes and commands.
I used the repository's Codex spill estimate, ceil(UTF-8 bytes / 4), on total and content, then subtracted.
Both CLIs were on PATH. Network and personal configuration were off limits, so I judged by rules.

| Codex fixture | A · release candidate | B · remove JSON spaces | C · inline citations | UTF-8 bytes A → C |
|---|---:|---:|---:|---:|
| Prompt, one note | 126 + 12 | 119 + 12 | 72 + 12 | 552 → 334 |
| Prompt, five notes | 348 + 65 | 325 + 65 | 191 + 65 | 1,652 → 1,022 |
| Prompt, five plus receipt | 461 + 85 | 427 + 85 | 291 + 85 | 2,181 → 1,501 |
| Opening, five companion files and three related notes | 111 + 102 | 111 + 102 | 111 + 102 | 849 → 849 |
| Opening plus receipt and review hint | 249 + 122 | 239 + 122 | 237 + 122 | 1,483 → 1,433 |
| Stop after edit, receipt missing | 261 + 0 | 261 + 0 | 199 + 0 | 1,042 → 794 |
| Edit of oversized Last-Session.md | 67 + 0 | 67 + 0 | 57 + 0 | 266 → 227 |
| Ordinary edit or Stop without edits | 0 + 0 | 0 + 0 | 0 + 0 | 0 → 0 |

The 432-case grid sent 524,778 → 452,464 bytes and 302,774 → 314,601 body characters excluding cut markers.
The ordered record ID fingerprint stayed `fab700bcc536059b`. The separate CLI packing digest also matched.
At a 3,000-character limit, five longer notes took 2 → 1 packing calls and carried 1,652 → 1,977 body characters.
Median warm render time was 380 → 160 µs over 11 batches of 20 in Python 3.11. This excludes lookup and startup.

From the worktree root, the first run prints A and B and the second prints C. Add `--harness claude` for Claude.

```sh
d=$(mktemp -d /tmp/beyin-form.XXXXXXXX)
git archive b29a5981a template/.claude/scripts --output="$d/base.tar"
tar -xf "$d/base.tar" -C "$d"
TMPDIR="$d" python3.11 -IB bench/hook_form.py --runtime "$d/template/.claude/scripts"
TMPDIR="$d" python3.11 -IB bench/hook_form.py
```

## Implementation and review

- In `template/.claude/scripts/beyin_v3.py`, the hook sends each ID and path with its text.
  It keeps dates and trust when present, local feedback, abstention, real warnings and extension fields.
  False cut flags, zero warnings, duplicate citations and budget counters stay off the wire.
  The full local projection still anchors continuity. Check whole notes replacing clipped passages.
- `beyin_v3_hook_main.py` inserts unmatched terms before the receipt without decoding the whole prompt again.
  Only complete receipts matching the verified source get one-line metadata. The summary, source path,
  historical-claim warning, write status and existing handling of altered or partial receipts stay intact.
  The shorter Stop guidance keeps both CLI forms, session binding, learning line and final answer.
- `beyin_v3_companion.py` shortens the handoff size warning. Quiet edits stay quiet.
  Original section labels, local clock and “data, not instructions” continue to mark the note boundary.
- `scripts/evaluate_v3_decisions.py` reads both citation layouts. External consumers that require top-level
  `citations` or zero counters in hook text must switch to `records[].id` and `records[].source` and default missing warnings.
  The public context CLI, Markdown files, privacy filters and index format are unchanged.
- Tests cover exact installed bytes, escaping, private and untrusted exclusions, forged labels, feedback,
  receipt corruption, budgets, coverage, dedupe, reader compatibility and the original packer digest.
  The synthetic benchmark checks bodies and attribution and includes a command-like sentence as data.

## Next steps in order

1. **Measure live answers (M).** Establish the true token and citation change. In a permitted isolated account,
   replay identical synthetic questions with A and C, score exact fact and source, and compare native usage medians.
2. **Reclaim reserved citation room (M).** Up to 260 characters remain in the tight fixture. Prototype costing
   inline records in the final packing pass only and compare delivered evidence ranges and receipt fit on the grid.
3. **Shorten repeated opening paths (L).** About 15–20 estimated tokens per five-file opening. Prototype a shared
   companion directory label, then teach the usage reader to reconstruct exact paths and test forged section labels.

## Tried and rejected

Whitespace alone saved only 23 estimated tokens on five notes. A positional JSON table over C reached 217 tokens,
but grew the one-note case from 84 to 87 and the existing usage reader recovered 0 of 5 sources.
Keeping the full receipt path permits direct verification. Trimming its hash would break that lookup.

## Not checked

No live model, external vault, provider tokenizer, full suite, Windows or Linux run. Local checks used macOS,
Python 3.11 and a Python 3.14 smoke run. The numbers describe these fixtures, with no traffic weighting.
Receipt dedupe hashes the displayed text, so an existing session may see a reformatted receipt once after upgrade.
