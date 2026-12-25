b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict**

Rüya is worth keeping as a local, evidence-backed memory review that users explicitly request. Its continuous two-reader research system has insufficient evidence of incremental value to justify recommending its setup and recurring costs to ordinary users. I implemented **Kısa Rüya**, a zero-model alternative whose four Python files total 1,409 lines, 9.8% of the existing production Python code.

## What exists

The checkout contains 67 Rüya files, 23,612 lines including tests and documentation, and 14,414 production Python lines. I inventoried the entire tree programmatically and examined the proposal, selection, permission, scheduling, delivery and evaluation paths in detail.

| Path | What it produces | What the user sees |
|---|---|---|
| Legacy summary | Selected Claude conversations, optional Jev scoring | Temporary summary, review note, per-project cursor |
| Manual weekly | Evidence inventory, proposals, task audit, decisions | JSON preview, review, accept/reject/defer history |
| Automatic weekly | Eight proposal kinds, confidence and dated references | Private REPORT.md, packet.json, sources.json, coverage.json |
| Monthly | Goal progress, delays, inactivity over 14 days, cross-project patterns, signals, up to five lessons, one recommendation | Strategic report with uncertainties and decision statistics |
| Research | Links, findings, passive skills, plan conflicts, rejected candidates and drafts | INCELEME.md, individual drafts, review queue |
| Delivery | Up to three current proposals per offer, review notices | Optional SessionStart context, decisions and outcome records |
| Center | Seven managed Markdown pages | Overview, pending, accepted, rejected, weekly, strategic, performance |

The queue also understands older dependency, repeat, transfer and outcome labels. Current research generates link, skill and finding candidates, with conflict derived during review.

## Cost

- Manual commands have zero built-in model calls. An agent performing the surrounding review can still consume substantial tokens.
- Weekly automation selects up to 48 note passages, 26,500 note characters and 30 audit rows. Its prompt ceiling is 82,000 characters. One model turn normally, two with structural repair.
- Monthly selects up to 64 passages and 57,500 note characters. Its prompt ceiling is 72,000 characters. One model turn.
- Both scheduled period jobs permit a second attempt after failure. A successful job is retained.
- Research opens two independent Codex sessions. Even a quiet successful cycle needs two turns. Production phase budgets are 5 independent, 4 review and 2 revision turns per reader, with extra finalization and parsing retries. The session guard caps completed turns at 16 per reader.
- Research allows 12 read/search tools per reader. Each model prompt is capped at 90,000 characters. Repeated context makes prompt-length sums an incomplete billing estimate.
- New research windows offer four cycles in the first seven days, then one every 48 hours if continuous. That is at least eight model turns in a fully exercised quiet first week.
- Codex connection and individual turn timeouts are three minutes each. The local embedding worker defaults to 30 minutes per request. Scheduled jobs have a three-hour ceiling. These are limits, not observed runtimes.
- Optional weekly Jev adds up to 32 requests, eight messages per batch, within 90 seconds. Research Jev separately scores three facets across selected anchors and batches. Legacy Jev can send one request per approved message.
- Configuration has 27 fields including ten consent switches. Full automation requires Windows scheduling, Codex authentication, model access, a pinned CLI digest, local identity filters, separate storage and optional client hooks.
- Research additionally requires approximately 296 MB of model files and four pinned third-party packages. Jev requires separate TypeSafe configuration and credentials. These fall outside the desired standard-library-only experience.
- The existing README reports historical single-user runs of approximately 222k and 270k agent tokens, with 11/13 and 14/15 accepted suggestions. It reports no measured Recall@5 improvement. Those observations concern the older workflow.

## Synthetic replay

Repeat from the repository root after applying the patch.

`python -I -B -X utf8 extras/ruya/auto/test_kisa.py`

Three temporary Markdown vaults, SQLite records, Claude JSONL transcripts, private-note canaries and scripted model responses. The replay exercises actual note selection, weekly validation, monthly strategy, research protocol and card eligibility. Research receives controlled evidence instead of running E5 and ranking.

| Vault | Weekly/monthly/research turns | Prompt characters | Existing processing → Kısa processing |
|---|---:|---:|---:|
| Release, conflicting channel and repeated instructions | 1 / 1 / 4 | 16,371 | 5.830 → 0.033 ms |
| Two projects with clock-related duplicate writes | 1 / 1 / 3 | 15,760 | 8.779 → 0.011 ms |
| Archive, completed task and three “Devam et” messages | 1 / 1 / 2 | 12,060 | 3.932 → 0.011 ms |
| **Total** | **15 → 0** | **44,191 → 0** | **18.541 → 0.055 ms** |

