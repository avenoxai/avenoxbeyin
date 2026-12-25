# 3.36.0: the combination, 3.35.0 against 10a6d4fc

No leak of private text or secrets was found. One regression that can cost a user text was found; it and three more text-loss
cases are patches, because they are under template/.claude. **Please apply patches/2153.patch and patches/task-update.patch
before the release**; both are new since 3.35.0. The other three patches close gaps that 3.35.0 has too.

## In as commits, each with a test that fails without it
- `fix(sync)`: since #2121 a typed `beyin.py sync` takes the hook queue under the user's umask, so hook-health.json (it can name
  notes) went from 0600 to 0644. New since 3.35.0; low, the state folder itself is 0700.
- `fix(install)`: uninstall left AGENTS.md, CLAUDE.md and the client settings at 0600. Same in 3.35.0; low.

## Only patches (each applies alone and all together with `git apply`, tests included)
I wrote these directly as patches and never tried the edit in template/.claude, so that no window could stop the session.
- `2153.patch`, **regression**: during a stopped rebase, devices --plan advised `git checkout <branch>`. After a committed
  resolution that leaves the merged text behind. Also: the advised `rebase --abort` now says that it erases later changes.
- `task-update.patch`, **new for hand-written tasks**: the update deleted the # comments in the header (af7f2ad6 opened this
  path; 3.35.0 refused the file). It is refused now, with what to do. This also refuses commented tasks that have a revision;
  3.35.0 updated those and lost the comments. If you prefer another way out, this is the one to decide.
- `2137.patch`: compaction moved cards into a monthly archive that itself held conflict markers; keeping one side lost them.
- `2093.patch`: a card whose closing line a merge dropped made every later checkpoint of that session fail.
- `2117.patch`: with auto sync off, the global bridge and Kapı links dropped [kaydetme] (Claude, Antigravity).

## Numbers
- Full suite with all commits and patches, Python 3.13: 535 modules, 1 failed: v3_extras_kapak_codex_sandbox_test, which fails on
  the untouched base here too. The devices, checkpoint, archive guard and sync tests also pass on 3.11 and 3.12.
- Search: 1,500 prompts in 3 modes on 616 synthetic notes; 7 answers differ, all empty before and now with a note, all
  four-letter genitives (kiranın, vadenin, deponun; a14f68e1, 3df884d0).
- Privacy: 38 header variants, all secret types, 8 clients' hooks, web, Kapı, workspaces: nothing opened. [kaydetme] now also
  holds in Hermes and Antigravity, where 3.35.0 lost it.
- Data: 3.32.0, 3.33.0, 3.34.0 and 3.35.0 through install, use, update, rollback, update, uninstall; stops at 9 points of an
  update and 8 of an uninstall; 15 remote setups: user files stayed, nothing went to a remote that was not chosen.
  Interleaved cards: 0 of 3,776 updates lost text (3.35.0: 391 of 3,751).

## Left out, and why (all the same in 3.35.0, no text lost unless said)
- [kaydetme] in backticks or a quote also counts; documented nowhere. Erring to private is the safe side.
- A session goal from before a later [kaydetme] stays in the state folder; the docs say earlier records are not deleted.
- OpenCode bridge and Pi bridge get no prompt text, so they cannot see the marker; they also write no trace.
- gecmis-import takes chats that contain [kaydetme]; its docs promise only date and keyword filters.
- Uninstalling on one of two computers removes the shared AGENTS.md block; the other then refuses update and uninstall.
- After a stopped state move `recover` can answer "noop"; running the installer with --state finishes it.
- Some advised git commands fail harmlessly: unborn branch, no remote, a branch not fetched yet, `git am`.
- The letter-case check does not see İ/i, I/ı or NFC/NFD pairs. On macOS an NFC/NFD pair may be one file: not reproduced.

## Not checked
- Real clients, real Windows or macOS, case-insensitive disks, PowerShell installers, hosted git services, Python 3.14.
- A real power cut or full disk, two processes writing at once, very large vaults.
- Yakala's network and window parts, the Hatırla window, web write actions, search and recap with --project.
- OpenCode when its opening hook times out: from the code, a marker in that first message may be lost (as in 3.35.0).
- VERSION, release notes and package lists are untouched. Nothing asked for an approval.
