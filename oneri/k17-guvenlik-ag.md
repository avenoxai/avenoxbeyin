b29a5981 test: the download that writes a new file is _download_release now

# REPORT

## Verdict

The web view and ingest service now share one bounded HTTP implementation, removing 141 lines of production code. Six idle browser connections previously started six workers and now start zero, while the web session cookie stays off both public assets. All 184 selected tests passed on each supported Python minor version on Linux, with the limitations below.

## Measurements

| Synthetic measurement | Before | After |
|---|---:|---:|
| Workers started for six browser preconnections | 6 | 0 |
| Workers started after fetching one stylesheet | 6 | 1 |
| Public assets receiving the session cookie | 2/2 | 0/2 |
| Ingest health and capture responses with `no-store` | 0/2 | 2/2 |
| Turkish capture preserved byte-for-byte, 140,006 bytes | Yes | Yes |
| Production lines added / removed | — | 339 / 480 |

Reproduce the comparison from the patched checkout with these commands.

```bash
git worktree add --detach ../beyin-before FETCH_HEAD
cp tests/v3_local_http_test.py ../beyin-before/tests/
(cd ../beyin-before && python3 -B -m unittest -k browser_pre -k cookie_jar -k capture_receipt tests.v3_local_http_test)
python3 -B -m unittest tests.v3_local_http_test
git diff --numstat FETCH_HEAD -- template/.claude/scripts
```

The three baseline measurements reproduced four failing assertions. All four new tests pass after the change.

| CPython | Selected tests | Result |
|---|---:|---|
| 3.11.18 | 184 | PASS |
| 3.12.14 | 184 | PASS |
| 3.13.5 | 184 | PASS |
| 3.14.10 | 184 | PASS |

The selection covered synthetic captures, privacy and visibility, task writes, launcher files, lifecycle, browser-side JavaScript, installation, release packaging, usage metrics and bridge exports.

The exact patch passed `git apply --check --whitespace=error` in a clean worktree at `FETCH_HEAD`. I applied it there, compared the resulting diff byte-for-byte and reran these 37 tests successfully.

```bash
python3 -B -m unittest tests.v3_local_http_test tests.v3_stdlib_imports_test tests.v3_web_test.WebPrivacyTest tests.v3_web_test.WebWriteTest tests.v3_web_test.WebReviewNavigationTest
```

## Implementation and risk

- `beyin_v3_http.py` owns connection admission, header collection, request deadlines, bounded body reading and standard response headers.
- Web retains its 10-second request budget and serialized CLI operations. I chose 32 concurrent connections, matching the optional usage panel. A busy response preserves the running-server record.
- Ingest retains its existing connection budgets, authentication, capture format and append-only file creation.
- Both handlers require one explicit byte count for POST. Transfer coding is unsupported. Existing native clients using conventional HTTP requests remain compatible.
- Browser sessions use a random application path per server start. Cookies remain HttpOnly and SameSite=Strict. Reopening requires `web ac`.
- Path scoping reduces incidental cookie delivery. It cannot provide complete isolation between local processes. The Turkish guide explains this limitation.
- No changes to note eligibility, indexing, trust classification or capture serialization.

## Intended product interfaces

| Component | Supported caller and operation |
|---|---|
| Web view | Local browser session reads eligible tasks, search results, receipts, inventory, reviews and memory summaries. |
| Web editing | Authenticated browser requests invoke existing CLI task creation, status updates, synchronization and compaction. Read-only mode disables these operations. |
| Web launcher and status | The local CLI manages startup, reopening, status and shutdown. The private redirect file carries a single-use launch link. |
| Ingest | Native capture clients submit text or structured notes. Configured network access requires a bearer token. Health reports service readiness. Captures become untrusted inbox notes. |
| Usage panel | Separate local browser session reads usage and Jev statistics. Refresh updates its external SQLite store. |
| Web bridge | Offline commands validate configuration, export filtered Markdown and parse returned notes into untrusted data. It opens no HTTP listener. |
| Three.js preview | Optional project preview serves scene assets locally. |
| Yakala helpers | Temporary authenticated gateways support approved helper downloads, independently of the vault web view. |

## Next steps, in priority order

1. **M — Windows and macOS compatibility.** Gain confidence in selector, shutdown and socket behavior. First run the 37-test command above on both systems.
2. **M — Shared-computer ingest onboarding.** Reduce accidental use of tokenless capture on shared machines. First add a documented token-file startup example for local-only users.
3. **M — Browser integration measurement.** Verify the complete launch-to-task workflow in real browser engines. First exercise a synthetic read-only vault through a normal launch link.
4. **L — Optional package distribution.** Extend shared HTTP behavior to standalone extras without losing independent installation. First define how a shared module is included when copying an optional package.

## Rejected

- Importing core HTTP code directly from standalone extras would break their existing distribution contract.
- Mandatory authentication for every existing local capture client would break documented workflows.
- A third-party HTTP framework would violate the standard-library requirement.

## Not checked

I did not conduct attacks, vulnerability discovery, credential testing or offensive reconnaissance. The interface summary describes intended product behavior. I did not run the complete repository suite, real-browser interaction, physical phones, LAN experiments, Windows or macOS. The worker measurements establish resource savings, without claiming an unmeasured latency improvement.

# PATCH

