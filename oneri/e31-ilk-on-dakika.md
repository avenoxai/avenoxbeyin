# Verdict

First-time macOS and Windows users can now get a saved note, an answer and its source in one setup chat, with 11 modeled actions instead of the README’s 22.
Across seven paired macOS runs, the local commands fell from nine to six and median time fell from 5.12 to 3.48 seconds.
Merge the text and installer changes together, publish the matching beyin.md with the README, and treat live clients and Windows timing as unverified.

## Walkthrough

Baseline `b29a5981a`. Start at the top of the README with a signed-in folder-capable app in the background, no notes, Python ready and one folder trust prompt.
Count one click, shortcut, contiguous typing burst or submit per action. Use the same folder picker and one combined reply to three introductory questions. Reading and decisions are separate. This is a walkthrough, not a user study.

| Action in order | macOS | Windows | Old | New |
| --- | --- | --- | ---: | ---: |
| Jump to setup | Kurulum | Kurulum | 1 | 0 |
| Copy message, switch app, open picker, pick parent | Copy, ⌘Tab, Open Folder, location | Copy, Alt+Tab, Open Folder, location | 4 | 4 |
| Create, type name, confirm, open | ⇧⌘N, Beynim, Create, Open | Ctrl+Shift+N, Beynim, Enter, Select Folder | 4 | 4 |
| Review and grant folder trust, paste, send | Approve, ⌘V, Return | Approve, Ctrl+V, Enter | 3 | 3 |
| New chat, type Tanış prompt, send, type answers, send | Same | Same | 5 | 0 |
| Type save prompt, send, new chat, type recall prompt, send | Same | Same | 5 | 0 |
| **Total to the example answer with source** | | | **22** | **11** |

