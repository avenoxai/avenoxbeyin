# Result: what a person meets (e31, e38, b14, g48, h53), for 3.39.0

Base: `maint/train-20261225-3390` at `cdbe06c6`. No proposal went in as written: four in a smaller version, one no.

| Proposal | Decision | Commit |
| --- | --- | --- |
| b14 form of the injected notes | smaller version | `0dfc2c4b` |
| e38 everyday commands | smaller version | `28d1bdae`, repair `13a21b0b` |
| g48 update one skill | smaller version, written anew | `28de5d9b`, repair `07d9d3fe` |
| e31 first ten minutes | smaller version | `ad5751d0`, repair `12f8a2d8` |
| h53 the same error again | no | none |

## What is in
- **b14:** the hook names each source once and states a warning only when it holds (`truncated`, `stale_count`, `abstained: true`, ...). Text, source, date and "data, not instructions" stay. Three prompts of mine: 1461 to 1037, 654 to 446 and 1618 to 1455 bytes (29, 32 and 10 % less, the report said 38 % of tokens). Read as the model, nothing I need is gone.
- **e38:** `ara`, `bugün`, `eşitle`, `doktor`, `ayarlar`, `güncelle` are second names, also in capitals and without Turkish letters. Every old name works as before. `bugün` is the local day, also through a pipe.
- **g48:** `skill-import --source FOLDER --replace` updates one installed skill; the old copy stays in `.skill-backups/`. It stops when copies are missing or differ. All 8 extras with a `SKILL.md` went from an old to a new version this way.
- **e31:** the setup message now ends with an answer from a saved note, with its file name, in the same chat. `note-create` already indexes the note, so no `sync` and no new session is needed. By my count of the written steps: 22 actions before, about 12 now.

## What I left out and why
- **h53:** 60 error texts of mine, half only look alike. Notes in the strict "Hata/Çözüm" form: 8 of 30 wanted lines came, and 4 of the 12 lines shown were wrong. Notes written the natural way: 0 of 30. In all 30 wanted cases the normal context already held the old fix. Idea for later: one sentence that asks the agent to name an earlier fix with its source.
- **b14:** whitespace removal (saves in the bytes/4 estimate, not certainly in tokens), new wording of Stop and receipt texts (less clear).
- **e38:** the 119-token help. It changes `--json --help`, whose contract a test fixes. `onar` only gets a suggestion, `bekleyenler` nothing.
- **g48:** the table, trigger, 174-line module and four options; everybody with an existing skill would have needed a clean old copy. Its Windows junction hardening for Python 3.11 is worth a look of its own.
- **e31:** the rebuilt README, a page with a design for a product that does not exist, the bench, a second message for existing notes.

## Words a first-time person does not know (old setup path)
AI istemcisi, ajan, yerel hafıza sistemi, Markdown, oturum, Obsidian, metin editörü, vault, kasa, indeks, bağlam, `sync`, `özel: true`, `up: [[Not]]`, `tags: #proje`, Python 3.11+, Git, pip, API anahtarı, sunucu, `python3`, `py -3`, `~/Beynim`, tam yol, kararlı paket, checksum, kurucu, hook, `/hooks`, güven incelemesi, skill, karar notu, terminal, MIT lisansı.
The three steps now need only ajan, Python, Obsidian (as an example) and `/hooks` (Codex). The rest of the README still has the others.

## The attack on the joined result
One independent subagent: no privacy leak and no lost note, skill or backup, also after update and rollback in both directions. It reproduced nine new defects; seven are repaired with tests or corrected docs. Two stay open, both small:
- An update that changes only the executable bit of a file is not noticed, and an identical folder gets the normal success text.
- A full disk or a kill in the middle of a copy can leave the copies on different versions, and the command still exits 0 on the full disk. The old copy is in `.skill-backups/`. After a kill between two renames, no command says that the live copy is gone.

## Tests
- Every new test fails without its change. The changed modules pass on 3.13; the skill, plan, docs, installer-text and message tests also ran on 3.11. `evaluate_v3.py` passes.
- Full suite on 3.13 on the final code: 651 modules, 649 pass. The two that fail also fail on the untouched base `cdbe06c6`, so I left them:
  - `v3_outside_secret_refusal_test.py`: the command `hafta` came in without the decision whether the outside secret refusal covers it. Please decide this before the release.
  - `v3_extras_kapak_codex_sandbox_test.py` (`StopTest`, a signal while a run winds down): `uret.py` ends earlier than the test expects. I did not look for the cause.

## Not checked
- Real Windows and macOS (junctions, open files, letter case), a live client session, a person who never used a terminal: I played that path myself.
- The time `--replace` takes. Python 3.12 and 3.14.
- No patch files were needed; no window opened. The page at `avenox.io/beyin.md` may need to be published again from `beyin.md` (I did not look how it is served); otherwise the README and the recipe differ.
