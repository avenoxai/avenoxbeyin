# Result: g49-mcp, k10-ice-aktarma, k12-dil

The decision page is `KARAR.md`. All three are rebuilt small, as separate folders under `extras/`. Nothing in `template/` or
`scripts/` changed. The only shared line is the links in `README.md`.

## What is in

| Part | Where | Lines (program, README, tests) | Recommendation |
| --- | --- | --- | --- |
| Claude Desktop, Cursor, Gemini CLI | `extras/mcp` | 274, 54, 133 | yes |
| Import from Notion, Keep, ChatGPT, Claude, folders | `extras/ice-aktarma` | 311, 47, 162 | yes |
| First steps in English | `extras/english` | 198, 18, 61 | not now |

## Which side won

- **MCP: the idea of the proposal, my build.** Its privacy filter held on my vault. It searched without a sync, so fresh notes
  were missing, and it needed a source checkout of the same version. Mine is one file and uses the Beyin of the vault.
- **Import: mine.** After the proposal's import, 0 of 5 questions about the old notes were answered: its folder is never
  searched, each note was cut to about a sentence, and rows of a Notion table were lost. Mine brings notes whole and searchable.
- **English: mine, if at all.** The proposal's own tests pass, but it already conflicted with the base, 28 of its 99 sentences
  changed within one release, and important warnings stayed Turkish. Mine wraps the output and changes no shared line.

## Numbers

- Full suite, Python 3.13, Linux: 678 modules, 10174 tests, 16 minutes. Two modules fail, `v3_cli_context_test` and
  `v3_extras_kapak_codex_sandbox_test`, one test each. Both fail in the same way on the untouched base `cd111340`.
- The 11 new tests pass on 3.11 and 3.13. An MCP call takes about 0.6 s on a small vault. A preview of 1500 chats (37 MB): 5 s.
- One independent attacker found 16 defects, all repaired except the encoding cases below. The worst: an imported note with an
  unclosed private header became searchable, and an old Beyin (before 3.37.0) gave out notes marked `özel: evet`. The import now
  marks such notes private, and both tools ask for Beyin 3.37.0. The attack scripts for these cases were run again.

## Only a patch

Nothing.

## Left out, and why

- Automatic decisions from old chats: the rules of the proposal found none in my data. The agent does it with the user.
- Editing or removing notes over MCP, and a network port: more risk, no need shown.
- Text files that are not UTF-8 and zip names in an old Turkish Windows encoding: the file is reported as unreadable, the name
  may look wrong. The note itself is kept.
- HTML exports and pictures. The README names what comes in.

## Not checked

- Real Windows and macOS (paths, links and names only by tests on Linux), Python 3.14. Python 3.12 only for an earlier
  version of the import.
- A live Claude Desktop, Cursor, Gemini CLI or ChatGPT. The server was tried with the official MCP client library.
- Real exports. All data is synthetic. Try one Notion and one ChatGPT export before the release.
- An app that is tricked by a web page can save a false note with `remember`. Only the approval question of the app stops it.
- The two failing base tests were not repaired: they belong to other groups.
