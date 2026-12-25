# Speed of the hooks and commands

Base `e02fdd44` (`maint/taban-20261225`) against this branch. Linux, 4 cores, Python 3.13, synthetic Turkish and English notes. 30 runs per cell.
Each cell is the median before → after in ms, with (p95 → p95). Every event starts as a client starts it: a shell runs the installed command with JSON on stdin.
"Cold" = file cache dropped before every run. "Slow" = cold, and one CPU at half speed. PreCompact and SessionEnd behave like Stop.
The commands have other names here: open = `beyin.py user-launch` with a client that exits at once, status = `durum`, search = `context TEXT`.

| Event, command | 300 warm | 3,000 warm | 12,000 warm | 3,000 cold | 3,000 slow | 12,000 slow |
|---|---|---|---|---|---|---|
| SessionStart | 339→211 (426→271) | 500→320 (600→375) | 1258→885 (1454→1038) | 630→399 (672→438) | 1156→772 (1270→840) | 2725→1705 (2884→1785) |
| Prompt | 326→204 (366→247) | 708→448 (1408→812) | 2178→1450 (3774→2971) | 794→520 (1179→868) | 1529→1023 (2442→1872) | 4029→2810 (4078→3971) |
| PostToolUse | 114→63 (121→70) | 115→63 (124→70) | 124→73 (173→93) | 169→98 (208→118) | 302→177 (317→198) | 319→183 (366→205) |
| Stop | 88→56 (102→61) | 86→55 (94→69) | 89→59 (118→75) | 140→85 (161→105) | 228→170 (264→188) | 255→151 (293→177) |
| open | 80→68 (101→92) | 77→67 (83→71) | 74→74 (82→91) | 112→96 (125→112) | 180→176 (201→193) | 167→150 (182→161) |
| status | 149→82 (207→112) | 141→81 (148→87) | 145→84 (153→107) | 180→112 (190→121) | 354→228 (383→245) | 321→176 (332→186) |
| search | 411→183 (474→229) | 1003→694 (1101→852) | 3106→2562 (3806→3325) | 1298→975 (1507→1059) | 2490→1987 (2721→2220) | 7600→6048 (8170→7156) |
| sync, no change | 323→125 (358→178) | 440→186 (504→197) | 820→414 (1114→463) | 505→267 (552→290) | 989→524 (1142→573) | 1875→994 (1939→1032) |
| doctor | 697→338 (935→397) | 938→590 (999→611) | 1905→1469 (2166→1601) | 1198→806 (1331→892) | 2232→1594 (2411→1696) | 4402→3504 (4532→3610) |

- `sync` after one edit, warm: 332→141, 485→287, 972→800. CPU time falls about as much as wall time (warm prompt: 306→214, 670→453, 2136→1452).
- Peak memory in MB, 300 / 3,000 / 12,000 notes: SessionStart 34→26, 58→40, 135→84; prompt 34→28, 61→54, 144→137; status 43→28.
- At 12,000 notes on the slow profile the old prompt hook sat at its own 3.8 s limit in the median. Now only the slowest prompts do; there a search can still be cut short.
- `open` gains least and varies most (0 to 29 percent): its remaining time is Python itself and `beyin.py`.

Per event at 3,000 notes (strace): prompt files 407→392, read 48.6→38.7 MB, written 167→142 KB, disk flushes 18→14, 2 processes both times. SessionStart 464→407 files, 63.7→53.0 MB, 92→67 KB, flushes 14→10.
Prompt hook, share of the time at 300 / 3,000 / 12,000 notes in ms (separate profiled runs): interpreter 17→17, 17→18, 17→17; imports 59→45, 63→46, 62→44; wait for the index check 168→78, 269→146, 669→342; search 26→24, 245→182, 1005→718; rendering 36→19, 41→24, 54→35; locks 1.

## What changed (gain of each commit on its main event, measured alone at the time; 300 notes unless named)
- `794d3b4a` The hook file is a small start file; its body comes compiled from the module cache: PostToolUse CPU 110→72 ms, Stop 79→62.
- `da4b572d` `beyin.py` commands use the same compiled modules: status 140→70 ms, sync 336→151, search 394→208, doctor 725→427.
- `5d9886d3` Patterns compile on first use: PostToolUse -18%, SessionStart -15%, prompt -11%. `a8e65e00` The same for secret patterns: doctor -9%.
- `84dcfe15` The sync uses its stored certificate instead of decoding every note again: SessionStart CPU -27%, sync -32% at 12,000.
- `f5d197b5` The prompt hook imports while it waits and wakes at once: prompt -13% at 3,000, SessionStart -18% at 300.
- `1fc94d91` HTTP client, argparse and others load when needed: open -19%, Stop -9%. `bd8f3591` Per-note privacy gates remember names: prompt CPU -11%.
- `b441832f` Unchanged skill hashes are not stored again: 4 fewer flushes, prompt -10% if a flush takes 10 ms. `dee15686` Cheaper label pattern: prompt CPU -9%.

## Same answers
4,867 outputs byte for byte (3,150 prompts, 3,030 of them distinct; 630 edits; every event and command; all three sizes): 0 differences. The clock was frozen for both sides.
All 529 test files ran: 528 pass. `v3_extras_kapak_codex_sandbox_test.py` fails in the same way on the base. The affected tests also pass on Python 3.11 and 3.12.

## Tried and dropped
- Garbage collector threshold (1 to 4%), signature query as two reads (0), splitting `beyin.py` (`recover` needs it standalone), lazy `tempfile`/`shutil` everywhere (under 3%).
- Search still reads every note to verify it, and is now the largest cost. Left alone because of the passage index branch; `passages.json` and `beyin_v3_passage.py` are unchanged.

## Risks
- Branches that edit `beyin_v3_hook.py` will conflict: its body moved to `beyin_v3_hook_main.py`. Two runtime files are new (that one and `beyin_v3_patterns.py`).
- Commands now also write to the module cache. A broken pattern would show at first use instead of at start; a test compiles them all.

## Not checked
Windows, macOS, Python 3.14, real vaults, a real spinning disk (slow flushes were only simulated). Dropping the cache does not empty the cache of the virtual machine's host.
Repeat with `python3 bench/hook_speed.py --help` (prepare, measure, trace, answers, diff).
