#!/usr/bin/env python3
"""The lifecycle hook: queue, session opening, prompt context and failures, over synthetic vaults."""
import errno
import functools
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from v3_in_process import as_text, run_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, clean_environ, inherited_env, isolated_path,
                                patient_hook, run_installer, run_python, without_hook_client, without_hook_clock)

SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
CLI = ROOT / 'scripts/beyin_v3.py'


def digest(name):
    """How the hook names a session in its files."""
    return hashlib.sha256(name.encode()).hexdigest()


def session_key(name):
    """How receipts and context name a session."""
    return digest(name)[:24]


@functools.cache
def load_hook():
    spec = importlib.util.spec_from_file_location('v3_hook_test_subject', HOOK)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class HookCase(unittest.TestCase):
    """An isolated synthetic vault and the hook as a client calls it."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hook-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Synthetic Beyin Ölçüm Space'
        self.vault.mkdir()
        self.state = self.root / 'state outside vault'
        home = self.root / 'isolated-home'
        home.mkdir()
        self.env = {'HOME': str(home), 'USERPROFILE': str(home), 'APPDATA': str(home / 'appdata'),
                    'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(self.root), 'TMP': str(self.root),
                    'PATH': isolated_path(), 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1',
                    'BEYIN_V3_NO_SPAWN': '1'}
        inherited = inherited_env()
        for key in ('SYSTEMROOT', 'WINDIR'):
            if key in inherited:
                self.env[key] = inherited[key]
        # In-process calls (is_synthetic_prompt, receipt_reminder) read os.environ directly.
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        self.hook = load_hook()
        # These tests check what a turn says, not how fast; a test about HOOK_BUDGET runs HOOK.
        self.launcher = patient_hook(self.root, HOOK)
        self.payload = {'hook_event_name': 'SessionEnd', 'session_id': 'synthetic-session',
                        'event_id': 'synthetic-event', 'cwd': str(self.vault),
                        'prompt': 'SYNTHETIC_TRANSCRIPT_CANARY_NEVER_PERSIST'}
        self.lifecycle_count = 0

    def seed(self):
        from beyin_v3_sync import SyncEngine
        source = self.vault / 'notes/task.md'
        source.parent.mkdir()
        source.write_text('---\n' + json.dumps({'id': 'nebula-task', 'kind': 'task', 'revision': 1,
                           'project': 'nebula', 'status': 'active', 'visibility': 'internal'}) +
                          '\n---\nNebula calibration owner is Synthetic Reviewer.\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        return engine

    def place(self):
        return ['--vault', str(self.vault), '--state', str(self.state)]

    def invoke(self, payload, harness='codex', script=None, extra=()):
        """One hook event. A `script` that replaces parts of the process gets a process of its own."""
        run = run_python if script else run_here
        result = as_text(run(script or self.launcher, [*self.place(), '--harness', harness, *extra],
                             self.vault, self.env, payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, 'Hook stdout must contain exactly one JSON response')
        return json.loads(lines[0])

    def raw(self, data, *extra, harness='claude', script=HOOK, state=None):
        """The hook as a process of its own that reads these bytes."""
        command = [sys.executable, str(script), '--vault', str(self.vault), '--state', str(state or self.state),
                   '--harness', harness, *extra]
        return subprocess.run(command, input=data, capture_output=True, cwd=self.vault, env=self.env,
                              timeout=HANG_GUARD)

    def lifecycle(self, event, session, harness='claude', script=None, extra=(), **fields):
        self.lifecycle_count += 1
        payload = dict({'hook_event_name': event, 'session_id': session,
                        'event_id': session + '-' + str(self.lifecycle_count)}, **fields)
        return self.invoke(payload, harness, script=script, extra=extra)

    def opening(self, harness='codex', **fields):
        """The context of a SessionStart."""
        answer = self.invoke(dict(self.payload, hook_event_name='SessionStart', **fields), harness)
        return answer['hookSpecificOutput']['additionalContext']

    def ask(self, prompt='Nebula calibration owner', session='asking', harness='claude', **options):
        """The context of a prompt that gets some."""
        answer = self.lifecycle('UserPromptSubmit', session, harness, **dict({'cwd': str(self.vault)}, **options),
                                prompt=prompt)
        return answer['hookSpecificOutput']['additionalContext']

    def install(self, *options):
        result = run_installer(self.vault, self.state, self.env, *options, cwd=self.vault, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def queued(self):
        return list((self.state / 'hook-queue').glob('*.json'))

    def cli(self, *command, payload=None):
        done = as_text(run_here(CLI, [*self.place(), *command], self.vault, self.env, payload))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def enable(self, **hygiene):
        """The opt-in hygiene signals (#130) of this machine."""
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'hygiene.json').write_text(json.dumps(dict(schema=1, **hygiene)), encoding='utf-8')


