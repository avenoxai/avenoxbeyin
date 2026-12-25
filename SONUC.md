# SONUC: docs/v3, files A to M

## What changed
- All 21 files of `docs/v3` from `BACKUP.md` to `MULTI-MACHINE.md`: 431,103 to 179,675 bytes, 5,054 to 2,892 lines. Only docs; no code, no test.
- One commit per file. `MULTI-MACHINE`, `BACKUP`, `DEVICES`, `GLOBAL-BRIDGE` and `KAPI` have a second commit with review corrections: take both.
- Each file was checked by running its commands in synthetic vaults, then attacked by an independent subagent.
- Examples of false text that is now right: the CRLF repair recipe did nothing; `git pull` stops or deletes files when only one machine untracks them; the same `event_id` on two machines is a conflict, not silent; skill import does copy hooks and plugins; `chat-trace write` does not filter secrets; the archive preview makes no backup.
- Links and anchors used by other files, tests and the product are kept (checked by script: 0 broken).

## Left out, and why
- Measurement stories, issue histories, SHA lists, tables of rejected alternatives, refactor records, V2/V3 comparisons: history, not needed by users or contributors.
- Text that another page already has: replaced by a link.

## Left for the maintainer
No edit was refused, and no pushed commit depends on a missing change. Outside this task's files, `docs/v3/YAKALA.md:1250` promises a SHA-256 list that is gone:
```diff
-  Ayrıntı ve SHA-256 listesi [araştırma notunda](CODEX-APPLY-PATCH.md).
+  Ayrıntı: [Codex okuma sınırı](CODEX-APPLY-PATCH.md).
```

## Bugs found (none fixed). R = reproduced by the main session, S = reported by a subagent
1. R: `özel: evet`, `tags: [özel]`, `hassas: true`, `kişisel: true`, `secret: true` and nested `metadata: private: true` do not hide a note, and `sync` does not warn (`beyin_v3.py:64`).
2. R: receipts checked out as CRLF lose the external-work reason (`beyin_v3_projections.py:565` splits on `\n\n`). S: `sync` then writes `*.private-*.json` files that hide the summaries on every machine, also after the line endings are repaired.
3. S: `[kaydetme]` is lost when chat trace is off and Antigravity starts with `PreInvocation`, or `BEYIN_V3_NO_RECEIPT_REMINDER=1` is set; a later trace is written.
4. S: a second machine's first install treats synced receipts as V2 history; they never reach `daily/v3` (`beyin_v3_migrate.py:237`).
5. R: `aliases: tek-kelime` (not a list) is not searched (`beyin_v3.py:3378`).
6. S: `updated_at: 20.12.2026` ranks low without a warning, `updated:` accepts it (`beyin_v3.py:2451`).
7. S: `doctor` advises `sync` for pending session events, but `sync` does not drain them (`scripts/beyin_entry.py:1694`).
8. S: `ingest-server --host ::1` fails; an empty capture creates an empty note; the banner on 127.0.0.1 without a token reads like LAN exposure.
9. S: `preferences --hermes-attended-platform cli` succeeds but the plugin ignores it; `hermes_without_terminal` also counts local sessions (perhaps intended).
10. S: `recap` says "private or untrusted source" when the cited note was deleted.
11. S: Jev: `status --human` prints "Anahtar: yok" while off with a key set; a saved TypeSafe `base_url` is not shown; `jev-auto-context.log` is never trimmed; `on --provider typesafe --base-url` gives a Laya error; `jev off` does not stop the manual Rüya pre-filter.
12. R: `skill-import --plan` shows no finding for `.claude-plugin/plugin.json` or a command line in `SKILL.md`.
13. S: small: `kapi` mixes English reasons into Turkish messages; Antigravity `--install` lists 2 events but writes 4 handlers.

## Tests
- Final docs: 35 modules that read or cover them, 961 tests, pass (some skipped); those touching the last corrections were run again.
- Unchanged base, full run: 531 modules, 2 fail, also when run alone: `v3_extras_kapak_codex_sandbox_test` (`test_a_signal_while_the_run_winds_down...`) and `v3_uninstall_user_text_test` (its `SimpleNamespace` stub has no `DatabaseError`).
- S: `v3_yakala_codex_boundary_test.py:253` fails with Codex 0.180.0 (new wording); the read boundary holds.
- The full suite was not run again on the final docs.

## Not checked
- Real Windows, macOS, phones, Tailscale, iCloud, Syncthing; Python versions other than 3.13.
- Live sessions of Claude Code, Codex, Antigravity, Kiro, Hermes, DSH, OpenCode, Pi; the Kapı confirmation window.
- Live Jev, Laya and other provider calls, prices, latency. Kiro and Antigravity official docs (blocked by the network).
- Claims about old releases and dated live tests: kept from release notes, evidence files or the earlier text.
- Review corrections were checked by the main session, not by a second reviewer.
