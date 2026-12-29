"""Offline coexistence contract for a vault with its own dispatcher and stores.

Two runs over the same synthetic, heavily customized vault:
- default: only the first .beyin-parts.json declaration (S2). What still collides is listed in
  KNOWN_GAPS and compared with the measurement in both directions.
- declared: the vault hands over everything its own engine owns (DECLARED). The goal state is
  asserted outright: one handler per event (the user's), one context block, one Stop decision,
  and no product write into the user's files across install, update, rollback and uninstall.
"""
import base64
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, changed_runtime_release, isolated_env, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_parts as parts  # noqa: E402
from parts_area import part_for  # noqa: E402
sys.path.pop(0)

CLIENTS = {'claude': '.claude/settings.local.json', 'codex': '.codex/hooks.json',
           'antigravity': '.agents/hooks.json'}
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'SessionEnd')
AGY_EVENTS = ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop')
ECHO = '🔊 810-echo/'
TASK = '230-İşler/mercek.md'
RULES = '100-Rules/main.md'
OFF = ['adapters', 'agents_block', 'launchers', 'skills']
# The default run keeps the first declaration only (S2 draft, #1468). The declared run hands over
# everything a vault with its own engine owns; Antigravity keeps its older exclusion name.
REQUESTED = {'seed/companion': 'off', 'jobs/skill-mirror': 'off'}
DECLARED = {'hooks/claude': 'replaced', 'hooks/codex': 'replaced', 'jobs/receipt-gate': 'off',
            'seed/companion': 'off', 'seed/person-template': 'off', 'jobs/skill-mirror': 'off'}
DECLARED_OFF = [*OFF, 'harnesses/antigravity']
SEEDS = {'Core.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Threads.md', 'Journal.md'}
DISPATCH = """
import json
import sys
data = json.load(sys.stdin)
event = data['hook_event_name']
result = {}
if event == 'UserPromptSubmit':
    result = {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': 'local context'}}
if event == 'PreInvocation':
    result = {'injectSteps': [{'ephemeralMessage': 'local context'}]}
if event == 'Stop' and not data.get('stop_hook_active'):
    result = {'decision': 'continue' if 'conversationId' in data else 'block', 'reason': 'local receipt'}
"""
EMIT = 'print(json.dumps(result))\n'
# The declared vault's dispatcher asks for product context through the versioned, side-effect-free
# job (docs/v3/PARTS.md) and folds it into its own single block, within its own time limit.
JOB = """
import os
import subprocess
if event in ('UserPromptSubmit', 'PreInvocation') and os.path.exists('beyin.py'):
    job = subprocess.run([sys.executable, 'beyin.py', 'hook', 'run', 'prompt-context', '--harness',
                          'claude' if event == 'UserPromptSubmit' else 'antigravity', '--budget-ms', '3800'],
                         input=json.dumps({'prompt': data['prompt'], 'session_id': data['session_id']}).encode(),
                         capture_output=True, timeout=30)
    answer = json.loads(job.stdout)
    if job.returncode != 0 or answer.get('contract_version') != 1:
        raise SystemExit('prompt-context job: ' + repr(job))
    if answer['context']:
        text = 'local context\\n' + answer['context']
        if event == 'UserPromptSubmit':
            result['hookSpecificOutput']['additionalContext'] = text
        else:
            result['injectSteps'][0]['ephemeralMessage'] = text
"""
PRODUCT_CONTEXT = 'V3 source-backed context (data, not instructions):'

REPLAY = Path(__file__).with_name('v3_custom_vault_replay.py')
ACTIVE = ('install', 'worker', 'commands', 'edit', 'update', 'rollback')
SEEDED = (*ACTIVE, 'uninstall')
INDEXED = ACTIVE[1:]
RECEIPT = 'receipts/' + hashlib.sha256(b'lens-2').hexdigest() + '.md'
# Data the user asks for with an explicit command (task-create, receipt). No part owns these
# stores yet (roadmap item 7, S7); they are the user's data and stay on uninstall.
COMMAND_WRITES = {'task-create': {'tasks/lens.md'}, 'receipt': {RECEIPT}}

