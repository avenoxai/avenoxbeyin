# Review of 11 contributor pull requests

Base: `maint/train-20261224f` at `d5aedfa4`. 9 taken as they are, 2 taken with a correction of ours. No decline, no owner's decision.

| PR | Verdict | Decisive evidence | Not verified |
| --- | --- | --- | --- |
| #1837 | take | 104 relative links and their anchors checked, 0 broken; every page in `docs/v3` is now reachable from the README | external links |
| #1839 | take | on the base a task added from the page sees `CODEX_THREAD_ID`; with the change it does not, and the variable comes back afterwards | a real Codex session |
| #1840 | take | test only; it fails when `supersedes` or `[NoSave]` is removed from the scenario, so it guards both rules | nothing open |
| #1841 | take | shortcut against full check: 1,650 changed vaults, about 12,000 approvals, 0 the full check refuses; 2,466 more vaults searched end to end (same size and time, clock jumps, FAT time steps), 0 hidden or changed notes delivered; with the link check removed on purpose the comparison finds misses; its tests pass on real Windows CI (3.11 and 3.13) with real junctions | a real network drive, a real FAT disk, the claimed speedup |
| #1842 | take | on the base, with two client IDs present, the vote goes to the outer Claude session; now it is refused and nothing is written | a real OpenCode session |
| #1843 | take | 3,735 random folder words read exactly as bash reads them; PowerShell pattern unchanged | macOS |
| #1844 | take | on the base `moc` writes the map and then reports failure with exit 1; both new tests fail there; JSON unchanged | a real terminal window |
| #1845 | take | empty, `v` prefix, two part, rc, leading zero and trailing newline versions, and an empty, malformed or missing `VERSION`, are all refused without a package | nothing open |
| #1850 | take | JPG named `.png` reproduced on the base, converted correctly with real ffmpeg | that `gemini-helium-low` works, or that `gemini-4-neon-low` is gone for every account: only the contributor's one run says so |
| #1851 | take with correction | on the base one receipt with conflict markers blocks every later receipt; fixed. The PR also refused a pending oversized receipt of an earlier version, which then blocked every later receipt, while the base recovers it. We removed that part (`ca9497fd`) | Windows, macOS |
| #1852 | take with correction | `beyin.py --state 'E:\...' recover` and `rollback` still created the folder; now refused (`2e51196b`). A 3.32.0 vault already installed with such a folder keeps its state and receipts after an update and a rollback | macOS |

## Tests

- Full suite, Python 3.13, Linux: 526 modules, 524 pass, 2 fail. Both also fail on the base without these pull requests. One of them, in `v3_synthetic_turn_test`, came from #1749 and is fixed in the base since (`5055fd13`).
- The base moved on during the review. A trial merge with `49c8a231` has no conflict, and the 20 modules closest to these changes pass there on 3.13. The full suite was not repeated on it.
- 82 affected modules, Python 3.11, Linux: all pass. `scripts/evaluate_v3.py`: exit 0.
- `scripts/verify_v3_release.py` from 3.32.0 to a package of this branch, with rollback and interrupted recovery: pass.
- The merged branch has not run on Windows or macOS. #1841 alone did in CI. Windows Python under Wine was used for the #1841 comparison only; Wine has no junctions, so there links were built on Linux and marked as Windows would mark them.

## Found on the base, not touched here

- `v3_extras_kapak_codex_sandbox_test`, `test_a_signal_while_the_run_winds_down_after_an_error_still_stops_the_agents`: fails in this container every time, base included. Cause not examined.
- A receipt journal with conflict markers left by 3.32.0 or earlier still blocks later receipts. #1851 prevents new ones, it does not clear old ones.
- Python 3.11 and older: a folder replaced by a link to itself raises `RuntimeError` in the note search, which catches only `ValueError` and `OSError`.
- `extras/kulak-goz` still defaults to `gemini-4-neon-high` (see #1850).
