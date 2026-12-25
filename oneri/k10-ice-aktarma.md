b29a5981 test: the download that writes a new file is _download_release now

## REPORT

**Verdict**

Ship the optional importer for review. On 48 synthetic conversations it preserved every tested decision, retained 42 of 48 personal facts, and excluded all 48 misleading assistant claims while reducing Markdown size by 76.5%. Large exports became substantially faster and smaller in memory, although small exports incur additional processing time.

**Measured before and after**

The baseline is the actual transcript importer embedded in `template/.claude/skills/gecmis-import/SKILL.md`. Measurements use Linux, Python 3.12.14, three runs per workload, median wall time, and synthetic Turkish and English conversations.

| Measure | Existing importer | New importer |
|---|---:|---:|
| Decision phrases retained | 48/48 | 48/48 |
| Personal fact phrases retained | 48/48 | 42/48 |
| Misleading assistant claims retained | 48/48 | 0/48 |
| Markdown bytes, ordinary sample | 48,874 | 11,481 |
| Preview, 194 KB input | 46 ms | 134 ms |
| Write, 194 KB input | 50 ms | 152 ms |
| Preview, 34.75 MB input | 1,286 ms | 350 ms |
| Write, 34.75 MB input | 1,355 ms | 374 ms |
| Peak resident memory during large write | 134,796 KiB | 29,068 KiB |

Repeat each command three times.

`python3 -B tests/v3_ilk_notlar_measure.py`

`python3 -B tests/v3_ilk_notlar_measure.py --large`

The large workload extends assistant responses with repeated filler. Coverage counts exact phrases anywhere in the resulting Markdown. These measurements establish extraction behavior on this fixture, without establishing general language understanding or real-user answer quality.

**Implemented**

- `extras/ilk-notlar/aktar.py` supports all six requested sources. The Turkish guide links to the official documentation and public export schemas used.
- Chat arrays stream one conversation at a time. ChatGPT follows the selected branch. Claude uses human-authored text and skips identifiable ambiguous branches.
- Rules extract bounded Turkish and English quotations, subjects, provenance, decisions, personal statements and dates.
- Preview writes nothing. `--goster N` explicitly reveals samples. `--yaz KOD` confirms the calculated output. `geri KOD` removes unchanged generated files while retaining edits.
- `--paket` produces private JSON containing up to twelve selected quotations for the user's own agent. No model or network call.
- Private batches use an excluded directory, Git ignore file, restricted file permissions where supported, and explicit private, untrusted and remote-disabled metadata. Users manually promote verified information.
- No changes to the installed runtime, hooks, workflows, version or release documents.

**Verification**

- `python3 -B tests/v3_ilk_notlar_test.py` passed all 15 tests on Linux with Python 3.11.18, 3.12.14, 3.13.5 and 3.14.10.
- Installed Claude hook, SQLite retrieval, Git exclusion, manual promotion and undo were exercised with synthetic data.
- `python3 scripts/evaluate_v3.py` passed 16/16 scenarios with zero privacy-canary leaks.
- `python3 scripts/run_v3_tests.py --jobs 5` completed 648 modules and 10,053 tests, with 184 skipped. Two modules failed, both reproduced on untouched FETCH_HEAD.
- `v3_extras_kapak_uretimi_test.py` failed its child-process timeout assertion. It passed with an isolated child-process reaper. `v3_source_snapshot_test.py` observed two path checks where it expects one.
- The complete 951-line diff passed `git apply --check` on clean FETCH_HEAD. All 15 importer tests passed again after applying that patch in a disposable worktree.

**Risks and limitations**

The rules missed six Turkish implicit personal facts. They can misinterpret quotations and negation. The secret filter cannot recognize every secret. Private files remain accessible to programs with filesystem permission and external backup software. The tool requires the source distribution because it reuses Beyin's file and secret-handling modules.

**Next steps, in value order**

1. **M — Improve Turkish extraction.** Potentially recover the missing personal facts without increasing false attribution. First freeze a separate sample of Turkish possessive statements, corrections and counterexamples.
2. **M — Make selective review easier.** Reduce time spent opening individual notes. First add an explicitly local review list with per-note selection and preserve the existing privacy defaults.
3. **S — Reduce small-import latency.** Recover part of the roughly 100 ms overhead. First profile secret-filter initialization and repeated scans independently.
4. **M — Expand export compatibility.** Increase successful imports from changing vendor formats. First add anonymized structural fixtures for additional documented export revisions.

**Rejected**

Automatic promotion would expose unreviewed content to agent context. Copying full transcripts would preserve assistant misinformation and increase review effort. Direct Apple Notes database access and speculative proprietary formats would weaken portability and reproducibility.

**Not checked**

Native Windows and macOS runs, actual personal archives, encrypted ZIPs, unsupported Apple export formats, external agent responses and real-user semantic accuracy. No push, pull request or GitHub comment was made.

## PATCH

