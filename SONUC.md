# Review for 3.37.0: #2428 to #2519 (46 pull requests)

Base: `claude/release-3-37-0-review-b8pa70` at 9feaea1f (older maint train; the newer one is not merged).
**10 merged, 36 to close** (3 of those give us an idea we took). #2447 is our own. Contributor commits are unchanged, each merged with `--no-ff`.

## Apply before the release (template/.claude, not applied; each applies alone and all together)
- **`patches/2446.patch` (important).** Without it #2446 is a regression: a value that holds `&lt;` or `&nbsp;` stays partly visible
  when its label has a hidden character, a decomposed letter or an escape. Such a text is now read both ways and both results are hidden.
- **`patches/2449.patch` (important).** Without it `-----BEGIN` followed by 20000 blanks keeps the filter busy for 26 s.
- `patches/2457.patch`: a quoted `"hooks":` key in a foreign plugin.yaml is reported. Small.

## Merged
| PR | Who meets it |
|---|---|
| #2428 | a deleted task id used again: refused before the file is written, not after |
| #2430 | a note moved to a private folder still stood in the history |
| #2432 #2446 #2449 | secrets in text copied from web pages, PDFs and chats (+ patches) |
| #2434 | the summary for an external web AI ignored the folders the user keeps out (+ commit) |
| #2438 | sqlite3: the value of an option was taken for the database |
| #2455 | agents on Windows that delete through `powershell -Command` (+ commit) |
| #2493 | proof check: sub-agent lines, Turkish text from a Mac, newest proof |
| #2513 | a key split over a link in the Rüya corpus |

## Our commits (extras/, tests/)
- (a) `kapi.py` reads code for powershell/pwsh from a pipe, `<<<` and a heredoc. (d) Its test runs on 3.11.
- (c) `git worktree remove --force` is free for a full path under /tmp. `DROP SCHEMA` and `TRUNCATE x` (#2475) stop only at the start of a
  statement for a database client, no longer in a search, an echo or a GRANT. `Remove-Item Env:X` is free.
- `web_kopru.py` also honours folders kept out only at the root; it uses the shared `path_excluded`. One merge conflict, two lines, kept both.
- The sqlite3 `-separator` part of (c) I could not reproduce: of 34560 combinations only real deletions outside /tmp are newly stopped.

## To close
- Idea taken: #2453 (worktree), #2457 (quoted key), #2475 (DROP SCHEMA, TRUNCATE).
- Already safe, tried or read: #2442 (first sync removes the row), #2471, #2485, #2511, #2440, #2444, #2519 (only a one-way hash, a session id and a time stay).
- Would harm: #2469 (a private companion file would show "0 rules"), #2487 (loses the trace), #2459 (linked chat folder loses its numbers).
- Junctions that only the user can make: #2479 #2481 #2483 #2495 #2497 #2499 #2501 #2503 #2517. The broad test may also hit OneDrive folders (not tried).
- Doubled HTTP headers that no browser sends: #2451 #2463 #2465 #2467.
- Own package, one-time migration, own folder: #2505 #2507 #2509 #2461.
- Spellings nobody writes: #2436 #2491 #2477 #2515. Long, for a limit the README names: #2473 #2489.
- No shared helper: the junction ones bring the same function nine times, but none is taken.

## Tests (Linux, 3.11 and 3.13)
- Modules of the changed code: secrets, guard, web-kopru, tasks, history, kanit, corpus, imports, ruya. After the last patch (2449) only
  the secret, guard and plugin.yaml modules ran again.
  All green except `v3_lazy_sync_import_test` (2 failures), which fails the same way here on the old base and on the current maint train.
- New tests also pass with the temporary folder behind a link, as on macOS.
- About 160000 made-up texts: nothing is visible that the base or the unpatched head hid.
- `v3_context_fill_test` and `v3_entry_utf8_test` miss `import tempfile` on this branch; the maint train has it already, so I left them.

## Second opinion
One independent subagent: no data loss, no deletion let through that the base stopped. It found the slow patterns and the GRANT and `Env:` stops, fixed above.
Left as they are, all rare:
- A line with two secrets glued together, the first with a no-break space: the second can stay visible. With plain spaces the base does the same.
- `Şifre:&nbsp;unutmayın` in pasted HTML can be masked, like its plain form can.
- `git worktree remove --force ../x` asks, also with a relative path below /tmp: git may match that name elsewhere.
- PowerShell deletion of a temporary file asks (README says so); `powershell "del x"` without `-Command` is not seen, as before.
- `web_kopru.py` stops with an error while index.json is broken. `knowledge/index.md` still names excluded notes, as before.

## Not checked
- Real Windows, macOS, PowerShell, databases, Python 3.12 and 3.14; the full suite; `v3_update_test` and `v3_kapi_test`.
- The Windows statements in the junction replies come from reading the code, not from a run.
