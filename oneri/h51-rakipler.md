# Beyin V3 · What a Turkish user would notice

## Verdict

For Turkish users asking “En son neye karar verdik?”, a [proposed Beyin ranking rule](#five-priorities) can surface the new decision using passages already found.
In a [replay of 64 synthetic Turkish questions](#measurements), the right source ranked first 49 times, up from 43, with no extra searches.
Merge the report now, but keep the rule experimental because it [mistook a deadline question for a request about recent changes](#replay).

## Reading the comparison

**Closest everyday alternatives.** [Basic Memory](https://docs.basicmemory.com/start-here/what-is-basic-memory) competes on portable Markdown, [claude-mem](https://github.com/thedotmack/claude-mem) on resuming work, and [native Claude Code](https://code.claude.com/docs/en/memory#auto-memory) on ease of setup. Keep [Beyin’s shared folder, local index and receipts](docs/v3/README.md). Borrow how these tools select and explain a few useful facts.

Checked 25 December 2026. Prices are published USD examples per month unless stated. Local taxes and separate model charges are outside these examples.
Feedback below comes from individual reports on official trackers or forums. Named testimonials are vendor-selected. Treat both as examples, with no inference about prevalence or whether an old issue persists.

### Built into the assistant

| Product and setup | What returns and how | Cost | What people reported |
|---|---|---|---|
| **Claude Code** · [Install the CLI and sign in](https://code.claude.com/docs/en/quickstart). [Local auto memory defaults on. Edit via `/memory`](https://code.claude.com/docs/en/memory#auto-memory). | Preferences and corrections live in [project Markdown shared across worktrees](https://code.claude.com/docs/en/memory#auto-memory). Startup loads up to 200 lines or 25 KB of `MEMORY.md`, whichever comes first. Topic files open on demand. | [Pro includes Code for $20/month](https://claude.com/pricing). | [Corrections stuck across fresh sessions](https://github.com/anthropics/claude-code/issues/50699). [Another user saw stale and contradictory guidance after a month](https://github.com/anthropics/claude-code/issues/34776). |
| **Codex** · [`npm install -g @openai/codex`, sign in](https://github.com/openai/codex). Enable [local memory](https://developers.openai.com/codex/memories/) in `config.toml` with `memories = true` under `[features]`. It defaults off. | Background jobs distill eligible chats into local summaries and evidence. [`/memories` controls reading and saving separately.](https://developers.openai.com/codex/memories/) [One read path searches `MEMORY.md` by keyword and follows selected references.](https://github.com/openai/codex/blob/main/codex-rs/ext/memories/templates/memories/read_path.md) | [Limited desktop rollout $0, Plus $20](https://developers.openai.com/codex/pricing/). [Generation uses quota](https://developers.openai.com/codex/memories/). | [One user valued detailed history but found repeated lessons hard to search](https://github.com/openai/codex/issues/29818). [Another traced idle usage to background generation](https://github.com/openai/codex/issues/19732). |
| **ChatGPT** · [Settings → Personalization → Memory, where available](https://help.openai.com/en/articles/8590148-memory-in-chatgpt). | Selects relevant preferences, saved facts and prior chats. [Sources and summary corrections](https://help.openai.com/en/articles/8590148-memory-in-chatgpt) vary by rollout. [Separate from local Codex memory.](https://developers.openai.com/codex/memories/) | [Free has limited memory, Plus expanded](https://chatgpt.com/pricing/) [at $20](https://developers.openai.com/codex/pricing/). | [A user liked cross-chat recall and wanted to see how their views evolved instead of a single summary.](https://community.openai.com/t/feature-request-timeline-based-long-term-memory/1396007) |

### Tools people can attach to their work

| Product and setup | What returns and how | Cost | What people reported |
|---|---|---|---|
| **Letta Code** · [`npm install -g @letta-ai/letta-code`](https://docs.letta.com/platform/cli), [`/init` the project, teach via `/remember`](https://docs.letta.com/configuration/memory). | [Git-backed MemFS](https://docs.letta.com/concepts/memfs) puts root preferences and project facts in every turn. The agent follows Markdown indexes to deeper files. | [Bring a model key or coding plan for the free tier. Pro includes $20 in credits for $20.](https://docs.letta.com/pricing) | [Bilt liked reusing Letta memory blocks with cheaper models](https://www.letta.com/case-studies/bilt/). [A local MemFS v1 user reported stalls from a Git call per file](https://github.com/letta-ai/letta-code/issues/5594). |
| **claude-mem** · [`npx claude-mem install` configures hooks and a worker](https://github.com/thedotmack/claude-mem/blob/main/docs/public/installation.mdx). | An observer summarizes tool activity and sessions into SQLite. The next session gets a [compact index](https://github.com/thedotmack/claude-mem). Search the timeline, then fetch details by ID. | [Local software free. Optional sync $12 after 30 days, hosted observer tokens from $30 separately.](https://cmem.ai/) | [Claude Code hooks worked well](https://github.com/thedotmack/claude-mem/issues/1328). [Another user uninstalled over repeated summarization and token use](https://github.com/thedotmack/claude-mem/issues/547). |
| **Basic Memory** · [`uv tool install basic-memory`, point the client at `basic-memory mcp`](https://docs.basicmemory.com/local/local-install). | [Markdown observations and typed links support following related notes](https://docs.basicmemory.com/start-here/what-is-basic-memory). [Local hybrid search downloads an embedding model and falls back to keywords if unavailable.](https://docs.basicmemory.com/local/mcp-tools-local) | [Free local, cloud sync from $19/workspace](https://basicmemory.com/pricing). | [Cucinello Beauty valued continuity](https://basicmemory.com/). [A large project hit SQLite’s variable limit rebuilding embeddings](https://github.com/basicmachines-co/basic-memory/issues/1045). |
| **Supermemory** · [`npx supermemory plugin` and browser approval](https://supermemory.ai/coding-agents/). | The [Claude plugin on v5](https://supermemory.ai/docs/integrations/claude-code) sends raw transcript updates to its server, loads project facts at startup and searches before substantive prompts. [Profiles separate stable facts from dated recent activity.](https://supermemory.ai/guides/user-profiles-llm-personalization/) | [Free includes $5 credit. Each million text tokens ingested or million searches costs $5. Local binary free to 10,000 documents.](https://supermemory.ai/pricing/) | [A user liked running the engine privately in one binary but missed the cloud graph explorer and editing controls.](https://github.com/supermemoryai/supermemory/issues/1943) |
| **Obsidian · Copilot** · [Community Plugins → Copilot → Agents, connect Claude Code, Codex or OpenCode](https://github.com/logancyang/obsidian-copilot/blob/master/README.md). | [Projects keep instructions, context and chats](https://github.com/logancyang/obsidian-copilot/blob/master/docs/projects.md). [Claude memory is controllable per vault](https://github.com/logancyang/obsidian-copilot/releases/tag/4.0.20). [Exact file search or optional Miyo for meaning.](https://github.com/logancyang/obsidian-copilot/blob/master/docs/vault-search-and-indexing.md) | [$0 with your own agent plan, model key or local model](https://www.obsidiancopilot.com/en/pricing). | [Jason Zhang liked searching without leaving Obsidian](https://github.com/logancyang/obsidian-copilot/blob/master/README.md). [A v4 user missed shared learned memory on switching chat backends](https://github.com/logancyang/obsidian-copilot/issues/3309). |
| **Obsidian · Smart Connections** · [Install from Community Plugins and let the vault index](https://smartconnections.app/smart-connections/faq/). | [Local embeddings surface related passages beside the open note](https://smartconnections.app/docs/connections/). [Separate Smart Chat Core pins a thread reference to a note, leaving the transcript with its provider.](https://smartconnections.app/smart-chat/releases/1-5/) | [Core free, no key for local retrieval. Cloud providers optional.](https://smartconnections.app/smart-connections/faq/) | [A writer liked rediscovering article highlights but wanted to exclude them from chat answers.](https://github.com/brianpetro/obsidian-smart-connections/issues/760) |

### Memory services and libraries

| Product and setup | What returns and how | Cost | What people reported |
|---|---|---|---|
| **Mem0** · [`pip install mem0ai`, hosted key](https://docs.mem0.ai/platform/quickstart) or [self-hosted `Memory()` with model and embedder](https://docs.mem0.ai/open-source/overview). | Extracts facts, decisions and plans from messages. [Hosted search](https://docs.mem0.ai/core-concepts/how-it-works) blends vector, keyword and entity matches within user or agent filters. Automatic writes are now additive. | [First 30 days free for 10k adds and 1k searches. With your model key, 50k and 10k/month, then metered overage.](https://mem0.ai/pricing) | [Sunflower praised one-day integration and continuity](https://mem0.ai/blog/how-sunflower-scaled-personalized-recovery-support-to-80-000-users-with-mem0). [A March 2026 OSS user saw a contradiction delete the old fact without saving its replacement.](https://github.com/mem0ai/mem0/issues/4536) |
| **Zep Cloud v4** · [`pip install --upgrade zep-cloud`](https://help.getzep.com/v4/install-sdks), [supply key and create user and thread](https://help.getzep.com/quick-start-guide). | [Facts extracted from messages carry estimated start and end dates](https://help.getzep.com/v4/facts). [The default query uses the last four messages to search text, vectors and the user graph.](https://help.getzep.com/quick-start-guide) | [Free 10k credits/month, Flex $125 for 50k. Each episode costs one credit per 350 bytes rounded up. Retrieval is unmetered.](https://www.getzep.com/pricing/) | [Flockx credited dynamic recall for personalization](https://www.getzep.com/). [A cloud SDK user could not find an accepted fact for at least 30 seconds.](https://github.com/getzep/zep-python/issues/313) |
| **Cognee** · [`uv pip install cognee`](https://docs.cognee.ai/getting-started/installation). [The Python quickstart needs a model key. The keyless demo uses a prebuilt graph.](https://docs.cognee.ai/getting-started/quickstart) | [`remember`](https://docs.cognee.ai/core-concepts/main-operations/remember) splits and embeds text, building a graph. [`recall`](https://docs.cognee.ai/core-concepts/main-operations/recall) routes the query by rules, usually to hybrid graph search. | [Open-source package free](https://www.cognee.ai/ai-agent-memory-cost). [Cloud Standard $0 base, $10 initial usage then $0.10/million tokens.](https://www.cognee.ai/pricing) | [A developer liked the range of retrieval modes](https://github.com/topoteretes/cognee/issues/2913). [A 2025 user got five chunks for both `top_k=2` and `20`.](https://github.com/topoteretes/cognee/issues/764) |

**One small workload.** For 1,000 messages, each a separate 700-byte episode, and 1,000 lookups in a month, [Zep](https://www.getzep.com/pricing/) would charge 2,000 credits, within its free allowance. With one add per message, that uses a tenth of [Mem0’s first-month adds and all its included searches](https://mem0.ai/pricing). [Supermemory](https://supermemory.ai/pricing/) meters text in tokens, so bytes alone cannot price that workload.

## Five priorities

Ranked by expected value, all five designs fit [Beyin’s standard-library-only constraint](docs/v3/README.md). S means a small change within one feature. M spans components. Only [priorities 1 and 5](#measurements) have measurements.

1. **“Son değişiklikten sonra prova nerede?” — prefer the actual change (M).** [Zep distinguishes when a fact held from when it was recorded](https://help.getzep.com/v4/facts). Beyin [already resolves explicit replacements](template/.claude/scripts/beyin_v3.py#L915-L968). The gap is a plain note like “Provalar artık kütüphanede” with no metadata.
   First label fresh pairs such as “Son karar ne?” and “Son teslim tarihi ne?” for the same project. Test a `re` rule on the [returned passages](template/.claude/scripts/beyin_v3_passage.py#L1537-L1580). When the question asks about now and exactly one passage signals a change (“artık”, “yerine”), put it first. Leave the remaining order and Markdown intact.
   Expected gain is fewer stale first choices. [The choir’s new venue moved from fifth to first](#measurements). Require a gain on unseen current questions, no loss on history or deadlines and identical visible IDs. If intent stays ambiguous, offer “Güncel kararı göster” explicitly.

2. **“Neden bu not? · Bu oturumda gizle · Geri al” — explain and dismiss one result (M).** [ChatGPT exposes sources and corrections](https://help.openai.com/en/articles/8590148-memory-in-chatgpt), while [Copilot shows the search behind a result](https://github.com/logancyang/obsidian-copilot/blob/master/docs/vault-search-and-indexing.md). Expected gain is one reversible action to stop an irrelevant passage recurring.
   First render a numbered source, heading and matched words on demand from [delivered spans](template/.claude/scripts/beyin_v3_evidence.py#L46-L67). Store only hashed session, source, revision and span identifiers for dismissals alongside the [delivery ledger](template/.claude/scripts/beyin_v3_dedupe.py#L188-L245). Recheck [eligibility](docs/v3/EVIDENCE.md) before showing even a title. Test undo, edits and a note made private mid-session.

3. **“Bu konuşmada eski notları kullanma” — split recall from saving (M).** [Codex offers two switches per chat](https://developers.openai.com/codex/memories/). Beyin has [persistent context profiles](docs/v3/PREFERENCES.md#profiller-kontrol-aralığı-ve-bağlam) and [`[kaydetme]` for traces](docs/v3/CHAT-TRACE.md). A one-chat choice should spare a settings change and avoid unwanted lookups.
   First add “Notları kullan” and “Sohbet izine izin ver” to the launcher before startup. Pass the choices through `subprocess.run(env=…)`, skip disabled lookups before sync and honor [existing opt-outs](template/.claude/scripts/beyin_v3_hook_main.py#L843-L925). A session may narrow existing permissions only. Test all four combinations in concurrent chats. Keep host history and explicit writes outside the promise.

4. **“Bununla bağlantılı ne var?” — follow one note link (M).** [Basic Memory follows typed relations](https://docs.basicmemory.com/concepts/observations-and-relations) and [Smart Connections surfaces related passages](https://smartconnections.app/docs/connections/). A user could reach a decision titled “Sevkiyat” from a note about “Nakliye” without guessing its name.
   First reuse [link parsing](template/.claude/scripts/beyin_v3.py#L984-L1008) at sync to index source and target IDs in SQLite. On explicit expansion, return at most two unambiguous same-project neighbors with their linking line. Revalidate both ends and the line under [current visibility rules](docs/v3/EVIDENCE.md). Count newly answerable questions and require zero hidden titles. Require an actual link and never inject neighbors automatically.

5. **“İlk ikisini aç, kalanları listele” — optional compact recall (S).** [claude-mem offers an index before detail](https://github.com/thedotmack/claude-mem) and [Letta separates root facts from deeper files](https://docs.letta.com/concepts/memfs). Beyin already offers [manual lists and budget sharing](docs/v3/PREFERENCES.md#aramada-bütçe-paylaşımı-ve-aday-listesi).
   First add a compact option to the [existing formatter](template/.claude/scripts/beyin_v3.py#L4120-L4178) that shows two passages and only titles and paths for the rest. Resolve a number against a freshly validated snapshot on demand. [The trial cut those fields by 36% in bytes but required a second step to see 12 target passages](#measurements). Measure extra calls and total time through answer before offering this on hooks.

## Measurements

[Release candidate](scripts/evaluate_v3_search.py#L55-L84) `b29a5981a`, Python 3.14.10. [Replay](#replay) ran one strict retrieval per question, froze the returned records, and compared orderings. The outcome is the rank of one labelled source per question. Model answers were not scored.

On the [Turkish fixture](tests/fixtures/v3/context_turkish_holdout.json), 64 calls returned 289 records. The [experimental rule](#replay) scanned 64 questions and 73 returned texts. It needed no further file reads, SQL queries or model calls. **The rule was developed while inspecting this fixture. Treat it as exploratory despite the “holdout” filename.**

| Ordering on the same records · [replay modes](#replay) | First | Top two | Top five | Rank improved / worsened |
|---|---:|---:|---:|---:|
| 0 · Release candidate ordering | 43 | 50 | 62 | — |
| 1 · Promote a single change match | 49 | 54 | 62 | 6 / 0 |
| 2 · Promote all change matches | 49 | 54 | 62 | 7 / 1 |
| 3 · Newest update first on current-looking questions | 41 | 45 | 62 | 4 / 6 |

[Mode 1](#replay) gained 9.4 percentage points at rank one. Median time to reorder and score all 64 in memory rose from 11 to 227 µs (repeat run, 12 to 244 µs). Each run used seven passes per arm with alternating order, excluding retrieval. Across the [other five fixtures](docs/v3/QUERY-EXPERIMENTS.md), [first hits stayed at 214/237](#replay). Only one returned text was scanned there, so controls barely exercised the rule.

**Why it helped.** For the [Tuesday rehearsal question](tests/fixtures/v3/context_turkish_holdout.json#L1177-L1181), “artık” in [the note naming Deniz Kitaplığı](tests/fixtures/v3/context_turkish_holdout.json#L1003-L1007) moved the answer source from fifth to first in the [replay](#replay).

**Why it failed.** In the [separate two-note probe](#replay), “son teslim tarihi” means deadline. A meeting change wrongly outranked the due date, moving the target from first to second.

**[Compact view simulation](#replay).** Using original order, UTF-8 bytes for titles, paths and passage bodies fell from 57,570 to 37,008 when only two bodies stayed open. Questions with the target passage immediately visible fell from 62 to 50. This excludes wrappers and follow-up reads.

## Implementation and review

Only [RAPOR.md](RAPOR.md) changes. No runtime, hook, dependency or schema changes. Review the dated [price examples](#reading-the-comparison), the [probe](#replay) and whether any future reorder preserves [delivered evidence and scope](docs/v3/EVIDENCE.md).

### What I rejected

I ruled out newest-first ordering and promoting every matching passage. [Both worsened some ranks](#measurements). Keep compact display opt-in given the [lost immediate coverage](#measurements). A graph service or background model would add setup or usage costs like [Zep](https://www.getzep.com/pricing/) or [claude-mem](https://cmem.ai/).

### What I did not check

I did not install the competitors, verify bills, survey Turkish users, score generated answers or measure live hooks. I used no private vault and did not test other operating systems or run the suite. Product behavior comes from the linked first-party materials.

## Replay

Run from the worktree root in a POSIX shell. The [fixture loader and isolated store](scripts/evaluate_v3_search.py#L34-L84) use synthetic notes. Output gives question, returned-record and scanned-text counts, then mode, hits at 1/2/5 and better/worse ranks, changed questions for mode 1, medians in µs, and body limit with byte count.

<details>
<summary>Show the reproducible command for Python 3.14</summary>

```sh
python3.14 -I -B - <<'PY'
import re, statistics, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, "scripts")
import evaluate_v3_search as e
now = re.compile(r"\b(son|şimdi|güncel|artık|yeni|şu anda)\b", re.I)
change = re.compile(r"\b(artık|yerine|değiş\w*|vazgeç\w*|taşı\w*|yenile\w*|güncel\w*|iptal\w*)\b", re.I)
def replay(mode):
    ranks = []
    for q, target, a in rows:
        if mode and now.search(q):
            if mode == 3:
                a = sorted(a, key=lambda x:x.get("updated_at",""), reverse=True)
            else:
                m = [x for x in a if change.search(x["text"])]
                if mode == 2 or len(m) == 1:
                    a = sorted(a, key=lambda x:x not in m)
        ranks.append(next((i for i,x in enumerate(a,1) if x["id"] == target), 6))
    return ranks
notes = [("Kumsal projesi son teslim tarihi","Kumsal projesi için son teslim tarihi 5 Haziran."),
         ("Kumsal projesi toplantısı","Kumsal projesi toplantısı artık çarşamba günü.")]
for name in "context_turkish_holdout context_turkish context_relevance context_relevance_control context_titles search_benchmark probe".split():
    if name == "probe":
        f = {"records":[dict(id=str(i),source=f"knowledge/{i}.md",title=t,text=b) for i,(t,b) in enumerate(notes)],
             "cases":[dict(query="Kumsal projesi son teslim tarihi nedir?",target_id="0")]}
    else:
        f, _ = e.read_fixture(Path("tests/fixtures/v3", name+".json"))
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        s, _ = e.seed_store(e.load_runtime(), Path(tmp), f)
        rows = []
        for c in f["cases"]:
            kw = {k:c[k] for k in ("project","today") if k in c}
            a = s.context_for("claude", c["query"], strict=True, limit=5, budget_chars=8000, **kw)["records"]
            rows.append((c["query"], c["target_id"], a))
        s.close()
    print(name, len(rows), sum(len(a) for q,t,a in rows), sum(len(a) for q,t,a in rows if now.search(q)))
    times = [[],[]]
    for j in range(7):
        for mode in (j%2, 1-j%2):
            start = time.perf_counter_ns()
            replay(mode)
            times[mode].append(time.perf_counter_ns()-start)
    base = replay(0)
    for mode in range(4):
        v = replay(mode)
        print(mode, v.count(1), sum(i<=2 for i in v), sum(i<=5 for i in v), sum(i<j for i,j in zip(v,base)), sum(i>j for i,j in zip(v,base)))
        if mode == 1: print([(q,b,w) for (q,_,_),b,w in zip(rows,base,v) if b != w])
    print([statistics.median(x)/1000 for x in times])
    for k in (5,2):
        print(k, sum(len((x["title"]+x["source"]+(x["text"] if i<k else "")).encode()) for q,t,a in rows for i,x in enumerate(a)))
PY
```

</details>
