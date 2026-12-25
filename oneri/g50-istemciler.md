# Verdict

Beyin now defers receipt, learning and handoff reminders while [Claude Code reports a running subagent or workflow](https://code.claude.com/docs/en/hooks#stop-input).
Across 21 synthetic pauses, premature continuation requests fell from 21 to zero and median in-process hook time fell from 2.71 to 1.39 ms.
Merge now, with the caveat that delivery depends on a later normal stop and has yet to be verified in a live client.

## What changed and why

After an edit, Claude can stop to wait for a background review. Beyin used to ask for a receipt immediately, spending its one reminder before the review arrived.
Now a receipt written before the next ordinary stop satisfies the check. If still missing, it gets one reminder then.
Claude [added the field in 2.1.145](https://code.claude.com/docs/en/changelog?v=2.1.145) and [runs most subagents in the background by default](https://code.claude.com/docs/en/sub-agents).

- [Hook](template/.claude/scripts/beyin_v3_hook_main.py) checks only task type and status after recording editor, CLI or shell evidence and before querying receipts. Vault and global bridge share this decision. Stop checkpoints still enter the queue. No new state, client settings, dependencies or note access.
- [Context fill](template/.claude/scripts/beyin_v3_context_fill.py) uses the same signal to delay its optional handoff prompt without advancing the reminder counter. [Turkish guidance](docs/v3/PREFERENCES.md#stopta-receipt-hatırlatması) covers the timing.
- Review the placement after shell observation and the `stop_hook_active` exception. A continued stop still closes an answered edit window. Missing fields and other clients keep their behavior. Only `running` subagents and workflows count. Shell jobs, monitors and schedules can last indefinitely.
- Risk is delayed delivery if unrelated work stays running. Closing the session before the next normal stop can skip a reminder, and compaction can reset the optional token threshold first.

## Measurement

I ran the JSON hook in process on macOS with Python 3.11.14, a temporary vault, 2,000 unrelated SQLite receipts and worker spawning disabled. Each sample starts a fresh edited session with no receipt. One warm-up pair, then 21 pairs with alternating order. Timings include the test harness and exclude interpreter launch and model latency. Counts are totals per 21 stops.

| Stop input | Median ms, RC → patch | Receipt SELECTs | Block decisions | UTF-8 reason bytes |
| --- | ---: | ---: | ---: | ---: |
| Running subagent | 2.710 → 1.394 | 21 → 0 | 21 → 0 | 21,924 → 0 |
| Field absent | 2.693 → 2.634 | 21 → 21 | 21 → 21 | 21,924 → 21,924 |

The saved work is at the pause. If the agent never writes a receipt, the request moves to the later stop. These counts do not measure model calls or answer quality.

Repeat from the repository root with a fresh temporary directory.

```sh
d=$(mktemp -d /tmp/beyin-stop.XXXXXXXX)
t=tests/v3_claude_background_stop_test.py
git archive --format=zip -o "$d/base.zip" b29a5981a template/.claude/scripts tests/v3_package_helpers.py
python3.11 -B -S -m zipfile -e "$d/base.zip" "$d/base"
cp "$t" "$d/base/tests/"
python3.11 -B -S "$d/base/$t" --measure
python3.11 -B -S "$t" --measure
python3.11 -B -S "$t"
```

The [eight regression tests](tests/v3_claude_background_stop_test.py) fail in six cases on the RC and pass on Python 3.11, 3.12, 3.13 and 3.14 with the patch. Seven selected existing hook tests and seven context-fill tests also passed.
A separate fresh install replayed edit and handoff cases through both Python entry points with synthetic stdin. Each returned quiet, block, quiet for busy, idle, repeated idle. The task description marker was absent from runtime files.

## Official client contracts checked 2026-12-25

The [V3 installer](scripts/install_v3.py) registers six events for Claude and Codex, covering session start, prompt, editor writes, stop, pre-compaction and session end. It manages an `AGENTS.md` block, a Claude import on fresh installs and [skill copies](template/.claude/scripts/beyin_v3_managed.py) under `.agents`, `.claude` and `.kiro`. Discovery alone does not prove delivery.

| Client | Official hook behavior | Instructions, memory and skills | Beyin comparison |
| --- | --- | --- | --- |
| Claude Code | [Hooks](https://code.claude.com/docs/en/hooks) inject `additionalContext` without a chat message. Stop can request another turn. | [CLAUDE.md, AGENTS.md fallback and auto MEMORY.md](https://code.claude.com/docs/en/memory), [.claude/skills](https://code.claude.com/docs/en/skills) | Already injects at opening and prompt. This patch uses `Stop.background_tasks` in the existing registration. |
| Codex | [Hooks](https://developers.openai.com/codex/hooks/) support developer context, per-handler `additionalContextLimit`, async and `Interrupt`. Background results cannot control the triggering action. | [AGENTS.md and overrides](https://developers.openai.com/codex/guides/agents-md/), [generated local memories](https://developers.openai.com/codex/memories/), [.agents/skills](https://developers.openai.com/codex/skills/) | Six synchronous commands in `.codex/hooks.json`. The installer preserves a bounded opening-limit opt-in. No interrupt handler. |
| Gemini CLI | [BeforeAgent](https://geminicli.com/docs/hooks/reference/) can add turn-only context. `PreCompress` cannot inject it. | [GEMINI.md or configurable AGENTS.md](https://geminicli.com/docs/cli/gemini-md/), [experimental reviewed memory drafts](https://geminicli.com/docs/cli/auto-memory/), [.agents/skills alias](https://geminicli.com/docs/cli/skills/) | Shared skills are discoverable. No Gemini CLI event adapter. The Antigravity adapter uses different events. |
| Cursor | [Agents Window hooks](https://cursor.com/docs/agent/hooks) accept `sessionStart.additional_context`. Native `beforeSubmitPrompt` documents validation only. | [Rules and AGENTS.md](https://cursor.com/docs/context/rules), [memory page now redirects to rules](https://cursor.com/docs/context/memories), [.agents/skills](https://cursor.com/docs/context/skills) | No dedicated wiring. [Third-party imports](https://docs.grok.com/build/agents-window/reference/third-party-hooks) can load Beyin’s Claude settings by default. Cursor documentation now redirects to Grok Build. |
| Copilot CLI | [Command hooks](https://docs.github.com/en/copilot/reference/hooks-reference) can add context at session start. `userPromptSubmitted` drops output. `userPromptTransformed` rewrites stored model input. | [AGENTS.md and Copilot instructions](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions), [shared repo facts and personal memory](https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-memory), [shared skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) | No dedicated adapter. [CLI discovery](https://docs.github.com/en/copilot/reference/hooks-reference#hooks-locations) also reads `.claude/settings.local.json`. Test for duplicate runs before adding hooks. |
| OpenCode | [Server plugins](https://opencode.ai/docs/build/plugins/server) can change session context and handle compaction. | [AGENTS.md with CLAUDE.md fallback](https://opencode.ai/docs/instructions/), [session summaries](https://opencode.ai/docs/compaction/), [compatible skills](https://opencode.ai/docs/skills/) | [Shipped JS plugin](docs/v3/OPENCODE.md) maps 1.x transforms and 2.x prompt/context hooks to six events. Stop records activity without a receipt prompt. |
| Kiro | [Triggers](https://kiro.dev/docs/hooks/types/) and [shell actions](https://kiro.dev/docs/hooks/actions/) add stdout to context. CLI V3 3.6+ saves output over 3,000 characters to a file. | [Steering and AGENTS.md](https://kiro.dev/docs/steering/), [local account memory and optional sync](https://kiro.dev/docs/memory/), [.kiro/skills and CLI aliases](https://kiro.dev/docs/skills/) | [Four hooks](docs/v3/KIRO.md) unwrap context as plain text. No Kiro-specific size budget, so long openings risk a file spill. |
| Amp | [Plugin API](https://ampcode.com/docs/plugin-api) allows hidden `agent.start` messages and distinguishes done, error and cancelled at `agent.end`. | [AGENTS.md hierarchy](https://ampcode.com/docs/customize/agents-md), [prior thread references](https://ampcode.com/docs/prompting), [.agents and .claude skills](https://ampcode.com/docs/customize/skills) | Shared instructions and skills fit. No [Amp plugin](https://ampcode.com/docs/customize/plugins) for automatic context or receipts. |

## Next steps in value order

1. **Verify live pause timing (S).** Establish how often one premature continuation can be saved. In a disposable Claude session edit one synthetic note and launch a delayed reviewer. Count only event names, task types, statuses and decisions through the first idle stop.
2. **Check Claude hook imports in Cursor and Copilot (S).** Avoid duplicate calls and mislabelled receipts. Start each in a disposable project with one inert Claude handler and count invocations and visible context markers before adding dedicated wiring.
3. **Fit Kiro output to its client limit (M).** Keep the handoff visible and avoid a temporary copy. Replay Turkish and emoji openings at the 3,000-character boundary, measure the client’s counting unit and reserve space for the trailing newline in the existing renderer.
4. **Add opt-in Gemini CLI recall (M).** Deliver notes on the first relevant prompt. Map `BeforeAgent.prompt` to the shared read-only lookup and emit only `hookSpecificOutput.additionalContext`. Test opt-out, private markers and compression before wiring writes.

## Tried and rejected

- I simulated skipping reminder processing before checking for edits. With shell evidence available only at the pause, both the pause and the idle stop stayed silent. The shipped placement preserved the edit and reminded once at idle.
- [Async Claude hooks](https://code.claude.com/docs/en/hooks#run-hooks-in-the-background) and [async Codex hooks](https://developers.openai.com/codex/hooks/) can miss the first answer or race the stop check. A background stop cannot request continuation.
- `suppressOutput` has no effect in Claude and is unsupported for Codex tool output. Existing context delivery already avoids a new user message.
- Custom session titles can be stale or set by another hook. Using a title as project authority could hide the right rules. Mirroring vault notes into native memory would create extra copies outside Beyin’s visibility checks.

## Unchecked

No live client, account, model, networked vault, Windows or Linux run. No end-to-end latency estimate, full suite, or background-worker race test. The eight-client comparison is based on official documentation and repository code.
