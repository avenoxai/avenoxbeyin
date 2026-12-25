# Verdict

Turkish users get eight everyday commands, down from 13, while all 65 original commands remain available. Estimated agent help dropped from 1,636 to 119 tokens, or from 2,432 to 915 with search and receipt help included. Merge now with `onar` limited to local hook repair and `bugün` defaulting to the local day.

## Measurements

I measured help text delivered to an agent in one invocation, then added the two option pages an agent needs to look up a note and record the work. The estimates apply to reading those screens. They use Beyin’s [Codex budget rule](template/.claude/scripts/beyin_v3_companion.py#L271), rounding UTF-8 bytes up to groups of four for each response. Actual model tokenizers vary.

| Help requested | UTF-8 bytes before → after | Estimated tokens before → after | Median ms before → after |
| --- | ---: | ---: | ---: |
| `--help` | 1,229 → 542 | 308 → 136 | 40.63 → 37.97 |
| `--json --help` | 6,542 → 474 | 1,636 → 119 | 97.12 → 46.87 |
| Above plus `context --help` and `receipt --help` | 9,725 → 3,657 | 2,432 → 915 | Size only |
| `--help --tum` | 6,888 → 6,262 | 1,722 → 1,566 | 144.39 → 136.87 |

The agent overview saves 93% by deferring the reference. The three-screen path saves 62%. Reading the entire reference saves 9%. The default human menu was already short. A separate trace counted 53 → 0 ArgumentParser constructions for `--json --help`. The new overview runs before reading the installation.

Run from the worktree root with Python 3.11 and the local base commit available. This creates two synthetic layouts with just the entry, parser, import guard, stamp and pin. Each median includes startup across nine paired, alternating launches. Sizes were stable. The shared Mac was noisy, so small timing differences carry little weight.

```sh
python3.11 -IB - <<'PY'
from pathlib import Path
from statistics import median
import json, os, subprocess as sp, sys, tempfile, time
base = 'b29a5981a22f2de6767c211796bf9a8ff88cdf76'
files = {'scripts/beyin_entry.py':'beyin.py', 'scripts/beyin_v3.py':'.claude/scripts/beyin_v3_cli.py',
         'template/.claude/scripts/beyin_v3_import_guard.py':'.claude/scripts/beyin_v3_import_guard.py'}
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    env = dict(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, COLUMNS='80', BEYIN_V3_NO_SPAWN='1',
               **{k:os.environ[k] for k in ('SYSTEMROOT','WINDIR') if k in os.environ})
    for side in ('before','after'):
        v = root / side
        (v/'.claude/scripts').mkdir(parents=True)
        (v/'.beyin-version').write_bytes(b'3.0.0')
        (v/'.beyin-runtime.json').write_text(json.dumps({'state':str(root/'state')}), encoding='utf-8')
        for src,dst in files.items():
            (v/dst).write_bytes(sp.check_output(['git','show',base+':'+src]) if side=='before' else Path(src).read_bytes())
    def read(side, flags):
        return sp.check_output([sys.executable,'-IB','beyin.py',*flags.split()],cwd=root/side,env=env,timeout=10)
    for flags in ('--help','--json --help','--help --tum'):
        times, sizes = {'before':[], 'after':[]}, {}
        for i in range(9):
            for side in (list(times) if i%2==0 else list(reversed(times))):
                start = time.perf_counter()
                out = read(side, flags)
                times[side].append((time.perf_counter()-start)*1000)
                size = len(out), (len(out)+3)//4, len(out.splitlines())
                assert sizes.setdefault(side,size)==size
        for side in times:
            print(flags, side, *sizes[side], round(median(times[side]),2))
            if flags=='--json --help':
                tasks = [len(read(side,t)) for t in ('context --help','receipt --help')]
                print('search + receipt:', sum(tasks)+sizes[side][0], sum((n+3)//4 for n in tasks)+sizes[side][1])
    profile = """import argparse, runpy, sys
seen = []
def count(frame, event, arg):
    if event == 'call' and frame.f_code is argparse.ArgumentParser.__init__.__code__:
        seen.append(1)
sys.setprofile(count)
try:
    runpy.run_path('beyin.py',run_name='__main__')
finally:
    print(len(seen),file=sys.stderr)"""
    for side in ('before','after'):
        r = sp.run([sys.executable,'-IB','-c',profile,'--json','--help'],capture_output=True,
                   cwd=root/side, env=env, check=True, timeout=10)
        print(side, 'parser instances', int(r.stderr))
PY
```

## Implementation and review

- [Inventory](docs/v3/KOMUT-ENVANTERI.md) covers 52 parser commands, 13 more at the entry, and the separate `--version` flag. It lists callers, evidence, options, positional arguments, overlapping functions and Yakala subcommands. Caller roles are static evidence. A hook reminder and a direct call have distinct markers.
- [Daily guide](docs/v3/KOMUTLAR.md) prioritizes finding a note, resuming work, reviewing the inbox, refreshing the index, settings, diagnosis, repair and updates. The other 57 commands stay available for agents, integrations and occasional administration.
- [Entry](scripts/beyin_entry.py) resolves exact Turkish, ASCII and decomposed spellings at the command position only. A typo never runs the suggestion. Review repeated words in paths and queries, format flags and `--state` ownership. `durum` still means project binding. Bare `güncelle` installs an update. The example uses `--check`, which may download and test a package.
- [Parser](scripts/beyin_v3.py) drops two duplicate lists from usage and documents the date default. `bugün` supplies local bounds for piped output unless given a range. Plain JSON `recap` keeps seven UTC days. Review clients scraping root help. `--json --help` still emits text and now points to `--help --tum`.
- All 52 original parser command signatures matched the base, including choices and defaults. Tests compare the inventory with all 228 command-specific flag entries. I also ran `beyin ara`, `beyin bugün` and `beyin onar` through a temporary launcher. Search omitted the private note and repair left a healthy setup alone.

Focused tests passed individually. Run each command from the repository root.

```sh
PYTHONPATH=tests python3.11 -B -m unittest v3_ilk_kullanim_mesaj_test.HelpTest
PYTHONPATH=tests python3.14 -B -m unittest v3_ilk_kullanim_mesaj_test.HelpTest
PYTHONPATH=tests python3.11 -B -m unittest v3_entry_test.LeadingGlobalOptionsTest
PYTHONPATH=tests python3.11 -B -m unittest v3_user_docs_test
PYTHONPATH=tests python3.12 -B -m unittest v3_cli_json_test
PYTHONPATH=tests python3.13 -B -m unittest v3_rehber_test.RehberTest.test_help_lists_the_command_and_a_leading_vault_option_works
```

## Next steps by value

1. **Short task examples (S).** Avoid up to 796 estimated tokens for the two option pages. Start with one tested `context` example and one source-backed `receipt` example in the agent guide. Keep consent and evidence rules next to the examples.
2. **Build only the selected command parser (M).** Potentially avoid building 51 unrelated parsers per ordinary invocation. Extract registration for `context` first and compare usage errors, aliases, JSON routing and median startup against the full parser.
3. **Check the eight choices with new users (S).** Reduce wrong first attempts. Give Turkish speakers the same eight tasks in shuffled order, record first-command success and compare the old and new menus before adding synonyms.

## Rejected

- Aliasing `durum` to `doctor` would hijack an existing Kapı command. Guessing repairs or automatically running fuzzy matches could change files unintentionally.
- Mapping `bugün` to `recap --days 1` selects a UTC day in JSON. Local bounds also work at the edges of a Turkish calendar day.
- Deleting `recover-views` would break existing automation even though it shares the `sync --recover-views` implementation.

## Unchecked

No full suite, Windows or Linux run, live update, real client, personal vault, hosted tokenizer or user study. The tests cover offline dispatch and synthetic data. Caller evidence cannot establish real-world frequency.
