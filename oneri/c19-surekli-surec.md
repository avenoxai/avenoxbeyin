# Should Beyin keep a hook process alive?

## Verdict

For Claude users with a ready index, a resident helper saved an estimated 275–303 ms per six-event session in two synthetic benchmarks.
It cut foreground CPU time by 47% in both runs, but it also returned a note during an interrupted update when the current hook stayed quiet.
Merge the benchmark only and keep fresh hooks with the existing background warm-up.

## Measurements

Run each command separately from the checkout on macOS or Linux.

```sh
python3.14 -I -B bench/resident_hook.py --notes 250 --repeat 9 --passages ready
python3.14 -I -B bench/resident_hook.py --notes 250 --repeat 9 --passages missing --first-sync
python3.14 -I -B bench/resident_hook_test.py
```

macOS, CPython 3.14.10. Medians in ms. Each total is the median of the sums within individual sessions.

| Starting state | Approach | Opening | First search | Opening + search | Follow-up | Other search | Edit hook | Stop | Six events | Child CPU |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Ready | Fresh today | 91 | 100 | 191 | 85 | 93 | 67 | 68 | 616 | 445 |
| Ready | Helper estimate | 112 | 43 | 153 | 27 | 35 | 24 | 24 | 267 | 238 |
| Ready | Prefetch | 102 | 90 | 190 | 87 | 92 | 71 | 73 | 535 | 444 |
| Ready | Direct socket | 82 | 21 | 102 | 8 | 16 | 3 | 2 | 132 | — |
| First sync | Fresh today | 99 | 187 | 293 | 115 | 127 | 72 | 75 | 682 | 541 |
| First sync | Helper estimate | 115 | 130 | 239 | 29 | 47 | 24 | 24 | 376 | 325 |
| First sync | Prefetch | 227 | 107 | 331 | 101 | 112 | 82 | 61 | 795 | 563 |
| First sync | Direct socket | 86 | 107 | 195 | 8 | 22 | 3 | 2 | 235 | — |

In the first run, both profiles favored the helper in 9/9 paired sessions. Median paired savings were 275 and 324 ms. Subtracting independent medians gives different numbers on this busy host.
The ready helper recouped startup by the first search in 8/9 pairs. Restarting after the opening cost 129 ms for that search versus 43 ms hot and 100 ms fresh. The first-sync equivalents were 224, 130 and 187 ms.

Repeating the ready command gave 1,284 ms fresh, 777 ms modeled helper, 1,657 ms prefetch and 421 ms direct. The helper won 8/9 pairs, saving a median 303 ms. Its opening plus first search took 567 ms against 537 ms fresh.
CPU medians were steadier at 514 ms fresh, 272 ms helper and 536 ms prefetch. All operation counts matched the first ready run. Treat absolute wall times as host-dependent.

### Work counted separately per six events

| State and approach | Beyin code opens | Code bytes | Markdown read opens | SQL statements | DB connections |
|---|---:|---:|---:|---:|---:|
| Ready fresh | 226 | 15,147,716 | 10 | 174 | 33 |
| Ready helper | 59 | 3,560,970 | 10 | 174 | 33 |
| Ready prefetch | 230 | 15,405,057 | 10 | 176 | 34 |
| First sync fresh | 226 | 15,147,716 | 474 | 1,134 | 36 |
| First sync helper | 59 | 3,560,970 | 474 | 1,134 | 36 |
| First sync prefetch | 230 | 15,405,057 | 706 | 1,638 | 41 |

Each untimed pass uses the same guarded import wrapper. Audit events count read opens and sum sizes of opened Beyin sources and compiled cache files. These are logical bytes. SQLite trace callbacks only count statements.
The helper avoids repeated imports. It still starts six clients plus one helper, checks the same Markdown and runs the same SQL. Median peak helper RSS was 38.8 MiB ready and 39.6 MiB after first sync.

## Implementation and review

- `bench/resident_hook.py` copies the product scripts to a private temporary vault with an isolated home. It generates 250 synthetic notes including a private decoy, plus companion files. No installer, network, personal state or product changes.
- Ready uses two real syncs separated by the two-second signature window (233 settled sources), plus a built passage index. First sync has zero settled signatures and no passages. Both keep the normal compiled module cache hot.
- Each round rotates arm order and restores identical state. The Claude workload covers SessionStart, two Turkish searches separated by a continuation, an Edit notification without a file change and Stop.
- Fresh runs the actual Python entry point. Prefetch calls `beyin_v3_passage.warm` in the opening process if the cache format is absent, before any prompt. The opening pays for that work.
- `bench/resident_peer.py` runs the hook serially on a Unix socket under a mode 0700 directory. The driver starts the helper for the first request of each session. It reuses imported modules, opens stores per event and exits after 120 idle seconds or an explicit end.
- To stay within two processes, the driver measures spawn to ready once and dispatch per event. After shutdown it replays the same bytes through fresh Python `-S` clients against an echo socket. The estimate adds those wall times, including IPC once. Direct socket measures the optimistic ceiling with an already running caller, saving 79% on the first ready run and 67% on repeat.
- All arms set `BEYIN_V3_NO_SPAWN=1` to isolate foreground work. One independent real worker after opening and search took 86 ms ready and 187 ms after first sync. Normal hooks can overlap imports and sync, so these worker times cannot simply be added to the table.
- `bench/resident_hook_test.py` covers output checks, operation counts, both signature states, opt-out, an internal note turned private, idle exit, stale socket and interrupted update. All seven tests passed on the repeat. Ordinary runs matched parsed replies except the clock and matched queue entries except timestamps.

