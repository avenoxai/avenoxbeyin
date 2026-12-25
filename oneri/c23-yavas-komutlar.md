# Verdict

On 5,000 synthetic notes, `context` users waited 457 ms instead of 1,047 ms, with Markdown opens falling from 4,782 to one. Median `triage` time fell 72% and `moc` time fell 34%, though both still took over a second. Merge the three speedups now and keep the half-second target open for six of the eight supported commands at this size.

## Measurement

I compared the runtime from b29a5981a with this lane using CPython 3.14.10 on shared macOS.
The harness alternates versions for seven fresh processes each and reports median wall time,
including startup and output capture. A separate run counts Python Markdown read opens and realpath calls.
Git was absent from the synthetic PATH. The process counter stayed at zero for all nine commands.
Each vault has 20 knowledge folders, short Turkish notes with one link each, 252 rotating dates,
every 23rd note private, an installed-layout launcher, a warm code cache and a twice-synced index.
I used `beyin.py COMMAND --human`, checked that `context kalibrasyon42` hit not42.md, and moved
each generated MOC outside the vault before the next sample. `status` exits 2 and suggests doctor.

Each pair is before → after. Single work counts stayed the same.

| Command | 300 notes (ms) | Opens | Realpaths | 5,000 notes (ms) | Opens | Realpaths |
|---|---:|---:|---:|---:|---:|---:|
| doctor | 265.9→252.0 | 586→300 | 457→172 | 1602.3→739.4 | 9782→5000 | 4953→172 |
| recap | 149.5→130.7 | 286→0 | 326→41 | 1817.5→1727.8 | 4782→0 | 4822→41 |
| triage | 332.7→243.1 | 586→300 | 331 | 4312.4→1228.3 | 9782→5000 | 4827 |
| journey | 173.2→161.4 | 286 | 599→313 | 2029.9→1786.5 | 4782 | 9591→4809 |
| lint | 163.5→141.3 | 586 | 616→317 | 2938.3→2748.0 | 9782 | 10016→5017 |
| moc | 223.2→182.8 | 600→300 | 1809→910 | 5955.7→3921.0 | 10000→5000 | 29805→14806 |
| context | 185.5→130.5 | 286→1 | 307→23 | 1046.8→456.7 | 4782→1 | 4803→23 |
| status | 163.3→311.4 | 0 | 8 | 107.5→152.8 | 0 | 8 |
| help | 53.4→53.3 | 0 | 0 | 60.3→57.1 | 0 | 0 |

Repeat on the same checkout with the original revision available locally. Pass one command name at a time for 5,000 notes. I reused the staged pair between commands to exclude setup.

```sh
python3.14 tests/v3_command_benchmark.py --before b29a5981a 300
python3.14 tests/v3_command_benchmark.py --before b29a5981a 5000 context
```

Substitute each row name for context. The timed runs use only the local files, SQLite and Python.
The first 5,000-note pair gave context 1199.5→455.6 ms and recap 775.7→423.8 ms.
The first doctor pairs were 350.0→506.4 ms at 300 and 1281.9→955.4 ms at 5,000.
The table uses the repeats for all three. The early small-vault doctor slowdown did not repeat.
Only context and help cleared 500 ms at 5,000. All eight supported commands cleared it at 300
on the reported runs. The status error was slower at both sizes despite identical counted work.
The clock varied substantially, especially for recap. Its file savings reproduced.

## Implementation and review

- `beyin_v3.py` uses the existing settled signatures to rank explicit context and opening snapshots.
  It rechecks selected sources and the term dictionary against live bytes, retries once on change
  and returns no records on a second race. Review the project, homepage and private-note gates.
- `beyin_v3_triage.py` reuses the privacy-checked header for dates and titles and caches repeated
  date conversions for one scan. A missing title can still need a body read. Creation dates win.
- `beyin_v3_lint.py` and `beyin_v3_recap.py` resolve each vault root once per scan.
  MOC keeps labels from the index walk and rechecks the file identity and change time.
  Changed files, uncertain timestamps and aliases use the regular reader. Review private replacements
  outside the map folder, folder casing and edits while a map is being assembled.

## Verification

All 233 tests passed on Python 3.14, one module at a time. The nine new work-count and privacy
tests also passed on 3.11, 3.12 and 3.13. The product files above live in `template/.claude/scripts/`.
Repeat each with `PYTHONPATH=tests:. python3.14 -m unittest tests.v3_command_work_test`,
substituting the module name below.