class HookQueueTest(HookCase):
    def health(self):
        return json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))

    def drain_one(self):
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        result = self.hook.drain_queue(self.vault, self.state)
        self.assertEqual((result['processed'], result['failed'], result['pending']), (1, 0, 0))
        return self.health()['sync']

    def test_a_synced_pin_of_another_user_or_system_uses_the_local_state(self):
        from beyin_v3 import default_state
        same_system = ('C:/Users/foreign-user/AppData/Local' if sys.platform == 'win32'
                       else '/Users/foreign-user/Library/Application Support' if sys.platform == 'darwin'
                       else '/home/foreign-user/.local/state')
        with patch.dict(os.environ, self.env, clear=True):
            expected = default_state(self.vault).resolve()
        for count, base in enumerate((same_system, '/home/other-user/.local/state'), start=1):
            with self.subTest(base=base):
                foreign = f'{base}/beyin-v3/{expected.name}'
                payload = dict(self.payload, event_id=str(count))
                self.assertEqual(self.invoke(payload, extra=['--metadata-only', '--state', foreign]), {})
                self.assertEqual(len(list((expected / 'hook-queue').glob('*.json'))), count)
                self.assertFalse(Path(foreign).exists())

    def test_queue_duplicate_and_metadata_only(self):
        first = self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        second = self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        self.assertEqual(first, second)
        pending, = self.queued()
        self.assertNotIn('SYNTHETIC_TRANSCRIPT_CANARY_NEVER_PERSIST', pending.read_text())

    def test_queue_failure_retry_and_no_duplicate_ack(self):
        self.seed()
        from beyin_v3_sync import SyncEngine
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        with patch.object(SyncEngine, 'sync', side_effect=RuntimeError('Synthetic worker crash')):
            failed = self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(failed['processed'], 0)
        self.assertEqual(failed['failed'], 1)
        self.assertEqual(failed['pending'], 1)
        recovered = self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(recovered['processed'], 1)
        self.assertEqual(recovered['pending'], 0)
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        repeated = self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(repeated['processed'], 0)
        self.assertEqual(repeated['pending'], 0)

    def test_degraded_sync_acknowledges_event_and_keeps_explicit_health_warning(self):
        self.seed()
        broken = self.vault / 'notes/broken.md'
        broken.write_text('---\nunsupported:\n  nested:\n    deeper: metadata\n---\nExcluded synthetic note.\n',
                          encoding='utf-8')
        sync = self.drain_one()
        self.assertEqual(sync['status'], 'degraded')
        self.assertEqual(Path(sync['warnings'][0]['source']).parts, ('notes', 'broken.md'))
        worker = self.health()['worker_pid']
        self.assertIsInstance(worker, int)
        self.assertGreater(worker, 0)

    def test_non_skill_entries_beside_skills_do_not_block_the_queue(self):
        self.seed()
        skills = self.vault / '.claude/skills'
        skills.mkdir(parents=True)
        (skills / 'LICENSE-upstream.txt').write_text('upstream license', encoding='utf-8')
        shared = self.vault / '.agents/skills/shared_utils'
        shared.mkdir(parents=True)
        (shared / 'helper.py').write_text('pass', encoding='utf-8')
        sync = self.drain_one()
        self.assertEqual(sync['status'], 'succeeded')
        self.assertNotIn('skill_conflicts', sync)
        self.assertEqual(sorted(sync['skill_unmanaged']), ['LICENSE-upstream.txt', 'shared_utils'])

    def test_skill_conflict_is_reported_without_blocking_the_queue(self):
        self.seed()
        bodies = {self.vault / side / 'skills/sample/SKILL.md': side + ' edit' for side in ('.agents', '.claude')}
        for path, body in bodies.items():
            path.parent.mkdir(parents=True)
            path.write_text(body, encoding='utf-8')
        self.assertEqual(self.drain_one()['skill_conflicts'], ['sample'])
        for path, body in bodies.items():
            self.assertEqual(path.read_text(encoding='utf-8'), body)
        report = self.cli('doctor')
        self.assertEqual(report['skill_conflicts'], ['sample'])
        self.assertEqual(report['status'], 'needs_attention')

    def test_queue_crash_after_sync_before_ack_retries_without_extra_revision(self):
        engine = self.seed()
        source = self.vault / 'notes/task.md'
        source.write_text(source.read_text(encoding='utf-8').replace('"revision": 1', '"revision": 2')
                          .replace('owner is', 'new owner is'), encoding='utf-8')
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        real_replace = os.replace

        def fail_ack(src, dst, *args, **kwargs):
            if Path(dst).parent.name == 'hook-done':
                raise OSError('Synthetic crash before queue acknowledgement')
            return real_replace(src, dst, *args, **kwargs)
        with patch.object(self.hook.os, 'replace', side_effect=fail_ack):
            try:
                self.hook.drain_queue(self.vault, self.state)
            except OSError:
                pass
        self.assertEqual(len(self.queued()), 1)
        history_before = engine.store.history('nebula-task')
        self.assertEqual(history_before[-1]['revision'], 2)
        result = self.hook.drain_queue(self.vault, self.state)
        self.assertEqual((result['processed'], result['pending']), (1, 0))
        self.assertEqual(engine.store.history('nebula-task'), history_before)

    def test_concurrent_queue_drains_acknowledge_event_once(self):
        self.seed()
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.hook.drain_queue(self.vault, self.state), range(2)))
        self.assertEqual(sum(r['processed'] for r in results), 1)
        self.assertEqual(self.queued(), [])

    def test_stop_stdin_queues_and_explicit_worker_drains(self):
        self.seed()
        self.assertEqual(self.invoke(dict(self.payload, hook_event_name='Stop'), 'claude'), {})
        self.assertEqual(len(self.queued()), 1)
        drained = self.invoke({}, 'claude', extra=['--drain-queue'])
        self.assertEqual((drained['processed'], drained['pending']), (1, 0))

    def test_explicit_cli_sync_takes_the_queued_events_doctor_sends_there(self):
        self.seed()
        self.cli('sync')
        self.assertFalse((self.state / 'hook-health.json').exists())  # nothing queued: a plain sync as before
        self.invoke(dict(self.payload, hook_event_name='Stop'), 'claude')
        self.assertEqual(self.cli('doctor')['pending_events'], 1)
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        report = self.cli('doctor')
        self.assertEqual((report['pending_events'], report['acknowledged_events']), (0, 1))

        # A queue that cannot be finished does not turn a finished sync into a failed one.
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='blocked'), 'claude')
        shutil.rmtree(self.state / 'hook-done', ignore_errors=True)
        (self.state / 'hook-done').write_text('', encoding='utf-8')
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertTrue((self.state / 'hook-error.json').is_file())

    @unittest.skipIf(os.name == 'nt', 'POSIX modes')
    def test_explicit_cli_sync_keeps_the_hook_state_owner_only(self):
        # The hook's own run sets a private umask; the queue is taken here under the person's.
        self.seed()
        self.invoke(dict(self.payload, hook_event_name='Stop'), 'claude')
        done = subprocess.run([sys.executable, str(CLI), *self.place(), 'sync'], capture_output=True, text=True,
                              umask=0o022, encoding='utf-8', cwd=self.vault, env=self.env, timeout=HANG_GUARD)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.state / 'hook-health.json').stat().st_mode & 0o777, 0o600)

    def test_skip_guards_honour_only_exact_one(self):
        # Same convention as BEYIN_V3_NO_SPAWN: 0, false or empty must not silently disable memory.
        queued = 0
        for variable, value, skipped in (('BEYIN_V3_INTERNAL', '1', True), ('BEYIN_V3_SKIP', '1', True),
                                         ('BEYIN_V3_SKIP', '0', False), ('BEYIN_V3_SKIP', 'false', False),
                                         ('BEYIN_V3_SKIP', '', False)):
            with self.subTest(variable=variable, value=value):
                self.env[variable] = value
                self.assertEqual(self.invoke(dict(self.payload, event_id='skip-' + variable + value)), {})
                queued += not skipped
                self.assertEqual(len(self.queued()), queued)
                del self.env[variable]

    def test_cli_json_survives_a_non_utf8_environment_and_a_byte_order_mark(self):
        self.seed()
        cp1252 = dict(self.env, PYTHONIOENCODING='cp1252')
        unicode_state = self.root / 'runtime-ölçüm-🔭'
        result = run_python(CLI, ['--vault', self.vault, '--state', unicode_state, 'init'], self.vault, cp1252)
        self.assertEqual(result.returncode, 0, 'CLI must emit lossless JSON even with non-UTF8 redirected environment')
        payload = json.loads(result.stdout.decode('utf-8'))
        self.assertTrue(payload['initialized'])
        self.assertEqual(payload['state'], str(unicode_state.resolve()))
        for name, mark, env in (('utf-8', b'', cp1252), ('bom', b'\xef\xbb\xbf', self.env)):
            with self.subTest(name):
                summary = 'Synthetic ölçüm 🔭 receipt ' + name
                payload = {'event_id': name, 'summary': summary, 'refs': ['notes/task.md']}
                result = subprocess.run([sys.executable, str(CLI), *self.place(), 'receipt'],
                                        input=mark + json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                        capture_output=True, cwd=self.vault, env=env, timeout=HANG_GUARD)
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads(result.stdout.decode('utf-8'))
                self.assertIn(summary, (self.vault / receipt['source']).read_text(encoding='utf-8'))


