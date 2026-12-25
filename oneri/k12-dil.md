b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict**

Beyin can offer an English first experience without adding a dependency, translation compiler, configuration file or catalog lookup. The patch implements and tests an English installation, first Codex session, doctor and update journey while preserving Turkish defaults. I recommend shipping it as an English preview because advanced diagnostics and agent instructions still need translation.

## Measurements

Linux, Python 3.12.14, synthetic vaults, offline release packages.

| Measurement | Before | After |
|---|---:|---:|
| Explicitly paired UI literals | 0 | 99 |
| Bilingual release instructions | 0/4 | 4/4 |
| English companion starter files | 0/6 | 6/6 |
| Suspected Turkish Python literals | 2,199 | 2,118 |
| Opening context, characters | 1,933 | 1,515 EN |
| CLI startup median, ms | 77.33–77.90 | 77.76 TR / 77.45 EN |
| Prompt hook median, ms | 263.58–263.83 | 268.57 TR / 263.53 EN |

The English opening context is 21.6% shorter. Startup was within the two unchanged controls' range in the 101-sample CLI run. The randomized 31-sample prompt run showed a 1.8% Turkish increase and essentially unchanged English timing. Earlier timing runs varied considerably, so I would not claim a speed improvement.

**Repeat the inventory and functional proof**

```sh
git worktree add --detach /tmp/base b29a5981
python3 scripts/audit_languages.py --root /tmp/base
python3 scripts/audit_languages.py
python3 scripts/audit_languages.py --list likely_tr
python3 tests/v3_language_test.py
```

The baseline audit exits 1 because all four release translations are missing. Both new tests fail against the baseline and pass after the patch.

**Repeat the timing comparison** from the patched checkout with `/tmp/base` above.

```sh
python3 - <<'PY'
import json,os,random,statistics,subprocess,sys,tempfile,time
from pathlib import Path
random.seed(42)
with tempfile.TemporaryDirectory() as tmp:
    env=dict(os.environ,HOME=tmp,BEYIN_V3_NO_SPAWN='1',PYTHONDONTWRITEBYTECODE='1')
    def call(v,*cmd):
        return subprocess.check_output([sys.executable,*cmd],cwd=v,env=env,
            input=b'{"session_id":"example","prompt":"Quartz"}')
    runs={}
    for key in ('ctrl','base','tr','en'):
        root=Path('/tmp/base') if key in ('ctrl','base') else Path.cwd()
        v=Path(tmp)/key
        v.mkdir()
        s=Path(tmp)/(key+'-state')
        env['BEYIN_LANG']='en' if key=='en' else 'tr'
        call(v,root/'scripts/install_v3.py','--vault',v,'--state',s)
        (v/'Quartz.md').write_text('# Quartz\nWe chose Python for Quartz.\n')
        call(v,'beyin.py','sync','--json')
        h=['.claude/scripts/beyin_v3_hook.py','--vault',v,'--state',s,'--harness','codex','--event']
        print(key,len(json.loads(call(v,*h,'SessionStart'))['hookSpecificOutput']['additionalContext']))
        runs[key]=(v,h,[],[])
    for i in range(102):
        for key in random.sample(list(runs),4):
            v,h,p,c=runs[key]
            env['BEYIN_LANG']='en' if key=='en' else 'tr'
            for cmd,samples in [(h+['UserPromptSubmit'],p),(['beyin.py','--version'],c)]:
                if samples is p and i>31: continue
                t=time.perf_counter()
                call(v,*cmd)
                if i: samples.append(1000*(time.perf_counter()-t))
    for k,(_,_,p,c) in runs.items(): print(k,statistics.median(p),statistics.median(c))
PY
```

## Implementation and risk

- `BEYIN_LANG=en` selects English. Missing, unsupported and `tr` values retain Turkish. Selection is independent of note language, search and operating-system locale.
- The two standalone entry points select adjacent literal pairs with `ui(tr, en)`. No catalog I/O or new hook import. The installer also accepts `--human` for redirected output.
- The first-session hook already speaks mostly English. Its Turkish content primarily came from companion Markdown. English starters are chosen only during creation. Existing user notes remain untouched.
- Release packages carry optional English instructions. Human output selects them, and CLI JSON retains its existing representation.
- The AST audit checks translation pairs and format placeholders, reports source locations and inventories documentation. Its language heuristic includes false positives such as search vocabulary and misses some ASCII Turkish.
- **Verification:** 486 tests across 43 targeted modules, 479 passed and seven skipped. An installer snapshot run overlapped source edits and failed. The complete stationary rerun passed all 34 applicable tests. `git diff --check` and `git apply --check` against a clean worktree passed.
- The synthetic integration test verifies public-note recall, private-note exclusion, edited text preservation, language fallback and JSON compatibility.

## Remaining work in value order

1. **M — Doctor, repair and update failures.** Complete the highest-value diagnostics among 648 remaining entry-point candidates. Start with private-note warnings and managed-file conflicts.
2. **M — Agent instructions and skills.** Five canonical skills contain 7,223 words. Start with `beyin`, then doctor and update. Test managed-file ownership before introducing English versions.
3. **M — Capture and bridge.** Yakala and Kapı account for 465 candidates. Start with their help and error renderers.
4. **L — Documentation.** The baseline has 67 non-release Markdown documents containing 69,641 words, 64 with Turkish markers. Translate commands, privacy and backup first. The patch adds the English quick start.
5. **S — Audit precision.** Separate user-facing output from search terms and stored schemas, then establish a reviewed baseline for new untranslated strings.

Rejected compiled gettext, runtime catalog reads, automatic locale switching and translating rendered output. They add packaging or startup costs, surprise Turkish users, or risk changing user-provided text.

I did not run Windows, macOS, other Python versions, live AI clients, online updates or the entire repository suite. Advanced warnings, optional components, existing notes and much of the agent instruction material remain Turkish.

# PATCH

