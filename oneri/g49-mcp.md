# Verdict

Beyin users get four local MCP tools and setup guides for five assistants, with an estimated 36 tokens for all four tool descriptions.
Deferring imports cut median discovery time by 44–46% and file opens from 104 to 18, though the first search was slower in one run.
I recommend merging it as an optional feature now, with live client compatibility still to verify.

## Measurement

The repository had MCP configuration detection and a manual Web AI summary bridge, but no Beyin stdio server.
The timing control is the same new server with its Beyin imports moved ahead of discovery.
From the repository root, run the following commands individually.

```sh
TMPDIR=/tmp python3.11 -I -B tests/v3_extras_mcp_test.py
TMPDIR=/tmp python3.11 -I extras/mcp/client.py --bench
```

The client first exercises all four tools over real pipes in a temporary vault.
Then it alternates 21 fresh processes per mode, one child at a time, with two synthetic notes.
Times start before spawning Python. Ready includes initialization and parsing the tool list.
First search includes startup and parsing the answer to “deniz feneri”.
An untimed Python audit hook counts open events and SQLite connections during discovery.

| Python 3.11, shared machine | Eager control | Lazy server |
| --- | ---: | ---: |
| Ready, median, run 1 | 111.83 ms | 60.61 ms |
| Ready, median, run 2 | 192.92 ms | 107.65 ms |
| Launch through first search, median, run 1 | 200.83 ms | 381.16 ms |
| Launch through first search, median, run 2 | 323.48 ms | 320.29 ms |
| Discovery open events, both runs | 104 | 18 |
| Discovery SQLite connections, both runs | 0 | 0 |

Both runs used the same command. Discovery improved in both, while end-to-end first search did not improve consistently.

The descriptions measure 27, 33, 43 and 33 UTF-8 bytes in tool order, 136 total.
The [repository convention](template/.claude/scripts/beyin_v3_companion.py#L271) of rounding bytes / 4 up per description gives 36 estimated tokens.
The compact tools array including schemas and annotations is 1,189 bytes, about 298 tokens.
The first draft used 172 description bytes and about 45 tokens. These estimates exclude client wrappers.

All 11 tests in the module passed individually on Python 3.11, 3.12, 3.13 and 3.14.
To repeat, substitute each minor version in the first command.

## Implementation and review

- `extras/mcp/server.py` implements newline-delimited JSON-RPC on stdio, with [legacy initialization](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) and [per-request discovery](https://modelcontextprotocol.io/specification/2026-07-28/server/discover). No socket, API key or third-party package.
- `extras/mcp/brain.py` opens the existing vault-bound index. Search returns five excerpts, read pages a body by ID, and today lists up to ten overdue or due tasks and notes dated today. Daily logs and raw receipts stay out.
- Review the use of internal retrieval methods, especially the full supersession set, final source verification, indexed visibility, current path exclusions, remote sharing policy and whole-text secret check before clipping. A guessed hidden ID and a missing ID get the same response.
- `remember` uses the core locked note creator with a new filename, internal visibility and secret refusal. Each accepted call creates a note. Client approval matters because tool annotations cannot enforce consent.
- `extras/mcp/client.py` provides the smoke test and benchmark. `tests/v3_extras_mcp_test.py` covers protocol errors, privacy changes, foreign state, Turkish text, pagination and all five JSON examples.
- [Turkish setup](extras/mcp/README.md) links the official docs for each client. The top-level README links the guide. ChatGPT Desktop requires a local plugin in a supported local thread. No automatic installation or hook changes.

## Next steps in order of value

1. **S** — Check real client compatibility. Start with the ChatGPT Desktop personal marketplace example and verify the four calls and write approval on a disposable vault. Repeat on the other four clients to catch discovery or permission differences.
2. **M** — Reduce first-search waiting. Profile the imports deferred until the first tool on an idle machine and isolate the remote policy helpers from provider transport imports. Repeat the paired timings before changing the load point.
3. **M** — Reduce read cost on large vaults. Measure decoded rows for one ID on a synthetic 10,000-note index. Add a core lookup that can skip full decoding only when no supersession or homepage dependency needs it.

## Tried and rejected

Eager import paid for the full backend on every connection. Lazy loading helps discovery but moves work to the first tool.
Limiting search to 32 candidates before remote filtering lost the only visible match behind 35 local-only notes. The test now verifies that filtering precedes the output cap.
Direct file reads by caller-supplied path would skip the index's privacy and freshness rules.

## Not checked

No live desktop apps, Windows or Linux runs, personal vaults, provider tokenizers or full suite.
Timing used a shared machine and a tiny synthetic vault. The label estimates cannot predict exact provider billing.
Read tools use the last sync. Manually edited Markdown needs a sync to appear, and a missing local runtime pin needs a working installation.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The original exposed restricted notes.
The reason to ship the optional server is access to the four tools. I found no
reliable reduction in the wait for a first answer.

## Independent measurement

Median milliseconds from launch, eager → lazy. Both modes use the new server.

| Run | Notes | Pairs | Tools listed | First search parsed |
| --- | ---: | ---: | ---: | ---: |
| Author 1 | 2 | 21 | 111.83 → 60.61 | 200.83 → 381.16 |
| Author 2 | 2 | 21 | 192.92 → 107.65 | 323.48 → 320.29 |
| Mine before repairs | 128 | 15 | 51.05 → 17.56 | 92.54 → 90.14 |
| Mine before repairs | 1,200 | 11 | 58.02 → 20.45 | 179.09 → 158.10 |
| Mine after repairs | 128 | 21 | 50.95 → 17.03 | 95.24 → 92.81 |
| Mine after repairs | 1,200 | 15 | 51.07 → 16.52 | 159.63 → 157.26 |

My separate stdio driver alternated fresh Python 3.11.14 processes on macOS.
It asked “çömlek fırını ne zaman gelecek?” among varied Turkish household notes.
Each search returned the one visible match and withheld its private twin.
After repairs lazy discovery won 36/36 pairs, saving about 34 ms by the medians.
First search won only 16/36. Within pairs its median time rose 0.16 and 7.15 ms.
Users who immediately search are unlikely to notice a gain.
Both reviews counted 104 → 18 discovery opens and zero SQLite connections.
I confirmed 136 description bytes and 1,189 bytes with schemas and annotations.
The author's 36 and 298 token estimates use a byte heuristic. Billing is unknown.

## Repairs and checks

- A blank line before frontmatter exposed even `özel: evet` after normal sync.
  With imported rows missing flags, four restricted records also appeared alongside
  one visible record. The reader now checks source headers and homepage dependencies.
  Only the visible control survived each regression test.
- A pasted private header with a UTF-8 BOM became internal note text. Merge markers
  caused an error after a file appeared. Both now fail before writing, with zero files added.
- Clarified sync side effects in Turkish. Replaced a mock counting rows after the
  full index scan with a check of the actual answer. All 13 focused MCP tests passed.
- In a synthetic two-table index without signatures, reads left SQLite byte-identical.
  Saving preserved all four original files. A 16,000-character Turkish note with CRLF
  and emoji round-tripped across three pages. A missing final LF is added by the core.

## Open

Header checks cost an extra bounded read per eligible source. Reading one ID still
decodes the index. A hand-built row missing the required `facts` field broke search.
I did not run a real release rollback, Windows or desktop clients. Client approval
and the five installation examples remain unverified in use.

## Best next step

Run the documented ChatGPT Desktop setup on Windows with a disposable Turkish vault.
Verify that declining a save creates no file and approving it creates exactly one.
