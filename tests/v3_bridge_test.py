"""The global bridge at run time: what a session outside the vault is told, asked and queued; isolated homes only."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, clean_environ, inherited_env, install, run_python,
                                snapshot, without_hook_clock)

SCRIPTS = ROOT / 'template/.claude/scripts'
BRIDGE, CLI = SCRIPTS / 'beyin_v3_bridge.py', ROOT / 'scripts/beyin_v3.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_hook as hook
from beyin_v3 import is_due_task
from beyin_v3_context_fill import save_config
from beyin_v3_sync import SyncEngine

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


class BridgeCase(unittest.TestCase):
    """One vault, one state, one allowed project folder and one home; nothing is installed."""

    def setUp(self):
        self.tmp = ScratchDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Brain Space'
        self.state = self.root / 'state'
        self.project = self.root / 'Projects' / 'Örnek Space'
        self.home = self.root / 'home'
        for folder in (self.vault, self.project, self.home):
            folder.mkdir(parents=True)
        # GitHub's Ubuntu runner sets XDG_CONFIG_HOME, which would send an OpenCode install to the real ~/.config.
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 XDG_CONFIG_HOME=str(self.home / '.config'), BEYIN_V3_NO_SPAWN='1',
                                 PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
            self.env.pop(key, None)
        self.payload = dict(hook_event_name='SessionStart', session_id='one-session', event_id='start',
                            cwd=str(self.project), prompt='TRANSCRIPT_CANARY')

    def script(self, script, *args, payload=None, cwd=None, process=False):
        """A script's result; in this process unless the test is about the process a client starts."""
        return (run_python if process else run_here)(script, args, cwd or self.project, self.env, payload)

    def answer(self, *args, **options):
        result = self.script(*args, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def invoke(self, payload=None, extra=(), harness='codex', script=BRIDGE, cwd=None, roots=None, process=False):
        allowed = [part for root in roots or [self.root / 'Projects'] for part in ('--project-root', root)]
        return self.answer(script, '--vault', self.vault, '--state', self.state, '--harness', harness, *allowed, *extra,
                           payload=self.payload if payload is None else payload, cwd=cwd, process=process)

    def claude(self, event='SessionStart', process=False, **fields):
        return self.invoke(dict(self.payload, hook_event_name=event, **fields), harness='claude', process=process)

    def run_command(self, command, payload, cwd=None, process=False):
        """One installed hook command: through the client's shell, or only the script it names, in this process."""
        if not process:
            _, script, *args = bridge.hook_arguments(command)
            return self.answer(script, *args, payload=payload, cwd=cwd)
        result = subprocess.run(command, shell=True, input=json.dumps(payload).encode('utf-8'), capture_output=True,
                                env=self.env, cwd=cwd or self.project, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def switch(self, name, **values):
        (self.vault / f'.beyin-{name}.json').write_text(json.dumps(values), encoding='utf-8')

    def installed_handlers(self, harness):
        """Bridge handler groups per event as the client reads them from its global settings."""
        data = json.loads(bridge.global_hook_path(harness, home=self.home).read_text(encoding='utf-8'))
        return {event: [group for group in groups
                        if any('beyin_v3_bridge.py' in bridge._decoded_command(h.get('command'))
                               for h in group.get('hooks', []))]
                for event, groups in data['hooks'].items()}


def text_of(result):
    return result['hookSpecificOutput']['additionalContext']


class BridgeTest(BridgeCase):
    def test_external_boundary_context_and_project_metadata_for_both_clients(self):
        for harness in ('claude', 'codex'):
            text = text_of(self.invoke(harness=harness, process=True))
            self.assertIn('receipt --harness ' + harness, text)
            self.assertIn('--event-id EVENT_ID --summary "Work result" --ref PATH', text)
            self.assertIn('note-create', text)
            self.assertIn('Beyin bridge active', text)
            self.assertNotIn('--project', text)
            self.assertIn('Generic technical questions need no lookup.', text)
            self.assertIn(str(self.vault / 'beyin.py'), text)
            self.assertLessEqual(len(text), 1500)
        events = self.queued()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(event['project'], self.project.name)
            self.assertEqual(len(event['project_id']), 24)
        self.assertNotIn(str(self.project), json.dumps(events))
        self.assertNotIn('TRANSCRIPT_CANARY', json.dumps(events))

    def test_bytes_of_a_hook_payload(self):
        def raw(data):
            result = subprocess.run([sys.executable, str(BRIDGE), '--vault', str(self.vault),
                                     '--state', str(self.state), '--harness', 'claude',
                                     '--project-root', str(self.root / 'Projects')], input=data, capture_output=True,
                                    env=self.env, cwd=self.project, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        # A stray byte in the prompt does not cost the event: it is read as U+FFFD.
        data = json.dumps(self.payload).encode('utf-8').replace(b'TRANSCRIPT_CANARY', b'TRANSCRIPT\xffCANARY')
        self.assertIn('receipt --harness claude', text_of(raw(data)))
        self.assertEqual(len(self.queued()), 1)
        # A payload cut at the 1 MB read is not JSON: no context, no event, exit 0.
        cut = dict(self.payload, event_id='cut', prompt='x' * 1_100_000)
        self.assertEqual(raw(json.dumps(cut).encode('utf-8')), {})
        self.assertEqual(len(self.queued()), 1)
        self.assertIn('hookSpecificOutput', raw(b'\xef\xbb\xbf' + json.dumps(self.payload).encode('utf-8')))

    def create_cli_knowledge(self):
        self.cli('note-create', '--file', '-', session='one-session',
                 request={'source': 'knowledge/concepts/finding.md', 'text': '# Durable finding\n'})

    def cli(self, *args, request=None, session='issue-500'):
        with patch.dict(self.env, CLAUDE_CODE_SESSION_ID=session):
            return self.answer(CLI, '--vault', self.vault, '--state', self.state, *args, payload=request)

    def test_receipt_gate_off_preserves_bridge_without_product_handoff(self):
        self.switch('parts', parts={'jobs/receipt-gate': 'off'})
        text = text_of(self.claude())
        self.assertIn('Beyin bridge active', text)
        self.assertNotIn('receipt --harness', text)
        self.create_cli_knowledge()
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.cli')))
        self.assertEqual(self.claude('Stop'), {})

    def test_stop_forwards_receipt_reminder_when_session_was_edited(self):
        self.claude()
        # A real CLI write records the same project namespace as the bridge, and only that one.
        self.create_cli_knowledge()
        other = self.root / 'Projects/other'
        other.mkdir()
        self.assertEqual(self.claude('Stop', cwd=str(other)), {})
        stop = self.claude('Stop')
        self.assertEqual(stop['decision'], 'block')
        for part in ('files were edited in this external project session but no receipt was written',
                     '--event-id EVENT_ID --summary "Work result" --ref PATH --json',
                     'separate line in the receipt summary',
                     'Learned:', 'Öğrenilen: yok (<reason>)'):
            self.assertIn(part, stop['reason'])

    def test_context_mode_defers_bridge_receipt_reminder_to_the_next_prompt(self):
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.claude()
        self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
        self.create_cli_knowledge()
        self.assertEqual(self.claude('Stop', process=True), {})
        # Another open session of the same project does not take this one's reminder.
        self.assertEqual(self.claude('UserPromptSubmit', session_id='another-open-session', prompt='Other work'), {})
        result = self.claude('UserPromptSubmit', prompt='Another task', process=True)
        self.assertNotIn('decision', result)
        self.assertIn('Reminder from the previous turn', text_of(result))
        self.assertIn('no receipt was written', text_of(result))
        self.assertNotIn('Reminder from the previous turn',
                         json.dumps(self.claude('UserPromptSubmit', prompt='Third task')))

    def test_context_mode_without_a_prompt_hook_keeps_the_blocking_bridge_stop(self):
        # An install made before #1581 never sends UserPromptSubmit: deferring would lose the reminder.
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.claude()
        self.create_cli_knowledge()
        self.assertEqual(self.claude('Stop')['decision'], 'block')

    def test_an_installed_prompt_hook_defers_without_a_second_switch(self):
        self.claude()
        self.create_cli_knowledge()
        self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
        self.assertEqual(self.claude('Stop'), {})
        self.assertIn('no receipt was written', json.dumps(self.claude('UserPromptSubmit', prompt='More')))

    def test_context_mode_defers_bridge_context_fill_reminder_to_the_next_prompt(self):
        fill = dict(enabled=True, first_threshold=150000, repeat_threshold=75000)
        usage = {'input_tokens': 160000, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}
        full = dict(transcript=[{'role': 'assistant', 'usage': usage}])
        save_config(self.state, fill)
        self.assertEqual(self.claude('Stop', **full)['decision'], 'block')  # default mode blocks
        save_config(self.state, fill)
        self.payload['session_id'] = 'deferred-fill-session'
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
        self.assertEqual(self.claude('Stop', **full), {})
        context = text_of(self.claude('UserPromptSubmit', prompt='Another task'))
        self.assertIn('Reminder from the previous turn', context)
        self.assertIn('160', context.replace('.', '').replace(',', ''))
        self.assertEqual(self.claude('UserPromptSubmit', prompt='Third task'), {})
        # A compacted conversation is no longer at that count: the waiting reminder goes with it.
        save_config(self.state, fill)
        for event, fields in (('PreCompact', {'trigger': 'manual'}), ('SessionStart', {'source': 'compact'})):
            with self.subTest(event):
                self.payload['session_id'] = 'compacted-' + event
                self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
                self.assertEqual(self.claude('Stop', **full), {})
                self.claude(event, **fields)
                self.assertEqual(self.claude('UserPromptSubmit', prompt='After compaction'), {})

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

    def test_real_cli_knowledge_and_receipt_satisfy_stop(self):
        self.claude()
        self.create_cli_knowledge()
        session = hashlib.sha256(json.dumps([str(self.project), 'one-session']).encode()).hexdigest()[:24]
        SyncEngine(self.vault, self.state).receipt('finding', 'Learned: durable finding',
            ['knowledge/concepts/finding.md'], 'claude', session=session)
        self.assertEqual(self.claude('Stop'), {})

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
                else:
                    self.assertNotIn('--project', text)
                    self.assertNotIn(chat.name, text)
                self.assertIn('Generic technical questions need no lookup.', text)
                self.assertIn(str(self.vault / 'beyin.py'), text)
                self.assertIn('note-create with stdin JSON {"source":"knowledge/concepts/NAME.md","text":"..."}', text)
                self.assertNotIn('metadata.project', text)
                self.assertIn('receipt --harness claude', text)
                self.assertLessEqual(len(text), 1500)

    def test_four_event_bridge_reminds_a_session_that_never_wrote_a_note(self):
        # #500 as reported: the four events, four project roots, a session that edits files and writes no note.
        roots = [self.root / name for name in ('Projects', 'Work', 'Lab', 'Client')]
        for root in roots[1:]:
            root.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', roots, list(bridge.EVENTS), home=self.home)
        handlers = self.installed_handlers('claude')
        self.assertEqual(set(handlers), {'SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'})
        self.assertEqual(handlers['PostToolUse'][0]['matcher'], bridge.EDIT_MATCHER)
        for groups in handlers.values():
            # Older bridges parse this command line too; they answer {} to the edit observer.
            self.assertNotIn('PostToolUse', bridge._decoded_command(groups[0]['hooks'][0]['command']))

        def run(event, process=True, **fields):
            payload = dict(session_id='issue-500', cwd=str(self.project), transcript_path=str(self.root / 'none.jsonl'),
                           hook_event_name=event, **fields)
            return self.run_command(handlers[event][0]['hooks'][0]['command'], payload, process=process)

        text = text_of(run('SessionStart', source='startup'))
        self.assertIn('note-create', text)
        self.assertLessEqual(len(text), 1500)
        session = text.split('Receipt session=')[1].split(';')[0]
        # A session that only reads is never stopped.
        self.assertEqual(run('Stop', process=False, stop_hook_active=False), {})
        queued = len(self.queued())
        self.assertEqual(run('PostToolUse', tool_name='Edit', tool_input={
            'file_path': str(self.project / 'app.py'), 'old_string': 'a', 'new_string': 'b'}), {})
        self.assertEqual(len(self.queued()), queued)  # the observer queues nothing and starts no sync
        stop = run('Stop', stop_hook_active=False)
        self.assertEqual(stop['decision'], 'block')
        reason = stop['reason']
        self.assertLess(reason.index('note-create'), reason.index('receipt --harness claude --session ' + session))
        self.assertIn(str(self.vault / 'beyin.py'), reason)
        self.assertLess(len(reason), 10000)
        self.assertNotIn('app.py', reason)
        self.assertEqual(run('Stop', process=False, stop_hook_active=True), {})
        # The agent follows the reminder from the project folder: note first, then a receipt citing it.
        created = self.cli('note-create', '--file', '-',
                           request={'source': 'knowledge/concepts/issue-500.md', 'text': '# Kalıcı öğrenim\n'})
        self.assertEqual(created['source'], 'knowledge/concepts/issue-500.md')
        self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', 'issue-500-work',
                 '--summary', 'Ürün düzeltildi.\nLearned: köprü notu', '--ref', 'knowledge/concepts/issue-500.md')
        for _ in range(2):  # once per session: no knowledge or receipt block follows
            self.assertEqual(run('Stop', process=False, stop_hook_active=False), {})
        for event in ('PreCompact', 'SessionEnd'):
            self.assertEqual(run(event), {})

    def test_edit_window_belongs_to_one_project_and_session(self):
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='Write',
                    tool_input={'file_path': str(self.project / 'new.txt'), 'content': 'x'})
        self.assertEqual(self.invoke(edit, harness='claude'), {})
        other = self.root / 'Projects' / 'other'; other.mkdir()
        self.assertEqual(self.claude('Stop', cwd=str(other)), {})
        self.assertEqual(self.claude('Stop', session_id='second'), {})
        self.assertEqual(self.claude('Stop')['decision'], 'block')
        self.assertEqual(self.claude('Stop'), {})

    def test_codex_apply_patch_opens_the_window_with_its_own_harness(self):
        patch_text = '*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** End Patch\n'
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='apply_patch',
                    tool_input={'command': patch_text})
        self.assertEqual(self.invoke(edit, process=True), {})
        reason = self.invoke(dict(self.payload, hook_event_name='Stop'), process=True)['reason']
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
        self.assertEqual(self.claude('Stop'), {})
        del self.env['BEYIN_V3_NO_RECEIPT_REMINDER']
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": false}')
        self.assertEqual(self.invoke(edit, harness='claude'), {})
        self.assertFalse(markers.exists() and any(markers.iterdir()))
        self.assertEqual([event['event'] for event in self.queued()], ['Stop'])  # never an edit event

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
        self.assertEqual(self.claude('Stop')['decision'], 'block')
        session = hashlib.sha256(json.dumps([str(self.project), 'one-session']).encode()).hexdigest()[:24]
        SyncEngine(self.vault, self.state).receipt('result', 'Done.\nLearned: köprü dersi', ['notes/result.md'],
                                                   'claude', session=session)
        reason = self.claude('Stop')['reason']
        self.assertIn('knowledge/concepts/', reason)
        self.assertIn(str(self.vault / 'beyin.py'), reason)
        self.assertIn('note-create', reason)
        self.assertEqual(self.claude('Stop'), {})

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

    def test_public_skip_guard_honours_only_exact_one(self):
        self.env['BEYIN_V3_SKIP'] = '1'
        self.assertEqual(self.invoke(process=True), {})
        self.assertEqual(self.queued(), [])
        for count, value in enumerate(('0', 'false', ''), start=1):
            with self.subTest(value=value):
                self.env['BEYIN_V3_SKIP'] = value
                start = self.invoke(dict(self.payload, event_id=f'start-{count}'))
                self.assertIn('receipt --harness codex', text_of(start))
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

    def test_origin_ignores_a_folder_it_cannot_resolve(self):
        for cwd in (123, '', 'relative', str(self.project) + '\0bad', str(self.root / 'deleted')):
            with self.subTest(cwd=cwd):
                self.assertEqual(bridge.origin({'cwd': cwd}, 'codex', self.vault), {})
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

    def test_folder_below_another_installed_vault_is_skipped_for_every_client(self):
        # The owning vault is found by walking up, so a subfolder is as silent as the vault root.
        below = self.root / 'Projects' / 'second-vault' / 'notes' / 'deep'
        below.mkdir(parents=True)
        (self.root / 'Projects' / 'second-vault' / '.beyin-runtime.json').write_text('{}')
        for harness in ('codex', 'claude'):
            self.assertEqual(self.invoke(dict(self.payload, cwd=str(below)), harness=harness), {})
        for workspaces in ([below], [self.project, below]):
            self.assertEqual(self.agy('PreInvocation', workspaces, invocationNum=0), {})
        self.assertEqual(self.queued(), [])

    def agy(self, native, workspaces, cwd=None, **fields):
        # Antigravity sends camelCase fields, no cwd, and runs the hook in the hooks.json folder.
        payload = dict(dict(conversationId='agy-conversation'), workspacePaths=[str(p) for p in workspaces], **fields)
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
        # A relative entry would resolve against the hooks.json folder, so its vault check is meaningless.
        (self.root / 'Projects' / 'other').mkdir()
        for workspaces in (['Projects/other'], [self.project, 'Projects/other']):
            self.assertEqual(self.agy('PreInvocation', workspaces, cwd=self.root, invocationNum=0), {})
        self.assertEqual(self.queued(), [])

    def agy_config(self):
        """The commands of the printed Antigravity hook, by event."""
        config = self.invoke(extra=['--print-config'], harness='antigravity')
        self.assertEqual(list(config), ['beyin-v3-bridge'])
        self.groups = config['beyin-v3-bridge']
        self.assertEqual(set(self.groups), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
        return {event: rows[0].get('hooks', rows)[0]['command'] for event, rows in self.groups.items()}

    def agy_run(self, event, payload, process=False):
        return self.run_command(self.commands[event], dict(payload, hookEventName=event), cwd=self.home,
                                process=process)

    def test_antigravity_config_selects_events(self):
        narrowed = self.invoke(extra=['--print-config', '--event', 'SessionStart'], harness='antigravity')
        self.assertEqual(set(narrowed['beyin-v3-bridge']), {'SessionStart', 'PreInvocation'})
        refused = self.script(BRIDGE, '--vault', self.vault, '--state', self.state, '--harness', 'antigravity',
                              '--project-root', self.project, '--print-config', '--event', 'SessionEnd')
        self.assertNotEqual(refused.returncode, 0)

    def test_antigravity_session_start_bootstraps_once_per_conversation(self):
        # Antigravity CLI 1.5.18: SessionStart runs once per conversation, PreInvocation's
        # invocationNum restarts at 0 on every user message (#903). The bootstrap is said once.
        self.commands = self.agy_config()
        # The event is read from hookEventName.
        self.assertNotIn('--native-event', bridge._decoded_command(self.commands['SessionStart']))
        base = dict(conversationId='agy-once', workspacePaths=[str(self.project)], lastUserInput='first')
        start = self.agy_run('SessionStart', base, process=True)
        self.assertIn('Receipt session=', start['injectSteps'][0]['ephemeralMessage'])
        for fields in ({'invocationNum': 0}, {'invocationNum': 1}, {'invocationNum': 0, 'lastUserInput': 'second'}):
            self.assertEqual(self.agy_run('PreInvocation', dict(base, **fields)), {})
        self.assertEqual([e['event'] for e in self.queued()], ['SessionStart'])
        # A client without SessionStart still gets the bootstrap from the first PreInvocation, once.
        legacy = dict(base, conversationId='agy-legacy', invocationNum=0)
        first = self.agy_run('PreInvocation', legacy, process=True)
        self.assertIn('Receipt session=', first['injectSteps'][0]['ephemeralMessage'])
        self.assertEqual(self.agy_run('PreInvocation', dict(legacy, lastUserInput='second')), {})

    def test_antigravity_marker_only_for_a_conversation_the_bridge_serves(self):
        # The global hook sees every Antigravity conversation on the machine; one outside the allowed
        # project roots, or a skipped run, must not leave a marker behind.
        self.commands = self.agy_config()
        markers = self.state / 'antigravity-sessions'
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()

        def run(event, workspace, **fields):
            return self.agy_run(event, dict(conversationId='agy-scope', workspacePaths=[str(workspace)],
                                            invocationNum=0, lastUserInput='hi', **fields))
        for event in ('SessionStart', 'PreInvocation'):
            with self.subTest(event=event):
                self.assertEqual(run(event, elsewhere), {})
                self.assertEqual(run(event, self.project, no_memory=True), {})
                with patch.dict(self.env, BEYIN_V3_SKIP='1'):
                    self.assertEqual(run(event, self.project), {})
        self.assertFalse(markers.exists())
        self.assertEqual(self.queued(), [])
        self.assertIn('injectSteps', run('PreInvocation', self.project))
        self.assertEqual(len(list(markers.glob('*.json'))), 1)
        self.assertEqual(run('PreInvocation', self.project), {})  # once per conversation

    def test_antigravity_nested_agent_conversation_stays_silent_like_the_vault_adapter(self):
        # #885: a nested agent's conversation starts without user input and gets no opening or checkpoint.
        self.commands = self.agy_config()
        transcript = self.root / 'nested transcript.jsonl'
        transcript.write_text('{"step_index":0,"type":"PLANNER_RESPONSE"}\n', encoding='utf-8', newline='\n')
        base = dict(conversationId='agy-nested', workspacePaths=[str(self.project)], lastUserInput='',
                    transcriptPath=str(transcript))
        self.assertEqual(self.agy_run('SessionStart', base), {})
        for steps in (0, 1):
            self.assertEqual(self.agy_run('PreInvocation', dict(base, invocationNum=0, initialNumSteps=steps)), {})
        self.assertEqual(self.agy_run('Stop', dict(base, fullyIdle=True, initialNumSteps=1, executionNum=0)),
                         {'decision': 'stop'})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'antigravity-sessions').exists())
        # A human conversation is unaffected, and the filter opt-out restores the old behaviour.
        human = dict(base, conversationId='agy-human', lastUserInput='hi')
        self.assertIn('injectSteps', self.agy_run('SessionStart', human))
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.agy_run('SessionStart', base))

    def test_antigravity_bridge_large_transcript_filters_nonhuman_turn(self):
        self.commands = self.agy_config()
        transcript = self.root / 'bridge-large.jsonl'
        steps = hook.ANTIGRAVITY_TRANSCRIPT_LIMIT // 8192 + 32  # 256 KB past the limit
        for last, conversation, prompt in (('PLANNER_RESPONSE', 'agy-large', 'old prompt'),
                                           ('USER_INPUT', 'agy-large-human', 'new prompt')):
            rows = [{'type': 'USER_INPUT'}, *[{'type': 'TOOL_OUTPUT', 'detail': 'x' * 8192}] * steps, {'type': last}]
            lines = [json.dumps(dict(row, step_index=index)) + '\n' for index, row in enumerate(rows)]
            transcript.write_text(''.join(lines), encoding='utf-8', newline='\n')
            answer = self.agy_run('PreInvocation', dict(
                conversationId=conversation, workspacePaths=[str(self.project)], invocationNum=0, lastUserInput=prompt,
                initialNumSteps=len(rows), transcriptPath=str(transcript)))
            if last == 'USER_INPUT':
                self.assertIn('injectSteps', answer)
            else:
                self.assertEqual((answer, self.queued()), ({}, []))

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
        # #903: PostToolUse under a matcher group answers {}; Stop asks once with
        # decision "continue" and honours continuationActive.
        self.commands = self.agy_config()
        self.assertEqual(self.groups['PostToolUse'][0]['matcher'], bridge.ANTIGRAVITY_EDIT_MATCHER)
        self.assertNotIn('--native-event', bridge._decoded_command(self.commands['PostToolUse']))
        base = dict(conversationId='agy-edit', workspacePaths=[str(self.project)], lastUserInput='edit it')
        target = str(self.project / 'app.py')
        tool = dict(base, error='', toolCall={'name': 'read_file', 'args': {'Path': target}})
        stop = dict(base, fullyIdle=True, continuationActive=False)
        self.assertEqual(self.agy_run('PostToolUse', tool), {})
        self.assertEqual(self.agy_run('Stop', stop), {'decision': 'stop'})
        write = dict(tool, toolCall={'name': 'write_file', 'args': {'Path': target}})
        self.assertEqual(self.agy_run('PostToolUse', write, process=True), {})
        self.assertEqual(self.agy_run('Stop', dict(stop, continuationActive=True)), {'decision': 'stop'})
        # Antigravity CLI 1.5.18 sent the continued Stop with continuationActive false, executionNum 1.
        self.assertEqual(self.agy_run('Stop', dict(stop, executionNum=1)), {'decision': 'stop'})
        reminder = self.agy_run('Stop', dict(stop, executionNum=0), process=True)
        self.assertEqual(reminder['decision'], 'continue')
        self.assertIn('note-create', reminder['reason'])
        self.assertIn('--harness antigravity', reminder['reason'])
        self.assertEqual(self.agy_run('Stop', stop), {'decision': 'stop'})

    def test_antigravity_kaydetme_closes_the_receipt_reminder(self):
        self.commands = self.agy_config()
        tool = {'name': 'write_file', 'args': {'Path': str(self.project / 'app.py')}}
        for name, native, prompts, decision in (('open', False, ['[kaydetme] fix'], 'stop'),
                                                ('native', True, ['[kaydetme] fix'], 'stop'),
                                                ('later', True, ['fix', '[nosave] go on'], 'stop'),
                                                ('plain', True, ['fix', 'go on'], 'continue')):
            with self.subTest(name=name):
                base = dict(conversationId='agy-optout-' + name, workspacePaths=[str(self.project)])
                if native:
                    self.agy_run('SessionStart', dict(base, lastUserInput=prompts[0]))
                for number, prompt in enumerate(prompts):
                    answer = self.agy_run('PreInvocation', dict(base, invocationNum=0, lastUserInput=prompt))
                    self.assertEqual('injectSteps' in answer, not native and number == 0)
                self.agy_run('PostToolUse', dict(base, error='', toolCall=tool))
                stop = self.agy_run('Stop', dict(base, fullyIdle=True, lastUserInput=prompts[-1]))
                self.assertEqual(stop['decision'], decision)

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
        # An abnormal or failed Stop ends at once: nothing queued or started, the .edited marker kept.
        session = 'agy-bridge-abnormal'
        tool = dict(hookEventName='PostToolUse', conversationId=session, workspacePaths=[str(self.project)],
                    lastUserInput='edit it', error='',
                    toolCall={'name': 'write_file', 'args': {'Path': str(self.project / 'app.py')}})
        self.assertEqual(self.invoke(tool, harness='antigravity', cwd=self.home), {})
        digest = hashlib.sha256(json.dumps([str(self.project), session]).encode('utf-8')).hexdigest()
        edited = self.state / 'receipt-reminders' / (digest + '.edited')

        def assert_kept():
            self.assertTrue(edited.exists())
            self.assertFalse(edited.with_suffix('.done').exists())
            self.assertEqual(self.queued(), [])

        assert_kept()
        stop = dict(conversationId=session, hookEventName='Stop', fullyIdle=True, continuationActive=False,
                    executionNum=0, lastUserInput='edit it')
        abnormal = [{'terminationReason': reason, 'error': ''} for reason in (
            'USER_CANCELED', 'ERROR', 'MAX_INVOCATIONS', 'MAX_FORCED_INVOCATIONS', 'MAX_TOKEN_BUDGET_EXCEEDED',
            'TERMINAL_STEP_TYPE', 'TERMINAL_CUSTOM_HOOK', 'INJECTED_RESPONSE')]
        for fields in (*abnormal, {'terminationReason': 'NO_TOOL_CALL', 'error': 'model failure'},
                       {'error': 'tool failure'}):
            with self.subTest(fields):
                self.assertEqual(self.agy('Stop', [self.project], **dict(stop, **fields)), {'decision': 'stop'})
                assert_kept()

        # An abnormal Stop is answered before the nested-agent check reads the transcript (up to 2 MB) and
        # spawns nothing. The last row, a normal Stop in a workspace the bridge skips, does read it.
        argv = ['--vault', str(self.vault), '--state', str(self.state), '--harness', 'antigravity',
                '--project-root', str(self.root / 'Projects'), '--native-event', 'Stop']
        wakeup = dict(stop, lastUserInput='', initialNumSteps=2, workspacePaths=[str(self.project)],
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
                    self.assertEqual(bridge.main(argv), 0)
                self.assertEqual(json.loads(out.getvalue()), {'decision': 'stop'})
                self.assertEqual(read_mock.call_count, reads)
                popen_mock.assert_not_called()
                assert_kept()

        # The next normal turn still asks for a receipt.
        normal = self.agy('Stop', [self.project], **dict(stop, terminationReason='NO_TOOL_CALL', error=''))
        self.assertEqual(normal['decision'], 'continue')
        self.assertIn('--harness antigravity', normal['reason'])

    def test_antigravity_bridge_stop_fires_context_fill_and_resets_after_checkpoint(self):
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        self.commands = self.agy_config()
        transcript, steps = self.root / 'agy-bridge-fill.jsonl', []

        def turn(index, content, fresh, cached):
            steps.append({'step_index': index, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': content})
            steps.append({'step_index': index + 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
                          'input_tokens': fresh, 'cache_read_tokens': cached})
            transcript.write_text(''.join(json.dumps(row) + '\n' for row in steps), encoding='utf-8', newline='\n')

        base = dict(conversationId='agy-bridge-fill', workspacePaths=[str(self.project)],
                    lastUserInput='work', transcriptPath=str(transcript))
        turn(0, 'work', 10000, 160000)
        self.assertIn('injectSteps', self.agy_run('SessionStart', base))
        stop = dict(base, fullyIdle=True, continuationActive=False, executionNum=0)
        # Non-idle, continued and abnormal Stops stay quiet.
        for fields in ({'fullyIdle': False}, {'executionNum': 1}, {'terminationReason': 'USER_CANCELED'},
                       {'error': 'model failed'}):
            with self.subTest(fields):
                self.assertEqual(self.agy_run('Stop', dict(stop, **fields)), {'decision': 'stop'})
        first = self.agy_run('Stop', stop)
        self.assertEqual(first['decision'], 'continue')
        self.assertIn('170.000', first['reason'])
        self.assertIn('150.000', first['reason'])
        self.assertEqual(self.agy_run('Stop', stop), {'decision': 'stop'})  # below 170k + 75k

        # A compaction checkpoint resets the reminder: the first threshold counts again.
        steps.append({'step_index': 40, 'source': 'SYSTEM', 'type': 'CHECKPOINT', 'status': 'DONE'})
        turn(41, 'after 1', 5000, 20000)
        self.assertEqual(self.agy_run('Stop', dict(stop, lastUserInput='after 1')), {'decision': 'stop'})
        turn(43, 'after 2', 10000, 150000)
        self.assertEqual(self.agy_run('Stop', dict(stop, lastUserInput='[kaydetme] after 2')), {'decision': 'stop'})
        second = self.agy_run('Stop', dict(stop, lastUserInput='after 2'))
        self.assertEqual(second['decision'], 'continue')
        self.assertIn('160.000', second['reason'])


class InstalledBridgeTest(BridgeCase):
    """The bridge of a real installation, called from an external project."""

    def setUp(self):
        super().setUp()
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.installed = self.vault / '.claude/scripts/beyin_v3_bridge.py'

    def test_antigravity_vault_adapter_labels_the_first_workspace_never_the_hook_folder(self):
        # The vault's own .agents/hooks.json shares the bridge's project rule (origin()).
        local = json.loads((self.vault / '.agents/hooks.json').read_text(encoding='utf-8'))['beyin-v3']
        config = self.invoke(extra=['--print-config'], harness='antigravity', script=self.installed)['beyin-v3-bridge']

        def timeouts(events):
            return {native: [handler['timeout'] for group in groups for handler in group.get('hooks', [group])]
                    for native, groups in events.items()}
        # The global hook keeps the timeout the installer chose for the vault's Antigravity hooks.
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
            self.run_command(local['PreInvocation'][0]['command'], cwd=hook_folder,
                             process=conversation == 'agy-cwd-field-only',
                             payload=dict(fields, conversationId=conversation, invocationNum=0))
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
        inside = dict(conversationId='agy-vault', workspacePaths=[str(self.vault)], invocationNum=0)
        self.assertEqual(self.invoke(inside, extra=['--native-event', 'PreInvocation'], harness='antigravity',
                                     cwd=self.home), {})
        self.assertEqual(len(self.queued()), len(cases))

    def test_installed_config_executes_from_external_project_without_global_writes(self):
        for name, status in (('ACTIVE', 'Active'), ('WAITING', 'waiting - tedarikci'), ('BLOCKED', 'blocked')):
            write_task(self.vault, 'INSTALLED_' + name, status=status, project=self.project.name)
        SyncEngine(self.vault, self.state).sync()
        bridge.save_project_context(self.state, True)
        for harness in ('codex', 'claude'):
            hooks = self.invoke(extra=['--print-config'], harness=harness, script=self.installed)['hooks']
            self.assertEqual(set(hooks), set(bridge.EVENTS) | {'PostToolUse'})
            self.assertEqual(hooks['PostToolUse'][0]['matcher'], bridge.EDIT_MATCHER)
            command = hooks['SessionStart'][0]['hooks'][0]['command']
            text = text_of(self.run_command(command, self.payload, process=True))
            self.assertIn('Receipt session=', text)
            self.assertIn('- INSTALLED_ACTIVE', text)
            self.assertIn('- INSTALLED_WAITING', text)
            self.assertNotIn('INSTALLED_BLOCKED', text)
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertFalse((self.home / '.claude/settings.json').exists())

    def test_broad_root_of_an_earlier_install_still_serves_a_project_under_home(self):
        project = self.home / 'Projeler' / 'Örnek'
        project.mkdir(parents=True)
        self.assertTrue(text_of(self.invoke(dict(self.payload, cwd=str(project), source='startup'),
                                            script=self.installed, extra=['--event', 'SessionStart'],
                                            harness='claude', cwd=project, roots=[self.home])))


def write_task(vault, name, **fields):
    """Hand-edited Markdown, not task_create with its canonical status check."""
    record = dict(dict(kind='task', id=name, title=name, status='active', due_at='2026-09-01', owner='user'), **fields)
    path = vault / 'tasks' / (name + '.md')
    path.parent.mkdir(exist_ok=True)
    metadata = '\n'.join(key + ': ' + json.dumps(value, ensure_ascii=False)
                         for key, value in record.items() if value is not None)
    path.write_text('---\n' + metadata + '\n---\nTask body\n', encoding='utf-8')
    return path


class ProjectContextTest(BridgeCase):
    """The optional project block: only this project's last receipt and due tasks, never private or stale ones."""

    def setUp(self):
        super().setUp()
        bridge.save_project_context(self.state, True)

    def write_manual_context_task(self, name, **fields):
        return write_task(self.vault, name, **dict(dict(project=self.project.name), **fields))

    def task(self, engine, name, title, **fields):
        task = dict(id=name, title=title, status='active', due_at='2026-09-01', project=self.project.name, owner='user')
        engine.task_create(f'tasks/{name}.md', 'Body', dict(task, **fields))

    def context(self, budget=1200, project_id='local-project', **options):
        return bridge.project_context(self.vault, self.state, project_id, self.project.name, budget=budget, **options)

    def worked_session(self, project=None):
        """The receipt session of one finished turn in this project."""
        project = project or self.project
        for event in ('SessionStart', 'Stop'):
            self.invoke(dict(self.payload, hook_event_name=event, event_id=event + project.name, cwd=str(project)),
                        cwd=project)
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['checkpoints']
        return next(gap['session'] for gap in gaps if gap['project'] == project.name)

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

    def test_project_context_is_off_by_default(self):
        (self.state / 'project-context.json').unlink()
        engine = SyncEngine(self.vault, self.state)
        self.task(engine, 'task-a', 'Task A')
        engine.sync()
        text = text_of(self.invoke())
        self.assertNotIn('Project context', text)
        self.assertNotIn('Task A', text)

    def test_project_context_on_injects_scoped_receipt_and_matching_due_tasks(self):
        session = self.worked_session()
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/out.md', 'Outcome', {'id': 'out', 'project': self.project.name})
        engine.receipt('rec-1', 'Sprint 12 completed with zero bugs.', ['notes/out.md'], 'codex', session=session)
        self.task(engine, 'deploy', 'Deploy v2', next_action='Run ansible')
        engine.sync()
        text = text_of(self.invoke(dict(self.payload, event_id='second-start')))
        self.assertIn('Project context (' + self.project.name + '):', text)
        self.assertIn('Son kayit: Sprint 12 completed with zero bugs.', text)
        self.assertIn('Tarihi gelen gorevler:', text)
        self.assertIn('- Deploy v2: Run ansible', text)

    def test_task_project_id_decides_before_the_display_name(self):
        engine = SyncEngine(self.vault, self.state)
        self.task(engine, 'local', 'local-canary', project_id='a' * 24)
        self.task(engine, 'foreign', 'foreign-canary', next_action='foreign-next', project_id='b' * 24)
        # A task without an id is matched by name, and no id is invented for it.
        self.task(engine, 'legacy', 'legacy-canary')
        self.assertNotIn('project_id:', (self.vault / 'tasks/legacy.md').read_text(encoding='utf-8'))
        engine.sync()
        text = self.context(project_id='a' * 24, today_iso='2026-09-02')
        self.assertIn('local-canary', text)
        self.assertIn('legacy-canary', text)
        self.assertNotIn('foreign', text)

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

    def test_different_cwd_receipts_do_not_leak_across_projects(self):
        other = self.root / 'Projects' / 'Other Project'
        other.mkdir()
        rows = [(project, self.worked_session(project), canary)
                for project, canary in ((self.project, 'ALPHA_PROJECT_CANARY'), (other, 'BETA_PROJECT_CANARY'))]
        engine = SyncEngine(self.vault, self.state)
        for project, session, canary in rows:
            source = f'notes/{canary}.md'
            engine.note_create(source, 'Outcome', {'id': canary, 'project': project.name})
            engine.receipt(canary, canary + ': completed.', [source], 'codex', session=session)
        engine.sync()
        for project, _, canary in rows:
            text = text_of(self.invoke(dict(self.payload, cwd=str(project), event_id='read'), cwd=project))
            self.assertEqual([name for _, _, name in rows if name in text], [canary])

    def test_other_projects_due_tasks_show_count_only_never_titles(self):
        engine = SyncEngine(self.vault, self.state)
        self.task(engine, 'my', 'Visible Local Task', next_action='Fix it')
        self.task(engine, 'other1', 'SECRET_TITLE_ONE', next_action='Secret action 1', project='Unrelated Project')
        self.task(engine, 'other2', 'SECRET_TITLE_TWO', next_action='Secret action 2', project='Different Project',
                  status='waiting', due_at='2026-09-02')
        engine.sync()
        text = text_of(self.invoke())
        self.assertIn('- Visible Local Task: Fix it', text)
        self.assertIn('(bu proje disinda 2 tarihi gelmis gorev)', text)
        self.assertNotIn('SECRET_TITLE', text)
        self.assertNotIn('Secret action', text)

    def test_private_records_never_enter_project_context(self):
        session = self.worked_session()
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/public.md', 'Outcome', {'id': 'public-out', 'project': self.project.name})
        engine.note_create('notes/secret.md', 'Private outcome', {'id': 'secret-out', 'project': self.project.name,
                                                                  'visibility': 'private'})
        engine.receipt('rec-old', 'OLDER_PUBLIC_RECEIPT', ['notes/public.md'], 'codex', session=session)
        engine.receipt('rec-priv', 'PRIVATE_RECEIPT_CANARY', ['notes/secret.md'], 'codex', session=session)
        self.task(engine, 'priv', 'PRIVATE_TASK_CANARY', next_action='Secret', visibility='private')
        self.task(engine, 'other_priv', 'Other', project='Elsewhere', visibility='private')
        engine.sync()
        text = text_of(self.invoke(dict(self.payload, event_id='read-priv')))
        self.assertNotIn('PRIVATE_RECEIPT_CANARY', text)
        self.assertNotIn('PRIVATE_TASK_CANARY', text)
        self.assertNotIn('bu proje disinda', text)
        # A receipt that cites a private source is skipped, not the whole block.
        self.assertIn('Son kayit: OLDER_PUBLIC_RECEIPT', text)

    def test_stale_superseded_and_untrusted_tasks_stay_out(self):
        engine = SyncEngine(self.vault, self.state)
        for name in ('stale', 'old', 'new', 'web'):
            self.task(engine, name, name.upper() + '_TASK')
        engine.note_create('notes/decision.md', 'Old task replaced', {'id': 'decision', 'project': self.project.name,
                                                                      'supersedes': ['old']})
        engine.sync()
        with engine.store._connect() as db:
            row = json.loads(db.execute("SELECT payload FROM records WHERE id='web'").fetchone()[0])
            db.execute("UPDATE records SET payload=? WHERE id='web'", (json.dumps(dict(row, trust='untrusted')),))
        with (self.vault / 'tasks/stale.md').open('a', encoding='utf-8') as handle:
            handle.write('edited after indexing\n')
        text = text_of(self.invoke())
        self.assertIn('- NEW_TASK', text)
        for canary in ('STALE_TASK', 'OLD_TASK', 'WEB_TASK'):
            self.assertNotIn(canary, text)

    def test_sensitive_folder_task_cannot_enter_external_project_context(self):
        for folder, fresh in (('🔐 Kasa', False), ('notes', True)):
            source = self.vault / folder / 'task.md'
            source.parent.mkdir()
            source.write_text('Task details', encoding='utf-8')
            record = {'source': f'{folder}/task.md', 'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
            with self.subTest(folder=folder):
                self.assertIs(bridge._fresh(self.vault, record), fresh)

    def test_project_context_failure_keeps_the_startup_instructions(self):
        baseline = text_of(self.invoke(dict(self.payload, event_id='before')))
        (self.state / 'memory.sqlite3').write_bytes(b'not a database')
        text = text_of(self.invoke(dict(self.payload, event_id='broken')))
        self.assertIn('receipt --harness codex', text)
        self.assertNotIn('Project context', text)
        self.assertEqual(without_hook_clock(text), without_hook_clock(baseline))
        (self.state / 'project-context.json').write_text('[true]', encoding='utf-8')
        self.assertFalse(bridge.read_project_context(self.state))

    def test_default_budget_keeps_due_tasks_next_to_a_long_receipt(self):
        session = self.worked_session()
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/long.md', 'Outcome', {'id': 'long-out', 'project': self.project.name})
        engine.receipt('rec-long', 'LONG_SUMMARY ' + 'word ' * 200, ['notes/long.md'], 'codex', session=session)
        self.task(engine, 'due', 'DUE_NEXT_TO_LONG')
        engine.sync()
        text = text_of(self.invoke(dict(self.payload, event_id='read-long')))
        self.assertLessEqual(len(text), 1500)
        self.assertIn('Son kayit: LONG_SUMMARY', text)
        self.assertIn('...', text)
        self.assertIn('- DUE_NEXT_TO_LONG', text)

    def test_budget_cap_drops_entries_cleanly_without_partial_cut(self):
        engine = SyncEngine(self.vault, self.state)
        for i in range(5):
            self.task(engine, f't{i}', f'TASK_{i}_TITLE_' + 'x' * 40, next_action=f'Action {i}')
        engine.sync()
        text = self.context(budget=150)
        self.assertLessEqual(len(text), 150)
        for line in text.splitlines()[2:]:
            self.assertTrue(line.startswith('- TASK_'))
            self.assertIn(': Action', line)

    def test_project_context_handles_legacy_schema_without_project_id_column(self):
        engine = SyncEngine(self.vault, self.state)
        self.task(engine, 'legacy_due', 'LEGACY_DUE_TASK')
        engine.sync()
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('DROP TABLE IF EXISTS receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, '
                       'PRIMARY KEY(harness,session))')
        text = self.context()
        self.assertIn('Project context (' + self.project.name + '):', text)
        self.assertIn('- LEGACY_DUE_TASK', text)


@unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
class OpenCodePluginTest(BridgeCase):
    def setUp(self):
        super().setUp()
        self.elsewhere = self.root / 'Other Projects' / 'İkinci'
        self.elsewhere.mkdir(parents=True)
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.root / 'Projects'], home=self.home)

    def drive(self, driver, *args, cwd=None):
        plugin = bridge.global_opencode_plugin_path(home=self.home)
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', driver, str(plugin),
                                 *map(str, args)], capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=cwd or self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_opencode_bridge_plugin_injects_only_for_allowed_projects(self):
        data = self.drive(OPENCODE_DRIVER, self.project, self.elsewhere)
        self.assertEqual(data['id'], 'beyin-v3-bridge')
        self.assertEqual(data['keys'], ['session.compaction', 'session.context', 'session.prompt'])
        self.assertIn('Beyin bridge active.', data['allowed'][0]['text'])
        self.assertIn('--harness opencode', data['allowed'][0]['text'])
        self.assertEqual(data['blocked'], [], 'Sessions outside the project roots get no bridge context')
        self.assertEqual(data['child'], [], 'Sub-agent sessions get no bridge context')
        hook.drain_queue(self.vault, self.state)
        done = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]
        self.assertEqual({e['harness'] for e in done}, {'opencode'})
        self.assertEqual({e['project'] for e in done}, {self.project.name},
                         'The session directory names the project, not the service directory')
        self.assertEqual(sorted(e['event'] for e in done), ['SessionEnd', 'SessionStart', 'Stop'])

    def test_opencode_bridge_plugin_without_a_session_folder_sends_nothing(self):
        # The service directory is inside a project root: falling back to it would bridge the session.
        self.assertEqual(self.drive(OPENCODE_NO_FOLDER_DRIVER, cwd=self.project), {'lost-1': [], 'lost-2': []})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'hook-done').exists() and any((self.state / 'hook-done').iterdir()))

    def test_opencode_bridge_scope_changes_apply_to_an_imported_plugin(self):
        narrowed = self.root / 'narrowed.json'
        narrowed.write_text(bridge.opencode_settings_content(self.vault, self.state, [self.elsewhere], bridge.EVENTS,
                                                             1500), encoding='utf-8')
        # a: installed root; b: same root after narrowing; c: the new root; d: after the settings are removed.
        settings = bridge.global_opencode_settings_path(home=self.home)
        self.assertEqual(self.drive(OPENCODE_RESCOPE_DRIVER, settings, narrowed, self.project, self.elsewhere),
                         {'a': 1, 'b': 0, 'c': 1, 'd': 0})
        self.assertEqual(sorted(event['project'] for event in self.queued()),
                         sorted([self.project.name, self.elsewhere.name]))


if __name__ == '__main__':
    unittest.main()
