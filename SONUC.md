# Result: a vault inside OneDrive, Dropbox, iCloud or Google Drive on Windows

Base `claude/merge-branches-3-37-0-9fpgw3` at 1ceb682d. VERSION and release notes untouched. Synthetic data only, everything on Linux: **nobody has tried this on a real Windows machine yet.**

## The cause
- Proven (CPython 3.11 and 3.14 source): `os.lstat` keeps `st_reparse_tag` only for symlinks and junctions. For any other reparse point it opens the file itself, so the tag is 0 while `st_file_attributes` can still have 0x400. Two exceptions: `os.scandir` entries carry the cloud tag, `os.fstat` never has a tag.
- Proven (public reports): OneDrive files and folders show as `ReparsePoint` to programs that see the mark (PowerShell in claude-code #30928; Go, PHP and Arduino had the same bug).
- Only likely: that a given user's python.exe sees the mark. bpo-39312 says Windows hid it from python.exe in 2020. That may be why no user has reported this. I read that issue only as a search summary.
- Google Drive's disk reports 0 links (#1163). That it refuses hard links is likely, not proven.

## What broke before (72 steps, same vault in a plain folder, OneDrive, Google Drive)
- OneDrive: `note-edit` refused every note. `checkpoint` did not save card or threads, and still ended with exit code 0. `recap`, `triage`, `doctor` and `journey` lost open threads. The panel's memory, rules and skills lists were empty.
- Google Drive: the panel's lists were empty. Rüya refused its own files if they were on that disk.
- Not affected: install, sync, hooks, Yakala, phone capture, update by reinstall, rollback, uninstall.

## What changed
| Commit | What |
|---|---|
| 2ccc90a8 | Links are recognised by the tag, not the attribute (12 modules, 4 extras). A link count of 0 is accepted, 2 or more is still refused. |
| 26e9d0c6 | `note-edit` accepts a note set to "Always keep on this device" and one with Dropbox's own mark. Hidden, encrypted and read-only notes and foreign streams stay refused. |
| 6d1f3405 | Undoing a session that created a note works without hard links. Rüya's remaining link counts. |

Product code: 32 files, 78 lines added, 73 removed. Real symlinks and junctions stay refused; both are tested. Four fakes in two older tests had the attribute without a tag; they now have the tag that a real link has.

## Numbers
- Walk of 72 steps on the repaired code: OneDrive and Google Drive give the same result as a plain folder, apart from times, random ids and whether `npx` is found.
- Full suite, 628 modules. Plain folder (Python 3.11): 626 pass. The other two fail on the untouched base as well: `v3_checkpoint_threads_heading_nfd_test` (expects two values, gets three) and one stop test in `v3_extras_kapak_codex_sandbox_test` (in this container).
- OneDrive (3.13, everything the tests write is in the cloud folder): the same two and `v3_yakala_alias_identity_test`, see "Left out". Two more failed because the simulated file info was incomplete; corrected, both pass. This run began before 6d1f3405; the modules that commit touches were run again and pass.
- Google Drive (3.13): 19 modules fail. Causes: the two above, the Yakala one, tests that need real hard links or a count of 1, and state files or client settings that the tests put on that disk and that normally are in the home folder.
- New tests: 8 in `tests/v3_cloud_vault_test.py`, simulation in `tests/cloud_folder.py` (works in child processes). Green on 3.11, 3.12 and 3.13; those that run on Linux fail on the old code.

## Other habits of such a service (simulated)
- Online-only file, 5 s to open: nothing lost. Session start 5.4 s; a prompt stops at its limit (3.9 s) and says that no note was added; sync 20 s. Normal afterwards.
- Online-only file without internet: sync names it, it leaves the index and comes back at the next sync.
- Locked file: the existing wait (under 1 s) covers it. A longer lock gives an error; the note stays as it was.
- `Not (1).md` is listed as a possible copy. `Not-LAPTOP-AB12.md` is not: it counts as a normal note. A copy with the same `id` takes both notes out of the index, with a warning. Named, not repaired.
- Long paths: Beyin's own names need at most 76 characters, so with an 83-character vault folder about 175 remain for the person's names. Calculated, not tried on Windows.
- "Free up space" probably makes the next sync download those notes again (from reading the code).

## To try on a real Windows machine with OneDrive
1. `py -3 -I -c "import os; i=os.lstat(r'NOTE.md'); print(hex(i.st_file_attributes), hex(i.st_reparse_tag), i.st_nlink)"` on a synced note, an online-only note and the vault folder. 0x400 with tag 0x0 confirms the cause.
2. `note-edit`, `checkpoint` and `recap --human` in that vault; the panel's memory list.
3. `note-edit` on a note set to "Always keep on this device": does the green mark stay afterwards? It may be lost.
4. The same edit in a Dropbox folder.
5. On Google Drive's disk: `note-edit`, and undo a session that created a note.
6. `py -3 tests\v3_cloud_vault_test.py` (one test runs only on Windows).

## Only a patch
Nothing.

## Left out on purpose
- `beyin_v3_observations.py`: reads through `os.fstat`, where the attribute is the only sign of a link. It matters only if someone puts the state folder into the cloud folder.
- `beyin_v3_receipt_preview.py:56` (state database), `beyin_v3_bridge.py:1842` (client settings), `compile.py` (V2): not in the vault, or harmless.
- `beyin_v3_yakala.py` `_agent_disk_parts`: finds a name typed in other upper or lower case by the file identity in the folder listing, which Windows leaves empty there, inside or outside OneDrive. From reading, Yakala then refuses that name; nothing is mixed up.
- `com.dropbox.ignored` stays refused: the person set it, and a replacement would lose it.

## Not checked
Real Windows and macOS, real OneDrive, Dropbox, iCloud and Google Drive, Python 3.14 (source read only), child processes started with `-S`. If another program saves a note in the instant an undo moves it on Google Drive's disk, that new text ends up in the undo folder and not in the note.
