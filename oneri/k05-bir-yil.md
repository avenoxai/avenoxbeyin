b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** Two complete synthetic years per version finished successfully, with average replay time falling from 32m48s to 23m59s, a 26.9% reduction. Saving receipts became 39.2% faster, and a real fresh-process prompt following an incoming receipt became 35.7% faster. Retrieval scores and token consumption stayed unchanged, with no private canary exposure.

## Measurements

Linux, Python 3.12.14, four CPU cores. Seeds 42 and 43, four concurrent independent simulations across both versions.

| Measurement | Before | After |
|---|---:|---:|
| Complete year, mean | 1,968 s | 1,439 s |
| Receipt command, mean | 551.95 ms | 335.34 ms |
| Fresh prompt after incoming receipt, median | 1,020 ms | 656 ms |
| Warm foreground prompt, mean | 37.51 ms | 38.88 ms |
| Queue worker, mean | 270.55 ms | 261.69 ms |
| Estimated injected tokens per prompt | 517.56 | 517.56 |
| Right sources across two years | 15,291 | 15,291 |
| Off-target sources across two years | 55,639 | 55,639 |
| User-facing hook warnings | 0 | 0 |

The fresh-process comparison used ten measured launches per version, in both orders on the idle machine. All twenty returned the target source and completed synchronization.

## Monthly results

Seed 42. Notes and receipts are cumulative. R, W and P are mean milliseconds before/after for receipt, worker and prompt. S, T, B and E are patched mean milliseconds for SessionStart, PostToolUse, Stop and SessionEnd. State is decimal MB across both machines. Files are state/vault counts.

|Month|Notes|Receipts|Prompts|R|W|P|S|T|B|E|Tokens|Right|Useless|State MB|Files|Warn|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|Jan|101|212|763|93/77|60/63|17/18|45|6|4|3|504|637|2267|47.9|747/863|0|
|Feb|190|396|665|178/128|101/105|23/23|71|7|4|3|520|562|2047|48.9|769/1449|0|
|Mar|327|682|1029|249/185|145/162|24/28|106|7|4|3|514|878|3201|50.4|510/2396|0|
|Apr|425|885|731|395/263|198/196|32/36|135|8|5|3|517|621|2262|84.1|672/3011|0|
|May|522|1088|730|538/355|274/278|40/44|173|10|5|4|517|619|2258|85.3|832/3627|0|
|Jun|659|1374|1030|693/404|350/327|48/47|215|7|5|4|514|879|3215|86.8|1076/4574|0|
|Jul|708|1476|365|557/331|274/255|36/36|176|6|3|3|517|310|1130|87.7|795/4853|0|
|Aug|801|1669|698|615/355|284/269|38/38|180|5|3|3|520|593|2162|88.7|887/5453|0|
|Sep|898|1872|730|687/401|338/313|41/42|209|7|4|3|520|620|2260|89.8|698/6142|0|
|Oct|1027|2140|963|810/449|373/332|48/45|224|6|3|3|521|820|2997|91.4|1328/6854|0|
|Nov|1133|2361|797|947/512|449/428|55/51|268|6|4|3|525|679|2476|92.9|950/7631|0|
|Dec|1200|2500|499|882/635|456/508|47/62|322|6|4|4|528|424|1546|93.7|827/8101|0|

All monthly quality, token and warning results matched before/after for both seeds. The simulator also emits p95 timings.

## Reproduce from the patched checkout

```sh
git worktree add --detach ../year-before b29a5981
python3 bench/year.py --repo ../year-before --users 2 > before.jsonl &
python3 bench/year.py --users 2 > after.jsonl &
wait
python3 bench/year.py --repo ../year-before --probe
python3 bench/year.py --probe
python3 bench/year.py --probe
python3 bench/year.py --repo ../year-before --probe
python3 bench/year.py --smoke
```

## Diagnosis and implementation

- Every receipt append invalidates the directory signature. The original engine revalidates and parses the entire receipt history. Profiling a 2,500-receipt vault found 2,502 `_receipt_event` calls for one additional receipt.
- The fix stores a SHA-256 digest of the parser version, filename, indexed payload and exact source bytes. Unchanged validated pairs bypass parsing. Every rescan still reads the bytes and checks the path boundary.
- Full scans, changed bytes, changed indexed rows and linked receipts retain validation. Privacy decisions remain live. The cache holds no receipt text or IDs.
- Risk is proportional scan memory and an additional SQLite table. December state increased by approximately 0.26 MB across both devices for seed 42. File counts stayed identical.
- The April state jump comes largely from update rollback data. `last-update.json` reached approximately 32.7 MB per computer.
- Warm prompt latency still grows with the corpus. The measured 3.7% overall increase deserves attention, particularly because concurrent machine load varied throughout the runs.

## Simulation contract and limits

- Each year has 241 working days, two vacations, three triple-load weeks, Turkish questions, vague follow-ups, acknowledgments, lazy titles, two folder renames and weekly Claude/Codex computer handoffs.
- Real installed CLI receipt commands and hook entry points run in-process under a shortened clock. Worker drains happen at session boundaries. The separate `--probe` measures real interpreter startup and normal worker spawning.
- Three genuine offline package updates per computer use different version numbers built from the same checkout. I separately verified an actual baseline-to-patch upgrade and rollback, including byte preservation and private-summary withholding.
- Right means the expected unique source appeared. Useless counts other delivered sources. This intentionally strict synthetic scoring does not establish real-world answer accuracy. Tokens use rounded-up UTF-8 bytes divided by four.
- Warnings count human-facing `systemMessage` responses. Agent-only Stop blocks are separate in the final simulator.
- The full runs started before the final reporting additions for agent blocks, index-count assertions and Unicode normalization. Those additions passed the smoke tests.

## Verification

- Five of six final receipt regression tests failed on the original checkout. All six passed on the patch.
- Receipt and sync suites ran 495 tests with three skips. Additional performance, hook coverage, retention, prompt-signature and file-write suites ran 161 tests with three skips. No failures.
- Both new test modules passed on Python 3.12 and 3.13.5. `python3 scripts/evaluate_v3.py` passed all 16 frozen cases with zero privacy leaks.
- `git diff --check FETCH_HEAD` and `git apply --check` passed in a clean worktree at b29a5981.

## Next steps, in value order

1. **Reduce extra sources — M.** Potentially save 100–250 tokens per prompt. Start by measuring a stricter admission threshold against paraphrases and ambiguous Turkish queries while preserving recall.
2. **Avoid duplicate receipt-view work — M.** Expected 10–25% worker improvement. Replace the preliminary full rendering with a path-and-warning planning pass, retaining fresh privacy evaluation.
3. **Reduce rollback storage — L.** Potentially save tens of MB per device. Measure compressed rollback payloads against interrupted-update and legacy recovery tests.

Rejected timestamp-only receipt caching because same-size edits with restored timestamps must remain detectable. Rejected disabling receipt projection or privacy rechecks because both would change the product being measured.

I did not run the entire repository suite, native Windows/macOS, Python 3.11/3.14, live agent clients, real cloud synchronization or model-generated answers.

# PATCH

