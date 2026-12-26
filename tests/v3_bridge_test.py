"""Global boundary adapters exercised in isolated homes, never user hook settings."""
import base64
import contextlib
import io
import hashlib
import json
import os
import re
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import sys
import unittest
import zipfile
from unittest.mock import patch

from v3_package_helpers import (HANG_GUARD, ScratchDirectory, clean_environ, inherited_env, install, snapshot,
                                 without_hook_clock)

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_hook as hook
from beyin_v3_sync import SyncEngine


def _supports_file_operation(operation):
    with ScratchDirectory() as directory:
        path = Path(directory) / 'settings.json'
        path.touch()
        try:
            operation(path)
        except (AttributeError, OSError, NotImplementedError):
            return False
        return True


# Drives the generated global plugin the way OpenCode 2.x does: setup(ctx), prompt,
# request-time context, then the event stream. Prints one JSON line.
OPENCODE_DRIVER = r"""
import { pathToFileURL } from "node:url"
const [plugin, project, elsewhere] = process.argv.slice(1)
const sessions = { "bridge-1": project, "bridge-out": elsewhere, "bridge-sub": project }
const hooks = {}
const register = (domain) => async (name, callback) => {
  hooks[`${domain}.${name}`] = callback
  return { dispose: async () => {} }
}
const pending = []
let notify = null
let idle = null
let aborted = false
function subscribe({ signal } = {}) {
  signal?.addEventListener("abort", () => { aborted = true; notify?.() })
  return (async function* () {
    while (!aborted) {
      if (pending.length) { yield pending.shift(); continue }
      idle?.()
      await new Promise((resolve) => { notify = resolve })
      notify = null
    }
    idle?.()
  })()
}
const emit = (type, sessionID) => new Promise((resolve) => {
  idle = resolve
  pending.push({ id: `evt-${pending.length}`, type, data: { sessionID } })
  notify?.()
})
// OpenCode 2.0.18 and 2.2.6 keep the folder under location, on the session and on ctx.
const ctx = {
  session: { hook: register("session"),
    get: async ({ sessionID }) => ({ id: sessionID, projectID: "global", parentID: sessionID === "bridge-sub" ? "bridge-1" : undefined,
                                    location: { directory: sessions[sessionID] } }) },
  event: { subscribe },
  location: { directory: elsewhere, workspaceID: undefined, project: { id: "global", directory: elsewhere } },
}
const mod = await import(pathToFileURL(plugin).href)
const definition = mod.default
const cleanup = await definition.setup(ctx)
const prompt = (sessionID) => hooks["session.prompt"]({ sessionID, messageID: "msg", prompt: { text: "hi", files: [] }, delivery: "steer" })
const system = async (sessionID) => {
  const event = { sessionID, agent: "build", model: {}, system: [{ type: "text", text: "base" }], messages: [], options: {}, tools: {} }
  await hooks["session.context"](event)
  return event.system.slice(1)
}
const result = { id: definition?.id, keys: Object.keys(hooks).sort() }
await prompt("bridge-1")
result.allowed = await system("bridge-1")
await emit("session.execution.succeeded", "bridge-1")
await prompt("bridge-out")
result.blocked = await system("bridge-out")
await prompt("bridge-sub")
result.child = await system("bridge-sub")
await emit("session.deleted", "bridge-1")
await cleanup()
console.log(JSON.stringify(result))
process.exit(0)
"""

# A 2.x instance whose session folder cannot be read: no location on the session or ctx.
# The service directory (the Node cwd here) must never stand in for it.
OPENCODE_NO_FOLDER_DRIVER = r"""
import { pathToFileURL } from "node:url"
const [plugin] = process.argv.slice(1)
const hooks = {}
const register = (domain) => async (name, callback) => {
  hooks[`${domain}.${name}`] = callback
  return { dispose: async () => {} }
}
const events = [{ type: "session.execution.succeeded", data: { sessionID: "lost-1" } },
                { type: "session.execution.succeeded", data: { sessionID: "lost-2" } }]
let release
const ready = new Promise((resolve) => { release = resolve })
async function* subscribe() {
  await ready
  yield* events
}
const ctx = {
  session: { hook: register("session"),
    get: async ({ sessionID }) => {
      if (sessionID === "lost-2") throw new Error("session lookup failed")
      return { id: sessionID, projectID: "global" }
    } },
  event: { subscribe },
}
const definition = (await import(pathToFileURL(plugin).href)).default
const cleanup = await definition.setup(ctx)
const result = {}
for (const sessionID of ["lost-1", "lost-2"]) {
  await hooks["session.prompt"]({ sessionID, messageID: "msg", prompt: { text: "hi", files: [] }, delivery: "steer" })
  const event = { sessionID, agent: "build", model: {}, system: [], messages: [], options: {}, tools: {} }
  await hooks["session.context"](event)
  result[sessionID] = event.system
}
release()
await new Promise((resolve) => setTimeout(resolve, 200))
await cleanup()
console.log(JSON.stringify(result))
process.exit(0)
"""

# One imported module, as in a running OpenCode service that never re-imports a changed
# plugin file: a reinstall with other roots and an uninstall must still apply to it.
OPENCODE_RESCOPE_DRIVER = r"""
import { copyFileSync, unlinkSync } from "node:fs"
import { pathToFileURL } from "node:url"
const [plugin, settings, narrowed, project, other] = process.argv.slice(1)
const folders = { "scope-a": project, "scope-b": project, "scope-c": other, "scope-d": other }
const hooks = {}
const register = (domain) => async (name, callback) => {
  hooks[`${domain}.${name}`] = callback
  return { dispose: async () => {} }
}
async function* subscribe({ signal } = {}) {
  await new Promise((resolve) => signal?.addEventListener("abort", resolve))
}
const ctx = {
  session: { hook: register("session"),
    get: async ({ sessionID }) => ({ id: sessionID, projectID: "global", location: { directory: folders[sessionID] } }) },
  event: { subscribe },
  location: { directory: other },
}
const cleanup = await (await import(pathToFileURL(plugin).href)).default.setup(ctx)
const open = async (sessionID) => {
  await hooks["session.prompt"]({ sessionID, messageID: "msg", prompt: { text: "hi", files: [] }, delivery: "steer" })
  const event = { sessionID, agent: "build", model: {}, system: [], messages: [], options: {}, tools: {} }
  await hooks["session.context"](event)
  return event.system.length
}
const result = { a: await open("scope-a") }
copyFileSync(narrowed, settings)
result.b = await open("scope-b")
result.c = await open("scope-c")
unlinkSync(settings)
result.d = await open("scope-d")
await cleanup()
console.log(JSON.stringify(result))
process.exit(0)
"""