### Failure cases a reviewer should examine

| Case | Effect and required behavior before any pilot |
|---|---|
| Interrupted update | Reproduced in the test. With `update-journal.json` and the hook body moved aside, fresh returned `{}` while the resident still served `notes/b.md`. This blocks shipping. |
| Completed update or rollback | A journal can disappear between requests. Coordinate dispatch with the updater, drain before replacement and bind the endpoint to the installed code generation. Retire mismatches before handling payloads. |
| Two vaults or two starts | Scope by user, canonical vault and state, client, session and generation. Elect one owner atomically. Never let prompt data select another vault or delete an unverified endpoint. |
| Sleep, crash or idle | A socket may outlive its peer. Recheck expiry on resume, bound connect time and use the ordinary hook on failure before sending. After sending, a lost reply is ambiguous. Replaying writes could duplicate checkpoints or suppress later context. |
| Windows and antivirus | A named pipe needs a user-only ACL, remote access disabled and bounded waits. Scanners may delay a new interpreter or block its pipe. Keep fresh hooks available, with no TCP fallback or antivirus exclusions. |
| Permissions and privacy | A helper launched outside a sandbox may retain broader access. Never cross permission boundaries. Verify peer identity, reread policy and source visibility, honor opt-outs, keep prompts out of logs and discard process caches on exit. |

## Next steps by value

1. **Reduce fresh imports (M).** Edit and Stop alone opened 50 code files totaling 3.68 MB. Trace imports from `beyin_v3_hook_main.main` through `resolve_state` and defer unused retrieval code. Target fewer opens while preserving every queue entry and reminder.
2. **Profile the normal worker (S).** An unchanged sync took 86 ms, so eliminating one redundant launch could save up to that much before overlap. Measure launch, sync and foreground overlap on an isolated runner before optimizing the part that actually blocks delivery.
3. **Only revisit reuse in an existing long-lived client (L).** Direct calls could avoid about 20 ms of client startup per warm event. Start with a read-only query, enforce update and vault isolation, and require the interrupted-update test to return the same quiet reply as fresh.

## Tried and rejected

- A resident default saves real CPU, but an idle restart can erase a search's gain. The stale response and additional private process make that trade unacceptable today.
- Synchronous prefetch lost 46 ms paired on ready sessions despite its lower unpaired total. It lost 206 ms paired on repeat. At first sync it reduced median search time by 80 ms but added 128 ms to opening and another 232 Markdown opens overall. Keep the existing conditional background warm-up.

## Not checked

No live vaults or agent hosts, installed shell wrappers, concurrent sessions, full worker overlap, network drives, actual suspend, antivirus, Windows pipes or Linux runs. The POSIX prototype assumes a known endpoint and omits production discovery and authentication costs. No full suite was run.


# Second opinion of another lane

MERGE

Merge the corrected benchmark only. Keep fresh hooks and background warm-up.
This lane changes no installed code. Users get no speedup from merging it.

## Independent measurements

I alternated fresh and resident runs on macOS with new Turkish notes about a
puppet workshop and a silk exhibition, different prompts and a private decoy.
Each pair began from the same saved index. Times are medians in milliseconds.
The helper estimate includes startup and separate client replay. Savings are
the median of within-pair differences, so subtracting columns can mislead.

| Ready index | Six events fresh / helper | Paired saving | Wins | Child CPU saved | Fresh / hot / restarted search |
|---|---:|---:|---:|---:|---:|
| Author, 250 notes, Python 3.14 | 616 / 267 | 275 | 9/9 | 47% | 100 / 43 / 129 |
| Author, repeat | 1284 / 777 | 303 | 8/9 | 47% | — |
| Review, 67 notes, Python 3.11 | 303 / 172 | 95 | 7/7 | 44% | 51 / 27 / 98 |
| Review, 413 notes, Python 3.14 | 510 / 302 | 185 | 8/9 | 45% | 85 / 46 / 121 |

Opening was slower in all 16 review pairs. Through the first search the
helper saved just 6 and 5 ms, winning 5/7 and 5/9 versus the author's 8/9.
Most users would barely feel that. Repeated searches can benefit. In a separate
413-note check after repairs, real clients called an already warm server in
the driver process. Search saved 73 ms paired (8/9), excluding helper startup.

At first sync with 137 notes the helper saved 255 ms paired over six events
versus the author's 324. Synchronous prefetch cost 40 ms paired and 138 extra
Markdown opens. The author counted 232 extra opens at 250 notes.

## Repairs and limits

I reproduced a stale note and one extra queued event both during an interrupted
update and after replacing the hook body without a journal. Fresh returned {}.
I removed the test that required stale output. The benchmark helper now replies
quietly and exits on a journal or a missing or changed hook body. Tests check
the queue stays untouched, including when only a dependency disappears mid-update.
I added paired first-search reporting and checks for private paths and content
in replies and queue entries. All 11 focused tests passed on Python 3.11 and 3.14.

Ordinary paired replies and queue entries matched after clock normalization.
Neither arm answered “peki bunun kaynağı ne” in the small vault. No private
decoy surfaced. Workers were disabled during timing and Edit changed no file.
The guard can miss a dependency replaced between requests or an update during
dispatch. Windows, real upgrades and rollbacks, and launcher overhead remain untested.

## Single next step

Measure deferring retrieval imports in fresh Edit and Stop hooks, requiring
identical replies and queued events after a real synthetic edit.
