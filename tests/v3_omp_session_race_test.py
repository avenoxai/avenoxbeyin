"""OMP hook async lifecycle race tests: shutdown resurrection, prompt racing start, overlapping starts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_omp as omp

NODE = shutil.which('node')

FAKE_HOOK = r'''
import json
import os
from pathlib import Path
import sys
import time

payload = json.loads(sys.stdin.read() or "{}")
event = payload.get("hook_event_name", "")
session = payload.get("session_id", "")
ctl = Path(os.environ["OMP_RACE_CTL"])
seq_file = ctl / "start-seq.txt"
events_file = ctl / "events.jsonl"

def log(item):
    with events_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(item) + "\n")

def wait_for(marker, timeout=8.0):
    deadline = time.monotonic() + timeout
    while not marker.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"timed out waiting for {marker.name}")
        time.sleep(0.01)

mode = os.environ["OMP_RACE_MODE"]
context = ""

if event == "SessionStart":
    seq = 1
    if seq_file.exists():
        seq = int(seq_file.read_text(encoding="utf-8").strip()) + 1
    seq_file.write_text(str(seq), encoding="utf-8")
    log({"event": event, "session": session, "seq": seq, "phase": "enter"})
    if mode == "shutdown_during_start":
        (ctl / "start-entered").write_text("1", encoding="utf-8")
        wait_for(ctl / "release-start")
        context = "STALE_AFTER_SHUTDOWN"
    elif mode == "prompt_during_start":
        (ctl / "start-entered").write_text("1", encoding="utf-8")
        wait_for(ctl / "release-start")
        context = "OPENING_CONTEXT"
    elif mode == "overlapping_starts":
        if seq == 1:
            (ctl / "start1-entered").write_text("1", encoding="utf-8")
            wait_for(ctl / "release-start1")
            context = "STALE_OPENING"
        else:
            context = "FRESH_OPENING"
    log({"event": event, "session": session, "seq": seq, "phase": "exit"})
elif event == "UserPromptSubmit":
    prompt = payload.get("prompt", "")
    log({"event": event, "session": session, "prompt": prompt})
    context = f"TURN:{prompt}"
elif event == "SessionEnd":
    log({"event": event, "session": session})

print(json.dumps({"hookSpecificOutput": {"additionalContext": context}}))
'''

DRIVER = r'''
import { existsSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { pathToFileURL } from "node:url"

const pluginPath = process.argv[2]
const vault = process.argv[3]
const ctl = process.argv[4]
const mode = process.argv[5]

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const waitFor = async (name, timeout = 8000) => {
  const path = join(ctl, name)
  const deadline = Date.now() + timeout
  while (!existsSync(path)) {
    if (Date.now() >= deadline) throw new Error(`timed out waiting for ${name}`)
    await sleep(10)
  }
}

const handlers = {}
const pi = { on: (name, fn) => { handlers[name] = fn } }
const mod = await import(pathToFileURL(pluginPath).href)
mod.default(pi)

const ctx = {
  cwd: vault,
  sessionManager: { getSessionId: () => "omp-race", getEntries: () => [{ type: "message" }] },
}

if (mode === "shutdown_during_start") {
  const startP = handlers.session_start({}, ctx)
  await waitFor("start-entered")
  await handlers.session_shutdown({}, ctx)
  writeFileSync(join(ctl, "release-start"), "1")
  await startP
  const after = await handlers.before_agent_start({ prompt: "reused" }, ctx)
  console.log(JSON.stringify({ after: after?.message?.content ?? null }))
} else if (mode === "prompt_during_start") {
  const startP = handlers.session_start({}, ctx)
  await waitFor("start-entered")
  const firstP = handlers.before_agent_start({ prompt: "p1" }, ctx)
  setTimeout(() => writeFileSync(join(ctl, "release-start"), "1"), 120)
  const [, first] = await Promise.all([startP, firstP])
  const second = await handlers.before_agent_start({ prompt: "p2" }, ctx)
  console.log(JSON.stringify({
    first: first?.message?.content ?? null,
    second: second?.message?.content ?? null,
  }))
} else if (mode === "overlapping_starts") {
  const start1 = handlers.session_start({}, ctx)
  await waitFor("start1-entered")
  await handlers.session_switch({ reason: "new" }, ctx)
  writeFileSync(join(ctl, "release-start1"), "1")
  await start1
  const first = await handlers.before_agent_start({ prompt: "after-switch" }, ctx)
  console.log(JSON.stringify({ first: first?.message?.content ?? null }))
} else {
  throw new Error(`unknown mode: ${mode}`)
}
'''


@unittest.skipUnless(NODE, 'node is required to execute the OMP hook')
class OmpSessionRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-omp-race-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = self.tmp / 'vault'
        self.state = self.tmp / 'state'
        self.ctl = self.tmp / 'ctl'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.ctl.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8')
        (self.vault / '.claude/scripts/beyin_v3_hook.py').write_text(FAKE_HOOK, encoding='utf-8')
        rendered = omp.plan_plugin(self.vault, self.state)
        self.plugin = self.tmp / 'beyin-v3.mjs'
        self.plugin.write_bytes(rendered['.omp/hooks/pre/beyin-v3.ts'])
        self.driver = self.tmp / 'driver.mjs'
        self.driver.write_text(DRIVER, encoding='utf-8')

    def run_mode(self, mode: str) -> dict:
        env = dict(os.environ, BEYIN_PYTHON=sys.executable, BEYIN_VAULT=str(self.vault),
                   OMP_RACE_CTL=str(self.ctl), OMP_RACE_MODE=mode)
        proc = subprocess.run([NODE, str(self.driver), str(self.plugin), str(self.vault),
                               str(self.ctl), mode],
                              capture_output=True, text=True, encoding='utf-8', env=env, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_shutdown_during_session_start_does_not_resurrect_pinned(self):
        result = self.run_mode('shutdown_during_start')
        self.assertNotIn('STALE_AFTER_SHUTDOWN', result['after'] or '')

    def test_before_agent_start_waits_for_in_flight_session_start(self):
        result = self.run_mode('prompt_during_start')
        self.assertIn('OPENING_CONTEXT', result['first'] or '')
        self.assertIn('TURN:p1', result['first'] or '')
        self.assertNotIn('OPENING_CONTEXT', result['second'] or '')
        self.assertIn('TURN:p2', result['second'] or '')

    def test_overlapping_session_start_keeps_latest_opening(self):
        result = self.run_mode('overlapping_starts')
        self.assertIn('FRESH_OPENING', result['first'] or '')
        self.assertNotIn('STALE_OPENING', result['first'] or '')


if __name__ == '__main__':
    unittest.main()
