# Result: what a person sees and touches (e32 to e37), for 3.39.0

Base: 7c712981. Product code grows by 87 net lines (505 added, 418 deleted; budget 250).

## In

| From | What is in | Measured |
|---|---|---|
| e35 | Panel: a folder excluded since the last sync disappears at once from search, tasks, review and preview | Base still showed its note and task until the next sync |
| e34 | A new hook event is queued without waiting for the index | Index held by a lock: base queued 0 of 4 (1 s wait each), now 4 of 4 (about 1 ms). Real sync of 14,000 notes: base lost 1 event, now 0 |
| e34 | Windows without `py` is told `python` (CLI, hooks, installer, SETUP-WINDOWS.md) | Simulated only |
| e36 | An empty "Neden" stays empty; `_(not yok)_` no longer gets into the notes | Old and new version read each other's cards |
| e37 | Kisi.md: Obsidian fills in the dates | Not opened in Obsidian |
| e33 | `sync` rebuilds an index it finds damaged and keeps the old file as `memory.sqlite3.bozuk`; `sync --full` also finds damage a plain sync never reads | No vault file changed, same search results, summaries and hand edits kept |
| e32 | Messages of beyin_entry.py, beyin_v3.py and the Hatırla window have Turkish letters; clearer text for `ara` without words, no result, and `ayarlar` | About 45 commands on cp1254, cp437 and ascii consoles: no lost letters |

## Where which side won

- e32: my own version, almost no new lines. Its audit script and MESAJLAR.md are out.
- e33: no `onar`. It failed on a damaged index without a reason and did nothing for damaged preferences. `sync` and `hook-reconcile` already cover the rest.
- e35: the page "Bugün" of this branch is calmer. Only the privacy fix was taken.

## A contract that changed

`scheduled-check` used to repair nothing. Its `sync` can now rebuild the index. It reports that once with exit code 4, so a failing disk is not hidden. PREFERENCES.md says so, and the old test was changed on purpose.

## The independent attack

It found 9 points. Fixed: excluded folders came back when index.json was unreadable too (now refused), advice that went in a circle, a race between two syncs, an overwritten `.bozuk`, another vault's index being moved, old quotes in UPDATE.md and JEV.md.

## Left for the maintainer (patches, both apply on this head)

- `patches/panel-arama-siniri.patch`: a just excluded folder can use up the 20 search results of the panel.
- `patches/rehber-tam-metin.patch`: guide and skill quote a message in its old spelling. Apply both files together.

## Known and open

- `py -3` is still fixed in beyin_v3_companion, _releases, _update and _user_launcher (under template/.claude/).
- A rebuild starts task revisions at 1 again and drops the event history; both stay in the `.bozuk` file.
- `.bozuk` files are never deleted. They can hold text that was forgotten or made private later.
- Many messages of Yakala, Jev, audit, ingest-server and scheduled-check still lack Turkish letters.
- An event with an id from the client still waits up to 1 second for a locked index, as before.
- Commits 48195c9e and 399e3261 are not green alone; the tests follow in later commits.

## Left out

- Ideas for later: light theme of the panel, Bases views, Turkish help for the search options.
- No: graph filter and the other templates (e37), `& '...'` quoting (breaks cmd.exe) and the `-I` change (e34), removing the headings of captured cards (older versions read them).

## Tests

- Full suite, Python 3.13, clean clone of 91cbe5a4: 655 modules, 8 failed. Seven expected old texts; they were corrected and rerun green, the whole suite was not repeated. Product code is unchanged since that run.
- The eighth, `v3_extras_kapak_codex_sandbox_test`, fails here on the untouched base too.
- Python 3.11: 15 of the affected modules are green, 6 of them with the temporary folder behind a link.
- The new tests for each piece fail on the base code.

## Not checked

Real Windows, macOS, Python 3.14, real Obsidian, a real Codex or Claude Code session, a read-only state folder, a damaged index held by another process.
