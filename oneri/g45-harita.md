# Architecture and surgery

## Verdict

Beyin maintainers now have one project-scope reader for management and retrieval, so fixes to skipped folders reach both paths. The patch removes 150 net product lines and 101 Python statements, including seven of 19 identical emergency writer wrappers. Merge the scope and cleanup changes after reviewing the mixed-version boundary, with no claim of faster prompts.

## Measurements

Python 3.11, baseline `b29a5981a`. Both graph runs covered all 111 Python files in `template/.claude/scripts/` and `scripts/`. The paths distinguish the CLI installed as beyin_v3_cli.py from the engine named beyin_v3.py.
Run `python3.11 -IB bench/v3_architecture.py > map.json` at the checkout root for the complete graphs, SCC members, duplicate sets, dead candidates and option locations. The analyzer parses code without running it. Use the same analyzer on the baseline source for comparison.

| Product work | Before | After |
|---|---:|---:|
| Physical lines |104,112|103,962|
| Bytes |5,361,085|5,354,384|
| AST statements |70,057|69,956|
| Qualified functions |4,350|4,335|
| Distinct internal import edges, all / module level |552 / 149|553 / 150|
| Distinct resolved caller → callee pairs |8,207|8,183|
| Exact clone groups ignoring only def name and locations |59|55|
| Compile 10 edited files, 15 interleaved runs, median ms |53.98|52.98|

Timing excludes disk reads. The small difference is noisy. Repeat in the uncommitted tree, or substitute the baseline revision for HEAD after merge.

```sh
python3.11 -IB - <<'PY'
import statistics, subprocess, time
from pathlib import Path
paths = subprocess.check_output(['git','diff','--name-only','HEAD','--','template/.claude/scripts']).decode().splitlines()
sources = [[(p,subprocess.check_output(['git','show','HEAD:'+p])) for p in paths],[(p,Path(p).read_bytes()) for p in paths]]
runs = [[],[]]
for turn in range(15):
    for i in (turn%2,1-turn%2):
        start = time.perf_counter_ns()
        for name, source in sources[i]:
            compile(source,name,'exec')
        runs[i].append((time.perf_counter_ns()-start)/1e6)
print(list(map(statistics.median,runs)))
PY
```

## Where to cut

The import graph follows syntactic imports, literal loaders and simple spec_from_file_location paths. Module-level includes conditional imports. Function-local imports add two strongly connected components, the 40-module runtime including install/update and the chat_trace ↔ chat_backfill pair. No module-level cycle was found. Examples include notes → sync → notes and core → passage → core.
The call graph resolves local functions, imported names, aliases, re-exports and self/cls methods. It finds 28 self-recursive functions and one mutually recursive pair, sync._outside_wish ↔ _parse_frontmatter. Recursion alone is no defect.

| File, runtime prefix omitted | Lines after | Five responsibilities |
|---|---:|---|
| yakala |16,482|card storage, URL fetching, media extraction, desktop capture, agent review|
| scripts/beyin_v3.py |5,324|argparse, state selection, doctor, hook repair, command dispatch|
| engine beyin_v3.py |4,379|trust rules, Turkish tokenization, SQLite storage, ranking, prompt packing|
| scripts/beyin_entry.py |3,579|runtime pin, import guard, argument routing, human output, removal confirmation|
| sync |3,548|frontmatter, source scanning, indexing, tasks, receipts|
| hook_main |3,063|event decoding, warmups, edit queue, receipt reminders, prompt retrieval|

Of 407 literal argparse flag sites, 248 distinct long spellings, 42 have no exact mention in Markdown across the root, docs, scripts, template, extras or bench, excluding this report. The public CLI gaps are workspace `--kind --description --rules` and jev-audit `--include-scores --no-include-scores --include-topical --no-include-topical`. See `undocumented` and `options` for the full list including internal workers. A mention elsewhere can mask a missing command example.

## Implemented and reviewed

1. Deleted flush.validate_summary (6 lines). Repository search found only the definition. Its sole operation was to discard the preamble flag from normalize_summary, which the writer calls directly.
2. Joined the two-argument subset of the largest clone, write_file (19 → 12). Devices, hook_main, index, kapi, mutation, releases and scheduled go directly to update.atomic if the regular writer is absent. The lookup remains lazy. Review path-only loading and old updaters accepting exactly two arguments.
3. Removed the second scope parser in the engine. It retains the public return shape and imports project helpers after the adjacent path is established. Passage, retrieval and project management now share a single path key (3 → 1). Review symlinks, malformed and stale entries, Turkish normalization and blocking a child under an allowed parent. The management-only missing_folders field stays out of retrieval.

## Target and next moves

Use eleven logical packages. Keep flat beyin_v3_*.py filenames for the updater allowlist, the existing CLI entry points and standalone Yakala. Dependencies flow from interfaces into workflows, then policy and storage.
- **entry** CLI and human formatting, **adapters** hooks and clients, **capture** Yakala, **distribution** installation and updates.
- **sessions** handoff, chat and reminders, **receipts** evidence and projections, **notes** edits, tasks and Markdown.
- **search** ranking, passages and packing, **policy** trust, visibility and scopes, **storage** SQLite and sync transactions, **files** atomic I/O and paths.

Each move below must delete more product lines than it adds. Keep each transaction intact.
1. **S** Share the 20-line folder walk. First move the engine's optional key argument into projects, keep JEV's Turkish policy separate and test the older two-argument projects contract. Expected saving about 18 lines.
2. **S** Break the chat pair. First move the small shared trace helpers consumed by backfill into a leaf, then delete duplicate parsing. Run the chat trace and backfill modules separately. Expected one fewer SCC.
3. **M** Share state path rules between the CLI and engine. First compare drive-relative, tilde and vault-local inputs in table tests and remove one identical default_state. Expected 10+ lines.
4. **M** Retire the remaining 12 keyword-dropping wrappers only after compatibility can be guaranteed. First test the oldest supported updater alongside new callers, then switch one family at a time with v3_file_writes_test.PlacesTest. Expected 24+ lines.

## Rejected and unchecked

Kept pending_restores because the released 3.25.0 and 3.25.1 CLIs call it. Kept _retry_sharing for old modules, _download for publishing, codex_context and claude_context for the documented contract, and last_applied, part_for and alive for tested interfaces. These eight zero-reference candidates illustrate why no automatic deletion is safe.
An eager dependency from projects to core increased isolated project import from 19.18 to 44.23 ms (nine medians per side). Reversing it kept that path at 18.18 vs 18.03 ms. Standalone updater and Yakala copies remain intentional.
Static edges omit some callback, computed import, exec and instance dispatch. No full suite, live vault, network, Windows or Linux run, release upgrade or real hook latency measurement.
