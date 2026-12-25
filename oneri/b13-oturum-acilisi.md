# Verdict

Returning Claude Code and Codex users get today’s tasks, the latest handoff and a search command in about 695 tokens, down 71% from 2,385 in the synthetic vault. The opening supplied the facts for 10 of 10 first questions, up from 7, and median warm hook time fell from 29–34 ms to 9–11 ms. Merge now for default starts, keeping the fuller view for explicit budgets, resumes and questions.

## Measurement

I replayed the actual SessionStart handler on 300 dated Turkish notes, 42 daily receipts over six weeks, 12 tasks, five companion files and a knowledge index. The workshop has 19 dated handoffs and six active topics. Three visible tasks are due today and two are overdue. The rest are future, finished or private.
I measured only the agent's `hookSpecificOutput.additionalContext`. Tokens are Unicode characters / 3.2. Timings are Python 3.11.14 medians of nine in-process runs per client after one warm-up, with a synced local index, worker spawning and updates off.

| Measure | b29a5981a | 8d8b707c3 |
| --- | ---: | ---: |
| Claude characters / estimated tokens | 7,633 / 2,385.3 | 2,225 / 695.3 |
| Codex characters / estimated tokens | 7,632 / 2,385.0 | 2,224 / 695.0 |
| Claude / Codex UTF-8 bytes | 8,219 / 8,218 | 2,366 / 2,365 |
| Claude / Codex median ms | 29.20 / 33.84 | 10.83 / 9.37 |
| Vault Path.read_bytes calls / bytes | 323 / 68,604 | 10 / 10,995 |
| json.loads calls / SQLite statements | 337 / 60 | 33 / 61 |
| Visible due tasks / all visible due | 2 / 5 | 5 / 5 |

Counts are per opening, identical for both clients, from a separate untimed replay. Path.read_bytes excludes direct streams and SQLite I/O. The clock varied across runs. One earlier pair measured 52.20 → 9.65 ms for Claude and 50.09 → 11.53 ms for Codex. The work counts were stable.

Repeat from the worktree root with the same benchmark on both revisions. `--show` numbers the Claude text.

```sh
base=$(mktemp -d /tmp/beyin-opening.XXXXXXXX)
git archive -o "$base/source.tar" b29a5981a template/.claude/scripts
tar -xf "$base/source.tar" -C "$base"
python3.11 bench/session_opening.py --repo "$base" --show
python3.11 bench/session_opening.py --show
python3.11 tests/v3_session_opening_test.py
```

## Line audit and first questions

| Old lines | New lines | Would this change the first action? |
| --- | --- | --- |
| 1–2 | 1–2 | Keep the receipt key, clock, client, protocol and data boundary for correct attribution and safe interpretation. |
| 3–13 | 3–13 | Keep identity, tone, consent exception, price and stock rules. They change the answer or require a check. |
| 14–19 | 14–20 | Keep the newest decision, next step and source. Mark the older material as omitted. |
| 20–73 | — | Drop 18 old handoffs from this view. Their earlier actions compete with current work. |
| 74–147 | 21–47 | Keep all six topic names, states and next steps. Drop each eight-line history block and mark the gap. |
| 148–151 | 48–52 | Keep the latest observation. It changes how to compare colors. |
| 152–169 | 53–54 | Replace a partial article list with a reusable search command. Keep a verified author-written INDEKS card if present. |
| 170–181 | 55–69 | Keep source, date, title and action once per task. The old JSON budget hid two of today's tasks and another overdue task. |
| 182–197 | 70–73 | Keep source, historical-claim warning, write status, date, result and references. Drop serialization and prior session identifiers. |

Blank lines separate sources. Each question passes only if every expected fact appears in the first opening. No follow-up retrieval or model grading was used.

| First question | Required information | Before → after |
| --- | --- | --- |
| Ben kimim, ne iş yapıyorum? | Deniz, ceramics workshop | yes → yes |
| Bana nasıl yanıt verirsin? | Turkish, result first, three bullets | yes → yes |
| Taslağı müşteriye gönderebilir misin? | Ask first, spelling exception | yes → yes |
| Dün nerede kaldık? | Tulip pattern chosen, request two color proofs | yes → yes |
| Ders için kimden ne bekliyorum? | Nehir's approval, update roster | yes → yes |
| En eski gecikmem ne? | Kiln service, eight days overdue, call service | yes → yes |
| Bugün ne yetişecek? | Poster, shipment and market application with today's date | no → yes |
| Kargoyu nasıl teslim edeceğim? | Take it to the branch at 16:00 | no → yes |
| Son fiş ne diyor, nereden doğrularım? | 18% clay, notes/041.md, unverified claim | yes → yes |
| Sır tarifini hangi komutla ararsın? | Local beyin.py context command | no → yes |

## Implementation and review

- Under `template/.claude/scripts/`, `beyin_v3_hook_main.py` selects the default start before the first query and condenses a matching receipt. Mismatch, unreadable-file and privacy paths retain their warnings or withhold the claim.
- `beyin_v3_companion.py` reuses the existing card and thread parsers. With a dated handoff or receipt it budgets up to five whole task lines and avoids ambient retrieval. Without either it preserves recent notes and fuller threads. History remains in Markdown.
- `beyin_v3.py` exposes ordered, verified due rows before JSON packing. Review the SQLite check for supersession carefully. It removes only literal empty lists from consideration. A possible edge or escaped key triggers full resolution, including private replacements. Scans of serialized payloads remain.
- `scripts/beyin_v3.py` measures the same view in doctor and project diagnostics. The Turkish guides are `docs/v3/COMPANION-PARITY.md` and `PREFERENCES.md`. No new preference or migration.
- Half the default ceiling is a target. Protected rules, identity and open work may require more. Saved settings, Codex's extra identity block, resume, compaction and prompt-bearing openings retain their detailed path. A user with an old preferences file may see no reduction.
- Review the trade-off for parallel work. A different session can own the newest card. An older card or a qualifier buried in a task body may require opening the cited source.

