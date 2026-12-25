# Last review before 3.34.0: privacy and quality of context

Base `origin/maint/taban-20261225c` (fda80860), compared with `v3.33.0`. Synthetic data only.
"Regression" means closed or right in 3.33.0 and open or wrong in the base.

## Fixed (one commit each, with a test that fails without it)

| What went wrong | Kind |
| --- | --- |
| Yakala read a note with `tags: [private] # bkz [[Aile]]` | regression |
| A queued `note_update` wrote back a secret in `facts: {"parola": ["..."]}`; it now fails like `note_edit` | regression |
| The filter left a secret visible beside an old `[REDACTED]` (2 commits) | regression |
| A receipt journal kept as `*.diverged` survived `receipt-forget` and its marker | regression |
| A typed `<system-reminder>` word hid the `[kaydetme]` after it (ruya, chat backfill) | regression |
| `env -S '${X} rm x'` passed the delete gate | regression |
| "tezimin konusunu" no longer found a note with `Konu: ...` | regression |
| 300,000 characters of recovery phrases in one field took 6 s, now 0.3 s | regression |
| The checkpoint error quoted a line of a private `Threads.md`; it gives the line number now | new code |
| web-kopru shared a receipt whose cited note was moved, renamed or deleted; a receipt of outside work crashed it | gap in new gate |
| A private note saved as UTF-16 or over 16 MiB: `history` gave its old text, agent warnings its path | gap in new gate |
| ruya: a row the person did not type lifted `[kaydetme]` | gap in new gate |
| Yakala read `sensitivity: ozel` and `yuksek` | older |

## Numbers

- 3,000 prompts, 460 notes, old against base: 842 differ. 272 of them only name the client in the header
  (`--harness codex` for `CLIENT`). I read 248 of the other 570.
- Better: codes. `SÜRÜM-42` no longer brings `ÇÖZÜM-42`; `İŞ-42` and `proje-HATA-10` find their note (23 prompts
  that were empty). Equal: most swaps, one note of the same project for another.
- Worse: 60 prompts now get nothing, most with "başkasını", "birisini", "kendisine" or "aynısını"
  (`kitap bağışı için kendisine ne demiştik`). See below.
- Time per prompt: median 104.0 ms old, 104.3 ms base; p95 139 and 138 ms.
  Characters per prompt: mean 1,970 and 1,922. Measured on the base, not after the fixes.
- Secret filter after the fixes: 520,000 random texts against 3.33.0. One regression: eight random letters glued to
  `dbPassword: [REDACTED]` stay. 18,000 random metadata objects: the two found are fixed.

## Left out, and why

- The 60 empty prompts. #1897 decided that a plain "kendi" or "başka" is no match, and the old hits needed one by
  chance in the note. Not counting such words in the coverage brought back 22 and added some noise: a
  ranking decision for after the release.
- `this._nextPageToken = response.nextPageToken;` is masked now. `nextPageToken = ...` always was.
- `history` of a note whose unreadable header says `trust: untrusted`, or that was renamed at the same time.
- Backfill honours `[kaydetme]` and `[nosave]`, not `[gizli]`, as the hook does and as 3.33.0 did.
- A `note_update` now also fails for `facts: {"api_key": ["1Password"]}`; 3.33.0 masked that word.
- The same in 3.33.0: `mutation-queue.jsonl` keeps the raw payload after replay; `project`, `id` and `status` keep
  `password=X`; audit and lint name paths in nested checkouts; `history` gives the text of a note moved to an
  excluded folder with a link left in its place; `_authToken` in tables and XML is not masked.

## Checked

- Three independent reviewers on search, hooks, panel, Jev, extras and secrets, after rename, move, edit, sync and
  rollback: beyond the table, no private text reached a hook, the panel or Jev.
- All 531 test modules on Python 3.13. Two fail, and fail the same on the untouched base here:
  `v3_extras_kapak_codex_sandbox_test.py`, `v3_uninstall_user_text_test.py`. The tests of the fixes also pass on 3.11
  (not run there: the Yakala and secret filter modules). `evaluate_v3.py` passes.
- The independent attempt to break the finished fixes did not run (it waited for a permission). I did part of it
  myself: 60,000 tag lists for Yakala, none wrong; 301,848 commands for the delete gate, none newly let through.

## Not checked

Windows, macOS, Python 3.12 and 3.14, a real vault, the 322 differences not read, and the prompt
comparison after the fixes (only the "Konu:" fix touches the search).
