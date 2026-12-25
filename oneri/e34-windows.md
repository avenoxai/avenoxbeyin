# Windows lifecycle review

## Verdict

With SQLite locked, the hook queued 7 of 7 simulated Codex edit checkpoints, up from 0 of 7, and the installed Claude Code hook requested the missing receipt exactly once. PowerShell simulations passed for repair and removal without `py`, and release checks started Python once instead of four times. Hold the merge for a native Windows check and rotate the credentials my failed test assertion exposed in the tool transcript.

## Measurements

macOS, Python 3.11.14, synthetic data, seven trials per cell. Times are medians in ms. Counts cover all seven trials.
The baseline was `b29a5981a`. The repeat used the final tree. Both samples ran on a busy shared machine.

| Work | First before → after | Repeat before → after | Work counted, before → after |
| --- | ---: | ---: | --- |
| Enqueue a new edit, unlocked | 1.192 → 1.768 | 2.135 → 2.847 | 7 → 0 index opens, 7 → 7 saved |
| Same edit under BEGIN EXCLUSIVE | 2720.310 → 1.406 | 2620.730 → 1.454 | 7 → 0 index opens, 0 → 7 saved |
| Stage and check a release | 1072.9 → 877.2 | 2749.7 → 1194.7 | 28 → 7 child starts, 85 Python files per trial both ways |

The unlocked queue was slower in both samples. The gain is surviving contention. The timer covers `enqueue_event`, excluding interpreter start and the worker.
The benchmark counts queue files and Python audit events. The timed edit uses Codex. A separate installed Claude test checked that Stop asked exactly once after unlocking.
Release timing includes staging, compilation and all four commands, excluding download and installation. At 0.3–1 s per Windows start, the three removed starts would save 0.9–3 s. That is a model. The variation above makes a percentage prediction unreliable.

Repeat from the checkout with Python 3.11 on PATH. The baseline archive includes only the measured source.
```sh
b=$(mktemp -d /tmp/beyin-windows.XXXXXXXX)
py=$(command -v python3.11)
git archive -o "$b/old.tar" b29a5981a scripts/beyin_v3.py template/.claude/scripts
tar -xf "$b/old.tar" -C "$b"
run_clean() {
  env -i HOME="$b" USERPROFILE="$b" LOCALAPPDATA="$b" APPDATA="$b" TMPDIR="$b" TMP="$b" TEMP="$b" \
    PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 PYTHONPATH=template/.claude/scripts:tests \
    BEYIN_V3_NO_SPAWN=1 BEYIN_UPDATES_OFF=1 BEYIN_JEV_DISABLE=1 "$py" -B "$@"
}
run_clean -I bench/windows_lifecycle.py "$b"
run_clean -I bench/windows_lifecycle.py
run_clean tests/v3_hook_done_test.py HookDoneLedgerTest.test_new_events_queue_even_while_another_sync_has_the_index_locked
run_clean tests/v3_hook_test.py HookInstallerTest.test_installed_edit_during_index_lock_still_prompts_once_at_stop
run_clean tests/v3_ilk_kullanim_mesaj_test.py WindowsCommandsTest
run_clean tests/v3_update_test.py PreflightTest
```

## What changed and what to review

1. `template/.claude/scripts/beyin_v3_hook_main.py` writes metadata directly for a fresh UUID. This removes two existence checks and a replay query per new event. A caller-supplied ID still checks the queue, recent acknowledgements and archived ledger. Review that boundary, the unchanged privacy gate and replay after compaction. An explicit ID can still wait on SQLite.
2. `template/.claude/scripts/beyin_v3_update.py` runs the staged CLI as four fresh main modules in one isolated child. Init, sync, context and receipt must each finish and produce valid JSON. A missing delimiter, failed exit, empty retrieval or unsuccessful sync/receipt stops the update. Review shared imported modules, the single 120 s budget (formerly per command) and old-package compatibility. A very slow scanner could exhaust that budget.
3. `scripts/{install_v3,beyin_entry,beyin_v3}.py` and the hook prefer the available launcher for short hints. Pasted PowerShell repair and removal commands use the running executable with `&` and literal paths. The old advice assumed `py` and used native argv quoting that could expand `$Kasa` or split a path. Tests simulate spaces, Turkish letters, ampersands and straight/curly apostrophes. Keep absolute home paths out of prompt hints. See `SETUP-WINDOWS.md` and `docs/v3/UPDATE.md`.