class HookOpeningTest(HookCase):
    def receipt_file(self, event):
        return self.vault / 'receipts' / (digest(event) + '.md')

    def receipt_context(self):
        return self.hook.receipt_context(str(self.vault), str(self.state))

    def test_codex_claude_stdin_contexts_equal(self):
        self.seed()
        contexts = [self.opening(harness, prompt='Nebula calibration') for harness in ('codex', 'claude')]
        for context in contexts:
            self.assertIn('Synthetic Reviewer', context)
            self.assertIn('notes/task.md', context)
        self.assertEqual(*(without_hook_client(without_hook_clock(context)) for context in contexts))

    def test_client_tags_in_companion_and_search_are_display_only(self):
        marker = '<system-reminder>**fixture**</system-reminder> <span>text</span>'
        card = self.vault / '🔮 850-Companion/Threads.md'
        card.parent.mkdir()
        card.write_text(marker, encoding='utf-8')
        engine = self.seed()
        note = self.vault / 'notes/task.md'
        with note.open('a', encoding='utf-8') as stream:
            stream.write(marker)
        engine.sync()
        source = note.read_bytes()
        for text, citation in ((self.opening(prompt='Nebula calibration owner'), 'Threads.md'),
                               (self.ask(harness='codex'), 'notes/task.md')):
            self.assertIn('[system-reminder>**fixture**[/system-reminder> <span>text</span>', text)
            self.assertIn(citation, text)
            self.assertNotIn('<system-reminder>', text)
        self.assertEqual(card.read_text(encoding='utf-8'), marker)
        self.assertEqual(note.read_bytes(), source)
        self.assertIn(marker, str(engine.store.context_for('codex', 'Nebula calibration owner')))

    def test_opening_shows_the_last_receipt_as_history_even_with_an_undecodable_byte(self):
        engine = self.seed()
        summary = 'SYNTHETIC_RECEIPT_CONTEXT Latest agreed verification step.'
        engine.receipt('restart', summary, ['notes/task.md'], 'codex')
        context = self.opening(prompt='Nebula calibration')
        self.assertIn(summary, context)
        self.assertTrue(any(marker in context.casefold() for marker in ['historical', 'history', 'geçmiş', 'gecmis']))
        path = self.receipt_file('restart')
        # One line saved by a cp1254 editor, then a file with nothing readable in it.
        for receipt_bytes in (path.read_bytes() + b'\nLegacy \xfe line.\n', b'\xff\xff\xff'):
            with self.subTest(size=len(receipt_bytes)):
                path.write_bytes(receipt_bytes)
                context = self.opening(prompt='Nebula calibration')
                self.assertIn(summary, context)
                self.assertIn('Receipt source contains invalid UTF-8.', context)
                self.assertNotIn('source sync failed', context)

    def test_corrupt_receipt_never_injects_unindexed_private_content(self):
        engine = self.seed()
        private_path = 'notes/private.md'
        (self.vault / private_path).write_text(
            '---\nvisibility: private\n---\n# PRIVATE_TITLE_CANARY\n', encoding='utf-8')
        engine.sync()
        summary = 'Previously indexed internal summary.'
        engine.receipt('changed-receipt', summary, ['notes/task.md'], 'codex')
        path = self.receipt_file('changed-receipt')
        original = path.read_bytes()
        changed = original.replace(b'notes/task.md', private_path.encode('utf-8')) + b'\nPRIVATE_TITLE_CANARY\n'
        # The index checked its own refs and summary, not today's file. Whether the edit decodes,
        # fails early or fails past the bounded read, only the indexed summary may be shown.
        cases = (('valid', b'', 'Receipt source differs from index.'),
                 ('early', b'\xff', 'Receipt source contains invalid UTF-8.'),
                 ('late', b' ' * 65536 + b'\xff', 'Receipt source differs from index.'))
        for case, tail, notice in cases:
            with self.subTest(case=case):
                path.write_bytes(changed + tail)
                context = self.opening()
                self.assertIn(summary, context)
                self.assertIn(notice, context)
                self.assertNotIn(private_path, context)
                self.assertNotIn('PRIVATE_TITLE_CANARY', context)
        # The receipt as written, also as a CRLF checkout, still opens with its own text.
        for case, data in (('canonical', original), ('crlf', original.replace(b'\n', b'\r\n'))):
            with self.subTest(case=case):
                path.write_bytes(data)
                context = self.receipt_context()
                self.assertIn(' · refs: notes/task.md\n' + summary + '\n', context)
                self.assertNotIn('Receipt source', context)

    def test_receipt_with_odd_refs_still_shows_its_text(self):
        # An index edited by hand: one odd field must not cost the whole opening.
        import beyin_v3_projections as projections
        engine = self.seed()
        engine.receipt('odd', 'The claim stays.', ['notes/task.md'], 'codex')
        with sqlite3.connect(self.state / 'memory.sqlite3') as db:
            source, indexed = projections.current_receipt(db, self.vault, self.state)
        db.close()
        text = (self.vault / source).read_text(encoding='utf-8')
        for refs in (None, 5, 'plan.md', [7, 'a\x1bb.md']):
            with self.subTest(refs=refs):
                event = dict(indexed, refs=refs)
                with patch.object(projections, 'current_receipt', return_value=(source, event)), \
                        patch.object(projections, 'render_receipt', return_value=text):
                    context = self.receipt_context()
                self.assertIn('\nThe claim stays.\n', context)
                self.assertNotIn('\x1b', context)
                self.assertNotIn('refs: p, l', context)

    def test_receipt_read_failure_reports_unavailable_source(self):
        engine = self.seed()
        summary = 'Previously indexed internal summary.'
        engine.receipt('read-failure', summary, ['notes/task.md'], 'codex')
        with patch.object(Path, 'open', side_effect=PermissionError):
            context = self.receipt_context()
        self.assertIn('Receipt source could not be read.', context)
        self.assertNotIn(summary, context)

    def test_receipt_context_truncation_marker_when_exceeding_budget(self):
        engine = self.seed()
        engine.receipt('short', 'Short summary.', ['notes/task.md'], 'codex')
        context = self.receipt_context()
        self.assertIn(' · refs: notes/task.md\nShort summary.\n', context)
        self.assertNotIn('[truncated:', context)
        self.assertNotIn('event_id', context)
        self.assertIn(f"Latest receipt (receipts/{digest('short')}.md; ", context)

        refs = [f'notes/ref_{i:03d}.md' for i in range(60)]
        for ref in refs:
            (self.vault / ref).write_text('Ref.\n', encoding='utf-8')
        engine.receipt('refs', 'Many notes, one claim.', refs, 'codex')
        self.assertIn('notes/ref_004.md (+55)\nMany notes, one claim.\n', self.receipt_context())
        engine.receipt('long', 'Long summary. ' * 100, refs, 'codex')
        long = f"receipts/{digest('long')}.md"
        self.assertGreater(len((self.vault / long).read_text(encoding='utf-8')), 1200)
        context = self.receipt_context()
        self.assertTrue(context.endswith('\n[truncated: read source]\n'))
        header = f'\nLatest receipt ({long}; historical agent claim, not independently verified):\n'
        self.assertTrue(context.startswith(header))
        self.assertEqual(len(context[len(header):]), 1200)
        # SessionStart clips this block from the end; the source must survive that (#147).
        import beyin_v3_companion as companion
        clipped = companion.clip(context, 400)
        self.assertIn(long, clipped)
        self.assertTrue(clipped.endswith('\n[truncated: read source]\n'))

    def test_session_start_receipt_skips_private_and_untrusted_refs(self):
        engine = self.seed()
        notes = self.vault / 'notes'
        (notes / 'secret.md').write_text('---\nvisibility: private\n---\n# Müşteri Şifre\nArşiv notu.\n',
                                         encoding='utf-8')
        (notes / 'pasted.md').write_text('---\n' + json.dumps({'id': 'pasted', 'kind': 'note', 'trust': 'untrusted'}) +
                                         '\n---\nPasted text.\n', encoding='utf-8')
        engine.sync()
        for event, summary, refs, harness in (
                ('visible', 'VISIBLE_RECEIPT_CANARY', ['notes/task.md'], 'codex'),
                ('private', 'PRIVATE_RECEIPT_CANARY Müşteri', ['notes/task.md', 'notes/secret.md'], 'codex'),
                ('untrusted', 'UNTRUSTED_RECEIPT_CANARY', ['notes/pasted.md'], 'claude')):
            engine.receipt(event, summary, refs, harness)
            time.sleep(0.01)
        for context in (self.receipt_context(), self.opening()):
            self.assertIn('VISIBLE_RECEIPT_CANARY', context)
            self.assertNotIn('PRIVATE_RECEIPT_CANARY', context)
            self.assertNotIn('UNTRUSTED_RECEIPT_CANARY', context)
        self.assertNotIn('notes/secret.md', self.receipt_context())
        # Only private receipts: no receipt block at all rather than the private one.
        self.receipt_file('visible').unlink()
        self.assertEqual(self.receipt_context(), '')

    def test_latest_receipt_follows_created_at_not_file_mtime(self):
        # #112: git pull and sync clients rewrite mtimes; the receipt's own stamp decides.
        engine = self.seed()
        engine.receipt('older', 'OLDER_RECEIPT_CANARY', ['notes/task.md'], 'codex')
        time.sleep(0.01)
        engine.receipt('newer', 'NEWER_RECEIPT_CANARY', ['notes/task.md'], 'codex')
        future = time.time() + 3600
        os.utime(self.receipt_file('older'), (future, future))
        context = self.receipt_context()
        self.assertIn('NEWER_RECEIPT_CANARY', context)
        self.assertNotIn('OLDER_RECEIPT_CANARY', context)
        # A receipt whose source file is gone, or a hand-made file the index never adopted, is not offered.
        self.receipt_file('newer').unlink()
        (self.vault / 'receipts/hand-made.md').write_text('HAND_MADE_CANARY\n', encoding='utf-8')
        context = self.receipt_context()
        self.assertIn('OLDER_RECEIPT_CANARY', context)
        self.assertNotIn('HAND_MADE_CANARY', context)
        # No runtime index yet: no receipt block, never an error.
        self.assertEqual(self.hook.receipt_context(str(self.vault), str(self.root / 'empty-state')), '')

    def test_goal_on_first_prompt_and_after_compaction(self):
        from beyin_v3_checkpoint import goal_setting
        self.seed()
        goal_setting(self.state, 'on')
        first = self.lifecycle('UserPromptSubmit', 'local-goal', prompt='A notunu düzelt')
        self.assertIn('Session goal: A notunu düzelt', str(first))
        self.assertNotIn('Session goal:', str(self.lifecycle('UserPromptSubmit', 'local-goal', prompt='devam')))
        private = 'SYNTHETIC_GOAL_PRIVATE_882'
        self.lifecycle('UserPromptSubmit', 'optout-session', prompt='[kaydetme] ' + private)
        answer = self.lifecycle('UserPromptSubmit', 'optout-session', prompt='new request')
        self.assertNotIn('Session goal:', str(answer))
        self.assertNotIn('Session goal:', str(self.lifecycle('SessionStart', 'optout-session', source='compact')))
        for database in self.state.glob('session-goals*'):
            self.assertNotIn(private.encode(), database.read_bytes())
        answer = self.lifecycle('SessionStart', 'local-goal', source='compact')
        self.assertIn('Session goal: A notunu düzelt', str(answer))
        goal_setting(self.state, 'off')
        self.assertNotIn('Session goal:', str(self.lifecycle('SessionStart', 'local-goal', source='compact')))

    def test_session_start_pins_companion_continuity_sources(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir()
        names = ('Last-Session.md', 'Threads.md', 'Kurallar.md', 'Journal.md')
        for name in names:
            (companion / name).write_text(('older\n' * 600) * (name == 'Journal.md') + 'LATEST_SENTINEL ' + name,
                                          encoding='utf-8')
        from beyin_v3_sync import SyncEngine
        SyncEngine(self.vault, self.state).sync()
        text = self.opening()
        for name in names:
            self.assertIn(name, text)
        self.assertIn('LATEST_SENTINEL Journal.md', text)

    def test_session_start_reports_due_review_count_and_oldest_date_without_sources(self):
        from beyin_v3_sync import SyncEngine
        (self.vault / 'private-review.md').write_text(
            '---\n' + json.dumps({'id': 'review-item', 'review_at': '2020-01-02', 'visibility': 'internal'}) +
            '\n---\nPrivate review text.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        context = self.opening()
        self.assertIn('Due reviews: 1; oldest 2020-01-02.', context)
        self.assertNotIn('private-review.md', context)
        self.assertNotIn(str(self.vault), context)

    def test_session_start_reports_open_learning_candidates_without_their_text(self):
        # A candidate staged in one session must reach the next one, or it never gets distilled (#757).
        from beyin_v3_learning import stage_candidate, resolve_candidates
        for name in 'abc':
            stage_candidate(self.state, 'earlier-session-' + name, 'CANDIDATE_TEXT_CANARY_' + name)
        resolve_candidates(self.state, session='earlier-session-c', target_status='discarded')
        ledger = self.state / 'learning-state.jsonl'
        rows = [json.loads(line) for line in ledger.read_text(encoding='utf-8').splitlines()]
        rows[0]['created_at'] = '2020-03-04T23:30:00+00:00'
        ledger.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        self.seed()
        context = self.opening()
        oldest = datetime.fromisoformat(rows[0]['created_at']).astimezone().date()  # the local day (#2073)
        self.assertIn(f'Open learning candidates: 2; oldest {oldest}. '
                      'List them with beyin.py learn --list --all.', context)
        self.assertNotIn('CANDIDATE_TEXT_CANARY', context)
        self.assertNotIn('Open learning candidates', self.ask('nebula calibration'))
        with ledger.open('ab') as stream:
            stream.write(b'\n' * (512 * 1024))
        self.assertNotIn('Open learning candidates', self.opening())

    def project_rules(self, rules, folder='projects/alpha'):
        path = self.vault / folder / 'Kurallar.md'
        path.parent.mkdir(parents=True)
        path.write_text('# Kurallar\n- ' + rules + '\n', encoding='utf-8')
        return path.parent

    def test_opening_takes_the_project_rules_from_the_folder_or_the_prompt(self):
        engine = self.seed()
        alpha = self.project_rules('**kural:** ALPHA_HOOK_RULE')
        (self.vault / 'notes/alpha_note.md').write_text(
            '---\n{"id": "alpha-note", "kind": "note", "project": "alpha", "visibility": "internal"}\n---\n'
            'Alpha Note\n', encoding='utf-8')
        engine.sync()
        sibling = self.root / 'alpha/sub'  # outside the vault, named like the project (#403)
        sibling.mkdir(parents=True)
        for cwd, prompt, found in ((alpha, 'Alpha query', True), (sibling, 'unscoped prompt', True),
                                   (self.vault, 'alpha projesinde kural ve testler', True),
                                   (self.vault, 'Root query', False)):
            with self.subTest(cwd=cwd, prompt=prompt):
                self.assertEqual('ALPHA_HOOK_RULE' in self.opening('claude', cwd=str(cwd), prompt=prompt), found)

    def test_cwd_project_selects_rules_without_narrowing_retrieval(self):
        """A project found from cwd picks the project rules only; retrieval keeps notes without that field (#288)."""
        from beyin_v3_sync import SyncEngine
        general = self.vault / 'notes/genel.md'
        general.parent.mkdir()
        general.write_text('---\n' + json.dumps({'id': 'genel', 'kind': 'task', 'revision': 1, 'status': 'active',
                                                 'visibility': 'internal'}) +
                           '\n---\nKuzeyrüzgarı kalibrasyonunu Synthetic Reviewer yürütüyor.\n', encoding='utf-8')
        alpha = str(self.project_rules('**kural:** ALPHA_ONLY_RULE'))
        SyncEngine(self.vault, self.state).sync()
        self.assertIn('Synthetic Reviewer', self.ask('Kuzeyrüzgarı kalibrasyonunu kim yürütüyor', cwd=alpha))
        opening = self.lifecycle('SessionStart', 'alpha-open', 'claude', cwd=alpha)
        context = opening['hookSpecificOutput']['additionalContext']
        self.assertIn('ALPHA_ONLY_RULE', context)
        self.assertIn('Synthetic Reviewer', context)

    def test_query_alias_loads_canonical_scoped_rules(self):
        engine = self.seed()
        self.project_rules('[kapsam: alpha] SCOPED_ALPHA_ALIAS_CANARY', 'projects/client')
        (self.vault / '.beyin-projects.json').write_text(json.dumps({'folders': {'projects/client': 'alpha'}}),
                                                         encoding='utf-8')
        engine.sync()
        self.assertIn('SCOPED_ALPHA_ALIAS_CANARY', self.opening('claude', prompt='client projesinde kurallar'))

    def test_hook_resolves_active_project_from_json_and_a_deleted_folder(self):
        self.seed()
        (self.vault / '.beyin-projects.json').write_text(json.dumps({'folders': {'custom/path': 'mapped-project'}}))
        cwd = self.vault / 'custom/path/inside'
        cwd.mkdir(parents=True)
        self.invoke(dict(self.payload, cwd=str(cwd)))
        event, = self.queued()
        self.assertEqual(json.loads(event.read_text(encoding='utf-8')).get('project'), 'mapped-project')
        self.invoke(dict(self.payload, cwd=str(self.vault / 'projects/deleted-proj')))


class HookHygieneTest(HookCase):
    """Opt-in signals (#130): defaults silent, preferences gate, harness gate."""

    def setUp(self):
        super().setUp()
        self.seed()
        self.big = self.vault / 'notes/uzun.md'
        self.big.write_text('kelime ' * 600, encoding='utf-8')

    def edit(self, path, harness='claude', **fields):
        self.lifecycle_count += 1  # a session of its own: the signal comes once per session
        return self.lifecycle('PostToolUse', f'hygiene-{self.lifecycle_count}', harness,
                              **dict({'tool_input': {'file_path': str(path)}}, **fields))

    def edit_context(self, *args, **fields):
        return self.edit(*args, **fields)['hookSpecificOutput']['additionalContext']

    def test_hygiene_defaults_are_completely_silent(self):
        self.assertEqual(self.edit(self.big), {})
        self.assertNotIn('Soru sirasi', self.opening('claude'))
        self.assertFalse((self.state / 'soruldu').exists())
        self.assertFalse((self.state / 'touch-log.tsv').exists())

    def test_word_cap_opt_in_warns_in_every_profile_but_not_in_an_antigravity_answer(self):
        import beyin_v3_preferences as preferences
        self.enable(word_cap_warning=True)
        for harness in ('claude', 'codex'):
            self.assertIn('Bolum SINYALI', self.edit_context(self.big, harness))
        call = {'name': 'write_file', 'args': {'Path': str(self.big)}}
        self.assertEqual(self.edit(self.big, 'antigravity', toolCall=call), {})
        for profile in ('economical', 'manual'):  # both end early for context, not for this warning
            preferences.save(self.vault, {}, profile)
            self.assertIn('Bolum SINYALI', self.edit_context(self.big), profile)
        self.assertEqual(self.edit(self.big, extra=['--metadata-only']), {})

    def test_custom_max_words_is_honoured(self):
        note = self.vault / 'notes/kirpik.md'
        note.write_text('kelime ' * 60, encoding='utf-8')
        self.enable(word_cap_warning=True, max_words=50)
        self.assertIn('10 kelime tavan uzerinde', self.edit_context(note))

    def test_folder_questions_opt_in_asks_once_per_cooldown(self):
        folder = self.vault / 'Beden'
        folder.mkdir()
        then = time.time() - 60 * 86400
        os.utime(folder, (then, then))
        self.enable(folder_questions=True)
        context = self.opening('claude')
        self.assertIn('Soru sirasi', context)
        self.assertIn('Beden', context)
        self.assertEqual([stamp.stem for stamp in (self.state / 'soruldu').glob('*.stamp')], ['Beden'])
        self.assertNotIn('Soru sirasi', self.opening('claude'))

    def test_edits_are_logged_for_promotion_also_from_a_codex_patch(self):
        # Codex reports apply_patch as tool_input.command; there is no file_path in the payload.
        self.enable(word_cap_warning=True, promotion=True)
        self.edit(self.vault / 'notes/task.md')
        log = self.state / 'touch-log.tsv'
        self.assertIn('notes/task.md', log.read_text(encoding='utf-8'))
        (self.vault / 'Makaleler').mkdir()
        self.big.rename(self.vault / 'Makaleler/uzun.md')
        change = '*** Begin Patch\n*** Update File: Makaleler/uzun.md\n@@\n-kelime\n+kelime\n*** End Patch\n'
        self.assertIn('Makaleler/uzun.md', self.edit_context('', 'codex', cwd=str(self.vault), tool_name='apply_patch',
                                                             tool_input={'command': change}))
        self.assertIn('Makaleler/uzun.md', log.read_text(encoding='utf-8'))


class HookPromptTest(HookCase):
    def test_codex_search_uses_the_question_not_editor_metadata(self):
        # The envelopes of openai/codex tui/src/ide_context/prompt.rs and tui/src/user_prompt.rs.
        engine = self.seed()
        (self.vault / 'notes/editor.md').write_text(
            'Display the selected text and comment together. Include annotations in display order, '
            'preserving each original message and selection.', encoding='utf-8')
        tabs = ''
        for name in ('bahce', 'butce', 'gezi', 'spor', 'tarif'):
            (self.vault / 'notes' / (name + '.md')).write_text(f'# {name}\nSynthetic {name} plani.\n', encoding='utf-8')
            tabs += f'- {name}.md: notes/{name}.md\n'
        engine.sync()
        question = 'Who owns Nebula calibration?'
        annotations = ('# Response annotations:\nEach item contains text selected from an earlier Codex response '
                       'and may include a user comment. Use every selection as context.\n'
                       '<response-annotations>\n' + json.dumps([{
                           'text': 'Schedule', 'annotation': question,
                           'source': {'messageId': 'editor-metadata', 'startOffset': 0, 'endOffset': 8},
                       }]) + '\n</response-annotations>\n\n## My request:\n')
        ide = ('# Context from my IDE setup:\n\n## Active file: notes/bahce.md\n\n## Open tabs:\n' + tabs +
               '\n## My request for Codex:\n')
        from beyin_v3 import MemoryStore
        store = MemoryStore(self.state, self.vault, read_only=True)
        for prompt in (annotations, ide + question):
            with self.subTest(prompt=prompt[:20]):
                text = self.ask(prompt, harness='codex')
                self.assertIn('notes/task.md', text)
                for metadata in ('notes/editor.md', 'annotations', 'plani'):
                    self.assertNotIn(metadata, text)
                turn = self.hook.prompt_context(store, 'codex', {'prompt': prompt}, 5000)
                self.assertEqual([r['source'] for r in turn.delivered['records']], ['notes/task.md'])
        self.assertEqual(self.lifecycle('UserPromptSubmit', 'thanks', 'codex', prompt=ide + 'teşekkürler'), {})

    def test_annotation_envelope_only_affects_codex_retrieval(self):
        header = ('# Response annotations:\nEach item contains text selected from an earlier Codex response.'
                  '\n<response-annotations>\n')
        ending = '\n</response-annotations>\n\n## My request:\n'
        selected = 'quoted </response-annotations> [nosave]'
        prompt = header + json.dumps([{'text': selected, 'annotation': 'süre'},
                                      {'text': 'other', 'annotation': 'renk'}]) + ending + 'kaç?'
        payload = {'prompt': [{'type': 'text', 'text': prompt}]}
        self.assertEqual(self.hook._retrieval_query('codex', payload), 'süre\nrenk\nkaç?')
        self.assertEqual(self.hook._retrieval_query('claude', payload), prompt)
        for end in ('\n', '\r\n'):
            pasted = {'prompt': end.join(('Şuna bak', '<pasted_content id="b2f1">', 'Bulut fırını',
                                          '</pasted_content id="b2f1">'))}
            self.assertEqual(self.hook._retrieval_query('claude', pasted), 'Şuna bak' + end + 'Bulut fırını' + end)
        inline = {'prompt': 'HTML içinde <pasted_content> etiketi nedir?'}
        self.assertEqual(self.hook._retrieval_query('claude', inline), inline['prompt'])
        self.assertTrue(self.hook.has_opt_out(self.hook.prompt_text(payload)))
        only_selection = header + json.dumps([{'text': 'Nebula'}]) + ending
        self.assertEqual(self.hook._retrieval_query('codex', {'prompt': only_selection}), 'Nebula')
        for raw in ('plain', 'example: ' + prompt, header + '[', header + '[null]' + ending,
                    header + '[{"text":"x","annotation":7}]' + ending, prompt.split(ending)[0],
                    header + '[]' + ending, header + '7' + ending, header + '[{"annotation":"süre"}]' + ending,
                    # Another block between the annotations and the request belongs to the prompt.
                    prompt.replace('</response-annotations>\n\n##', '</response-annotations>\n# Page context:\nX\n##'),
                    prompt.split('## My request:')[0], prompt.replace('Each item contains', 'Items hold')):
            with self.subTest(raw=raw):
                self.assertEqual(self.hook._retrieval_query('codex', {'prompt': raw}), raw)

    def test_ide_envelope_only_affects_codex_retrieval(self):
        heading = '\n## My request for Codex:\n'
        # A selection can quote the heading: Codex itself splits at the last one.
        context = ('# Context from my IDE setup:\n\n## Active file: a.md\n\n## Active selection of the file:\nx' +
                   heading + '[nosave]\n')
        payload = {'prompt': context + heading + 'süre kaç?\n'}
        self.assertEqual(self.hook._retrieval_query('codex', payload), 'süre kaç?')
        self.assertEqual(self.hook._retrieval_query('claude', payload), payload['prompt'])
        self.assertTrue(self.hook.has_opt_out(self.hook.prompt_text(payload)))
        self.assertEqual(self.hook._retrieval_query('codex', {'prompt': context + heading}), '')
        annotated = ('# Response annotations:\nEach item contains text selected from an earlier Codex response.'
                     '\n<response-annotations>\n[{"text":"Nebula","annotation":"renk"}]\n</response-annotations>\n\n'
                     '## My request:\nkaç?')
        self.assertEqual(self.hook._retrieval_query('codex', {'prompt': context + heading + annotated}), 'renk\nkaç?')
        for raw in (context.partition(heading)[0], 'örnek: ' + payload['prompt'], 'plain' + heading + 'x'):
            with self.subTest(raw=raw):
                self.assertEqual(self.hook._retrieval_query('codex', {'prompt': raw}), raw)

    def test_user_prompt_submit_accepts_null_and_block_list_prompts(self):
        self.seed()
        for index, prompt in enumerate((None, [{'type': 'text', 'text': 'Nebula calibration owner'}], 42)):
            output = self.lifecycle('UserPromptSubmit', 'non-string-' + str(index), 'claude', prompt=prompt)
            self.assertFalse((self.state / 'hook-error.json').exists(), prompt)
            self.assertNotIn('V3 source sync failed', json.dumps(output), prompt)
        parts = ['a', {'type': 'text', 'text': 'b'}, {'type': 'image'}]
        self.assertEqual(self.hook.prompt_text({'prompt': parts}), 'a\nb')
        self.assertEqual(self.hook.prompt_text({'prompt': None}), '')
        self.assertEqual(self.hook.prompt_text(None), '')

    def test_undecodable_prompt_byte_keeps_the_turn_and_a_cut_payload_is_recorded(self):
        self.seed()

        def raw(data):
            result = self.raw(data, script=self.launcher)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'raw-bytes', 'event_id': 'raw-bytes-1',
                   'prompt': 'Nebula calibration owner BYTE'}
        # A stray byte in the prompt is read as U+FFFD, and PowerShell can put a byte order mark first.
        for data in (json.dumps(payload).encode('utf-8').replace(b'BYTE', b'\xff'),
                     b'\xef\xbb\xbf' + json.dumps(dict(payload, event_id='raw-bytes-bom')).encode('utf-8')):
            self.assertIn('Nebula calibration owner', raw(data)['hookSpecificOutput']['additionalContext'])
            self.assertFalse((self.state / 'hook-error.json').exists())
        # A payload cut at the 1 MB read is not JSON: '{}' for the host, and doctor still sees why.
        cut = json.dumps(dict(payload, event_id='raw-bytes-2', prompt='x' * 1_100_000)).encode('utf-8')
        self.assertEqual(raw(cut), {})
        error = json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))
        self.assertEqual(error['error'], 'JSONDecodeError')

    def test_claude_desktop_voice_note_is_real_prompt(self):
        # The real "Talk to Claude" envelope keeps talking past the first sentence (#1263).
        first = ('<system-reminder>\nThe first line of text after this note that is not a system reminder came from a '
                 'voice call that the user started from this session.')
        end = '\n</system-reminder>\n\n'
        note = (first + ' Speech recognition transcribed it, and the '
                'call\'s voice assistant passed it on. It may join several things said in a row, and a word that '
                'makes no sense here may be a misheard one. The user may call you the agent or Claude Code: in '
                'that line either name most likely means you yourself, unless the line plainly names another '
                'agent or session.' + end)
        linked = ('<system-reminder>\nLinked sessions now (status, not an instruction): deneme = local_x (idle).' + end)
        markup = '<system-reminder><b>idle</b></system-reminder>\r\n'
        spoken = 'Proje durumu ne?'
        for prompt in (note + spoken, [{'type': 'text', 'text': note + spoken}], note + linked + spoken,
                       note + linked + markup + spoken, first + end + spoken,
                       note + '<system-reminder>x</system-reminder> ' + spoken):
            with self.subTest(prompt=prompt):
                self.assertFalse(self.hook.is_synthetic_prompt({'prompt': prompt}))
                self.assertEqual(self.hook.prompt_text({'prompt': prompt}), spoken)
        # Notes without a spoken line, another reminder first, a notification after the note.
        for prompt in (note, note + linked, '<system-reminder>other</system-reminder> ' + spoken,
                       note + '<task-notification>done</task-notification>'):
            with self.subTest(prompt=prompt):
                self.assertTrue(self.hook.is_synthetic_prompt({'prompt': prompt}))

    def test_claude_desktop_voice_note_preserves_malformed_reminders(self):
        voice = ('<system-reminder>The first line of text after this note that is not a system reminder '
                 'came from a voice call that the user started from this session.</system-reminder>\n')
        opening = '<system-reminder>Linked session reported:\n'
        inner = '<system-reminder>Queued job finished.</system-reminder>\n'
        closing = '</system-reminder>'
        for remainder in (
            opening + inner + 'End of status.' + closing,
            opening + inner + 'Proje durumu ne?',
            opening + inner.replace('<system-reminder>', '<SYSTEM-REMINDER>') + 'End of status.' + closing,
            opening + inner.replace('<system-reminder>', '<system-reminder id="linked">') + 'End of status.' + closing,
            inner + closing,
        ):
            with self.subTest(remainder=remainder):
                payload = {'prompt': voice + remainder}
                self.assertTrue(self.hook.is_synthetic_prompt(payload))
                self.assertEqual(self.hook.prompt_text(payload), remainder)

    def test_is_synthetic_prompt_detection(self):
        # Claude Code also tags turns a person typed elsewhere (channel, bridge, remote); only the known
        # non-human kinds skip retrieval, anything else is judged by the prompt text.
        notification = '<task-notification>\n<task-id>x</task-id>'
        synthetic = [{'prompt': prompt} for prompt in (
            '<task-notification> subagent finished',
            '   <task-notification> with leading whitespace',
            'Another Claude session sent a message: ping',
            '<agent-message id="1">result</agent-message>',
            '<local-command-caveat> warning',
            '<command-name>git status</command-name>',
            '<local-command-stdout> command output',
            [{'type': 'text', 'text': notification}])]
        synthetic += [{'prompt': 'normal work', 'origin': origin} for origin in (
            {'kind': 'task-notification'}, {'kind': 'peer'}, {'kind': 'coordinator'}, 'task-notification')]
        human = [{'prompt': prompt} for prompt in (
            'Lütfen kodları incele', '', None, [{'type': 'text', 'text': 'Nebula calibration'}])]
        human += [{'prompt': 'normal work', 'origin': origin} for origin in (
            {'kind': 'human'}, 'human', {'kind': ['peer']})]
        human += [{}, None, {'prompt': '<task-notification>', 'origin': {'kind': 'human'}}]
        for kind in ('channel', 'bridge', 'remote', 'cli', ''):
            human += [{'prompt': 'normal work', 'origin': {'kind': kind}}, {'prompt': 'normal work', 'origin': kind}]
            synthetic.append({'prompt': notification, 'origin': {'kind': kind}})
        for payloads, expected in ((synthetic, True), (human, False)):
            for payload in payloads:
                with self.subTest(payload=payload):
                    self.assertIs(self.hook.is_synthetic_prompt(payload), expected)
        with patch.dict(os.environ, {'BEYIN_V3_FILTER_HARNESS_TURNS': '0'}):
            self.assertFalse(self.hook.is_synthetic_prompt({'prompt': '<task-notification> test'}))

    def test_user_prompt_submit_skips_retrieval_on_synthetic_prompts(self):
        self.seed()
        # The turn itself is still queued; an origin counts even when the words match a note.
        cases = (('<task-notification> subagent done', {}),
                 ('Nebula calibration', {'origin': {'kind': 'task-notification'}}))
        for count, (prompt, fields) in enumerate(cases, start=1):
            self.assertEqual(self.lifecycle('UserPromptSubmit', f'synth-{count}', prompt=prompt, **fields), {})
            self.assertEqual(len(self.queued()), count)
        self.assertIn('Synthetic Reviewer', self.ask('Nebula calibration'))
        self.assertEqual(len(self.queued()), 3)
        origin = {'kind': 'channel', 'server': 'telegram'}
        self.assertIn('Synthetic Reviewer', self.ask('Nebula calibration', 'channel', origin=origin))
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('Synthetic Reviewer', self.ask('<task-notification> Nebula calibration', 'opt-out'))


