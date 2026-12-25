# Verdict

Claude Code and Codex users can enable lesson reminders for all outside projects with one answer, sharing no notes at startup but allowing the agent to retrieve excerpts from unmarked general notes.
Across three projects, setup drops from eight Kapı actions to one and startup from one Beyin process to zero, though the optional lookup took 120 ms versus 103 ms in the synthetic benchmark.
Merge as an opt-in feature, with live client delivery and answer quality still unverified.

## What the user does

Count extra setup actions for both clients on one computer. Exclude installing the vault itself, ordinary session starts and any client-specific shell approval.

| Route | Once | For each project | Three projects |
| --- | --- | --- | --- |
| Kapı guided flow | Run `kapi kur`, approve Codex hooks | Say “hafızamı burada kullan”, confirm “Bağla” | 2 + 2 × 3 = 8 |
| Existing bridge, known roots | Install once per client listing all roots, approve Codex hooks | 0 within those roots | 3 |
| Reminder | Answer yes at first install | 0 | 1 |

Kapı also needs a restart and a fresh session after linking. The reminder appears on the next normal session.
The comparison covers finding general lessons. Keep Kapı for project-specific context, summaries and receipts.
Declining still takes zero configuration and gives no outside reminder.

## Measurements

Run `python3.11 -B bench/outside_reminder.py` from the repository root. It creates disposable profiles and a vault with 100 ordinary notes and one private match.
Seven sequential trials per client and lookup on Python 3.11.14, with alternating lookup order. Medians from the repeat run follow.

| Operation | Existing path | Reminder |
| --- | --- | --- |
| Claude Code opening | 134.367 ms, 973 bytes | 377 bytes of instructions |
| Codex opening | 138.814 ms, 971 bytes | 377 bytes of instructions |
| Beyin processes and queue files across 14 openings | 14 and 14 | 0 and 0 |
| Requested lookup | 103.368 ms, 567 bytes | 120.183 ms, 80 bytes |
| Source opens per lookup, including rechecks | 100 | 3 |

Opening runs the installed bridge directly with eligible SessionStart payloads and workers disabled. The new path has no hook.
Reading the instruction file in the harness took 0.075 ms across 14 reads (median). This measures file I/O only. There is no client or model timing here.
Lookup compares `context --limit 2 --no-sync --compact-json` with the isolated helper. Both returned the expected lesson on all seven trials.
An untimed Python audit hook counts source opens. The shorter output still costs more wall time per call. The earlier run also showed a slower lookup (166 vs 105 ms).
First activation pays for a local index scan so a fresh vault works before its first session. That one-time cost was not timed.

## Implementation and review

- `scripts/install_v3.py` asks once on first interactive install with a detected client profile. Enter, EOF, unattended runs and updates leave it off unless explicitly enabled. The agent recipe in `beyin.md` maps consent to `--outside-reminder` or `--no-outside-reminder`.
- `template/.claude/scripts/beyin_v3_ders.py` appends a marked block to personal CLAUDE.md and AGENTS.md (or active Codex override). A single local `~/.beyin-ders.py` points to the chosen vault. No project files, hooks, PATH entries, services or network requests are required.
- Review permissions first. The helper can show the agent and its provider **unmarked**, unscoped notes in notes/ and knowledge/, up to two relative paths with 360 characters each. It rechecks live source metadata and content after ranking. Private, local-only, sensitive, untrusted, stale and project-scoped fixtures were withheld. These checks apply to this helper only. They do not restrict an agent's independent filesystem access.
- Check the stored block and launcher ownership in `beyin_v3_kapi.py` and `beyin_v3_ders.py`. The existing writer backs up changed files. Edited blocks are kept and reported. `python3 beyin.py kapi hatirlat kapat` removes the reminder independently of existing hooks and links. A moved vault needs `kapi hatirlat ac` again.
- README, SETUP-V3 and docs/v3/{KAPI,GLOBAL-BRIDGE,QUICKSTART}.md describe the choice and limits. New notes need the next vault sync. Client approval, instruction precedence or truncation can prevent lookup.

## Next steps in value order

1. **Measure real answer quality (M).** Establish how much of the earlier prompt gain survives client permissions. In disposable profiles run the same seven Turkish tasks with and without the reminder in both clients. Score correct lesson use, irrelevant citations, skipped commands, approval prompts and any private fixture output.
2. **Reduce lookup latency (M).** Target the observed 17 ms gap. Profile isolated imports and policy checks on the same corpus before changing code. Retain source revalidation and run the privacy fixtures after each change.
3. **Quantify the first scan (S).** Bound the added installation delay for large vaults. Time seven fresh opt-ins and seven declines with 1,000 synthetic notes and count reads. Check the first outside query before considering deferred indexing.

## Tried and rejected

