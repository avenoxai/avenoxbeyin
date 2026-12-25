# Review for 3.37.0: #2285 to #2423 (40 pull requests)

Base: `claude/release-3-37-0-review-pqmko6` at 89447c60. **16 merged, 24 to close.** All 40 merge cleanly.
Every merged one has a test that fails on the base. Replies: `replies/<n>.md`, `replies/issue-<n>.md` (#2404 has no issue of its own).

## Apply before the release
- **`patches/2303.patch` (important).** Without it #2303 is a regression: earlier releases could leave one topic
  twice in Threads.md (NFC and NFD, they look the same). Every step for it would then be refused, and the other
  Threads steps of that checkpoint too. The patch lets the exact heading win, as before.

## Merged
| PR | Who meets it |
|---|---|
| #2285 | an agent left a cherry-pick or revert half done before a sync (+ patch) |
| #2287 | no branch checked out: the advised git command could not work (+ patch) |
| #2289 #2291 #2303 | Turkish text pasted on a Mac: open topics not counted, not shown, opened twice |
| #2301 | the same for a heading Beyin writes itself; rare, two small comparisons |
| #2299 | a hook in a foreign skill's plugin.yaml with a BOM was not reported |
| #2313 | a hook line carried between two computers with `--vault "~/kasa"` |
| #2359 #2363 | Windows antivirus holds the file for a moment (tests repaired for Linux/macOS; #2363 + patch) |
| #2387 | `CLAUDE_CONFIG_DIR` with `~`: the web view now looks where chat backfill and the usage panel look |
| #2404 | real copies dropped out of the audit's first 20 findings |
| #2319 #2321 #2361 #2419 | BOM in files Beyin writes itself; one word each. The replies to #2321 and #2419 ask for no more of these |

## To close
- Links inside Beyin's own state or settings folder, no threat: #2335 #2337 #2339 #2347 #2349 #2351 #2365 #2367.
- A link is already refused there, only a broken one differs: #2305 #2307 #2309 #2311.
- Would stop something that works today: #2369 (linked hooks.json), #2423 (link inside the vault; private notes are refused already, tried).
- `~` never arrives there: #2385 #2408. #2383 is covered by #2313.
- Cannot happen for a user: #2389 (the CLI already sets UTF-8), #2417 (Python's stderr escapes by itself, tried),
  #2399 (Python passes a full path, tried), #2397 (fields are always text), #2406 (file is checked just before).
- #2381: the link checks have no threat. The BOM half does not help alone: the installer stops one step later (tried).
- #2403: correct, but `_portalock.py` is V2 code that V3 no longer calls (docs/v3/MIGRATION.md).

## Only a patch (all under template/.claude, not applied)
- `2303.patch`: see above.
- `2287.patch`: no "checkout a branch" advice while a rebase is stopped on a conflict.
- `2285.patch`: one recovery line naming git cherry-pick and git revert; the rebase and merge commands fail there.
- `2363.patch`: use the shared `_retry_sharing` instead of one more loop.
- From the last round: 2185, 2217, 2233, 2265. All eight apply together in number order.

## Tests
- Merged result: 114 affected test modules on 3.11 and 3.13, 3504 test runs, 54 skipped, no failure.
- With all eight patches: devices, hatirla, checkpoint, threads and openbot modules pass on both.
- 2303.patch against the base with 2500 made-up files: same writes wherever the exact heading exists, no line lost.
- Independent breaker: 36000 made-up Threads files, no lost, doubled or misplaced line, no private text shown, no closed
  topic reopened. It found the #2303 regression and the #2285 recovery text.

## Known and left
- `--vault "~unknownuser/kasa"` in a hook now ends in a Python error, before it was read as a missing folder. Same for
  `CLAUDE_CONFIG_DIR`. Nobody writes that by accident; no code added.
- v3-install.json with a BOM still stops an update with an error. Only Beyin writes it.

## Not checked
- Real Windows and macOS (only simulated), Python 3.12 and 3.14, the full suite.
- What Claude Code itself does with a `~` in `CLAUDE_CONFIG_DIR` (#2387).
- Some hook runs with a made-up vault made the product's own release check on GitHub; nothing else left the machine.