42 selected tests passed on 3.11, one module at a time. Under `tests/v3_*_test.py` these were `hook_done` (3), `hook` (13), `ilk_kullanim_mesaj` (16), `ilk_kullanim_birlikte` (3), `doctor_human_language` (1) and `update` (6).
They cover retry and late replay, previous-index retrieval, private receipt references, public results, UTF-8 BOM and cp1252 redirects, actual removal preserving notes, release rejection, timeout and rollback. The six update selections also passed on 3.14 before the final empty-string exit correction.
A failing mock assertion in an early baseline run printed inherited environment values. I alerted the operator, replaced the assertion with a count and cleared the environment for subsequent checks. I could neither remove the transcript nor rotate the affected credentials.

## Remaining waits and failure points, in lifecycle order

- **Install.** Store aliases can open the Store or select an older version. PATH lookup cannot verify a version. Some static agent instructions and the cached update notification still say `py -3`. OneDrive hydration and antivirus amplify repeated destination resolution and journal I/O. Keep machine state local. Store app directory redirection needs a real check.
- **Prompt.** The encoded PowerShell command and Python start before the 3.8 s hook budget. Normal settings can then start a sync worker and SessionStart can launch release discovery. A prompt has at most about 1.3 s left for sync after reserving 2.5 s for search. A late worker can leave only the previous index or a pending notice. Codex may still need trust approval. A legacy .NET file guard can miss a long path.
- **Edit.** Direct edits can read and hash up to 8 MiB per file, then start a maintenance worker per event. Repeated cold starts compete with the next prompt. New queue entries now survive the index lock, but a locked queue directory can still prevent the write.
- **Stop.** Receipt lookups have a one-second SQLite timeout and can fail open. Shell evidence and the edit marker still matter. PowerShell 5.1 may damage Turkish JSON before Python sees a pipe. Prefer a UTF-8 receipt file.
- **Update.** A full check stages the package even for a no-op. Defender can scan every source and bytecode file. Busy rename/removal retries total 945 ms per file for transient Windows errors. Read-only files and prolonged sharing violations still require intervention.
- **Uninstall.** `kaldir` only prints instructions. Outside integrations go first, then the package installer. Open handles and locally modified managed files can stop removal. State survives and can contain a copy of the notes.

## Next steps by value

1. **M** Coalesce repeated edit workers. Target one start per burst, saving nine starts for ten rapid edits. First test two concurrent enqueues as the worker exits, proving the last event drains and Stop still sees it.
2. **S** Skip redundant path resolution during installation. Target two fewer `_destination` calls per operation when `deleted` is empty. Count calls in the two restoration passes around `plan_drift`, keeping the drift check and journal intact.
3. **M** Prove the native launcher path. Target one fewer foreground process per prompt (0.3–1 s). First compare a direct invocation with the encoded command under Git Bash, cmd and PowerShell for Unicode, long paths, missing scripts and unchanged client trust.
4. **S** Cover remaining launcher hints and Store aliases. Target zero dead suggested commands in a Python-only shell. First exercise `beyin_v3_releases.notification` and the recovery hints with a PATH containing only a working python.exe.

## Ten-minute volunteer check

Use an ordinary Windows account, Windows PowerShell 5.1, Git for Windows and a disposable checkout. Have a verified local release ZIP ready. Use synthetic files only and keep Defender on. Report pass/fail, elapsed times and Windows error numbers without paths or note bodies.
- **0–2 min.** Check `python --version` in a shell without `py`. If the Store opens, use the full interpreter path with `&`. Set `$env:BEYIN_UPDATES_OFF='1'`. From the checkout set `$v=Join-Path $env:TEMP "Çağrı Şen'in & İş $(Get-Random)"`, `mkdir $v` and `$s="$v-state"`. Put one Turkish UTF-8 note and a different synthetic marker under `Finans` there. Save both file hashes.
- **2–4 min.** Run `python scripts/install_v3.py --vault $v --state $s --plan`, then repeat without `--plan`. In the vault try `python beyin.py doctor` and `python beyin.py context <ordinary-keyword>`. Expect intact Turkish text, the correct source and no private marker. Check `context <private-keyword> --audience public` too.
- **4–6 min.** From the checkout run `python tests/v3_hook_test.py HookInstallerTest.test_installed_command_runs_with_spaces_and_unicode HookInstallerTest.test_installed_edit_during_index_lock_still_prompts_once_at_stop HookInstallerTest.test_cli_reads_utf8_bom_json_stdin`. Expect three passes covering native launch, edit/Stop and receipt input.
- **6–8 min.** In the vault run `python beyin.py update --check --package $zip` with `$zip` set to the local ZIP. Run `python tests/v3_update_test.py PreflightTest` from the checkout. Record hangs or access errors. On a second machine use an entirely synthetic, locally available OneDrive folder or a path longer than 260 characters for the same run.
- **8–10 min.** In the vault run `python beyin.py kaldir`. Paste its installer line including `&` from the package root. Confirm both hashes match, managed hooks are gone and the state directory remains.

