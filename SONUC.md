# Result: three branches joined for 3.37.0

Base `maint/train-20261225-3360` (10a6d4fc, merged in each time it moved). VERSION and release notes are untouched. Synthetic data only.

## What is in
| Branch | How |
|---|---|
| merge-release-3-36-0-if15zh (privacy, data safety, parser, clients) | whole, 080e3ea5, fitted to #2083 and #1946 in de722595 |
| merge-four-branches-3-36-0-6d9zbz (one way to write, messages, speed) | whole, 93f3b240 |
| beyin-3-36-0-merge-aae2if (Yakala, panel, filter, guards, first use, homepages) | whole, a49145b9; its patch file as commit 54ec789e |

New beyond the branches:
- An uninstall that was stopped can be finished after a settings file, CLAUDE.md or AGENTS.md was edited or deleted in between.
- An old mask with the next line glued to it (`[REDACTED]\nParola: …`) hides the secret of that line.
- An open copy of a private note is not named to agents when its file name carries the private note's name.
- Six openings that the privacy tester found (e63554e4) and three dead ends of a stopped uninstall that the data tester found (287e5161), see "Attacks".

## Where the base won, and what of ours became unnecessary
- `corpus.py` of Rüya (#1979), our reader of spelled fields in `web_kopru.py`, our passage cache writer (the base has an SQLite store), our wait helper in the installer and in preferences (#1931: only one is left).
- Ids that occur twice: warning and text of the base. A stopped rebase in `devices`: the base's warning not to commit; our "commit your changes" answer is gone.
- `recap`: "son tarihi okunamıyor" of the base. Receipt list in the panel: the base's text for a moved source.
- The guard runs only for Claude Code and Kiro, as in the base. So Codex needs no new `/hooks` approval; that sentence of branch 3 is gone.
- A task file without id or revision can now be moved in the panel, so branch 3's message why not is gone.
- A checkpoint of empty values only has "failed", as in the corrected test of #2129.
- Ours stayed where the base only refused: rollback keeps what a person added to `.codex/config.toml`, also when the update had changed it (one contributor test says so now).

## Numbers
Median ms, base → joined, Linux, Python 3.13, compiled modules cached, 10 runs (300 notes) and 7 runs (3,000 notes):

| Notes | Prompt | Session start | Edit | Stop | Sync | Search | Doctor |
|---|---|---|---|---|---|---|---|
| 300 | 348 → 234 | 409 → 269 | 126 → 82 | 112 → 76 | 413 → 180 | 467 → 240 | 864 → 443 |
| 3,000 | 722 → 520 | 1242 → 840 | 137 → 84 | 121 → 89 | 672 → 627 | 1367 → 1158 | 1814 → 1247 |

With `--state` in a folder of one's own the compiled cache is not used, and the gain is only 0 to 25 %.

- Full offline suite on 61b81224 (later commits only remove patch texts and add this file): 553 modules, 9,753 tests, 228 skipped, on 3.11 and on 3.13. One failure in both, `v3_extras_kapak_codex_sandbox_test` (`…winds_down_after_an_error…`), the same as on the untouched base. `evaluate_v3.py` passes with the base's results.
- Same answers: 3,200 prompts and 620 edits in four vaults, 4,160 outputs per side. In three of them 2,389 of 2,400 prompts and every edit, sync, search and recap are identical byte for byte (except for the clock). The differences:
  - Session start names tasks before undated old notes (e41c2dbc); the 11 prompts only repeat those names in the feedback line, two of them with one digit more or less.
  - Stop says that the check is not from the user (be7978e2). `doctor` has new fields (5f6d87e2, 79948436).
  - The fourth vault holds `up: [[Not]]`, `tags: #proje`, numeric ids and `özel: true`: the base indexes 81 to 83 notes and warns at every prompt, joined reads 127 (17a9c992) and hides the `özel: true` ones, so 702 of its 800 prompts differ. No private note came out. With more notes to compare, a few weak matches (32 in 800 prompts) are no longer shown; with the same readable notes both trees gave the same answers in a sample of five questions.

## Attacks (two independent testers on the joined tree, with 3.33.0 to 3.35.0 and the base beside it)
- Privacy: 16,000 fuzzed headers, 360 recovery phrases, and end to end. Six regressions, all repaired with tests: an old `[REDACTED]` opened a password with `\n`, `\r` or `\t` in it; a label glued to the value before it; `user/password [REDACTED]`; headers such as `görünürlük: sadece ben` or `#gizli-not` beside a newly readable line; names and old text of refused notes; `audit` reading other encodings.
- One stays on purpose: `Token: 12.345.678` (digits in groups of three) is a count and is no longer masked.
- Data: no regression. Repaired: the dead ends above and two messages that named a command that is gone. As before in every version, not changed: `devices --sync-once` replaces a folder that holds only ignored files when another machine adds a file of that name; a JSON settings file with the same key twice keeps the last one.
- 480 random runs of hand edits, checkpoints and compactions lost no text (base: 7 of 60 runs). An editor saving every 30 ms lost 1 of 763 lines (base: 542 of 767).

## Release note sentences (the five a user notices most first)
- Beyin belirgin biçimde hızlandı: denemelerimizde mesaj, oturum açılışı ve düzenleme yaklaşık üçte bir daha kısa sürdü.
- Kopyalanan bir not bütün hafızayı durdurmaz; Beyin hangi dosyaları düzeltmeniz gerektiğini adıyla söyler.
- Klasörünü taşıdığınız ya da yeniden adlandırdığınız kasada Claude Code artık her mesajı reddetmez; eski adı geri verin ya da yeni yerde bir kez `python3 beyin.py update --rebind-state` çalıştırın.
- `özel: true` ve `özel` etiketi notu gizler, `visibilty` gibi bir yazım hatası uyarı verir. `up: [[Not]]`, `tags: #proje`, `20.12.2026` ve Türkçe harfli alanlar okunur; gizlilikten söz eden satır notu yine dışarıda tutar.
- Oturum tarihsiz eski notlarla açılmaz; ajanın son sözü iş kaydı cümlesi değil, sorunuzun cevabı olur.
- Oturum kartına elle yazdığınız satır silinmez; yaklaşan son tarihler ve "Kapanması gereken işler" arşive taşınmaz.
- `durum: aktif`, `bekliyor`, `açık` görevleri günü gelince açılışta görünür.
- Kasayı kaldırınca ayar dosyalarınız eski haline döner, Kapı da kalkar. Yarıda kalan kaldırma, arada bir dosyayı değiştirseniz de tamamlanır. `rollback` kendi hook'larınızı ve eklediklerinizi korur.
- Disk dolarsa ya da işlem yarıda kesilirse dosyanın eski hâli korunur. Windows'ta virüs tarayıcısı ya da OneDrive dosyayı tutarsa Beyin bir saniyeye kadar bekleyip yeniden dener.
- Bir ayar dosyası bozulduğunda Beyin çoğu durumda dosyanın adını, sorunu ve atılacak tek adımı Türkçe söyler. Beyin ayar yazarken siz de aynı dosyayı değiştirdiyseniz sizinki korunur.
- `beyin.py --help` kısa ve Türkçe. README, Windows kurulumu ve "Günlük komutlar" sayfası yenilendi.
- `sync` ve `doctor` önce okunamayan notu ve sıradaki adımı yazar. Silinmiş Claude Code ya da Codex bağlantısını `hook-reconcile` geri ekler.
- Şifre, `(misafir)` gibi bir ekten sonra da tanınır; `ad / parola` satırında yalnız parola maskelenir; `Toplam token: 12.500.000` gibi sayılar reddedilmez.
- Kesin sınırlar, içinde başka komut geçen zorla göndermeyi, silme kapısı `TRUNCATE tablo` komutunu durdurur.
- Codex ve VS Code'da açık dosya ve sekmeler sizin sözünüz sayılmaz.
- Haftalık Rüya hazırlanırken yazmaya devam edebilirsiniz. `context --jev` uzun notun soruyu yanıtlayan bölümünü getirir.
- Yakala: kısa Web Clipper metni kullanılır, Outlook 365, Yahoo, iCloud ve Yandex mailleri özel kart olur, `ekle` birden çok bağlantı alır.
- Web'deki yapay zekânın kalın ya da Türkçe harfli alanlarla yazdığı notlar okunur; telefondan gönderilen not mevcut gelen kutusuna gider.

## Left for the maintainer
- No patch file: no approval window opened for an edit. One command of mine (`sed` on a saved tool output outside the working folder) asked for one and was dropped.
- The commit that raises VERSION needs a line in `PACKAGES` of `tests/v3_ruya_package_test.py` and new test counts in `docs/v3/README.md`. `RELEASED_AGENTS_BLOCKS` already names the new block v3.37.0.
- Seven owner decisions of the user-month report: see SONUC.md of branch 1.
- Six changes to `.github` and shell tests of an old train are still missing: 62a2563f, 197b1029, d5b81cc2, a116089c, d58d1ad8, fe29cb87.
- Known and as before: editing a homepage cell drops YAML comments; `doctor` names refused private notes to the person; UTF-32, mac-turkish and cp857 are not read for privacy.

## Not checked
- Real Windows, macOS, phones, clients and live sites; Python 3.12 and 3.14; tests that skip as root (read-only folders).
- After merge 2 only 64 modules ran and nothing on 3.11; merge 3 ran on 3.13 alone. The final full runs cover both.
- The fixes for the testers' findings have their own tests, but no second independent attack. Two of the four comparison vaults ran before those fixes.
- The testers did not run the web panel, the ingest server, Yakala, Kapı or a full homepage page.