- A reminder without a first index failed on a fresh vault. The first outside query returned nothing until sync. Opt-in now builds the index once without rewriting notes.
- Verifying every source before ranking wasted reads. Ranking first and checking the shortlist kept the expected result, but did not beat ordinary context on elapsed lookup time.
- Reusing global hooks would still launch Python and enqueue work on opening. A static instruction avoids both and gives up automatic delivery and session capture.

## Checks and limits

All 42 selected tests passed on Python 3.11. All 10 reminder tests also passed on Python 3.14.
Run each command individually from the repository root with disposable homes and temporary directories.

```sh
python3.11 -B tests/v3_outside_reminder_test.py
python3.14 -B tests/v3_outside_reminder_test.py
python3.11 -B tests/v3_install_index_scope_test.py
python3.11 -B tests/v3_kapi_test.py PipedOutputTest KurHumanErrorTest
python3.11 -B tests/v3_public_entry_test.py
python3.11 -B tests/v3_user_docs_test.py UserPagesTest
```

The removal regression test first reproduced a missing newline between user rules when the old file lacked a final newline and the user appended a rule. It now passes and preserves CRLF.
No live clients, model evaluation, personal vaults, network, native Windows or Linux runs, Python 3.12/3.13, large-vault timing or full suite. The selected Kapı classes avoid fixtures that create Git commits.


# Second opinion of another lane

MERGE

This verdict covers the repaired, opt-in version. One answer simplifies setup. Lookups still took longer, and better answers are unproven.

## Measurements

Python 3.11.14, disposable homes, seven paired trials per size, alternating lookup order.
The author used 100 ordinary notes. I used 36 and 480, each with an extra private match.
My shipping-label note specified 100 × 150 mm paper. The query was `kargo etiketi`.
I compared `context --limit 2 --no-sync --compact-json` with the isolated helper.
Each pair gives the existing path first and the reminder second. Times are medians.

| Operation | Author, 100 | Review, 36 | Review, 480 |
| --- | ---: | ---: | ---: |
| Claude bridge launch, ms | 134 / no hook | 133 / no hook | 157 / no hook |
| Codex bridge launch, ms | 139 / no hook | 133 / no hook | 147 / no hook |
| Claude opening bytes | 973 / 377 | 966 / 377 | 967 / 377 |
| Codex opening bytes | 971 / 377 | 964 / 377 | 965 / 377 |
| Queue files per 14 openings | 14 / 0 | 14 / 0 | 14 / 0 |
| Requested lookup, ms | 103 / 120 | 90 / 115 | 145 / 148 |
| Lookup bytes | 567 / 80 | 1414 / 112 | 1414 / 112 |
| Note opens including rechecks | 100 / 3 | 36 / 3 | 480 / 3 |
| Correct lesson ranked first | 7/7 both | 7/7 both | 7/7 both |
| Fresh install declined / accepted, ms | unmeasured | 763 / 987 | 756 / 1209 |

Install medians use five fresh profiles per choice. The helper opened one note three times.
I ran the bridge directly and read both instruction files. No client startup or token count was measured.
Enabling this from defaults adds 377 instruction bytes per profile and a possible tool call per task.
Existing hooks still run. The launch saving applies only when the reminder replaces a bridge.

## What a person gets

The author counted eight Kapı actions versus one answer for three projects. I verified one terminal “evet”,
both profile files and working lookups from three untouched directories. I did not replay the eight actions.
Kapı also delivers project context and supports capture. Those capabilities are absent here.

I wrote seven Turkish tasks about carts, tax, PDFs, photos, rounding, time zones and duplicate mail.
With short keywords both paths found 4/7 intended lessons. Context added two unrelated notes.
Full sentences found 5/7 with context and 1/7 with the helper. The helper returned no unrelated notes.
For example, `görsel döndürme` missed advice about EXIF orientation. Repeating one exact match hides this cost.

## Repairs verified

- All seven ambiguous test notes surfaced before, zero after. These included `gizlilik: gizli`, a misspelled visibility key,
  displaced private or local-only headers and project aliases. The helper now respects sync warnings and skips
  uncertain sources. Correctly marked private notes stayed hidden. Consent explicitly includes unmarked notes.
- I substituted a Turkish user rule for the saved block. Removal deleted the rule. Kapı now checks the saved block before any changes.
- The previous Kapı uninstaller reported success while orphaning the helper and instructions. It now refuses the newer
  record. Current removal restored the original bytes and ordinary Kapı records return to schema 1.
- Removed a test dependency on cache filenames. All 12 reminder tests passed on Python 3.11 and 3.14.
  Seven focused documentation and Kapı tests passed on 3.11.

## Open questions and next step

The conservative filter can skip valid notes. Native Windows, client permissions and answer quality remain untested.
Disable the reminder before downgrading. An older Kapı cannot read an active reminder record.

Run the seven Turkish tasks in both live clients with and without the reminder, scoring correct lesson use,
unrelated excerpts, command approvals and time to the first useful answer.
