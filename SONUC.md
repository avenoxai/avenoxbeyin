# Result: connections to the real clients (25 December 2026)

Base `maint/taban-20261225c` (fda80860). Linux, temporary home folders, synthetic vaults, no login, fake local model endpoint.

## Clients checked

| Client | Our configuration | Hooks |
|---|---|---|
| Claude Code 2.1.358, Codex CLI 0.180.0 | loads without a warning | all six events fire, context reaches the model |
| OpenCode 1.19.6 and 2.6.7 | loads | all six events, context reaches the model |
| Pi 1.11.0, OMP 19.8.14 | loads | five events, context reaches the model |
| Kiro CLI 3.14.0 | loads, four hooks active | not fired: a prompt needs a login |
| Antigravity CLI | not run, download blocked | read only: changelog up to 1.6.4 has no breaking hook change |

The hook format is still accepted everywhere. New events (Claude: `StopFailure`, `PostCompact`; Codex: `Interrupt`; Kiro: `PreCompact`, `SessionEnd`) close no real gap, so none was added. Sources: `docs/v3/LIVE-CLIENTS.md`.

## What changed

- **Moved vault:** Claude Code refused every prompt when the vault had been moved, because the missing script exits with 2. Claude Code and Kiro hooks now do nothing in that case (40b9d6bc). The Claude and Kiro hook commands change.
- **Codex** no longer lists skill descriptions by default: the AGENTS.md block names `beyin-kontrol` and `veri-cek`. New block digest `f51c6730…`; another branch that changes the block needs its own digest at merge (7be7e657).
- **Codex config with hooks already on** in an inline, quoted or indented form is accepted (b74d6c21, dcebc706, 2bdfc2df).
- **Claude Code:** its paste marker lines no longer enter the note search (d55f39b7).
- **Antigravity:** `file:///` paths of edits are read (45e0611d).
- **OMP:** a failed edit no longer counts, a partly applied one does (af61bae2, f076a3f3).
- **Vault uninstall:** an old empty hook list no longer stops it (ec3dbbb8, 2a6699a8); permissions come back, also the execute bit of V2 `.sh` runners (a359b644); key order stays (d12e992e, fafab9f3).
- **Bridge uninstall:** gives the user's file back from its `.bak` and removes a file it created itself (a555c695, 21ae669c).
- a8b8498d (PreCompact) was reverted by ef6ca82a: it broke custom hook dispatchers. Take both or neither.
- Take dcebc706 together with 2a6699a8: one test block sits in the wrong place in the first.

## Numbers

- Uninstall round trip, 202 cases (comments, BOM, CRLF, odd order, other hooks): byte-identical 83 → 155; also with the same permissions 52 → 155. Of the rest, 19 are refused with the files unchanged, 25 differ only in formatting, 3 lose an empty hook group after a user edit. Counted at 2a6699a8.
- Full suite at 2a6699a8: 532 modules, 8821 tests, 212 skipped, 3 modules failed. One was my error, fixed in 2bdfc2df. The other two fail the same way on the base:
  - `v3_extras_kapak_codex_sandbox_test` (`…winds_down_after_an_error…`).
  - `v3_uninstall_user_text_test` (`…concurrent_install_needs`): its sqlite stand-in has no `DatabaseError`, needed since eaefc5a7.
- Rerun of the 100 related modules at the final code (fafab9f3): 1505 tests; the only failure is `…concurrent_install_needs` from above.
- `evaluate_v3.py`: 16 of 16 cases pass. Independent reviewers attacked the fixes; what they confirmed is fixed or listed below.

## Left out, and why

- Codex keeps its hook command: a changed one is switched off until each user reviews it again. If a user approves the old hooks in a moved vault, Codex blocks prompts; `MULTI-MACHINE.md` says so.
- JSON with comments or trailing commas is still refused, files untouched. The vault error does not name the file.
- A hook entry without a `hooks` list is dropped: at install, or at uninstall if it was added later. Old behaviour, not a documented format.
- `[kaydetme]` inside pasted text still switches saving off: the private choice.
- Kiro lists skills twice (`.agents` and `.kiro`), OMP has no receipt reminder at Stop, empty folders stay after uninstall, and `recover` can fail late in an interrupted uninstall (running uninstall again finishes it). Not changed.

## Not checked

- Windows and macOS (the PowerShell form was only read), Python 3.14, desktop and IDE apps, real models.
- Kiro prompts, real Antigravity payloads, Pi and OMP compaction in a live session. Hermes was not tested.
- Blocked hosts: cli.kiro.dev, kiro.dev, antigravity.google, opencode.ai, learn.chatgpt.com. I asked for no access, since nobody could answer the request. Kiro came from its official AWS address.