class BridgeTest(unittest.TestCase):
    def cleanup_tmp(self):
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def setUp(self):
        kwargs = {'ignore_cleanup_errors': True} if sys.version_info >= (3, 10) else {}
        self.tmp = ScratchDirectory(**kwargs)
        self.addCleanup(self.cleanup_tmp)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Brain Space'; self.vault.mkdir()
        self.state = self.root / 'state'
        self.project = self.root / 'Projects' / 'Örnek Space'; self.project.mkdir(parents=True)
        self.home = self.root / 'home'; self.home.mkdir()
        # A CLI child finds its client settings the way bridge.*_path(home=self.home) does: GitHub's
        # Ubuntu runner sets XDG_CONFIG_HOME, which would send an OpenCode install to the real ~/.config.
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / '.config'),
                        BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
            self.env.pop(key, None)
        self.payload = dict(hook_event_name='SessionStart', session_id='one-session', event_id='start',
                            cwd=str(self.project), prompt='TRANSCRIPT_CANARY')

    def invoke(self, payload=None, extra=(), harness='codex', script=None, cwd=None):
        command = [sys.executable, str(script or SCRIPTS / 'beyin_v3_bridge.py'),
                   '--vault', str(self.vault), '--state', str(self.state), '--harness', harness,
                   '--project-root', str(self.root / 'Projects'), *extra]
        result = subprocess.run(command, input=json.dumps(self.payload if payload is None else payload),
                                text=True, encoding='utf-8', capture_output=True, env=self.env,
                                cwd=cwd or self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def write_manual_context_task(self, name, **fields):
        # Exercise hand-edited Markdown, not task_create's canonical-status validation.
        record = dict(kind='task', id=name, title=name, status='active',
                      due_at='2026-09-01', project=self.project.name, owner='user')
        record.update(fields)
        path = self.vault / 'tasks' / (name + '.md')
        path.parent.mkdir(exist_ok=True)
        metadata = '\n'.join(key + ': ' + json.dumps(value, ensure_ascii=False)
                             for key, value in record.items() if value is not None)
        path.write_text('---\n' + metadata + '\n---\nTask body\n', encoding='utf-8')
        return path

    def test_parser_returns_codes_to_embedders_and_preserves_real_cli_output(self):
        script = SCRIPTS / 'beyin_v3_bridge.py'
        cases = [
            ([], 2),
            (['--harness', 'codex', '--unknown-option'], 2),
            (['--harness', 'invalid-client'], 2),
            (['--harness', 'codex', '--context-chars', 'not-an-int'], 2),
            (['--harness', 'codex', '--event', 'invalid-event'], 2),
            (['--harness', 'codex'], 2),  # --vault required inside runtime try
            (['--harness', 'codex', '--vault', str(self.vault), '--install'], 2),
            (['--harness', 'codex', '--print-config', '--install'], 2),
            (['--harness', 'codex', '--install', '--uninstall'], 2),
            (['--help'], 0),
        ]
        before = snapshot(self.root)
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                process = subprocess.run([sys.executable, str(script), *arguments], env=self.env,
                                         capture_output=True, text=True, encoding='utf-8', timeout=HANG_GUARD)
                self.assertEqual(process.returncode, expected, process.stderr)
                self.assertEqual(snapshot(self.root), before)
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, 'argv', [str(script)]), patch.object(sys, 'stdin', io.StringIO()), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                        patch.object(bridge, 'install_bridge') as install_mock, \
                        patch.object(bridge, 'uninstall_bridge') as uninstall_mock, patch.object(hook, 'main') as hook_mock:
                    result = bridge.main(arguments)
                self.assertEqual(result, expected)
                self.assertEqual(out.getvalue(), process.stdout)
                self.assertEqual(err.getvalue(), process.stderr)
                install_mock.assert_not_called()
                uninstall_mock.assert_not_called()
                hook_mock.assert_not_called()
                self.assertEqual(snapshot(self.root), before)
                if expected == 2:
                    self.assertIn('usage:', err.getvalue())
                    self.assertEqual(out.getvalue(), '')
                else:
                    self.assertIn('usage:', out.getvalue())
                    self.assertEqual(err.getvalue(), '')

    def test_parser_only_calls_leave_host_stdin_untouched(self):
        cases = [(['--help'], 0), (['--harness', 'invalid-client'], 2),
                 (['--harness', 'codex'], 2),
                 (['--harness', 'codex', '--vault', str(self.vault), '--install'], 2),
                 (['--harness', 'codex', '--install', '--uninstall'], 2)]
        for already_read in (False, True):
            for arguments, expected in cases:
                with self.subTest(already_read=already_read, arguments=arguments):
                    with io.TextIOWrapper(io.BytesIO(b'host input\n'), encoding='ascii') as stream:
                        if already_read:
                            self.assertEqual(stream.read(1), 'h')
                        position = stream.tell()
                        with patch.object(sys, 'stdin', stream), \
                                contextlib.redirect_stdout(io.StringIO()), \
                                contextlib.redirect_stderr(io.StringIO()):
                            self.assertEqual(bridge.main(arguments), expected)
                        self.assertEqual(stream.encoding, 'ascii')
                        self.assertEqual(stream.tell(), position)
                        self.assertEqual(stream.read(), 'ost input\n' if already_read else 'host input\n')

    def test_default_argv_help_returns_without_exiting_host(self):
        with patch.object(sys, 'argv', ['beyin_v3_bridge.py', '--help']), \
                patch.object(sys, 'stdin', io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bridge.main(), 0)

    def test_runtime_system_exit_is_not_swallowed_by_parser_boundary(self):
        with patch.object(sys, 'stdin', io.StringIO()), \
                patch.object(bridge, 'uninstall_bridge', side_effect=SystemExit(19)):
            with self.assertRaises(SystemExit) as caught:
                bridge.main(['--state', str(self.state), '--harness', 'codex', '--uninstall'])
        self.assertEqual(caught.exception.code, 19)

    def test_runtime_exception_keeps_existing_management_error_contract(self):
        err = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO()), contextlib.redirect_stderr(err), \
                patch.object(bridge, 'uninstall_bridge', side_effect=ValueError('synthetic failure')):
            self.assertEqual(bridge.main(['--state', str(self.state), '--harness', 'codex', '--uninstall']), 1)
        self.assertIn('Bridge error: synthetic failure', err.getvalue())

    def test_external_boundary_context_and_project_metadata_for_both_clients(self):
        for harness in ('claude', 'codex'):
            result = self.invoke(harness=harness)
            text = result['hookSpecificOutput']['additionalContext']
            self.assertIn('receipt --harness ' + harness, text)
            self.assertIn('--event-id EVENT_ID --summary "Work result" --ref PATH', text)
            self.assertIn('note-create', text)
            self.assertIn('Beyin bridge active', text)
            self.assertNotIn('--project', text)
            self.assertIn('Generic technical questions need no lookup.', text)
            self.assertNotIn('Optional Beyin bridge', text)
            self.assertIn(str(self.vault / 'beyin.py'), text)
            self.assertLessEqual(len(text), 1500)
        events = self.queued()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(event['project'], self.project.name)
            self.assertEqual(len(event['project_id']), 24)
        self.assertNotIn(str(self.project), json.dumps(events))
        self.assertNotIn('TRANSCRIPT_CANARY', json.dumps(events))

    def test_utf8_bom_stdin_payload_handled_cleanly(self):
        bom_input = b'\xef\xbb\xbf' + json.dumps(self.payload).encode('utf-8')
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'),
                   '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                   '--project-root', str(self.root / 'Projects')]
        result = subprocess.run(command, input=bom_input, capture_output=True, env=self.env,
                                cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertIn('hookSpecificOutput', data)

    def test_receipt_gate_off_preserves_bridge_without_product_handoff(self):
        (self.vault / '.beyin-parts.json').write_text('{"parts":{"jobs/receipt-gate":"off"}}')
        text = self.invoke(harness='claude')['hookSpecificOutput']['additionalContext']
        self.assertIn('Beyin bridge active', text)
        self.assertNotIn('receipt --harness', text)
        self.create_cli_knowledge()
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.cli')))
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})

    def test_stop_forwards_receipt_reminder_when_session_was_edited(self):
        # 1. Startup instructions contain note-create instruction
        start_res = self.invoke(harness='claude')
        self.assertIn('note-create', start_res['hookSpecificOutput']['additionalContext'])
        # A real CLI write records the same project namespace as the bridge.
        self.create_cli_knowledge()
        # 3. Invoke Stop via bridge: must forward block decision with reminder
        stop_payload = dict(self.payload, hook_event_name='Stop')
        stop_res = self.invoke(stop_payload, harness='claude')
        self.assertEqual(stop_res.get('decision'), 'block')
        reason = stop_res['reason']
        self.assertIn('files were edited in this external project session but no receipt was written',
                      reason)
        self.assertIn('--event-id EVENT_ID --summary "Work result" --ref PATH --json', reason)
        self.assertIn('"metadata": {"project"', reason)
        self.assertIn('separate line in the receipt summary', reason)
        self.assertIn('Öğrenilen:', reason)
        self.assertIn('Learned:', reason)
        self.assertIn('Öğrenilen: yok (<reason>)', reason)

    def test_context_mode_defers_bridge_receipt_reminder_to_the_next_prompt(self):
        # #1581: the global bridge no longer forces a blocking Stop turn in context mode.
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.invoke(harness='claude')
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit', prompt='Next task')
        self.assertEqual(self.invoke(prompt, harness='claude'), {})
        self.create_cli_knowledge()
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})
        result = self.invoke(dict(prompt, prompt='Another task'), harness='claude')
        self.assertNotIn('decision', result)
        context = result['hookSpecificOutput']['additionalContext']
        self.assertIn('Reminder from the previous turn', context)
        self.assertIn('no receipt was written', context)
        self.assertNotIn('Reminder from the previous turn',
                         json.dumps(self.invoke(dict(prompt, prompt='Third task'), harness='claude')))

    def test_context_mode_without_a_prompt_hook_keeps_the_blocking_bridge_stop(self):
        # An install made before #1581 never sends UserPromptSubmit: deferring would lose the reminder.
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude')['decision'], 'block')

    def test_a_deferred_reminder_stays_with_its_own_open_session(self):
        # Two sessions of one project are open: the other one must not take the first one's reminder.
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.invoke(harness='claude')
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit', prompt='Next task')
        self.assertEqual(self.invoke(prompt, harness='claude'), {})
        self.create_cli_knowledge()
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})
        other = dict(prompt, session_id='another-open-session', prompt='Other work')
        self.assertEqual(self.invoke(other, harness='claude'), {})
        context = self.invoke(dict(prompt, prompt='Back again'), harness='claude')['hookSpecificOutput']['additionalContext']
        self.assertIn('no receipt was written', context)

    def test_prompt_hook_is_installed_only_when_asked_for(self):
        optional = [*bridge.EVENTS, 'UserPromptSubmit']
        self.assertEqual(bridge.selected_events('claude', ['UserPromptSubmit']), optional)
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertNotIn('UserPromptSubmit', self.installed_handlers('claude'))
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], optional, home=self.home)
        handlers = self.installed_handlers('claude')
        self.assertEqual(set(handlers), {*optional, 'PostToolUse'})
        for groups in handlers.values():  # a bridge from before the option still parses this command line
            self.assertNotIn('UserPromptSubmit', groups[0]['hooks'][0]['command'])
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertNotIn('UserPromptSubmit', self.installed_handlers('claude'))
        for harness, events in (('codex', ['UserPromptSubmit']), ('claude', ['SessionStart', 'UserPromptSubmit'])):
            with self.subTest(harness=harness), self.assertRaises(ValueError):
                bridge.selected_events(harness, events)

    def test_an_installed_prompt_hook_defers_without_a_second_switch(self):
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit', prompt='Next task')
        self.assertEqual(self.invoke(prompt, harness='claude'), {})
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})
        self.assertIn('no receipt was written', json.dumps(self.invoke(dict(prompt, prompt='More'), harness='claude')))

    def test_context_mode_defers_bridge_context_fill_reminder_to_the_next_prompt(self):
        from beyin_v3_context_fill import save_config
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        usage = {'input_tokens': 160000, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}
        stop = dict(self.payload, hook_event_name='Stop', transcript=[{'role': 'assistant', 'usage': usage}])
        self.assertEqual(self.invoke(stop, harness='claude')['decision'], 'block')  # default mode blocks
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        self.payload = dict(self.payload, session_id='deferred-fill-session')
        stop['session_id'] = 'deferred-fill-session'
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit', prompt='Next task')
        self.assertEqual(self.invoke(prompt, harness='claude'), {})
        self.assertEqual(self.invoke(stop, harness='claude'), {})
        context = self.invoke(dict(prompt, prompt='Another task'), harness='claude')['hookSpecificOutput']['additionalContext']
        self.assertIn('Reminder from the previous turn', context)
        self.assertIn('160', context.replace('.', '').replace(',', ''))
        self.assertEqual(self.invoke(dict(prompt, prompt='Third task'), harness='claude'), {})
        # A compacted conversation is no longer at that count: the waiting reminder goes with it.
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        for session in ({'hook_event_name': 'PreCompact', 'trigger': 'manual'}, {'hook_event_name': 'SessionStart', 'source': 'compact'}):
            name = 'compacted-' + session['hook_event_name']
            with self.subTest(name):
                own = dict(prompt, session_id=name)
                self.assertEqual(self.invoke(own, harness='claude'), {})
                self.assertEqual(self.invoke(dict(stop, session_id=name), harness='claude'), {})
                self.invoke(dict(self.payload, session_id=name, **session), harness='claude')
                self.assertEqual(self.invoke(dict(own, prompt='After compaction'), harness='claude'), {})

    def test_a_held_reminder_marker_never_delays_a_short_hook(self):
        import beyin_v3_files as files
        (self.state / 'context-fill').mkdir(parents=True, exist_ok=True)
        patiently = files._patiently

        def watched(operation, *paths, waits=files.WAITS, recheck=None):
            if str(paths[-1]).endswith('.pending-context-fill'):
                seen.append(tuple(waits))
            return patiently(operation, *paths, waits=waits, recheck=recheck)
        for event in ('UserPromptSubmit', 'SessionEnd'):
            seen = []
            payload = dict(self.payload, hook_event_name=event, prompt='Next task')
            marker = self.state / 'one.pending-context-fill'
            marker.write_text('reminder', encoding='utf-8')
            with self.subTest(event), patch.dict(os.environ, self.env, BEYIN_V3_RECEIPT_REMINDER='context'), \
                    patch.object(files, '_patiently', watched), \
                    patch.object(bridge, '_prompt_marker', lambda state, payload, suffix: self.state / ('one' + suffix)), \
                    patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    contextlib.redirect_stdout(io.StringIO()):
                bridge.main(['--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                             '--project-root', str(self.root / 'Projects')])
                self.assertEqual(seen, [()])

    def create_cli_knowledge(self):
        env = dict(self.env, CLAUDE_CODE_SESSION_ID='one-session')
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
                                 '--vault', str(self.vault), '--state', str(self.state),
                                 'note-create', '--file', '-'],
                                input=json.dumps({'source': 'knowledge/concepts/finding.md',
                                                  'text': '# Durable finding\n'}),
                                text=True, capture_output=True, env=env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_cli_write_does_not_mark_another_project(self):
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        other = self.root / 'Projects/other'
        other.mkdir()
        stop = dict(self.payload, hook_event_name='Stop', cwd=str(other))
        self.assertEqual(self.invoke(stop, harness='claude'), {})
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude')['decision'], 'block')

    def test_real_cli_knowledge_and_receipt_satisfy_stop(self):
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        session = hashlib.sha256(json.dumps([str(self.project), 'one-session']).encode()).hexdigest()[:24]
        SyncEngine(self.vault, self.state).receipt('finding', 'Learned: durable finding',
            ['knowledge/concepts/finding.md'], 'claude', session=session)
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})

    def test_long_vault_path_preserves_bootstrap(self):
        self.vault = self.root / ('Brain' + 'x' * 160)
        self.vault.mkdir()
        (self.vault / 'projects' / self.project.name).mkdir(parents=True)
        chat = self.project.parent / 'chat-0123'
        chat.mkdir()
        for directory in (self.project, chat):
            with self.subTest(directory=directory.name):
                payload = dict(self.payload, cwd=str(directory))
                text = self.invoke(payload, harness='claude')['hookSpecificOutput']['additionalContext']
                if directory == self.project:
                    self.assertIn(json.dumps(self.project.name), text)
                    self.assertIn('context "topic" --project PROJECT --json', text)
                    example, _ = json.JSONDecoder().raw_decode(text.split('note-create with stdin JSON ', 1)[1])
                    self.assertEqual(example.get('metadata'), {'project': self.project.name})
                else:
                    self.assertNotIn('--project', text)
                    self.assertNotIn(chat.name, text)
                    self.assertIn('note-create with stdin JSON {"source":"knowledge/concepts/NAME.md","text":"..."}', text)
                self.assertIn('Generic technical questions need no lookup.', text)
                self.assertIn(str(self.vault / 'beyin.py'), text)
                self.assertNotIn('metadata.project', text)
                self.assertIn('receipt --harness claude', text)
                self.assertLessEqual(len(text), 1500)

    def installed_handlers(self, harness):
        """Bridge handler groups per event as the client reads them from its global settings."""
        data = json.loads(bridge.global_hook_path(harness, home=self.home).read_text(encoding='utf-8'))
        return {event: [group for group in groups
                        if any('beyin_v3_bridge.py' in bridge._decoded_command(h.get('command'))
                               for h in group.get('hooks', []))]
                for event, groups in data['hooks'].items()}

    def run_installed(self, groups, payload):
        """Run one installed handler the way the client does: its own shell, the project as cwd."""
        command = groups[0]['hooks'][0]['command']
        result = subprocess.run(command, shell=True, input=json.dumps(payload), capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def cli(self, *args, request=None, session='issue-500'):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), *args],
                                input=json.dumps(request) if request is not None else None,
                                text=True, encoding='utf-8', capture_output=True, timeout=HANG_GUARD,
                                env=dict(self.env, CLAUDE_CODE_SESSION_ID=session), cwd=self.project)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_a_note_saved_as_the_opening_shows_is_found_in_its_project_search(self):
        (self.vault / 'projects' / self.project.name).mkdir(parents=True)
        text = self.invoke(harness='claude')['hookSpecificOutput']['additionalContext']
        note, _ = json.JSONDecoder().raw_decode(text.split('note-create with stdin JSON ', 1)[1])
        note.update(source='knowledge/concepts/transfer.md', text='Ofisi ara butonu numara gelene kadar pasif.')
        self.cli('note-create', '--file', '-', request=note)
        for project, found in ((self.project.name, [note['source']]), ('Diğer', [])):
            records = self.cli('context', 'butonu', '--harness', 'codex', '--project', project)['records']
            self.assertEqual([row['source'] for row in records], found, project)

    def test_issue_500_four_event_bridge_reminds_a_session_that_never_wrote_a_note(self):
        # #500 as reported: claude, the four lifecycle events, four project roots, an external
        # project session that edits files and never writes a note or a receipt.
        roots = [self.root / 'Projects'] + [self.root / name for name in ('Work', 'Lab', 'Client')]
        for root in roots[1:]:
            root.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', roots,
                              ['SessionStart', 'Stop', 'PreCompact', 'SessionEnd'], home=self.home)
        handlers = self.installed_handlers('claude')
        self.assertEqual(set(handlers), {'SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'})
        self.assertEqual(handlers['PostToolUse'][0]['matcher'], bridge.EDIT_MATCHER)
        for event, groups in handlers.items():
            # Older bridges parse this command line too; they answer {} to the edit observer.
            self.assertNotIn('PostToolUse', bridge._decoded_command(groups[0]['hooks'][0]['command']))
        base = dict(session_id='issue-500', cwd=str(self.project), transcript_path=str(self.root / 'none.jsonl'))
        start = self.run_installed(handlers['SessionStart'], dict(base, hook_event_name='SessionStart', source='startup'))
        text = start['hookSpecificOutput']['additionalContext']
        self.assertIn('note-create', text)
        self.assertLessEqual(len(text), 1500)
        session = text.split('Receipt session=')[1].split(';')[0]
        # A session that only reads is never stopped.
        self.assertEqual(self.run_installed(handlers['Stop'], dict(base, hook_event_name='Stop', stop_hook_active=False)), {})
        queued = len(self.queued())
        edit = dict(base, hook_event_name='PostToolUse', tool_name='Edit',
                    tool_input={'file_path': str(self.project / 'app.py'), 'old_string': 'a', 'new_string': 'b'})
        self.assertEqual(self.run_installed(handlers['PostToolUse'], edit), {})
        self.assertEqual(len(self.queued()), queued)  # the observer queues nothing and starts no sync
        stop = self.run_installed(handlers['Stop'], dict(base, hook_event_name='Stop', stop_hook_active=False))
        self.assertEqual(stop['decision'], 'block')
        reason = stop['reason']
        self.assertIn('note-create', reason)
        self.assertLess(reason.index('note-create'), reason.index('receipt --harness claude --session ' + session))
        self.assertIn(str(self.vault / 'beyin.py'), reason)
        self.assertLess(len(reason), 10000)
        self.assertNotIn('app.py', reason)
        self.assertEqual(self.run_installed(handlers['Stop'], dict(base, hook_event_name='Stop', stop_hook_active=True)), {})
        # The agent follows the reminder from the project folder: note first, then a receipt citing it.
        created = self.cli('note-create', '--file', '-',
                           request={'source': 'knowledge/concepts/issue-500.md', 'text': '# Kalıcı öğrenim\n'})
        self.assertEqual(created['source'], 'knowledge/concepts/issue-500.md')
        self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', 'issue-500-work',
                 '--summary', 'Ürün düzeltildi.\nLearned: köprü notu', '--ref', 'knowledge/concepts/issue-500.md')
        for _ in range(2):  # once per session: no knowledge or receipt block follows
            self.assertEqual(self.run_installed(handlers['Stop'], dict(base, hook_event_name='Stop', stop_hook_active=False)), {})

    def test_edit_window_belongs_to_one_project_and_session(self):
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='Write',
                    tool_input={'file_path': str(self.project / 'new.txt'), 'content': 'x'})
        self.assertEqual(self.invoke(edit, harness='claude'), {})
        other = self.root / 'Projects' / 'other'; other.mkdir()
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop', cwd=str(other)), harness='claude'), {})
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop', session_id='second'), harness='claude'), {})
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude')['decision'], 'block')
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})

    def test_codex_apply_patch_opens_the_window_with_its_own_harness(self):
        patch_text = '*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** End Patch\n'
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='apply_patch',
                    tool_input={'command': patch_text})
        self.assertEqual(self.invoke(edit), {})
        reason = self.invoke(dict(self.payload, hook_event_name='Stop'))['reason']
        self.assertIn('receipt --harness codex', reason)
        self.assertIn('note-create', reason)

    def test_edit_observer_respects_scope_opt_outs_and_selected_events(self):
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='Edit',
                    tool_input={'file_path': str(self.project / 'app.py')})
        markers = self.state / 'receipt-reminders'
        cases = [('no Stop selected', edit, ['--event', 'SessionStart']),
                 ('no memory', dict(edit, no_memory=True), []),
                 ('outside roots', dict(edit, cwd=str(self.root)), [])]
        for label, payload, extra in cases:
            with self.subTest(label):
                self.assertEqual(self.invoke(payload, extra=extra, harness='claude'), {})
                self.assertFalse(markers.exists() and any(markers.iterdir()))
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.assertEqual(self.invoke(edit, harness='claude'), {})
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})
        del self.env['BEYIN_V3_NO_RECEIPT_REMINDER']
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": false}')
        self.assertEqual(self.invoke(edit, harness='claude'), {})
        self.assertFalse(markers.exists() and any(markers.iterdir()))
        self.assertEqual([event['event'] for event in self.queued()], ['Stop'])  # never an edit event

    def test_reinstall_replaces_every_earlier_bridge_handler(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        custom = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'echo custom'}]}
        target.write_text(json.dumps({'hooks': {'PostToolUse': [custom]}}), encoding='utf-8')
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertEqual(set(self.installed_handlers('claude')),
                         {'SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'})
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], ['SessionStart'], home=self.home)
        hooks = json.loads(target.read_text(encoding='utf-8'))['hooks']
        self.assertEqual(set(hooks), {'PostToolUse', 'SessionStart'})
        self.assertEqual(hooks['PostToolUse'], [custom])
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'hooks': {'PostToolUse': [custom]}})

    def test_global_json_updates_preserve_symlink_and_custom_hooks(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        real = self.home / 'dotfiles' / 'settings.json'
        real.parent.mkdir()
        custom = {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'echo user'}]}
        original = {'hooks': {'PostToolUse': [custom]}}
        real.write_text(json.dumps(original), encoding='utf-8')
        try:
            target.symlink_to(os.path.relpath(real, target.parent))
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        link = os.readlink(target)
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertTrue(target.is_symlink())
        self.assertEqual(os.readlink(target), link)
        self.assertNotEqual(json.loads(real.read_text(encoding='utf-8')), original)
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertTrue(target.is_symlink())
        self.assertEqual(os.readlink(target), link)
        self.assertEqual(json.loads(real.read_text(encoding='utf-8')), original)

    def test_global_json_update_refuses_a_symlink_retargeted_after_read(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        original = self.home / 'original.json'
        other = self.home / 'other.json'
        original.write_bytes(b'{"original": true}')
        other.write_bytes(b'{"other": true}')
        try:
            target.symlink_to(original)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        read_settings = bridge._read_global_settings

        def read_then_retarget(path):
            data = read_settings(path)
            target.unlink()
            target.symlink_to(other)
            return data

        with patch.object(bridge, '_read_global_settings', side_effect=read_then_retarget):
            with self.assertRaisesRegex(OSError, 'Global settings changed before write'):
                bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertEqual(original.read_bytes(), b'{"original": true}')
        self.assertEqual(other.read_bytes(), b'{"other": true}')
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_global_json_updates_use_the_atomic_writer(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({'hooks': {}}), encoding='utf-8')
        with patch('beyin_v3_sync.atomic', wraps=__import__('beyin_v3_sync').atomic) as atomic:
            bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
            bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(atomic.call_count, 2)
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'hooks': {}})

    def test_uninstall_gives_the_users_own_bytes_back(self):
        mine = '{"type": "command", "command": "echo benim"}'
        texts = {
            'four spaces': '{\n    "z": 1,\n    "hooks": {"Stop": [{"hooks": [%s]}]},\n    "a": "\\u015fifre"\n}' % mine,
            'CRLF and BOM': '\ufeff{\r\n\t"n": 1e3,\r\n\t"hooks": {"Stop": []}\r\n}\r\n',
        }
        for harness in ('claude', 'codex', 'antigravity'):
            for label, text in texts.items():
                with self.subTest(harness=harness, text=label):
                    target = bridge.global_hook_path(harness, home=self.home)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(text.encode('utf-8'))
                    for _ in range(2):
                        bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
                    self.assertNotEqual(target.read_bytes(), text.encode('utf-8'))
                    bridge.uninstall_bridge(harness, home=self.home)
                    self.assertEqual(target.read_bytes(), text.encode('utf-8'))
                    # An edit made since wins over the backup.
                    bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
                    data = json.loads(target.read_text(encoding='utf-8-sig'))
                    data['n'] = True
                    target.write_text(json.dumps(data), encoding='utf-8')
                    bridge.uninstall_bridge(harness, home=self.home)
                    self.assertIs(json.loads(target.read_text(encoding='utf-8-sig'))['n'], True)
        for harness in ('claude', 'codex', 'antigravity'):
            with self.subTest(harness=harness, text='no file before'):
                target = bridge.global_hook_path(harness, home=self.home)
                for path in target.parent.iterdir():
                    if path.is_file():
                        path.unlink()
                bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
                bridge.uninstall_bridge(harness, home=self.home)
                self.assertFalse(target.exists())

    def test_uninstall_keeps_a_group_the_user_switched_off(self):
        target = bridge.global_hook_path('antigravity', home=self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({'hooks': {'Stop': [{'type': 'command', 'command': 'echo benim'}]}}), encoding='utf-8')
        bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        data = json.loads(target.read_text(encoding='utf-8'))
        data['hooks']['enabled'] = False
        target.write_text(json.dumps(data), encoding='utf-8')
        bridge.uninstall_bridge('antigravity', home=self.home)
        self.assertIs(json.loads(target.read_text(encoding='utf-8'))['hooks']['enabled'], False)

    def test_uninstall_skips_a_backup_it_cannot_read(self):
        target = bridge.global_hook_path('claude', home=self.home)
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        target.with_name('settings.json.zz.bak').write_text('[' * 200000, encoding='utf-8')
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertFalse(target.exists())

    @unittest.skipUnless(_supports_file_operation(lambda path: os.link(path, path.with_suffix('.link'))),
                         'hardlinks unavailable')
    def test_uninstall_empties_every_link_of_a_file_it_made(self):
        target = bridge.global_hook_path('claude', home=self.home)
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        alias = target.with_suffix('.link')
        os.link(target, alias)
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(json.loads(alias.read_text(encoding='utf-8')), {})

    def test_uninstall_gives_the_users_gemini_md_back(self):
        path = bridge.global_gemini_md_path(home=self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        original = '\r\n# Kurallarım\r\n\r\nTürkçe yaz.'.encode('utf-8')
        path.write_bytes(original)
        bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        self.assertNotEqual(path.read_bytes(), original)
        bridge.uninstall_bridge('antigravity', home=self.home)
        self.assertEqual(path.read_bytes(), original)

    @unittest.skipUnless(_supports_file_operation(lambda path: os.link(path, path.with_suffix('.link'))),
                         'hardlinks unavailable')
    def test_global_json_updates_preserve_hardlinks(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        alias = target.with_suffix('.link')
        original = {'keep': 'Şifre'}
        target.write_text(json.dumps(original), encoding='utf-8')
        os.link(target, alias)
        inode = target.stat().st_ino

        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(alias.stat().st_ino, inode)
        self.assertEqual(alias.read_bytes(), target.read_bytes())
        self.assertIn('SessionStart', json.loads(alias.read_text(encoding='utf-8'))['hooks'])

        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(alias.stat().st_ino, inode)
        self.assertEqual(alias.read_bytes(), target.read_bytes())
        self.assertEqual(json.loads(alias.read_text(encoding='utf-8')), original)

    def test_global_json_replacement_preserves_mode(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        target.write_text('{}', encoding='utf-8')
        target.chmod(0o640)
        mode = stat.S_IMODE(target.stat().st_mode)
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

    @unittest.skipUnless(_supports_file_operation(lambda path: os.chown(path, path.stat().st_uid, path.stat().st_gid)),
                         'chown unavailable')
    def test_global_json_replacement_attempts_to_preserve_owner_and_group(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        original = target.stat()
        with patch.object(os, 'chown', wraps=os.chown) as chown:
            bridge._write_global_json(target, {'updated': True})
        self.assertEqual(chown.call_count, 1)
        self.assertEqual(chown.call_args.args[1:], (original.st_uid, original.st_gid))
        self.assertNotEqual(Path(chown.call_args.args[0]), target)
        self.assertEqual((target.stat().st_uid, target.stat().st_gid), (original.st_uid, original.st_gid))

    def test_global_json_replacement_tolerates_unavailable_chown(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        for error in (AttributeError, PermissionError, OSError):
            with self.subTest(error=error), patch.object(os, 'chown', create=True, side_effect=error):
                bridge._write_global_json(target, {'updated': True})
                self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'updated': True})

    def test_failed_global_json_temp_write_preserves_original_and_cleans_up(self):
        target = self.home / 'settings.json'
        original = b'{"keep": true}\n'
        target.write_bytes(original)
        real_fdopen = os.fdopen

        @contextlib.contextmanager
        def failing_fdopen(*args, **kwargs):
            with real_fdopen(*args, **kwargs) as handle:
                write = handle.write

                def fail_after_partial_write(text):
                    write(text[:1])
                    raise OSError('injected temp write failure')

                with patch.object(handle, 'write', side_effect=fail_after_partial_write):
                    yield handle

        with patch('beyin_v3_sync.os.fdopen', side_effect=failing_fdopen):
            with self.assertRaisesRegex(OSError, 'injected temp write failure'):
                bridge._write_global_json(target, {'updated': True})
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(target.parent.iterdir()), [target])

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACL and xattr tools required')
    def test_global_json_replacement_preserves_acl_and_xattr(self):
        import pwd
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        user = pwd.getpwuid(os.getuid()).pw_name
        subprocess.run(['/bin/chmod', '+a', f'{user} allow read', str(target)], env=self.env, check=True)
        subprocess.run(['/usr/bin/xattr', '-w', 'user.beyin_probe', 'marker', str(target)],
                       env=self.env, check=True)

        bridge._write_global_json(target, {'updated': True})

        attr = subprocess.run(['/usr/bin/xattr', '-p', 'user.beyin_probe', str(target)],
                              env=self.env, capture_output=True, check=True)
        acl = subprocess.run(['/bin/ls', '-le', str(target)], env=self.env, capture_output=True, check=True)
        self.assertEqual(attr.stdout.strip(), b'marker')
        self.assertIn(b'allow read', acl.stdout)

    @unittest.skipUnless(_supports_file_operation(lambda path: os.setxattr(path, 'user.beyin_probe', b'marker')),
                         'extended attributes unavailable through os.setxattr')
    def test_global_json_replacement_preserves_posix_xattr(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        os.setxattr(target, 'user.beyin_probe', b'marker')
        bridge._write_global_json(target, {'updated': True})
        self.assertEqual(os.getxattr(target, 'user.beyin_probe'), b'marker')

    @unittest.skipUnless(_supports_file_operation(lambda path: os.link(path, path.with_suffix('.link'))),
                         'hardlinks unavailable')
    def test_global_json_replacement_refuses_a_link_added_while_staging(self):
        target = self.home / 'settings.json'
        target.write_bytes(b'{}')
        alias = target.with_suffix('.link')
        fsync = os.fsync

        def fsync_then_link(fd):
            fsync(fd)
            os.link(target, alias)

        with patch('beyin_v3_sync.os.fsync', side_effect=fsync_then_link):
            with self.assertRaisesRegex(OSError, 'Global settings changed before write'):
                bridge._write_global_json(target, {'updated': True})
        self.assertTrue(target.samefile(alias))
        self.assertEqual(target.read_bytes(), b'{}')
        self.assertEqual(set(target.parent.iterdir()), {target, alias})

    @unittest.skipUnless(_supports_file_operation(lambda path: os.link(path, path.with_suffix('.link'))),
                         'hardlinks unavailable')
    def test_failed_hardlinked_global_json_update_restores_original(self):
        target = self.home / 'settings.json'
        original = b'{"keep": true}\n'
        target.write_bytes(original)
        alias = target.with_suffix('.link')
        os.link(target, alias)
        fsync = os.fsync
        attempts = []

        def fail_once(fd):
            attempts.append(fd)
            if len(attempts) == 1:
                raise OSError('injected fsync failure')
            fsync(fd)

        with patch.object(os, 'fsync', side_effect=fail_once):
            with self.assertRaisesRegex(OSError, 'injected fsync failure'):
                bridge._write_global_json(target, {'updated': True})
        self.assertEqual(len(attempts), 2)
        self.assertTrue(target.samefile(alias))
        self.assertEqual(alias.read_bytes(), original)
        self.assertEqual(set(target.parent.iterdir()), {target, alias})

    @unittest.skipUnless(os.name == 'nt' and _supports_file_operation(
        lambda path: Path(str(path) + ':beyin_probe').write_bytes(b'marker')), 'NTFS streams unavailable')
    def test_global_json_replacement_refuses_windows_named_streams(self):
        target = self.home / 'settings.json'
        target.write_bytes(b'{}')
        stream = Path(str(target) + ':beyin_probe')
        stream.write_bytes(b'marker')
        with self.assertRaisesRegex(OSError, 'alternate data streams'):
            bridge._write_global_json(target, {'updated': True})
        self.assertEqual(target.read_bytes(), b'{}')
        self.assertEqual(stream.read_bytes(), b'marker')
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_multivault_bridge_ownership_and_replace(self):
        other_vault = self.root / 'OtherVault'
        other_state = self.root / 'other_state'
        other_vault.mkdir()
        other_state.mkdir()
        target = bridge.global_hook_path('claude', home=self.home)
        custom = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'echo custom'}]}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({'hooks': {'PostToolUse': [custom]}}), encoding='utf-8')

        # 1. Vault A installs bridge
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)

        # 2. Vault B tries to install without replace -> ValueError
        with self.assertRaises(ValueError) as ctx:
            bridge.install_bridge(other_vault, other_state, 'claude', [self.project], home=self.home)
        self.assertIn('already owned by another vault', str(ctx.exception))

        # 3. Vault B uninstalling without owning should remove 0 handlers and leave Vault A intact
        un = bridge.uninstall_bridge('claude', state=other_state, home=self.home)
        self.assertEqual(un['removed_count'], 0)
        owner_info = bridge.bridge_owner('claude', state=self.state, home=self.home)
        self.assertEqual(owner_info['state'], 'mine')

        # 4. Vault B installs with replace=True -> replaces Vault A's handlers and returns replaced_owner
        res = bridge.install_bridge(other_vault, other_state, 'claude', [self.project], replace=True, home=self.home)
        self.assertEqual(res['status'], 'installed')
        self.assertEqual(res.get('replaced_owner'), str(self.state.resolve()))
        owner_info_b = bridge.bridge_owner('claude', state=other_state, home=self.home)
        self.assertEqual(owner_info_b['state'], 'mine')
        owner_info_a = bridge.bridge_owner('claude', state=self.state, home=self.home)
        self.assertEqual(owner_info_a['state'], 'other')
        self.assertEqual(owner_info_a.get('owner_state'), str(other_state.resolve()))

        # 5. OpenCode multi-vault ownership
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        with self.assertRaises(ValueError):
            bridge.install_bridge(other_vault, other_state, 'opencode', [self.project], home=self.home)
        un_opencode = bridge.uninstall_bridge('opencode', state=other_state, home=self.home)
        self.assertEqual(un_opencode['removed_count'], 0)
        opencode_owner = bridge.bridge_owner('opencode', state=self.state, home=self.home)
        self.assertEqual(opencode_owner['state'], 'mine')
        res_opencode_replace = bridge.install_bridge(other_vault, other_state, 'opencode', [self.project], replace=True, home=self.home)
        self.assertEqual(res_opencode_replace.get('replaced_owner'), str(self.state.resolve()))

    def test_copied_vault_with_the_same_state_pin_needs_replace(self):
        # #765 for a copy: same state, but the bridge calls the original vault, which is still installed.
        self.state.mkdir()
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        copy = self.root / 'Brain Space copy'
        shutil.copytree(self.vault, copy)
        other_project = self.root / 'Projects' / 'Copy Space'; other_project.mkdir()

        def cli(script, *args):
            return subprocess.run([sys.executable, str(script), '--vault', str(copy), *args],
                                  capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=HANG_GUARD)

        engine = (ROOT / 'scripts/beyin_v3.py', '--state', str(self.state), 'bridge')
        for harness in ('claude', 'opencode'):
            with self.subTest(harness=harness):
                target = (bridge.global_opencode_settings_path(home=self.home) if harness == 'opencode'
                          else bridge.global_hook_path(harness, home=self.home))
                bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
                before = target.read_bytes()
                taken = cli(*engine, '--harness', harness, '--install', '--project-root', str(other_project))
                self.assertNotEqual(taken.returncode, 0, taken.stdout)
                self.assertIn('--replace', taken.stderr)
                for removal in (cli(*engine, '--harness', harness, '--uninstall'),
                                cli(SCRIPTS / 'beyin_v3_bridge.py', '--harness', harness, '--uninstall')):
                    self.assertEqual(removal.returncode, 0, removal.stderr)
                    self.assertEqual(json.loads(removal.stdout)['removed_count'], 0)
                self.assertEqual(target.read_bytes(), before)
                owner = bridge.bridge_owner(harness, self.state, home=self.home)
                self.assertEqual((owner['state'], owner['vault']), ('mine', str(self.vault)))
                replaced = cli(*engine, '--harness', harness, '--install', '--replace',
                               '--project-root', str(other_project))
                self.assertEqual(replaced.returncode, 0, replaced.stderr)
                self.assertEqual(bridge.bridge_owner(harness, self.state, home=self.home)['vault'], str(copy))
        # A moved vault (the old folder is no longer installed) keeps its own bridge without --replace.
        (copy / '.beyin-runtime.json').unlink()
        moved = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                '--state', str(self.state), 'bridge', '--harness', 'claude', '--install',
                                '--project-root', str(self.project)],
                               capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=HANG_GUARD)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertEqual(bridge.bridge_owner('claude', self.state, home=self.home)['vault'], str(self.vault))

    def test_print_config_without_explicit_state_reads_a_bom_runtime_pin(self):
        pin = self.vault / '.beyin-runtime.json'
        settings = json.dumps({'state': str(self.state)})
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                   '--harness', 'claude', '--project-root', str(self.project), '--print-config']
        outputs = []
        for encoding in ('utf-8', 'utf-8-sig'):
            pin.write_text(settings, encoding=encoding)
            result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                    env=self.env, cwd=self.project, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(json.loads(result.stdout))
        self.assertIn('hooks', outputs[0])
        self.assertEqual(outputs[0], outputs[1])

    def test_explicit_state_expands_tilde_for_print_config_and_uninstall(self):
        tilde_state = self.home / 'bridge-state'
        tilde_state.mkdir()
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                   '--state', '~/bridge-state', '--harness', 'claude', '--project-root', str(self.project),
                   '--print-config']
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                env=self.env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('hooks', json.loads(result.stdout))
        bridge.install_bridge(self.vault, tilde_state, 'claude', [self.project], home=self.home)
        self.assertEqual(bridge.bridge_owner('claude', tilde_state, home=self.home)['state'], 'mine')
        un = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                             '--state', '~/bridge-state', '--harness', 'claude', '--uninstall'],
                            capture_output=True, text=True, encoding='utf-8',
                            env=self.env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(un.returncode, 0, un.stderr)
        self.assertGreater(json.loads(un.stdout)['removed_count'], 0)
        self.assertEqual(bridge.bridge_owner('claude', tilde_state, home=self.home)['state'], 'absent')

    def test_uninstall_without_explicit_state_reads_a_bom_runtime_pin(self):
        self.state.mkdir()
        pin = self.vault / '.beyin-runtime.json'
        pin.write_text(json.dumps({'state': str(self.state)}), encoding='utf-8-sig')
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertEqual(bridge.bridge_owner('claude', self.state, home=self.home)['state'], 'mine')
        result = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                                 '--harness', 'claude', '--uninstall'],
                                capture_output=True, text=True, encoding='utf-8',
                                env=self.env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(json.loads(result.stdout)['removed_count'], 0)
        self.assertEqual(bridge.bridge_owner('claude', self.state, home=self.home)['state'], 'absent')

    def test_direct_bridge_uses_installed_cli_state_for_foreign_pins(self):
        runtime = install(self.vault, self.state, self.env)
        self.assertEqual(runtime.returncode, 0, runtime.stderr)
        pin = self.vault / '.beyin-runtime.json'
        settings = bridge.global_hook_path('claude', home=self.home)
        settings.parent.mkdir(parents=True, exist_ok=True)
        user_settings = {'env': {'USER_SETTING': 'keep'}}
        settings.write_text(json.dumps(user_settings), encoding='utf-8')
        direct = self.vault / '.claude/scripts/beyin_v3_bridge.py'
        common = ['--harness', 'claude']
        project = ['--project-root', str(self.project)]

        def run(script, *args):
            return subprocess.run([sys.executable, str(script), *args], capture_output=True,
                                  text=True, encoding='utf-8', env=self.env, cwd=self.project,
                                  timeout=HANG_GUARD)

        def bridge_mentions():
            text = settings.read_text(encoding='utf-8')  # on Windows the script name is inside -EncodedCommand
            payloads = re.findall(r'-EncodedCommand ([A-Za-z0-9+/=]+)', text)
            return sum(part.count('beyin_v3_bridge.py')
                       for part in (text, *(base64.b64decode(item).decode('utf-16le') for item in payloads)))

        foreign_pins = ['/home/foreign/.local/state/beyin-v3/0123456789abcdef']
        if os.name != 'nt':
            foreign_pins.append(r'E:\Beyin-State')
        for foreign in foreign_pins:
            pin.write_text(json.dumps({'state': foreign, 'schema': 1}), encoding='utf-8')
            installed = run(self.vault / 'beyin.py', 'bridge', *common, *project, '--install')
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertGreater(bridge_mentions(), 0)
            with self.subTest(pin=foreign, action='print-config'):
                printed = run(direct, '--vault', str(self.vault), *common, *project, '--print-config')
                self.assertEqual(printed.returncode, 0, printed.stderr)
                configured = json.loads(settings.read_text(encoding='utf-8'))
                self.assertEqual(json.loads(printed.stdout)['hooks'], configured['hooks'])
            with self.subTest(pin=foreign, action='uninstall'):
                removed = run(direct, '--vault', str(self.vault), *common, '--uninstall')
                self.assertEqual(removed.returncode, 0, removed.stderr)
                self.assertGreater(json.loads(removed.stdout)['removed_count'], 0,
                                   f'{removed.stdout}Bridge script mentions left: {bridge_mentions()}')
                self.assertEqual(bridge_mentions(), 0)
                self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), user_settings)

    def test_uninstall_with_a_home_relative_vault_removes_its_own_bridge(self):
        vault = self.home / 'Tilde Brain'; vault.mkdir()
        self.state.mkdir()
        (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        bridge.install_bridge(vault, self.state, 'claude', [self.project], home=self.home)
        removal = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', '~/Tilde Brain',
                                  '--harness', 'claude', '--uninstall'],
                                 capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.project,
                                 timeout=HANG_GUARD)
        self.assertEqual(removal.returncode, 0, removal.stderr)
        self.assertGreater(json.loads(removal.stdout)['removed_count'], 0)
        self.assertEqual(bridge.bridge_owner('claude', self.state, home=self.home)['state'], 'absent')

    def test_owner_and_mutation_use_the_same_global_settings_snapshot(self):
        for harness in ('claude', 'opencode'):
            for removing in (False, True):
                with self.subTest(harness=harness, removing=removing):
                    bridge.install_bridge(self.vault, self.state, harness, [self.project],
                                          home=self.home, replace=True)
                    target = (bridge.global_opencode_settings_path(home=self.home) if harness == 'opencode'
                              else bridge.global_hook_path(harness, home=self.home))
                    plugin = bridge.global_opencode_plugin_path(home=self.home)
                    previous_plugin = plugin.read_bytes() if plugin.is_file() else None
                    replacement = b'{"changed_externally":true}\n'
                    ownership = bridge._bridge_owner

                    def edit_after_snapshot(*args):
                        result = ownership(*args)
                        target.write_bytes(replacement)
                        return result

                    with patch.object(bridge, '_bridge_owner', side_effect=edit_after_snapshot):
                        with self.assertRaisesRegex(OSError, 'changed before write'):
                            if removing:
                                bridge.uninstall_bridge(harness, self.home, state=self.state)
                            else:
                                bridge.install_bridge(self.vault, self.state, harness, [self.project],
                                                      ['SessionStart'], 1500, self.home)
                    self.assertEqual(target.read_bytes(), replacement)
                    if harness == 'opencode':
                        self.assertEqual(plugin.read_bytes(), previous_plugin)
                    if harness == 'opencode':
                        target.unlink()

    def test_preserves_managed_command_paired_with_custom_platform_command(self):
        target = bridge.global_hook_path('codex', home=self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        own = bridge.shell_command([sys.executable, str(bridge.__file__), '--vault', str(self.vault),
                                    '--state', str(self.state)])
        raw = json.dumps({'hooks': {'SessionStart': [{'hooks': [
            {'type': 'command', 'command': own, 'commandWindows': 'echo custom'},
        ]}]}}).encode()
        target.write_bytes(raw)
        self.assertEqual(bridge.bridge_owner('codex', state=self.state, home=self.home)['state'], 'unidentified')
        self.assertEqual(bridge.uninstall_bridge('codex', self.home, state=self.state)['removed_count'], 0)
        with self.assertRaisesRegex(ValueError, 'unidentified'):
            bridge.install_bridge(self.vault, self.state, 'codex', [self.project], home=self.home)
        self.assertEqual(target.read_bytes(), raw)

    def test_bound_bridge_preserves_mixed_and_unidentified_ownership(self):
        for identifiable in (True, False):
            with self.subTest(identifiable=identifiable):
                target = bridge.global_hook_path('codex', home=self.home)
                target.parent.mkdir(parents=True, exist_ok=True)
                script = str(bridge.__file__)
                own = bridge.shell_command([sys.executable, script, '--vault', str(self.vault),
                                            '--state', str(self.state)])
                foreign = [sys.executable, script]
                if identifiable:
                    foreign += ['--vault', str(self.root / 'peer'), '--state', str(self.root / 'peer-state')]
                data = {'hooks': {'SessionStart': [{'hooks': [
                    {'type': 'command', 'command': own, 'commandWindows': bridge.shell_command(foreign)},
                ]}]}}
                raw = json.dumps(data).encode('utf-8')
                target.write_bytes(raw)
                kind = 'mixed' if identifiable else 'unidentified'
                self.assertEqual(bridge.bridge_owner('codex', state=self.state, home=self.home)['state'], kind)
                with self.assertRaisesRegex(ValueError, kind):
                    bridge.install_bridge(self.vault, self.state, 'codex', [self.project],
                                          replace=True, home=self.home)
                self.assertEqual(bridge.uninstall_bridge('codex', state=self.state, home=self.home)['removed_count'], 0)
                self.assertEqual(target.read_bytes(), raw)

    def test_cli_print_config_keeps_the_selected_events(self):
        base = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
                'bridge', '--harness', 'claude', '--project-root', str(self.project), '--print-config']
        for extra, expected in (([], set(bridge.EVENTS) | {'PostToolUse'}),
                                (['--event', 'UserPromptSubmit'], set(bridge.EVENTS) | {'PostToolUse', 'UserPromptSubmit'}),
                                (['--event', 'SessionStart'], {'SessionStart'}),
                                (['--event', 'Stop'], {'Stop', 'PostToolUse'})):
            with self.subTest(extra=extra):
                result = subprocess.run(base + extra, capture_output=True, text=True, encoding='utf-8',
                                        env=self.env, cwd=self.project, timeout=HANG_GUARD)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(set(json.loads(result.stdout)['hooks']), expected)

    def test_bridge_reminders_name_the_cli_and_stay_bounded(self):
        self.state.mkdir()
        # In process, a reminder flag in the shell would turn the Stop reminder into None (#887).
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        for cli in ('python3 /v/beyin.py', 'x' * 20000):
            with self.subTest(length=len(cli)):
                payload = {'session_id': json.dumps([str(self.project), str(len(cli))]), 'cwd': str(self.project),
                           'hook_event_name': 'PostToolUse', 'tool_input': {'file_path': str(self.project / 'a.py')}}
                hook.receipt_reminder(payload, self.state, 'claude', 'PostToolUse', vault=self.vault, bridge_cli=cli)
                reason = hook.receipt_reminder(dict(payload, hook_event_name='Stop'), self.state, 'claude', 'Stop',
                                               vault=self.vault, bridge_cli=cli)['reason']
                self.assertLess(len(reason), 3000)
                self.assertEqual(reason.count(cli), 1 if len(cli) < 1000 else 0)

    def test_bridge_knowledge_reminder_points_at_note_create(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/result.md').write_text('# Result\n', encoding='utf-8')
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='Edit',
                    tool_input={'file_path': str(self.project / 'app.py')})
        self.invoke(edit, harness='claude')
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude')['decision'], 'block')
        session = hashlib.sha256(json.dumps([str(self.project), 'one-session']).encode()).hexdigest()[:24]
        SyncEngine(self.vault, self.state).receipt('result', 'Done.\nLearned: köprü dersi', ['notes/result.md'],
                                                   'claude', session=session)
        reason = self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude')['reason']
        self.assertIn('knowledge/concepts/', reason)
        self.assertIn(str(self.vault / 'beyin.py'), reason)
        self.assertIn('note-create', reason)
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), harness='claude'), {})

    def test_sensitive_folder_task_cannot_enter_external_project_context(self):
        secret = self.vault / '🔐 Kasa/task.md'
        secret.parent.mkdir()
        secret.write_text('Task details from a private folder', encoding='utf-8')
        safe = self.vault / 'notes/task.md'
        safe.parent.mkdir()
        safe.write_text('Ordinary task', encoding='utf-8')
        record = {'source': secret.relative_to(self.vault).as_posix(),
                  'source_sha256': hashlib.sha256(secret.read_bytes()).hexdigest()}
        self.assertFalse(bridge._fresh(self.vault, record))
        record = {'source': safe.relative_to(self.vault).as_posix(),
                  'source_sha256': hashlib.sha256(safe.read_bytes()).hexdigest()}
        self.assertTrue(bridge._fresh(self.vault, record))

    def test_vault_subdirectory_and_other_installed_vault_skip_duplicates(self):
        for cwd in (self.vault, self.vault / 'nested', self.project):
            cwd.mkdir(exist_ok=True)
            if cwd == self.project: (cwd / '.beyin-runtime.json').write_text('{}')
            self.assertEqual(self.invoke(dict(self.payload, cwd=str(cwd)),
                                        extra=['--project-root', str(self.root)]), {})
        self.assertEqual(self.queued(), [])

    def test_allowlist_sibling_prefix_and_symlink_escape_are_not_authorized(self):
        sibling = self.root / 'Projects-elsewhere'; sibling.mkdir()
        self.assertEqual(self.invoke(dict(self.payload, cwd=str(sibling))), {})
        link = self.project / 'outside'
        try: link.symlink_to(sibling, target_is_directory=True)
        except OSError: pass  # Native Windows without symlink permission still tests prefix boundary.
        else: self.assertEqual(self.invoke(dict(self.payload, cwd=str(link))), {})
        self.assertEqual(self.queued(), [])

    def test_unsupported_events_no_memory_internal_and_manual_are_inert(self):
        for event in ('UserPromptSubmit', 'PostToolUse', 'Unexpected'):
            self.assertEqual(self.invoke(dict(self.payload, hook_event_name=event)), {})
        self.assertEqual(self.invoke(dict(self.payload, no_memory=True)), {})
        self.env['BEYIN_V3_INTERNAL'] = '1'
        self.assertEqual(self.invoke(), {})
        del self.env['BEYIN_V3_INTERNAL']
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": false}')
        self.assertEqual(self.invoke(), {})
        self.assertEqual(self.queued(), [])

    def test_public_skip_guard_is_inert(self):
        self.env['BEYIN_V3_SKIP'] = '1'
        self.assertEqual(self.invoke(), {})
        self.assertEqual(self.queued(), [])

    def test_public_skip_guard_honours_only_exact_one(self):
        for count, value in enumerate(('0', 'false', ''), start=1):
            with self.subTest(value=value):
                self.env['BEYIN_V3_SKIP'] = value
                result = self.invoke(dict(self.payload, event_id='start-%d' % count))
                self.assertIn('receipt --harness codex', result['hookSpecificOutput']['additionalContext'])
                self.assertEqual(len(self.queued()), count)

    def test_independent_budget_events_and_local_context_off(self):
        for budget in ('0', '20'):
            self.assertEqual(self.invoke(extra=['--context-chars', budget]), {})
        self.assertEqual(len(self.queued()), 1)
        self.assertEqual(self.invoke(extra=['--event', 'SessionEnd']), {})
        (self.vault / '.beyin-preferences.json').write_text('{"context_mode": "off"}')
        self.assertEqual(self.invoke(), {})

    def test_same_event_and_session_ids_in_different_projects_do_not_collide(self):
        self.invoke(); self.invoke()
        other = self.root / 'Projects' / 'second' / self.project.name; other.mkdir(parents=True)
        self.invoke(dict(self.payload, cwd=str(other)))
        events = self.queued()
        self.assertEqual(len(events), 2)
        self.assertEqual(len({e['session'] for e in events}), 2)
        self.assertEqual(len({e['project_id'] for e in events}), 2)

    def test_global_start_never_injects_companion_or_receipts(self):
        self.state.mkdir()
        (self.state / 'jev.json').write_text('{"mode":"on","features":["auto_context"]}')
        (self.vault / 'receipts').mkdir()
        (self.vault / 'receipts/private.md').write_text('PRIVATE_VAULT_CANARY')
        result = self.invoke()
        self.assertNotIn('PRIVATE_VAULT_CANARY', json.dumps(result))
        self.assertFalse((self.state / 'jev-calls.jsonl').exists())

    def test_unknown_session_cannot_mix_unrelated_receipt_checkpoints(self):
        for session in ('', 'unknown', None, 1):
            self.assertEqual(self.invoke(dict(self.payload, session_id=session)), {})
        self.assertEqual(self.queued(), [])

    def test_origin_ignores_invalid_cwd(self):
        for cwd in (123, '', 'relative', str(self.project) + '\0bad', str(self.root / 'deleted')):
            with self.subTest(cwd=cwd):
                self.assertEqual(bridge.origin({'cwd': cwd}, 'codex', self.vault), {})

    def test_origin_ignores_deleted_process_directory(self):
        from unittest.mock import patch
        with patch.object(bridge.os, 'getcwd', side_effect=FileNotFoundError):
            self.assertEqual(bridge.origin({}, 'codex', self.vault), {})

    def test_origin_ignores_symlink_loop(self):
        left, right = self.root / 'loop-a', self.root / 'loop-b'
        try:
            left.symlink_to(right, target_is_directory=True)
            right.symlink_to(left, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(bridge.origin({'cwd': str(left)}, 'codex', self.vault), {})
        self.assertEqual(self.invoke(dict(self.payload, cwd=str(left))), {})

    def test_cwd_environment_and_process_fallback(self):
        payload = {k: v for k, v in self.payload.items() if k != 'cwd'}
        self.env['CLAUDE_PROJECT_DIR'] = str(self.project)
        self.assertIn('hookSpecificOutput', self.invoke(payload, harness='claude', cwd=self.home))
        self.assertIn('hookSpecificOutput', self.invoke(payload, harness='codex'))
        self.assertEqual(self.invoke(dict(self.payload, cwd=123)), {})

    def test_opencode_never_uses_the_process_directory(self):
        # The OpenCode service runs in its own directory for every session (home on 2.x); a
        # payload without the session folder must not be attributed to it, even inside a root.
        payload = {k: v for k, v in self.payload.items() if k != 'cwd'}
        self.assertEqual(self.invoke(payload, harness='opencode', cwd=self.project), {})
        self.assertEqual(self.invoke(dict(payload, cwd=None), harness='opencode', cwd=self.project), {})
        self.assertEqual(self.queued(), [])
        self.assertIn('hookSpecificOutput', self.invoke(dict(payload, cwd=str(self.project)), harness='opencode',
                                                        cwd=self.home))
        self.assertEqual([event['project'] for event in self.queued()], [self.project.name])

    def agy(self, native, workspaces, cwd=None, **fields):
        # Antigravity sends camelCase fields, no cwd, and runs the hook in the hooks.json folder.
        payload = dict(conversationId='agy-conversation', workspacePaths=[str(p) for p in workspaces], **fields)
        return self.invoke(payload, extra=['--native-event', native], harness='antigravity', cwd=cwd or self.home)

    def test_antigravity_first_workspace_is_the_project_and_only_boundaries_count(self):
        result = self.agy('PreInvocation', [self.project], invocationNum=0)
        text = result['injectSteps'][0]['ephemeralMessage']
        self.assertIn('receipt --harness antigravity', text)
        self.assertEqual(self.agy('PreInvocation', [self.project], invocationNum=1), {})
        self.assertEqual(self.agy('Stop', [self.project], fullyIdle=False), {'decision': 'stop'})
        self.assertEqual(self.agy('Stop', [self.project], fullyIdle=True), {'decision': 'stop'})
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), ['SessionStart', 'Stop'])
        self.assertEqual({e['harness'] for e in events}, {'antigravity'})
        self.assertEqual({e['project'] for e in events}, {self.project.name})
        # Same conversation id in another project is a different receipt session.
        other = self.root / 'Projects' / 'other'; other.mkdir()
        self.agy('PreInvocation', [other], invocationNum=0)
        self.assertEqual(len({e['session'] for e in self.queued()}), 2)

    def test_antigravity_needs_an_allowed_workspace_and_none_owned_by_a_vault(self):
        # The hook process runs in the hooks.json folder; it never stands in for the project.
        for workspaces in ([], [self.vault], [self.project, self.vault]):
            self.assertEqual(self.agy('PreInvocation', workspaces, cwd=self.project, invocationNum=0), {})
        self.assertEqual(self.invoke(dict(conversationId='agy-conversation', invocationNum=0),
                                     extra=['--native-event', 'PreInvocation'], harness='antigravity'), {})
        self.assertEqual(self.queued(), [])

    def test_antigravity_relative_workspace_is_never_resolved_against_the_hook_folder(self):
        # A relative entry would resolve against the hooks.json folder, so its vault check is meaningless.
        other = self.root / 'Projects' / 'other'; other.mkdir()
        for workspaces in (['Projects/other'], [str(self.project), 'Projects/other']):
            self.assertEqual(self.invoke(dict(conversationId='agy-relative', invocationNum=0, workspacePaths=workspaces),
                                         extra=['--native-event', 'PreInvocation'], harness='antigravity',
                                         cwd=self.root), {})
        self.assertEqual(self.queued(), [])

    def test_antigravity_config_is_a_named_hook_whose_command_runs(self):
        config = self.invoke(extra=['--print-config'], harness='antigravity')
        self.assertEqual(list(config), ['beyin-v3-bridge'])
        self.assertEqual(set(config['beyin-v3-bridge']), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
        command = config['beyin-v3-bridge']['PreInvocation'][0]['command']
        payload = dict(conversationId='agy-config', invocationNum=0, workspacePaths=[str(self.project)])
        result = subprocess.run(command, shell=True, input=json.dumps(payload), capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=self.home, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Receipt session=', json.loads(result.stdout)['injectSteps'][0]['ephemeralMessage'])
        narrowed = self.invoke(extra=['--print-config', '--event', 'SessionStart'], harness='antigravity')
        self.assertEqual(set(narrowed['beyin-v3-bridge']), {'SessionStart', 'PreInvocation'})
        with self.assertRaises(AssertionError):
            self.invoke(extra=['--print-config', '--event', 'SessionEnd'], harness='antigravity')

    def agy_config(self):
        return self.invoke(extra=['--print-config'], harness='antigravity')['beyin-v3-bridge']

    def agy_run(self, command, payload):
        result = subprocess.run(command, shell=True, input=json.dumps(payload), capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=self.home, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_antigravity_session_start_bootstraps_once_per_conversation(self):
        # Antigravity CLI 1.5.18: SessionStart runs once per conversation, PreInvocation's
        # invocationNum restarts at 0 on every user message (#903). The bootstrap is said once.
        config = self.agy_config()
        start_command = config['SessionStart'][0]['command']
        self.assertNotIn("--native-event", bridge._decoded_command(start_command))  # read from hookEventName
        base = dict(conversationId='agy-once', workspacePaths=[str(self.project)], lastUserInput='first')
        start = self.agy_run(start_command, dict(base, hookEventName='SessionStart'))
        self.assertIn('Receipt session=', start['injectSteps'][0]['ephemeralMessage'])
        turn = config['PreInvocation'][0]['command']
        for fields in ({'invocationNum': 0}, {'invocationNum': 1}, {'invocationNum': 0, 'lastUserInput': 'second'}):
            self.assertEqual(self.agy_run(turn, dict(base, hookEventName='PreInvocation', **fields)), {})
        self.assertEqual([e['event'] for e in self.queued()], ['SessionStart'])
        # A client without SessionStart still gets the bootstrap from the first PreInvocation, once.
        legacy = dict(base, conversationId='agy-legacy', hookEventName='PreInvocation', invocationNum=0)
        self.assertIn('injectSteps', self.agy_run(turn, legacy))
        self.assertEqual(self.agy_run(turn, dict(legacy, lastUserInput='second')), {})

    def test_antigravity_marker_only_for_a_conversation_the_bridge_serves(self):
        # The global hook sees every Antigravity conversation on the machine; one outside the allowed
        # project roots, or a skipped run, must not leave a marker behind.
        markers = self.state / 'antigravity-sessions'
        elsewhere = self.root / 'elsewhere'; elsewhere.mkdir()
        def run(native, workspace, **fields):
            payload = dict(conversationId='agy-scope', workspacePaths=[str(workspace)], lastUserInput='hi', **fields)
            if native == 'SessionStart':  # installed without --native-event: read from hookEventName
                return self.invoke(dict(payload, hookEventName='SessionStart'), harness='antigravity', cwd=self.home)
            return self.invoke(dict(payload, invocationNum=0), extra=['--native-event', native],
                               harness='antigravity', cwd=self.home)
        for native in ('SessionStart', 'PreInvocation'):
            with self.subTest(native=native):
                self.assertEqual(run(native, elsewhere), {})
                self.assertEqual(run(native, self.project, no_memory=True), {})
                self.env['BEYIN_V3_SKIP'] = '1'
                self.assertEqual(run(native, self.project), {})
                del self.env['BEYIN_V3_SKIP']
        self.assertFalse(markers.exists())
        self.assertEqual(self.queued(), [])
        self.assertIn('injectSteps', run('PreInvocation', self.project))
        self.assertEqual(len(list(markers.glob('*.json'))), 1)
        self.assertEqual(run('PreInvocation', self.project), {})  # once per conversation

    def test_antigravity_nested_agent_conversation_stays_silent_like_the_vault_adapter(self):
        # #885 parity: a nested agent's conversation starts without user input; the vault adapter
        # gives it no opening or checkpoint, and neither does the bridge.
        config = self.agy_config()
        transcript = (self.root / 'nested transcript.jsonl').resolve()
        transcript.write_text('{"step_index":0,"type":"PLANNER_RESPONSE"}\n', encoding='utf-8', newline='\n')
        base = dict(conversationId='agy-nested', workspacePaths=[str(self.project)], lastUserInput='',
                    transcriptPath=str(transcript))
        start = config['SessionStart'][0]['command']
        self.assertEqual(self.agy_run(start, dict(base, hookEventName='SessionStart')), {})
        turn = config['PreInvocation'][0]['command']
        self.assertEqual(self.agy_run(turn, dict(base, hookEventName='PreInvocation', invocationNum=0,
                                                 initialNumSteps=0)), {})
        self.assertEqual(self.agy_run(turn, dict(base, hookEventName='PreInvocation', invocationNum=0,
                                                 initialNumSteps=1)), {})
        stop = dict(base, hookEventName='Stop', fullyIdle=True, initialNumSteps=1, executionNum=0)
        self.assertEqual(self.agy_run(config['Stop'][0]['command'], stop), {'decision': 'stop'})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'antigravity-sessions').exists())
        # A human conversation is unaffected, and the filter opt-out restores the old behaviour.
        self.assertIn('injectSteps', self.agy_run(start, dict(base, conversationId='agy-human',
                                                              hookEventName='SessionStart', lastUserInput='hi')))
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.agy_run(start, dict(base, hookEventName='SessionStart')))

    def test_antigravity_bridge_large_transcript_filters_nonhuman_turn(self):
        config = self.agy_config()
        turn = config['PreInvocation'][0]['command']
        pad = 'x' * 8192
        def write_large(path, last_type):
            lines = [json.dumps({'step_index': 0, 'type': 'USER_INPUT'}) + '\n']
            size = len(lines[0].encode('utf-8'))
            step = 1
            while size < hook.ANTIGRAVITY_TRANSCRIPT_LIMIT + 256 * 1024:
                line = json.dumps({'step_index': step, 'type': 'TOOL_OUTPUT', 'detail': pad}) + '\n'
                lines.append(line)
                size += len(line.encode('utf-8'))
                step += 1
            lines.append(json.dumps({'step_index': step, 'type': last_type}) + '\n')
            path.write_text(''.join(lines), encoding='utf-8', newline='\n')
            return step + 1

        transcript = (self.root / 'bridge-large.jsonl').resolve()
        count = write_large(transcript, 'PLANNER_RESPONSE')
        base = dict(conversationId='agy-bridge-large', workspacePaths=[str(self.project)],
                    hookEventName='PreInvocation', invocationNum=0, lastUserInput='old prompt',
                    initialNumSteps=count, transcriptPath=str(transcript))
        self.assertEqual(self.agy_run(turn, base), {})
        self.assertEqual(self.queued(), [])

        count_human = write_large(transcript, 'USER_INPUT')
        self.assertIn('injectSteps', self.agy_run(turn, dict(base, conversationId='agy-bridge-large-human',
                                                             initialNumSteps=count_human, lastUserInput='new prompt')))

    def test_antigravity_bridge_fast_path_skips_hook_and_preferences_imports(self):
        probe = (
            'import contextlib, io, json, sys\n'
            'sys.path.insert(0, sys.argv[1])\n'
            'import beyin_v3_bridge\n'
            'raw_input = sys.stdin.read()\n'
            'sys.stdin = io.StringIO(raw_input)\n'
            'out = io.StringIO()\n'
            'with contextlib.redirect_stdout(out):\n'
            '    code = beyin_v3_bridge.main(sys.argv[2:])\n'
            'loaded = sorted(m for m in ("beyin_v3_hook", "beyin_v3", "beyin_v3_preferences") if m in sys.modules)\n'
            'print(json.dumps({"code": code, "output": out.getvalue().strip(), "loaded": loaded}))\n'
        )
        cases = [
            (['--native-event', 'PreInvocation'],
             {'hookEventName': 'PreInvocation', 'conversationId': 'fast-b1', 'invocationNum': 3,
              'workspacePaths': [str(self.project)]}, '{}'),
            (['--native-event', 'Stop'],
             {'hookEventName': 'Stop', 'conversationId': 'fast-b2', 'fullyIdle': False,
              'workspacePaths': [str(self.project)]}, '{"decision":"stop"}'),
        ]
        for extra, payload, expected in cases:
            with self.subTest(extra=extra):
                result = subprocess.run(
                    [sys.executable, '-c', probe, str(SCRIPTS),
                     '--vault', str(self.vault), '--state', str(self.state),
                     '--harness', 'antigravity', '--project-root', str(self.root / 'Projects'), *extra],
                    input=json.dumps(payload), text=True, encoding='utf-8', capture_output=True,
                    cwd=self.home, env=self.env, timeout=HANG_GUARD)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['code'], 0)
                self.assertEqual(report['output'], expected)
                self.assertEqual(report['loaded'], [])

    def test_antigravity_post_tool_use_opens_the_receipt_window_and_stop_continues_once(self):
        # #903 (OzzWizard): PostToolUse under a matcher group answers {}; Stop asks once with
        # decision "continue" and honours continuationActive.
        config = self.agy_config()
        group, = config['PostToolUse']
        self.assertEqual(group['matcher'], bridge.ANTIGRAVITY_EDIT_MATCHER)
        edit = group['hooks'][0]['command']
        self.assertNotIn("--native-event", bridge._decoded_command(edit))
        stop_command = config['Stop'][0]['command']
        base = dict(conversationId='agy-edit', workspacePaths=[str(self.project)], lastUserInput='edit it')
        target = str(self.project / 'app.py')
        tool = dict(base, hookEventName='PostToolUse', error='', toolCall={'name': 'read_file', 'args': {'Path': target}})
        stop = dict(base, hookEventName='Stop', fullyIdle=True, continuationActive=False)
        self.assertEqual(self.agy_run(edit, tool), {})
        self.assertEqual(self.agy_run(stop_command, stop), {'decision': 'stop'})
        self.assertEqual(self.agy_run(edit, dict(tool, toolCall={'name': 'write_file', 'args': {'Path': target}})), {})
        self.assertEqual(self.agy_run(stop_command, dict(stop, continuationActive=True)), {'decision': 'stop'})
        # Antigravity CLI 1.5.18 sent the continued Stop with continuationActive false, executionNum 1.
        self.assertEqual(self.agy_run(stop_command, dict(stop, executionNum=1)), {'decision': 'stop'})
        reminder = self.agy_run(stop_command, dict(stop, executionNum=0))
        self.assertEqual(reminder['decision'], 'continue')
        self.assertIn('note-create', reminder['reason'])
        self.assertIn('--harness antigravity', reminder['reason'])
        self.assertEqual(self.agy_run(stop_command, stop), {'decision': 'stop'})

    def test_antigravity_subagent_edit_is_asked_of_the_main_conversation(self):
        config = self.agy_config()
        base = dict(rootConversationId='agy-main', workspacePaths=[str(self.project)], lastUserInput='edit it')
        child = dict(base, conversationId='agy-child')
        start = config['SessionStart'][0]['command']
        self.assertEqual(self.agy_run(start, dict(child, hookEventName='SessionStart')), {})
        self.assertEqual(self.agy_run(config['PreInvocation'][0]['command'],
                                      dict(child, hookEventName='PreInvocation', invocationNum=0)), {})
        tool = {'name': 'write_file', 'args': {'Path': str(self.project / 'app.py')}}
        self.assertEqual(self.agy_run(config['PostToolUse'][0]['hooks'][0]['command'],
                                      dict(child, hookEventName='PostToolUse', error='', toolCall=tool)), {})
        stop = dict(hookEventName='Stop', fullyIdle=True, continuationActive=False)
        self.assertEqual(self.agy_run(config['Stop'][0]['command'], dict(child, **stop)), {'decision': 'stop'})
        self.assertEqual(self.queued(), [])
        asked = self.agy_run(config['Stop'][0]['command'], dict(base, conversationId='agy-main', **stop))
        self.assertEqual(asked['decision'], 'continue')

    def test_antigravity_kaydetme_closes_the_receipt_reminder(self):
        config = self.agy_config()
        run = {name: config[name][0]['command'] for name in ('SessionStart', 'PreInvocation', 'Stop')}
        edit = config['PostToolUse'][0]['hooks'][0]['command']
        tool = {'name': 'write_file', 'args': {'Path': str(self.project / 'app.py')}}
        for name, native, prompts, decision in (('open', False, ['[kaydetme] fix'], 'stop'),
                                                ('native', True, ['[kaydetme] fix'], 'stop'),
                                                ('later', True, ['fix', '[nosave] go on'], 'stop'),
                                                ('plain', True, ['fix', 'go on'], 'continue')):
            with self.subTest(name=name):
                base = dict(conversationId='agy-optout-' + name, workspacePaths=[str(self.project)])
                if native:
                    self.agy_run(run['SessionStart'], dict(base, hookEventName='SessionStart', lastUserInput=prompts[0]))
                for number, prompt in enumerate(prompts):
                    answer = self.agy_run(run['PreInvocation'], dict(base, hookEventName='PreInvocation', invocationNum=0,
                                                                     lastUserInput=prompt))
                    self.assertEqual('injectSteps' in answer, not native and number == 0)
                self.agy_run(edit, dict(base, hookEventName='PostToolUse', error='', toolCall=tool))
                stop = dict(base, hookEventName='Stop', fullyIdle=True, lastUserInput=prompts[-1])
                self.assertEqual(self.agy_run(run['Stop'], stop)['decision'], decision)

    def test_kaydetme_is_kept_while_auto_sync_is_off(self):
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": false}')
        folder = self.state / 'receipt-reminders'
        optional = ['--event', 'Stop', '--event', 'UserPromptSubmit']
        for number, text in enumerate(('fix it', '[kaydetme] fix it')):
            self.assertEqual(self.agy('PreInvocation', [self.project], invocationNum=0, lastUserInput=text), {})
            self.assertEqual(self.invoke(dict(self.payload, hook_event_name='UserPromptSubmit', prompt=text),
                                         harness='claude', extra=optional), {})
            self.assertEqual(len(list(folder.glob('*.optout'))), 2 * number)
        key = json.dumps([str(self.project.resolve()), self.payload['session_id']])
        self.assertTrue((folder / (hashlib.sha256(key.encode()).hexdigest() + '.optout')).is_file())
        self.assertEqual(self.queued(), [])
        # Nothing was opened meanwhile: with auto sync on again the conversation still gets its opening.
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": true}')
        self.assertIn('injectSteps', self.agy('PreInvocation', [self.project], invocationNum=0, lastUserInput='next'))

    def test_antigravity_abnormal_stop_respects_termination_reason_and_error(self):
        # Abnormal/terminal Stop reasons and non-empty errors must stop immediately without
        # queuing, spawning a worker, or clearing the external-project .edited marker.
        abnormal_reasons = (
            'USER_CANCELED',
            'ERROR',
            'MAX_INVOCATIONS',
            'MAX_FORCED_INVOCATIONS',
            'MAX_TOKEN_BUDGET_EXCEEDED',
            'TERMINAL_STEP_TYPE',
            'TERMINAL_CUSTOM_HOOK',
            'INJECTED_RESPONSE',
        )
        session = 'agy-bridge-abnormal'
        target = str(self.project / 'app.py')
        tool = dict(hookEventName='PostToolUse', conversationId=session, workspacePaths=[str(self.project)],
                    lastUserInput='edit it', error='', toolCall={'name': 'write_file', 'args': {'Path': target}})
        self.assertEqual(self.invoke(tool, harness='antigravity', cwd=self.home), {})
        namespaced = json.dumps([str(self.project.resolve()), session])
        digest = hashlib.sha256(namespaced.encode('utf-8')).hexdigest()
        edited = self.state / 'receipt-reminders' / (digest + '.edited')
        done = self.state / 'receipt-reminders' / (digest + '.done')
        self.assertTrue(edited.exists())
        self.assertEqual(self.queued(), [])

        base_stop = dict(hookEventName='Stop', conversationId=session, workspacePaths=[str(self.project)],
                         fullyIdle=True, continuationActive=False, executionNum=0, lastUserInput='edit it')

        def stop_run(**fields):
            return self.invoke(dict(base_stop, **fields), extra=['--native-event', 'Stop'],
                               harness='antigravity', cwd=self.home)

        for reason in abnormal_reasons:
            with self.subTest(terminationReason=reason):
                res = stop_run(terminationReason=reason, error='')
                self.assertEqual(res, {'decision': 'stop'})
                self.assertTrue(edited.exists())
                self.assertFalse(done.exists())
                self.assertEqual(self.queued(), [])

        for fields in ({'terminationReason': 'NO_TOOL_CALL', 'error': 'model failure'}, {'error': 'tool failure'}):
            with self.subTest(error_case=fields):
                res = stop_run(**fields)
                self.assertEqual(res, {'decision': 'stop'})
                self.assertTrue(edited.exists())
                self.assertFalse(done.exists())
                self.assertEqual(self.queued(), [])

        # In-process: an abnormal Stop is answered before the nested-agent check reads the transcript
        # (up to 2 MB + 64 KB) and spawns nothing. The control, a normal Stop in a workspace the
        # bridge skips, shows the probe is live: it does read the transcript before answering.
        argv = ['--vault', str(self.vault), '--state', str(self.state), '--harness', 'antigravity',
                '--project-root', str(self.root / 'Projects'), '--native-event', 'Stop']
        wakeup = dict(base_stop, lastUserInput='', initialNumSteps=2,
                      transcriptPath=str(self.root / 'agy-transcript.jsonl'))
        for fields, reads in (({'terminationReason': 'USER_CANCELED', 'error': ''}, 0),
                              ({'terminationReason': 'NO_TOOL_CALL', 'error': 'boom'}, 0),
                              ({'terminationReason': 'NO_TOOL_CALL', 'error': '',
                                'workspacePaths': ['relative/project']}, 1)):
            with self.subTest(inprocess=fields):
                out = io.StringIO()
                with patch.object(sys, 'stdin', io.StringIO(json.dumps(dict(wakeup, **fields)))), \
                        contextlib.redirect_stdout(out), \
                        patch.object(hook, '_antigravity_transcript_steps', return_value=None) as read_mock, \
                        patch.object(subprocess, 'Popen') as popen_mock:
                    code = bridge.main(argv)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out.getvalue()), {'decision': 'stop'})
                self.assertEqual(read_mock.call_count, reads)
                popen_mock.assert_not_called()
        self.assertTrue(edited.exists())
        self.assertFalse(done.exists())
        self.assertEqual(self.queued(), [])

        # Next normal NO_TOOL_CALL turn still sees preserved .edited and asks for a receipt.
        normal = stop_run(terminationReason='NO_TOOL_CALL', error='')
        self.assertEqual(normal.get('decision'), 'continue')
        self.assertIn('note-create', normal.get('reason', ''))
        self.assertIn('--harness antigravity', normal['reason'])

        # Legacy clients omitting terminationReason and error keep normal reminder behaviour.
        legacy_session = 'agy-bridge-legacy'
        self.assertEqual(self.invoke(dict(tool, conversationId=legacy_session),
                                     harness='antigravity', cwd=self.home), {})
        legacy_payload = dict(hookEventName='Stop', conversationId=legacy_session,
                              workspacePaths=[str(self.project)], fullyIdle=True,
                              continuationActive=False, lastUserInput='edit it')
        legacy_res = self.invoke(legacy_payload, extra=['--native-event', 'Stop'],
                                 harness='antigravity', cwd=self.home)
        self.assertEqual(legacy_res.get('decision'), 'continue')
        self.assertIn('note-create', legacy_res.get('reason', ''))

    def test_antigravity_bridge_stop_fires_context_fill_and_resets_after_checkpoint(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'context-fill.json').write_text(
            json.dumps({'enabled': True, 'first_threshold': 150000, 'repeat_threshold': 75000}),
            encoding='utf-8')
        config = self.agy_config()
        start_cmd = config['SessionStart'][0]['command']
        stop_cmd = config['Stop'][0]['command']
        transcript = (self.root / 'agy-bridge-fill.jsonl').resolve()
        rows = [
            {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': 'work'},
            {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
             'input_tokens': 10000, 'cache_read_tokens': 160000},
        ]
        def write_rows():
            transcript.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8', newline='\n')
        write_rows()

        base = dict(conversationId='agy-bridge-fill', workspacePaths=[str(self.project)],
                    lastUserInput='work', transcriptPath=str(transcript))
        self.assertIn('injectSteps', self.agy_run(start_cmd, dict(base, hookEventName='SessionStart')))
        stop = dict(base, hookEventName='Stop', fullyIdle=True, continuationActive=False, executionNum=0)

        # Non-idle and continued Stops stay quiet.
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, fullyIdle=False)), {'decision': 'stop'})
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, executionNum=1)), {'decision': 'stop'})

        # An abnormal end gets no context-fill reminder either (#937 with #943 in 3.19.0).
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, terminationReason='USER_CANCELED')), {'decision': 'stop'})
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, error='model failed')), {'decision': 'stop'})

        # First idle Stop above threshold returns decision "continue".
        first = self.agy_run(stop_cmd, stop)
        self.assertEqual(first['decision'], 'continue')
        self.assertIn('170.000', first['reason'])
        self.assertIn('150.000', first['reason'])

        # Immediate repeat stays quiet (below 170k + 75k).
        self.assertEqual(self.agy_run(stop_cmd, stop), {'decision': 'stop'})

        # Compaction CHECKPOINT followed by two turns resets reminders automatically in bridge!
        rows.extend([
            {'step_index': 40, 'source': 'SYSTEM', 'type': 'CHECKPOINT', 'status': 'DONE'},
            {'step_index': 41, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': 'after 1'},
            {'step_index': 42, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
             'input_tokens': 5000, 'cache_read_tokens': 20000},
        ])
        write_rows()
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, lastUserInput='after 1')), {'decision': 'stop'})

        rows.extend([
            {'step_index': 43, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': 'after 2'},
            {'step_index': 44, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
             'input_tokens': 10000, 'cache_read_tokens': 150000},
        ])
        write_rows()
        # [kaydetme] opt-out suppresses reminder.
        self.assertEqual(self.agy_run(stop_cmd, dict(stop, lastUserInput='[kaydetme] after 2')),
                         {'decision': 'stop'})
        # Without opt-out, reminds again at first_threshold (150k)!
        second = self.agy_run(stop_cmd, dict(stop, lastUserInput='after 2'))
        self.assertEqual(second['decision'], 'continue')
        self.assertIn('160.000', second['reason'])
        self.assertIn('150.000', second['reason'])

    def test_folder_below_another_installed_vault_is_skipped_for_every_client(self):
        # The owning vault is found by walking up, so a subfolder is as silent as the vault root.
        below = self.root / 'Projects' / 'second-vault' / 'notes' / 'deep'; below.mkdir(parents=True)
        (self.root / 'Projects' / 'second-vault' / '.beyin-runtime.json').write_text('{}')
        for harness in ('codex', 'claude'):
            self.assertEqual(self.invoke(dict(self.payload, cwd=str(below)), harness=harness), {})
        for workspaces in ([below], [self.project, below]):
            self.assertEqual(self.agy('PreInvocation', workspaces, invocationNum=0), {})
        self.assertEqual(self.queued(), [])

    def test_antigravity_vault_adapter_labels_the_first_workspace_never_the_hook_folder(self):
        # A real install: the vault's own .agents/hooks.json shares the bridge's project rule (origin()).
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        local = json.loads((self.vault / '.agents/hooks.json').read_text(encoding='utf-8'))['beyin-v3']
        config = self.invoke(extra=['--print-config'], harness='antigravity',
                             script=self.vault / '.claude/scripts/beyin_v3_bridge.py')['beyin-v3-bridge']
        # The global hook keeps the timeout the installer chose for the vault's Antigravity hooks.
        def timeouts(events):
            return {native: [handler['timeout'] for group in groups for handler in group.get('hooks', [group])]
                    for native, groups in events.items()}
        self.assertEqual(timeouts(config), timeouts(local))
        self.assertEqual(config['PostToolUse'][0]['matcher'], local['PostToolUse'][0]['matcher'])
        hook_folder = self.vault / '.agents'  # Antigravity runs a hook where its hooks.json lives.
        cases = {'agy-vault': (dict(workspacePaths=[str(self.vault)]), self.vault.name),
                 'agy-first-of-two': (dict(workspacePaths=[str(self.project), str(self.vault)]), self.project.name),
                 'agy-cwd-field': (dict(workspacePaths=[str(self.vault)], cwd=str(hook_folder)), self.vault.name),
                 'agy-no-workspaces': ({}, None),
                 'agy-null-workspace': (dict(workspacePaths=[None]), None),
                 'agy-relative-workspace': (dict(workspacePaths=['.']), None),
                 'agy-cwd-field-only': (dict(cwd=str(hook_folder)), None)}
        for conversation, (fields, _) in cases.items():
            result = subprocess.run(local['PreInvocation'][0]['command'], shell=True, capture_output=True, text=True,
                                    input=json.dumps(dict(fields, conversationId=conversation, invocationNum=0)),
                                    encoding='utf-8', env=self.env, cwd=hook_folder, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
        events = {event['session']: event for event in self.queued()}
        self.assertEqual(len(events), len(cases))
        for conversation, (_, label) in cases.items():
            with self.subTest(conversation=conversation):
                # The vault adapter keeps the plain conversation id as the session.
                event = events[hashlib.sha256(conversation.encode()).hexdigest()[:24]]
                self.assertEqual(event['harness'], 'antigravity')
                self.assertEqual(event.get('project'), label)
                self.assertEqual('project_id' in event, label is not None)
        # The global hook sees the same in-vault conversation and leaves it to the vault.
        self.assertEqual(self.agy('PreInvocation', [self.vault], invocationNum=0), {})
        self.assertEqual(len(self.queued()), len(cases))

    def test_gap_projection_preserves_project_and_receipt_clears_gap(self):
        self.invoke()
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='stop'))
        self.assertEqual(hook.drain_queue(self.vault, self.state)['processed'], 2)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]['project'], self.project.name)
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/result.md', 'Synthetic result.', {'id': 'result', 'project': 'demo'})
        engine.receipt('finished', 'Synthetic result.', ['notes/result.md'], 'codex', session=gaps[0]['session'])
        engine.sync()
        self.assertEqual(json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['potential_missing_receipts'], 0)

    def test_legacy_checkpoint_schema_migrates_without_losing_rows(self):
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT,session TEXT,at REAL,PRIMARY KEY(harness,session))')
            db.execute("INSERT INTO receipt_checkpoints VALUES ('codex','old',123)")
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        self.assertEqual(gaps, [], 'legacy rows without prompt evidence do not imply missing work')
        with engine.store._connect() as db:
            self.assertEqual(db.execute("SELECT harness,session,at FROM receipt_checkpoints WHERE session='old'").fetchone(),
                             ('codex', 'old', 123.0), 'migration preserves the source row')

    def test_installed_zip_config_executes_from_external_project_without_global_writes(self):
        package = self.root / 'candidate.zip'
        def run(*args):
            result = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True,
                                    encoding='utf-8', env=self.env, cwd=self.project, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result
        run(ROOT / 'scripts/build_v3_release.py', '--version', '3.1.1', '--output', package)
        with zipfile.ZipFile(package) as archive: archive.extractall(self.root / 'package')
        run(self.root / 'package/scripts/install_v3.py', '--vault', self.vault, '--state', self.state)
        installed = self.vault / '.claude/scripts/beyin_v3_bridge.py'
        self.assertTrue(installed.is_file())
        self.write_manual_context_task('INSTALLED_ACTIVE', status='Active')
        self.write_manual_context_task('INSTALLED_WAITING', status='waiting - tedarikci')
        self.write_manual_context_task('INSTALLED_BLOCKED', status='blocked')
        SyncEngine(self.vault, self.state).sync()
        bridge.save_project_context(self.state, True)
        for harness in ('codex', 'claude'):
            config = self.invoke(extra=['--print-config'], harness=harness, script=installed)
            self.assertEqual(set(config['hooks']), set(bridge.EVENTS) | {'PostToolUse'})
            self.assertEqual(config['hooks']['PostToolUse'][0]['matcher'], bridge.EDIT_MATCHER)
            command = config['hooks']['SessionStart'][0]['hooks'][0]['command']
            result = subprocess.run(command, shell=True, input=json.dumps(self.payload), capture_output=True,
                                    text=True, encoding='utf-8', env=self.env, cwd=self.project, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
            self.assertIn('Receipt session=', text)
            self.assertIn('- INSTALLED_ACTIVE', text)
            self.assertIn('- INSTALLED_WAITING', text)
            self.assertNotIn('INSTALLED_BLOCKED', text)
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertFalse((self.home / '.claude/settings.json').exists())

    def test_project_context_off_by_default_leaves_output_byte_for_byte_identical(self):
        engine = SyncEngine(self.vault, self.state)
        engine.task_create('tasks/test.md', 'Task', {'id': 'task-a', 'title': 'Task A', 'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'})
        engine.sync()
        result = self.invoke()
        text = result['hookSpecificOutput']['additionalContext']
        self.assertNotIn('Project context', text)
        self.assertNotIn('Task A', text)

    def test_project_context_on_injects_scoped_receipt_and_matching_due_tasks(self):
        bridge.save_project_context(self.state, True)
        self.invoke(dict(self.payload, event_id='init-start'))
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='init-stop'))
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        session = gaps[0]['session']
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/out.md', 'Outcome', {'id': 'out', 'project': self.project.name})
        engine.receipt('rec-1', 'Sprint 12 completed with zero bugs.', ['notes/out.md'], 'codex', session=session)
        engine.task_create('tasks/deploy.md', 'Deploy details', {'id': 'deploy', 'title': 'Deploy v2', 'next_action': 'Run ansible', 'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'})
        engine.sync()
        result = self.invoke(dict(self.payload, event_id='second-start'))
        text = result['hookSpecificOutput']['additionalContext']
        self.assertIn('Project context (' + self.project.name + '):', text)
        self.assertIn('Son kayit: Sprint 12 completed with zero bugs.', text)
        self.assertIn('Tarihi gelen gorevler:', text)
        self.assertIn('- Deploy v2: Run ansible', text)

    def test_explicit_task_project_id_never_falls_back_to_same_display_name(self):
        engine = SyncEngine(self.vault, self.state)
        for suffix, project_id in (('local', 'a' * 24), ('foreign', 'b' * 24)):
            engine.task_create('tasks/' + suffix + '.md', 'Task body', {
                'id': suffix, 'title': suffix + '-canary', 'next_action': suffix + '-next',
                'status': 'active', 'due_at': '2026-09-01', 'owner': 'user',
                'project': self.project.name, 'project_id': project_id})
        engine.sync()
        text = bridge.project_context(self.vault, self.state, 'a' * 24,
                                      self.project.name, today_iso='2026-09-02')
        self.assertIn('local-canary', text)
        self.assertNotIn('foreign-canary', text)
        self.assertNotIn('foreign-next', text)

    def test_project_context_includes_due_task_without_kind_under_tasks(self):
        self.write_manual_context_task('Legacy task', kind=None)
        note = self.write_manual_context_task('Ordinary note', kind=None)
        notes = self.vault / 'notes'
        notes.mkdir(exist_ok=True)
        note.rename(notes / note.name)
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        today = '2026-09-02'
        due = engine.store.due_tasks_context(project=self.project.name, today=today)
        self.assertEqual([r['title'] for r in due['records']], ['Legacy task'])
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name,
                                      today_iso=today)
        self.assertIn('Legacy task', text)
        self.assertNotIn('Ordinary note', text)

    def test_project_context_status_words_match_vault_due_tasks(self):
        from beyin_v3 import is_due_task
        cases = [('active', True), ('waiting', True), ('inbox', True),
                 ('Active', True), ('WAITING - tedarikci', True), ('  inbox  ', True),
                 ('INBOX', True), ('İnbox', True), ('I\u0307nbox', True),
                 ('aktif', True), ('Bekliyor', True), ('BEKLEMEDE - tedarikçi', True),
                 ('Açık', True), ('ac\u0327ık', True), ('engelli', False), ('pasif', False),
                 ('blocked', False), ('done', False), ('Done - shipped', False),
                 ('İptal', False), ('Tamamlandı', False), ('resolved', False),
                 ('archived', False), ('custom', False), ('inactive', False),
                 ('activeish', False), ('', False), (None, False)]
        for i, (status, _) in enumerate(cases):
            self.write_manual_context_task('STATUS_CANARY_%02d' % i, status=status)
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        with engine.store._connect() as db:
            records = {row['id']: row for (payload,) in db.execute('SELECT payload FROM records')
                       for row in [json.loads(payload)]}
        before = snapshot(self.root)
        mtimes = {p: p.stat().st_mtime_ns for p in self.root.rglob('*') if p.is_file()}
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name,
                                      today_iso='2026-09-02')
        for i, (status, expected) in enumerate(cases):
            name = 'STATUS_CANARY_%02d' % i
            with self.subTest(status=status):
                self.assertEqual(is_due_task(records[name], today='2026-09-02'), expected)
                self.assertEqual(name in text, expected)
        self.assertEqual(snapshot(self.root), before, 'project context remains read-only')
        self.assertEqual({p: p.stat().st_mtime_ns for p in mtimes}, mtimes)
        self.assertLessEqual(len(text), 1200)

    def test_normalized_due_status_preserves_project_and_source_gates(self):
        base = dict(status='Active', project_id='local-project')
        self.write_manual_context_task('VISIBLE_LOCAL', **base)
        for name, fields in (
                ('PRIVATE_CANARY', dict(visibility='private')),
                ('UNTRUSTED_CANARY', dict(trust='untrusted')),
                ('STALE_CANARY', {}), ('OLD_CANARY', {}),
                ('FUTURE_CANARY', dict(due_at='2099-09-01')),
                ('INVALID_DATE_CANARY', dict(due_at='not-a-date')),
                ('OTHER_CANARY', dict(project_id='other-project', next_action='OTHER_ACTION_CANARY')),
                ('INVALID_ID_CANARY', dict(project_id=7)),
                ('LEGACY_OTHER_CANARY', dict(project_id=None, project='Elsewhere'))):
            self.write_manual_context_task(name, **dict(base, **fields))
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/decision.md', 'Old task replaced',
                           {'id': 'decision', 'supersedes': ['OLD_CANARY']})
        engine.sync()
        stale = self.vault / 'tasks/STALE_CANARY.md'
        stale.write_text(stale.read_text(encoding='utf-8') + 'Changed after indexing\n', encoding='utf-8')
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name,
                                      today_iso='2026-09-02')
        self.assertIn('- VISIBLE_LOCAL', text)
        self.assertIn('(bu proje disinda 3 tarihi gelmis gorev)', text)
        self.assertNotIn('CANARY', text)

    def test_task_create_does_not_invent_canonical_identity_from_display_name(self):
        engine = SyncEngine(self.vault, self.state)
        record = engine.task_create('tasks/legacy.md', 'Task body', {
            'id': 'legacy', 'title': 'legacy-canary', 'status': 'active',
            'due_at': '2026-09-01', 'owner': 'user', 'project': self.project.name})
        self.assertNotIn('project_id', record)
        self.assertNotIn('project_id:', (self.vault / 'tasks/legacy.md').read_text())
        text = bridge.project_context(self.vault, self.state, 'a' * 24,
                                      self.project.name, today_iso='2026-09-02')
        self.assertIn('legacy-canary', text)

    def test_different_cwd_receipts_do_not_leak_across_projects(self):
        bridge.save_project_context(self.state, True)
        self.invoke(dict(self.payload, event_id='start-a'))
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='stop-a'))
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        session_a = gaps[0]['session']

        other = self.root / 'Projects' / 'Other Project'; other.mkdir()
        self.invoke(dict(self.payload, cwd=str(other), event_id='start-b'), cwd=other)
        self.invoke(dict(self.payload, cwd=str(other), hook_event_name='Stop', event_id='stop-b'), cwd=other)
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        session_b = [g['session'] for g in gaps if g['project'] == 'Other Project'][0]

        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/out_a.md', 'Outcome A', {'id': 'out_a', 'project': self.project.name})
        engine.note_create('notes/out_b.md', 'Outcome B', {'id': 'out_b', 'project': 'Other Project'})
        engine.receipt('rec-a', 'ALPHA_PROJECT_CANARY: Completed project A work.', ['notes/out_a.md'], 'codex', session=session_a)
        engine.receipt('rec-b', 'BETA_PROJECT_CANARY: Completed project B work.', ['notes/out_b.md'], 'codex', session=session_b)
        engine.sync()

        text_a = self.invoke(dict(self.payload, event_id='read-a'))['hookSpecificOutput']['additionalContext']
        self.assertIn('ALPHA_PROJECT_CANARY', text_a)
        self.assertNotIn('BETA_PROJECT_CANARY', text_a)

        text_b = self.invoke(dict(self.payload, cwd=str(other), event_id='read-b'), cwd=other)['hookSpecificOutput']['additionalContext']
        self.assertIn('BETA_PROJECT_CANARY', text_b)
        self.assertNotIn('ALPHA_PROJECT_CANARY', text_b)

    def test_other_projects_due_tasks_show_count_only_never_titles(self):
        bridge.save_project_context(self.state, True)
        engine = SyncEngine(self.vault, self.state)
        engine.task_create('tasks/my.md', 'My task', {'id': 'my-task', 'title': 'Visible Local Task', 'next_action': 'Fix it', 'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'})
        engine.task_create('tasks/other1.md', 'Other 1', {'id': 'other-1', 'title': 'SECRET_TITLE_ONE', 'next_action': 'Secret action 1', 'status': 'active', 'due_at': '2026-09-01', 'project': 'Unrelated Project', 'owner': 'user'})
        engine.task_create('tasks/other2.md', 'Other 2', {'id': 'other-2', 'title': 'SECRET_TITLE_TWO', 'next_action': 'Secret action 2', 'status': 'waiting', 'due_at': '2026-09-02', 'project': 'Different Project', 'owner': 'user'})
        engine.sync()
        text = self.invoke()['hookSpecificOutput']['additionalContext']
        self.assertIn('- Visible Local Task: Fix it', text)
        self.assertIn('(bu proje disinda 2 tarihi gelmis gorev)', text)
        self.assertNotIn('SECRET_TITLE_ONE', text)
        self.assertNotIn('SECRET_TITLE_TWO', text)
        self.assertNotIn('Secret action', text)

    def test_private_records_never_enter_project_context(self):
        bridge.save_project_context(self.state, True)
        self.invoke(dict(self.payload, event_id='start-priv'))
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='stop-priv'))
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        session = gaps[0]['session']
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/public.md', 'Outcome', {'id': 'public-out', 'project': self.project.name})
        engine.note_create('notes/secret.md', 'Private outcome', {'id': 'secret-out', 'project': self.project.name, 'visibility': 'private'})
        engine.receipt('rec-old', 'OLDER_PUBLIC_RECEIPT', ['notes/public.md'], 'codex', session=session)
        engine.receipt('rec-priv', 'PRIVATE_RECEIPT_CANARY', ['notes/secret.md'], 'codex', session=session)
        engine.task_create('tasks/priv_task.md', 'Private task', {'id': 'priv-task', 'title': 'PRIVATE_TASK_CANARY', 'next_action': 'Secret', 'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user', 'visibility': 'private'})
        engine.task_create('tasks/other_priv.md', 'Other private', {'id': 'other-priv', 'title': 'Other', 'status': 'active', 'due_at': '2026-09-01', 'project': 'Elsewhere', 'owner': 'user', 'visibility': 'private'})
        engine.sync()
        text = self.invoke(dict(self.payload, event_id='read-priv'))['hookSpecificOutput']['additionalContext']
        self.assertNotIn('PRIVATE_RECEIPT_CANARY', text)
        self.assertNotIn('PRIVATE_TASK_CANARY', text)
        self.assertNotIn('bu proje disinda', text)
        # A receipt that cites a private source is skipped, not the whole block.
        self.assertIn('Son kayit: OLDER_PUBLIC_RECEIPT', text)

    def test_stale_superseded_and_untrusted_tasks_stay_out(self):
        bridge.save_project_context(self.state, True)
        engine = SyncEngine(self.vault, self.state)
        base = {'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'}
        engine.task_create('tasks/stale.md', 'Body', dict(base, id='stale', title='STALE_TASK'))
        engine.task_create('tasks/old.md', 'Body', dict(base, id='old', title='OLD_TASK'))
        engine.task_create('tasks/new.md', 'Body', dict(base, id='new', title='NEW_TASK'))
        engine.note_create('notes/decision.md', 'Old task replaced', {'id': 'decision', 'project': self.project.name, 'supersedes': ['old']})
        engine.task_create('tasks/web.md', 'Body', dict(base, id='web', title='UNTRUSTED_TASK'))
        engine.sync()
        with engine.store._connect() as db:
            row = json.loads(db.execute("SELECT payload FROM records WHERE id='web'").fetchone()[0])
            db.execute("UPDATE records SET payload=? WHERE id='web'", (json.dumps(dict(row, trust='untrusted')),))
        with (self.vault / 'tasks/stale.md').open('a', encoding='utf-8') as handle:
            handle.write('edited after indexing\n')
        text = self.invoke()['hookSpecificOutput']['additionalContext']
        self.assertIn('- NEW_TASK', text)
        for canary in ('STALE_TASK', 'OLD_TASK', 'UNTRUSTED_TASK'):
            self.assertNotIn(canary, text)

    def test_project_context_failure_keeps_the_startup_instructions(self):
        bridge.save_project_context(self.state, True)
        baseline = self.invoke(dict(self.payload, event_id='before'))['hookSpecificOutput']['additionalContext']
        (self.state / 'memory.sqlite3').write_bytes(b'not a database')
        text = self.invoke(dict(self.payload, event_id='broken'))['hookSpecificOutput']['additionalContext']
        self.assertIn('receipt --harness codex', text)
        self.assertNotIn('Project context', text)
        self.assertEqual(without_hook_clock(text), without_hook_clock(baseline))
        (self.state / 'project-context.json').write_text('[true]', encoding='utf-8')
        self.assertFalse(bridge.read_project_context(self.state))

    def test_default_budget_keeps_due_tasks_next_to_a_long_receipt(self):
        bridge.save_project_context(self.state, True)
        self.invoke(dict(self.payload, event_id='start-long'))
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='stop-long'))
        hook.drain_queue(self.vault, self.state)
        session = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints'][0]['session']
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/long.md', 'Outcome', {'id': 'long-out', 'project': self.project.name})
        engine.receipt('rec-long', 'LONG_SUMMARY ' + 'word ' * 200, ['notes/long.md'], 'codex', session=session)
        engine.task_create('tasks/due.md', 'Body', {'id': 'due', 'title': 'DUE_NEXT_TO_LONG', 'status': 'active', 'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'})
        engine.sync()
        text = self.invoke(dict(self.payload, event_id='read-long'))['hookSpecificOutput']['additionalContext']
        self.assertLessEqual(len(text), 1500)
        self.assertIn('Son kayit: LONG_SUMMARY', text)
        self.assertIn('...', text)
        self.assertIn('- DUE_NEXT_TO_LONG', text)

    def test_budget_cap_drops_entries_cleanly_without_partial_cut(self):
        engine = SyncEngine(self.vault, self.state)
        for i in range(15):
            engine.task_create(f'tasks/t_{i:02d}.md', 'Body', {
                'id': f'task-{i:02d}',
                'title': f'TASK_{i:02d}_TITLE_' + ('x' * 40),
                'next_action': f'Action {i}',
                'status': 'active', 'due_at': '2026-09-01',
                'project': self.project.name, 'owner': 'user'
            })
        engine.sync()
        ctx = bridge.project_context(self.vault, self.state, 'test-id', self.project.name, budget=150)
        self.assertLessEqual(len(ctx), 150)
        lines = ctx.splitlines()
        for line in lines[2:]:
            self.assertTrue(line.startswith('- TASK_'))
            self.assertIn(': Action', line)

    def test_project_context_handles_legacy_schema_without_project_id_column(self):
        engine = SyncEngine(self.vault, self.state)
        engine.task_create('tasks/legacy_due.md', 'Body', {
            'id': 'legacy_due', 'title': 'LEGACY_DUE_TASK', 'status': 'active',
            'due_at': '2026-09-01', 'project': self.project.name, 'owner': 'user'
        })
        engine.sync()
        import sqlite3
        db = sqlite3.connect(self.state / 'memory.sqlite3')
        try:
            db.execute('DROP TABLE IF EXISTS receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, PRIMARY KEY(harness,session))')
        finally:
            db.close()
        ctx = bridge.project_context(self.vault, self.state, 'test-id', self.project.name, budget=1200)
        self.assertIn('Project context (' + self.project.name + '):', ctx)
        self.assertIn('- LEGACY_DUE_TASK', ctx)

    def raw(self, data):
        command = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault), '--state',
                   str(self.state), '--harness', 'claude', '--project-root', str(self.root / 'Projects')]
        result = subprocess.run(command, input=data, capture_output=True, env=self.env, cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_undecodable_prompt_byte_keeps_the_event_and_a_cut_payload_stays_inert(self):
        # A stray byte in the prompt no longer costs the whole event: it is read as U+FFFD.
        data = json.dumps(self.payload).encode('utf-8').replace(b'TRANSCRIPT_CANARY', b'TRANSCRIPT\xffCANARY')
        self.assertIn('receipt --harness claude', self.raw(data)['hookSpecificOutput']['additionalContext'])
        self.assertEqual(len(self.queued()), 1)
        # A payload cut at the 1 MB read is not JSON: no context, no event, exit 0.
        cut = json.dumps(dict(self.payload, event_id='cut', prompt='x' * 1_100_000)).encode('utf-8')
        self.assertEqual(self.raw(cut), {})
        self.assertEqual(len(self.queued()), 1)

    def test_bridge_install_and_uninstall_antigravity(self):
        gemini_dir = self.home / '.gemini/config'
        gemini_dir.mkdir(parents=True, exist_ok=True)
        hooks_json = gemini_dir / 'hooks.json'
        hooks_json.write_text(json.dumps({'custom-hook': {'PreInvocation': [{'type': 'command', 'command': 'echo custom'}]}}), encoding='utf-8')
        gemini_md = gemini_dir / 'GEMINI.md'
        gemini_md.write_text("# Existing Instructions\nKeep this rule safe.\n", encoding='utf-8')

        # Install bridge
        res = bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        self.assertEqual(res['status'], 'installed')
        self.assertEqual(res['harness'], 'antigravity')

        # Verify hooks.json has beyin-v3-bridge AND preserved custom-hook
        data = json.loads(hooks_json.read_text(encoding='utf-8'))
        self.assertIn('beyin-v3-bridge', data)
        self.assertIn('custom-hook', data)
        self.assertTrue((gemini_dir / 'hooks.json.bak').is_file())

        # Verify GEMINI.md has pointer and preserved custom rule
        md_text = gemini_md.read_text(encoding='utf-8')
        self.assertIn('<!-- beyin-v3-bridge:start -->', md_text)
        self.assertIn(bridge.gemini_md_content(), md_text)
        self.assertIn('Keep this rule safe.', md_text)
        self.assertTrue((gemini_dir / 'GEMINI.md.bak').is_file())

        # Idempotent install: run again, verify content is preserved and no extra backups
        res2 = bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        self.assertEqual(res2['status'], 'installed')
        self.assertFalse((gemini_dir / 'hooks.json.1.bak').exists())
        self.assertFalse((gemini_dir / 'GEMINI.md.1.bak').exists())
        self.assertEqual(gemini_md.read_text(encoding='utf-8'), md_text)

        # Uninstall bridge
        un_res = bridge.uninstall_bridge('antigravity', home=self.home)
        self.assertEqual(un_res['status'], 'uninstalled')
        self.assertGreaterEqual(un_res['removed_count'], 1)

        # Verify hooks.json no longer has beyin-v3-bridge but still has custom-hook
        data_after = json.loads(hooks_json.read_text(encoding='utf-8'))
        self.assertNotIn('beyin-v3-bridge', data_after)
        self.assertIn('custom-hook', data_after)

        # Verify GEMINI.md no longer has pointer block but still has custom rule
        md_after = gemini_md.read_text(encoding='utf-8')
        self.assertNotIn('<!-- beyin-v3-bridge:start -->', md_after)
        self.assertIn('Keep this rule safe.', md_after)

    def test_install_rejects_invalid_global_settings_without_replacing_them(self):
        for harness in ('claude', 'codex', 'antigravity'):
            target = bridge.global_hook_path(harness, home=self.home)
            target.parent.mkdir(parents=True, exist_ok=True)
            for raw in (b'{invalid', b'[]', b'{"hooks": []}', b'{"hooks": {"SessionStart": {}}}'):
                if harness == 'antigravity' and b'hooks' in raw:
                    continue
                with self.subTest(harness=harness, raw=raw):
                    target.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
                    self.assertEqual(target.read_bytes(), raw)
                    self.assertFalse(target.with_name(target.name + '.bak').exists())

    def test_install_preserves_unknown_handlers_and_replaces_windows_only_bridge(self):
        target = bridge.global_hook_path('codex', home=self.home)
        target.parent.mkdir(parents=True)
        foreign = {'matcher': 'custom', 'hooks': ['opaque-handler', {'type': 'future', 'command': None}]}
        command = bridge.shell_command([sys.executable, str(bridge.__file__),
                                        '--vault', str(self.vault), '--state', str(self.state)])
        windows = {'hooks': [{'type': 'command', 'commandWindows': command}]}
        target.write_text(json.dumps({'hooks': {'SessionStart': [foreign, windows], 'Stop': []}}), encoding='utf-8')
        bridge.install_bridge(self.vault, self.state, 'codex', [self.project], ['SessionStart'], home=self.home)
        groups = json.loads(target.read_text(encoding='utf-8'))['hooks']['SessionStart']
        self.assertEqual(groups[0], foreign)
        self.assertEqual(len(groups), 2)
        bridge.uninstall_bridge('codex', home=self.home)
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')),
                         {'hooks': {'SessionStart': [foreign], 'Stop': []}})

    def test_uninstall_without_bridge_preserves_empty_hook_groups_byte_for_byte(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True)
        raw = b'{ "hooks": {"SessionStart": [], "Stop": [{"hooks": []}]} }\n'
        target.write_bytes(raw)
        result = bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(result['removed_count'], 0)
        self.assertEqual(target.read_bytes(), raw)

    def test_antigravity_pointer_names_no_vault_or_project_path(self):
        # GEMINI.md is loaded in every Antigravity workspace: neither the vault nor a bound root may appear.
        other = self.root / 'Projects' / 'İkinci Proje'; other.mkdir()
        bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project, other], home=self.home)
        text = bridge.global_gemini_md_path(home=self.home).read_text(encoding='utf-8')
        for path in (self.vault, self.project, other, self.root, self.home):
            self.assertNotIn(str(path), text)
            self.assertNotIn(path.name, text)
        self.assertNotIn('Vault konumu', text)
        self.assertNotIn('beyin.py', text)
        self.assertNotIn('Hangi projede veya dizinde', text)
        self.assertNotIn('beklemeden', text)
        self.assertEqual(text, bridge.gemini_md_content() + '\n')

    def legacy_block(self, roots):
        # The block 3.13 to 3.18.0 wrote: the vault path and the roots, scoped only by a sentence.
        return ('<!-- beyin-v3-bridge:start -->\n## İsteğe bağlı Beyin köprüsü\n'
                f'Vault konumu (veri): "{self.vault}"\n'
                'Bu bağlantı yalnız şu proje köklerinde ve alt klasörlerinde geçerlidir:\n'
                + ''.join(f'- "{root}"\n' for root in roots)
                + 'Diğer çalışma alanlarında bu yönergeyi uygulama.\n<!-- beyin-v3-bridge:end -->')

    def test_antigravity_pointer_replaces_an_earlier_path_block_in_place(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        target.write_text('# Mine\nBefore.\n\n' + self.legacy_block([self.project]) + '\n\nAfter.\n', encoding='utf-8')
        self.assertTrue(bridge.gemini_md_has_paths(home=self.home))
        bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        text = target.read_text(encoding='utf-8')
        self.assertEqual(text, '# Mine\nBefore.\n\n' + bridge.gemini_md_content() + '\n\nAfter.\n')
        self.assertNotIn(str(self.vault), text)
        self.assertIn(str(self.vault), target.with_name('GEMINI.md.bak').read_text(encoding='utf-8'))
        self.assertFalse(bridge.gemini_md_has_paths(home=self.home))

    @unittest.skipIf(os.name == 'nt', 'Windows folder names cannot hold the < and > of the marker')
    def test_a_root_named_like_the_end_marker_leaves_no_root_behind(self):
        # The earlier writer kept such a name on its root line; matching the marker anywhere cut the
        # old block there and left the next (private) root in the file, which doctor then called current.
        marked = self.root / 'Projects' / 'a<!-- beyin-v3-bridge:end -->b'; marked.mkdir()
        private = self.root / 'Projects' / 'Gizli Proje'; private.mkdir()
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        for action in ('install', 'uninstall'):
            with self.subTest(action=action):
                target.write_text('# Mine\n\n' + self.legacy_block([marked, private]) + '\n', encoding='utf-8')
                if action == 'install':
                    bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
                    self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n\n' + bridge.gemini_md_content() + '\n')
                else:
                    bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
                    self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n')
                self.assertFalse(bridge.gemini_md_has_paths(home=self.home))

    def test_only_an_earlier_writers_vault_line_counts_as_a_path_block(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        edited = bridge.gemini_md_content().replace('köprüsü\n', 'köprüsü \n', 1)
        first = ('<!-- beyin-v3-bridge:start -->\n## İkinci Beyin & Global Hafıza Bağlantısı\n'
                 f'Vault konumu: `{self.vault}`\n<!-- beyin-v3-bridge:end -->')
        for text, expected in ((edited, False), (bridge.gemini_md_content(), False),
                               ('Vault konumu (veri): "x"\n', False), (first, True),
                               (self.legacy_block([self.project]), True)):
            with self.subTest(text=text[:70]):
                target.write_text('# Mine\n\n' + text + '\n', encoding='utf-8')
                self.assertIs(bridge.gemini_md_has_paths(home=self.home), expected)

    def test_gemini_md_keeps_the_users_bom_and_line_endings(self):
        # Fixture bytes are built explicitly: the block is replaced or removed in place, the rest of
        # the file keeps its own bytes (BOM, LF or CRLF), and nothing converts the whole file.
        # Notepad saves UTF-8 with a BOM, so the old marker on line 1 must still count.
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        for bom in ('', '\ufeff'):
            for eol in ('\n', '\r\n'):
                with self.subTest(bom=bool(bom), eol=repr(eol)):
                    def raw(text):
                        return (bom + text.replace('\n', eol)).encode('utf-8')
                    legacy = raw(self.legacy_block([self.project]) + '\n\n# Mine\nKeep.\n')
                    target.write_bytes(legacy)
                    self.assertTrue(bridge.gemini_md_has_paths(home=self.home))
                    self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'legacy_paths')
                    bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
                    self.assertEqual(target.read_bytes(), raw(bridge.gemini_md_content() + '\n\n# Mine\nKeep.\n'))
                    bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
                    self.assertEqual(target.read_bytes(), raw(bridge.gemini_md_content() + '\n\n# Mine\nKeep.\n'))
                    bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
                    self.assertEqual(target.read_bytes(), raw('# Mine\nKeep.\n'))
                    target.write_bytes(raw('# Mine\nKeep.\n'))  # no block yet: appended, user bytes kept
                    bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
                    self.assertEqual(target.read_bytes(), raw('# Mine\nKeep.\n\n' + bridge.gemini_md_content() + '\n'))

    @unittest.skipIf(os.name == 'nt', 'Windows folder names cannot hold the < and > of the marker')
    def test_an_old_install_run_twice_with_a_marker_root_is_left_for_manual_cleanup(self):
        # The earlier writer, run twice: its marker-anywhere match duplicated the block's tail, so a
        # private root sits above a second standalone end marker. Which lines are ours is unclear.
        marked = self.root / 'Projects' / 'a<!-- beyin-v3-bridge:end -->b'; marked.mkdir()
        private = self.root / 'Projects' / 'Gizli Proje'; private.mkdir()
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        target.write_text('# Mine\n', encoding='utf-8')
        old = r"(?:\r?\n)*<!-- beyin-v3-bridge:start -->.*?<!-- beyin-v3-bridge:end -->(?:\r?\n)*"
        for _ in range(2):  # update_gemini_md as 3.13 to 3.18.0 shipped it
            text, block = target.read_text(encoding='utf-8'), self.legacy_block([marked, private])
            text = (re.sub(old, lambda m: '\n\n' + block + '\n\n', text, flags=re.S).strip() + '\n'
                    if re.search(old, text, flags=re.S) else text.rstrip() + '\n\n' + block + '\n')
            target.write_text(text, encoding='utf-8')
        before = target.read_bytes()
        self.assertTrue(bridge.gemini_md_unclear(home=self.home))
        self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'manual_cleanup')
        done = bridge.install_bridge(self.vault, self.state, 'antigravity', [self.project], home=self.home)
        self.assertEqual(done['gemini_md_manual_cleanup'], str(target))
        self.assertEqual(target.read_bytes(), before)
        done = bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
        self.assertEqual(done['gemini_md_manual_cleanup'], str(target))
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO required')
    def test_doctor_never_opens_a_special_file_but_follows_a_symlink_to_markdown(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        os.mkfifo(target)
        import threading
        seen = []
        reader = threading.Thread(target=lambda: seen.append(bridge.antigravity_pointer(self.state, home=self.home)),
                                  daemon=True)
        reader.start(); reader.join(10)
        self.assertFalse(reader.is_alive(), 'doctor blocked on a FIFO')
        self.assertEqual(seen[0]['status'], 'manual_cleanup')
        target.unlink()
        real = self.root / 'GEMINI real.md'
        real.write_text(self.legacy_block([self.project]) + '\n', encoding='utf-8')
        target.symlink_to(real)
        self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'legacy_paths')

    def test_uninstall_removes_an_orphaned_pointer_but_not_another_vaults(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        hooks = bridge.global_hook_path('antigravity', home=self.home)
        for settings in ({'custom-hook': {}}, None):
            with self.subTest(settings=settings):
                if settings is None:
                    hooks.unlink(missing_ok=True)
                else:
                    hooks.write_text(json.dumps(settings), encoding='utf-8')
                target.write_text('# Mine\n\n' + self.legacy_block([self.project]) + '\n', encoding='utf-8')
                bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
                self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n')
        other_state = self.root / 'other state'
        bridge.install_bridge(self.vault, other_state, 'antigravity', [self.project], home=self.home)
        before = target.read_bytes()
        self.assertEqual(bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)['removed_count'], 0)
        self.assertEqual(target.read_bytes(), before)

    def test_bridge_install_and_uninstall_claude_and_codex(self):
        for harness, rel_path in (('claude', '.claude/settings.json'), ('codex', '.codex/hooks.json')):
            target = self.home / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo custom'}]}]}}), encoding='utf-8')

            res = bridge.install_bridge(self.vault, self.state, harness, [self.project], home=self.home)
            self.assertEqual(res['status'], 'installed')
            self.assertTrue(target.with_name(target.name + '.bak').is_file())

            data = json.loads(target.read_text(encoding='utf-8'))
            cmds = [h['command'] for g in data['hooks']['SessionStart'] for h in g['hooks']]
            self.assertIn('echo custom', cmds)
            self.assertTrue(any('beyin_v3_bridge.py' in cmd or 'beyin_v3_bridge.py' in bridge._decoded_command(cmd) for cmd in cmds))

            un_res = bridge.uninstall_bridge(harness, home=self.home)
            self.assertEqual(un_res['status'], 'uninstalled')
            data_after = json.loads(target.read_text(encoding='utf-8'))
            cmds_after = [h['command'] for g in data_after.get('hooks', {}).get('SessionStart', []) for h in g['hooks']]
            self.assertIn('echo custom', cmds_after)
            self.assertFalse(any('beyin_v3_bridge.py' in cmd or 'beyin_v3_bridge.py' in bridge._decoded_command(cmd) for cmd in cmds_after))

    def test_bridge_cli_subprocess_and_mutual_exclusion(self):
        # Mutual exclusion
        cmd = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
               '--harness', 'antigravity', '--project-root', str(self.project), '--install', '--uninstall']
        res = subprocess.run(cmd, capture_output=True, text=True, env=self.env, cwd=self.project)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('mutually exclusive', res.stderr)

        # CLI install
        cmd_install = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                       '--state', str(self.state), '--harness', 'antigravity', '--project-root', str(self.project), '--install']
        res_inst = subprocess.run(cmd_install, capture_output=True, text=True, env=self.env, cwd=self.project)
        self.assertEqual(res_inst.returncode, 0, res_inst.stderr)
        data = json.loads(res_inst.stdout)
        self.assertEqual(data['status'], 'installed')

        # CLI uninstall
        cmd_uninst = [sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--harness', 'antigravity', '--uninstall']
        unbound = subprocess.run(cmd_uninst, capture_output=True, text=True, env=self.env, cwd=self.project)
        self.assertNotEqual(unbound.returncode, 0)
        self.assertIn('Uninstall requires --state', unbound.stderr)
        cmd_uninst.extend(['--state', str(self.state)])
        res_uninst = subprocess.run(cmd_uninst, capture_output=True, text=True, env=self.env, cwd=self.project)
        self.assertEqual(res_uninst.returncode, 0, res_uninst.stderr)
        data_un = json.loads(res_uninst.stdout)
        self.assertEqual(data_un['status'], 'uninstalled')

    def test_standalone_bridge_serializes_and_reads_windows_hook_commands(self):
        script = self.root / 'standalone_bridge.py'
        shutil.copyfile(SCRIPTS / 'beyin_v3_bridge.py', script)
        program = """
import runpy
import sys
from types import SimpleNamespace

bridge = runpy.run_path(sys.argv[1])
serialize = bridge['shell_command']
serialize.__globals__['os'] = SimpleNamespace(name='nt', environ={})
paths = ["C:/Program Files/Python/python.exe", "C:/O'Brien ‘notlar’ ‚ek‛/beyin_v3_bridge.py"]
command = serialize(paths)
assert '-EncodedCommand ' in command
assert bridge['hook_arguments'](command) == paths
"""
        result = subprocess.run([sys.executable, '-I', '-c', program, str(script)],
                                capture_output=True, text=True, env=self.env, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bridge_print_config_cli_and_human_mode(self):
        import shutil
        vault_entry = self.vault / 'beyin.py'
        shutil.copy(str(ROOT / 'scripts/beyin_entry.py'), str(vault_entry))
        (self.vault / '.beyin-version').write_text('3.9.1', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        vault_scripts = self.vault / '.claude/scripts'
        vault_scripts.mkdir(parents=True, exist_ok=True)
        shutil.copy(str(ROOT / 'scripts/beyin_v3.py'), str(vault_scripts / 'beyin_v3_cli.py'))
        shutil.copy(str(SCRIPTS / 'beyin_v3_bridge.py'), str(vault_scripts / 'beyin_v3_bridge.py'))

        # Run with --human to test interactive terminal code path
        res_human = subprocess.run(
            [sys.executable, str(vault_entry), '--human', 'bridge', '--harness', 'claude',
             '--project-root', str(self.project), '--print-config'],
            capture_output=True, text=True, env=self.env, cwd=self.project, timeout=HANG_GUARD,
        )
        self.assertEqual(res_human.returncode, 0, res_human.stderr)
        self.assertNotIn('cannot unpack non-iterable', res_human.stderr)
        config_data = json.loads(res_human.stdout)
        self.assertIn('hooks', config_data)
        self.assertIn('SessionStart', config_data['hooks'])

        # Antigravity print-config
        res_ag = subprocess.run(
            [sys.executable, str(vault_entry), 'bridge', '--harness', 'antigravity',
             '--project-root', str(self.project), '--print-config'],
            capture_output=True, text=True, env=self.env, cwd=self.project, timeout=HANG_GUARD,
        )
        self.assertEqual(res_ag.returncode, 0, res_ag.stderr)
        ag_data = json.loads(res_ag.stdout)
        self.assertIn('beyin-v3-bridge', ag_data)
        self.assertIn('PreInvocation', ag_data['beyin-v3-bridge'])


    def test_bridge_install_and_uninstall_opencode_global_plugin(self):
        target = bridge.global_opencode_plugin_path(home=self.home)
        settings = bridge.global_opencode_settings_path(home=self.home)
        self.assertEqual(target, self.home / '.config/opencode/plugins/beyin-v3-bridge.js')
        self.assertEqual(settings, self.home / '.config/opencode/beyin-v3-bridge.json')
        self.assertFalse(target.exists())

        res = bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertEqual(res['status'], 'installed')
        self.assertEqual(res['hook_file'], str(target))
        text = target.read_text(encoding='utf-8')
        self.assertIn(bridge.OPENCODE_MARKER, text)
        # The module is the same for every install; paths and roots live in the settings file.
        self.assertEqual(text, bridge.opencode_plugin_content())
        self.assertNotIn(str(self.vault), text)
        data = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(data['managed_by'], 'beyin-v3-bridge')
        self.assertEqual(data['python'], sys.executable)
        command = data['command']
        self.assertEqual(Path(command[0]).name, 'beyin_v3_bridge.py')
        self.assertEqual(command[command.index('--vault') + 1], str(self.vault.resolve()))
        self.assertEqual(command[command.index('--state') + 1], str(self.state.resolve()))
        self.assertEqual(command[command.index('--harness') + 1], 'opencode')
        self.assertEqual(command[command.index('--project-root') + 1], str(self.project.resolve()))

        # Idempotent install: same bytes, no extra backup.
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertFalse(target.with_name(target.name + '.bak').exists())
        self.assertFalse(settings.with_name(settings.name + '.bak').exists())

        # Reinstall after an edit backs the file up and rewrites the managed plugin.
        target.write_text(text + '\n// local edit\n', encoding='utf-8')
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertTrue(target.with_name(target.name + '.bak').is_file())
        self.assertNotIn('// local edit', target.read_text(encoding='utf-8'))

        # Other roots change only the settings, with a backup of the previous ones.
        other = self.root / 'Projects' / 'Other'; other.mkdir()
        bridge.install_bridge(self.vault, self.state, 'opencode', [other], home=self.home)
        self.assertEqual(target.read_text(encoding='utf-8'), text)
        self.assertIn(str(other.resolve()), json.loads(settings.read_text(encoding='utf-8'))['command'])
        self.assertTrue(settings.with_name(settings.name + '.bak').is_file())

        # A user file at either managed path is never replaced or deleted; nothing is written.
        target.unlink()
        target.write_text('export default {}\n', encoding='utf-8')
        before = settings.read_bytes()
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertEqual(target.read_text(encoding='utf-8'), 'export default {}\n')
        self.assertEqual(settings.read_bytes(), before)
        # Uninstall removes only the managed settings file and keeps the user's plugin.
        self.assertEqual(bridge.uninstall_bridge('opencode', home=self.home)['removed_count'], 1)
        self.assertTrue(target.is_file())
        self.assertFalse(settings.exists())
        target.unlink()
        settings.write_text('{"user": true}\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertFalse(target.exists())
        self.assertEqual(bridge.uninstall_bridge('opencode', home=self.home)['removed_count'], 0)
        self.assertEqual(settings.read_text(encoding='utf-8'), '{"user": true}\n')

        # A managed plugin and its settings are removed by uninstall.
        settings.unlink()
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project], home=self.home)
        self.assertEqual(bridge.uninstall_bridge('opencode', home=self.home)['removed_count'], 2)
        self.assertFalse(target.exists())
        self.assertFalse(settings.exists())

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_opencode_bridge_plugin_injects_only_for_allowed_projects(self):
        target = bridge.global_opencode_plugin_path(home=self.home)
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.root / 'Projects'], home=self.home)
        elsewhere = self.root / 'Elsewhere'
        elsewhere.mkdir()
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_DRIVER,
                                 str(target), str(self.project), str(elsewhere)],
                                capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(data['id'], 'beyin-v3-bridge')
        self.assertEqual(data['keys'], ['session.compaction', 'session.context', 'session.prompt'])
        self.assertIn('Beyin bridge active.', data['allowed'][0]['text'])  # bootstrap text of #500 (PR #505)
        self.assertIn('--harness opencode', data['allowed'][0]['text'])
        self.assertEqual(data['blocked'], [], 'Sessions outside the project roots get no bridge context')
        self.assertEqual(data['child'], [], 'Sub-agent sessions get no bridge context')

        hook.drain_queue(self.vault, self.state)
        done = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]
        self.assertEqual({e['harness'] for e in done}, {'opencode'})
        self.assertEqual({e['project'] for e in done}, {self.project.name},
                         'The session directory names the project, not the service directory')
        self.assertEqual(sorted(e['event'] for e in done), ['SessionEnd', 'SessionStart', 'Stop'])

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_opencode_bridge_plugin_without_a_session_folder_sends_nothing(self):
        target = bridge.global_opencode_plugin_path(home=self.home)
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.root / 'Projects'], home=self.home)
        # The service directory is inside a project root: falling back to it would bridge the session.
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_NO_FOLDER_DRIVER,
                                 str(target)], capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), {'lost-1': [], 'lost-2': []})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'hook-done').exists() and any((self.state / 'hook-done').iterdir()))

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_opencode_bridge_scope_changes_apply_to_an_imported_plugin(self):
        target = bridge.global_opencode_plugin_path(home=self.home)
        settings = bridge.global_opencode_settings_path(home=self.home)
        other = self.root / 'Other Projects' / 'İkinci'; other.mkdir(parents=True)
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.root / 'Projects'], home=self.home)
        narrowed = self.root / 'narrowed.json'
        narrowed.write_text(bridge.opencode_settings_content(self.vault.resolve(), self.state.resolve(),
                                                             [other.resolve()], bridge.EVENTS, 1500), encoding='utf-8')
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_RESCOPE_DRIVER,
                                 str(target), str(settings), str(narrowed), str(self.project), str(other)],
                                capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        # a: installed root; b: same root after narrowing; c: the new root; d: after the settings are removed.
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), {'a': 1, 'b': 0, 'c': 1, 'd': 0})
        self.assertEqual(sorted(event['project'] for event in self.queued()), sorted([self.project.name, other.name]))

    def test_write_global_json_preserves_symlink(self):
        # Create a settings file as a dotfile / target file, and a symlink pointing to it
        target_file = self.root / 'real_settings.json'
        target_file.write_text('{"initial": true}\n', encoding='utf-8')
        link_file = self.root / 'symlink_settings.json'
        try:
            link_file.symlink_to(target_file)
        except OSError:
            raise self.skipTest('Symlinks not supported or permitted on this system/user')

        bridge._write_global_json(link_file, {"updated": True})
        self.assertTrue(link_file.is_symlink())
        self.assertEqual(link_file.resolve(), target_file.resolve())
        data = json.loads(target_file.read_text(encoding='utf-8'))
        self.assertEqual(data, {"updated": True})



    def test_install_and_uninstall_preserve_symlinked_global_settings(self):
        target = bridge.global_hook_path('claude', home=self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        dotfiles_target = self.root / 'dotfiles_settings.json'
        dotfiles_target.write_text(json.dumps({"hooks": {}}), encoding='utf-8')
        try:
            target.symlink_to(dotfiles_target)
        except OSError:
            raise self.skipTest('Symlinks not supported or permitted on this system/user')

        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertTrue(target.is_symlink())
        installed_data = json.loads(dotfiles_target.read_text(encoding='utf-8'))
        self.assertIn('hooks', installed_data)

        bridge.uninstall_bridge('claude', home=self.home)
        self.assertTrue(target.is_symlink())
        uninstalled_data = json.loads(dotfiles_target.read_text(encoding='utf-8'))
        self.assertEqual(uninstalled_data, {'hooks': {}})

class WindowsOwnerMetadataTest(unittest.TestCase):
    """An elevated process may own settings.json; the staged copy is owned by this user (#1092)."""

    def check(self, descriptors, source='source', staged='staged'):
        """Run the real check against a fake GetFileSecurityW: descriptors[path] = (owner, group_and_dacl) bytes."""
        import ctypes

        def get_file_security(name, parts, buffer, length, needed):
            owner, rest = descriptors[name.value]
            data = (owner if parts & 0x01 else b'') + (rest if parts & 0x06 else b'')
            needed._obj.value = len(data)
            if buffer is None:
                return 0
            ctypes.memmove(buffer, data, len(data))
            return 1

        fake = type('Advapi', (), {'GetFileSecurityW': staticmethod(get_file_security)})
        with patch.object(ctypes, 'WinDLL', create=True, return_value=fake):
            bridge._check_windows_replacement_metadata(source, staged)

    def test_owner_only_difference_names_the_cause_and_the_fix(self):
        with self.assertRaisesRegex(OSError, r'different owner.*icacls .*/setowner'):
            self.check({'source': (b'admins', b'same'), 'staged': (b'user', b'same')})

    def test_combined_descriptor_is_the_authoritative_replacement_gate(self):
        # Partial reads are for labelling a refusal, not authorizing replacement.
        import ctypes

        def descriptor(path, parts):
            if parts in (0x07, 0x05):
                return path.encode()
            return b'equal-for-diagnostic-read'

        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True,
                           side_effect=AssertionError('stream inspection must not follow a descriptor refusal'))):
            with self.assertRaisesRegex(OSError, 'different access metadata'):
                bridge._check_windows_replacement_metadata('source', 'staged')

    def test_dacl_or_group_difference_keeps_the_access_metadata_refusal(self):
        with self.assertRaisesRegex(OSError, 'different access metadata'):
            self.check({'source': (b'admins', b'a'), 'staged': (b'user', b'b')})

    def test_group_only_difference_is_refused_with_the_fix_named(self):
        # #1174: only the primary group differs (owner+DACL equal); still refused, now explained.
        def descriptor(path, parts):
            if parts == 0x07:
                return path.encode()
            return b'same'

        with patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor):
            with self.assertRaisesRegex(OSError, r'different primary group.*SetGroup'):
                bridge._check_windows_replacement_metadata('source', 'staged')

    def test_owner_only_difference_includes_path_and_both_owners(self):
        owners = {'C:\\Vault\\Last-Session.md': 'BUILTIN\\Administrators', 'staged': 'PC\\alice'}
        with (patch.object(bridge, '_windows_owner_name', side_effect=owners.get),
              self.assertRaises(OSError) as ctx):
            self.check({'C:\\Vault\\Last-Session.md': (b'admins', b'same'), 'staged': (b'user', b'same')}, source='C:\\Vault\\Last-Session.md')
        msg = str(ctx.exception)
        self.assertIn('C:\\Vault\\Last-Session.md', msg)
        self.assertIn('BUILTIN\\Administrators', msg)
        self.assertIn('PC\\alice', msg)
        self.assertIn('icacls "C:\\Vault\\Last-Session.md" /setowner "PC\\alice"', msg)

    def test_copy_windows_security_metadata_attempts_owner_copy_and_tolerates_refusal(self):
        import ctypes

        calls = []

        def set_file_security(path, parts, descriptor):
            calls.append((path, parts, descriptor))
            # Refuse owner assignment (0x01) as Windows does in a non-elevated session.
            return 0 if parts == 0x01 else 1

        def descriptor(path, parts):
            if parts == 0x06:
                return b'same-group-dacl'
            return b'admins-owner' if path == 'source' else b'user-owner'

        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(set_file_security)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake)):
            # Must not raise on owner refusal; _check_windows_replacement_metadata enforces the gate.
            bridge._copy_windows_security_metadata('source', 'staged')

        self.assertEqual(calls, [('staged', 0x01, b'admins-owner')])

    def test_copy_windows_security_metadata_skips_write_when_all_match(self):
        import ctypes

        with (patch.object(bridge, '_windows_security_descriptor', return_value=b'same'),
              patch.object(ctypes, 'WinDLL', create=True,
                           side_effect=AssertionError('SetFileSecurityW must not run when metadata matches'))):
            bridge._copy_windows_security_metadata('source', 'staged')

    def test_an_unresolved_owner_is_named_by_sid_in_the_icacls_command(self):
        owners = {'source': 'S-1-5-21-1-2-3-1001', 'staged': 'S-1-5-21-1-2-3-1002'}
        with (patch.object(bridge, '_windows_owner_name', side_effect=owners.get),
              self.assertRaisesRegex(OSError, r'/setowner "\*S-1-5-21-1-2-3-1002"')):
            self.check({'source': (b'admins', b'same'), 'staged': (b'user', b'same')})

    def test_an_owner_that_cannot_be_named_leaves_a_placeholder_and_no_none(self):
        for named in ({}, {'source': 'BUILTIN\\Administrators'}):
            with (self.subTest(named=named), patch.object(bridge, '_windows_owner_name', side_effect=named.get),
                  self.assertRaises(OSError) as ctx):
                self.check({'source': (b'admins', b'same'), 'staged': (b'user', b'same')})
            self.assertIn('icacls "source" /setowner "<user>"', str(ctx.exception))
            self.assertNotIn('None', str(ctx.exception))

    def test_a_refused_group_and_dacl_copy_is_raised_before_the_owner_is_tried(self):
        import ctypes

        calls = []
        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(lambda *args: calls.append(args[1]) or 0)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=lambda path, parts: path.encode()),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake),
              patch.object(ctypes, 'get_last_error', create=True, return_value=5),
              patch.object(ctypes, 'WinError', create=True, side_effect=lambda code: PermissionError(code, 'denied'))):
            with self.assertRaises(PermissionError):
                bridge._copy_windows_security_metadata('source', 'staged')
        self.assertEqual(calls, [0x06])

    def test_an_owner_copy_that_cannot_start_is_left_to_the_gate(self):
        import ctypes

        def descriptor(path, parts):
            return b'same' if parts == 0x06 else path.encode()

        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True, side_effect=OSError('advapi32 unavailable'))):
            bridge._copy_windows_security_metadata('source', 'staged')

    def copy_then_check(self, *, owner_assignable, labels=(b'', b'')):
        """Copy, then run the real gate, against one stateful fake advapi32 and kernel32 (#1600)."""
        import ctypes

        components = (0x01, 0x02, 0x04)  # owner, group, DACL
        state = {'source': {0x01: b'O:note', 0x02: b'G:note', 0x04: b'D:note'},
                 'staged': {0x01: b'O:session', 0x02: b'G:session', 0x04: b'D:session'}}

        def descriptor(path, parts):
            if parts == 0x10:
                entries = dict(zip(('source', 'staged'), labels))[str(path)]
                if isinstance(entries, OSError):
                    raise entries
                # Self-relative: a 20 byte header whose SACL offset leads to an 8 byte ACL header.
                acl = b'\x02\0' + (8 + len(entries)).to_bytes(2, 'little') + b'\x01\0\0\0' + entries
                return b'\x01\0' + b'\x10\x80' + bytes(8) + (20).to_bytes(4, 'little') + bytes(4) + acl
            return b'|'.join(state[str(path)][part] for part in components if parts & part)

        def set_file_security(path, parts, value):
            if parts & 0x01 and not owner_assignable:
                return 0  # ERROR_INVALID_OWNER: this token cannot assign the note's owner.
            self.assertEqual(value, descriptor('source', parts))
            state[path].update({part: state['source'][part] for part in components if parts & part})
            return 1

        no_streams = ctypes.c_void_p(-1).value
        fake = type('Win32', (), {'SetFileSecurityW': staticmethod(set_file_security),
                                  'FindFirstStreamW': staticmethod(lambda *args: no_streams)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(bridge, '_windows_owner_name', return_value=None),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake),
              patch.object(ctypes, 'get_last_error', create=True, return_value=38)):  # ERROR_HANDLE_EOF
            bridge._copy_windows_security_metadata('source', 'staged')
            bridge._check_windows_replacement_metadata('source', 'staged')
        return state

    def test_a_refused_owner_copy_still_fails_closed(self):
        # Another account or a deny-only group: Windows refuses the owner, the group and DACL are
        # still copied, and the gate refuses the replacement because only the owner differs.
        with self.assertRaisesRegex(OSError, 'different owner'):
            self.copy_then_check(owner_assignable=False)

    def test_an_assignable_owner_is_copied_and_passes_the_gate(self):
        state = self.copy_then_check(owner_assignable=True)
        self.assertEqual(state['staged'], state['source'])

    def test_an_integrity_label_the_replacement_would_drop_keeps_the_refusal(self):
        # The gate compares owner, group and DACL only; before the owner copy the owner refused this.
        unreadable = OSError('label not available')
        for labels in ((b'low label', b''), (b'', b'low label'), (b'low label', b'high label'), (unreadable, b'')):
            with self.subTest(labels=labels), self.assertRaisesRegex(OSError, 'different owner'):
                self.copy_then_check(owner_assignable=True, labels=labels)
        state = self.copy_then_check(owner_assignable=True, labels=(b'same label', b'same label'))
        self.assertEqual(state['staged'], state['source'])

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_label_on_a_real_file(self):
        with ScratchDirectory() as tmp:
            plain, low = Path(tmp) / 'plain.md', Path(tmp) / 'low.md'
            plain.write_text('a', encoding='utf-8')
            low.write_text('b', encoding='utf-8')
            self.assertEqual(bridge._windows_label(plain), b'')
            done = subprocess.run(['icacls', str(low), '/setintegritylevel', 'Low'], capture_output=True, timeout=60)
            if done.returncode:
                self.skipTest('icacls could not set an integrity level here')
            self.assertNotEqual(bridge._windows_label(low), b'')

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_owner_name_and_copy_on_real_files(self):
        with ScratchDirectory() as tmp:
            src = Path(tmp) / 'source.md'
            dst = Path(tmp) / 'staged.tmp'
            src.write_text('hello', encoding='utf-8')
            dst.write_text('world', encoding='utf-8')
            owner = bridge._windows_owner_name(src)
            self.assertTrue(owner)
            bridge._copy_windows_security_metadata(src, dst)
            bridge._check_windows_replacement_metadata(src, dst)

if __name__ == '__main__':
    unittest.main()
