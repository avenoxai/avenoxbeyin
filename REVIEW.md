# Review for 3.35.0

Base: `maint/taban-20261225b` (`a0f2ee1c`). Every contributor test fails on the base and passes after the merge. The changed test modules ran on Python 3.11 and 3.13.

| PR | Decision | Reason | Proof |
| --- | --- | --- | --- |
| #1958 | take | `remove` and `add` now read a stored folder as the scope reader does | `projects/elle/` and `projects\elle\` fail on the base; case, NFD, nested and refused entries tried |
| #1972 | take with a correction | the heading said records for days; our newer test pinned the old wording and broke | that test fails with the PR alone and passes with the new wording |
| #1981 | take with a correction | the short slice now holds the query words; the PR's fixed 75 character window could lose an answer the base delivered | 400 random notes: slices with no query word 70 before, 0 now, none worse; our test fails without the wider window |
| #1983 | take | a decomposed letter no longer splits a word | 40,000 NFC snippets identical to the base; ordinary long notes take the same time |
| #1985 | take with a correction | frontmatter stays as written; a text with a BOM or a no-break space before `---` could become live frontmatter, even `visibility: public` | real replay of the queue; our test fails without the guard |
| #1989 | take | the page says when the list is cut | 35 receipts, also with private and deleted sources: the sentence stays true |
| #1991 | take with a correction | subfolders are listed; `.git`, `.github` and `node_modules` of a cloned collection were listed too | our test fails without the skip; private notes, exclusions and links still hold |
| #1993 | take | BOM in `jev.json`, `env_file` and the panel | config, key and `set_mode` tried with a made-up key |
| #2006 | take with a correction | found a real, long unseen cost; side requests and empty counters gave false jumps, and the text misled about "most" and the cause | our tests fail without the change; 50,000 requests add about 0.1 s |
| #2030 | take with a correction | BOM in the three Jev `--file` inputs; `chat-trace --file` from outside the vault had the same hole and wrote the BOM into the note | installed vault test, fails without the change |

## For the release owner

- `9ffbbe96` is not on GitHub, so it could not be compared with #1993. Both change the `jev.json` read in `_supplied`; if the lines differ, expect a small conflict there. #1993 also covers `env_file` and the panel, so it is still needed.
- #1993: a saved `mode: on` that a BOM kept unread becomes active after the update. The reply to #1992 says so.
- #2006: the independent reviewer would still leave this line out, because it gives an ordinary user little to act on. It was taken because the panel is optional, the line appears only on a jump of 100,000 tokens, and the contributor measured a real saving. To drop it, revert the merge and its two corrections.

## Known limits left as they are

- #1985: a note with CRLF frontmatter gets its new body with LF. With the secret filter on, an update of a note whose frontmatter comment holds a secret is now refused instead of silently dropping the comment.
- #1958: `remove` deletes every spelling of the folder but its result names only the first.
- #1991: a `README.md` in a visible subfolder is listed, as on the first level. About 1,000 nested folders raise a `RecursionError`.
- #2006: three or more side requests in a row can still look like a jump, and growth right after a compaction can be missed.

## Tests

- Full offline suite, Python 3.13, on the final code (`8b822b94`): 530 modules, 528 passed, 2 failed. Both fail in the same way on the untouched base in this container, twice out of two runs: `v3_extras_kapak_codex_sandbox_test` (a signal while the run winds down) and `v3_uninstall_user_text_test` (uninstall plans under the lock). They are not caused by these pull requests, but they were not investigated.
- `scripts/evaluate_v3.py` passed.

## Not checked

- Windows and macOS: everything ran on Linux. BOM, CRLF and NFD were made as bytes, not with PowerShell or a Mac.
- The full suite on Python 3.11 and 3.14. On 3.11 only the changed test modules ran.
- The web pages in a real browser; #1989 ran in Node only.
- The Codex and Antigravity clients, an upgrade from 3.34.0 and a rollback.
- The prompt hook was not timed as a process. No file under `template/.claude/hooks` changed, and the search functions were timed alone.
- How often side requests or empty counters occur in real transcripts (#2006).
