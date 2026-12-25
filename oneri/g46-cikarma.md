# Verdict

Routine health checks for Claude Code users now skip conversation history, while `doctor --hook-times` keeps the full timing report available.
On 32 synthetic sessions, transcript reads fell from 14,368,877 bytes to zero and median in-process CPU time fell 21%.
Merge the opt-in change now and keep the other nine packaging proposals separate.

## Evidence

[Feature inventory and reproduction recipes](bench/feature_costs.md) covers 112 feature groups, all 52 CLI parser commands, entry-only commands, the 87 release Python files and every extras folder.
The estimates allocate code and named tests once, show actual work on three ordinary paths, and identify each audience and message. They are not usage statistics.

| Same synthetic installation, Python 3.11.14 on macOS | Original | Default now | Explicit now |
|---|---:|---:|---:|
| Transcript opens / bytes read | 32 / 14,368,877 | 0 / 0 | 32 / 14,368,877 |
| Timed prompts returned | 1,600 | absent | 1,600 |
| Human timing lines, fast sample | 1 | 0 | 1 |
| Median warm CLI CPU, 11 calls per arm | 88.51 ms | 70.04 ms | — |
| Median warm CLI wall time, same calls | 158.70 ms | 104.20 ms | — |

The old and explicit timing objects compared equal. All other JSON values matched between old and new defaults.
Nine fresh-process runs per arm on the same workload shape were noisy (221 ms before, 685 ms after, 629 ms explicit).
Even the empty control varied from 386 to 488 ms. I would promise fewer reads, not a wall-clock speedup.
From the repository root run `python3.11 -B tests/v3_hook_times_test.py` and the [paired benchmark](bench/feature_costs.md#repeating-the-doctor-comparison).
The installed regression failed before the patch when ordinary doctor returned the timing field. All 11 tests pass after it.

## What changed and what to review

1. **Automatic Claude transcript scan → explicit diagnostic.** In `scripts/beyin_v3.py` only an explicit request on a Claude-used vault enters transcript discovery. Plain, scheduled and web calls using ordinary doctor lose this work. The hook itself is unchanged.
   Use `python3 beyin.py doctor --hook-times --human` or change JSON collectors to `doctor --hook-times --json`. On Windows use `py -3`. No state conversion.
   Review the missing `claude_hook_times` field and the corresponding loss of the slow-hook attention item on plain doctor. Actual timeout counts and errors remain.
   `tests/v3_hook_times_test.py` checks discovery calls, live lifecycle gating in the installed CLI, timeout counts, output and unchanged files.
   `docs/v3/KOMUTLAR.md` and `RUNTIME.md` explain the switch in Turkish. Reverting the change restores the old behavior without a data rollback.

## Next cuts, in order of value

These are design proposals. The current ZIP is already the full version. Keep its names and upgrade behavior for existing users.
Offer a smaller ZIP for new installs only after its installer and updater agree on the selection. Keep the old full ZIP as the default upgrade route.
For each proposed optional part, **Full** below means close agent sessions, verify and extract the matching full package outside the vault, then run
`python3 scripts/install_v3.py --vault "V" --state "S" --plan` using the existing vault and its pinned state. Review, repeat without `--plan`, then run `python3 beyin.py doctor` in V.
Keep component exclusions. Refuse a plan that would discard edited files. Exercise full → smaller → full and rollback in disposable fixtures before offering a switch.
Commands below follow `python3 beyin.py`. Gains are gross lines assigned to the feature, not guaranteed deletions or additive time savings.

2. **Yakala desktop, cards and agent jobs (L, 16,847 lines excluding music and notices).** Separate the browser, popup and worker from standard installs. First extract URL canonicalization used by audit and process identity used by web. Keep the small inbox notice and standalone capture contract.
   Finish active jobs, record `yakala durum` and `yakala liste`, use Full, repeat `yakala kur` with the same folder and hotkey choices, then compare status and card IDs. Never uninstall or replay pending cards during upgrade.
3. **Local web UI (M, 2,222 lines).** Move the server, inventory and UI together. First keep task, search and receipt operations in the CLI and test installation without importing the UI. Standard installs need no browser launch or port handling.
   Run `web durdur`, use Full, check `web ac --read-only` and `web durum`. Stop it again before restoring writable mode with `web ac`.
4. **Jev provider and verification clients (L, 3,263 lines).** First separate local policy and evidence helpers used by homepages, compaction and search. Retain `jev status`, `jev off`, all privacy gates and local recall. Base users lose model configuration and calibration options.
   Record the selected provider, mode and features locally. Run `jev off`, use Full, check `jev status` and remote exclusions. Restore the former mode and provider only on request. Never auto-enable or transfer a key.
5. **Phone ingest server (M, 993 lines).** First split the listener and its options from local JSON `ingest`. Removes token and bind configuration from notebook setup.
   Stop with Ctrl+C, use Full, restart `ingest-server` with the same host, port and private token file, check `/health` and one synthetic capture. Preserve the existing inbox and untrusted classification.
6. **Monthly journey (M, 927 lines).** First isolate publication from sync’s page ownership check. Leave daily recap and privacy checks in place. Removes a second time-window report and publisher.
   Keep `knowledge/v3/journey.md` and its private `MOC.md` untouched. Use Full, compare `journey --months 3`, then resume the old schedule and `--write` only if previously chosen.
7. **Devices Git automation (L, 1,165 lines including shared helpers).** First retain local Git discovery and hardened settings needed by doctor and receipt forgetting. Split remote sync and setup plans so core never needs to rebase a user’s branch.
   Finish any in-progress sync, preserve each machine’s `devices.json`, use Full on each and compare `devices` and `devices --detect`. Resume `devices --sync-once` explicitly. Keep push separate.
8. **Music recognition (M, 959 lines inside capture).** First split the AudD, media tool and sample-processing functions. Plain capture then needs no recognition setup.
   Keep existing credentials local and the status/off controls working. Use Full, run `yakala ajan-muzik durum`. For a new authorized job only, use `yakala ajan-gonder ID --istek "Şarkıyı tanı" --ses-isle --tani-servise-gonder`. Do not retry old uploads.
9. **Obsidian map writer (S, 393 lines).** First move only the managed-region writer out of link lint. Core keeps link resolution and doctor checks with one fewer writer.
   Preserve the original map byte for byte. Use Full, test `moc --folder F --file MOC.md` on a copy with the original names and compare everything outside the markers before resuming.
10. **OpenBot offline SQLite inspector (S, 93 lines).** First detach `_snapshot_rows` and provider advice from bridge installation. Keep ownership checks, backup, uninstall and plain context/receipt. No third-party database parser is needed on the bridge path.
    Users needing settings use Full and `bridge --harness openbot --project-root P --print-config --openbot-db SNAPSHOT` with their closed standalone backup. Otherwise omit the last option. A smaller build must reject the old flag before any install writes.

## Rejected and unchecked

I considered the OpenBot cut first. Its code is isolated, but a plain prompt never reads its database. I also rejected deleting extras or removing the timing reader outright. Extras already ship separately, and explicit timing still helps diagnose slow hooks.
I did not run the full suite, real clients, a real vault, network services, Windows or Linux, or prove any proposed packaging change. No answer-quality improvement was measured.