Median of eleven in-process repetitions on Python 3.12.14, after input preparation. Timings exclude startup, scanning, embedding, network and model latency. The old side executes three different review paths, so this is a workload comparison, not a claim of equivalent functionality.

44,191 prompt characters are roughly 11,048 tokens at an illustrative four characters per token. Actual Turkish tokenization, context replay, schemas and output tokens were unmeasured. At an assumed 20 seconds per sequential turn, the replay represents five minutes of model waiting avoided. No model was contacted.

## Proposal usefulness

I judged whether the evidence supports a concrete action that changes the next job. Scripted answers include intentional mistakes. These results characterize capabilities and failure modes, not model accuracy.

| Kind | Judgment |
|---|---|
| Rule | High. Two independent corrections about verification before signing justify a scoped rule. Kısa found it. |
| Stale / conflict | High. The release decision and plan disagree. Kısa identifies both locations without choosing a winner. |
| Learning | High for explicit decisions. The Turkish release-note preference deserves recording. Kısa found it. |
| Open | High when genuinely missing. The signature check deserves follow-up. The old archive move is already complete. Kısa asks about the discrepancy instead of proposing the move again. |
| Skill | High for repeated substantive requests and independent successes. The scripted weekly validator also accepted three “Devam et” messages. Kısa discarded those. |
| Link | High when it explains an actual shared failure. The two clock bugs deserve a common regression test. Kısa missed this. |
| Merge | Low here. Combining the browser and queue records would obscure their different contexts. Structural validation admitted the suggestion. |
| Finding | Low here. The generic clock finding added no action beyond the link. Research eligibility independently admitted both. |
| Monthly | The release delay and shared clock problem were useful. The archive closure was accurate. The automatic lesson remained uncertain because absence from knowledge was unverified. |

Ten weekly suggestions passed validation. I judged six actionable. Four research cards passed eligibility, including useful conflict and method evidence plus overlapping clock advice. Kısa recovered five actionable weekly leads, made one conservative archive check and missed the semantic connection. The fixtures are deliberately small and favor explicit evidence.

## Implemented and risk

- `kisa.py` is a 104-line CLI. It accepts explicitly selected Markdown through stdin and optionally one Claude project through the existing weekly reader.
- It asks Turkish questions with line numbers and UTC timestamps. No note bodies, message bodies, model calls, settings files, index writes, decisions or cursor movement.
- `python -I -B -X utf8 extras/ruya/kisa.py --enable --notes < secim.md`
- It reuses `weekly.py`, `ozet.py` and the extracted Markdown iterator in `task_audit.py`. The existing 3.37.0 package digest is preserved for upgrades.
- This is an additive prototype. Existing automation remains available. The 9.8% figure describes the proposed standalone code footprint, not a reduction in the checkout.
- Exact matching misses paraphrases and implicit decisions. Different environments can legitimately use different settings. Checking every selected unchecked task can be noisy. The user must select appropriate Markdown and inspect the referenced evidence.

## Verification and next steps

`PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s tests -p 'v3_*ruya*test.py'`

Clean baseline and clean applied patch both passed 98 outer tests with 11 skips, including nested Rüya suites. Four new tests passed independently on Python 3.12 and 3.13. The test-only patch failed against the original product. The exact 465-line diff passed `git apply --check` in a fresh detached worktree.

1. **M — Offer Kısa first.** Expected gain is zero provider setup and zero model waiting for routine reviews. Start by comparing actions retained per minute across twenty independently authored synthetic vaults.
2. **M — Add optional semantic escalation for unresolved questions.** Expected gain is recovery of cross-project connections with one bounded review. Start with the clock fixture and an unrelated clock-example control.
3. **M — Measure applied usefulness.** Expected gain is evidence for removing expensive paths. First report useful outcomes per 1,000 input tokens and per review minute, separated by proposal kind.
4. **L — Separate advanced research from the ordinary installation.** Expected gain is approximately 90% less Rüya Python code in the basic package. First establish migration and rollback tests for existing decisions and drafts.

I rejected deleting automation immediately, automatic note merging, replacing privacy checks with a small vault crawler, and using synthetic acceptances as evidence of real user benefit.

I did not verify live provider behavior, real token bills, E5 quality, Windows scheduling, macOS, Python 3.11/3.14 execution, production-scale vaults or improvements in downstream answers. An existing regression subprocess created bytecode directories that interfered with repeated upgrade tests. The final suite ran in a fresh checkout with child bytecode disabled.

# PATCH

