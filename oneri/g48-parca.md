# Verdict

Users can update one local skill in one command, with backups and protection for edits even after mirroring.
With 32 other skills, median preview plus update fell from 47.45 to 10.06 ms for copies and from 42.47 to 7.37 ms for links, with zero unrelated skill directories scanned.
Merge the opt-in update now, with manual recovery still required after a power cut.

## Evidence

I measured the previous documented workflow against `update --skill` on macOS with Python 3.11.
Before, move three entries aside, review the new folder, then import it and reconcile every skill.
After, preview the named skill and apply the exact package with `--expect`. Both preserve originals.
Each cell is the median of nine alternating in-process runs, excluding interpreter startup, fixture
creation and human reading time. The two-file package has a 4 KiB asset and a changing SKILL.md.
The old mirror cache was primed with settled hashes. A separate run counts Python directory listings
using audit events. Both paths check the resulting SKILL.md in all three roots.

| Layout | Other skills | Before → after, ms | Listings | Listings inside other skills |
| --- | ---: | ---: | ---: | ---: |
| Copies | 0 | 5.66 → 7.95 | 21 → 17 | 0 → 0 |
| Copies | 32 | 47.45 → 10.06 | 213 → 17 | 192 → 0 |
| Links | 0 | 3.81 → 4.29 | 15 → 7 | 0 → 0 |
| Links | 32 | 42.47 → 7.37 | 79 → 7 | 64 → 0 |

Verification costs a little time in an empty vault. On this busy machine the stable result is the
work avoided. No claim about prompt latency or end-to-end CLI startup follows from these timings.

```sh
work=$(mktemp -d /tmp/beyin-skill.XXXXXXXX)
git show b29a5981a22f2de6767c211796bf9a8ff88cdf76:template/.claude/scripts/beyin_v3_skills.py > "$work/before.py"
HOME="$work" TMPDIR="$work" python3.11 -B bench/skill_update.py "$work/before.py"
HOME="$work" TMPDIR="$work" python3.11 -B tests/v3_skill_update_test.py
```

The installed CLI initially exited 2 on `--skill`. The new module passed 20 tests on each of
Python 3.11, 3.12, 3.13 and 3.14 here, with the Windows junction test skipped.
Also passed individually on 3.11 in `tests/` were `v3_skills_test.py` (27),
`v3_imports_plan_test.py` (23 passed, one skip), `v3_skills_link_confinement_test.py` (12),
three targeted `v3_skills_tree_hash_test.py` cases for format, steady reads and edits, and the
package manifest case of `v3_update_test.py`. I also used each of the eight repository skill folders
as a new version over a synthetic old one in both modes. All 16 preview, pinned update and repeat
checks succeeded. No package code ran.

## Lifecycle and implementation

- README now links all 14 extras. Eight have SKILL.md, five configure agent hooks separately and one
  is the standalone panel. The core release ZIP omits extras. `parts` describes built-in switches.
  `skill-import --source DIR --plan` identifies an external skill, then removing `--plan` installs it.
- `scripts/beyin_entry.py` dispatches `python3 beyin.py update --skill "/repo/extras/gorsel-tasarim"`
  locally. Plain `update` stays unchanged. The branch rejects release options and respects a disabled
  or held mirror. Review the folder first. The optional `--plan` shows path changes and findings.
  Replacing it with `--expect HASH` pins the reviewed files. A hash cannot authenticate the author.
- In `template/.claude/scripts/`, `beyin_v3_skills.py` records an import fingerprint in a separate
  table of the existing skills.sqlite3. Ordinary mirror edits only advance the mirror hash.
  Review the deletion trigger and upsert together. Removal means moving all three entries aside and
  syncing. The last removal clears provenance. There is no new scan or query on an idle hook turn.
- `beyin_v3_skill_update.py` uses the bounded reviewer in `beyin_v3_imports.py`, which now also
  treats Windows junctions as links. Legacy copies require a clean original folder via `--previous`.
  Every real copy must match. Missing or modified copies stop the operation. Sources stay outside the
  vault and state. There is no download, execution, service migration or automatic trust grant.
- Review staging outside discovery, the SQLite writer lock, package rechecks and reverse-order
  restoration on failure. Originals remain in sibling `.skill-backups/` folders. A hard kill can leave
  mixed versions. Compare originals before syncing. Core `recover` and `rollback` do not cover this.
- `docs/v3/{PARTS,DIS-PARCALAR,UPDATE}.md`, README and CONTRIBUTING connect discovery to removal.
  The five-minute guide uses just SKILL.md and README.md. Its example runs through the new tests.
  Rüya and Hivemind still need their own instructions for operational changes.

## Next steps in value order

1. **Crash recovery (M)** would remove manual reconciliation after power loss. Persist a pending
   list of old and new fingerprints and backup names before the first rename, then test a forced
   exit after each rename. Refuse to restore over a changed copy.
2. **Pin first installs (S)** would close the gap between initial review and import. Emit the same
   package fingerprint in `skill-import --plan` and check the stage before publishing an import.
3. **Local inventory (M)** would make installed extras discoverable without inspecting three roots.
   Add a read-only `parts --external` view joining import receipts to live names, clearly marking
   untracked folders. Keep untrusted paths out of prompts.

## Rejected

Using the last sync hash as ownership failed the mirrored-edit case. Auto-fetching extras during a
core update would extend trust to executable content that the release does not contain. I kept the
existing local folder contract instead of a second manifest, registry service or generation command.

## Unchecked

No full suite, live clients, remote downloads, real vaults, Windows or Linux host. Copy mode and
link mode were exercised on macOS. I injected a failed second swap and a changed stage, without
testing actual power loss, simultaneous filesystem replacement or failures during restoration.
The five-minute contribution time is a design target. I did not time a first-time contributor.
