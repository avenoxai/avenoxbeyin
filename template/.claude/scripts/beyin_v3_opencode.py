"""Vault-local OpenCode plugin around the single installed lifecycle adapter."""
import json
import os
import sys

WRITE_TOOLS = ('edit', 'write', 'patch', 'apply_patch', 'multiedit')

PLUGIN = r'''// Beyin V3 OpenCode plugin; installer-owned, removed by rollback and uninstall.
import { execFile } from "node:child_process"
import { closeSync, constants, fstatSync, openSync, readSync, statSync } from "node:fs"
import { dirname, isAbsolute, join } from "node:path"
import { fileURLToPath } from "node:url"

const PYTHON = process.env.BEYIN_PYTHON || __PYTHON__
const VAULT = dirname(dirname(dirname(fileURLToPath(import.meta.url))))
const HOOK = join(VAULT, ".claude", "scripts", "beyin_v3_hook.py")
const WRITE_TOOLS = new Set(__WRITE_TOOLS__)

function runtimeState() {
  // The installer writes a small regular file. A pipe, device or oversized file at this name
  // is ignored: a blocking or endless read here would hang the client itself. A UTF-8 BOM from
  // Notepad or PowerShell 5 is accepted, as the installer accepts it.
  let fd
  try {
    const path = join(VAULT, ".beyin-runtime.json")
    if (!statSync(path).isFile()) return null
    fd = openSync(path, constants.O_RDONLY | (constants.O_NONBLOCK || 0))
    const info = fstatSync(fd)
    if (!info.isFile() || info.size > 65536) return null
    const buffer = Buffer.alloc(info.size)
    const length = readSync(fd, buffer, 0, info.size, 0)
    const data = JSON.parse(buffer.toString("utf8", 0, length).replace(/^\uFEFF/, ""))
    return typeof data?.state === "string" && isAbsolute(data.state) ? data.state : null
  } catch {
    return null
  } finally {
    if (fd !== undefined) try { closeSync(fd) } catch {}
  }
}

function runHook(state, payload) {
  // Fail open: any transport failure means no context, never a broken OpenCode turn.
  // null marks that failure (error, timeout, unreadable answer); "" is an answer with no context.
  return new Promise((resolve) => {
    try {
      const child = execFile(PYTHON, [HOOK, "--vault", VAULT, "--state", state, "--harness", "opencode"],
        { timeout: __TIMEOUT__, maxBuffer: 4 * 1024 * 1024, windowsHide: true,
          env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONDONTWRITEBYTECODE: "1" } },
        (error, stdout) => {
          try {
            const answer = error ? null : JSON.parse(String(stdout || "{}"))
            const text = answer?.hookSpecificOutput?.additionalContext
            resolve(answer === null || typeof answer !== "object" ? null : typeof text === "string" ? text : "")
          } catch {
            resolve(null)
          }
        })
      child.on("error", () => resolve(null))
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(payload))
    } catch {
      resolve(null)
    }
  })
}

// The hook reads at most 1,000,000 characters and JSON escaping can make one character six,
// so a pasted log or page is clipped well below that: retrieval needs only its head, and a cut
// payload would answer nothing. An opt-out tag past the cut still holds.
const PROMPT_LIMIT = 100000
const OPT_OUT = /\[(?:kaydetme|nosave)\]/iu

function clip(prompt) {
  if (typeof prompt !== "string" || prompt.length <= PROMPT_LIMIT) return prompt
  const code = prompt.charCodeAt(PROMPT_LIMIT - 1)
  const head = prompt.slice(0, code >= 0xd800 && code <= 0xdbff ? PROMPT_LIMIT - 1 : PROMPT_LIMIT)
  return OPT_OUT.test(prompt) ? head + "\n[kaydetme]" : head
}

// A failed SessionStart is asked again, without the prompt, on the next messages; after this many
// tries the session goes on without its opening instead of paying for it on every message.
const START_TRIES = 3

// The session's own folder: 2.x keeps it under location (checked on 2.0.18 and 2.2.6),
// 1.x on the session itself. Never the process directory of the service.
function directoryOf(value) {
  const directory = value?.location?.directory ?? value?.directory
  return typeof directory === "string" && directory ? directory : undefined
}

// One session tracker behind both plugin APIs, so 1.x and 2.x queue identical events.
function lifecycle(state, infoOf) {
  const sessions = new Map()
  const opening = new Map()
  const generations = new Map()
  // The hook names the project from cwd; without it every session in every folder is
  // attributed to whichever directory the OpenCode service was started in.
  const send = (event, id, prompt) => {
    const info = sessions.get(id)
    return runHook(state, { hook_event_name: event, session_id: id, ...(info?.cwd ? { cwd: info.cwd } : {}),
      ...(prompt === undefined ? {} : { prompt: clip(prompt) }) })
  }
  const tracked = (id) => {
    const info = typeof id === "string" && id ? sessions.get(id) : undefined
    return info && !info.child ? info : undefined
  }

  function open(id) {
    if (sessions.has(id)) return Promise.resolve(sessions.get(id))
    if (opening.has(id)) return opening.get(id)
    const gen = generations.get(id) || 0
    const pending = (async () => {
      let info = {}
      try {
        info = (await infoOf(id)) || {}
      } catch {}
      // Sub-agent sessions never submit receipts; tracking them would report false gaps.
      const entry = { child: Boolean(info.child), cwd: info.cwd, start: null, tries: 0, starting: false, turn: "", ended: false }
      if ((generations.get(id) || 0) !== gen) {
        entry.ended = true
        return entry
      }
      sessions.set(id, entry)
      return entry
    })()
    opening.set(id, pending)
    pending.finally(() => {
      if (opening.get(id) === pending) opening.delete(id)
    })
    return pending
  }

  return {
    sessions,
    tracked,
    async message(id, prompt) {
      if (typeof id !== "string" || !id) return
      const info = await open(id)
      if (info.child || info.ended || sessions.get(id) !== info) return
      if (info.start === null && info.tries === 0) {
        info.tries = 1
        info.starting = true
        try {
          info.start = await send("SessionStart", id, prompt())
        } finally {
          info.starting = false
        }
        return info
      }
      if (info.start === null && !info.starting) {
        // Only a real answer is kept for the session; the prompt goes with this turn's own event.
        info.tries += 1
        info.starting = true
        try {
          info.start = await send("SessionStart", id)
          if (info.start === null && info.tries >= START_TRIES) info.start = ""
        } finally {
          info.starting = false
        }
      }
      info.turn = (await send("UserPromptSubmit", id, prompt())) ?? ""
      return info
    },
    // SessionStart context stays for the whole session, the latest prompt context for its turn.
    context(id) {
      const info = tracked(id)
      return info ? [...new Set([info.start, info.turn].filter((text) => text))] : []
    },
    async tool(id, tool) {
      if (tracked(id) && WRITE_TOOLS.has(tool)) await send("PostToolUse", id)
    },
    async compact(id) {
      if (tracked(id)) await send("PreCompact", id)
    },
    async stop(id) {
      if (tracked(id)) await send("Stop", id)
    },
    async end(id) {
      if (typeof id !== "string" || !id) return
      generations.set(id, (generations.get(id) || 0) + 1)
      opening.delete(id)
      const info = tracked(id)
      if (info && !info.ended) {
        info.ended = true
        await send("SessionEnd", id)
      }
      if (!info || sessions.get(id) === info) sessions.delete(id)
    },
  }
}

// OpenCode 1.x: a factory returning named hooks.
export const BeyinV3 = async ({ client, directory } = {}) => {
  const state = runtimeState()
  if (!state) return {}
  const core = lifecycle(state, async (id) => {
    let session
    try {
      session = (await client?.session?.get?.({ path: { id } }))?.data
    } catch {}
    return { child: session?.parentID, cwd: directoryOf(session) ?? directoryOf({ directory }) }
  })

  return {
    "chat.message": async (input, output) => {
      await core.message(input?.sessionID, () => (output?.parts || [])
        .filter((part) => part?.type === "text" && !part.synthetic && typeof part.text === "string")
        .map((part) => part.text).join("\n"))
    },
    // The only request-time injection channel.
    "experimental.chat.system.transform": async (input, output) => {
      if (Array.isArray(output?.system)) output.system.push(...core.context(input?.sessionID))
    },
    "tool.execute.after": async (input) => {
      await core.tool(input?.sessionID, input?.tool)
    },
    "experimental.session.compacting": async (input) => {
      await core.compact(input?.sessionID)
    },
    event: async ({ event } = {}) => {
      if (event?.type === "session.idle") await core.stop(event.properties?.sessionID)
      else if (event?.type === "session.deleted") await core.end(event.properties?.info?.id)
    },
  }
}

// OpenCode 2.0 ends a turn with an execution event and no longer emits session.idle;
// idle stays accepted so a release that brings it back cannot double Stop.
const TURN_END = new Set(["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted", "session.idle"])

// OpenCode 2.x: setup(ctx) registers hooks on the context and returns a cleanup.
async function setup(ctx) {
  const state = runtimeState()
  if (!state) return
  const core = lifecycle(state, async (id) => {
    let session
    try {
      session = await ctx?.session?.get?.({ sessionID: id })
    } catch {}
    return { child: session?.parentID, cwd: directoryOf(session) ?? directoryOf(ctx) }
  })
  const hook = async (register) => {
    try {
      await register()
    } catch {}
  }

  await hook(() => ctx.session.hook("prompt", async (event) => {
    const info = await core.message(event?.sessionID, () => (typeof event?.prompt?.text === "string" ? event.prompt.text : ""))
    if (info) info.awaitingStop = true
  }))
  await hook(() => ctx.session.hook("context", async (event) => {
    if (Array.isArray(event?.system))
      for (const text of core.context(event?.sessionID)) event.system.push({ type: "text", text })
  }))
  await hook(() => ctx.tool.hook("execute.after", async (event) => {
    if (event?.status !== "error") await core.tool(event?.sessionID, event?.tool)
  }))
  await hook(() => ctx.session.hook("compaction", async (event) => {
    await core.compact(event?.sessionID)
  }))

  const controller = new AbortController()
  ;(async () => {
    try {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        const id = event?.data?.sessionID
        const info = core.tracked(id)
        // One Stop per prompted turn, whichever end event arrives.
        if (TURN_END.has(event?.type) && info?.awaitingStop) {
          info.awaitingStop = false
          await core.stop(id)
        } else if (event?.type === "session.deleted") await core.end(id)
      }
    } catch {}
  })()

  // Plugins live in the background service, which outlives any client, so SessionEnd
  // comes from session.deleted or from this cleanup when the service stops or reloads.
  return async () => {
    controller.abort()
    await Promise.all([...core.sessions.keys()].map((id) => core.end(id)))
  }
}

// 2.x reads { id, setup }; 1.x (1.3.4+) reads { id, server } and ignores setup.
export default { id: "beyin-v3", server: BeyinV3, setup }
'''


def plan_plugin(vault, state):
    """Return plugin bytes; vault comes from the file location and state from .beyin-runtime.json."""
    if any(char in sys.executable for char in '\r\n\x00'):
        raise ValueError('Unsupported interpreter path')
    source = (PLUGIN.replace('__PYTHON__', json.dumps(sys.executable))
              .replace('__TIMEOUT__', '20000' if os.name == 'nt' else '6000')
              .replace('__WRITE_TOOLS__', json.dumps(list(WRITE_TOOLS))))
    return {'.opencode/plugins/beyin-v3.js': source.encode('utf-8')}