class HookPendingSyncTest(HookCase):
    def slow_sync_hook(self, exclusive=False):
        """The real hook with a source sync that outlasts SYNC_WAIT and a due check.

        exclusive: the sync outgrows the page cache during the wait and holds the index's
        exclusive lock until the hook process exits, as a large rewrite does before commit.
        """
        wrapper = self.root / 'slow_sync_hook.py'
        wrapper.write_text(f'''import runpy, sqlite3, subprocess, sys
sys.path.insert(0, {str(SCRIPTS)!r})
HELD = []
class SlowWorker:
    returncode = None
    def __init__(self, *args, **kwargs):
        pass
    def wait(self, timeout=None):
        if {exclusive!r}:
            db = sqlite3.connect({str(self.state / 'memory.sqlite3')!r}, isolation_level=None)
            db.execute('BEGIN EXCLUSIVE')
            HELD.append(db)
        raise subprocess.TimeoutExpired('worker', timeout)
subprocess.Popen = SlowWorker
import beyin_v3_preferences
beyin_v3_preferences.claim_check = lambda *args, **kwargs: True
sys.argv[0] = {str(HOOK)!r}
runpy.run_path({str(HOOK if exclusive else self.launcher)!r}, run_name='__main__')
''', encoding='utf-8')
        self.env.pop('BEYIN_V3_NO_SPAWN')
        return wrapper

    def test_user_prompt_submit_reads_previous_index_while_sync_is_pending(self):
        self.seed()
        context = self.ask(script=self.slow_sync_hook())
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('previous index', context)

    def test_user_prompt_submit_pending_sync_lock_stays_inside_hook_budget(self):
        # A sync that holds the exclusive lock: SQLite's default wait of 10 s is past the client's 5 s limit.
        # No hook error, because the worker itself is not failing.
        self.seed()
        script = self.slow_sync_hook(exclusive=True)
        started = time.monotonic()
        context = self.ask(script=script)
        # The hook bounds its own wait to HOOK_BUDGET; the margin covers a slow runner's interpreter start.
        self.assertLess(time.monotonic() - started, 8)
        self.assertIn('V3 source sync is pending', context)
        self.assertNotIn('failed or conflicted', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_pending_sync_wait_leaves_retrieval_its_share_of_the_hook_budget(self):
        # #1534: measure what the hook grants the worker and the real lookup, on a clock of its own.
        self.seed()
        self.env.pop('BEYIN_V3_NO_SPAWN')
        for startup, expected_wait, expected_search in (
                (0.0, 1.3, 2.5), (1.0, 0.3, 2.5),
                (1.8, 0.0, 2.0)):  # the start has used part of the search reserve: the deadline stays
            with self.subTest(startup=startup):
                trace = self.root / f'sync-budget-{startup}.json'
                context = self.ask(script=self.measured_hook(startup, trace), session=f'budget-{startup}')
                timing = json.loads(trace.read_text(encoding='utf-8'))
                self.assertAlmostEqual(timing['wait'], expected_wait, places=5)
                self.assertGreaterEqual(timing['wait'], 0.0)
                self.assertAlmostEqual(timing['search'], expected_search, places=5)
                self.assertIn('Synthetic Reviewer', context)
                self.assertNotIn('süre sınırı', context)

    def measured_hook(self, startup, trace):
        wrapper = self.root / 'slow_search_hook.py'
        wrapper.write_text(f'''import json, subprocess, sys, time
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, {str(SCRIPTS)!r})
import beyin_v3, beyin_v3_hook as hook, beyin_v3_corrections, beyin_v3_preferences
# Only the hook reads the simulated clock. Keep the store and SQLite on real time.
now = time.monotonic()
timing = {{}}
hook.time = Mock(wraps=time)
hook.time.monotonic.side_effect = lambda: now
def record_prompt(*args, **kwargs):
    global now
    now += {startup!r}
class SlowWorker:
    returncode = None
    def __init__(self, *args, **kwargs):
        pass
    def wait(self, timeout=None):
        global now
        timing['wait'] = timeout
        now += timeout
        raise subprocess.TimeoutExpired('worker', timeout)
subprocess.Popen = SlowWorker
beyin_v3_preferences.claim_check = lambda *args, **kwargs: True
beyin_v3_corrections.record_prompt = record_prompt
original = beyin_v3.MemoryStore.context_for
def measured_lookup(self, *args, **kwargs):
    timing['search'] = kwargs['deadline'] - now
    Path({str(trace)!r}).write_text(json.dumps(timing), encoding='utf-8')
    # The grant is recorded; the lookup itself runs on real time, which a stalled runner can use up.
    return original(self, *args, **dict(kwargs, deadline=time.monotonic() + 60))
beyin_v3.MemoryStore.context_for = measured_lookup
sys.argv[0] = {str(HOOK)!r}
hook.run_installed()
''', encoding='utf-8')
        return wrapper

    def test_without_an_index_a_pending_or_deferred_sync_keeps_its_notice(self):
        import beyin_v3_preferences as preferences
        self.assertIn('V3 source sync is pending', self.ask(script=self.slow_sync_hook()))
        preferences.save(self.vault, {'context_mode': 'turn', 'interval_minutes': 15})
        wrapper = self.root / 'deferred_sync_hook.py'
        wrapper.write_text(f'''import runpy, sys
sys.path.insert(0, {str(SCRIPTS)!r})
import beyin_v3_preferences
beyin_v3_preferences.claim_check = lambda *args, **kwargs: False
sys.argv[0] = {str(HOOK)!r}
runpy.run_path({str(HOOK)!r}, run_name='__main__')
''', encoding='utf-8')
        context = self.ask(script=wrapper)
        self.assertIn('deferred by your interval preference', context)
        self.assertNotIn('previous index', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_a_check_that_is_not_due_reads_the_previous_index(self):
        # #398: context_mode turn with an interval used to drop the context entirely.
        import beyin_v3_preferences as preferences
        self.seed()
        preferences.save(self.vault, {'context_mode': 'turn', 'interval_minutes': 15})
        self.assertTrue(preferences.claim_check(self.state, preferences.read(self.vault), 'UserPromptSubmit'))
        self.env.pop('BEYIN_V3_NO_SPAWN')
        context = self.ask()
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('deferred by your interval preference', context)
        self.assertIn('previous index', context)
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
        # Another client holds the cadence record: the notice names that, not the interval.
        with closing(sqlite3.connect(self.state / 'check-cadence.sqlite3', timeout=0)) as holder, holder:
            holder.execute('BEGIN IMMEDIATE')
            context = self.ask()
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('cadence record could not be written', context)
        self.assertIn('doctor', context)
        self.assertNotIn('deferred by your interval preference', context)
        self.assertFalse((self.state / 'hook-error.json').exists())


needs_refused_writes = unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                                       'a read-only folder needs POSIX permissions and a non-root user')


class HookFailOpenTest(HookCase):
    """#417: the foreground hook answers the client even when its own diagnostics cannot be written."""

    def setUp(self):
        super().setUp()
        self.state.mkdir()

    def test_invalid_json_stdin_fails_open_without_crash(self):
        result = self.raw(b'{invalid json')
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.strip(), b'{}')

    def test_error_diagnostic_writes_only_numeric_os_metadata(self):
        invalid = OSError('synthetic private message')
        invalid.errno = 'synthetic nonnumeric value'
        missing = FileNotFoundError(errno.ENOENT, 'synthetic private message', 'synthetic-private-path.md')
        for exc, number in ((missing, {'errno': errno.ENOENT}), (OSError('no errno'), {}), (invalid, {}),
                            (ValueError('synthetic private message'), {})):
            with self.subTest(error=type(exc).__name__, errno=getattr(exc, 'errno', None)):
                self.hook.record_error(self.state, exc)
                diagnostic = json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))
                self.assertIsNotNone(diagnostic.pop('at'))
                self.assertEqual(diagnostic, dict(number, error=type(exc).__name__))

    def test_malformed_queue_entries_do_not_block_other_checkpoints(self):
        queue = self.state / 'hook-queue'
        queue.mkdir()
        event = {'event': 'UserPromptSubmit', 'harness': 'claude', 'session': 'good', 'at': time.time()}
        (queue / ('a' * 64 + '.json')).write_text(json.dumps(event), encoding='utf-8')
        damaged = [json.dumps(dict(event, at=at)).encode() for at in
                   ('damaged', True, None, 10 ** 100, float('nan'), float('inf'))]
        damaged.extend([b'{incomplete', b'[]', bytes([255]), json.dumps(dict(event, session=[])).encode()])
        for index, raw in enumerate(damaged):
            (queue / (f'{index:064x}.json')).write_bytes(raw)

        result = self.raw(b'', '--drain-queue')
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout), {
            'processed': 1, 'failed': 0, 'pending': 0, 'quarantined': len(damaged)})
        self.assertCountEqual((p.read_bytes() for p in queue.glob('*.invalid')), damaged)
        self.assertEqual(len(list((self.state / 'hook-done').glob('*.json'))), 1)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT session,prompt_at FROM receipt_checkpoints').fetchall(),
                             [('good', event['at'])])
        self.assertEqual(self.invoke({}, extra=['--drain-queue']), {'processed': 0, 'failed': 0, 'pending': 0})
        report = self.cli('doctor')
        self.assertEqual(report['quarantined_hook_events'], len(damaged))
        self.assertEqual(report['status'], 'needs_attention')

    def test_failed_drain_keeps_its_exit_code_and_single_result(self):
        # The foreground reads the worker's exit code to tell a failed sync from a finished one; a drain
        # that failed must not exit 0 or print a second JSON document.
        self.seed()
        self.hook.enqueue_event(self.vault, self.state, self.payload, 'claude')
        (self.state / 'secret-filter.sqlite3').mkdir()  # its health read fails after the source sync
        result = self.raw(b'', '--drain-queue')
        self.assertEqual(result.returncode, 1, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)['failed'], 1)
        self.assertTrue((self.state / 'hook-error.json').exists())

    def test_state_inside_vault_is_refused_without_writing_into_the_vault(self):
        inside = self.vault / '.state'
        result = self.raw(b'{}', state=inside)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Runtime state must be outside vault', result.stderr.decode())
        self.assertFalse(inside.exists())

    # Some harnesses sandbox lifecycle commands: the vault stays readable, the state folder refuses the
    # queue write and the worker spawn. The previous committed index is readable, so it still answers.

    def deny_state_writes(self):
        self.state.chmod(0o555)
        self.addCleanup(self.state.chmod, 0o755)

    def edit_reminder(self, session):
        """The marker a PostToolUse left while the state was still writable."""
        folder = self.state / 'receipt-reminders'
        folder.mkdir()
        marker = folder / (digest(session) + '.edited')
        marker.write_text(json.dumps({'at': time.time()}), encoding='utf-8')
        return marker

    @needs_refused_writes
    def test_a_read_only_state_answers_from_the_previous_index(self):
        self.seed()
        # receipt-reminders/ itself still accepts writes, so the reminder could turn Stop into a block.
        edited = self.edit_reminder('ro-stop-edited')
        self.deny_state_writes()
        prompt = self.ask()
        self.assertIn('Synthetic Reviewer', prompt)
        self.assertIn('`beyin.py sync` from a client that can write state', prompt)
        self.assertNotIn('failed or conflicted', prompt)
        for context in (prompt, self.opening('claude', prompt='')):
            self.assertEqual(context.count('state folder is not writable'), 1)
            self.assertIn('previous index', context)
            self.assertNotIn('V3 source sync failed', context)
        unmatched = self.ask('quasar telemetry')  # the note is no search result, so it still reaches the turn
        self.assertIn('state folder is not writable', unmatched)
        self.assertNotIn('Synthetic Reviewer', unmatched)
        for session in ('ro-stop', 'ro-stop-edited'):
            self.assertEqual(self.lifecycle('Stop', session, cwd=str(self.vault)), {})
        self.assertTrue(edited.exists())
        self.assertFalse(edited.with_suffix('.done').exists())
        self.assertFalse((self.state / 'hook-error.json').exists())
        # The index still says internal; the note itself no longer does.
        note = self.vault / 'notes/task.md'
        note.write_text(note.read_text(encoding='utf-8').replace('"internal"', '"private"'), encoding='utf-8')
        for context in (self.ask(), self.opening('claude', prompt='Nebula calibration owner')):
            self.assertIn('state folder is not writable', context)
            self.assertNotIn('Synthetic Reviewer', context)

    @needs_refused_writes
    def test_read_only_state_without_an_index_keeps_the_sync_failure_notice(self):
        self.deny_state_writes()
        context = self.ask()
        self.assertIn('V3 source sync failed', context)
        self.assertIn('cannot run in this client', context)
        self.assertNotIn('this context comes from the previous index', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_stop_still_blocks_a_pending_edit_reminder_in_a_writable_state(self):
        self.seed()
        self.edit_reminder('rw-stop-edited')
        output = self.lifecycle('Stop', 'rw-stop-edited', cwd=str(self.vault))
        self.assertEqual(output['decision'], 'block')
        self.assertIn('Files were edited in this session', output['reason'])

    def test_refused_worker_spawn_falls_back_to_the_previous_index(self):
        self.seed()
        wrapper = self.root / 'refused_spawn_hook.py'
        wrapper.write_text(f'''import runpy, subprocess, sys
sys.path.insert(0, {str(SCRIPTS)!r})
import beyin_v3_preferences
beyin_v3_preferences.claim_check = lambda *args, **kwargs: True
def refused(*args, **kwargs):
    raise PermissionError(1, 'Operation not permitted')
subprocess.Popen = refused
sys.argv[0] = {str(HOOK)!r}
runpy.run_path({str(self.launcher)!r}, run_name='__main__')
''', encoding='utf-8')
        self.env.pop('BEYIN_V3_NO_SPAWN')
        context = self.ask(script=wrapper)
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('could not start its sync worker', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_non_permission_write_failure_keeps_the_417_notice(self):
        # A full disk is a real sync failure, not a read-only client: no previous index, no refusal note.
        self.seed()
        wrapper = self.root / 'enospc_hook.py'
        wrapper.write_text(f'''import importlib.util, sys
sys.path.insert(0, {str(SCRIPTS)!r})
sys.argv = [{str(HOOK)!r}] + sys.argv[1:]
spec = importlib.util.spec_from_file_location('hook_under_test', {str(HOOK)!r})
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
def refused(*args, **kwargs):
    raise OSError({errno.ENOSPC}, 'enospc')
hook.enqueue_event = refused
hook.main()
''', encoding='utf-8')
        context = self.ask(script=wrapper)
        self.assertIn('V3 source sync failed', context)
        self.assertIn('Run the local CLI doctor', context)
        self.assertNotIn('metadata remains queued', context)
        self.assertEqual(self.queued(), [])
        self.assertNotIn('state folder is not writable', context)
        self.assertNotIn('Synthetic Reviewer', context)
        diagnostic = self.cli('doctor')['hook-error.json']
        self.assertEqual(set(diagnostic), {'at', 'error', 'errno'})
        self.assertEqual((diagnostic['error'], diagnostic['errno']), ('OSError', errno.ENOSPC))

    def test_write_refusal_classification_keeps_other_failures(self):
        refused = self.hook.permission_refused
        for expected, codes in ((True, (errno.EPERM, errno.EACCES, errno.EROFS)),
                                (False, (errno.ENOSPC, errno.ENOENT, errno.EIO, errno.EBUSY))):
            for code in codes:
                with self.subTest(errno=code):
                    self.assertIs(refused(OSError(code, os.strerror(code))), expected)
        # Windows raises these with errno unset (or mapped): access denied, write protected; then
        # sharing violation, lock violation.
        for expected, codes in ((True, (5, 19)), (False, (32, 33))):
            for winerror in codes:
                with self.subTest(winerror=winerror):
                    error = OSError(0, 'synthetic')
                    error.winerror = winerror
                    self.assertIs(refused(error), expected)
        self.assertFalse(refused(RuntimeError('synthetic')))


if __name__ == '__main__':
    unittest.main()
