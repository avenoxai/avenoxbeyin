# Result: the smaller test suite (for 3.40.0)

Base f993dc9c (maint/train-20261225-3390). Normal commits only: no product file changed, so there is no `patches/` folder and no
order to keep. For the same reason there is no old-against-new differential test; the mutants below take its place.

| | before | after | |
|---|---|---|---|
| test modules (`tests/v3_*test.py`) | 675 | 270 | |
| lines (`tests/v3_*.py`, Ruya `test_*.py`) | 228,224 | 174,164 | −23.7 % |
| full run, 3.13, `--jobs 4` | 1169 s | 562 s | −52 % |

What is in: 29 topic groups. Tests with the same vault share it, near-copies are tables, most commands run in process (real processes
stay where the process is the point), checks of wording or code shape are gone. `scripts/v3_test_seconds.json` comes from the full run.

## Proof
- Full run on 3.13: only `v3_extras_kapak_codex_sandbox_test` fails, as on the base. The same on 3.11 (578 s).
- 280 mutants (guards, comparisons, returns, and/or) in 163 product files. The old tests notice 228, the new ones the same 228.
  Two more looked noticed by the old suite, but only because an order-dependent old test fails alone on correct code:
  `beyin_v3_import_guard.py:267`, `beyin_v3_projects.py:623`. No other old test notices them. No exceptions remain. For 9 mutants
  that the old suite seemed to miss, a time limit skipped some slow old tests, so those 9 are not fully judged.
- 264 further mutants that remove one statement: old 184, new the same 184.
- Product lines reached: 86,169 before, 86,208 after. 19 are lost: comments of older releases' copies, two unused defaults of the ingest
  server, one `update --human` line (restored).
- Independent attack, 289 hand-made breaks: one was noticed only by the old tests, a refused note missing from the list that withholds
  its receipts (`beyin_v3_sync.py:2663`). That check is back in `v3_sync_source_boundary_test`. It did not break anything in `extras/`.

## Reduced on purpose
- Random rounds: passage index about half, secret phrases 500→250, passage frequency seeds 12→4 (`BEYIN_FREQUENCY_SEEDS` raises it),
  identity vaults 40→16 (`BEYIN_FLOOR_VAULTS`), receipt chain 10,000→1,000, Ruya sampler 50,000→20,000 rows, OpenRouter matrix 300→180.
- Line endings: uninstall and rollback try every file shared with the user, plus one managed file per folder and suffix.

## For the owner (nothing of this is done)
- Breaks that neither suite notices; a test for each is worth more than any removed one: last check of a homepage's sources before
  sending (`beyin_v3_jev.py:1055`, `:1058`); hiding companion names when the index is unreadable (`beyin_v3_companion.py:752`); privacy
  of conflict copies (`beyin_v3_sync.py:2089`, `:2106`); secret check of `observation add` from outside (`scripts/beyin_v3.py:2182`);
  forgotten receipt id in the view table (`beyin_v3_receipt_forget.py:207`); 0600 on kept V2 state (`beyin_v3_migrate.py:302`);
  equal-size conflict copy (`beyin_v3_mutation.py:530`); flush to disk and a file deleted meanwhile (`beyin_v3_update.py:128`, `:820`).
- `optional_provider()` (`beyin_v3.py:4387`) has no caller; only RUNTIME.md names it.
- Seen, not fixed: a recovery phrase split between text and title is stored unmasked in the vault; `secret_field` refuses harmless text
  (`Parola: değişti`) that `redact()` keeps; `doctor` JSON gives the path of a private note that is a sync-conflict copy or has a broken
  `\ud800` header; `--uninstall` refuses, with a message, after the user edited their own hook handler and reinstalled.
- Ruya release step: `extras/ruya` contains its tests, so its package digest changed. Before the version changes, put the digest of
  the published 3.39.0 into `PUBLISHED` (`extras/ruya/upgrade.py`) and `PACKAGES` (`tests/v3_ruya_package_test.py`).

## Left out, not checked
- Windows, macOS and 3.14 were not run. Several Windows-only and case-insensitive-disk tests were rewritten: watch their first CI run.
- The Windows part of `v3_test_seconds.json` still has the old names, so the two CI shards are uneven until a real Windows run.
- Two IPv6 loopback tests skip here (one is rewritten); permission tests skip as root (some were run as another user).
- Some groups stayed under 20 % fewer lines (yakala, installer, Ruya): more would have dropped real cases.
- Tests that are not `v3_*` are untouched. `antigravity`, `entrypoint` and `release_baseline_download` pass; `scripts_test`, the Windows
  and the PowerShell ones were not run.
- One approval window: a helper's read-only `grep`/`sed -n`/`wc -l` over evaluation scripts and `beyin_v3_jev_client.py`. Dropped.
- Two commit messages miscount files (homehermes says eight, was nine; 90916e59 says fifteen). Not amended, by rule.
