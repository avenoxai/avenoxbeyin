b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

**Shrink Jev and keep it optional, with local ranking as the priority.** On 124 synthetic Turkish questions, a small local ranking experiment put 106 manual targets first, against 110 for an ideal adviser, while retaining more correct notes in the first five. Jev still has meaningful potential for automatic context and evidence verification, but the measurements do not justify making an outside model part of every ordinary user's workflow.

## What I measured

I used the existing fictional `context_turkish` and `context_turkish_holdout` fixtures, totaling 180 notes and 124 questions. Each fixture was assigned a synthetic project so both retrieval paths could run.

The benchmark exercises the actual SQLite store, retrieval, eligibility, card construction, score application and packing. Only the provider transport is fake.

- **Local** uses the current product.
- **Weighted** applies the existing search benchmark's field-weighted scorer to the delivered records.
- **Current** promotes notes containing change language when the Turkish question asks for the latest decision. It preserves membership and otherwise preserves order.
- **Ideal** recognizes every labeled target presented to the adviser and rejects every other card.
- **Mediocre** deterministically flips approximately 20% of card labels, with a perfect topical gate. This is a stress scenario, not an estimate of a particular provider.

| Path and ranking | First correct /124 | Correct within five /124 | Median ms, patched |
|---|---:|---:|---:|
| Automatic local | 83 | 105 | 16.54 |
| Automatic weighted | 81 | 105 | 16.32 |
| Automatic current | **92** | 105 | 16.03 |
| Automatic ideal | 110 | 110 | 67.19 |
| Automatic mediocre | 45 | 82 | 68.81 |
| Manual local | 96 | 122 | 20.18 |
| Manual weighted | 88 | 122 | 20.79 |
| Manual current | **106** | 122 | 20.27 |
| Manual ideal | 110 | 110 | 120.02 |
| Manual mediocre | 37 | 81 | 118.61 |

**The ceiling matters.** Both adviser paths received the target on 110 questions. The remaining 14 target session notes under `daily/`, which the privacy policy excludes. Manual ideal scoring gained 26 first-place hits and lost 12 existing ones. Automatic ideal scoring gained 27 and lost none.

The local experiment recovered 9 automatic and 10 manual first-place hits without losing any on these fixtures. All gains came from the second corpus, whose examples informed the experiment. Independent validation is still needed.

The ideal adviser reduced delivered notes from 377 to 110 automatically and from 620 to 110 manually. Single-target labels cannot establish that all omitted background was useless.

**Actual patch performance.** Manual shadow mode went from 124.42 to 100.63 ms median across 124 questions, a 19.1% observed reduction. Unchanged paths also varied between runs, so the dependable improvement is one fewer complete search, from four to three. All measured retrieval counts stayed identical before and after.

Timings exclude real provider latency. Existing `JEV.md` measurements report roughly 313–375 ms for Google and 1.3 seconds median for TypeSafe from Istanbul. I did not repeat those live measurements.

Repeat from the patched checkout root:

```sh
git worktree add --detach ../jev-base FETCH_HEAD
(cd ../jev-base && python3 ../avenoxbeyin/tests/v3_jev_benchmark.py)
python3 tests/v3_jev_benchmark.py
python3 -m unittest discover -s tests -p 'v3_jev*_test.py'
(cd tests && python3 -m unittest v3_decision_quality_test v3_homepage_policy_test v3_rejected_matches_test v3_doctor_human_language_test)
```

## Settings and providers

- State `jev.json` defaults to `off`. `shadow` sends and may incur charges while preserving local output. `on` applies eligible scores. `status` reports configuration and recent activity.
- Features are `context`, `review`, `answer` enabled when activated, and `auto_context` separately disabled by default. `--enable` and `--disable` persist selections.
- Other settings include `provider`, `model`, `base_url`, `env_file`, `rubric_version`, provider-specific blocks, timeout 3 seconds, 32 candidates, 96 questions, 24,000 input characters and 3,600-second cache TTL. Maximum timeout is 10 seconds.
- `jev.disabled` stops the entire state and `BEYIN_JEV_DISABLE=1` stops inheriting processes. `jev-audit` separately controls local score and topical logging.
- Manual retrieval requires a project, considers 16 cards, uses 800-character excerpts, accepts up to three facets and splits into at most three packages. Admission requires score ≥1/2.
- Automatic context requires turn mode, a substantive prompt of at least 12 characters and sufficient remaining hook time. It sends up to eight cards with 600-character excerpts and 2,000 prompt characters, returning at most five notes within a nominal two-second budget.
- Standard topical/keep/rescue thresholds are 0.25/0.40/0.60. Google decision-1 uses 0.20/0.40/0.60 and decision-2 uses 0.30/0.40/0.70. Verification confidence is 0.80.