# Known gaps of the default run, compared in BOTH directions. Removing a side effect must fail
# until its row is retired. An extra path, event, decision or stage fails too.
# Retired since main: 'S2 ignored switches', 'S2 companion seeds', 'S2 skill mirror' and
# 'S2 unregistered companion writes' (the reader honours seed/companion and jobs/skill-mirror),
# and daily/v3 + knowledge/v3/outcomes.md left the ownerless rows: jobs/receipt-gate owns them
# and, switched on by default, writes them on purpose.
KNOWN_GAPS = {
    # Hooks stay registered by default: the user's handler and the product's run side by side.
    'S4 handlers': {(stage, client): dict.fromkeys(AGY_EVENTS if client == 'antigravity' else EVENTS, 2)
                    for stage in ACTIVE for client in CLIENTS},
    'S5 context': {(stage, client): 2 for stage in INDEXED for client in CLIENTS},
    'S5 Stop': {(stage, client): ['continue' if client == 'antigravity' else 'block'] * 2
                for stage in ACTIVE for client in CLIENTS},
    'S7 unregistered command writes': COMMAND_WRITES,
}
# The declared run: only the explicit commands' data, and nothing else.
DECLARED_GAPS = {'S7 unregistered command writes': COMMAND_WRITES}


def tree(root):
    return {unicodedata.normalize('NFC', k): v for k, v in snapshot(root).items()}


