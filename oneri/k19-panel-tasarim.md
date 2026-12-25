b29a5981 test: the download that writes a new file is _download_release now

# REPORT

**Verdict.** The new Turkish home page puts finding a note and resuming work first. Median time to the first visible work item fell from 161.5 ms to 84.5 ms on the synthetic fixture, a 48% reduction. The page is ready for integration, with two explicit limitations around decision discovery and explaining hook selections.

## Measurements

| Measurement | Before | After |
|---|---:|---:|
| Warm navigation, median of 10 | 161.5 ms | 84.5 ms |
| Home API reads | 4 | 3 |
| Search before submitting | No | Yes, 160 ms debounce |
| Standalone example network requests | — | 0 |
| Web tests | — | 104 passed, 1 Windows-only skip |
| Patch | — | 635 lines, clean apply |

The timing measures navigation through the first visible cockpit card or first visible task, respectively. It includes browser and local server work. This is a small synthetic vault, so the result should not be extrapolated to large vaults.

Repeat from each checkout with Chromium and Playwright available as measurement tools only.

```bash
python - <<'PY'
import sys,shutil,time,statistics
sys.path.insert(0,'tests')
from v3_web_test import WebFixture
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=shutil.which('chromium'))
 f=WebFixture()
 try:
  f.setUp()
  page=b.new_page()
  url='http://'+f.host+'/'
  page.goto(url+'?token='+f.server.new_launch_token())
  times=[]
  for _ in range(11):
   t=time.perf_counter()
   page.goto(url)
   page.locator('#defter button.satir, #kokpit-kartlar .kart').first.wait_for()
   times.append(round(1000*(time.perf_counter()-t)))
  print(times,statistics.median(times[1:]))
 finally:
  f.doCleanups()
  b.close()
PY
```

Repeat the regression suite with `python -m unittest discover -s tests -p 'v3_web*_test.py'`.

## Delivered

- Run `python3 template/.claude/scripts/beyin_v3_panel.py` to create **panel.html**. Open it directly. It contains the complete inline CSS, JavaScript, original SVG illustration and synthetic Turkish notes, decisions, tasks and receipts.
- The new page is also the default authenticated web home. **Araçlar** retains the previous cockpit and all editing, maintenance and inventory functions.
- The live version shares the same page implementation through the existing local CSS and JavaScript routes. This preserves the strict CSP and Python-only release packaging. `beyin_v3_web.py` and `extras/` are unchanged.
- Today prioritizes work due today. Search shows excerpts while typing. `/`, arrows, Enter and Escape support keyboard navigation. Theme follows the system with a manual toggle.
- Opening a note lets the reader find recent receipts citing that exact path. Private and missing sources remain separate. No vault content is interpolated into HTML.
- Connected GET endpoints are `/api/durum`, `/api/gorevler`, `/api/makbuzlar`, `/api/ara?q=…` and `/api/kayit?id=…`. The existing session and activity mechanism remains intact.
- Risk is concentrated in the new default navigation and incomplete decision discovery. The existing search returns at most 20 matches. The decisions tab clearly identifies this limitation.
- Synthetic receipts illustrate reasons. Live receipts expose agent-reported work and references. The current API cannot establish which notes the hook injected or why.

## Next steps, in value order

1. **Actual selection explanations — M, high gain.** Add a privacy-filtered read endpoint for the last context selection. Start with a fixture containing a matched decision, a due task and a subsequently privatized source.
2. **Complete decision browsing — S, high gain.** Add `/api/kararlar` using the same eligibility and supersession rules as task listing. Test a decision without the word “karar” and a vault with over 20 matches.
3. **Large-vault response time — M, potentially high gain.** Repeat the browser measurement against 10,000 synthetic notes and profile the three remaining reads independently.

## Rejected and unchecked

I rejected a decorative graph, invented relevance scores, external fonts, browser storage of notes and weakening CSP for inline live scripts. The file-to-receipt lookup answers a concrete question without drawing speculative connections.

Checked Chromium on Linux at 320, 360, 768 and 1200 pixels, both themes, keyboard operation, offline behavior, live search and classic navigation. The browser environment blocked direct `file:` navigation, so the offline browser checks loaded the generated HTML bytes directly. Windows, macOS, Safari, Firefox, screen readers, Python versions other than 3.12, and the entire repository suite remain unchecked.

`git diff --check` and `git apply --check` against a clean detached worktree at FETCH_HEAD passed. No push or external publication.

# PATCH

