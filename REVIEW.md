# Review for 3.35.0

Base: `maint/taban-20261225b` (a0f2ee1c). For every pull request the new tests fail on the base and pass with the change on Python 3.11 and 3.13. An independent agent tried to break each decision.

| Pull request | Decision | Reason | Proof |
| --- | --- | --- | --- |
| #1950 | take with a correction | A selection added later to a mail card is now read. On the base all Gmail messages of an account shared one card, so this alone would have filed one mail's text under another. | Gmail thread is part of the card identity, repeated selections read once, note on later Gmail selections: `test_two_gmail_threads_never_share_a_card`, `test_later_mail_selection_is_not_repeated_and_names_the_doubt` |
| #1952 | take with a correction | One page no longer opens two cards. `utm_*` was too wide (`utm_zone` is a coordinate), and with two old cards a new note could land on the finished one. | About 800,000 fuzzed addresses without an exception; 10,000 identities in 0.16 s. `test_parameters_that_only_look_like_trackers_still_choose_the_page`, `test_the_card_with_this_very_address_gets_the_new_note`, `test_documented_trackers_are_the_ignored_ones` |
| #1954 | take with a correction | Waiting for a heading really waits. The timeout then said "no new message" while others were unread. | Runs on synthetic hives; the timeout names the count: `test_waiting_for_a_heading_is_not_ended_by_another_heading` |
| #1956 | take with a correction | An empty request no longer costs money. The error now also says where the text belongs. Rows that relied on the brief alone (undocumented) are now refused before any spending. | `--kuru` runs only: `test_common_brief_does_not_fill_in_a_missing_prompt` |
| #1962 | take | All files the user hands over are read with or without a BOM; nothing changes without one. | `test_request_lookup_and_errors`, `test_style_file_with_a_bom_reaches_the_prompt_without_it` |
| #1987 | take | A BOM is not part of the note; token, size limit and trust marks stay the same. | Base and candidate compared on a real local server; `test_utf8_bom_is_not_part_of_the_capture` |
| #2003 | take with a correction | The documented reset survives PowerShell 5.1. The `--note-language` help had the same trap. | Run in a throwaway install: `test_documented_inbox_reset_survives_windows_powershell`, `test_preferences_help_names_the_form_powershell_passes_on` |

## Test runs

The full suite ran once on 3.13 with all corrections in place, before `REVIEW.md` and `replies/` were added: 527 of 529 modules passed. The other two each fail in one test, and the same test fails on the untouched base in this container:

* `v3_extras_kapak_codex_sandbox_test`: `test_a_signal_while_the_run_winds_down_after_an_error_still_stops_the_agents`
* `v3_uninstall_user_text_test`: `test_uninstall_plans_under_the_lock_a_concurrent_install_needs` (`database is locked`)

Their cause was not looked for. `scripts/evaluate_v3.py` passed on 3.13. The test modules changed by these pull requests also passed on 3.11 at the final code.

## Not checked

* Windows and macOS: everything ran on Linux. No real PowerShell 5.1 or cmd.exe, so #2003 rests on the known behaviour, imitated by leaving the value out.
* The full suite on 3.11 or 3.14.
* Real Gmail, Web Clipper or browser pages; the Gmail address form is from knowledge and synthetic addresses.
* Image services and models were never called.

## Left as it is

* Old Gmail cards that already hold several mails are not split, only marked with a note.
* A line the user quotes with `>` in a note on a mail card is read as a selection.
* kulak-goz still stops with a traceback on a request or style file saved as UTF-16 or cp1254 (also on the base).
* #1951, #1953, #1955 and #2002 carry spam comments with a PowerShell command that fetches and runs a remote script. Nothing was run; the owner should delete them.
