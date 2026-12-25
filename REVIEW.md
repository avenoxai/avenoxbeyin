# 3.35.0 review: #1970 #1995 #2005 #2010 #2012 #2018 #2020 #2028

Base: `maint/taban-20261225b` at `a0f2ee1c`. Every pull request is merged with `--no-ff`, the contributor's commits are unchanged. For every one: its new tests fail on the base and pass on 3.11 and 3.13 merged onto the base, and an independent reviewer compared base and pull request. Another one attacked our corrections and found faults in those of #1995 and #2010, which two further commits fix.

| PR | Decision | Reason | Proof |
| --- | --- | --- | --- |
| #1970 | take with a correction | `docker-compose exec` and SQL attached to `-e`/`-c` passed the delete gate. Correction: the output of a command in a container is followed (`docker-compose exec web echo "rm -rf /x" \| bash` stopped on the base and passed with the pull request), `psql -1c"DROP..."` stops too, README names the command. | 10 red cases on the base; about 142,000 generated commands compared; the correction's tests give 10 red cases without it |
| #1995 | take with a correction | The password after a quoted `...\mysql.exe` stayed visible. Correction: a quoted `.exe` may be an argument, so `find -name "mysql.exe" -print` and `Test-Path "...\sqlcmd.exe" -PathType Leaf` were damaged; whole options of find and PowerShell are no password now (a password that only starts like one, `-print'x9'`, stays masked), which also ends the old false alarm for unquoted names. Quoted `bcp.exe` is covered. | 18 red cases on the base, 33 without the correction; all 16 secret test modules pass; 480 KB worst case about 1.4 s |
| #2005 | take with a correction | The Stop hook did not see notes named in `-c` scripts, names with an apostrophe or `Set-Location -Path`. Correction: names inside scripts have their own limits, since many of them hid a later real edit that the base found; two apostrophes in a double-quoted PowerShell word stay two. | 8 red cases on the base, 3 without the correction; about 757,000 random commands compared; 400 KB command under 0.2 s |
| #2010 | take with a correction | An editor block or voice note before the message hid the request. Correction: selected text that holds the closing tag is dropped up to its last closing tag, not read as a request, and the voice note is known by its opening sentence, as in the main hook. | 3 red cases on the base, 2 without the correction; a 60,000 blank message stays fast |
| #2012 | take | `Tee-Object` writes like `tee`. No false alarm found. | 4 red cases on the base; 11,504 cases compared |
| #2018 | take | Rollback refused when the user had added text outside the Beyin block. The text now stays, every unclear case still refuses. | 2 red tests on the base; update, edit, rollback, update, uninstall with really different blocks (CRLF, BOM, symlink, moved block, crash at four points): no user text lost |
| #2020 | take with a correction | The error that stops an update did not name the file. Correction: the same with `agents_block` excluded and for JSON that is no object; "Nothing was changed" became "This file was not changed", since a recovered update or an index option can write before. | 1 red test on the base with 4 files, 2 without the correction |
| #2028 | take with a correction | With code page cp1252 the bridge reported an error after it was installed. Correction: a Linux folder name that is not UTF-8 failed with the pull request and is escaped now, a terminal keeps its encoding, an embedded call leaves the caller's stream alone. | 4 red cases on the base, 4 without the correction; 5 bridge test modules pass |

Full offline suite on Python 3.13 (Linux), once, on the final code: 529 modules, 8822 tests, 208 skipped, 527 modules pass, 2 fail with one test each. Both fail the same way on the untouched base in this container (3 of 3 runs), so they are not from this branch, but they need a look before the release:

- `v3_extras_kapak_codex_sandbox_test`: `test_a_signal_while_the_run_winds_down_after_an_error_still_stops_the_agents` ("uret.py ended before the slow job finished")
- `v3_uninstall_user_text_test`: `test_uninstall_plans_under_the_lock_a_concurrent_install_needs` (the test's stand-in for `sqlite3` has no `DatabaseError`, which `locked()` in `beyin_v3_update.py` now reads)

`scripts/evaluate_v3.py` ends with exit code 0.

Closed: none. For the owner: none.

## Good to know

- #1970: `docker-compose exec web rm ...` stops now like `docker exec web rm ...` already did. People who clean containers that way meet the gate more often.
- #2018: after a rollback that changes the block, a file with mixed line endings has CRLF everywhere. A plain update already makes them all LF.
- Issues #1994, #2017, #2019 and #2027 carry a comment that asks people to paste a malicious PowerShell command. The comments should be removed; nothing from them was run.
- `test_check_is_read_only_with_available_version` in `v3_update_test` fails when it runs alone, on the base too. It passes in its module.

## Not checked

- Real Windows, macOS, PowerShell and Docker. Windows paths, code pages and PowerShell commands were only given to the functions as text or simulated with `PYTHONIOENCODING`.
- A real editor or voice session for #2010, only synthetic transcripts.
- Why the two tests above fail on the base, beyond their error messages, and whether they fail on other machines.
- Python 3.12 and 3.14. The full suite ran on 3.13 only; on 3.11 only the test modules of the pull requests ran.
- Still open, as on the base: `docker-compose run ... rm`, `Tee-Object -FilePath:a.py`, `cd` inside a `bash -c` script, rollback of a first install after an edit of `AGENTS.md`.