- `v3_command_work_test` (9), `v3_cli_context_test` (40), `v3_recap_test` (6), `v3_journey_test` (14)
- `v3_knowledge_lint_test` (100), `v3_lint_read_errors_test` (5)
- `v3_triage_test` (54), `v3_triage_private_metadata_test` (5)

## Next steps by expected value

1. **M**. Remove up to 5,000 extra doctor header reads on settled vaults. Start by comparing
   `knowledge_freshness` with sync's saved records on generated, private and date-only files.
   Preserve the existing date semantics and revalidate the latest source before naming it.
2. **M**. Cut three full doctor JSON passes, about 15,000 decodes at 5,000 notes. Its work count
   stayed at 30,010 loads. Pass one ordered records snapshot to completion, validity and
   supersession diagnostics. Keep independent errors and compare private-name output.
3. **L**. Avoid most link parsing on repeat lint runs. First prototype a bounded cache of
   outgoing edges keyed by content hash. Recheck visibility, retirement and live target errors
   each time, including links from outside a selected folder.

## Tried and rejected

- A single walk for MOC missed differently cased folder names on this Mac and could keep a
  label after the source turned private. Both cases failed in tests. The second listing stays.
- Dropping lint's late read would hide a source removed after indexing. I kept the error contract.
- I left `status` alone. Treating a quick unknown-command response as a working health check
  would misrepresent what a person gets.

## Not checked

No full suite, Windows or Linux run, real vaults, network, Git-backed doctor, cloud drives,
large attachments, cold builds or long-term memory measurements. The synthetic corpus does
not model a large receipt history. A sub-500 ms median on this fixture is no tail-latency guarantee.


# Second opinion of another lane

MERGE

This verdict covers the repaired worktree. The submitted MOC cache exposed a newly private title.
The runtime changes are in c1ba07704. The last commit only adds RAPOR.md.

## What a person waits for

Median milliseconds from b29a5981a to each version, including Python startup and human output.
The author used Python 3.14.10. I used 3.11.14 on macOS and alternated fresh processes.

| Command | Author, notes | Author, ms | Mine, notes | Repaired, ms | My Markdown opens |
|---|---:|---:|---:|---:|---:|
| context | 300 | 186 → 131 | 160 | 152 → 111 | 145 → 5 |
| context | 5,000 | 1,047 → 457 | 3,200 | 567 → 339 | 2,909 → 5 |
| triage | 5,000 | 4,312 → 1,228 | 3,200 | 921 → 440 | 6,164 → 3,212 |
| moc | 5,000 | 5,956 → 3,921 | 3,200 | 868 → 760 | 6,400 → 6,109 |

I used 13 folders, Turkish gardening and craft notes of varying lengths, every eleventh private,
one in four without a title field, and two syncs over two seconds apart. I counted opens separately.
Seven runs per version for context, five for the other commands. A second seven-run search
measured 345 → 181 ms. The clock varied, but the same five files were read on both repeats.
“fesleğen sulama” returned the same 1,455 bytes and five hits. Digest and map bytes also matched.
Saving 41 ms in a small vault is subtle. Saving 163–228 ms per large search and nearly half
a second on triage is noticeable. The repaired map still takes longer than half a second.

## What broke and what I changed

- A same-size public-to-private edit during indexing kept the same simulated coarse timestamps
  and inode. The baseline omitted the link. The lane wrote “Ev adresi” into the map.
  I removed label reuse and the one-read assertion. Visibility and title now come from one
  fresh read per remaining candidate. The map still skips unnecessary attachment lookups.
  Before repair, three paired runs measured 1,253 → 715 ms and 6,400 → 3,200 opens.
- Both original versions printed a private replacement's heading during triage. I check the
  second read against the authorized header, including indented dividers. Tests cover a plain
  note, a BOM, an indented divider and an open note with legacy Turkish bytes.
- I exercised an old SQLite signature epoch and required the next eligible search hit to win.
  All 52 focused tests passed on both Python 3.11 and 3.14, including handwritten MOC preservation.

## Limits and next step

Six equal-size internal/private edits with restored mtime gave the right search output every time.
Swapping runtime versions in the same 160-note vault preserved output through upgrade and rollback.
The first search opened 470 Markdown files after upgrade and 465 after rollback, then 5 and 145
respectively after settling. Warm results do not predict that first wait.
Windows, cloud storage and the other command timings remain unverified.

**Next step** — Repeat the edit and upgrade sequence on Windows 3.11 with a OneDrive vault,
recording the first and settled search times and checking each result for private text.
