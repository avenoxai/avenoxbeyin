"""Global boundary adapters exercised in isolated homes, never user hook settings."""
import contextlib
import io
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
import zipfile
from unittest.mock import patch
from v3_in_process import as_text, run_here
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


hardlinks = unittest.skipUnless(_supports_file_operation(lambda p: os.link(p, p.with_suffix('.link'))),
                                'hardlinks unavailable')


# Drives the generated global plugin the way OpenCode 2.x does: setup(ctx), prompt,
# request-time context, then the event stream. Prints one JSON line.
OPENCODE_HOOKS = r"""
import { pathToFileURL } from "node:url"
const hooks = {}
const register = (domain) => async (name, callback) => {
  hooks[`${domain}.${name}`] = callback
  return { dispose: async () => {} }
}
const openSession = async (sessionID, system = []) => {
  await hooks["session.prompt"]({ sessionID, messageID: "msg", prompt: { text: "hi", files: [] }, delivery: "steer" })
  const event = { sessionID, agent: "build", model: {}, system, messages: [], options: {}, tools: {} }
  await hooks["session.context"](event)
  return event.system
}
"""
OPENCODE_DRIVER = OPENCODE_HOOKS + r"""
const [plugin, project, elsewhere] = process.argv.slice(1)
const sessions = { "bridge-1": project, "bridge-out": elsewhere, "bridge-sub": project }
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
const definition = (await import(pathToFileURL(plugin).href)).default
const cleanup = await definition.setup(ctx)
const system = async (sessionID) => (await openSession(sessionID, [{ type: "text", text: "base" }])).slice(1)
const result = { id: definition?.id, keys: Object.keys(hooks).sort() }
result.allowed = await system("bridge-1")
await emit("session.execution.succeeded", "bridge-1")
result.blocked = await system("bridge-out")
result.child = await system("bridge-sub")
await emit("session.deleted", "bridge-1")
await cleanup()
console.log(JSON.stringify(result))
process.exit(0)
"""

# A 2.x instance whose session folder cannot be read: no location on the session or ctx.
# The service directory (the Node cwd here) must never stand in for it.
OPENCODE_NO_FOLDER_DRIVER = OPENCODE_HOOKS + r"""
const [plugin] = process.argv.slice(1)
const events = [{ type: "session.execution.succeeded", data: { sessionID: "lost-1" } },
                { type: "session.execution.succeeded", data: { sessionID: "lost-2" } }]
let finish
const done = new Promise((resolve) => { finish = resolve })
async function* subscribe() { yield* events; finish() }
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
const result = { "lost-1": await openSession("lost-1"), "lost-2": await openSession("lost-2") }
await done
await cleanup()
console.log(JSON.stringify(result))
process.exit(0)
"""

# One imported module, as in a running OpenCode service that never re-imports a changed
# plugin file: a reinstall with other roots and an uninstall must still apply to it.
OPENCODE_RESCOPE_DRIVER = OPENCODE_HOOKS + r"""
import { copyFileSync, unlinkSync } from "node:fs"
const [plugin, settings, narrowed, project, other] = process.argv.slice(1)
const folders = { "scope-a": project, "scope-b": project, "scope-c": other, "scope-d": other }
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
const open = async (id) => (await openSession(id)).length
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

# Every place of the plugin that sees a prompt or a tool, with an interpreter that only writes down what it is sent.
OPENCODE_PRIVACY_DRIVER = OPENCODE_HOOKS + r"""
import { readFileSync, writeFileSync } from "node:fs"
const [plugin, settings, python, recorder, sent, project] = process.argv.slice(1)
writeFileSync(settings, JSON.stringify({ managed_by: "beyin-v3-bridge", python, command: [recorder, sent] }))
const mod = await import(pathToFileURL(plugin).href)
const session = { id: "s", location: { directory: project }, directory: project }
const ctx = { session: { hook: register("session"), get: async () => session }, tool: { hook: register("tool") },
              event: { subscribe: async function* () {} } }