## Rejected and unchecked

I kept the encoded hook launcher because changing the command affects shell quoting, missing-script behavior and client trust. I kept replay checks for supplied IDs because late deliveries are real. A temporary comparison without staged bytecode was interrupted and gave no usable result. It is outside the tree.
No native Windows, PowerShell, Defender, Store, cloud hydration, NTFS sharing modes, long-path policy, live clients or network calls were tested. SQLite contention is a different lock from a Windows file handle. No full suite or complete Python/OS matrix was run.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. I would not ship the shared-interpreter release check in 636722c39.

## Independent measurements

I compared b29a5981a with both lane commits on macOS, Python 3.11.14.
Numbers are medians in milliseconds, before → lane. RAPOR's repeat is alongside mine.

| Operation | RAPOR | Independent |
| --- | --- | --- |
| Unlocked Codex enqueue | 2.135 → 2.847, both 7/7 | 1.216 → 1.167, both 9/9 |
| Exclusive writer | 2620.730 → 1.454, 0 → 7/7 | 2732.770 → 1.331, 0 → 5/5 |
| Claude edit through hook exit | One Stop reminder after unlock | 2890 → 199, 0 → 3/3 reminded, zero repeats |
| Release preflight | 2749.7 → 1194.7, 4 → 1 starts | 561.6 → 706.8, 4 → 1 starts |

I used Turkish gardening notes of 59–115,259 bytes, Edit events and a synced index with a live journal.
All five locked edits carried the correct content hash and drained after unlock. No prompt text entered the queue.
The Claude timings include interpreter startup with background workers disabled. Opt-out created no event.

Sync uses BEGIN IMMEDIATE. A 3 KiB write let both versions save 7/7 in about 1 ms.
With 6 MiB pending, 0/3 became 3/3 and 2627 ms became 1.13 ms.
Someone editing during a large write can avoid a multi-second pause and a lost reminder.
I found no perceptible gain in ordinary uncontended edits. The frequency of long locks is unknown.

## Repairs and verification

- A staged CLI that forgot its context import path passed after sync primed the interpreter.
  Launched alone, context exited 1. Both the baseline and the repair rejected that package.
  I removed the shared runner and its one-process assertion, restored four independent launches
  with separate timeouts, and added a regression test for the missing import.
  My release trials used 89 Python files, three runs per version. A second comparison measured
  1036 ms baseline and 1272 ms repaired. Timing was noisy. The repair costs three starts over the lane.
- Three Windows hints suggested a missing python when only python3 was available.
  They now follow the hook's launcher order. Tests cover all three launcher choices.
- The installed-hook test now opens a write journal and checks the queued note digest.
- In a separate baseline install, I updated, edited under lock, rolled back and synced.
  The old hook acknowledged the new event. Both Turkish CRLF notes survived byte for byte,
  including the later edit. Public searches returned zero private matches on both versions.
- 31 distinct targeted tests passed. Two installed-update tests briefly exceeded the two-process
  limit when the test runner and CLI waited on a preflight child. I ran the separate upgrade directly.

## Still open

A supplied event ID timed out and lost 1/1 enqueue on both versions during the large write.
Skipping its replay check would risk duplicates. PowerShell quoting was simulated on macOS.
RAPOR reports credentials exposed in a prior transcript. Rotation remains unverified.

## Best next step

Run the printed repair and uninstall commands in Windows PowerShell 5.1 without py,
using a Turkish path containing an apostrophe, $ and &. Compare note hashes after removal.