| Provider | Credentials and destination | Applied scores |
|---|---|---|
| TypeSafe | `TYPESAFE_API_KEY`, `TYPESAFE_BASE_URL` or saved URL, default api.typesafe.ai | Yes, including unmeasured models |
| Vercel | `VERCEL_API_KEY` and `VERCEL_BASE_URL`, legacy configurations retain TypeSafe credentials | Yes |
| OpenRouter | `OPENROUTER_API_KEY`, OpenRouter then pinned TypeSafe ZDR endpoint | Only measured returned Jev 1.14 checkpoint |
| Google | `GEMINI_API_KEY`, Google Decisions | Gemini decision-1 and decision-2 |
| OpenAI | `OPENAI_API_KEY`, OpenAI Decisions, default gpt-6-luna | Shadow |
| Anthropic | `ANTHROPIC_API_KEY`, Messages, default claude-sonnet-4-6 | Shadow |
| OpenAI-compatible | `OPENAI_COMPATIBLE_API_KEY`, explicit base URL and model | Shadow |
| Laya | Literal loopback server, optional `LAYA_API_KEY`, multilingual or English, default timeout 8 seconds | Shadow only |

## Privacy and failure boundaries

- Explicit provider choice controls routing. No automatic provider fallback. Remote HTTPS, restricted loopback HTTP and no redirects. OpenRouter's retention assurances depend on the outside companies.
- Private, disallowed, sensitive, session and policy-excluded sources stay out of adviser requests. `.beyin-remote.json` supports local-only files and folders, including homepage dependencies. Invalid policy prevents sending.
- Ordinary internal and companion notes can leave. Queries and claims receive pattern-based secret screening, which cannot recognize every sensitive statement.
- Review, memory and answer checks can send complete bounded source context, exact quotes and claims. Memory assessment can include four previous records. These operations cannot approve or write memory.
- Cache and call logs retain scores and operational metadata. Optional audit logs include source identifiers, query hashes and scores. Rüya has separate permissions.
- Missing credentials, invalid configuration, invalid endpoints, secret detection, budgets, timeouts, HTTP failures, malformed responses, changed sources or permissions, and unverified models prevent application or cause local fallback. Multi-package failure discards the combined ranking.
- Local-only status does not guarantee inclusion after reranking. The benchmark demonstrates this for session notes.

## Implemented and verified

- Removed `memory_review`, an obsolete scoring profile with no shipped caller. `jev-memory` uses the distinct `memory_assessment` path. Removed the redundant purpose allowlist and obsolete Laya mapping.
- Eliminated manual shadow mode's unused strict search. Provider eligibility, local output and post-request validation remain intact.
- Added the repeatable offline benchmark and a Turkish explanation of the session-note tradeoff.
- Both new regression tests failed against the original implementation. **436 Jev tests and 87 related tests passed.** `git diff --check` and `git apply --check` passed against a clean FETCH_HEAD worktree.
- Risk is limited to external code directly invoking the undocumented retired profile, which now receives `purpose_invalid`. No user notes, saved settings or supported commands are removed.

## Next steps, in order

1. **Validate Turkish change-aware ranking — M.** Potential gain of 9–10 first-place hits per 124 questions here, with no network wait. First freeze an independent set covering changed decisions, historical dates and misleading words such as “son”.
2. **Measure conditional adviser activation — M.** Potentially avoid most unnecessary requests. First measure how often ambiguous local results account for the 27 automatic oracle wins, preserving the existing privacy gates.
3. **Evaluate the manual local-only tradeoff — M.** Potential recovery of up to 12 lost targets here. First design a comparison that preserves already-delivered local evidence without widening any recipient's access.
4. **Reassess provider packaging — L.** Potentially reduce maintenance and installation surface. First measure actual opt-in demand and document a migration contract for shadow-only adapters.

I rejected shipping the tuned ranking immediately, removing reachable provider choices without usage evidence, weakening privacy to increase recall, and substituting generic field weighting, which regressed on both paths.

I did not check live providers, real user data, final generated-answer correctness, billing, installed ZIP upgrades, the entire repository suite, Windows, macOS, or Python versions other than Linux Python 3.12.14. The offline loopback tests emitted a broken-pipe diagnostic and a socket resource warning while passing.

# PATCH