const cleanup = await mod.default.setup(ctx)
await openSession("two")
await openSession("two")
await hooks["tool.execute.after"]?.({ sessionID: "two", tool: "edit", status: "completed", input: { text: "hi" } })
await cleanup()
const old = await mod.BeyinV3({ client: { session: { get: async () => ({ data: session }) } } })
const parts = [{ type: "text", text: "hi" }]
await old["chat.message"]({ sessionID: "one" }, { parts })
await old["chat.message"]({ sessionID: "one" }, { parts })
await old["tool.execute.after"]?.({ sessionID: "one", tool: "edit", args: { text: "hi" } })
await old["experimental.session.compacting"]({ sessionID: "one" })
console.log(JSON.stringify(readFileSync(sent, "utf8").trim().split("\n").map(JSON.parse)))
process.exit(0)
"""


class BridgeFixture(unittest.TestCase):
    home_dir = 'home'
    vault_dir = 'Brain Space'

    def setUp(self):
        folder = self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))
        self.root = Path(folder).resolve()
        self.vault = self.root / self.vault_dir
        self.vault.mkdir(parents=True)
        self.state = self.root / 'state'
        self.project = self.root / 'Projects' / 'Örnek Space'; self.project.mkdir(parents=True)
        self.home = self.root / self.home_dir
        self.home.mkdir(parents=True)
        # A CLI child finds its client settings the way bridge.*_path(home=self.home) does: GitHub's
        # Ubuntu runner sets XDG_CONFIG_HOME, which would send an OpenCode install to the real ~/.config.
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / '.config'),
                        BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
            self.env.pop(key, None)
        self.payload = dict(hook_event_name='SessionStart', session_id='one-session', event_id='start',
                            cwd=str(self.project), prompt='TRANSCRIPT_CANARY')


class BridgeTest(BridgeFixture):
    def invoke(self, payload=None, extra=(), harness='codex', script=None, cwd=None):
        args = ['--vault', self.vault, '--state', self.state, '--harness', harness,
                '--project-root', self.project.parent, *extra]
        result = run_here(script or SCRIPTS / 'beyin_v3_bridge.py', args, cwd or self.project, self.env,
                          self.payload if payload is None else payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def queued(self):
        return [json.loads(p.read_bytes()) for p in (self.state / 'hook-queue').glob('*.json')]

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

    def test_parser_leaves_embedders_input_and_settings_untouched(self):
        codex = ['--harness', 'codex']
        cases = [[], ['--harness', 'invalid'], codex, [*codex, '--unknown'], [*codex, '--context-chars', 'bad'],
                 [*codex, '--event', 'bad'], [*codex, '--vault', str(self.vault), '--install'],
                 [*codex, '--print-config', '--install'], [*codex, '--install', '--uninstall'], ['--help']]
        before = snapshot(self.root)
        for args in cases:
            help_requested = args == ['--help']
            for offset in (0, 1):
                out, err = io.StringIO(), io.StringIO()
                with (self.subTest(args=args, offset=offset), io.TextIOWrapper(io.BytesIO(b'input'), 'ascii') as stream,
                      patch.object(sys, 'argv', ['bridge', *args]), patch.object(sys, 'stdin', stream),
                      contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                    stream.read(offset)
                    self.assertEqual(bridge.main() if offset else bridge.main(args), 0 if help_requested else 2)
                    self.assertEqual(stream.encoding, 'ascii')
                    self.assertEqual(stream.read(), 'input'[offset:])
                    self.assertIn('usage:', (out if help_requested else err).getvalue())
                    self.assertFalse((err if help_requested else out).getvalue())
                    self.assertEqual(snapshot(self.root), before)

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
            self.assertIn('note-create', text)
            self.assertNotIn('--project', text)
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
        self.assertIn('hookSpecificOutput', self.raw(bom_input))

    def test_receipt_gate_off_preserves_bridge_without_product_handoff(self):
        (self.vault / '.beyin-parts.json').write_text('{"parts":{"jobs/receipt-gate":"off"}}')
        text = self.invoke(harness='claude')['hookSpecificOutput']['additionalContext']
        self.assertIn('Beyin bridge active', text)
        self.assertNotIn('receipt --harness', text)
        self.create_cli_knowledge()
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.cli')))
        self.assertEqual(self.claude('Stop'), {})

    def claude(self, event, **fields):
        return self.invoke(dict(self.payload, hook_event_name=event, **fields), harness='claude')

    def test_without_prompt_hook_stop_blocks_even_in_context_mode(self):
        # Pre-#1581 installs never send prompts.
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        stop = self.claude('Stop')
        self.assertEqual(stop['decision'], 'block')
        for field in ('no receipt', '--event-id', '--ref', 'metadata', 'Öğrenilen:', 'Learned:'):
            self.assertIn(field, stop['reason'])

    def test_deferred_receipt_is_delivered_once_to_its_own_session(self):
        for mode in ('default', 'context'):
            with self.subTest(mode):
                if mode == 'context':
                    self.env['BEYIN_V3_RECEIPT_REMINDER'] = mode
                self.payload.update(session_id=mode, event_id=mode)
                self.invoke(harness='claude')
                self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
                self.create_cli_knowledge(mode)
                self.assertEqual(self.claude('Stop'), {})
                self.assertEqual(self.claude('UserPromptSubmit', session_id='other', prompt='Other work'), {})
                answer = self.claude('UserPromptSubmit', prompt='Back again')
                self.assertNotIn('decision', answer)
                self.assertIn('no receipt was written', answer['hookSpecificOutput']['additionalContext'])
                self.assertEqual(self.claude('UserPromptSubmit', prompt='Third task'), {})

    def test_prompt_hook_is_installed_only_when_asked_for(self):
        optional = [*bridge.EVENTS, 'UserPromptSubmit']
        self.install('claude')
        self.assertNotIn('UserPromptSubmit', self.installed_handlers('claude'))
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], optional, home=self.home)
        handlers = self.installed_handlers('claude')
        self.assertEqual(set(handlers), {*optional, 'PostToolUse'})
        for groups in handlers.values():  # a bridge from before the option still parses this command line
            self.assertNotIn('UserPromptSubmit', groups[0]['hooks'][0]['command'])
        self.install('claude')
        self.assertNotIn('UserPromptSubmit', self.installed_handlers('claude'))
        for harness, events in (('codex', ['UserPromptSubmit']), ('claude', ['SessionStart', 'UserPromptSubmit'])):
            with self.subTest(harness=harness), self.assertRaises(ValueError):
                bridge.selected_events(harness, events)

    def test_context_mode_defers_bridge_context_fill_reminder_to_the_next_prompt(self):
        from beyin_v3_context_fill import save_config
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        transcript = [{'role': 'assistant', 'usage': {'input_tokens': 160000}}]
        self.assertEqual(self.claude('Stop', transcript=transcript)['decision'], 'block')
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        for event, fields in (('PreCompact', dict(trigger='manual')), ('SessionStart', dict(source='compact')),
                              ('normal', {})):
            with self.subTest(event):
                self.payload['session_id'] = event
                self.assertEqual(self.claude('UserPromptSubmit', prompt='Next task'), {})
                self.assertEqual(self.claude('Stop', transcript=transcript), {})
                if fields:
                    self.claude(event, **fields)
                else:
                    answer = self.claude('UserPromptSubmit', prompt='More')
                    self.assertIn('160', answer['hookSpecificOutput']['additionalContext'])
                self.assertEqual(self.claude('UserPromptSubmit', prompt='Again'), {})

    def create_cli_knowledge(self, name='finding'):
        self.cli('note-create', '--file', '-', session=self.payload['session_id'],
                 request={'source': f'knowledge/concepts/{name}.md', 'text': '# Durable finding\n'})

    def test_real_cli_write_does_not_mark_another_project(self):
        self.invoke(harness='claude')
        self.create_cli_knowledge()
        other = self.root / 'Projects/other'
        other.mkdir()
        stop = dict(self.payload, hook_event_name='Stop', cwd=str(other))
        self.assertEqual(self.invoke(stop, harness='claude'), {})
        self.assertEqual(self.claude('Stop')['decision'], 'block')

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
                example, _ = json.JSONDecoder().raw_decode(text.split('note-create with stdin JSON ', 1)[1])
                if directory == self.project:
                    self.assertIn('--project', text)
                    self.assertEqual(example.get('metadata'), {'project': self.project.name})
                else:
                    self.assertNotIn('--project', text)
                    self.assertNotIn(chat.name, text)
                self.assertIn(str(self.vault / 'beyin.py'), text)
                self.assertIn('receipt --harness claude', text)
                self.assertLessEqual(len(text), 1500)

    def settings(self, harness):
        path = bridge.global_hook_path(harness, home=self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def installed_handlers(self, harness):
        """Bridge handler groups per event as the client reads them from its global settings."""
        data = json.loads(bridge.global_hook_path(harness, home=self.home).read_text(encoding='utf-8'))
        return {event: [group for group in groups
                        if any('beyin_v3_bridge.py' in bridge._decoded_command(h.get('command'))
                               for h in group.get('hooks', []))]
                for event, groups in data['hooks'].items()}

    def run_installed(self, groups, payload):
        return self.shell_hook(groups[0]['hooks'][0]['command'], payload, self.project)

    def shell_hook(self, command, payload, cwd=None):
        result = subprocess.run(command, shell=True, input=json.dumps(payload), capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=cwd or self.home, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def cli(self, *args, request=None, session='issue-500'):
        result = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                          self.project, dict(self.env, CLAUDE_CODE_SESSION_ID=session), request)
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
        roots = [self.root / 'Projects'] + [self.root / name for name in ('Work', 'Lab', 'Client')]
        for root in roots[1:]:
            root.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', roots,
                              ['SessionStart', 'Stop', 'PreCompact', 'SessionEnd'], home=self.home)
        handlers = self.installed_handlers('claude')
        self.assertEqual(set(handlers), {'SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'})
        self.assertEqual(handlers['PostToolUse'][0]['matcher'], bridge.EDIT_MATCHER)
        base = dict(session_id='issue-500', cwd=str(self.project), transcript_path=str(self.root / 'none.jsonl'))
        start = self.run_installed(handlers['SessionStart'], dict(base, hook_event_name='SessionStart', source='startup'))
        text = start['hookSpecificOutput']['additionalContext']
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
        self.assertEqual(self.claude('Stop')['decision'], 'block')
        self.assertEqual(self.claude('Stop'), {})

    def test_codex_apply_patch_opens_the_window_with_its_own_harness(self):
        patch_text = '*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** End Patch\n'
        edit = dict(self.payload, hook_event_name='PostToolUse', tool_name='apply_patch',
                    tool_input={'command': patch_text})
        self.assertEqual(self.invoke(edit), {})
        reason = self.invoke(dict(self.payload, hook_event_name='Stop'))['reason']
        self.assertIn('receipt --harness codex', reason)
        self.assertIn('note-create', reason)

    def test_a_codex_client_that_shows_only_the_last_message_is_known_outside_the_vault_too(self):
        # The bridge names the session after its project; the file Codex writes keeps the plain ID (#3938).
        for client, session, closing in (('Codex Desktop', 'pencere', 'end with your full answer'),
                                         ('codex_exec', 'tek-is', 'end with your full answer'),
                                         ('codex-tui', 'terminal', 'end with only "Tamam."'),
                                         ('Codex Desktop', 'yabanci', 'end with only "Tamam."')):
            with self.subTest(client=client, session=session):
                log = self.root / (session + '.jsonl')
                log.write_text(json.dumps({'type': 'session_meta', 'payload': {
                    'id': 'baska' if session == 'yabanci' else session, 'originator': client}}) + '\n', encoding='utf-8')
                own = dict(self.payload, session_id=session, transcript_path=str(log))
                self.invoke(dict(own, hook_event_name='PostToolUse', event_id=session, tool_name='apply_patch', tool_input={
                    'command': '*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** End Patch\n'}))
                self.assertIn(closing, self.invoke(dict(own, hook_event_name='Stop', event_id=session + '-stop'))['reason'])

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

    def test_reinstall_replaces_every_earlier_bridge_handler(self):
        target = self.settings('claude')
        custom = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'echo custom'}]}
        target.write_text(json.dumps({'hooks': {'PostToolUse': [custom]}}), encoding='utf-8')
        self.install('claude')
        self.assertEqual(set(self.installed_handlers('claude')),
                         {'SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'})
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], ['SessionStart'], home=self.home)
        hooks = json.loads(target.read_bytes())['hooks']
        self.assertEqual(set(hooks), {'PostToolUse', 'SessionStart'})
        self.assertEqual(hooks['PostToolUse'], [custom])
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(json.loads(target.read_bytes()), {'hooks': {'PostToolUse': [custom]}})

    def test_global_json_updates_preserve_symlink_and_custom_hooks(self):
        target = self.settings('claude')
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
        self.install('claude')
        self.assertTrue(target.is_symlink())
        self.assertEqual(os.readlink(target), link)
        self.assertNotEqual(json.loads(real.read_bytes()), original)
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertTrue(target.is_symlink())
        self.assertEqual(os.readlink(target), link)
        self.assertEqual(json.loads(real.read_bytes()), original)

    def test_global_json_update_refuses_a_symlink_retargeted_after_read(self):
        target = self.settings('claude')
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
                self.install('claude')
        self.assertEqual(original.read_bytes(), b'{"original": true}')
        self.assertEqual(other.read_bytes(), b'{"other": true}')
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_uninstall_gives_the_users_own_bytes_back(self):
        mine = '{"type": "command", "command": "echo benim"}'
        texts = {
            'four spaces': '{\n    "z": 1,\n    "hooks": {"Stop": [{"hooks": [%s]}]},\n    "a": "\\u015fifre"\n}' % mine,
            'CRLF and BOM': '\ufeff{\r\n\t"n": 1e3,\r\n\t"hooks": {"Stop": []}\r\n}\r\n',
        }
        for harness in ('claude', 'codex', 'antigravity'):
            target = self.settings(harness)
            self.install(harness)
            bridge.uninstall_bridge(harness, home=self.home)
            self.assertFalse(target.exists())
            for label, text in texts.items():
                with self.subTest(harness=harness, text=label):
                    raw = text.encode()
                    target.write_bytes(raw)
                    for _ in range(2):
                        self.assertEqual(self.install(harness)['status'], 'installed')
                    self.assertNotEqual(target.read_bytes(), raw)
                    if label == 'four spaces':
                        self.assertEqual(target.with_name(target.name + '.bak').read_bytes(), raw)
                        self.assertIn(b'echo benim', target.read_bytes())
                    bridge.uninstall_bridge(harness, home=self.home)
                    self.assertEqual(target.read_bytes(), raw)
                    # An edit made since wins over the backup.
                    self.install(harness)
                    data = json.loads(target.read_bytes())
                    data['n'] = True
                    target.write_text(json.dumps(data), encoding='utf-8')
                    bridge.uninstall_bridge(harness, home=self.home)
                    self.assertIs(json.loads(target.read_bytes())['n'], True)

    def test_uninstall_keeps_a_group_the_user_switched_off(self):
        target = self.settings('antigravity')
        target.write_text(json.dumps({'hooks': {'Stop': [{'type': 'command', 'command': 'echo benim'}]}}), encoding='utf-8')
        self.install('antigravity')
        data = json.loads(target.read_bytes())
        data['hooks']['enabled'] = False
        target.write_text(json.dumps(data), encoding='utf-8')
        bridge.uninstall_bridge('antigravity', home=self.home)
        self.assertIs(json.loads(target.read_bytes())['hooks']['enabled'], False)

    def test_uninstall_skips_a_backup_it_cannot_read(self):
        target = bridge.global_hook_path('claude', home=self.home)
        self.install('claude')
        target.with_name('settings.json.zz.bak').write_text('[' * 200000, encoding='utf-8')
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertFalse(target.exists())

    @hardlinks
    def test_uninstall_empties_every_link_of_a_file_it_made(self):
        target = bridge.global_hook_path('claude', home=self.home)
        self.install('claude')
        alias = target.with_suffix('.link')
        os.link(target, alias)
        bridge.uninstall_bridge('claude', home=self.home)
        self.assertEqual(json.loads(alias.read_bytes()), {})

    @hardlinks
    def test_global_json_updates_preserve_hardlinks(self):
        target = self.settings('claude')
        alias = target.with_suffix('.link')
        original = {'keep': 'Şifre'}
        target.write_text(json.dumps(original), encoding='utf-8')
        os.link(target, alias)
        inode = target.stat().st_ino
        for installing in (True, False):
            if installing:
                self.install('claude')
                self.assertIn('SessionStart', json.loads(alias.read_bytes())['hooks'])
            else:
                bridge.uninstall_bridge('claude', home=self.home)
                self.assertEqual(json.loads(alias.read_bytes()), original)
            self.assertEqual(target.stat().st_ino, inode)
            self.assertTrue(alias.samefile(target))

    @unittest.skipUnless(_supports_file_operation(lambda path: os.chown(path, path.stat().st_uid, path.stat().st_gid)),
                         'chown unavailable')
    def test_global_json_replacement_attempts_to_preserve_owner_and_group(self):
        target = self.settings('claude')
        target.write_bytes(b'{}')
        original = target.stat()
        with patch.object(os, 'chown', wraps=os.chown) as chown:
            self.install()
        self.assertIn((original.st_uid, original.st_gid), [call.args[1:] for call in chown.call_args_list])
        self.assertEqual((target.stat().st_uid, target.stat().st_gid), (original.st_uid, original.st_gid))

    def test_global_json_replacement_tolerates_unavailable_chown(self):
        target = self.settings('claude')
        target.write_bytes(b'{}')
        target.chmod(0o640)
        mode = stat.S_IMODE(target.stat().st_mode)
        for error in (AttributeError, PermissionError, OSError):
            with self.subTest(error=error), patch.object(os, 'chown', create=True, side_effect=error):
                self.install()
                self.assertIn('hooks', json.loads(target.read_bytes()))
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
                bridge.uninstall_bridge('claude', home=self.home)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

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
        subprocess.run(['/usr/bin/xattr', '-w', 'user.beyin_probe', 'marker', str(target)], env=self.env, check=True)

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

    @hardlinks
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

    @hardlinks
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

    def install(self, harness='claude', *args, **options):
        return bridge.install_bridge(self.vault, self.state, harness, [self.project], *args, home=self.home, **options)

    def test_multivault_bridge_ownership_and_replace(self):
        vault, state = self.root / 'other', self.root / 'other_state'
        vault.mkdir()
        state.mkdir()
        for client in ('claude', 'opencode'):
            with self.subTest(client):
                self.install(client)
                with self.assertRaises(ValueError):
                    bridge.install_bridge(vault, state, client, [self.project], home=self.home)
                removed = bridge.uninstall_bridge(client, state=state, home=self.home)
                self.assertEqual(removed['removed_count'], 0)
                self.assertEqual(bridge.bridge_owner(client, self.state, home=self.home)['state'], 'mine')
                result = bridge.install_bridge(vault, state, client, [self.project], home=self.home, replace=True)
                self.assertEqual(result['replaced_owner'], str(self.state))
                self.assertEqual(bridge.bridge_owner(client, state, home=self.home)['state'], 'mine')
                self.assertEqual(bridge.bridge_owner(client, self.state, home=self.home)['state'], 'other')

    def test_copied_vault_with_the_same_state_pin_needs_replace(self):
        # #765 for a copy: same state, but the bridge calls the original vault, which is still installed.
        self.state.mkdir()
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        copy = self.root / 'Brain Space copy'
        shutil.copytree(self.vault, copy)
        other_project = self.root / 'Projects' / 'Copy Space'; other_project.mkdir()

        def cli(script, *args):
            return as_text(run_here(script, ['--vault', copy, *args], self.project, self.env))

        engine = (ROOT / 'scripts/beyin_v3.py', '--state', str(self.state), 'bridge')
        for harness in ('claude', 'opencode'):
            with self.subTest(harness=harness):
                target = (bridge.global_opencode_settings_path(home=self.home) if harness == 'opencode'
                          else bridge.global_hook_path(harness, home=self.home))
                self.install(harness)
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
        self.cli('bridge', '--harness', 'claude', '--install', '--project-root', self.project)
        self.assertEqual(bridge.bridge_owner('claude', self.state, home=self.home)['vault'], str(self.vault))

    def standalone(self, *args, script=SCRIPTS / 'beyin_v3_bridge.py'):
        result = run_here(script, args, self.project, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_runtime_pin_and_home_expansion_for_config_and_uninstall(self):
        vault = self.home / 'Tilde Brain'
        vault.mkdir()
        state = self.home / 'bridge-state'
        state.mkdir()
        default = ['--vault', self.vault]
        common = ['--harness', 'claude']
        for args in (default, [*default, '--state', '~/bridge-state'], ['--vault', '~/Tilde Brain']):
            with self.subTest(args=args):
                actual = vault if args[-1] == '~/Tilde Brain' else self.vault
                pin = actual / '.beyin-runtime.json'
                selected = state if '--state' in args else self.state
                selected.mkdir(exist_ok=True)
                config = [*args, *common, '--project-root', self.project, '--print-config']
                reference = self.standalone('--vault', actual, '--state', selected, *common,
                                            '--project-root', self.project, '--print-config')
                pin.write_text(json.dumps({'state': str(self.state)}), encoding='utf-8-sig')
                self.assertEqual(self.standalone(*config)['hooks'], reference['hooks'])
                bridge.install_bridge(actual, selected, 'claude', [self.project], home=self.home)
                self.assertGreater(self.standalone(*args, *common, '--uninstall')['removed_count'], 0)
                self.assertEqual(bridge.bridge_owner('claude', selected, home=self.home)['state'], 'absent')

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

        foreign_pins = ['/home/foreign/.local/state/beyin-v3/0123456789abcdef']
        if os.name != 'nt':
            foreign_pins.append(r'E:\Beyin-State')
        for foreign in foreign_pins:
            pin.write_text(json.dumps({'state': foreign, 'schema': 1}), encoding='utf-8')
            self.standalone('bridge', *common, *project, '--install', script=self.vault / 'beyin.py')
            args = ['--vault', self.vault, *common]
            printed = self.standalone(*args, *project, '--print-config', script=direct)
            self.assertIn('SessionStart', printed['hooks'])
            self.assertEqual(printed['hooks'], json.loads(settings.read_bytes())['hooks'])
            removed = self.standalone(*args, '--uninstall', script=direct)
            self.assertGreater(removed['removed_count'], 0)
            self.assertEqual(json.loads(settings.read_bytes()), user_settings)

    def test_gemini_md_changed_during_the_write_is_kept_and_named(self):
        target = self.home / 'GEMINI.md'
        for linked in (False, True):
            with self.subTest(linked=linked):
                target.write_text('# mine\n', encoding='utf-8')
                if linked:
                    os.link(target, self.home / 'other.md')
                stamp = bridge._global_json_stamp

                def edit_after_stamp(current):
                    result = stamp(current)
                    if target.read_text(encoding='utf-8') == '# mine\n':
                        target.write_text('# mine, edited\n', encoding='utf-8')
                    return result

                with patch.object(bridge, '_global_json_stamp', side_effect=edit_after_stamp):
                    with self.assertRaisesRegex(OSError, 'GEMINI.md changed before write'):
                        bridge._write_gemini_md(target, 'new')
                self.assertEqual(target.read_text(encoding='utf-8'), '# mine, edited\n')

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
                        target.unlink()

    def test_mixed_and_unidentified_commands_are_never_overwritten(self):
        target = self.settings('codex')
        base = [sys.executable, str(bridge.__file__)]
        own = bridge.shell_command([*base, '--vault', str(self.vault), '--state', str(self.state)])
        peer = bridge.shell_command([*base, '--vault', str(self.root / 'peer'), '--state', str(self.root / 'state2')])
        for other, kind, replace in (('echo custom', 'unidentified', False), (peer, 'mixed', True),
                                     (bridge.shell_command(base), 'unidentified', True)):
            with self.subTest(command=other):
                cmd = dict(type='command', command=own, commandWindows=other)
                raw = json.dumps({'hooks': {'SessionStart': [{'hooks': [cmd]}]}}).encode()
                target.write_bytes(raw)
                self.assertEqual(bridge.bridge_owner('codex', self.state, home=self.home)['state'], kind)
                with self.assertRaisesRegex(ValueError, kind):
                    self.install('codex', replace=replace)
                self.assertEqual(bridge.uninstall_bridge('codex', self.home, state=self.state)['removed_count'], 0)
                self.assertEqual(target.read_bytes(), raw)

    def test_cli_print_config_keeps_the_selected_events(self):
        base = ['bridge', '--harness', 'claude', '--project-root', self.project, '--print-config']
        for extra, expected in (([], set(bridge.EVENTS) | {'PostToolUse'}),
                                (['--event', 'UserPromptSubmit'], set(bridge.EVENTS) | {'PostToolUse', 'UserPromptSubmit'}),
                                (['--event', 'SessionStart'], {'SessionStart'}),
                                (['--event', 'Stop'], {'Stop', 'PostToolUse'})):
            with self.subTest(extra=extra):
                self.assertEqual(set(self.cli(*base, *extra)['hooks']), expected)

    def test_bridge_reminders_name_the_cli_and_stay_bounded(self):
        self.state.mkdir()
        # In process, a reminder flag in the shell would turn the Stop reminder into None (#887).
        self.enterContext(clean_environ())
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

    def test_sensitive_folder_task_cannot_enter_external_project_context(self):
        for folder, allowed in (('🔐 Kasa', False), ('notes', True)):
            task = self.vault / folder / 'task.md'
            task.parent.mkdir()
            task.write_text('Task body', encoding='utf-8')
            record = dict(source=f'{folder}/task.md', source_sha256=hashlib.sha256(task.read_bytes()).hexdigest())
            self.assertEqual(bridge._fresh(self.vault, record), allowed)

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
        for flag in ('BEYIN_V3_INTERNAL', 'BEYIN_V3_SKIP'):
            self.env[flag] = '1'
            self.assertEqual(self.invoke(), {})
            del self.env[flag]
        (self.vault / '.beyin-preferences.json').write_text('{"auto_sync": false}')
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
            self.assertEqual(self.invoke(dict(self.payload, cwd=cwd)), {}, cwd)
        with patch.object(bridge.os, 'getcwd', side_effect=FileNotFoundError):
            self.assertEqual(bridge.origin({}, 'codex', self.vault), {})

    def test_origin_ignores_symlink_loop(self):
        left, right = self.root / 'loop-a', self.root / 'loop-b'
        try:
            left.symlink_to(right, target_is_directory=True)
            right.symlink_to(left, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(self.invoke(dict(self.payload, cwd=str(left))), {})

    def test_cwd_environment_and_process_fallback(self):
        payload = {k: v for k, v in self.payload.items() if k != 'cwd'}
        self.env['CLAUDE_PROJECT_DIR'] = str(self.project)
        self.assertIn('hookSpecificOutput', self.invoke(payload, harness='claude', cwd=self.home))
        self.assertIn('hookSpecificOutput', self.invoke(payload, harness='codex'))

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

    def agy(self, native, workspaces=None, cwd=None, **fields):
        # SessionStart and PostToolUse read hookEventName from stdin in the installed client.
        paths = [self.project] if workspaces is None else workspaces
        payload = dict(conversationId='agy-conversation', workspacePaths=list(map(str, paths)), hookEventName=native)
        if native == 'PreInvocation':
            payload['invocationNum'] = 0
        if native == 'Stop':
            payload.update(fullyIdle=True, continuationActive=False)
        if native == 'PostToolUse':
            payload.update(error='', toolCall={'name': 'write_file', 'args': {'Path': str(self.project / 'app.py')}})
        extra = ['--native-event', native] if native in ('PreInvocation', 'Stop') else []
        return self.invoke(dict(payload, **fields), extra=extra, harness='antigravity', cwd=cwd or self.home)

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
        other = self.project.parent / 'other'
        other.mkdir()
        for paths in ([], [self.vault], [self.project, self.vault], ['Projects/other'], [self.project, 'Projects/other'],
                      [self.project, str(other) + '\0bad']):
            with self.subTest(paths=paths):
                self.assertEqual(self.agy('PreInvocation', paths, cwd=self.root if 'Projects/other' in paths else self.project), {})
        self.assertEqual(self.invoke(dict(conversationId='agy-conversation', invocationNum=0),
                                     extra=['--native-event', 'PreInvocation'], harness='antigravity'), {})
        self.assertEqual(self.queued(), [])

    def test_antigravity_config_is_a_named_hook_whose_command_runs(self):
        config = self.invoke(extra=['--print-config'], harness='antigravity')
        self.assertEqual(list(config), ['beyin-v3-bridge'])
        self.assertEqual(set(config['beyin-v3-bridge']), {'SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'})
        payload = dict(conversationId='agy-config', invocationNum=0, workspacePaths=[str(self.project)])
        answer = self.shell_hook(config['beyin-v3-bridge']['PreInvocation'][0]['command'], payload)
        self.assertIn('Receipt session=', answer['injectSteps'][0]['ephemeralMessage'])
        narrowed = self.invoke(extra=['--print-config', '--event', 'SessionStart'], harness='antigravity')
        self.assertEqual(set(narrowed['beyin-v3-bridge']), {'SessionStart', 'PreInvocation'})
        with self.assertRaises(AssertionError):
            self.invoke(extra=['--print-config', '--event', 'SessionEnd'], harness='antigravity')

    def agy_config(self):
        return self.invoke(extra=['--print-config'], harness='antigravity')['beyin-v3-bridge']

    def test_antigravity_session_start_bootstraps_once_per_conversation(self):
        # Antigravity CLI 1.5.18: SessionStart runs once per conversation, PreInvocation's
        # invocationNum restarts at 0 on every user message (#903). The bootstrap is said once.
        config = self.agy_config()
        start_command = config['SessionStart'][0]['command']
        base = dict(conversationId='agy-once', workspacePaths=[str(self.project)], lastUserInput='first')
        start = self.shell_hook(start_command, dict(base, hookEventName='SessionStart'))
        self.assertIn('Receipt session=', start['injectSteps'][0]['ephemeralMessage'])
        turn = config['PreInvocation'][0]['command']
        for fields in ({'invocationNum': 0}, {'invocationNum': 1}, {'invocationNum': 0, 'lastUserInput': 'second'}):
            self.assertEqual(self.shell_hook(turn, dict(base, hookEventName='PreInvocation', **fields)), {})
        self.assertEqual([e['event'] for e in self.queued()], ['SessionStart'])
        # A client without SessionStart still gets the bootstrap from the first PreInvocation, once.
        legacy = dict(base, conversationId='agy-legacy', hookEventName='PreInvocation', invocationNum=0)
        self.assertIn('injectSteps', self.shell_hook(turn, legacy))
        self.assertEqual(self.shell_hook(turn, dict(legacy, lastUserInput='second')), {})

    def test_antigravity_marker_only_for_a_conversation_the_bridge_serves(self):
        markers = self.state / 'antigravity-sessions'
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        for native in ('SessionStart', 'PreInvocation'):
            self.assertEqual(self.agy(native, [elsewhere], lastUserInput='hi'), {})
            self.assertEqual(self.agy(native, no_memory=True, lastUserInput='hi'), {})
            self.env['BEYIN_V3_SKIP'] = '1'
            self.assertEqual(self.agy(native, lastUserInput='hi'), {})
            del self.env['BEYIN_V3_SKIP']
        self.assertFalse(markers.exists())
        self.assertEqual(self.queued(), [])
        self.assertIn('injectSteps', self.agy('PreInvocation', lastUserInput='hi'))
        self.assertEqual(len(list(markers.glob('*.json'))), 1)

    def test_antigravity_nested_agent_conversation_stays_silent_like_the_vault_adapter(self):
        # #885 nested agent with no user input.
        transcript = self.root / 'nested transcript.jsonl'
        transcript.write_bytes(b'{"step_index":0,"type":"PLANNER_RESPONSE"}\n')
        base = dict(lastUserInput='', transcriptPath=str(transcript))
        self.assertEqual(self.agy('SessionStart', **base), {})
        for steps in (0, 1):
            self.assertEqual(self.agy('PreInvocation', initialNumSteps=steps, **base), {})
        self.assertEqual(self.agy('Stop', initialNumSteps=1, executionNum=0, **base), {'decision': 'stop'})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'antigravity-sessions').exists())
        self.assertIn('injectSteps', self.agy('SessionStart', conversationId='human', **dict(base, lastUserInput='hi')))
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.agy('SessionStart', **base))

    def test_antigravity_bridge_large_transcript_filters_nonhuman_turn(self):
        transcript = self.root / 'bridge-large.jsonl'
        pad = 'x' * 8192
        count = hook.ANTIGRAVITY_TRANSCRIPT_LIMIT // len(pad) + 32
        for last in ('PLANNER_RESPONSE', 'USER_INPUT'):
            with transcript.open('w', encoding='utf-8', newline='\n') as out:
                print('{"step_index":0,"type":"USER_INPUT"}', file=out)
                for i in range(1, count):
                    print(json.dumps(dict(step_index=i, type='TOOL_OUTPUT', detail=pad)), file=out)
                print(json.dumps(dict(step_index=count, type=last)), file=out)
            reply = self.agy('PreInvocation', conversationId=last, transcriptPath=str(transcript),
                             initialNumSteps=count+1, lastUserInput='prompt')
            if last == 'PLANNER_RESPONSE':
                self.assertEqual(reply, {})
                self.assertEqual(self.queued(), [])
            else:
                self.assertIn('injectSteps', reply)

    def test_antigravity_post_tool_use_opens_the_receipt_window_and_stop_continues_once(self):
        # #903 (OzzWizard): PostToolUse under a matcher group answers {}; Stop asks once with
        # decision "continue" and honours continuationActive.
        config = self.agy_config()
        group, = config['PostToolUse']
        self.assertEqual(group['matcher'], bridge.ANTIGRAVITY_EDIT_MATCHER)
        edit = group['hooks'][0]['command']
        stop_command = config['Stop'][0]['command']
        base = dict(conversationId='agy-edit', workspacePaths=[str(self.project)], lastUserInput='edit it')
        target = str(self.project / 'app.py')
        tool = dict(base, hookEventName='PostToolUse', error='', toolCall={'name': 'read_file', 'args': {'Path': target}})
        stop = dict(base, hookEventName='Stop', fullyIdle=True, continuationActive=False)
        self.assertEqual(self.shell_hook(edit, tool), {})
        self.assertEqual(self.shell_hook(stop_command, stop), {'decision': 'stop'})
        self.assertEqual(self.shell_hook(edit, dict(tool, toolCall={'name': 'write_file', 'args': {'Path': target}})), {})
        self.assertEqual(self.shell_hook(stop_command, dict(stop, continuationActive=True)), {'decision': 'stop'})
        # Antigravity CLI 1.5.18 sent the continued Stop with continuationActive false, executionNum 1.
        self.assertEqual(self.shell_hook(stop_command, dict(stop, executionNum=1)), {'decision': 'stop'})
        reminder = self.shell_hook(stop_command, dict(stop, executionNum=0))
        self.assertEqual(reminder['decision'], 'continue')
        self.assertIn('note-create', reminder['reason'])
        self.assertIn('--harness antigravity', reminder['reason'])
        self.assertEqual(self.shell_hook(stop_command, stop), {'decision': 'stop'})

    def test_antigravity_subagent_edit_is_asked_of_the_main_conversation(self):
        child = dict(rootConversationId='main', conversationId='child', lastUserInput='edit it')
        for event in ('SessionStart', 'PreInvocation', 'PostToolUse'):
            self.assertEqual(self.agy(event, **child), {})
        self.assertEqual(self.agy('Stop', **child), {'decision': 'stop'})
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.agy('Stop', **dict(child, conversationId='main'))['decision'], 'continue')

    def test_antigravity_kaydetme_closes_the_receipt_reminder(self):
        for name, native, prompts, decision in (('open', False, ['[kaydetme] fix'], 'stop'),
                                                ('native', True, ['[kaydetme] fix'], 'stop'),
                                                ('later', True, ['fix', '[nosave] go on'], 'stop'),
                                                ('plain', True, ['fix', 'go on'], 'continue')):
            with self.subTest(name=name):
                if native:
                    self.agy('SessionStart', conversationId=name, lastUserInput=prompts[0])
                for number, prompt in enumerate(prompts):
                    answer = self.agy('PreInvocation', conversationId=name, lastUserInput=prompt)
                    self.assertEqual('injectSteps' in answer, not native and number == 0)
                self.agy('PostToolUse', conversationId=name)
                self.assertEqual(self.agy('Stop', conversationId=name, lastUserInput=prompts[-1])['decision'], decision)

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
        reasons = ('USER_CANCELED', 'ERROR', 'MAX_INVOCATIONS', 'MAX_FORCED_INVOCATIONS',
                   'MAX_TOKEN_BUDGET_EXCEEDED', 'TERMINAL_STEP_TYPE', 'TERMINAL_CUSTOM_HOOK', 'INJECTED_RESPONSE')
        base = dict(lastUserInput='edit it')
        self.assertEqual(self.agy('PostToolUse', **base), {})
        folder = self.state / 'receipt-reminders'
        edited, = folder.glob('*.edited')
        self.assertEqual(self.queued(), [])
        cases = [dict(terminationReason=r, error='') for r in reasons]
        for fields in [*cases, dict(terminationReason='NO_TOOL_CALL', error='model failure'), dict(error='tool failure')]:
            with self.subTest(fields):
                self.assertEqual(self.agy('Stop', executionNum=0, **base, **fields), {'decision': 'stop'})
                self.assertTrue(edited.exists())
                self.assertFalse(edited.with_suffix('.done').exists())
                self.assertEqual(self.queued(), [])
        normal = self.agy('Stop', **base, executionNum=0, terminationReason='NO_TOOL_CALL', error='')
        self.assertEqual(normal['decision'], 'continue')

    def test_antigravity_bridge_stop_fires_context_fill_and_resets_after_checkpoint(self):
        self.state.mkdir()
        (self.state / 'context-fill.json').write_text(
            '{"enabled":true,"first_threshold":150000,"repeat_threshold":75000}', encoding='utf-8')
        transcript = self.root / 'agy-bridge-fill.jsonl'

        def turn(step, prompt, tokens, cached):
            with transcript.open('a', encoding='utf-8') as out:
                print(json.dumps(dict(step_index=step, source='USER_EXPLICIT', type='USER_INPUT', content=prompt)), file=out)
                print(json.dumps(dict(step_index=step+1, source='MODEL', type='PLANNER_RESPONSE',
                                      input_tokens=tokens, cache_read_tokens=cached)), file=out)
            return dict(lastUserInput=prompt, transcriptPath=str(transcript))

        def reminder(base, total):
            answer = self.agy('Stop', executionNum=0, **base)
            self.assertEqual(answer['decision'], 'continue')
            self.assertIn(total, answer['reason'])
            self.assertIn('150.000', answer['reason'])

        first = turn(0, 'work', 10000, 160000)
        self.assertIn('injectSteps', self.agy('SessionStart', **first))
        # #937 and #943. Idle and normal ends only.
        for fields in (dict(fullyIdle=False), dict(executionNum=1), dict(terminationReason='USER_CANCELED'),
                       dict(error='model failed')):
            self.assertEqual(self.agy('Stop', **first, **dict({'executionNum': 0}, **fields)), {'decision': 'stop'})
        reminder(first, '170.000')
        self.assertEqual(self.agy('Stop', executionNum=0, **first), {'decision': 'stop'})
        with transcript.open('a', encoding='utf-8') as out:
            print('{"step_index":40,"source":"SYSTEM","type":"CHECKPOINT","status":"DONE"}', file=out)
        self.assertEqual(self.agy('Stop', executionNum=0, **turn(41, 'after 1', 5000, 20000)), {'decision': 'stop'})
        second = turn(43, 'after 2', 10000, 150000)
        opt_out = dict(second, lastUserInput='[kaydetme] after 2')
        self.assertEqual(self.agy('Stop', executionNum=0, **opt_out), {'decision': 'stop'})
        reminder(second, '160.000')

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
            self.shell_hook(local['PreInvocation'][0]['command'],
                            dict(fields, conversationId=conversation, invocationNum=0), hook_folder)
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
            answer = self.run_installed(config['hooks']['SessionStart'], self.payload)
            text = answer['hookSpecificOutput']['additionalContext']
            self.assertIn('Receipt session=', text)
            self.assertIn('- INSTALLED_ACTIVE', text)
            self.assertIn('- INSTALLED_WAITING', text)
            self.assertNotIn('INSTALLED_BLOCKED', text)
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertFalse((self.home / '.claude/settings.json').exists())

    def session(self, project):
        bridge.save_project_context(self.state, True)
        for event in ('SessionStart', 'Stop'):
            payload = dict(self.payload, cwd=str(project), hook_event_name=event, event_id=project.name + event)
            self.invoke(payload, cwd=project)
        hook.drain_queue(self.vault, self.state)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_bytes())['checkpoints']
        return next(g['session'] for g in gaps if g['project'] == project.name)

    def test_due_tasks_are_opt_in_and_other_projects_show_counts_only(self):
        self.write_manual_context_task('Local', next_action='Fix it')
        for status in ('active', 'waiting'):
            self.write_manual_context_task('OTHER_TITLE_' + status, status=status,
                                           next_action='OTHER_ACTION', project=status)
        SyncEngine(self.vault, self.state).sync()
        before = self.invoke()['hookSpecificOutput']['additionalContext']
        self.assertNotIn('Project context', before)
        self.assertNotIn('Fix it', before)
        bridge.save_project_context(self.state, True)
        text = self.invoke(dict(self.payload, event_id='read'))['hookSpecificOutput']['additionalContext']
        self.assertIn('Local: Fix it', text)
        self.assertIn('bu proje disinda 2', text)
        self.assertNotIn('OTHER_', text)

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
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name, today_iso=today)
        self.assertIn('Legacy task', text)
        self.assertNotIn('Ordinary note', text)

    def test_project_context_names_a_due_task_by_its_heading_or_file(self):
        for name in ('fatura-kes', 'kargo-iadesi'):
            self.write_manual_context_task(name, title=None)
        note = self.vault / 'tasks/fatura-kes.md'
        with note.open('a', encoding='utf-8') as stream:
            stream.write('```sh\n# not a title\n```\n# Faturayı kes\n\nMüşteriye gönder.\n')
        SyncEngine(self.vault, self.state).sync()
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name, today_iso='2026-09-02')
        self.assertEqual(text.splitlines()[-2:], ['- Faturayı kes', '- kargo-iadesi'])

    def test_project_context_matches_decomposed_turkish_dotted_i_project_name(self):
        import beyin_v3_kapi as kapi
        lowered = 'İzmir'.lower()
        self.assertEqual(lowered, 'i\u0307zmir')
        self.assertEqual(kapi._name_key('İzmir'), kapi._name_key(lowered))
        self.write_manual_context_task('Izmir task', project=lowered)
        SyncEngine(self.vault, self.state).sync()
        text = bridge.project_context(self.vault, self.state, 'izmir-id', 'İzmir', today_iso='2026-09-02')
        self.assertIn('Izmir task', text)
        self.assertNotIn('bu proje disinda', text)

    def test_project_context_status_words_match_vault_due_tasks(self):
        shown = ['active', 'waiting', 'inbox', 'Active', 'WAITING - tedarikci', '  inbox  ', 'INBOX',
                 'İnbox', 'I\u0307nbox', 'aktif', 'Bekliyor', 'BEKLEMEDE - tedarikçi', 'Açık', 'ac\u0327ık']
        hidden = ['engelli', 'pasif', 'blocked', 'done', 'Done - shipped', 'İptal', 'Tamamlandı', 'resolved',
                  'archived', 'custom', 'inactive', 'activeish', '', None]
        for i, status in enumerate(shown + hidden):
            self.write_manual_context_task('STATUS_CANARY_%02d' % i, status=status)
        SyncEngine(self.vault, self.state).sync()
        before = snapshot(self.root)
        text = bridge.project_context(self.vault, self.state, 'local-project', self.project.name, today_iso='2026-09-02')
        for i, status in enumerate(shown + hidden):
            self.assertEqual(('STATUS_CANARY_%02d' % i) in text, i < len(shown), status)
        self.assertEqual(snapshot(self.root), before, 'project context remains read-only')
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
        engine.note_create('notes/decision.md', 'Old task replaced', {'id': 'decision', 'supersedes': ['OLD_CANARY']})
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
        self.assertNotIn('project_id:', (self.vault / 'tasks/legacy.md').read_text(encoding='utf-8'))
        text = bridge.project_context(self.vault, self.state, 'a' * 24,
                                      self.project.name, today_iso='2026-09-02')
        self.assertIn('legacy-canary', text)

    def test_different_cwd_receipts_do_not_leak_across_projects(self):
        other = self.project.parent / 'Other Project'
        other.mkdir()
        projects = {self.project: 'ALPHA_CANARY', other: 'BETA_CANARY'}
        engine = SyncEngine(self.vault, self.state)
        for project, name in projects.items():
            session = self.session(project)
            path = f'notes/{name}.md'
            engine.note_create(path, 'Outcome', dict(id=name, project=project.name))
            engine.receipt('rec-' + name, name, [path], 'codex', session=session)
        engine.sync()
        for project, name in projects.items():
            start = self.invoke(dict(self.payload, cwd=str(project), event_id='read-' + name), cwd=project)
            text = start['hookSpecificOutput']['additionalContext']
            self.assertEqual([key for key in projects.values() if key in text], [name])

    def test_private_records_never_enter_project_context(self):
        session = self.session(self.project)
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/public.md', 'Outcome', {'id': 'public-out', 'project': self.project.name})
        engine.note_create('notes/secret.md', 'Private outcome', {'id': 'secret-out', 'project': self.project.name, 'visibility': 'private'})
        engine.receipt('rec-old', 'OLDER_PUBLIC_RECEIPT', ['notes/public.md'], 'codex', session=session)
        engine.receipt('rec-priv', 'PRIVATE_RECEIPT_CANARY', ['notes/secret.md'], 'codex', session=session)
        self.write_manual_context_task('PRIVATE_TASK_CANARY', visibility='private', next_action='Hidden action')
        self.write_manual_context_task('Other', visibility='private', project='Elsewhere')
        engine.sync()
        text = self.invoke(dict(self.payload, event_id='read-priv'))['hookSpecificOutput']['additionalContext']
        self.assertNotIn('PRIVATE_RECEIPT_CANARY', text)
        self.assertNotIn('PRIVATE_TASK_CANARY', text)
        self.assertNotIn('bu proje disinda', text)
        # A receipt that cites a private source is skipped, not the whole block.
        self.assertIn('Son kayit: OLDER_PUBLIC_RECEIPT', text)

    def test_project_context_masks_task_secrets_when_the_filter_is_on(self):
        bridge.save_project_context(self.state, True)
        (self.vault / '.beyin-preferences.json').write_text('{"secret_filter": true}', encoding='utf-8')
        key = 'sk-ant-api03-' + 'Ab3dE5fG7h' * 4
        self.write_manual_context_task('panel', title='Panel ' + key, next_action='Log in with ' + key)
        SyncEngine(self.vault, self.state).sync()
        text = self.invoke()['hookSpecificOutput']['additionalContext']
        self.assertIn('- Panel [REDACTED]: Log in with [REDACTED]', text)
        self.assertNotIn(key[:20], text)

    def test_project_context_masks_receipt_secrets_and_fails_closed(self):
        session = self.session(self.project)
        engine = SyncEngine(self.vault, self.state)
        key = 'sk-ant-api03-' + 'Ab3dE5fG7h' * 4
        custom = 'KASA-OZEL-SIR-9988'
        engine.note_create('notes/public.md', 'Outcome', {'id': 'pub-secret', 'project': self.project.name})
        engine.receipt('rec-secret', f'Deployed with {key} and {custom}', ['notes/public.md'], 'codex', session=session)
        engine.sync()
        prefs = self.vault / '.beyin-preferences.json'
        patterns = self.state / 'secret-patterns.txt'
        # Negative control: with secret_filter off, the receipt summary stays intact.
        prefs.write_text('{"secret_filter": false}', encoding='utf-8')
        off = self.invoke(dict(self.payload, event_id='rec-off'))['hookSpecificOutput']['additionalContext']
        self.assertIn(key, off)
        self.assertIn(custom, off)
        # With secret_filter on, built-in secrets and custom secret-patterns.txt literals are masked.
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        patterns.write_text(custom + '\n', encoding='utf-8')
        masked = self.invoke(dict(self.payload, event_id='rec-on'))['hookSpecificOutput']['additionalContext']
        self.assertIn('Son kayit: Deployed with [REDACTED] and [REDACTED]', masked)
        self.assertNotIn(key[:20], masked)
        self.assertNotIn(custom, masked)
        # Damaged secret-patterns.txt or preferences fails closed rather than exposing unscreened summary.
        patterns.write_text('abc\n', encoding='utf-8')
        damaged_patterns = self.invoke(dict(self.payload, event_id='rec-dmg-pat'))['hookSpecificOutput']['additionalContext']
        self.assertNotIn(key[:20], damaged_patterns)
        self.assertNotIn('Son kayit:', damaged_patterns)
        patterns.unlink()
        import sqlite3
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            project_id = db.execute('SELECT project_id FROM receipt_checkpoints WHERE session=?', (session,)).fetchone()[0]
        self.assertIn('Son kayit:', bridge.project_context(self.vault, self.state, project_id, self.project.name))
        prefs.write_text('{broken', encoding='utf-8')
        unread = bridge.project_context(self.vault, self.state, project_id, self.project.name)
        self.assertIn('Son kayit: Deployed with [REDACTED]', unread)
        self.assertNotIn(key[:20], unread)
        damaged_prefs = json.dumps(self.invoke(dict(self.payload, event_id='rec-dmg-pref')))
        self.assertNotIn(key[:20], damaged_prefs)
        self.assertNotIn('Son kayit:', damaged_prefs)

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
        session = self.session(self.project)
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/long.md', 'Outcome', {'id': 'long-out', 'project': self.project.name})
        engine.receipt('rec-long', 'LONG_SUMMARY ' + 'word ' * 200, ['notes/long.md'], 'codex', session=session)
        self.write_manual_context_task('DUE_NEXT_TO_LONG')
        engine.sync()
        text = self.invoke(dict(self.payload, event_id='read-long'))['hookSpecificOutput']['additionalContext']
        self.assertLessEqual(len(text), 1500)
        self.assertIn('Son kayit: LONG_SUMMARY', text)
        self.assertIn('...', text)
        self.assertIn('- DUE_NEXT_TO_LONG', text)

    def test_budget_cap_drops_entries_cleanly_without_partial_cut(self):
        engine = SyncEngine(self.vault, self.state)
        for i in range(15):
            self.write_manual_context_task(f't_{i:02d}', title=f'TASK_{i:02d}_TITLE_' + 'x' * 40, next_action=f'Action {i}')
        engine.sync()
        ctx = bridge.project_context(self.vault, self.state, 'test-id', self.project.name, budget=150)
        self.assertLessEqual(len(ctx), 150)
        lines = ctx.splitlines()
        for line in lines[2:]:
            self.assertTrue(line.startswith('- TASK_'))
            self.assertIn(': Action', line)

    def test_project_context_handles_legacy_schema_without_project_id_column(self):
        engine = SyncEngine(self.vault, self.state)
        self.write_manual_context_task('LEGACY_DUE_TASK')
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
        folder = self.home / '.gemini/config'
        folder.mkdir(parents=True)
        hooks, rules = folder / 'hooks.json', folder / 'GEMINI.md'
        custom = {'PreInvocation': [{'type': 'command', 'command': 'echo custom'}]}
        hooks.write_bytes(json.dumps({'custom-hook': custom}).encode())
        rules.write_bytes(b'# Existing Instructions\nKeep this rule safe.\n')
        before = {path: path.read_bytes() for path in (hooks, rules)}
        self.assertEqual(self.install('antigravity')['status'], 'installed')
        data = json.loads(hooks.read_bytes())
        self.assertIn('beyin-v3-bridge', data)
        self.assertEqual(data['custom-hook'], custom)
        installed = rules.read_text(encoding='utf-8')
        self.assertIn(bridge.gemini_md_content(), installed)
        self.assertIn('Keep this rule safe.', installed)
        self.install('antigravity')
        self.assertEqual(rules.read_text(encoding='utf-8'), installed)
        for path, raw in before.items():
            self.assertEqual([bak.read_bytes() for bak in folder.glob(path.name + '*.bak')], [raw])
        self.assertGreaterEqual(bridge.uninstall_bridge('antigravity', home=self.home)['removed_count'], 1)
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_install_rejects_invalid_global_settings_without_replacing_them(self):
        for harness in ('claude', 'codex', 'antigravity'):
            target = self.settings(harness)
            for raw in (b'{invalid', b'[]', b'{"hooks": []}', b'{"hooks": {"SessionStart": {}}}'):
                if harness == 'antigravity' and b'hooks' in raw:
                    continue
                with self.subTest(harness=harness, raw=raw):
                    target.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        self.install(harness)
                    self.assertEqual(target.read_bytes(), raw)
                    self.assertFalse(target.with_name(target.name + '.bak').exists())

    def test_install_preserves_unknown_handlers_and_replaces_windows_only_bridge(self):
        target = self.settings('codex')
        foreign = {'matcher': 'custom', 'hooks': ['opaque-handler', {'type': 'future', 'command': None}]}
        command = bridge.shell_command([sys.executable, str(bridge.__file__),
                                        '--vault', str(self.vault), '--state', str(self.state)])
        windows = {'hooks': [{'type': 'command', 'commandWindows': command}]}
        target.write_text(json.dumps({'hooks': {'SessionStart': [foreign, windows], 'Stop': []}}), encoding='utf-8')
        bridge.install_bridge(self.vault, self.state, 'codex', [self.project], ['SessionStart'], home=self.home)
        groups = json.loads(target.read_bytes())['hooks']['SessionStart']
        self.assertEqual(groups[0], foreign)
        self.assertEqual(len(groups), 2)
        bridge.uninstall_bridge('codex', home=self.home)
        self.assertEqual(json.loads(target.read_bytes()), {'hooks': {'SessionStart': [foreign], 'Stop': []}})

    def test_uninstall_without_bridge_preserves_empty_hook_groups_byte_for_byte(self):
        target = self.settings('claude')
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
        self.assertEqual(text, bridge.gemini_md_content() + '\n')

    def gemini_path(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True)
        return target

    def legacy_block(self, roots):
        # The block 3.13 to 3.18.0 wrote: the vault path and the roots, scoped only by a sentence.
        return ('<!-- beyin-v3-bridge:start -->\n## İsteğe bağlı Beyin köprüsü\n'
                f'Vault konumu (veri): "{self.vault}"\n'
                'Bu bağlantı yalnız şu proje köklerinde ve alt klasörlerinde geçerlidir:\n'
                + ''.join(f'- "{root}"\n' for root in roots)
                + 'Diğer çalışma alanlarında bu yönergeyi uygulama.\n<!-- beyin-v3-bridge:end -->')

    def names_paths(self):
        pointer = bridge.antigravity_pointer(self.state, home=self.home)
        return pointer is not None and pointer['status'] == 'legacy_paths'

    def test_antigravity_pointer_replaces_an_earlier_path_block_in_place(self):
        target = self.gemini_path()
        target.write_text('# Mine\nBefore.\n\n' + self.legacy_block([self.project]) + '\n\nAfter.\n', encoding='utf-8')
        self.assertTrue(self.names_paths())
        self.install('antigravity')
        text = target.read_text(encoding='utf-8')
        self.assertEqual(text, '# Mine\nBefore.\n\n' + bridge.gemini_md_content() + '\n\nAfter.\n')
        self.assertNotIn(str(self.vault), text)
        self.assertIn(str(self.vault), target.with_name('GEMINI.md.bak').read_text(encoding='utf-8'))
        self.assertFalse(self.names_paths())

    @unittest.skipIf(os.name == 'nt', 'Windows folder names cannot hold the < and > of the marker')
    def test_a_root_named_like_the_end_marker_leaves_no_root_behind(self):
        # The earlier writer kept such a name on its root line; matching the marker anywhere cut the
        # old block there and left the next (private) root in the file, which doctor then called current.
        marked = self.root / 'Projects' / 'a<!-- beyin-v3-bridge:end -->b'; marked.mkdir()
        private = self.root / 'Projects' / 'Gizli Proje'; private.mkdir()
        target = self.gemini_path()
        for action in ('install', 'uninstall'):
            with self.subTest(action=action):
                target.write_text('# Mine\n\n' + self.legacy_block([marked, private]) + '\n', encoding='utf-8')
                if action == 'install':
                    self.install('antigravity')
                    self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n\n' + bridge.gemini_md_content() + '\n')
                else:
                    bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
                    self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n')
                self.assertFalse(self.names_paths())

    def test_only_an_earlier_writers_vault_line_counts_as_a_path_block(self):
        target = self.gemini_path()
        edited = bridge.gemini_md_content().replace('köprüsü\n', 'köprüsü \n', 1)
        first = ('<!-- beyin-v3-bridge:start -->\n## İkinci Beyin & Global Hafıza Bağlantısı\n'
                 f'Vault konumu: `{self.vault}`\n<!-- beyin-v3-bridge:end -->')
        for text, expected in ((edited, False), (bridge.gemini_md_content(), False),
                               ('Vault konumu (veri): "x"\n', False), (first, True),
                               (self.legacy_block([self.project]), True)):
            with self.subTest(text=text[:70]):
                target.write_text('# Mine\n\n' + text + '\n', encoding='utf-8')
                self.assertIs(self.names_paths(), expected)

    def test_gemini_md_keeps_the_users_bom_and_line_endings(self):
        target = self.gemini_path()
        for bom in ('', '\ufeff'):
            for eol in ('\n', '\r\n'):
                with self.subTest(bom=bool(bom), eol=repr(eol)):
                    def raw(text):
                        return (bom + text.replace('\n', eol)).encode('utf-8')
                    legacy = raw(self.legacy_block([self.project]) + '\n\n# Mine\nKeep.\n')
                    target.write_bytes(legacy)
                    self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'legacy_paths')
                    for _ in range(2):
                        self.install('antigravity')
                        self.assertEqual(target.read_bytes(), raw(bridge.gemini_md_content() + '\n\n# Mine\nKeep.\n'))
                    bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
                    self.assertEqual(target.read_bytes(), raw('# Mine\nKeep.\n'))
                    self.install('antigravity')
                    self.assertEqual(target.read_bytes(), raw('# Mine\nKeep.\n\n' + bridge.gemini_md_content() + '\n'))
        original = '\r\n# Kurallarım\r\n\r\nTürkçe yaz.'.encode()
        target.write_bytes(original)
        self.install('antigravity')
        self.assertNotEqual(target.read_bytes(), original)
        bridge.uninstall_bridge('antigravity', home=self.home)
        self.assertEqual(target.read_bytes(), original)

    @unittest.skipIf(os.name == 'nt', 'Windows folder names cannot hold the < and > of the marker')
    def test_an_old_install_run_twice_with_a_marker_root_is_left_for_manual_cleanup(self):
        # The earlier writer, run twice: its marker-anywhere match duplicated the block's tail, so a
        # private root sits above a second standalone end marker. Which lines are ours is unclear.
        marked = self.root / 'Projects' / 'a<!-- beyin-v3-bridge:end -->b'; marked.mkdir()
        private = self.root / 'Projects' / 'Gizli Proje'; private.mkdir()
        target = self.gemini_path()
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
        done = self.install('antigravity')
        self.assertEqual(done['gemini_md_manual_cleanup'], str(target))
        self.assertEqual(target.read_bytes(), before)
        done = bridge.uninstall_bridge('antigravity', home=self.home, state=self.state)
        self.assertEqual(done['gemini_md_manual_cleanup'], str(target))
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO required')
    def test_doctor_never_opens_a_special_file_but_follows_a_symlink_to_markdown(self):
        target = self.gemini_path()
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
        target = self.gemini_path()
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

    def test_cli_install_and_uninstall_require_a_binding(self):
        args = ['--harness', 'antigravity']
        result = self.standalone(*args, '--vault', self.vault, '--state', self.state,
                                 '--project-root', self.project, '--install')
        self.assertEqual(result['status'], 'installed')
        unbound = run_here(SCRIPTS / 'beyin_v3_bridge.py', [*args, '--uninstall'], self.project, self.env)
        self.assertNotEqual(unbound.returncode, 0)
        self.assertIn(b'--state', unbound.stderr)
        self.assertEqual(self.standalone(*args, '--state', self.state, '--uninstall')['status'], 'uninstalled')

    def test_standalone_bridge_serializes_and_reads_windows_hook_commands(self):
        import runpy
        from types import SimpleNamespace
        from v3_in_process import fresh_runtime
        script = self.root / 'standalone_bridge.py'
        shutil.copyfile(SCRIPTS / 'beyin_v3_bridge.py', script)
        paths = ["C:/Program Files/Python/python.exe", "C:/O'Brien ‘notlar’ ‚ek‛/beyin_v3_bridge.py"]
        with fresh_runtime(self.root, self.env, self.root):
            isolated = runpy.run_path(str(script))
            serialize = isolated['shell_command']
            serialize.__globals__['os'] = SimpleNamespace(name='nt', environ={})
            command = serialize(paths)
            self.assertIn('-EncodedCommand ', command)
            self.assertEqual(isolated['hook_arguments'](command), paths)

    def test_bridge_print_config_cli_and_human_mode(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        for args, client, key, event in ((['--human'], 'claude', 'hooks', 'SessionStart'),
                                         ([], 'antigravity', 'beyin-v3-bridge', 'PreInvocation')):
            config = self.standalone(*args, 'bridge', '--harness', client, '--project-root', self.project,
                                     '--print-config', script=self.vault / 'beyin.py')
            self.assertIn(event, config[key])

    def test_bridge_install_and_uninstall_opencode_global_plugin(self):
        folder = self.home / '.config/opencode'
        target, settings = folder / 'plugins/beyin-v3-bridge.js', folder / 'beyin-v3-bridge.json'
        self.assertEqual(self.install('opencode')['hook_file'], str(target))
        text = target.read_text(encoding='utf-8')
        self.assertIn(bridge.OPENCODE_MARKER, text)
        # The module is the same for every install; paths and roots live in the settings file.
        self.assertEqual(text, bridge.opencode_plugin())
        self.assertNotIn(str(self.vault), text)
        data = json.loads(settings.read_bytes())
        self.assertEqual(data['managed_by'], 'beyin-v3-bridge')
        self.assertEqual(data['python'], sys.executable)
        command = data['command']
        self.assertEqual(Path(command[0]).name, 'beyin_v3_bridge.py')
        for key, value in (('--vault', self.vault), ('--state', self.state),
                           ('--harness', 'opencode'), ('--project-root', self.project)):
            self.assertEqual(command[command.index(key) + 1], str(value))
        self.install('opencode')
        self.assertFalse(list(folder.rglob('*.bak')))
        edit = target.read_bytes() + b'\n// local edit\n'
        target.write_bytes(edit)
        self.install('opencode')
        self.assertEqual(target.with_name(target.name + '.bak').read_bytes(), edit)
        self.assertEqual(target.read_text(encoding='utf-8'), text)

        # Other roots change only the settings, with a backup of the previous ones.
        other = self.root / 'Projects' / 'Other'; other.mkdir()
        bridge.install_bridge(self.vault, self.state, 'opencode', [other], home=self.home)
        self.assertEqual(target.read_text(encoding='utf-8'), text)
        self.assertIn(str(other.resolve()), json.loads(settings.read_bytes())['command'])
        self.assertTrue(settings.with_name(settings.name + '.bak').is_file())

        for path, raw, other, removals in ((target, b'export default {}\n', settings, 1),
                                           (settings, b'{"user": true}\n', target, 0)):
            path.write_bytes(raw)
            before = snapshot(folder)
            with self.assertRaises(ValueError):
                self.install('opencode')
            self.assertEqual(snapshot(folder), before)
            self.assertEqual(bridge.uninstall_bridge('opencode', home=self.home)['removed_count'], removals)
            self.assertEqual(path.read_bytes(), raw)
            self.assertFalse(other.exists())
            path.unlink()
        self.install('opencode')
        self.assertEqual(bridge.uninstall_bridge('opencode', home=self.home)['removed_count'], 2)
        self.assertFalse(target.exists())
        self.assertFalse(settings.exists())

    def run_plugin(self, program, *args, cwd=None):
        if not shutil.which('node'):
            self.skipTest('node required to execute OpenCode plugin')
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.project.parent], home=self.home)
        target = bridge.global_opencode_plugin_path(home=self.home)
        result = subprocess.run([shutil.which('node'), '--input-type=module', '-e', program, target, *args],
                                capture_output=True, env=self.env, cwd=cwd or self.root, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_opencode_bridge_plugin_injects_only_for_allowed_projects(self):
        elsewhere = self.root / 'Elsewhere'
        elsewhere.mkdir()
        data = self.run_plugin(OPENCODE_DRIVER, self.project, elsewhere)
        self.assertEqual(data['id'], 'beyin-v3-bridge')
        self.assertEqual(data['keys'], ['session.compaction', 'session.context', 'session.prompt'])
        self.assertIn('Beyin bridge active.', data['allowed'][0]['text'])  # bootstrap text of #500 (PR #505)
        self.assertIn('--harness opencode', data['allowed'][0]['text'])
        self.assertEqual(data['blocked'], [], 'Sessions outside the project roots get no bridge context')
        self.assertEqual(data['child'], [], 'Sub-agent sessions get no bridge context')

        hook.drain_queue(self.vault, self.state)
        done = [json.loads(p.read_bytes()) for p in (self.state / 'hook-done').glob('*.json')]
        self.assertEqual({e['harness'] for e in done}, {'opencode'})
        self.assertEqual({e['project'] for e in done}, {self.project.name},
                         'The session directory names the project, not the service directory')
        self.assertEqual(sorted(e['event'] for e in done), ['SessionEnd', 'SessionStart', 'Stop'])

    def test_opencode_bridge_plugin_never_sends_a_prompt_or_a_tool(self):
        recorder, sent = self.root / 'recorder.py', self.root / 'sent.jsonl'
        recorder.write_text('import sys\nopen(sys.argv[1], "ab").write(sys.stdin.buffer.read() + b"\\n")\n', encoding='utf-8')
        rows = self.run_plugin(OPENCODE_PRIVACY_DRIVER, bridge.global_opencode_settings_path(home=self.home),
                               sys.executable, recorder, sent, self.project)
        self.assertEqual(rows, [dict(hook_event_name=event, session_id=session, cwd=str(self.project))
                                for session, event in (('two', 'SessionStart'), ('two', 'SessionEnd'),
                                                       ('one', 'SessionStart'), ('one', 'PreCompact'))])

    def test_opencode_bridge_plugin_without_a_session_folder_sends_nothing(self):
        data = self.run_plugin(OPENCODE_NO_FOLDER_DRIVER, cwd=self.project)
        self.assertEqual(data, {'lost-1': [], 'lost-2': []})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'hook-done').exists() and any((self.state / 'hook-done').iterdir()))

    def test_opencode_bridge_scope_changes_apply_to_an_imported_plugin(self):
        settings = bridge.global_opencode_settings_path(home=self.home)
        other = self.root / 'Other Projects' / 'İkinci'; other.mkdir(parents=True)
        narrowed = self.root / 'narrowed.json'
        narrowed.write_text(bridge.opencode_settings_content(self.vault.resolve(), self.state.resolve(),
                                                             [other.resolve()], bridge.EVENTS, 1500), encoding='utf-8')
        data = self.run_plugin(OPENCODE_RESCOPE_DRIVER, settings, narrowed, self.project, other)
        self.assertEqual(data, {'a': 1, 'b': 0, 'c': 1, 'd': 0})
        self.assertEqual(sorted(event['project'] for event in self.queued()), sorted([self.project.name, other.name]))


class WindowsOwnerMetadataTest(unittest.TestCase):
    """An elevated process may own settings.json; the staged copy is owned by this user (#1092)."""

    def test_replacement_refuses_combined_descriptor_change(self):
        # #1174. Partial reads can label the cause, never authorize a replacement.
        for changed, reason in (((7,), 'different primary group.*SetGroup'),
                                ((7, 5), 'different access metadata'), ((7, 5, 6, 1), 'different access metadata')):
            def descriptor(path, parts):
                return path.encode() if parts in changed else b'same'
            with (self.subTest(changed=changed),
                  patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
                  self.assertRaisesRegex(OSError, reason)):
                bridge._check_windows_replacement_metadata('source', 'staged')

    def test_owner_refusal_identifies_the_file_and_suggests_the_right_account(self):
        path = r'C:\Vault\Last-Session.md'
        sid = 'S-1-5-21-1-2-3-1002'
        for user, target in ((r'PC\alice', r'PC\alice'), (sid, '*' + sid), (None, '<user>')):
            owners = {path: r'BUILTIN\Administrators', 'staged': user}
            def descriptor(name, parts):
                return name.encode() if parts & 1 else b'same'
            with (self.subTest(user=user), patch.object(bridge, '_windows_owner_name', side_effect=owners.get),
                  patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
                  self.assertRaisesRegex(OSError, 'different owner') as ctx):
                bridge._check_windows_replacement_metadata(path, 'staged')
            if user:
                self.assertIn(owners[path], str(ctx.exception))
            self.assertIn(f'icacls "{path}" /setowner "{target}"', str(ctx.exception))
            self.assertNotIn('None', str(ctx.exception))

    def test_copy_windows_security_metadata_skips_write_when_all_match(self):
        import ctypes

        with (patch.object(bridge, '_windows_security_descriptor', return_value=b'same'),
              patch.object(ctypes, 'WinDLL', create=True,
                           side_effect=AssertionError('SetFileSecurityW must not run when metadata matches'))):
            bridge._copy_windows_security_metadata('source', 'staged')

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
            # Leave the descriptor's control bits clear before the synthetic fields.
            return bytes(4) + b'|'.join(state[str(path)][part] for part in components if parts & part)

        def get_file_security(path, parts, buffer, length, needed):
            raw = descriptor(path.value, parts)
            needed._obj.value = len(raw)
            if buffer is None:
                return 0
            buffer.raw = raw
            return 1

        def set_file_security(path, parts, value):
            if parts & 0x01 and not owner_assignable:
                return 0  # ERROR_INVALID_OWNER: this token cannot assign the note's owner.
            self.assertEqual(value, descriptor('source', parts))
            state[path].update({part: state['source'][part] for part in components if parts & part})
            return 1

        with (patch.object(ctypes, 'WinDLL', create=True) as dll,
              patch.object(ctypes, 'get_last_error', create=True, return_value=38)):  # ERROR_HANDLE_EOF
            api = dll.return_value
            api.GetFileSecurityW.side_effect = get_file_security
            api.SetFileSecurityW.side_effect = set_file_security
            api.GetSecurityDescriptorOwner.side_effect = OSError
            api.FindFirstStreamW.return_value = ctypes.c_void_p(-1).value
            bridge._copy_windows_security_metadata('source', 'staged')
            bridge._check_windows_replacement_metadata('source', 'staged')
        return state

    def test_a_refused_owner_copy_still_fails_closed(self):
        # Another account or a deny-only group: Windows refuses the owner, the group and DACL are
        # still copied, and the gate refuses the replacement because only the owner differs.
        with self.assertRaisesRegex(OSError, 'different owner.*icacls.*<user>'):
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
