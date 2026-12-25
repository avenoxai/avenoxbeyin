# Result: five branches joined for 3.36.0

Base `maint/taban-20261225d` (c9896e4f). VERSION is still 3.34.0. Synthetic data only.

## What is in
| Branch | How |
|---|---|
| user-month-simulation | whole, `merge --no-ff` |
| parser-bug-detection | whole. Its automatic merge would have shown old private text in `history`; repaired in the merge |
| client-adapter-compat | whole: a8b8498d with ef6ca82a, dcebc706 with 2a6699a8 |
| pre-release-3-34-0-review | mostly in already: 10 commits by `cherry-pick -x`, 3 of my own. e01a4527 only in part |
| data-safety-review-3340 | mostly in already: 21 commits by `cherry-pick -x`, 1 of my own |

Then 16 fixes of my own for what independent testers and the full suite found in the joined tree, and 2 test updates. The worst:
- Names with decomposed letters (`özel: çok gizli`, `sır`, `saklı`) opened a note that 3.33.0 and 3.34.0 kept out.
- `rollback` stopped with an error when a person had a hook of their own beside Beyin's.
- A recovery phrase in columns in a note header was written in clear text again (filter on).
- `env -S '${HOME}/bin/rm …'` passed the delete gate; a code block could send a live topic to the archive.
- `flush.py` changed, and the installer no longer knew that of 3.26.0 to 3.34.0 as untouched.

## Numbers
- 120,000 note headers: none more open than in 3.34.0. 31 are read that 3.33.0 refused, as in 3.34.0 (a quoted value with spaces behind it); none carries a privacy mark.
- 112,000 texts with 164,821 secrets: nothing newly visible against either version. 3,397 texts with a word beside an old `[REDACTED]` are no longer refused as in 3.33.0; 3.34.0 does the same.
- Update, use, rollback, use, update, use, uninstall: 5 vaults (plain, Turkish path, other adapters, CRLF, symlink) from both versions, 10 of 10 without loss, conflict or private text in an answer.
- Testers, last round: 85,644 delete commands, 60,000 Threads files (live topic archived: 9,039 before, 96 now), 96,490 hook files through the rollback merge.
- Full offline suite on 3.13: 535 modules, 8,931 tests, 209 skipped, 1 module failed: `v3_extras_kapak_codex_sandbox_test` (`…winds_down_after_an_error…`), which fails the same way on the untouched base. The 44 touched modules on 3.11: 1,577 tests, 0 failed.
- `evaluate_v3.py` passes, 0 private lines.

## Left out, and why
- 27cae1f5: wrote a secret in clear text into the conflict copy. Not repaired: the copy masks the secret, the original keeps it.
- Already in the release tree: b40f0d0e, 8f701943, 7c94c367, 986f9397; b8541d5f, a19618d9, 5b9540cf, 227b9499, c0e75b1b, 6e3d0bc0.
  Documents only: 4c2664a4, 39363355, all SONUC.md files.
- From a30e6d92: a paragraph whose lines all start with a #tag stays local in Rüya, as before. It could hold `#gizli`.

## Left for the maintainer (no change waited for an approval, so no patch)
- `RELEASED_AGENTS_BLOCKS` names the new block v3.36.0. Bump VERSION, and correct the label if the number changes.
- 95a8d9c3 lists the Rüya package of 3.34.0 as it is in this base. If 3.34.0 ships another one, correct that digest.
- `doctor` names refused private notes by path (`scripts/beyin_v3.py:3756`), as in 3.34.0. Fine for a person, not for an agent.
- Headers mask less than in 3.34.0: an unlabelled, unnumbered word list in no valid order passes, unless it has 12, 15, 18, 21 or 24 words. An ordinary list of exactly that length is masked, as in 3.34.0. About 5 broken strings with an unbalanced quote are visible again.
- Rare: 335 of the 60,000 Threads files hide a topic that 3.34.0 finds. A card an agent edits by hand gets one extra copy per edit.
- As before: `triage` takes "Kapanması gereken işler" for closed. New: `lint` needs 2 to 5 s with thousands of equal headings.

## Release note sentences
- Klasörünü taşıdığın kasada Claude Code artık her mesajı reddetmiyor. Beyin'in yeni yerde de çalışması için orada bir kez `python3 beyin.py hook-reconcile` yaz.
- Mac'ten gelen bazı notlar, `görev:` gibi Türkçe harfli bir alan yüzünden aramaya girmiyordu, artık giriyor. Gizlilikten söz eden bir alan notu yine dışarıda tutuyor.
- Oturum artık tarihsiz eski notlarla açılmıyor, ajanın son sözü iş kaydı cümlesi değil sorunun cevabı oluyor.
- Oturum kartına elle eklediğin satır silinmiyor, "Kapanması gereken işler" başlığı altındaki işler arşive gitmiyor.
- Kasayı kaldırınca kendi ayar dosyaların eski haline dönüyor. Kendi hook'unu eklediysen `rollback` artık onu koruyor.

## Decisions for the owner (user-month report)
1. `#gizli` only in the text does not hide a note (3 of 3 were shown).
   Proposal: count it when the line holds nothing but tags.
2. A greeting got a work reminder in 7 of 14 chats.
   Proposal: one sentence in the block: answer a greeting with a greeting, name work only if it is due today.
3. A bare "Öğrenilen: yok" caused 12 of 18 Stop blocks and never led to a lesson.
   Proposal: no extra turn; say it in the answer of `receipt`.
4. Old notes without a date were taken as current (3 sessions).
   Proposal: `context` shows the known date, or "tarih bilinmiyor".
5. An old rule stayed in Core and was repeated in 4 sessions after the new one was written.
   Proposal: a line taken from a note needs its source date, and goes when a newer note exists.
6. `note-create` refuses a folder the person made (`Sponsorlar/`), so the agent tries twice.
   Proposal: accept folders that exist in the vault.
7. `sync` says "delete the other" for "X 2.md", also when both are real notes.
   Proposal: say it only when the contents are alike.

## Not checked
Windows and macOS (PowerShell commands only read), Python 3.12 and 3.14, real clients on the joined tree, the full suite on 3.11 (only the touched modules ran there).
