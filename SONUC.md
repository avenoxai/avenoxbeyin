# Result: four branches joined for 3.36.0

Base `c9896e4f` (`maint/taban-20261225d`, the 3.34.0 tree). Merged with `--no-ff`, in this order: one way to write a file, messages for damaged files, less code, faster hooks and commands. Then 11 small commits: 8 fixes and 1 speed change, each with a test that fails without it, and 2 test updates.

## What is in
- `beyin_v3_files.py` is one module: the writing half (`write_file`, `replace_file`, `rename_file`, `remove_file`) and the message half (`about`, `names_file`, `explain`). Files that must run alone keep their copies; a test compares them.
- `beyin_v3_hook.py` is a small start file; the hook itself is `beyin_v3_hook_main.py`. `beyin_v3_patterns.py` is new as well.
- Fixed after the merges, mostly found by independent reviewers:
  - An edit saved while Windows makes a write wait is kept (preferences, projects, workspaces, exclusions, `hook-reconcile`).
  - A failed write is no longer blamed on what the file holds; a hook group or command of the wrong type no longer gives a bare error.
  - A missing hook program is named and does not stop other commands; the hook starts through a link to its file; `hook-reconcile` accepts vaults from before the split.
  - The unedited 3.34.0 Rüya package can be upgraded. The secret patterns the release added compile on first use too.

## Numbers
Median ms, base → joined, Linux, Python 3.13, file cache warm. Two rounds of 20 runs, shown as round 1 / round 2.

| | 300 notes | 3,000 notes |
|---|---|---|
| Prompt | 456 / 486 → 247 / 284 | 887 / 1004 → 561 / 662 |
| Session start | 467 / 493 → 230 / 273 | 635 / 788 → 459 / 471 |
| Edit | 138 / 172 → 73 / 95 | 159 / 174 → 85 / 90 |
| Stop | 98 / 118 → 64 / 77 | 132 / 125 → 68 / 82 |
| Sync, no change | 386 / 389 → 156 / 173 | 524 / 595 → 258 / 254 |
| Search | 469 / 480 → 214 / 259 | 1272 / 1294 → 953 / 1213 |
| Doctor | 812 / 969 → 379 / 427 | 1303 / 1655 → 790 / 868 |

- Opening through the launcher did not get faster (84 / 103 → 84 / 105 and 88 / 91 → 90 / 117).
- Same answers: 3,300 prompts and 660 edits in four synthetic vaults, 5,097 outputs per side. Every hook output is identical byte for byte. 7 `doctor` outputs differ, all in a worker's process number; one of them also in one free 4 KB database page.
- Full suite on 3.13 and 3.11: 532 of 533 modules pass. `v3_extras_kapak_codex_sandbox_test` fails the same way on the base. The 3.13 run was two small fixes before the last code; six affected modules were run again on the last code and pass. `evaluate_v3.py` passes.
- Stopped update, rollback and cancelled update from 3.33.0 and 3.34.0, stopped at each script file: hooks answered every time, and `recover` and `rollback` always ended in exactly the old or the new tree. Repeated for a quarter of the points on the last code.
- The code did not get smaller overall: the writing and message modules add more than the size branch removes (runtime +485 lines, `scripts/` +43, `extras/` +1,311).

## Left out, and why
- Dropped because the release tree or another branch has the equal or better form: the installer's own `atomic`, the redundant `if h` check, lazy `tempfile` imports, one of two lazy label patterns, the sync fallback for 3.25.0 engines, the "delete the file by hand" sentence.
- Kept from the release tree: `json_for_merge`, `backed_up_record`, `prune_events(due=None)`.
- `SONUC.md`, `SPEED.md`, `REVIEW.md` and `replies/` of the four branches.
- JSON nested thousands of levels deep still gives a bare `RecursionError` in some readers, as before; too many places for a file nobody has.
- `hook-reconcile` that stops at its second file leaves the first one changed but not recorded, so a later uninstall reports a conflict. The base has the same order of writes; installing again with `--rebind-state` clears it.
- An antivirus lock that starts between reading and writing one of those settings files gives a plain "Permission denied" without a wait.

## Left for the maintainer
- No change was waiting for an approval; there are no patch files.
- The commit that raises `VERSION` needs the new line in `PACKAGES` (`tests/v3_ruya_package_test.py`) and new test counts in `docs/v3/README.md`. There was no v3.34.0 tag here: check the published Rüya package against the hash in `extras/ruya/upgrade.py`.
- Branches that edit `beyin_v3_hook.py` will conflict: its body is now in `beyin_v3_hook_main.py`.

## Sürüm notu cümleleri
- Beyin belirgin biçimde hızlandı: denemelerimizde mesaj, oturum açılışı, düzenleme ve eşitleme adımları yaklaşık üçte bir ile yarı arasında daha kısa sürdü.
- Windows'ta virüs tarayıcısı ya da OneDrive bir dosyayı kısa süre tuttuğunda Beyin hemen hata vermez, bir saniyeye kadar bekleyip yeniden dener.
- Disk dolarsa ya da işlem yarıda kesilirse dosyanın eski hâli korunur, yarım dosya kalmaz.
- Bir ayar dosyası bozulduğunda Beyin çoğu durumda dosyanın adını, sorunu ve atılacak tek adımı Türkçe söyler.
- Beyin ayarlarınızı kaydederken siz de aynı dosyayı değiştirdiyseniz sizin değişikliğiniz korunur.

## Not checked
- Real Windows and macOS (Windows errors were simulated on Linux), OneDrive, antivirus programs, network drives. Run the Windows CI before a release.
- Python 3.14 and 3.12, real vaults, live clients, paid services. Speed with a cold cache or a slow processor was not measured again.
- After each merge only part of the asked runs happened: selected modules after the first three, 79 modules on both versions after the fourth. I stopped the longer per-merge runs (the first was partly through, without a failure) and ran the full suite on 3.11 and 3.13 on the joined code instead.
