# SONUC: 3.35.0 birleşik denetimi

Branch `claude/avenoxbeyin-merge-testing-qmv8gk`, base `origin/maint/train-20261225-3350` (merged three more times when it moved).

## In
- The whole base with #2056 to #2066 (without #2062) and the on-disk index: 76 contributor pull requests.
- Corrections, one commit and one failing-first test each:
  - Rüya package line of 3.34.0 (computed, same on the released main) and of 3.35.0.
  - Search: "aralarındaki", "sendeki" bring no unrelated notes; "çekmecedekini" finds its note again (both #2049); 1,024 notes per index step (#1534).
  - Compaction: a held archive is never replaced; open work below a finished, wrapped or tab-indented line is carried; a listed decision keeps its wrapped line (#1975); a dotted plan for a coming day archives no card (#2060).
  - Secrets: a password that is also an option word is masked again (#1995, five commits).
  - Rule scopes: escaped backticks, and a tag in backticks after a checkbox, pin or bold marks (#2066).
  - Jev: no request after the check used up the time (#2063). Homepages: a grouped number over a decimal is refused (#2059), a negative number no longer blocks the page (old bug).
- Release 3.35.0: VERSION, README, docs, notes. There is no CHANGELOG file in this repository; the notes play that part.

## Numbers
- Full suite on the release commit `ecb400ac`, Linux: 534 modules, 9,077 tests (212 skipped here), on 3.11 and on 3.13. One failure on each, the same: `v3_extras_kapak_codex_sandbox_test` (one test), which fails in this container on the untouched base too.
- `evaluate_v3.py`: 10 + 6 scenarios pass.
- Search, 555 notes, 5,087 prompts, 3.34.0 against this tree: right note 80.0 / 83.0 %, first 76.9 / 79.8 %, only wrong 1.0 / 1.0 %, rightly silent 1001 / 981 of 1211, characters 1236 / 1263, median 57 / 40 ms. Through the real hook both take about 1.8 s. Measured before the last base merge and the "çekmecedekini" fix.
- Index: 0 differences warm, absent, half built, read-only, damaged (2,200 cases) or after rollback. Late first prompts: none with 1,000 notes, two with 3,000 (3.34.0: one to three), none after `sync --passages`.
- Privacy: 436 markings, 1,996 secrets, nothing newly exposed.
- Data safety: 158 update and rollback rounds (146 kills), 10 parallel processes (255 kills, 497 cards), 1,608 injected faults, 4,160 random card files: no text lost.

## Release note sentences
- "Depodaki anahtar nerede" ve "depo adresi neydi" gibi sorular notunu buluyor.
- Açılışta en çok geciken görev önce, adı ve son tarihiyle geliyor.
- Eski kartlar arşive giderken karar listelerin ve açık işlerin tam kalıyor.
- Makbuzdan sonra değişen not da hatırlatılıyor.
- Büyük kasada not değiştirdikten sonraki mesaj daha az bekliyor.

## Left for the maintainer
No change needed an approval, so there is no diff text. Two helper subagents hit a permission window and were stopped. Decisions and small leftovers:
- A secret typed into a `**Karar:**` list now reaches `Kararlar.md`, as a one-line decision already did in 3.34.0. In the known limits.
- `- 14.03.2021 doğumlu Ada` in `Threads.md` is an old entry now (#2060), as the ISO form was. In the known limits.
- In `Threads.md` a fact with a coming dotted date goes to the archive with the old update above it, and a heading dated tomorrow still counts as the newest card (#2060). ISO dates did the same in 3.34.0.
- A scope tag in backticks elsewhere in a rule, or without brackets, is an example now (#2066); 3.34.0 read it as a tag.
- "1850 senesinde aidat" can bring a note with 1.850 (#2057); "Hüsrev'le doğum günü" brings others' birthdays, as "Hüsrev'in" did (#2064).
- A finished `[x]` copied by hand into `Threads.md` is carried again when the open work is a grandchild.
- Also in 3.34.0: a folder at `passages.sqlite3` keeps prompts slow; `"hooks": null` gives an error without a file name; a FIFO there blocks (suspected).
- The secret filter needs about 2 s for 200,000 characters of repeated `curl.exe"` (0.2 s before).

## Not checked
- Windows, macOS, Python 3.12 and 3.14, live clients, a real Remote Control session, a really full disk, vaults over 3,000 notes.
- An independent reader of the release notes: it was stopped. I checked the search examples, task lines, `checkpoint`, `recap` and index claims in real installs, not every grouped line.
- The prompt volume set after the "çekmecedekini" fix; instead 25,150 words were compared, only the two intended ones changed.