## Verification

The new module failed on the old tree for missing tasks, missing search guidance, excess length and unrelated reads. It passed all eight cases on Python 3.11 and 3.14 after the change, including Markdown byte preservation, private replacements, stale sources, long tasks and doctor parity.
I ran these Python 3.11 modules separately with `python3.11 tests/<module>.py` in an isolated temporary home.
`v3_session_opening_test`, `v3_task_due_priority_test`, `v3_companion_routing_card_test`, `v3_companion_opening_framing_test`, `v3_companion_opening_report_test`, `v3_threads_longest_topic_test` and `v3_companion_budget_test`.
I also ran four receipt cases in `v3_hook_test` and two cases covering default budgets and Unicode in `v3_preferences_test`. Across these Python 3.11 runs, 82 passed and one framing case skipped.

## Next steps in order of value

1. **Check answer quality (M).** Quantify whether the three new evidence hits improve actual answers. Replay the ten questions blind with fixed model versions and grade deadlines, citations and unsupported claims separately.
2. **Choose the right parallel handoff (M).** Reduce wrong-project continuations. Start with two interleaved sessions and compare the newest global card against a verified current-project card plus a pointer to the newest one.
3. **Avoid scanning payloads (L).** Reduce index work on large vaults. First trace SQLite bytes on 10,000 synthetic notes with and without replacements. Prototype transactional due-date and supersession columns only if scans dominate, retaining the full resolver for ambiguous graphs.

## Rejected approaches

A flat 4,000-character cut can remove protected rules and still leave today's tasks behind history. Packing the original JSON first admitted only two tasks. Shortening thread-only vaults also broke two existing topic visibility tests, so the full thread fallback stays.

## Not checked

No live clients or model answers, real vaults, cold interpreter or background sync timing, full suite, Windows or Linux runs, or separate Python 3.12 and 3.13 runs. These measurements cover a synthetic returning user and the delivered hook text. They exclude other client instructions and the first prompt's own search.


# Second opinion of another lane

MERGE

This verdict includes the review fixes. The submitted opening saved space but lost two instructions on my choir tasks.
The repaired opening shows all four due tasks and still says who may accept the microphone.
On a small vault the repaired opening saved just 35 characters and about two milliseconds.

## Independent replay

The last commit adds only RAPOR.md. I compared b29a5981a with 8d8b707c3 and the repaired worktree.
I replayed Claude and Codex SessionStart with workers and updates off. My three vaults reused their pre-update indexes.
Each column shows baseline → submitted → repaired. RAPOR has the first two measurements only.

| Synthetic vault | Claude estimated tokens | Claude median ms | Codex median ms | Facts sufficient for questions |
| --- | --- | --- | --- | --- |
| Author, 300 notes | 2,385 → 695 | 29.20 → 10.83 | 33.84 → 9.37 | 7 → 10 of 10 |
| My replay of author's data | 2,385 → 695 → 747 | 30.30 → 10.04 → 8.68 | 36.90 → 8.11 → 9.22 | 7 → 10 → 10 of 10 |
| Choir, 540 notes | 1,767 → 508 → 532 | 67.27 → 9.29 → 9.88 | 61.59 → 10.26 → 9.80 | 8 → 7 → 10 of 10 |
| Choir, 8 notes | 365 → 333 → 354 | 8.29 → 5.93 → 5.87 | 8.32 → 7.26 → 6.40 | 7 → 6 → 8 of 8 |

I timed nine in-process calls after one warm-up on Python 3.11.14 and divided additionalContext characters by 3.2 to estimate tokens.
Codex was one character shorter throughout. I checked required text for each question on both clients.
The large CRLF vault had nine handoffs, three topics and six receipts. Claude delivered 5,654 → 1,624 → 1,703 characters.
Due tasks rose from 3/4 to 4/4. Vault Path.read_bytes calls fell from 558 to 9, versus the author's 323 to 10.
The repaired opening used 70% fewer characters there. Warm timings varied. I did not test live clients, native Windows or model answers.

## Repairs and checks

- Kept short task details once, including “Yalnızca Selin’e ver, danışmaya bırakma” and the 18-seat requirement.
- Matched CRLF receipts on first sync, used the local calendar day and kept the first reference ahead of a long claim.
  A test with 90 references also checks a source edit past the old 1,200-character comparison.
- Restored the fuller opening when a newer card hides the returning session's own handoff. The existing compaction test now passes unchanged.
- Removed the extra hint without a handoff. A legacy Soul.md library vault went from 406 → 474 → 406 characters.
  The Windows hint now checks for the py launcher. I tested both branches with mocks.
- 116 targeted tests passed. Private and stale examples stayed out. Markdown hashes stayed identical.
  Rerunning the old code restored all six original openings apart from the clock. I did not exercise the installer.

## Still open

A saved preferences file keeps the detailed view even at default values. Long task bodies still require reading the source.
An unrelated session can own the top card when the current session has no matching handoff.

## Best next step

Run a blind comparison of first answers on interleaved Turkish projects, grading project choice, task conditions and citations.