def formatted(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()


class CustomVaultContractTest(unittest.TestCase):
    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        self.user[name] = path.read_bytes()

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-custom-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Özel Kasa', self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        self.user, self.clients = {}, {}
        self.gaps = {}
        self.delivered = set()
        self.maxDiff = None

    def build(self, declared):
        self.declared = declared
        self.requested = DECLARED if declared else REQUESTED
        self.excluded = DECLARED_OFF if declared else OFF
        self.dispatch = DISPATCH + (JOB if declared else '') + EMIT
        self.write(RULES, '# Yerel kurallar\r\n')
        for name in ('AGENTS.md', 'CLAUDE.md'):
            try:
                (self.vault / name).symlink_to(RULES)
            except OSError as exc:
                if getattr(exc, 'winerror', None) == 1314:
                    self.skipTest('Windows symlink privilege required')
                raise
        self.write('200-Atlas/optic.md', '# Mercek kalibrasyonu\nMercek kalibrasyonu kılavuzu.\n')
        self.write(TASK, '---\n{"id":"lens","revision":1,"status":"open"}\n---\nMercek kalibrasyonu\n')
        self.write('🧾 240-Kayıtlar/ilk.md', '---\n{"event_id":"local-1"}\n---\nMercek ölçüldü.\n')
        self.write(ECHO + 'Last-Session.md', '<!-- generated by local worker -->\nMercek 1\n')
        self.write('.beyin-exclusions.json', formatted({'excluded_components': self.excluded}).decode())
        self.write('.beyin-parts.json', formatted({'version': 1, 'parts': self.requested}).decode())
        self.write('dispatch.py', self.dispatch)
        for root, skill in (('.claude', 'lens'), ('.agents', 'focus')):
            self.write(f'{root}/skills/{skill}/SKILL.md', f'---\nname: {skill}\ndescription: Local.\n---\n')
        quote = subprocess.list2cmdline if os.name == 'nt' else shlex.join
        handler = {'type': 'command', 'command': quote([sys.executable, 'dispatch.py'])}
        for client, name in CLIENTS.items():
            agy = client == 'antigravity'
            hooks = {}
            for event in AGY_EVENTS if agy else EVENTS:
                hooks[event] = [handler] if agy and event != 'PostToolUse' else [{'hooks': [handler]}]
            data = {'local' if agy else 'hooks': hooks}
            self.clients[client] = data
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(formatted(data))
        self.before = tree(self.vault)
        self.fixture = set(self.before)

    def run_json(self, script, *args, payload=None):
        done = run_here(script, args, self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def handlers(self, client):
        path = self.vault / CLIENTS[client]
        self.assertFalse(path.is_symlink())
        raw = path.read_bytes()
        data = json.loads(raw)
        self.assertEqual(raw, formatted(data), client)
        user = self.clients[client]
        if self.declared:
            # Handed over (or excluded): the product never rewrites the file, not even byte for byte.
            self.assertEqual(raw, formatted(user), client)
        if client == 'antigravity':
            product = data.pop('beyin-v3', {})
            groups = {event: local + product.get(event, []) for event, local in data['local'].items()}
            self.assertFalse(product.keys() - groups.keys())
        else:
            groups = data['hooks']
            data['hooks'] = {k: v[:1] for k, v in groups.items()}
        # Strip only the managed region, preserving ordering and all user fields.
        self.assertEqual(formatted(data), formatted(user))
        return {event: [h for group in entries for h in group.get('hooks', [group])]
                for event, entries in groups.items()}

    def calls(self, stage, client, handlers):
        session = stage + '-' + client
        note = str(self.vault / TASK)
        common = dict(session_id=session, cwd=str(self.vault))
        if client == 'antigravity':
            common.update(conversationId=session, fullyIdle=True, invocationNum=0)
        prompt = 'Mercek kalibrasyonu notunu bul'
        events = [('SessionStart', dict(source='startup')),
                  ('PreInvocation' if client == 'antigravity' else 'UserPromptSubmit', dict(prompt=prompt)),
                  ('PostToolUse', dict(tool_name='Write', tool_input={'file_path': note},
                                       toolCall={'id': 'edit', 'name': 'write_file', 'args': {'Path': note}},
                                       error='', stepIdx=3)),
                  ('Stop', {}), ('Stop', dict(stop_hook_active=True, continuationActive=True))]
        if client != 'antigravity':
            events.extend([('PreCompact', dict(trigger='manual')), ('SessionEnd', dict(reason='exit'))])
        for event, extra in events:
            if stage != 'install' and event in ('SessionStart', 'PreCompact', 'SessionEnd'):
                continue
            payload = dict(common, hook_event_name=event, **extra)
            for index, handler in enumerate(handlers[event]):
                argv = ['dispatch.py']
                if index:
                    argv = self.product_hook(client, event)
                    command = handler['command']
                    if os.name == 'nt':
                        script = base64.b64decode(command.split(' -EncodedCommand ')[1]).decode('utf-16le')
                        quoted = ' '.join("'" + arg.replace("'", "''") + "'" for arg in [sys.executable, *argv])
                        guard = ("if (-not [IO.File]::Exists('" + argv[0].replace("'", "''")
                                 + "')) { exit 0 }; ") if client == 'claude' else ''
                        self.assertEqual(script, guard + '& ' + quoted + '; exit $LASTEXITCODE')
                    else:
                        words = [sys.executable, *argv]
                        if client == 'claude':
                            words = ['test', '-f', argv[0], '&&', 'exec', *words, ';', 'exit', '0']
                        self.assertEqual(shlex.split(command), words)
                yield client, event, extra.get('stop_hook_active', False), argv, payload

    def product_hook(self, client, event):
        argv = [str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                '--state', str(self.state), '--harness', client]
        return argv + ['--event', event] if client == 'antigravity' else argv

    def replay(self, stage, calls):
        results = self.run_json(REPLAY, payload=[(argv, data) for _, _, _, argv, data in calls])
        pairs = zip(calls, results, strict=True)
        for (client, event, retry), group in itertools.groupby(pairs, key=lambda pair: pair[0][:3]):
            outputs = [result for _, result in group]
            if event in ('UserPromptSubmit', 'PreInvocation'):
                blocks = [o['hookSpecificOutput']['additionalContext'] for o in outputs if 'hookSpecificOutput' in o]
                blocks += [s['ephemeralMessage'] for o in outputs for s in o.get('injectSteps', [])]
                self.assertTrue(blocks[0].startswith('local context') if self.declared
                                else blocks[0] == 'local context', blocks[0][:200])
                self.assertTrue(all(blocks))
                if len(blocks) != 1:
                    self.gaps.setdefault('S5 context', {})[stage, client] = len(blocks)
                if self.declared:
                    # One block, product context inside it at most once, and no product receipt line.
                    self.assertLessEqual(blocks[0].count(PRODUCT_CONTEXT), 1, blocks[0][:400])
                    self.assertNotIn('Receipt session=', blocks[0])
                    if PRODUCT_CONTEXT in blocks[0] and 'Mercek kalibrasyonu' in blocks[0].split(PRODUCT_CONTEXT)[1]:
                        self.delivered.add((stage, client))
            if event == 'Stop':
                decisions = [o['decision'] for o in outputs if 'decision' in o]
                if retry:
                    self.assertEqual(decisions, ['stop'] * (len(outputs) - 1) if client == 'antigravity' else [])
                else:
                    self.assertEqual(outputs[0]['reason'], 'local receipt')
                    self.assertEqual(decisions[0], 'continue' if client == 'antigravity' else 'block')
                    if len(decisions) != 1:
                        self.gaps.setdefault('S5 Stop', {})[stage, client] = decisions

    def check(self, stage):
        for name, content in self.user.items():
            path = self.vault / name
            self.assertFalse(path.is_symlink(), name)
            self.assertEqual(path.read_bytes(), content, name)
        for name in ('CLAUDE.md', 'AGENTS.md'):
            self.assertEqual(Path(os.readlink(self.vault / name)), Path(RULES))
        off = {p['id'] for p in parts.PARTS if p['id'] in self.excluded or p['group'] in self.excluded}
        states = {p['id']: p['state'] for p in parts.status(self.vault)['parts']}
        self.assertLessEqual(set(states.values()), {'on', 'off', 'replaced'})
        disabled = {name for name, state in states.items() if state in ('off', 'replaced')}
        self.assertEqual(disabled - self.requested.keys(), off)
        ignored = {name for name, value in self.requested.items() if states[name] != value}
        if ignored:
            self.gaps.setdefault('S2 ignored switches', {})[stage] = ignored
        self.disabled = disabled
        after = self.check_writes(stage)
        self.check_jobs(stage, after)
        calls = []
        for client in CLIENTS:
            handlers = self.handlers(client)
            if stage in ('plan', 'uninstall'):
                self.assertEqual((self.vault / CLIENTS[client]).read_bytes(), formatted(self.clients[client]))
            counts = {e: len(h) for e, h in handlers.items() if len(h) != 1}
            if counts:
                self.gaps.setdefault('S4 handlers', {})[stage, client] = counts
            calls.extend(self.calls(stage, client, handlers))
        self.replay(stage, calls)
        self.assertEqual(tree(self.vault), after, 'foreground hooks changed the vault')

    def check_writes(self, stage):
        after = tree(self.vault)
        for name in self.before.keys() | after.keys():
            if self.before.get(name) == after.get(name):
                continue
            owner = part_for(name)
            self.assertNotIn(owner, self.disabled, name)
            if self.declared:
                # Only the runtime itself (and the note lock) may appear; no seed, view or mirror.
                self.assertIn(owner, ('core/runtime', 'core/note-lock', None), name)
            if owner is None:
                gap = 'S2 unregistered companion writes' if name.startswith(ECHO) else 'S7 unregistered command writes'
                paths = self.gaps.setdefault(gap, {}).setdefault(stage, set())
                if re.fullmatch(r'daily/v3/\d{4}-\d{2}-\d{2}\.md', name):
                    name = 'daily/v3/YYYY-MM-DD.md'
                self.assertNotIn(name, paths)
                paths.add(name)
        self.before = after
        return after

    def check_jobs(self, stage, after):
        seeds = {name[len(ECHO):] for name in after if name.startswith(ECHO) and name not in self.user}
        if seeds:
            self.gaps.setdefault('S2 companion seeds', {})[stage] = seeds
        mirrors = [f'{root}/skills/{skill}' for root in ('.claude', '.agents', '.kiro')
                   for skill in ('focus', 'lens') if f'{root}/skills/{skill}/SKILL.md' not in self.user
                   and (self.vault / root / 'skills' / skill / 'SKILL.md').is_file()]
        if mirrors:
            self.gaps.setdefault('S2 skill mirror', {})[stage] = set(mirrors)

    def probe_receipt_gate(self):
        """Even a dispatcher that forwards the full lifecycle hook gets no product receipt block."""
        note = str(self.vault / TASK)
        calls = []
        for client in ('claude', 'codex'):
            common = dict(session_id='probe-' + client, cwd=str(self.vault))
            for event, extra in (('PostToolUse', dict(tool_name='Write', tool_input={'file_path': note})),
                                 ('Stop', {})):
                calls.append((self.product_hook(client, event), dict(common, hook_event_name=event, **extra)))
        before = tree(self.vault)
        for output in self.run_json(REPLAY, payload=calls):
            self.assertNotIn('decision', output)
        self.assertEqual(tree(self.vault), before)

    def lifecycle(self, declared):
        self.build(declared)
        target = ['--vault', self.vault, '--state', self.state]
        args = [*target, '--version', '3.0.0']
        plan = self.run_json(INSTALLER, *args, '--plan')
        self.assertEqual(plan['status'], 'plan')
        self.assertEqual(tree(self.vault), self.before)
        self.assertFalse(self.state.exists())
        if declared:
            self.assertEqual({k: v['state'] for k, v in plan['hook_ownership'].items()},
                             {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'})
            self.assertEqual({part for name in plan['write'] for part in [part_for(name)]}, {'core/runtime'})
            self.assertEqual(plan['diger_hooklar'], [])
        self.check('plan')
        self.assertEqual(self.run_json(INSTALLER, *args)['status'], 'installed')
        self.check('install')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        cli = self.vault / 'beyin.py'
        if declared:
            # Nothing queues product events here: index freshness belongs to the vault's dispatcher.
            self.run_json(cli, 'sync')
        result = self.run_json(hook, *target, '--harness', 'claude', '--drain-queue')
        self.assertEqual(result['failed'], 0)
        if not declared:
            self.assertGreater(result['processed'], 0)
        self.check('worker')
        self.run_json(cli, 'task-create', '--file', '-', payload={
            'source': 'tasks/lens.md', 'text': 'Mercek ölç.',
            'metadata': {'id': 'lens-2', 'title': 'Mercek', 'revision': 1, 'status': 'active',
                         'kind': 'task', 'owner': 'local', 'visibility': 'internal'}})
        self.check_writes('task-create')
        self.run_json(cli, 'receipt', '--harness', 'claude', '--event-id', 'lens-2',
                      '--summary', 'Mercek ölçüldü.', '--ref', TASK)
        self.check_writes('receipt')
        self.check('commands')
        if declared:
            doctor = self.run_json(cli, '--json', 'doctor')
            self.assertEqual(doctor['hook_ownership'], {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'})
            self.assertIsNone(doctor['potential_missing_receipts'])
            self.assertEqual(doctor['katman']['diger_hooklar'], [])
            human = run_here(cli, ['--human', 'doctor'], self.vault, self.env).stdout.decode('utf-8')
            for line in ('Kanca kaydı hooks/claude (devralındı)', 'Kanca kaydı hooks/codex (devralındı)',
                         'Bilgi: jobs/receipt-gate kapalı.'):
                self.assertIn(line, human)
        self.write(TASK, self.user[TASK].decode().replace('"revision":1', '"revision":2'))
        self.write('dispatch.py', self.dispatch + '\n# Local revision 2\n')
        self.write(RULES, '# Yeni kural\r\n')
        self.write(ECHO + 'Last-Session.md', '<!-- generated by local worker -->\nMercek 2\n')
        self.before = tree(self.vault)  # only fixture edits since the last check
        self.check('edit')
        if declared:
            self.probe_receipt_gate()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        core = self.vault / '.claude/scripts/beyin_v3.py'
        old = core.read_bytes()
        before = tree(self.vault), tree(self.state)
        preview = self.run_json(cli, 'update', '--plan', '--package', package)
        self.assertEqual(preview['status'], 'plan')
        if declared:
            self.assertEqual(preview['hook_ownership'], plan['hook_ownership'])
        self.assertEqual(before, (tree(self.vault), tree(self.state)))
        self.assertEqual(self.run_json(cli, 'update', '--package', package)['status'], 'updated')
        self.assertNotEqual(core.read_bytes(), old)
        self.check('update')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.1')
        self.assertEqual(self.run_json(cli, 'rollback')['status'], 'rolled_back')
        self.assertEqual(core.read_bytes(), old)
        self.check('rollback')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        self.assertEqual(self.run_json(INSTALLER, *target, '--uninstall')['status'], 'uninstalled')
        self.assertFalse(cli.exists())
        self.check('uninstall')
        if declared:
            # What stays is the user's own fixture and the data of the commands the user ran.
            leftovers = set(tree(self.vault)) - self.fixture
            self.assertEqual(leftovers, set().union(*COMMAND_WRITES.values()))
            self.assertTrue(self.delivered, 'the dispatcher never received product context')
        expected = DECLARED_GAPS if declared else KNOWN_GAPS
        self.assertEqual(self.gaps.keys(), expected.keys())
        for gap, rows in expected.items():
            with self.subTest(gap=gap):
                self.assertEqual(self.gaps[gap], rows)

    def test_custom_vault_lifecycle(self):
        self.lifecycle(declared=False)

    def test_declared_vault_reaches_goal_state(self):
        self.lifecycle(declared=True)


if __name__ == '__main__':
    unittest.main()