- The old agent recipe could search sooner than the README exercise. With a single reply after setup, that shortcut costs 14 actions, or 15 with its session restart. The new path saves 3–4 against that route. It moves the cross-chat test after the first result.
- Codex CLI review adds typing `/hooks`, submitting and approving the reviewed commands once in this model, taking 22 to 25. The new explicit search needs no hook. Honor any earlier client prompts. Add one action, one decision and one wait per extra approval on either OS. Subtract one when folder trust is absent.
- Decisions, 9 → 4 on both systems. Keep assisted/manual, empty/existing, location and trust. Supply a folder name and example, defer choosing a substitute example, form of address, field of work and desired assistance. Codex review adds one when shown. Existing notes always add a scope decision and reply before installation.
- Potentially unfamiliar terms on the visible guided route, counted once by concept, excluding app names and optional sections. Mac 19 → 3. Keep command, terminal and Python. Move AI, istemci, ajan, Markdown, oturum, Obsidian, metin editörü, Git, pip, API anahtarı, sunucu, vault, kararlı paket, checksum, hook and skill out of the way.
- Windows 23 → 3. The former translation detour also exposed `python3`, `py -3`, `~/Beynim` and absolute paths. Add one for `/hooks` in the Codex branch. Actual vocabulary varies by person.
- User shell commands on the guided route stay 0 → 0. Manual fallback previously printed seven Mac lines (version, cd Downloads, shasum, cd package, mkdir, plan piped through json.tool, install) and seven Windows lines (version, mkdir, Get-FileHash, Get-Content, plan, install, doctor). Windows also required getting into the right folders.
- On both systems count five send-to-answer waits → one, and two extra chat openings → zero. Shared waits are the picker, app permissions, guide, release lookup, ZIP, checksum, verification and extraction. Missing Python adds an OS install and possibly approval. Local command waits are below. Model, network, UI and Windows durations are unknown, not zero.
- The [Turkish screen script](docs/v3/ILK-ON-DAKIKA.md) includes recovery and a [six-action design](docs/v3/ILK-ON-DAKIKA.md#taslak) even against the 14-action shortcut. Copy, switch, paste, send, confirm new destination, trust. The proposed client controls are not shipped.

## Offline measurement

Run `python3.14 -B bench/first_recall.py` from this checkout. On Windows use `py -3.14 -B bench/first_recall.py`. Seven alternating pairs, a new synthetic home, state and vault per run, same installer and UTF-8 example on both sides. No Git, downloads, background worker, model, profile entry or GUI. The old side replays the former command sequence, not a different build.

| Local command or work | Before | After |
| --- | ---: | ---: |
| Python version, plan, install median ms | 28, 711, 1399 | 13, 246, 860 |
| doctor, preferences, Jev status median ms | 1249, 400, 298 | 857, deferred, deferred |
| note-create, sync, context median ms | 486, 471, 485 | 638, removed, 365 |
| Save through sourced answer, median ms | 1358 | 990 |
| All local commands, median ms | 5119 | 3483 |
| Total calls / stdout bytes | 9 / 9687 | 6 / 8021 |
| Save and search calls / stdout bytes | 3 / 1390 | 2 / 1103 |

Each total is a median of per-run sums. Six of seven pairs improved overall. The unchanged install also varied widely, so rely on work counts over the 32% timing difference.
The old guide was ambiguous about planning in an empty folder. Both measurements include it. Both verify returned source, file hash and body. The command counts exclude client-specific tools for file handling and any optional work after recall.

## Changes and review

- `README.md`, `SETUP-WINDOWS.md`, `SETUP-V3.md` and `beyin.md` separate an explicitly requested fictional picnic from updates and existing notes. Review the empty-folder boundary, pre-install exclusions, package verification and user-controlled trust.
- `doctor` reads preferences and reports Jev. Keep detailed commands for existing installs or ambiguous results. A successful `note-create` already indexes the note. Only its immediate second-process search uses `--no-sync`. Require matching source and SHA-256 plus supporting text. Never infer success from the prompt.
- `scripts/install_v3.py` offers a pasteable message in terminal output on companion initialization. This marks starter setup, not proof of an empty folder. The installer writes no demo, and piped JSON is unchanged. The optional example stays in the folder if requested. Manual users let their agent choose the place.
- The synthetic test also sends the README follow-up to installed Claude and Codex prompt adapters in new sessions. Both include the place, reason and source. Marking the note private with the index unchanged hides it from search. Replaying creation cannot overwrite it.

Run these focused checks separately with Python 3.11–3.14.

```sh
python3 -B tests/v3_user_docs_test.py UserPagesTest ShownCommandsTest.test_first_chat_finds_the_saved_example_in_a_separate_process ShownCommandsTest.test_the_shown_plan_names_the_folders_as_the_pages_say
python3 -B tests/v3_ilk_kullanim_kurucu_test.py FirstMessagesTest.test_first_install_offers_one_optional_chat_message_before_automatic_recall FirstMessagesTest.test_a_terminal_gets_sentences_and_a_pipe_gets_json FirstMessagesTest.test_the_result_names_folders_that_are_not_searched_and_the_companion
python3 -B tests/v3_public_entry_test.py
```

## Next steps in value order

1. **S · Verify the public handoff.** Prevent a stale recipe from sending users into the old interview. Compare the published guide with the release copy, then replay the README message in one clean Claude and one Codex installation per OS.
2. **M · Test the six-action design.** Save five more actions in the model. Prototype the destination confirmation and collision screen in the client, then have five first-time users per OS try it. Log only step numbers, waits and success.
3. **S · Reduce the plan shown to agents.** Potentially save several KB per setup. Measure the size of the planned file list alone, then prototype a summary retaining exclusions, conflicts, other hooks and trust warnings.

## Rejected and unchecked

- An initial search-only change saved local recall time but left total medians at 6.44 vs 6.45 seconds. Removing duplicate fresh-install checks addressed that extra work. Automatic seeding or importing would put fiction in existing notes or expose personal data without a choice.
- No live website, network, paid model, Windows host, real user study or full suite. Adapter input is synthetic. An explicit lookup cannot establish automatic delivery. No new desktop UI or installer switch.
