# Verdict

Claude Code and Codex users get clearer guidance on when to search, save or stay quiet, with 56% fewer words in the session instructions and 51% fewer in the main skill. In seven paired synthetic edits, skipping a redundant sync cut the median from 760 to 473 ms, and every edit was immediately searchable. Merge now, with live agent behavior still to be verified.

## Measured effect

Counts use whitespace-separated words, UTF-8 bytes and the project's Codex hook estimate, ceil(bytes / 4) per text. Turkish tokenizer counts and billing vary.
The baseline is b29a5981a. The benchmark installs synthetic vaults with workers and updates disabled.

| Text | Words before → after | Bytes before → after | Estimated tokens before → after | Delivery |
| --- | ---: | ---: | ---: | --- |
| AGENTS.md | 856 → 376 | 6,847 → 3,362 | 1,712 → 841 | Once per instruction load |
| CLAUDE.md import | 1 → 1 | 11 → 11 | 3 → 3 | Imports AGENTS.md on a fresh install |
| template/CLAUDE.md | 604 → 273 | 4,967 → 2,201 | 1,242 → 551 | Template-based setups only |
| beyin | 2,812 → 1,387 | 23,621 → 11,737 | 5,906 → 2,935 | On memory work |

An existing independent CLAUDE.md gets the same block as AGENTS.md. Imports and symlinks avoid duplicate blocks. Excluding the block removes its contribution.
One instruction file plus one main skill read fell from 30,468 to 15,099 bytes. The five descriptions alone fell from 554 to 218 estimated tokens.

### Skills and guides

The first number is the description on discovery, the second the whole file when selected, in estimated tokens. Clients that list only names skip descriptions. Mirrors under .agents, .claude and .kiro are alternative copies.

| V3 skill | Before | After | Open when |
| --- | ---: | ---: | --- |
| beyin | 111 / 5906 | 47 / 2935 | Recall, writing or meaningful completion |
| beyin-doktor | 90 / 2762 | 39 / 2717 | Health or troubleshooting |
| beyin-guncelle | 77 / 907 | 30 / 873 | Version, upgrade or rollback |
| beyin-kontrol | 99 / 1840 | 45 / 1788 | Explicit truth audit only |
| veri-cek | 177 / 3913 | 57 / 3793 | Explicit conversational import only |

Each `rehber` section costs one delivery per request, and multiple sections fit one call. These before and after counts include the heading.
- kapanis 1323 → 1335, gorev 832 → 827, bilgi 310 → 310, kisi 514 → 475, calisma-alani 1458 → 1155.
- tercihler 1219 → 1161, jev 548 → 506, kural 564 → 529, arsiv 374 → 326. Companion-off omits the last two and identity steps.

Other texts cost zero on a default V3 install. Same discovery / open convention, unchanged, measured with stock paths or a synthetic /vault.
- Legacy beyin-doktor 86 / 4407, Windows edition 86 / 5761, gecmis-import 95 / 7512.
- Optional beyin-yakala 94 / 1740, beyin-bagla 76 / 444, OpenBot beyin-v3 13 / 137 plus 119 for its workspace instruction block per load.
- Extras gorsel-tasarim 55 / 730, hivemind 124 / 3593, kapak-uretimi 178 / 3305, kulak-goz 148 / 3435.
- Extras ruya 89 / 2031, threejs-motoru 141 / 2577, video-motoru 118 / 2688, web-kopru 80 / 1131.

### Hook messages

Estimated tokens per delivery. Conditional messages can stack. Variable counts use a synthetic Claude session with a 24-character session key.
- Default SessionStart or identity recall carries 44 of framing plus sources. The measured opening was 510 → 510. A delivered normal prompt has 35 of framing. The one-note hit was 122 → 122, clean miss 0 → 0.
- Normal mode checks each turn, economical mode opens at session start, manual disables retrieval. The default Claude/Codex opening budget is 8,000 characters with no settings saved, ordinary turns 5,000. Diagnostics can still appear.
- Latest visible receipt adds a source header and up to 1,200 characters when it fits. Optional deduplication can suppress repeats. Compaction may add a 30-token label and the current card.
- Stop / deferred Claude reminder, once per relevant edit window, with the gate enabled and no opt-out. Missing receipt 261 / 221 → 226 / 186, lesson missing a note 119 / 79 → 98 / 58, unexplained no-learning 170 / 130 unchanged, bridge 279 / 239 unchanged. Deferred replaces Stop delivery.
- Hermes on each 15th attended turn 29 → 35. Clipped rules on opening 49 → 47. Over-limit handoff on opening or affected writes 67, parallel 97 for a 3,500-character file.
- On failure, state or worker refusal 57 or 58, pending sync about 33, degraded or failed sync 16 or 25, view or skill conflicts about 27 each.
- Conditional opening hints include gate off 24, review due 9, candidates 23, feedback 23, unlinked lesson 27, missing receipts 35 and timeout 32. The last three depend on prior activity and have suppression rules.
- OMP wraps delivered context with about 13 more. Pi and OMP attach opening context to the first prompt. Release, capture, scheduled, parallel-session, goal and optional trace notices depend on local state and have variable payloads.

### Reproduce

From this worktree with Python 3.11+ and a fresh scratch directory, run each command separately.

```sh
base=$(mktemp -d /tmp/beyin-context.XXXXXXXX)
git archive --format=tar --output="$base/before.tar" b29a5981a -- template scripts extras VERSION after-update.json
tar -xf "$base/before.tar" -C "$base"
python3 -B bench/instruction_cost.py --repo "$base"
python3 -B bench/instruction_cost.py --edits
```

The last command alternates order across seven pairs on one synthetic note. Timed work includes fresh CLI processes. Each edit is checked outside timing with `context --no-sync`.
- In the first Python 3.14 run, read/edit/sync took 850.5 ms at the median and read/edit took 520.1 ms. The repeat measured 759.7 → 472.8 ms, down 38%. Three calls → two, one fewer full sync per edit, 14/14 fresh reads in each run.
- The CLI itself is unchanged. The gain applies when an agent would have followed the old blanket sync instruction. An agent that already skipped it saves no call.

## Implementation and review

- `scripts/install_v3.py` now assembles whole paragraphs for identity, hook ownership and the receipt gate. Removed duplicated English policy, retired compiler history, repeated receipt instructions and edits by substring. Recorded the new default block digest for cross-machine updates.
- `template/CLAUDE.md` keeps the Windows V2 substitution boundaries. The normal V3 installer generates its own block. Check user text outside the markers, independent CLAUDE files, import handling, and opt-outs.
- The five `template/.agents/skills/*/SKILL.md` descriptions now route by intent. The two embedded copies match. The main skill and `beyin_v3_rehber.py` retain consent, private-source, conflict, backup and concurrent-card rules even if the detailed section is skipped.
- Removed the raw Markdown fallback after a search miss. Retry once within scope. Use the current hash for edits, and sync external changes only. Human recap keeps the audit on the filtered, index-only path even when stdout is piped.
- Fixed examples with missing workspace ID or OpenBot query, shell pipes in enum choices, and a literal off/on value. The guide now names all receipt clients. The parser test checks V3 examples without running updates or remote providers.
- In `template/.claude/scripts/`, `beyin_v3_hook_main.py` shortens Stop guidance, `beyin_v3_companion.py` uses the existing project folder, and `beyin_v3_hermes.py` makes JSON input explicit. No retrieval, access-control or write algorithm changed.
- The main risk is interpretation. A shorter Turkish instruction replaces duplicated bilingual prose. Check that English prompts still trigger the right skill and that a greeting never starts a write. An audit regression fixture withholds an actual generated view, verifies that the documented recap leaves it missing, then verifies that a full sync restores it.

## Verification

All 81 selected cases passed on Python 3.14.10 with isolated homes. All 23 instruction-block cases passed in short groups, including text budgets, imports, reinstall, update, rollback and preservation of user additions.
The private-search, external-content, skill-description, rehber, kontrol, veri-cek and released-block modules passed all 39 cases. The released-block tests cover digest recognition, rollback, and rejection of edits inside a managed block.
Another 19 focused cases passed across hook (6), Hermes (4), companion hygiene (2), hook ownership (2), companion (3), legacy layout (1) and user documentation (1). These include receipt suppression, parallel sessions, opt-out and private or untrusted source handling.
To repeat a module, run `PYTHONPATH=tests python3 -B -m unittest v3_rehber_test` with the matching module or individual test name. The largest hook modules were sampled only at the affected cases.

## Next steps in order of value

1. **M** Replay synthetic Turkish and English prompts on each client. Expect fewer accidental reads and receipts. Start with a greeting, private miss, scoped correction, conflicting edit and no-memory request, counting tool calls and checking saved files.
2. **S** Compare actual uncached input counts with these estimates. Expect a better client-specific budget. Start with paired synthetic captures using `scripts/measure_codex_context.py`.
3. **M** Reduce repeated workspace and closing instructions only if replay preserves consent and concurrent edits. Potential saving is a few hundred tokens per activation. Mark each duplicated sentence by risk before moving it.

## Rejected

- Cutting the second half of the old skill would remove consent and undo instructions. Kept these rules available without a guide lookup.
- Removing the repeated session identifier from Stop guidance conflicted with tests and clients expecting the receipt marker. Kept both forms.
- Client tokenizers and live model calls would violate the offline, standard-library constraints. No claim of measured answer quality or billing savings.

## Not checked

No full suite, personal vault, network, real coding client, global configuration, native Windows or Linux run. Legacy and extras were inventoried, not executed. Optional provider, updater and destructive examples were inspected without running them. Hook costs for dynamic content are examples, not universal limits.


# Second opinion of another lane

MERGE

This verdict includes the repairs in this worktree. The smaller instructions are a real gain.
An extra sync can cost a noticeable fraction of a second. People already skipping it save no call.

## Independent measurements

I installed b29a5981a and the lane in isolated synthetic vaults on Python 3.11.14.
The latest commit only added RAPOR.md. I reviewed both commits.

| Measure | Author | My repeat before repairs | After repairs |
| --- | --- | --- | --- |
| AGENTS.md words | 856 → 376 | 856 → 376 | 391 |
| Main skill words | 2,812 → 1,387 | 2,812 → 1,387 | 1,399 |
| One load of both, UTF-8 bytes | 30,468 → 15,099 | 30,468 → 15,099 | 15,197 |
| Five descriptions, estimated tokens | 554 → 218 | 554 → 218 | 219 |

The repaired pair saves 50.1% of the bytes. The token estimate rounds each byte count divided by four up.
This measures text delivered when both files are read. Billing and answer quality remain unknown.

| Median read/edit/sync → read/edit | Author | My repeat |
| --- | --- | --- |
| Seven alternating pairs on one installation | 759.7 → 472.8 ms (38%) | 704.4 → 588.3 ms (16%) |
| Immediately searchable with context --no-sync | 14/14 | 14/14 |

I changed a basil watering schedule among 173 notes, using fresh CLI processes and JSON on stdin.
Skipping sync won 6/7 pairs. The extra sync alone took a median 215.3 ms.
Across separate old and new installs, four pairs each gave 567 → 523 ms for a 402-byte pottery note
and 856 → 882 ms for an 8,227-byte bird count. All 16 edits were fresh and preserved BOM and CRLF.
The old skill already described automatic indexing twice. Only its blanket sync advice added a call.
The timings support removing that contradiction. They do not establish a general speedup.

## What I repaired and checked

- Restored single-note undo. The lane's example proposed both edited notes. The new plan selected only the requested one.
- Moved sync before edits to externally changed notes. Without that initial sync my two originals had no restorable revision.
- Made session opt-outs explicit even without AGENTS.md, narrowed the audit trigger to stored memory,
  and removed obsolete English string replacements. Added read-only search guidance to the installed block.
- Private notes stayed hidden in normal and list results, including after an external visibility change.
  Two stale edits were refused and preserved the other writer's text.
- Fixed a pre-existing conversion of CRLF to LF outside the managed block and loss of trailing Markdown spaces.
  The uninstall test had silently put CRLF back. It now checks the installer's output.
- Two offline upgrades preserved the surrounding bytes, including with companion and receipts off.
  Rollback restored all four instruction files, 30 skill copies and 172 notes byte for byte.
- All 54 focused tests passed on Python 3.11.14. No full suite or native Windows run.

## Open and next step

Mixed line endings can still normalize. Live Turkish and English routing, opt-out compliance and actual token use remain unmeasured.
Replay the same bilingual prompts on old and new clients, counting tool calls and inspecting changed files,
starting with a tagged opt-out followed by an untagged correction in the same session.
