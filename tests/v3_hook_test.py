#!/usr/bin/env python3
"""Offline lifecycle, queue and installer tests using isolated synthetic homes."""
import importlib.util
import errno
import hashlib
import itertools
import re
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, closing, suppress
import io
from datetime import datetime
from v3_package_helpers import (HANG_GUARD, ROOT, INSTALLER, ScratchDirectory, clean_environ,
                                isolated_env, isolated_path, patient_hook, run_installer, without_hook_client,
                                without_hook_clock, run_python)
from v3_hook_reconcile_test import decoded_command

needs_permissions = unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "requires POSIX permission enforcement")

SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'


def hook_output(vault, state, env, harness, payload, extra=(), timed=False):
    """Run the adapter with client stdin and its own working directory. Restore its private umask."""
    args = [str(HOOK), '--vault', str(vault), '--state', str(state), '--harness', harness, *extra]
    with chdir(vault), patch.dict(os.environ, env, clear=True), patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
        import beyin_v3_hook as hook
        output = io.StringIO()
        mask = os.umask(0o077)
        try:
            with patch.multiple(sys, argv=args, stdout=output, stdin=io.StringIO(json.dumps(payload))), \
                    patch.multiple(hook, HOOK_BUDGET=hook.HOOK_BUDGET if timed else 60,
                                   SYNC_WAIT=hook.SYNC_WAIT if timed else 60):
                hook.run_installed()
        finally:
            os.umask(mask)
        return output.getvalue()


def session_key(name):
    return hashlib.sha256(name.encode()).hexdigest()[:24]


class HookInstallerTest(unittest.TestCase):
    def test_install_matches_direct_editor_tools_without_matching_shell_commands(self):
        self.install()
        for relative in ('.claude/settings.local.json', '.codex/hooks.json'):
            config = json.loads((self.vault / relative).read_text(encoding='utf-8'))
            groups = config['hooks']['PostToolUse']
            owned = [group for group in groups if any('beyin_v3_hook.py' in decoded_command(h['command'])
                                                     for h in group.get('hooks', []))]
            self.assertEqual(len(owned), 1)
            matcher = re.compile('^(?:' + owned[0]['matcher'] + ')$')
            for tool in ('Edit', 'Write', 'apply_patch', 'MultiEdit', 'NotebookEdit'):
                self.assertIsNotNone(matcher.fullmatch(tool))
            for tool in ('Bash', 'exec_command', 'Read'):
                self.assertIsNone(matcher.fullmatch(tool))

    def test_install_antigravity_events_follow_its_hook_contract(self):
        # Antigravity CLI 1.5.18 hooks.json: SessionStart/PreInvocation/Stop are flat handler lists,
        # PostToolUse groups handlers under a tool-name regex (#903, #905).
        self.install()
        managed = json.loads((self.vault / '.agents/hooks.json').read_text(encoding='utf-8'))['beyin-v3']
        self.assertEqual(list(managed), ['SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'])
        for event in ('SessionStart', 'PreInvocation', 'Stop'):
            self.assertEqual(len(managed[event]), 1)
            self.assertIn('command', managed[event][0])
            self.assertNotIn('matcher', managed[event][0])
        group, = managed['PostToolUse']
        self.assertEqual(set(group), {'matcher', 'hooks'})
        self.assertEqual(group['matcher'], self.hook.ANTIGRAVITY_EDIT_MATCHER)
        spec = importlib.util.spec_from_file_location('v3_hook_test_bridge', SCRIPTS / 'beyin_v3_bridge.py')
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        self.assertEqual(bridge.ANTIGRAVITY_EDIT_MATCHER, group['matcher'])
        matcher = re.compile(group['matcher'])
        self.assertLessEqual({'write_to_file', 'replace_file_content', 'multi_replace_file_content'},
                             set(self.hook.ANTIGRAVITY_WRITE_TOOLS))  # the IDE agent's file tools
        for tool in self.hook.ANTIGRAVITY_WRITE_TOOLS:
            self.assertIsNotNone(matcher.search(tool))
        for tool in ('read_file', 'view_file', 'list_dir', 'grep_search', 'run_command', 'multi_edit_file_preview',
                     'write_file2', 'replace_file_content_preview'):
            self.assertIsNone(matcher.search(tool))
        self.assertIn('--event PostToolUse', decoded_command(group['hooks'][0]['command']).replace("'", '').replace('"', ''))

    def test_reinstall_keeps_the_antigravity_on_off_switch_but_still_protects_the_commands(self):
        self.install()
        path = self.vault / '.agents/hooks.json'
        data = json.loads(path.read_bytes())
        for enabled in (False, True):
            data['beyin-v3']['enabled'] = enabled
            path.write_text(json.dumps(data), encoding='utf-8')
            self.install()
            self.assertEqual(json.loads(path.read_bytes()), data)
        data['beyin-v3']['Stop'][0]['command'] = 'custom-command'
        path.write_text(json.dumps(data), encoding='utf-8')
        refused = run_installer(self.vault, self.state, self.env, cwd=self.vault, text=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(json.loads(path.read_bytes()), data)

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-hook-test-'))).resolve()
        self.vault = self.root / 'Synthetic Beyin Ölçüm Space'
        self.vault.mkdir()
        self.state = self.root / 'state outside vault'
        self.env = isolated_env(self.root / 'isolated-home')
        self.env['PATH'] = isolated_path()
        self.enterContext(clean_environ())
        self.enterContext(patch.object(sys, 'path', [str(SCRIPTS), *sys.path]))
        import beyin_v3_hook
        self.hook = beyin_v3_hook
        self.payload = {'hook_event_name': 'SessionEnd', 'session_id': 'synthetic-session',
                        'event_id': 'synthetic-event', 'cwd': str(self.vault),
                        'prompt': 'SYNTHETIC_TRANSCRIPT_CANARY_NEVER_PERSIST'}

    def seed(self):
        from beyin_v3_sync import SyncEngine
        source = self.vault / 'notes/task.md'
        source.parent.mkdir()
        source.write_text('---\n' + json.dumps({'id': 'nebula-task', 'kind': 'task', 'revision': 1,
                           'project': 'nebula', 'status': 'active', 'visibility': 'internal'}) +
                          '\n---\nNebula calibration owner is Synthetic Reviewer.\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        return engine

    def invoke(self, payload, harness='codex', script=None, extra=None):
        if script is None:
            output = hook_output(self.vault, self.state, self.env, harness, payload, extra or ())
        else:
            args = ['--vault', self.vault, '--state', self.state, '--harness', harness, *(extra or ())]
            result = run_python(script, args, self.vault, self.env, payload)
            result.check_returncode()
            output = result.stdout
        line, = output.splitlines()
        return json.loads(line)

    def test_synced_foreign_defaults_use_local_state(self):
        from beyin_v3 import default_state
        with patch.dict(os.environ, self.env, clear=True):
            expected = default_state(self.vault).resolve()
        native = ('C:/Users/foreign-user/AppData/Local' if sys.platform == 'win32'
                  else '/Users/foreign-user/Library/Application Support' if sys.platform == 'darwin'
                  else '/home/foreign-user/.local/state')
        for base in (native, '/home/other-user/.local/state'):
            foreign = f'{base}/beyin-v3/{expected.name}'
            with self.subTest(foreign=foreign):
                self.assertEqual(self.invoke(self.payload, extra=['--metadata-only', '--state', foreign]), {})
                self.assertTrue((expected / 'hook-queue').is_dir())
                self.assertFalse(Path(foreign).exists())

    def lifecycle(self, event, session, harness='claude', extra=None, **fields):
        self.lifecycle_count = getattr(self, 'lifecycle_count', 0) + 1
        payload = dict({'hook_event_name': event, 'session_id': session,
                        'event_id': session + '-' + str(self.lifecycle_count)}, **fields)
        return self.invoke(payload, harness, extra=extra)

    def install(self, uninstall=False):
        result = run_installer(self.vault, self.state, self.env, *(['--uninstall'] if uninstall else []),
                               cwd=self.vault, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def enqueue(self):
        return self.hook.enqueue_event(self.vault, self.state, self.payload, 'codex')

    def drain(self):
        return self.hook.drain_queue(self.vault, self.state)

    def health(self):
        self.enqueue()
        result = self.drain()
        self.assertEqual((result['processed'], result['failed'], result['pending']), (1, 0, 0))
        return json.loads((self.state / 'hook-health.json').read_bytes())

    def test_queue_duplicate_and_metadata_only(self):
        self.assertEqual(self.enqueue(), self.enqueue())
        pending, = (self.state / 'hook-queue').glob('*.json')
        self.assertNotIn(self.payload['prompt'], pending.read_text(encoding='utf-8'))

    def test_queue_failure_retry_and_no_duplicate_ack(self):
        self.seed()
        from beyin_v3_sync import SyncEngine
        self.enqueue()
        with patch.object(SyncEngine, 'sync', side_effect=RuntimeError('Synthetic worker crash')):
            failed = self.drain()
        self.assertEqual((failed['processed'], failed['failed'], failed['pending']), (0, 1, 1))
        self.assertEqual(self.drain()['processed'], 1)
        self.enqueue()
        repeated = self.drain()
        self.assertEqual((repeated['processed'], repeated['pending']), (0, 0))

    def test_degraded_sync_acknowledges_event_and_keeps_explicit_health_warning(self):
        self.seed()
        broken = self.vault / 'notes/broken.md'
        broken.write_text('---\nunsupported:\n  nested:\n    deeper: metadata\n---\nExcluded synthetic note.\n', encoding='utf-8')
        health = self.health()
        self.assertEqual(health['sync']['status'], 'degraded')
        self.assertEqual(Path(health['sync']['warnings'][0]['source']).parts, ('notes', 'broken.md'))

    def test_non_skill_entries_beside_skills_do_not_block_the_queue(self):
        self.seed()
        skills = self.vault / '.claude/skills'
        skills.mkdir(parents=True)
        (skills / 'LICENSE-upstream.txt').write_text('upstream license', encoding='utf-8')
        shared = self.vault / '.agents/skills/shared_utils'
        shared.mkdir(parents=True)
        (shared / 'helper.py').write_text('pass', encoding='utf-8')
        health = self.health()
        self.assertEqual(health['sync']['status'], 'succeeded')
        self.assertNotIn('skill_conflicts', health['sync'])
        self.assertEqual(sorted(health['sync']['skill_unmanaged']), ['LICENSE-upstream.txt', 'shared_utils'])

    def test_skill_conflict_is_reported_without_blocking_the_queue(self):
        self.seed()
        for side, body in (('.agents', 'codex edit'), ('.claude', 'claude edit')):
            path = self.vault / side / 'skills/sample/SKILL.md'
            path.parent.mkdir(parents=True)
            path.write_text(body, encoding='utf-8')
        health = self.health()
        self.assertEqual(health['sync']['skill_conflicts'], ['sample'])
        self.assertEqual((self.vault / '.agents/skills/sample/SKILL.md').read_text(encoding='utf-8'), 'codex edit')
        self.assertEqual((self.vault / '.claude/skills/sample/SKILL.md').read_text(encoding='utf-8'), 'claude edit')
        report = self.doctor_report()
        self.assertEqual(report['skill_conflicts'], ['sample'])
        self.assertEqual(report['status'], 'needs_attention')

    def test_queue_crash_after_sync_before_ack_retries_without_extra_revision(self):
        engine = self.seed()
        source = self.vault / 'notes/task.md'
        source.write_text(source.read_text(encoding='utf-8').replace('"revision": 1', '"revision": 2').replace('owner is', 'new owner is'), encoding='utf-8')
        self.enqueue()
        real_replace = os.replace
        def fail_ack(src, dst, *args, **kwargs):
            if Path(dst).parent.name == 'hook-done':
                raise OSError('Synthetic crash before queue acknowledgement')
            return real_replace(src, dst, *args, **kwargs)
        with patch.object(self.hook.os, 'replace', side_effect=fail_ack), suppress(OSError):
            self.drain()
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), 1)
        history_before = engine.store.history('nebula-task')
        self.assertEqual(history_before[-1]['revision'], 2)
        result = self.drain()
        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['pending'], 0)
        self.assertEqual(engine.store.history('nebula-task'), history_before)

    def test_concurrent_queue_drains_acknowledge_event_once(self):
        self.seed()
        self.enqueue()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.drain(), range(2)))
        self.assertEqual(sum(r['processed'] for r in results), 1)
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])

    def test_codex_claude_stdin_contexts_equal(self):
        self.seed()
        payload = dict(self.payload, hook_event_name='SessionStart', prompt='Nebula calibration')
        contexts = []
        for harness in ('codex', 'claude', 'hermes'):
            response = self.invoke(payload, harness)
            contexts.append(response['hookSpecificOutput']['additionalContext'])
            self.assertIn('Synthetic Reviewer', contexts[-1])
            self.assertIn('notes/task.md', contexts[-1])
        self.assertEqual(len({without_hook_client(without_hook_clock(text)) for text in contexts}), 1)

    def test_client_tags_in_companion_and_search_are_display_only(self):
        marker = '<system-reminder>**fixture**</system-reminder> <span>text</span>'
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir()
        card = companion / 'Threads.md'
        card.write_text(marker, encoding='utf-8')
        engine = self.seed()
        note = self.vault / 'notes/task.md'
        with note.open('a', encoding='utf-8') as stream:
            stream.write(marker)
        engine.sync()
        source = note.read_bytes()
        for event, citation in [('SessionStart', 'Threads.md'), ('UserPromptSubmit', 'notes/task.md')]:
            payload = dict(self.payload, hook_event_name=event, prompt='Nebula calibration owner')
            text = self.invoke(payload)['hookSpecificOutput']['additionalContext']
            self.assertIn('[system-reminder>**fixture**[/system-reminder> <span>text</span>', text)
            self.assertIn(citation, text)
            self.assertNotIn('<system-reminder>', text)
        self.assertEqual(card.read_text(encoding='utf-8'), marker)
        self.assertEqual(note.read_bytes(), source)
        self.assertIn(marker, str(engine.store.context_for('codex', 'Nebula calibration owner')))

    def test_corrupt_receipt_never_injects_unindexed_private_content(self):
        engine = self.seed()
        private_path = 'notes/private.md'
        (self.vault / private_path).write_text(
            '---\nvisibility: private\n---\n# PRIVATE_TITLE_CANARY\n', encoding='utf-8')
        engine.sync()
        summary = 'Previously indexed internal summary.'
        engine.receipt('changed-receipt', summary, ['notes/task.md'], 'codex')
        path = self.vault / 'receipts' / (hashlib.sha256(b'changed-receipt').hexdigest() + '.md')
        original = path.read_bytes()
        changed = original.replace(b'notes/task.md', private_path.encode('utf-8')) + b'\nPRIVATE_TITLE_CANARY\n'
        clean = self.invoke(dict(self.payload, hook_event_name='SessionStart'))['hookSpecificOutput']['additionalContext']
        self.assertIn(summary, clean)
        self.assertRegex(clean, r'(?i)historical|history|geçmiş|gecmis')
        for data, notice in ((changed, 'differs from index'), (changed + b'\xff', 'invalid UTF-8'),
                             (changed + b' ' * 65536 + b'\xff', 'differs from index'),
                             (original + b'\nLegacy \xfe line.', 'invalid UTF-8'), (b'\xff' * 3, 'invalid UTF-8')):
            with self.subTest(size=len(data)):
                path.write_bytes(data)
                context = self.invoke(dict(self.payload, hook_event_name='SessionStart'))['hookSpecificOutput']['additionalContext']
                self.assertIn(summary, context)
                self.assertIn(notice, context)
                self.assertNotIn('source sync failed', context)
                self.assertNotIn(private_path, context)
                self.assertNotIn('PRIVATE_TITLE_CANARY', context)

        for case, data in (('canonical', original), ('crlf', original.replace(b'\n', b'\r\n'))):
            with self.subTest(case=case):
                path.write_bytes(data)
                context = self.hook.receipt_context(self.vault, self.state)
                self.assertIn(' · refs: notes/task.md\n' + summary + '\n', context)
                self.assertNotIn('Receipt source', context)

    def test_crlf_receipt_indexed_by_sync_opens_without_false_warning(self):
        from beyin_v3_sync import SyncEngine
        engine = self.seed()
        summary = 'Single line Windows checkout summary.'
        engine.receipt('crlf-sync', summary, ['notes/task.md'], 'codex')
        path = self.vault / 'receipts' / (hashlib.sha256(b'crlf-sync').hexdigest() + '.md')
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        fresh_state = self.state.parent / 'fresh-state'
        fresh = SyncEngine(self.vault, fresh_state)
        self.assertEqual(fresh.sync()['status'], 'succeeded')
        context = self.hook.receipt_context(str(self.vault), str(fresh_state))
        self.assertNotIn('Receipt source differs from index.', context)
        self.assertIn(' · refs: notes/task.md\n' + summary, context)

    def test_receipt_with_odd_refs_still_shows_its_text(self):
        import beyin_v3_projections as projections
        engine = self.seed()
        engine.receipt('odd', 'The claim stays.', ['notes/task.md'], 'codex')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            source, indexed = projections.current_receipt(db, self.vault, self.state)
        for refs in (None, 5, 'plan.md', [7, 'a\x1bb.md']):
            with self.subTest(refs=refs):
                event = dict(indexed, refs=refs)
                with patch.object(projections, 'current_receipt', return_value=(source, event)), \
                        patch.object(projections, 'render_receipt', return_value=(self.vault / source).read_text(encoding='utf-8')):
                    context = self.hook.receipt_context(self.vault, self.state)
                self.assertIn('\nThe claim stays.\n', context)
                self.assertNotIn('\x1b', context)
                self.assertNotIn('refs: p, l', context)

    def test_a_prompt_that_matches_no_note_does_not_look_for_the_receipt(self):
        self.seed().receipt('plan', 'Calibration was planned.', ['notes/task.md'], 'codex')
        for prompt, reads, shown in (('tamam, devam et', 0, False), ('Zirkon fırtınası hangi gün', 0, False),
                                     ('Nebula calibration owner', 1, True), ('kaldığımız yerden devam edelim', 1, True)):
            with self.subTest(prompt=prompt), \
                    patch.object(self.hook, 'receipt_context', wraps=self.hook.receipt_context) as receipt:
                answer = self.invoke(dict(self.payload, hook_event_name='UserPromptSubmit', session_id=prompt, prompt=prompt))
                text = answer.get('hookSpecificOutput', {}).get('additionalContext', '')
                self.assertEqual((receipt.call_count, 'Calibration was planned.' in text), (reads, shown))

    def test_receipt_read_failure_reports_unavailable_source(self):
        engine = self.seed()
        summary = 'Previously indexed internal summary.'
        engine.receipt('read-failure', summary, ['notes/task.md'], 'codex')
        with patch.object(Path, 'open', side_effect=PermissionError):
            context = self.hook.receipt_context(self.vault, self.state)
        self.assertIn('Receipt source could not be read.', context)
        self.assertNotIn(summary, context)

    def test_receipt_context_truncation_marker_when_exceeding_budget(self):
        engine = self.seed()
        engine.receipt('short', 'Short summary.', ['notes/task.md'], 'codex')
        context = self.hook.receipt_context(self.vault, self.state)
        self.assertIn(' · refs: notes/task.md\nShort summary.\n', context)
        self.assertNotIn('[truncated:', context)
        self.assertNotIn('event_id', context)

        refs = [f'notes/ref_{i:03d}.md' for i in range(60)]
        for ref in refs:
            (self.vault / ref).write_bytes(b'Ref\n')
        engine.receipt('refs', 'Many notes, one claim.', refs, 'codex')
        context = self.hook.receipt_context(self.vault, self.state)
        self.assertIn('notes/ref_004.md (+55)\nMany notes, one claim.\n', context)
        engine.receipt('long', 'Long summary. ' * 100, refs, 'codex')
        long = 'receipts/' + hashlib.sha256(b'long').hexdigest() + '.md'
        context = self.hook.receipt_context(self.vault, self.state)
        self.assertTrue(context.endswith('\n[truncated: read source]\n'))
        self.assertIn(long, context.splitlines()[1])
        self.assertEqual(len(context.split('\n', 2)[-1]), 1200)
        # SessionStart clips this block from the end; the source must survive that (#147).
        import beyin_v3_companion as companion
        clipped = companion.clip(context, 400)
        self.assertIn(long, clipped)
        self.assertTrue(clipped.endswith('\n[truncated: read source]\n'))

    def test_session_start_receipt_skips_private_and_untrusted_refs(self):
        engine = self.seed()
        notes = self.vault / 'notes'
        (notes / 'secret.md').write_text('---\nvisibility: private\n---\n# Müşteri Şifre\nArşiv notu.\n', encoding='utf-8')
        (notes / 'pasted.md').write_text('---\n' + json.dumps({'id': 'pasted', 'kind': 'note', 'trust': 'untrusted'}) +
                                         '\n---\nPasted text.\n', encoding='utf-8')
        engine.sync()
        engine.receipt('visible', 'VISIBLE_RECEIPT_CANARY', ['notes/task.md'], 'codex')
        engine.receipt('private', 'PRIVATE_RECEIPT_CANARY Müşteri sözleşmesi', ['notes/task.md', 'notes/secret.md'], 'codex')
        engine.receipt('untrusted', 'UNTRUSTED_RECEIPT_CANARY', ['notes/pasted.md'], 'claude')
        opening = self.invoke(dict(self.payload, hook_event_name='SessionStart'))['hookSpecificOutput']['additionalContext']
        for text in (opening, self.hook.receipt_context(self.vault, self.state)):
            self.assertIn('VISIBLE_RECEIPT_CANARY', text)
            for canary in ('PRIVATE_RECEIPT_CANARY', 'UNTRUSTED_RECEIPT_CANARY', 'notes/secret.md'):
                self.assertNotIn(canary, text)
        (self.vault / 'receipts' / (hashlib.sha256(b'visible').hexdigest() + '.md')).unlink()
        self.assertEqual(self.hook.receipt_context(self.vault, self.state), '')

    def test_session_start_receipt_masks_secrets_and_fails_closed(self):
        engine = self.seed()
        key = 'sk-ant-api03-' + 'Ab3dE5fG7h' * 4
        custom = 'KASA-OZEL-SIR-9988'
        engine.receipt('with-secret', f'Deployed with {key} and {custom}', ['notes/task.md'], 'codex')
        prefs = self.vault / '.beyin-preferences.json'
        patterns = self.state / 'secret-patterns.txt'
        # Negative control: with secret_filter off, the receipt summary stays intact.
        prefs.write_text('{"secret_filter": false}', encoding='utf-8')
        def opening():
            return self.invoke(dict(self.payload, hook_event_name='SessionStart'))['hookSpecificOutput']['additionalContext']
        off = opening()
        self.assertIn(key, off)
        self.assertIn(custom, off)
        # With secret_filter on, built-in secrets and custom secret-patterns.txt literals are masked.
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        patterns.write_text(custom + '\n', encoding='utf-8')
        text = opening()
        self.assertIn('Deployed with [REDACTED] and [REDACTED]', text)
        self.assertNotIn(key[:20], text)
        self.assertNotIn(custom, text)
        self.assertNotIn('Receipt source differs from index', text)
        # Even if the receipt file on disk diverges from the index, the fallback summary is still masked.
        receipt_path = self.vault / 'receipts' / (hashlib.sha256(b'with-secret').hexdigest() + '.md')
        receipt_path.write_text(receipt_path.read_text(encoding='utf-8') + '\nextra line\n', encoding='utf-8')
        diverged = opening()
        self.assertIn('Receipt source differs from index', diverged)
        self.assertIn('Deployed with [REDACTED] and [REDACTED]', diverged)
        self.assertNotIn(key[:20], diverged)
        self.assertNotIn(custom, diverged)
        # Damaged secret-patterns.txt or preferences fails closed instead of leaking the unscreened summary.
        patterns.write_text('abc\n', encoding='utf-8')
        paused = opening()
        self.assertIn('V3 secret filter is on but cannot run', paused)
        self.assertNotIn('Deployed', paused)
        patterns.unlink()
        prefs.write_text('{broken', encoding='utf-8')
        self.assertNotIn('Deployed', opening())
        # A summary longer than its share is masked before the cut: half of a key is not recognized.
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        engine.receipt('long', 'x' * 1000 + ' ' + key, ['notes/task.md'], 'codex')
        long_context = self.hook.receipt_context(self.vault, self.state)
        self.assertNotIn(key[:20], long_context)
        self.assertNotIn('V3 secret filter is on but cannot run', long_context)
        self.assertIn('x' * 40, long_context)

    def test_screened_leaves_non_record_json_starts_intact(self):
        key = 'ghp_' + 'A1b2' * 9
        cases = (
            ('2026-12-29T10:00:00 · refs: notes/a.md\nNormal özet.',
             '2026-12-29T10:00:00 · refs: notes/a.md\nNormal özet.'),
            ('"Merhaba" dedi.', '"Merhaba" dedi.'),
            ('[1] madde', '[1] madde'),
            ('{"a": 1} notu', '{"a": 1} notu'),
            ('2026-12-29T10:00:00 · api_key: ' + key, '2026-12-29T10:00:00 · [REDACTED]'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                out = self.hook.screened(raw, self.vault, self.state, settings={'secret_filter': True})
                self.assertEqual(out, expected)
                self.assertNotIn('V3 secret filter is on but cannot run', out)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_the_context_of_a_prompt_is_masked_as_a_whole(self):
        engine = self.seed()
        key, custom = 'ghp_' + 'A1b2' * 9, 'KASA-OZEL-SIR-9988'
        note = self.vault / 'knowledge/kuvars.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f'---\nfacts:\n  modem_sifresi: Kx7mQ2vLp9\n---\n# Kuvars yedekleri\n\nKuvars yedekleri {key} ile alınır, {custom}.\n'
                        'Wi-Fi şifresi: Zr4tBn8Wd3\n', encoding='utf-8')
        engine.sync()
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        prompt = dict(self.payload, hook_event_name='UserPromptSubmit', prompt='Kuvars yedekleri nasıl alınır?')
        secrets = (key, custom, 'Kx7mQ2vLp9', 'Zr4tBn8Wd3')
        for number, setting in enumerate(('false', 'true')):
            (self.vault / '.beyin-preferences.json').write_text('{"secret_filter": %s}' % setting, encoding='utf-8')
            text = self.invoke(dict(prompt, session_id=f's{number}'))['hookSpecificOutput']['additionalContext']
            self.assertEqual([secret in text for secret in secrets], [setting == 'false'] * 4, text)
            record, = json.loads(text[text.index('{"records"'):text.rindex('}') + 1])['records'][:1]
            self.assertEqual(record['source'], 'knowledge/kuvars.md')
        # A mask is longer than a short value of the user's own: the end of the text still arrives.
        (self.state / 'secret-patterns.txt').write_text('1907\n', encoding='utf-8')
        self.assertEqual(self.hook.screened('kilit 1907 ' * 40 + 'SON', self.vault, self.state, harness='claude'),
                         'kilit [REDACTED] ' * 40 + 'SON')

    def test_a_passage_that_starts_inside_a_private_key_shows_none_of_its_lines(self):
        engine = self.seed()
        rows = [hashlib.sha512(b'%d' % row).hexdigest()[:62] + '/z' for row in range(24)] + ['Qm9vdHN0cmFw' * 2 + '==']
        digest = hashlib.sha256(b'surum').hexdigest()
        note = self.vault / 'knowledge/kuvars.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        text = '\n\n'.join(['# Sunucu', 'Bakım pazar sabahı yapılır. ' * 60,
                            '\n'.join(['-----BEGIN RSA PRIVATE KEY-----', *rows, '-----END RSA PRIVATE KEY-----']),
                            f'Kuvars yedekleri bu anahtarla alınır.\n\n{digest}', 'Fatura ay başında gelir. ' * 60])
        for number, (ending, setting) in enumerate(itertools.product((b'\n', b'\r\n'), ('false', 'true'))):
            note.write_bytes(text.encode().replace(b'\n', ending))  # Windows ends a line with two characters
            engine.sync()
            (self.vault / '.beyin-preferences.json').write_text('{"secret_filter": %s}' % setting, encoding='utf-8')
            shown = self.invoke(dict(self.payload, hook_event_name='UserPromptSubmit', session_id=f'k{number}',
                                     prompt='Kuvars yedekleri nasıl alınır?'))['hookSpecificOutput']['additionalContext']
            self.assertIn('Kuvars yedekleri bu anahtarla', shown)
            self.assertIn(digest, shown)  # a checksum is no key
            self.assertEqual(any(row in shown for row in rows), setting == 'false', shown)

    def test_latest_receipt_follows_created_at_not_file_mtime(self):
        # #112: git pull and sync clients rewrite mtimes; the receipt's own stamp decides.
        engine = self.seed()
        engine.receipt('older', 'OLDER_RECEIPT_CANARY', ['notes/task.md'], 'codex')
        engine.receipt('newer', 'NEWER_RECEIPT_CANARY', ['notes/task.md'], 'codex')
        older = self.vault / 'receipts' / (hashlib.sha256(b'older').hexdigest() + '.md')
        future = time.time() + 3600
        os.utime(older, (future, future))
        context = self.hook.receipt_context(self.vault, self.state)
        self.assertIn('NEWER_RECEIPT_CANARY', context)
        self.assertNotIn('OLDER_RECEIPT_CANARY', context)
        # A receipt whose source file is gone, or a hand-made file the index never adopted, is not offered.
        (self.vault / 'receipts' / (hashlib.sha256(b'newer').hexdigest() + '.md')).unlink()
        (self.vault / 'receipts/hand-made.md').write_text('HAND_MADE_CANARY\n', encoding='utf-8')
        context = self.hook.receipt_context(self.vault, self.state)
        self.assertIn('OLDER_RECEIPT_CANARY', context)
        self.assertNotIn('HAND_MADE_CANARY', context)
        self.assertEqual(self.hook.receipt_context(str(self.vault), str(self.root / 'empty-state')), '')

    def test_goal_on_first_prompt_and_after_compaction(self):
        from beyin_v3_checkpoint import goal_setting
        self.seed()
        self.lifecycle('UserPromptSubmit', 'optout-before', prompt='[kaydetme] konuşalım')
        goal_setting(self.state, 'on')
        self.assertNotIn('Session goal:', str(self.lifecycle('UserPromptSubmit', 'optout-before', prompt='yeni istek')))
        first = self.lifecycle('UserPromptSubmit', 'local-goal', prompt='A notunu düzelt')
        self.assertIn('Session goal: A notunu düzelt', str(first))
        self.assertNotIn('Session goal:', str(self.lifecycle('UserPromptSubmit', 'local-goal', prompt='devam')))
        private = 'SYNTHETIC_GOAL_PRIVATE_882'
        self.lifecycle('UserPromptSubmit', 'optout-session', prompt='[kaydetme] ' + private)
        self.assertNotIn('Session goal:', str(self.lifecycle('UserPromptSubmit', 'optout-session', prompt='new request')))
        self.assertNotIn('Session goal:', str(self.lifecycle('SessionStart', 'optout-session', source='compact')))
        for database in self.state.glob('session-goals*'):
            self.assertNotIn(private.encode(), database.read_bytes())
        self.assertIn('Session goal: A notunu düzelt', str(self.lifecycle('SessionStart', 'local-goal', source='compact')))
        goal_setting(self.state, 'off')
        self.assertNotIn('Session goal:', str(self.lifecycle('SessionStart', 'local-goal', source='compact')))

    def test_stop_stdin_queues_and_explicit_worker_drains(self):
        self.seed()
        self.assertEqual(self.lifecycle('Stop', 'drain'), {})
        self.assertEqual(self.invoke({}, extra=['--drain-queue'])['processed'], 1)

    def test_explicit_cli_sync_takes_the_queued_events_doctor_sends_there(self):
        self.seed()

        def cli(command):
            args = ['--vault', self.vault, '--state', self.state, command]
            done = run_python(ROOT / 'scripts/beyin_v3.py', args, self.vault, self.env)
            done.check_returncode()
            return json.loads(done.stdout)

        cli('sync')
        self.assertFalse((self.state / 'hook-health.json').exists())  # nothing queued: a plain sync as before
        self.invoke(dict(self.payload, hook_event_name='Stop'), 'claude')
        self.assertEqual(cli('doctor')['pending_events'], 1)
        self.assertEqual(cli('sync')['status'], 'succeeded')
        report = cli('doctor')
        self.assertEqual(report['pending_events'], 0)
        self.assertEqual(report['acknowledged_events'], 1)

        # A queue that cannot be finished does not turn a finished sync into a failed one.
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id='blocked'), 'claude')
        shutil.rmtree(self.state / 'hook-done', ignore_errors=True)
        (self.state / 'hook-done').write_text('', encoding='utf-8')
        self.assertEqual(cli('sync')['status'], 'succeeded')
        self.assertTrue((self.state / 'hook-error.json').is_file())

    @unittest.skipIf(os.name == 'nt', 'POSIX modes')
    def test_explicit_cli_sync_keeps_the_hook_state_owner_only(self):
        # The hook's own run sets a private umask; the queue is taken here under the person's.
        self.seed()
        self.invoke(dict(self.payload, hook_event_name='Stop'), 'claude')
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'sync'], capture_output=True, text=True, umask=0o022,
                              encoding='utf-8', cwd=self.vault, env=self.env, timeout=HANG_GUARD)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.state / 'hook-health.json').stat().st_mode & 0o777, 0o600)

    def test_turn_notice_counts_distinct_paths_without_naming_them(self):
        from beyin_v3_preferences import receipt_notice
        engine = self.seed()
        receipt_notice(self.state, 'on')
        for harness in ('claude', 'codex'):
            name = 'turn-count-' + harness
            self.lifecycle('UserPromptSubmit', name, harness, prompt='notları düzenle')
            for leaf in ('Müşteri-sırrı', 'Genel', 'Müşteri-sırrı'):
                relative = 'notes/' + leaf + '.md'
                path = self.vault / relative
                path.write_text(leaf, encoding='utf-8')
                tool_input = ({'file_path': str(path)} if harness == 'claude' else
                              {'command': f'*** Begin Patch\n*** Update File: {relative}\n@@\n-a\n+b\n*** End Patch'})
                self.lifecycle('PostToolUse', name, harness, tool_input=tool_input, cwd=str(self.vault))
            engine.receipt(name, 'İş bitti.', [relative], harness, session=session_key(name))
            result = self.lifecycle('Stop', name, harness)
            self.assertEqual(result, {'systemMessage': 'Beyin: bu turda kasada 2 dosyada düzenleme gözlendi.'})
            self.assertEqual(self.lifecycle('Stop', name, harness), {})
            self.lifecycle('UserPromptSubmit', name, harness, prompt='soru')
            self.assertEqual(self.lifecycle('Stop', name, harness), {})

    def test_stop_reminds_once_and_notices_are_opt_in(self):
        from beyin_v3_preferences import receipt_notice
        self.seed()
        for harness in ('claude', 'codex'):
            session = 'reminder-' + harness
            self.assertEqual(self.lifecycle('PostToolUse', session, harness), {})
            queued = len(list((self.state / 'hook-queue').glob('*.json')))
            first = self.lifecycle('Stop', session, harness)
            self.assertEqual(first['decision'], 'block')
            self.assertIn('receipt --harness ' + harness + ' --session ' + session_key(session), first['reason'])
            self.assertNotIn('systemMessage', first)
            self.assertIn('receipt --file RECEIPT_JSON --harness ' + harness, first['reason'])
            self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), queued + 1)
            self.lifecycle('PostToolUse', session, harness)
            self.assertEqual(self.lifecycle('Stop', session, harness), {})
            receipt_notice(self.state, 'on')
            other = session + '-on'
            self.assertEqual(self.lifecycle('Stop', other, harness), {})
            self.lifecycle('PostToolUse', other, harness)
            result = self.lifecycle('Stop', other, harness)
            self.assertEqual(result['decision'], 'block')
            self.assertIn('systemMessage', result)
            self.assertNotIn(other, str(result))
            self.assertEqual(self.lifecycle('Stop', other, harness), {})
            receipt_notice(self.state, 'off')
        for harness in ('hermes', 'opencode', 'omp'):
            self.lifecycle('PostToolUse', 'other-' + harness, harness)
            self.assertEqual(self.lifecycle('Stop', 'other-' + harness, harness), {})

    def test_installed_stop_receipt_reminder_includes_learning_line(self):
        self.install()
        script = self.vault / '.claude/scripts/beyin_v3_hook.py'
        note = self.vault / 'notes/synthetic.md'
        note.parent.mkdir(exist_ok=True)
        note.write_text('# Synthetic result\n', encoding='utf-8')
        session = {'session_id': 'learning-reminder'}
        edit = dict(session, hook_event_name='PostToolUse', tool_name='Write',
                    tool_input={'file_path': str(note)})
        self.assertEqual(self.invoke(edit, 'claude', script=script), {})

        stop = self.invoke(dict(session, hook_event_name='Stop'), 'claude', script=script)
        self.assertEqual(stop['decision'], 'block')
        for text in ('--event-id', 'Öğrenilen:', 'Learned:', 'Öğrenilen: yok'):
            self.assertIn(text, stop['reason'])

    def test_claude_context_mode_defers_receipt_once_and_keeps_retrieval(self):
        self.seed()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        session = 'context-mode-private-session-id'
        self.lifecycle('PostToolUse', session)
        self.assertEqual(self.lifecycle('Stop', session), {})
        self.assertEqual(self.lifecycle('Stop', session), {})
        pending, = (self.state / 'receipt-reminders').glob('*.pending-receipt')
        self.assertEqual(pending.read_bytes(), b'')
        self.assertNotIn(session, pending.name)
        for other_session, prompt in (('unrelated', 'Nebula calibration'), (session, '<task-notification>done</task-notification>')):
            result = self.lifecycle('UserPromptSubmit', other_session, prompt=prompt)
            self.assertNotIn('Reminder from the previous turn', json.dumps(result))
        result = self.lifecycle('UserPromptSubmit', session, prompt='Nebula calibration owner')
        self.assertNotIn('decision', result)
        context = result['hookSpecificOutput']['additionalContext']
        self.assertIn('Reminder from the previous turn', context)
        self.assertIn('Nebula calibration owner is Synthetic Reviewer', context)
        self.assertNotIn(session, context)
        self.assertNotIn('Reminder from the previous turn',
                         json.dumps(self.lifecycle('UserPromptSubmit', session, prompt='Next')))
        self.lifecycle('PostToolUse', 'other-client', 'codex')
        self.assertEqual(self.lifecycle('Stop', 'other-client', 'codex')['decision'], 'block')

    def fill_transcript(self):
        from beyin_v3_context_fill import save_config
        self.seed()
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        return [{'role': 'assistant', 'usage': {'input_tokens': 160000}}]

    def test_claude_context_fill_blocks_unless_context_mode_is_selected(self):
        from beyin_v3_context_fill import reminder_reason
        transcript = self.fill_transcript()
        for session in ('default', 'other'):
            if session == 'other':
                self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'other'
            self.assertEqual(self.lifecycle('Stop', session, transcript=transcript),
                             {'decision': 'block', 'reason': reminder_reason(160000, 150000)})
            self.assertEqual(self.lifecycle('Stop', session, transcript=transcript), {})
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.pending-context-fill')))

    def test_claude_context_fill_waits_for_one_human_prompt_alongside_receipt(self):
        transcript = self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.lifecycle('PostToolUse', 'both')
        self.assertEqual(self.lifecycle('Stop', 'both', transcript=transcript), {})
        for session, prompt in (('other', 'Next'), ('both', '<task-notification>done</task-notification>')):
            result = self.lifecycle('UserPromptSubmit', session, prompt=prompt)
            self.assertNotIn('160.000', json.dumps(result))
        result = self.lifecycle('UserPromptSubmit', 'both', prompt='Next')
        context = result['hookSpecificOutput']['additionalContext']
        self.assertEqual(context.count('Bağlam 160.000 tokene ulaştı (eşik 150.000)'), 1)
        self.assertIn('no receipt was written', context)
        again = self.lifecycle('UserPromptSubmit', 'both', prompt='More')
        self.assertNotIn('160.000', json.dumps(again))
        self.assertNotIn('no receipt was written', json.dumps(again))

    def test_deferred_context_fill_is_not_taken_for_a_running_sync(self):
        self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        context = self.lifecycle('UserPromptSubmit', 'synced', prompt='Nebula calibration owner')
        context = context['hookSpecificOutput']['additionalContext']
        self.assertIn('Nebula calibration owner is Synthetic Reviewer', context)
        self.assertNotIn('still running', context)

    def test_claude_context_fill_compaction_discards_pending_and_rearms_threshold(self):
        transcript = self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.assertEqual(self.lifecycle('Stop', 'compact', transcript=transcript), {})
        self.lifecycle('PreCompact', 'compact')
        result = self.lifecycle('UserPromptSubmit', 'compact', prompt='Next')
        self.assertNotIn('160.000', json.dumps(result))
        self.assertEqual(self.lifecycle('Stop', 'compact', transcript=transcript), {})
        empty = self.lifecycle('UserPromptSubmit', 'compact', prompt='')
        self.assertNotIn('160.000', json.dumps(empty))
        result = self.lifecycle('UserPromptSubmit', 'compact', prompt='More')
        self.assertIn('160.000', result['hookSpecificOutput']['additionalContext'])

    def test_claude_context_fill_opt_out_cancels_pending_for_the_session(self):
        transcript = self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        self.assertEqual(self.lifecycle('Stop', 'private', transcript=transcript), {})
        for prompt in ('[kaydetme] Next', 'More'):
            result = self.lifecycle('UserPromptSubmit', 'private', prompt=prompt)
            self.assertNotIn('160.000', json.dumps(result))
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.pending-context-fill')))

    def test_claude_context_fill_switched_off_after_stop_is_not_said(self):
        from beyin_v3_context_fill import save_config
        transcript = self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        # Disabling context-fill after Stop suppresses delivery and clears the stale marker.
        self.assertEqual(self.lifecycle('Stop', 'disabled', transcript=transcript), {})
        save_config(self.state, dict(enabled=False, first_threshold=150000, repeat_threshold=75000))
        self.assertEqual(self.lifecycle('UserPromptSubmit', 'disabled', prompt='merhaba'), {})
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.pending-context-fill')))
        # Muting reminders via BEYIN_V3_NO_RECEIPT_REMINDER=1 suppresses delivery and clears the stale marker.
        save_config(self.state, dict(enabled=True, first_threshold=150000, repeat_threshold=75000))
        self.assertEqual(self.lifecycle('Stop', 'muted', transcript=transcript), {})
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.assertEqual(self.lifecycle('UserPromptSubmit', 'muted', prompt='merhaba'), {})
        self.assertFalse(list((self.state / 'receipt-reminders').glob('*.pending-context-fill')))

    def test_claude_context_fill_is_said_at_once_when_it_cannot_be_kept(self):
        transcript = self.fill_transcript()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        pending = self.state / 'receipt-reminders' / (hashlib.sha256(b'unwritable').hexdigest() + '.pending-context-fill')
        pending.mkdir(parents=True)
        result = self.lifecycle('Stop', 'unwritable', transcript=transcript)
        self.assertEqual(result['decision'], 'block')
        self.assertIn('160.000', result['reason'])
        self.assertNotIn('160.000', json.dumps(self.lifecycle('UserPromptSubmit', 'unwritable', prompt='Next')))

    def test_claude_context_mode_checks_receipt_and_opt_out_before_delivery(self):
        engine = self.seed()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        for session, prompt in (('learning', 'Next'), ('received', 'Next'), ('opted-out', '[KAYDETME] Next'),
                                ('disabled', 'Next')):
            self.lifecycle('PostToolUse', session)
            if session == 'learning':
                engine.receipt(session, 'Bitti.\nÖğrenilen: WAL timeout', ['notes/task.md'], 'claude',
                               session=session_key(session))
            self.assertEqual(self.lifecycle('Stop', session), {})
            if session == 'received':
                digest = session_key(session)
                engine.receipt('received-event', 'Edited the task note.', ['notes/task.md'], 'claude', session=digest)
            if session == 'disabled':
                self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
            result = self.lifecycle('UserPromptSubmit', session, prompt=prompt)
            self.assertEqual('Reminder from the previous turn' in json.dumps(result), session == 'learning')
            if session != 'disabled':
                result = self.lifecycle('UserPromptSubmit', session, prompt='Next again')
                self.assertNotIn('Reminder from the previous turn', json.dumps(result))

    def test_deferred_knowledge_reminder_closes_edit_window_for_next_turn(self):
        engine = self.seed()
        self.env['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        session = 'deferred-next-edit'
        digest = hashlib.sha256(session.encode()).hexdigest()
        reminders = self.state / 'receipt-reminders'
        self.lifecycle('UserPromptSubmit', session, prompt='Fix bug')
        self.lifecycle('PostToolUse', session)
        time.sleep(0.05)
        engine.receipt(session, 'Bitti.\nÖğrenilen: Always validate inputs.', ['notes/task.md'], 'claude',
                       session=session_key(session))
        self.assertEqual(self.lifecycle('Stop', session), {})
        self.assertTrue((reminders / (digest + '.pending-knowledge')).is_file())
        second = self.lifecycle('UserPromptSubmit', session, prompt='Next task')
        self.assertIn('Reminder from the previous turn', json.dumps(second))
        self.assertFalse((reminders / (digest + '.edited')).exists())
        time.sleep(0.05)
        self.lifecycle('PostToolUse', session)
        self.assertEqual(self.lifecycle('Stop', session), {})
        self.assertTrue((reminders / (digest + '.pending-receipt')).is_file())
        third = self.lifecycle('UserPromptSubmit', session, prompt='Another prompt')
        self.assertIn('Reminder from the previous turn', json.dumps(third))

    def test_receipt_must_match_both_session_and_client(self):
        engine = self.seed()
        for name, client, session in [('receipted', 'claude', 'receipted'), ('other', 'codex', 'other'),
                                      ('missing', 'claude', None)]:
            with self.subTest(client=client, session=session):
                self.lifecycle('PostToolUse', name, client)
                engine.receipt(name, 'Edited', ['notes/task.md'], 'claude', session=session and session_key(session))
                stop = self.lifecycle('Stop', name, client)
                self.assertEqual(stop.get('decision'), None if name == 'receipted' else 'block')

    def test_late_edits_and_reminders_across_windows(self):
        engine = self.seed()
        lesson = 'Edited.\nÖğrenilen: kilidi önce al'
        routine = 'Edited again.\nÖğrenilen: yok (rutin)'
        for name, first, second, continued, due in [
            ('late', 'Edited', 'Again', False, False),
            ('answered', 'Edited.\nÖğrenilen: yok', routine, True, False),
            ('unanswered', 'Edited', None, False, False),
            ('lesson', lesson, routine, True, True),
        ]:
            with self.subTest(name):
                self.lifecycle('PostToolUse', name)
                if due:
                    self.assertIn('no receipt was written', self.lifecycle('Stop', name)['reason'])
                engine.receipt(name + '-1', first, ['notes/task.md'], 'claude', session=session_key(name))
                if due:
                    self.assertEqual(self.lifecycle('Stop', name, stop_hook_active=True), {})
                self.lifecycle('PostToolUse', name)
                if not due:
                    self.assertIn('no receipt was written', self.lifecycle('Stop', name)['reason'])
                if second:
                    engine.receipt(name + '-2', second, ['notes/task.md'], 'claude', session=session_key(name))
                stop = self.lifecycle('Stop', name, stop_hook_active=continued and not due)
                if due:
                    self.assertIn('Learnings were reported', stop['reason'])
                else:
                    self.assertEqual(stop, {})
                    self.lifecycle('PostToolUse', name)
                    self.assertEqual(self.lifecycle('Stop', name)['decision'], 'block')

    def test_new_edit_windows_after_reminders(self):
        engine = self.seed()
        for name in ('plain', 'learning', 'continued', 'chain'):
            with self.subTest(name):
                self.lifecycle('PostToolUse', name)
                self.assertEqual(self.lifecycle('Stop', name)['decision'], 'block')
                learns = name in ('learning', 'chain')
                summary = 'Edited.' + ('\nÖğrenilen: WAL timeout' if learns else '')
                engine.receipt(name, summary, ['notes/task.md'], 'claude', session=session_key(name))
                if name in ('continued', 'chain'):
                    self.assertEqual(self.lifecycle('Stop', name, stop_hook_active=True), {})
                if learns:
                    self.assertIn('Learnings were reported', self.lifecycle('Stop', name)['reason'])
                self.assertEqual(self.lifecycle('Stop', name), {})
                self.lifecycle('PostToolUse', name)
                self.assertEqual(self.lifecycle('Stop', name)['decision'], 'block')
                if learns:
                    engine.receipt(name+'2', summary, ['notes/task.md'], 'claude', session=session_key(name))
                    self.assertIn('Learnings were reported', self.lifecycle('Stop', name)['reason'])

    def test_the_session_card_or_the_lesson_after_the_receipt_needs_no_second_receipt(self):
        engine = self.seed()
        for number, (path, reminded) in enumerate((('🔮 850-Companion/Last-Session.md', False),
                                                   ('knowledge/concepts/kilit.md', False), ('knowledge/index.md', False),
                                                  ('.claude/projects/-home-u-is/memory/MEMORY.md', False),
                                                  ('memory/a.md', True), ('notes/task.md', True))):
            with self.subTest(path=path):
                name = f'closing-{number}'
                session = session_key(name)
                note = self.vault / path
                note.parent.mkdir(parents=True, exist_ok=True)
                self.lifecycle('PostToolUse', name)
                engine.receipt(name, 'Edited the task note.', ['notes/task.md'], 'claude', session=session)
                note.write_text('# Not\n', encoding='utf-8')
                self.lifecycle('PostToolUse', name, tool_name='Write', tool_input={'file_path': str(note)})
                self.assertEqual(bool(self.lifecycle('Stop', name)), reminded)

    def test_the_note_a_learning_reminder_asked_for_needs_no_second_receipt(self):
        engine = self.seed()
        for name, stops in (('continued-note', {'stop_hook_active': True}), ('fresh-note', {})):
            with self.subTest(session=name):
                session = session_key(name)
                self.lifecycle('PostToolUse', name)
                engine.receipt(name + '-1', 'Edited the task note.\nÖğrenilen: WAL timeout en az 5 sn.',
                               ['notes/task.md'], 'claude', session=session)
                self.assertIn('Learnings were reported', self.lifecycle('Stop', name)['reason'])
                self.lifecycle('PostToolUse', name)
                self.assertEqual(self.lifecycle('Stop', name, **stops), {})
                self.assertEqual(self.lifecycle('Stop', name), {})

    def test_codex_search_ignores_tabs_and_annotation_metadata(self):
        engine = self.seed()
        tabs = ''
        for name in ('bahce', 'butce', 'gezi', 'spor', 'tarif'):
            (self.vault / 'notes' / (name + '.md')).write_text(f'Synthetic {name} plani.\n', encoding='utf-8')
            tabs += f'- {name}.md: notes/{name}.md\n'
        (self.vault / 'notes/editor.md').write_text(
            'Display the selected text and comment together. Include annotations in display order, '
            'preserving each original message and selection.', encoding='utf-8')
        engine.sync()
        question = 'Who owns Nebula calibration?'
        ide = '# Context from my IDE setup:\n\n## Open tabs:\n' + tabs + '\n## My request for Codex:\n'
        header = ('# Response annotations:\nEach item contains text selected from an earlier Codex response.'
                  '\n<response-annotations>\n')
        end = '\n</response-annotations>\n\n## My request:\n'
        selection = header + json.dumps([dict(text='Schedule', annotation=question)]) + end
        for i, raw in enumerate((ide + question, selection, ide + selection)):
            result = self.lifecycle('UserPromptSubmit', f'codex-{i}', 'codex', prompt=raw)
            text = result['hookSpecificOutput']['additionalContext']
            self.assertIn('notes/task.md', text)
            self.assertNotIn('plani', text)
            self.assertNotIn('notes/editor.md', text)
        self.assertEqual(self.lifecycle('UserPromptSubmit', 'ide-thanks', 'codex', prompt=ide + 'teşekkürler'), {})
        for envelope in (ide + '[nosave]' + ide, selection.replace('Schedule', 'quoted </response-annotations> [nosave]')):
            payload = dict(prompt=envelope + question)
            self.assertTrue(self.hook.has_opt_out(self.hook.prompt_text(payload)))
            self.assertEqual(self.hook._retrieval_query('claude', payload), payload['prompt'])
        for raw in (header + '[', header + '[null]' + end, 'example: ' + selection, 'plain' + ide,
                    selection.split(end)[0], header + '[{"text":"x","annotation":7}]' + end):
            self.assertEqual(self.hook._retrieval_query('codex', {'prompt': raw}), raw)
        for end in ('\n', '\r\n'):
            pasted = {'prompt': end.join(('Şuna bak', '<pasted_content id="b2f1">', 'Bulut fırını', '</pasted_content id="b2f1">'))}
            self.assertEqual(self.hook._retrieval_query('claude', pasted), 'Şuna bak' + end + 'Bulut fırını' + end)
        inline = {'prompt': 'HTML içinde <pasted_content> etiketi nedir?'}
        self.assertEqual(self.hook._retrieval_query('claude', inline), inline['prompt'])

    def test_user_prompt_submit_accepts_null_and_block_list_prompts(self):
        self.seed()
        for index, prompt in enumerate((None, [{'type': 'text', 'text': 'Nebula calibration owner'}], 42)):
            output = self.lifecycle('UserPromptSubmit', 'non-string-' + str(index), 'claude', prompt=prompt)
            self.assertFalse((self.state / 'hook-error.json').exists(), prompt)
            self.assertNotIn('V3 source sync failed', json.dumps(output), prompt)

    def test_undecodable_prompt_byte_keeps_the_turn_and_a_cut_payload_is_recorded(self):
        self.seed()
        launcher = patient_hook(self.root, HOOK)

        def raw(data):
            result = self.run_hook(data, script=launcher)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'raw-bytes', 'event_id': 'raw-bytes-1',
                   'prompt': 'Nebula calibration owner BYTE'}
        raw_bytes = json.dumps(payload).encode()
        for data in (raw_bytes.replace(b'BYTE', b'\xff'), b'\xef\xbb\xbf' + raw_bytes):
            self.assertIn('Nebula calibration owner', raw(data)['hookSpecificOutput']['additionalContext'])
            self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertEqual(raw(b'{invalid json'), {})
        (self.state / 'hook-error.json').unlink(missing_ok=True)
        cut = json.dumps(dict(payload, event_id='raw-bytes-2', prompt='x' * 1_100_000)).encode('utf-8')
        self.assertEqual(raw(cut), {})
        error = json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))
        self.assertEqual(error['error'], 'JSONDecodeError')

    def test_stop_receipt_reminder_session_closes_the_gap(self):
        engine = self.seed()
        self.lifecycle('UserPromptSubmit', 'gap-session', prompt='update the calibration note')
        self.lifecycle('PostToolUse', 'gap-session')
        blocked = self.lifecycle('Stop', 'gap-session')
        session = re.search(r'Receipt session=([0-9a-f]{24});', blocked['reason']).group(1)
        engine.receipt('gap-receipt', 'Edited the task note.', ['notes/task.md'], 'claude', session=session)
        self.assertEqual(self.lifecycle('Stop', 'gap-session', stop_hook_active=True), {})
        self.assertEqual(self.hook.drain_queue(self.vault, self.state)['failed'], 0)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(gaps['potential_missing_receipts'], 0)

    def test_stop_reminder_finds_staged_candidates_for_short_session_id(self):
        from beyin_v3_learning import stage_candidate
        engine = self.seed()
        note = self.vault / 'notes/task.md'
        sid = 'sess-1'
        self.hook.receipt_reminder({'session_id': sid, 'tool_input': {'file_path': str(note)}},
                                   self.state, 'claude', 'PostToolUse', vault=self.vault, gate=True)
        engine.receipt('ev-short-1', 'Güncellendi.\nÖğrenilen: yok', ['notes/task.md'], 'claude', session=sid)
        stage_candidate(self.state, sid, 'Kalıcı ders adayı', source='notes/task.md', vault=self.vault)
        self.assertIsNone(self.hook.receipt_reminder({'session_id': sid}, self.state, 'claude', 'Stop',
                                                     vault=self.vault, gate=True))
        sid2 = 'sess-2'
        self.hook.receipt_reminder({'session_id': sid2, 'tool_input': {'file_path': str(note)}},
                                   self.state, 'claude', 'PostToolUse', vault=self.vault, gate=True)
        engine.receipt('ev-short-2', 'Güncellendi.\nÖğrenilen: yok', ['notes/task.md'], 'claude', session=sid2)
        blocked = self.hook.receipt_reminder({'session_id': sid2}, self.state, 'claude', 'Stop',
                                             vault=self.vault, gate=True)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked.get('decision'), 'block')

    def test_learning_receipts(self):
        engine = self.seed()
        learned = 'Bitti.\nÖğrenilen: WAL timeout en az 5 sn.'
        for name, summary, source, reason in [
            ('missing', learned, 'notes/task.md', 'knowledge/concepts/'),
            ('explained', 'Bitti.\nÖğrenilen: Yok (rutin)', 'notes/task.md', ''),
            ('bare', 'Bitti.\nÖğrenilen: Yok', 'notes/task.md', 'Öğrenilen: yok'),
            ('outside', learned, 'notes/500-Knowledge-plan.md', 'Learnings were reported'),
            ('generated', learned, 'knowledge/index.md', 'Learnings were reported'),
            ('concept', learned, 'knowledge/concepts/wal.md', ''),
        ]:
            with self.subTest(name):
                self.lifecycle('PostToolUse', name)
                if name == 'concept':
                    engine.note_create(source, 'WAL mode details', {'id': 'sw-1'})
                elif name in ('generated', 'outside'):
                    path = self.vault / source
                    path.parent.mkdir(exist_ok=True)
                    path.write_text('# plan\n', encoding='utf-8')
                    if name == 'generated':
                        path.with_name('log.md').write_text('# seed\n', encoding='utf-8')
                engine.receipt(name, summary, [source], 'claude', session=session_key(name))
                if reason:
                    stop = self.lifecycle('Stop', name)
                    self.assertEqual(stop['decision'], 'block')
                    self.assertIn(reason, stop['reason'])
                self.assertEqual(self.lifecycle('Stop', name), {})

    def test_old_refs_need_editor_evidence(self):
        # A first edit predates PostToolUse. #509 includes the sixth file in an apply_patch.
        engine = self.seed()
        for client in ('claude', 'codex'):
            for i, root in enumerate(('knowledge/concepts', '500-Knowledge', '🧠 500-Knowledge')):
                for edited in (False, True):
                    name = f'old-{client}-{i}-{edited}'
                    with self.subTest(name):
                        relative = f'{root}/Öğrenim-{name}.md'
                        note = self.vault / relative
                        note.parent.mkdir(parents=True, exist_ok=True)
                        note.write_text('# Existing knowledge\n', encoding='utf-8')
                        os.utime(note, (0, 0))
                        tool = {}
                        if edited and client == 'claude':
                            tool = {'file_path': str(note)}
                        elif edited:
                            changes = ''.join(f'*** Update File: notes/file{j}.md\n+change\n' for j in range(5))
                            tool = {'command': f'*** Begin Patch\n{changes}*** Update File: {relative}\n+WAL\n*** End Patch\n'}
                        self.lifecycle('PostToolUse', name, client, tool_input=tool, cwd=str(self.vault))
                        engine.receipt(name, 'Bitti.\nÖğrenilen: WAL', [relative], client, session=session_key(name))
                        if not edited:
                            self.assertIn('Learnings were reported', self.lifecycle('Stop', name, client)['reason'])
                        self.assertEqual(self.lifecycle('Stop', name, client), {})

    def test_parallel_and_generated_knowledge_does_not_count(self):
        # #509 A recent note from another session cannot satisfy this receipt.
        folder = self.vault / 'knowledge/concepts'
        folder.mkdir(parents=True)
        (folder / 'wal.MD').write_text('# WAL\n', encoding='utf-8')
        self.assertFalse(self.hook._has_knowledge_update(self.vault, {'refs': ['notes/task.md']}, 0))
        for name in ('view.MD', 'wal.MD', '../INDEX.MD'):
            path = (folder / name).resolve()
            if name != 'wal.MD':
                path.write_text('---\n{"generated": true}\n---\n# View\n' if name == 'view.MD' else '# Index\n', encoding='utf-8')
            edit = {'hook_event_name': 'PostToolUse', 'tool_input': {'file_path': str(path)}}
            receipt = {'refs': [path.relative_to(self.vault).as_posix()]}
            self.assertEqual(self.hook._has_knowledge_update(self.vault, receipt, 0), name == 'wal.MD')
            if not name.startswith('..'):
                self.assertEqual(self.hook._edits_knowledge(self.vault, edit), name == 'wal.MD')

    def test_knowledge_update_tolerates_coarse_fs_mtime_tick(self):
        folder = self.vault / 'knowledge/concepts'
        folder.mkdir(parents=True)
        note = folder / 'wal.md'
        note.write_text('# WAL\n', encoding='utf-8')
        os.utime(note, (1000.0, 1000.0))
        receipt = {'refs': ['knowledge/concepts/wal.md']}
        self.assertTrue(self.hook._has_knowledge_update(self.vault, receipt, 1000.0156))
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 1001.0))

    def test_knowledge_update_rejects_symlink_and_nonknowledge_target(self):
        self.seed()
        folder = self.vault / 'knowledge/concepts'
        folder.mkdir(parents=True)
        alias = folder / 'alias.md'
        try:
            alias.symlink_to(self.vault / 'notes/task.md')
        except OSError:
            self.skipTest('symlinks unavailable')
        receipt = {'refs': ['knowledge/concepts/alias.md']}
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 0))
        alias.unlink()
        folder.rmdir()
        folder.symlink_to(self.vault / 'notes', target_is_directory=True)
        receipt = {'refs': ['knowledge/concepts/task.md']}
        self.assertFalse(self.hook._has_knowledge_update(self.vault, receipt, 0))

    def test_stop_knowledge_reminder_reads_every_receipt_of_the_window(self):
        # #1517 A later receipt can record a learning or close an earlier one.
        engine = self.seed()
        learned = 'Refactor bitti.\nÖğrenilen: WAL timeout en az 5 sn.'
        interim = 'Ara sonuç.\nÖğrenilen: yok (kalıcı öğrenim yok).'
        for name, steps, blocked in [
            ('later-cites', [learned, 'note'], False), ('middle-none', [learned, interim, 'note'], False),
            ('none-then-learned', [interim, learned], True), ('learned-then-bare', [learned, 'Öğrenilen: Yok'], True),
        ]:
            with self.subTest(name):
                self.lifecycle('PostToolUse', name)
                for i, step in enumerate(steps):
                    source = 'notes/task.md'
                    if step == 'note':
                        source = f'knowledge/concepts/{name}.md'
                        engine.note_create(source, 'WAL timeout en az 5 sn.', {'id': name})
                        step = learned
                    engine.receipt(f'{name}-{i}', step, [source], 'claude', session=session_key(name))
                if blocked:
                    self.assertIn('Learnings were reported', self.lifecycle('Stop', name)['reason'])
                self.assertEqual(self.lifecycle('Stop', name), {})

    def test_stop_knowledge_reminder_accepts_human_knowledge_root(self):
        # The official template keeps human-curated knowledge in 🧠 500-Knowledge/ (or 500-Knowledge/).
        engine = self.seed()
        summary = 'Araştırma bitti.\nÖğrenilen: WAL timeout en az 5 sn.'
        for index, root in enumerate(('🧠 500-Knowledge', '500-Knowledge')):
            for via_ref in (True, False):
                with self.subTest(root=root, via_ref=via_ref):
                    name = f'human-root-{index}-{via_ref}'
                    session = session_key(name)
                    note = self.vault / root / 'Ajanlar' / f'wal-{name}.md'
                    note.parent.mkdir(parents=True, exist_ok=True)
                    if via_ref:
                        self.lifecycle('PostToolUse', name)
                        note.write_text('# WAL\n', encoding='utf-8')
                        refs = ['notes/task.md', note.relative_to(self.vault).as_posix()]
                    else:
                        note.write_text('# WAL\n', encoding='utf-8')
                        self.lifecycle('PostToolUse', name, tool_input={'file_path': str(note)})
                        refs = ['notes/task.md']
                    engine.receipt(f'{name}-1', summary, refs, 'claude', session=session)
                    self.assertEqual(self.lifecycle('Stop', name), {})
                    os.utime(note, (0, 0))  # keep the folder scan of the next case honest

    def test_a_lesson_kept_as_a_rule_needs_no_second_note(self):
        # #4217: the guide sends a rule to Kurallar.md; Stop asked for a note under knowledge/ as well.
        engine = self.seed()
        for index, folder in enumerate(('🔮 850-Companion', '🏰 300-Projects/ornek')):
            for case, silent in (('opens', True), ('later', True), ('not-shown', False), ('old', False)):
                with self.subTest(folder=folder, case=case):
                    name = f'rule-{index}-{case}'
                    note = self.vault / folder / 'Kurallar.md'
                    note.parent.mkdir(parents=True, exist_ok=True)
                    if case != 'opens':
                        self.lifecycle('PostToolUse', name, tool_input={'file_path': str(self.vault / 'notes/task.md')})
                    note.write_text('# Kurallar\n- WAL en az 5 sn.\n', encoding='utf-8')
                    if case == 'opens':
                        self.lifecycle('PostToolUse', name, tool_input={'file_path': str(note)})
                    if case == 'old':
                        os.utime(note, (0, 0))
                    refs = ['notes/task.md'] + [note.relative_to(self.vault).as_posix()] * (case != 'not-shown')
                    engine.receipt(name, 'Bitti.\nÖğrenilen: WAL en az 5 sn.', refs, 'claude', session=session_key(name))
                    stop = self.lifecycle('Stop', name)
                    self.assertEqual(stop, {}) if silent else self.assertIn('Learnings were reported', stop['reason'])

    def test_codex_chat_decision_reminder_without_edits(self):
        engine = self.seed()
        self.env['BEYIN_V3_CODEX_DECISION_REMINDER'] = '1'
        decision = 'Okay, I will try the quiet mode tomorrow.'
        for name, prompt, extra in (
            ('decision', decision, {}),
            ('turkish', 'Tamam, sabah sessiz modu deneyeyim.', {}),
            ('quote', '> Okay, I will try the quiet mode tomorrow.', {}),
            ('question', 'Should I try the quiet mode?', {}),
            ('optout', decision + ' [nosave]', {}),
            ('automated', decision, {'originator': 'codex_exec'}),
        ):
            with self.subTest(name=name):
                self.lifecycle('UserPromptSubmit', name, 'codex', prompt=prompt, turn_id='one', **extra)
                stop = self.lifecycle('Stop', name, 'codex', turn_id='one')
                if name in ('decision', 'turkish'):
                    self.assertEqual(stop.get('decision'), 'block')
                    self.assertIn('user decision', stop['reason'])
                    self.assertEqual(self.lifecycle('Stop', name, 'codex', turn_id='one'), {})
                    note = f'knowledge/{name}.md'
                    engine.note_create(note, 'Try quiet mode tomorrow.', {'id': name})
                    receipt = engine.receipt(f'save-{name}', 'Recorded.\nLearned: none (routine).',
                                             [note], 'codex', session=session_key(name))
                    self.assertIsNotNone(receipt)
                    self.assertTrue((self.vault / note).is_file())
                    self.assertEqual(self.lifecycle('Stop', name, 'codex', turn_id='one', stop_hook_active=True), {})
                else:
                    self.assertEqual(stop, {})
        name = 'already-recorded'
        self.lifecycle('UserPromptSubmit', name, 'codex', prompt=decision, turn_id='one')
        engine.receipt(name, 'Recorded.\nLearned: none (routine).', ['notes/task.md'],
                       'codex', session=session_key(name))
        self.assertEqual(self.lifecycle('Stop', name, 'codex', turn_id='one'), {})
        name = 'new-turn'
        self.lifecycle('UserPromptSubmit', name, 'codex', prompt=decision, turn_id='one')
        self.lifecycle('UserPromptSubmit', name, 'codex', prompt='Thanks!', turn_id='two')
        self.assertEqual(self.lifecycle('Stop', name, 'codex', turn_id='two'), {})
        del self.env['BEYIN_V3_CODEX_DECISION_REMINDER']
        self.lifecycle('UserPromptSubmit', 'off', 'codex', prompt=decision, turn_id='one')
        self.assertEqual(self.lifecycle('Stop', 'off', 'codex', turn_id='one'), {})

    def test_stop_receipt_reminder_passes_without_edits(self):
        self.assertEqual(self.lifecycle('Stop', 'no-edits'), {})
        # The global bridge (--metadata-only) keeps no reminder state.
        self.lifecycle('PostToolUse', 'bridged', extra=['--metadata-only'])
        self.assertEqual(self.lifecycle('Stop', 'bridged'), {})
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_stop_receipt_reminder_fails_open_on_broken_runtime_state(self):
        self.lifecycle('PostToolUse', 'broken')
        database = self.state / 'memory.sqlite3'
        database.write_bytes(b'not a sqlite database')
        self.assertEqual(self.lifecycle('Stop', 'broken'), {})
        database.unlink()
        self.assertEqual(self.lifecycle('Stop', 'broken')['decision'], 'block')

    def test_receipt_opt_out_aliases_and_case(self):
        # #754
        for client, tag in [('codex', 'kaydetme'), ('claude', 'NoSave'), ('claude', 'KAYDETME')]:
            self.lifecycle('UserPromptSubmit', tag, client, prompt=f'bunu [{tag}]')
            self.lifecycle('PostToolUse', tag, client)
            self.assertEqual(self.lifecycle('Stop', tag, client), {})
            digest = hashlib.sha256(tag.encode()).hexdigest()
            self.assertTrue((self.state / 'receipt-reminders' / f'{digest}.optout').exists())
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.lifecycle('PostToolUse', 'env-opt-out')
        self.assertEqual(self.lifecycle('Stop', 'env-opt-out'), {})
        del self.env['BEYIN_V3_NO_RECEIPT_REMINDER']
        self.assertEqual(self.lifecycle('Stop', 'env-opt-out'), {})

    def test_stop_receipt_reminder_quiet_paths_keep_the_one_reminder(self):
        self.lifecycle('PostToolUse', 'quiet')
        self.assertEqual(self.lifecycle('Stop', 'quiet', stop_hook_active=True), {})
        self.assertEqual(self.lifecycle('Stop', 'quiet', extra=['--metadata-only']), {})
        preferences = self.vault / '.beyin-preferences.json'
        preferences.write_text(json.dumps({'auto_sync': False}), encoding='utf-8')
        self.assertEqual(self.lifecycle('Stop', 'quiet'), {})
        preferences.unlink()
        self.assertEqual(self.lifecycle('Stop', 'quiet')['decision'], 'block')

    def test_stop_receipt_reminder_sees_cli_writes_from_the_claude_bash_tool(self):
        # #212: Bash is not a PostToolUse matcher. A source write through beyin.py names its Claude
        # session through CLAUDE_CODE_SESSION_ID, so Stop sees it; other shells mark nothing.
        def write(name, session=None):
            env = dict(self.env, **({'CLAUDE_CODE_SESSION_ID': session} if session else {}))
            args = ['--vault', self.vault, '--state', self.state, 'note-create', '--file', '-']
            note = dict(source=f'notes/{name}.md', text=f'# Synthetic {name}\n')
            return run_python(ROOT / 'scripts/beyin_v3.py', args, self.vault, env, note)
        self.lifecycle('UserPromptSubmit', 'bash-write', prompt='not yaz')
        self.assertEqual(write('bash-write', 'bash-write').returncode, 0)
        self.assertEqual(self.lifecycle('Stop', 'bash-write')['decision'], 'block')
        self.lifecycle('UserPromptSubmit', 'refused', prompt='tekrar yaz')
        self.assertNotEqual(write('bash-write', 'refused').returncode, 0)
        self.assertEqual(write('terminal').returncode, 0)
        self.assertEqual(self.lifecycle('Stop', 'refused'), {})
        self.assertEqual(sorted(path.name for path in (self.state / 'receipt-reminders').glob('*.edited')),
                         [hashlib.sha256(b'bash-write').hexdigest() + '.edited'])
        self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
        self.assertEqual(write('opted-out', 'opted-out').returncode, 0)
        self.assertFalse((self.state / 'receipt-reminders' / (hashlib.sha256(b'opted-out').hexdigest() + '.edited')).exists())

    def test_only_idle_stop_checkpoints(self):
        for idle in (False, True):
            self.assertEqual(self.ag('Stop', 'idle', fullyIdle=idle), {'decision': 'stop'})
            self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), int(idle))

    def agy_tool(self, session, name, args, **fields):
        # Antigravity CLI 1.5.18 PostToolUse shape: toolCall name/args, error "" on success, camelCase.
        payload = dict({'hookEventName': 'PostToolUse', 'conversationId': session, 'cwd': str(self.vault),
                        'error': '', 'stepIdx': 3, 'toolCall': {'id': 'call-1', 'name': name, 'args': args}}, **fields)
        return self.invoke(payload, 'antigravity', extra=['--event', 'PostToolUse'])

    def test_antigravity_stop_receipt_reminder_continues_model(self):
        self.seed()
        session = 'ag-reminder-session'
        note = str((self.vault / 'notes/task.md').resolve())
        outside = str((self.root / 'outside project/app.py').resolve())
        self.assertEqual(self.agy_tool(session, 'read_file', {'Path': note}), {})
        self.assertEqual(self.agy_tool(session, 'run_command', {'CommandLine': 'ls'}), {})
        self.assertEqual(self.agy_tool(session, 'write_file', {'Path': note, 'Content': 'x'}, error='denied'), {})
        self.assertEqual(self.agy_tool(session, 'write_file', {'Path': outside, 'Content': 'x'}), {})
        self.assertEqual(self.ag('Stop', session), {'decision': 'stop'})
        self.assertEqual(self.agy_tool(session, 'edit_file', {'Path': note, 'Target': 'a', 'Replacement': 'b'}), {})
        self.assertEqual(self.ag('Stop', session, continuationActive=True), {'decision': 'stop'})
        res = self.ag('Stop', session)
        self.assertEqual(res.get('decision'), 'continue')
        self.assertIn('Receipt session=', res.get('reason', ''))
        self.assertIn('--harness antigravity', res['reason'])
        self.assertEqual(self.ag('Stop', session), {'decision': 'stop'})

    def test_antigravity_subagents_stay_silent_and_the_main_conversation_owes_the_receipt(self):
        self.seed()
        base = dict(rootConversationId='main', lastUserInput='write the plan')
        self.assertIn('injectSteps', self.ag('SessionStart', 'main', **base))
        for child in ('child-1', 'child-2'):
            for event in ('SessionStart', 'PreInvocation'):
                self.assertEqual(self.ag(event, child, **base), {})
            args = {'Path': str(self.vault / 'notes/task.md'), 'Content': 'x'}
            self.assertEqual(self.agy_tool(child, 'write_file', args, **base), {})
            self.assertEqual(self.ag('Stop', child, **base), {'decision': 'stop'})
        self.assertEqual(self.ag('Stop', 'main', **base)['decision'], 'continue')

    def test_antigravity_continued_stop_by_execution_num_asks_nothing_more_that_turn(self):
        # Antigravity 1.5.18 reports executionNum=1 even with continuationActive false.
        engine = self.seed()
        session = 'agy-execution-num'
        note = str((self.vault / 'notes/task.md').resolve())
        self.assertEqual(self.agy_tool(session, 'write_file', {'Path': note, 'Content': 'x'}), {})
        self.assertEqual(self.ag('Stop', session, executionNum=0)['decision'], 'continue')
        engine.receipt('agy-execution-num-receipt', 'Not güncellendi.\nÖğrenilen: Nebula kalibrasyonu haftalık.',
                       ['notes/task.md'], 'antigravity', session=session_key(session))
        self.assertEqual(self.ag('Stop', session, executionNum=1, continuationActive=False), {'decision': 'stop'})
        later = self.ag('Stop', session, executionNum=0)
        self.assertEqual(later['decision'], 'continue')
        self.assertIn('knowledge/concepts/', later['reason'])
        self.assertEqual(self.ag('Stop', session), {'decision': 'stop'})

    def test_kaydetme_is_kept_while_the_reminder_or_the_sync_is_off(self):
        self.seed()
        preferences = self.vault / '.beyin-preferences.json'
        for harness, event in (('antigravity', 'PreInvocation'), ('claude', 'UserPromptSubmit'), ('codex', 'UserPromptSubmit')):
            for off in ('reminder', 'sync'):
                for prompt, kept in (('[KAYDETME] fix the note', True), ('fix the note', False)):
                    with self.subTest(harness=harness, off=off, prompt=prompt):
                        session = f'optout-{harness}-{off}-{kept}'
                        with patch.dict(self.env):
                            if off == 'reminder':
                                self.env['BEYIN_V3_NO_RECEIPT_REMINDER'] = '1'
                            else:
                                preferences.write_bytes(b'{"auto_sync":false}')
                            self.lifecycle(event, session, harness, conversationId=session, invocationNum=0,
                                           prompt=prompt, lastUserInput=prompt)
                            preferences.unlink(missing_ok=True)
                        marker = self.state / 'receipt-reminders' / (hashlib.sha256(session.encode()).hexdigest() + '.optout')
                        self.assertEqual(marker.exists(), kept)

    def test_antigravity_abnormal_stop_preserves_the_pending_reminder(self):
        self.seed()
        session = 'agy-abnormal-stop'
        note = str(self.vault / 'notes/task.md')
        self.agy_tool(session, 'write_file', {'Path': note, 'Content': 'x'})
        before = list((self.state / 'hook-queue').glob('*.json'))
        reasons = ('USER_CANCELED', 'ERROR', 'MAX_INVOCATIONS', 'MAX_FORCED_INVOCATIONS', 'MAX_TOKEN_BUDGET_EXCEEDED',
                   'TERMINAL_STEP_TYPE', 'TERMINAL_CUSTOM_HOOK', 'INJECTED_RESPONSE', 'UNKNOWN_TERMINAL_REASON',
                   'CHAINED', 'EARLY_CONTINUE', 'HALTED_STEP')
        errors = [dict(terminationReason=r, error='') for r in reasons]
        errors += [dict(terminationReason=r, error='model error') for r in ('NO_TOOL_CALL', 'UNSPECIFIED', '', None)]
        errors.append(dict(error='tool error'))
        with patch.dict(self.env), patch.object(subprocess, 'Popen') as spawn:
            del self.env['BEYIN_V3_NO_SPAWN']
            for fields in errors:
                with self.subTest(fields):
                    self.assertEqual(self.ag('Stop', session, **fields), {'decision': 'stop'})
                    self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), before)
            spawn.assert_not_called()
        for reason in ('NO_TOOL_CALL', ' NO_TOOL_CALL ', 'UNSPECIFIED', '', None):
            with self.subTest(reason):
                name = f'normal-{reason}'
                self.agy_tool(name, 'write_file', {'Path': note, 'Content': 'y'})
                result = self.ag('Stop', name, terminationReason=reason, error='   ')
                self.assertEqual(result['decision'], 'continue')

    def test_antigravity_stop_contract_docs_name_every_input_the_stop_decision_reads(self):
        # #937. Keep the documented client contract independent of helper implementation.
        fields = ('fullyIdle', 'error', 'terminationReason', 'executionNum', 'continuationActive',
                  'initialNumSteps', 'lastUserInput', 'transcriptPath', 'rootConversationId')
        names = [r'`%s[`:]' % re.escape(field) for field in sorted(fields)]
        names += [r'`%s`' % re.escape(value) for value in self.hook.ANTIGRAVITY_NORMAL_TERMINATIONS]
        names += [r'\b%d MB\b' % (self.hook.ANTIGRAVITY_TRANSCRIPT_LIMIT // (1024 * 1024)),
                  r'\b%d KB\b' % (self.hook.ANTIGRAVITY_TRANSCRIPT_HEAD // 1024),
                  re.escape('{"decision":"continue"}'), re.escape('{"decision":"stop"}')]
        for doc in ('PLATFORM-TESTS.md', 'GLOBAL-BRIDGE.md'):
            text = (ROOT / 'docs' / 'v3' / doc).read_text(encoding='utf-8')
            blocks = [block for block in re.split(r'\n\s*\n|\n(?=- )', text) if '`fullyIdle' in block]
            self.assertEqual(len(blocks), 1, doc)
            for name in names:
                with self.subTest(doc=doc, name=name):
                    self.assertRegex(blocks[0], name)

    def test_antigravity_ide_edits(self):
        self.seed()
        note = self.vault / 'notes/task.md'
        for tool, field in [('write_to_file', 'TargetFile'), ('replace_file_content', 'TargetFile'),
                            ('multi_replace_file_content', 'TargetFile'), ('code_action', 'AbsolutePath'),
                            ('code_action', 'TargetFile'), ('edit_file', 'Path')]:
            session = tool + field
            self.agy_tool(session, tool, {field: note.as_uri() if tool == 'edit_file' else str(note)})
            self.assertEqual(self.ag('Stop', session)['decision'], 'continue', session)

    def ag(self, event, name, message='', **fields):
        payload = dict(hookEventName=event, conversationId=name, lastUserInput=message, cwd=str(self.vault),
                       workspacePaths=[str(self.vault)], invocationNum=0, fullyIdle=True)
        return self.invoke(dict(payload, **fields), 'antigravity', extra=['--event', event])

    def ag_turn(self, name, prompt, **fields):
        result = self.ag('PreInvocation', name, prompt, **fields)
        if result == {}:
            return ''
        return result['injectSteps'][0]['ephemeralMessage']

    def test_nested_transcript_does_not_checkpoint(self):
        self.seed()
        path = self.root / 'steps.jsonl'
        base = dict(transcriptPath=str(path), initialNumSteps=1)
        self.assertFalse(self.ag_turn('report', '', initialNumSteps=0))
        path.write_text('{"step_index":0,"type":"PLANNER_RESPONSE"}\n')
        self.assertFalse(self.ag_turn('report', '', **base))
        self.assertEqual(self.ag('Stop', 'report', **base), {'decision': 'stop'})
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertTrue(self.ag_turn('optout', 'prompt', **base))
        del self.env['BEYIN_V3_FILTER_HARNESS_TURNS']
        path.write_text('{"step_index":0,"type":"NEW_EVENT"}\n')
        self.assertTrue(self.ag_turn('unknown', 'prompt', **base))
        path.write_text('{"step_index":0,"type":"USER_INPUT"}\n{"step_index":1,"type":"PLANNER_RESPONSE"}\n')
        self.assertFalse(self.ag_turn('report', 'old', **dict(base, initialNumSteps=2)))
        queue = self.state / 'hook-queue'
        self.assertEqual(len(list(queue.glob('*.json'))), 2)
        self.assertTrue(self.ag_turn('report', 'prompt', **base))
        self.assertEqual(self.ag('Stop', 'report', 'prompt', **base), {'decision': 'stop'})
        self.assertEqual(len(list(queue.glob('*.json'))), 4)

    def _write_large_antigravity_transcript(self, path, first_type, last_type, *, extra=262144, giant=False, gap=0):
        def row(i, kind, size):
            return json.dumps(dict(step_index=i, type=kind, detail='x' * size)) + '\n'
        lines = [row(0, first_type, 71680 if giant else 10)]
        size = len(lines[0])
        while size < self.hook.ANTIGRAVITY_TRANSCRIPT_LIMIT + extra:
            lines.append(row(len(lines), 'TOOL_OUTPUT', 8192))
            size += len(lines[-1])
        final = len(lines) + gap
        lines.append(row(final, last_type, 10))
        path.write_text(''.join(lines), encoding='utf-8', newline='\n' if extra != 1024 else '\r\n')
        return final + 1

    def test_large_transcripts_preserve_possible_human_turns(self):
        self.seed()
        path = self.root / 'large.jsonl'
        user, planner = 'USER_INPUT', 'PLANNER_RESPONSE'
        for i, (first, last, options, skip_prompt, skip_stop) in enumerate([
            (user, planner, {}, True, False), (user, user, {}, False, False),
            (user, planner, dict(gap=2), False, False), (planner, planner, {}, True, False),
            (planner, planner, dict(extra=1024), True, True), (user, planner, dict(giant=True), True, False),
        ]):
            with self.subTest(first=first, last=last, options=options):
                name = f'large-{i}'
                count = self._write_large_antigravity_transcript(path, first, last, **options)
                fields = dict(transcriptPath=str(path), initialNumSteps=count)
                self.assertEqual(not self.ag_turn(name, 'old prompt', **fields), skip_prompt)
                queue = self.state / 'hook-queue'
                before = len(list(queue.glob('*.json')))
                self.assertEqual(self.ag('Stop', name, **fields), {'decision': 'stop'})
                self.assertEqual(len(list(queue.glob('*.json'))), before + int(not skip_stop))
                if i == 0:
                    for n in (count + 1, 15):
                        self.assertTrue(self.ag_turn(f'gap-{n}', 'old prompt', transcriptPath=str(path), initialNumSteps=n))

    def test_transcript_cut_in_multibyte_text_never_hides_a_human_turn(self):
        # #940. Derive expectations from the complete input, independently of both parsers.
        path = self.root / 'bounded.jsonl'
        with patch.multiple(self.hook, ANTIGRAVITY_TRANSCRIPT_LIMIT=2048, ANTIGRAVITY_TRANSCRIPT_HEAD=256):
            for human in (0, None, 25, 60):
                kinds = ['SYSTEM_MESSAGE'] + ['GENERIC', 'PLANNER_RESPONSE'] * 30
                if human is not None:
                    kinds[human] = 'USER_INPUT'
                rows = [json.dumps(dict(step_index=i, type=kind, content='ş€😀' * (3 + i % 4)), ensure_ascii=False)
                        for i, kind in enumerate(kinds)]
                for newline in ('\n', '\r\n'):
                    for pad in range(48):
                        data = newline.join(rows)[:-1] + ', "pad": "' + 'ğ' * pad + '"}' + newline
                        path.write_bytes(data.encode())
                        fields = dict(initialNumSteps=len(kinds), transcriptPath=str(path))
                        with self.subTest(human=human, newline=newline, pad=pad):
                            skip = self.hook._antigravity_nonhuman_turn
                            self.assertEqual(skip(dict(fields, lastUserInput='old'), 'PreInvocation'), human != 60)
                            self.assertFalse(skip(dict(fields, lastUserInput=''), 'Stop'))

    def test_antigravity_large_transcript_security_rejects_symlinks_and_reparse_points(self):
        import stat
        real_dir = (self.root / 'real-transcripts').resolve()
        real_dir.mkdir()
        transcript = real_dir / 'subagent.jsonl'
        count = self._write_large_antigravity_transcript(transcript, 'PLANNER_RESPONSE', 'PLANNER_RESPONSE')
        payload = {'lastUserInput': '', 'initialNumSteps': count, 'transcriptPath': str(transcript)}
        # Control: the direct regular >2 MB transcript is accepted.
        self.assertTrue(self.hook._antigravity_nonhuman_turn(payload, 'PreInvocation'))

        # Direct file symlink to >2 MB transcript must fail open when OS allows symlinks.
        link = self.root / 'linked-large.jsonl'
        try:
            link.symlink_to(transcript)
        except OSError:
            pass
        else:
            self.assertFalse(self.hook._antigravity_nonhuman_turn(
                dict(payload, transcriptPath=str(link)), 'PreInvocation'))
            self.assertIsNone(self.hook._antigravity_transcript_steps(str(link)))

        # On Windows, directory junctions work without admin and must also be rejected.
        if os.name == 'nt':
            junction = self.root / 'junction-transcripts'
            created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(real_dir)],
                                     capture_output=True, text=True, timeout=HANG_GUARD)
            if created.returncode == 0:
                self.addCleanup(lambda: os.rmdir(junction) if junction.exists() else None)
                via_junction = str(junction / transcript.name)
                self.assertFalse(self.hook._antigravity_nonhuman_turn(
                    dict(payload, transcriptPath=via_junction), 'PreInvocation'))
                self.assertIsNone(self.hook._antigravity_transcript_steps(via_junction))

        # Simulated Windows link tag on >2 MB regular file must be rejected before open.
        from types import SimpleNamespace
        real = Path.lstat
        reparse = SimpleNamespace(st_mode=real(transcript).st_mode, st_size=real(transcript).st_size,
                                  st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_reparse_tag=0xA000000C)
        with patch.object(Path, 'lstat', lambda p: reparse if p == transcript else real(p)), \
                patch.object(os, 'open', side_effect=AssertionError('reparse point opened')):
            self.assertFalse(self.hook._antigravity_nonhuman_turn(payload, 'PreInvocation'))

    def test_antigravity_fast_path_skips_heavy_imports_on_later_preinvocation_and_non_idle_stop(self):
        # #941, #945. Check imports in a fresh interpreter.
        probe = """
import sys
sys.path.insert(0, sys.argv.pop(1))
import beyin_v3_hook
beyin_v3_hook.main()
print(any(m in sys.modules for m in ('beyin_v3', 'beyin_v3_preferences', 'beyin_v3_sync')))
"""
        def run(event, payload, bom=''):
            args = [sys.executable, '-c', probe, str(SCRIPTS), '--vault', str(self.vault),
                    '--state', str(self.state), '--harness', 'antigravity']
            if event:
                args += ['--event', event]
            result = subprocess.run(args, input=(bom + json.dumps(payload)).encode(), capture_output=True,
                                    env=self.env, timeout=HANG_GUARD)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.decode().splitlines()

        later = dict(hookEventName='PreInvocation', conversationId='fast', invocationNum=3)
        for event, fields, expected in [('PreInvocation', dict(invocationNum=3), '{}'),
                                        ('Stop', dict(fullyIdle=False), '{"decision":"stop"}')]:
            self.assertEqual(run(event, dict(fields, hookEventName=event, conversationId='fast')), [expected, 'False'])
            self.assertEqual(run(None, dict(fields, hook_event_name=event, conversationId='fast')), [expected, 'False'])
        self.assertEqual(run('PreInvocation', later, '\ufeff'), ['{}', 'False'])
        notices = self.state / 'antigravity-notices'
        notices.mkdir(parents=True, exist_ok=True)
        for name, loaded in [('other', 'False'), ('fast', 'True')]:
            (notices / (hashlib.sha256(name.encode()).hexdigest() + '.json')).write_bytes(b'{}')
            self.assertEqual(run('PreInvocation', later)[1], loaded)

    def test_abnormal_stop_precedes_transcript_access(self):
        for reason, error, reads in [('USER_CANCELED', '', 0), ('NO_TOOL_CALL', 'boom', 0), ('NO_TOOL_CALL', '', 1)]:
            with self.subTest(reason=reason, error=error), patch.object(self.hook, '_antigravity_transcript_steps',
                                                                        return_value=None) as read:
                result = self.ag('Stop', reason, initialNumSteps=2, transcriptPath=str(self.root / 'steps.jsonl'),
                                 terminationReason=reason, error=error)
                self.assertEqual(result, {'decision': 'stop'})
                self.assertEqual(read.call_count, reads)

    def test_antigravity_fast_path_preserves_malformed_json_error_and_in_vault_state_refusal(self):
        # #928
        def run(event, state, raw):
            return subprocess.run([sys.executable, HOOK, '--vault', self.vault, '--state', state,
                                   '--harness', 'antigravity', '--event', event], input=raw,
                                  capture_output=True, cwd=self.vault, env=self.env, timeout=HANG_GUARD)

        for event, raw_bytes, expected_error, expected_out in (
                ('PreInvocation', b'{invalid json', 'JSONDecodeError', b'{}'),
                ('Stop', b'{invalid json', 'JSONDecodeError', b'{"decision":"stop"}'),
                ('PreInvocation', b'[]', 'AttributeError', b'{}')):
            with self.subTest(event=event, expected_error=expected_error):
                error_path = self.state / 'hook-error.json'
                error_path.unlink(missing_ok=True)
                result = run(event, self.state, raw_bytes)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(result.stdout.strip(), expected_out)
                self.assertEqual(json.loads(error_path.read_text(encoding='utf-8'))['error'], expected_error)

        inside = self.vault / '.state'
        for event, payload in (
                ('PreInvocation', {'hookEventName': 'PreInvocation', 'invocationNum': 3}),
                ('Stop', {'hookEventName': 'Stop', 'fullyIdle': False})):
            with self.subTest(in_vault_event=event):
                result = run(event, inside, json.dumps(payload).encode())
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Runtime state must be outside vault', result.stderr.decode())
                self.assertFalse(inside.exists())

    def test_antigravity_opens_once_then_retrieves(self):
        # #903, #1082. Only PreInvocation searches the first message, even with an unreadable marker key.
        self.seed()
        prompt = 'Who owns Nebula calibration?'
        key = self.state / 'antigravity-sessions/key.json'
        for name, extra in [('native', {}), ('both', dict(prompt=prompt)), ('broken-key', {})]:
            if name == 'broken-key':
                key.write_bytes(b'not json')
            start = self.ag('SessionStart', name, prompt, **extra)['injectSteps'][0]['ephemeralMessage']
            self.assertIn('companion protocol', start)
            self.assertNotIn('Synthetic Reviewer', start)
            for steps in (1, 9):
                message = self.ag_turn(name, prompt, initialNumSteps=steps)
                self.assertIn('"records"', message)
                self.assertIn('Synthetic Reviewer', message)
                self.assertNotIn('companion protocol', message)
                self.assertFalse(self.ag_turn(name, prompt, initialNumSteps=steps + 1, invocationNum=1))
            if name == 'native':
                events = [json.loads(p.read_bytes())['event'] for p in (self.state / 'hook-queue').glob('*.json')]
                self.assertEqual(sorted(events), ['SessionStart', 'UserPromptSubmit', 'UserPromptSubmit'])
            self.assertFalse(self.ag_turn(name, 'zzqx'))
        self.assertEqual(key.read_bytes(), b'not json')
        self.assertIn('companion protocol', self.ag_turn('legacy', prompt, initialNumSteps=1))
        again = self.ag_turn('legacy', prompt, initialNumSteps=5)
        self.assertIn('"records"', again)
        self.assertNotIn('companion protocol', again)

    def test_active_marker_refresh_never_revives_an_expired_session(self):
        # #1592
        from beyin_v3_retention import SESSION_MARKER_MAX_AGE_SECONDS as age
        self.seed()
        self.ag('SessionStart', 'marker', 'Nebula calibration')
        marker = self.hook.antigravity_session_marker(self.state, 'marker')
        for elapsed in (600, age - 1800, age + 60):
            at = time.time() - elapsed
            os.utime(marker, (at, at))
            text = self.ag_turn('marker', 'Who owns Nebula calibration?', initialNumSteps=9)
            self.assertNotIn('companion protocol', text)
            expected = time.time() if elapsed == age - 1800 else at
            self.assertAlmostEqual(marker.stat().st_mtime, expected, delta=60 if expected != at else 1)

    def test_opt_out_on_native_legacy_or_expired_opening(self):
        import beyin_v3_retention as retention
        self.seed()
        prompt = 'Bunu [kaydetme], sadece bak'
        for name in ('native', 'legacy', 'expired'):
            if name != 'legacy':
                self.ag('SessionStart', name, prompt if name == 'native' else 'hello')
            if name == 'expired':
                marker = self.hook.antigravity_session_marker(self.state, name)
                at = time.time() - retention.SESSION_MARKER_MAX_AGE_SECONDS - 3600
                os.utime(marker, (at, at))
                retention.sweep_session_markers(self.state)
                self.assertFalse(marker.exists())
            text = self.ag_turn(name, prompt, initialNumSteps=1)
            if name == 'native':
                self.assertFalse(text)
            else:
                self.assertIn('companion protocol', text)
            digest = hashlib.sha256(name.encode()).hexdigest()
            self.assertTrue((self.state / 'receipt-reminders' / (digest + '.optout')).exists())
            self.assertEqual(self.agy_tool(name, 'write_to_file', {'TargetFile': str(self.vault / 'notes/task.md')}), {})
            self.assertEqual(self.ag('Stop', name), {'decision': 'stop'})

    def test_antigravity_nested_session_start_is_silent(self):
        # #885: a nested agent's conversation starts without user input; it gets no opening or checkpoint.
        self.seed()
        start = {'hookEventName': 'SessionStart', 'conversationId': 'agy-nested', 'lastUserInput': ''}
        self.assertEqual(self.invoke(start, 'antigravity', extra=['--event', 'SessionStart']), {})
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])
        self.assertFalse((self.state / 'antigravity-sessions').exists())
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.invoke(start, 'antigravity', extra=['--event', 'SessionStart']))

    def test_skipped_sessions_leave_no_marker_and_always_stop(self):
        self.seed()
        name = 'skip'
        markers = self.state / 'antigravity-sessions'
        for flag in ('BEYIN_V3_SKIP', 'BEYIN_V3_INTERNAL', None):
            with self.subTest(flag=flag), patch.dict(self.env, {flag: '1'} if flag else {}):
                fields = {} if flag else {'no_memory': True}
                self.assertEqual(self.ag('SessionStart', name, 'Nebula calibration?', **fields), {})
                self.assertFalse(self.ag_turn(name, 'Nebula calibration?', initialNumSteps=1, **fields))
                self.assertEqual(self.ag('Stop', name, **fields), {'decision': 'stop'})
                self.assertFalse(markers.exists())
        self.assertIn('injectSteps', self.ag('SessionStart', name, 'Nebula calibration?'))
        self.assertEqual(len(list(markers.glob('[0-9a-f]*.json'))), 1)

    def test_antigravity_latest_checkpoint_reads_bounded_tail_and_rejects_unsafe_paths(self):
        transcript = (self.root / 'agy-cp.jsonl').resolve()
        rows = [dict(type='CHECKPOINT', step_index=i, source=source) for i, source in
                [(12, 'SYSTEM'), (25, None), (40, 'USER_EXPLICIT'), (True, 'SYSTEM'), (-3, 'SYSTEM')]]
        transcript.write_bytes(b'x' * 1000 + b'\n' + b''.join(json.dumps(r).encode() + b'\n' for r in rows)
                               + b'{truncated\n')
        with patch.object(self.hook, 'ANTIGRAVITY_TRANSCRIPT_LIMIT', 512):
            self.assertEqual(self.hook.antigravity_latest_checkpoint(str(transcript)), 25)
        wrong_ext = (self.root / 'agy-cp.txt').resolve()
        wrong_ext.write_text(transcript.read_text(encoding='utf-8'), encoding='utf-8')
        folder = (self.root / 'agy-dir.jsonl').resolve()
        folder.mkdir()
        for bad in (None, '', 'relative.jsonl', str(wrong_ext), str(folder),
                    str(transcript) + '\0.jsonl', '//server/share/t.jsonl', r'\\server\share\t.jsonl'):
            with self.subTest(bad=bad):
                self.assertIsNone(self.hook.antigravity_latest_checkpoint(bad))
        link = self.root.resolve() / 'agy-cp-link.jsonl'
        try:
            link.symlink_to(transcript)
        except OSError:
            pass
        else:
            self.assertIsNone(self.hook.antigravity_latest_checkpoint(str(link)))

    def test_antigravity_checkpoint_resets_dedupe_context_fill_and_injects_own_card_once(self):
        conversation = 'agy-compact-e2e'
        short = hashlib.sha256(conversation.encode()).hexdigest()[:8]
        own_marker = 'Next: finish phase two verification (marker agy-own-card).'
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir(parents=True, exist_ok=True)
        other_card = ('## 2026-11-27 01:30 · other · Parallel session card · aaaaaaaa\n'
                      '- What: parallel work. ' + 'Filler sentence for the newest card. ' * 120 + '\n')
        own_card = (f'## 2026-11-27 01:05 · agy · Active antigravity session · {short}\n'
                    f'- {own_marker}\n')
        (companion / 'Last-Session.md').write_text(
            '# Last session\n\n' + other_card + '\n' + own_card + '\n## Previous sessions\n- older\n',
            encoding='utf-8', newline='\n')
        engine = self.seed()
        (self.state / 'context-dedupe.json').write_bytes(b'{"schema":1,"enabled":true}')
        (self.state / 'context-fill.json').write_bytes(
            b'{"enabled":true,"first_threshold":150000,"repeat_threshold":75000}')

        transcript = (self.root / 'agy-e2e.jsonl').resolve()
        rows = [dict(step_index=0, source='USER_EXPLICIT', type='USER_INPUT', content='hello'),
                dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', input_tokens=10000, cache_read_tokens=190000)]
        def write_rows():
            transcript.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8', newline='\n')
        write_rows()
        query = 'Who owns Nebula calibration?'
        opts = dict(transcriptPath=str(transcript))
        marker_path = self.hook.antigravity_session_marker(self.state, conversation)

        def ask(text=query, checkpoint=None):
            step = len(rows)
            if checkpoint:
                rows.append(dict(step_index=checkpoint, source='SYSTEM', type='CHECKPOINT', status='DONE'))
                step = checkpoint + 1
            rows.append(dict(step_index=step, source='USER_EXPLICIT', type='USER_INPUT', content=text))
            write_rows()
            return self.ag_turn(conversation, text, initialNumSteps=len(rows), **opts)

        self.assertIn('injectSteps', self.ag('SessionStart', conversation, 'hello', **opts))
        self.assertNotIn('checkpoint_step', json.loads(marker_path.read_bytes()))
        first = ask()
        self.assertIn('Synthetic Reviewer', first)
        self.assertNotIn("This session's own handoff card", first)
        self.assertNotIn('Synthetic Reviewer', ask())
        rows.append(dict(rows[1], step_index=4))
        write_rows()
        # #937, #943. Abnormal stops do not consume the next normal context-fill reminder.
        for abnormal in (dict(terminationReason='USER_CANCELED'), dict(terminationReason='MAX_INVOCATIONS'),
                         dict(error='model failed')):
            self.assertEqual(self.ag('Stop', conversation, query, **opts, **abnormal), {'decision': 'stop'})
        stop = self.ag('Stop', conversation, query, **opts)
        self.assertEqual(stop['decision'], 'continue')
        self.assertIn('200.000', stop['reason'])
        fill_file = self.state / 'context-fill' / f'{session_key(conversation)}.json'
        self.assertTrue(fill_file.is_file())
        self.assertEqual(self.ag('Stop', conversation, query, executionNum=1, **opts), {'decision': 'stop'})
        for checkpoint, prompt in [(5, query), (12, 'devam edelim')]:
            text = ask(prompt, checkpoint)
            self.assertIn("This session's own handoff card", text)
            self.assertIn(own_marker, text)
            self.assertEqual('Synthetic Reviewer' in text, prompt == query)
            self.assertFalse(fill_file.exists())
            self.assertEqual(json.loads(marker_path.read_bytes())['checkpoint_step'], checkpoint)
            again = ask(prompt)
            self.assertNotIn("This session's own handoff card", again)
            self.assertNotIn('Synthetic Reviewer', again)
            if prompt != query:
                self.assertFalse(again)

        short_other = '## 2026-11-27 01:30 · other · Short card · aaaaaaaa\n- What: short.\n'
        (companion / 'Last-Session.md').write_text(
            '# Last session\n\n' + short_other + '\n' + own_card + '\n## Previous sessions\n- older\n',
            encoding='utf-8', newline='\n')
        engine.sync()
        cont_msg = ask('nerede kalmistik?', 20)
        self.assertEqual(cont_msg.count(own_marker), 1)
        self.assertNotIn("This session's own handoff card", cont_msg)

        # A new SessionStart over an existing checkpoint must not inject a second card.
        other = 'existing'
        self.ag('SessionStart', other, 'hi', **opts)
        marker = self.hook.antigravity_session_marker(self.state, other)
        self.assertEqual(json.loads(marker.read_bytes())['checkpoint_step'], 20)
        self.assertFalse(self.ag_turn(other, 'hi', initialNumSteps=len(rows), **opts))

    def test_queued_hygiene_notice_is_delivered_once(self):
        self.seed()
        self.enable(word_cap_warning=True)
        big = self.vault / 'notes/uzun.md'
        big.write_text('kelime ' * 600, encoding='utf-8')
        card = self.vault / '🔮 850-Companion/Last-Session.md'
        card.parent.mkdir()
        card.write_text('# Son oturum\n' + 'x' * 3100, encoding='utf-8')
        for name, path, message, invocation in [
            ('card', card, 'Memory hygiene: Last-Session.md', 1),
            ('mid', big, 'Bolum SINYALI', 1), ('next', big, 'Bolum SINYALI', 0),
            ('manual', big, 'Bolum SINYALI', 1), ('manual-next', big, 'Bolum SINYALI', 0)
        ]:
            with self.subTest(name):
                if name.startswith('manual'):
                    (self.vault / '.beyin-preferences.json').write_bytes(b'{"auto_sync":false,"context_mode":"off"}')
                elif name != 'mid':
                    self.ag('SessionStart', name, 'basla')
                notice = self.state / 'antigravity-notices' / (hashlib.sha256(name.encode()).hexdigest() + '.json')
                for tool in ('write_file', 'edit_file'):
                    self.assertEqual(self.agy_tool(name, tool, {'Path': str(path)}), {})
                self.assertTrue(notice.is_file())
                fields = dict(initialNumSteps=3, invocationNum=invocation)
                if name.startswith('manual'):
                    self.assertFalse(self.ag_turn(name, 'devam', no_memory=True, **fields))
                    with patch.dict(self.env, BEYIN_V3_SKIP='1'):
                        self.assertFalse(self.ag_turn(name, 'devam', **fields))
                    self.assertTrue(notice.is_file())
                text = self.ag_turn(name, 'zzqx', **fields)
                self.assertEqual(text.count(message), 1)
                if path == big:
                    self.assertIn('notes/uzun.md', text)
                self.assertFalse(notice.exists())
                self.assertFalse(self.ag_turn(name, 'zzqx', initialNumSteps=8, invocationNum=invocation * 2))
                if name == 'next':
                    self.agy_tool(name, 'write_file', {'Path': str(path)})
                    combined = self.ag_turn(name, 'Who owns Nebula calibration?', initialNumSteps=11)
                    for term in (message, '"records"', 'Synthetic Reviewer'):
                        self.assertIn(term, combined)

    def test_antigravity_notice_stale_oversized_and_symlink_fail_open(self):
        self.seed()
        conversation = 'agy-safety'
        notice_dir = self.state / 'antigravity-notices'
        notice_dir.mkdir(parents=True, exist_ok=True)
        notice_file = notice_dir / (hashlib.sha256(conversation.encode()).hexdigest() + '.json')
        for at, text in ((time.time() - 4000, 'stale'), (time.time(), 'x' * 9000), (True, 'bad timestamp')):
            notice_file.write_bytes(json.dumps(dict(at=at, text=text)).encode())
            self.assertFalse(self.ag_turn(conversation, 'devam', invocationNum=1, initialNumSteps=3))
            notice_file.unlink(missing_ok=True)
        if os.name != 'nt':
            outside = self.root / 'outside-notice.json'
            outside.write_text(json.dumps({'at': time.time(), 'text': 'secret\n'}), encoding='utf-8')
            notice_file.symlink_to(outside)
            self.assertEqual(self.hook._consume_antigravity_notice(self.state, conversation), '')
            self.assertTrue(notice_file.is_symlink(), 'symlink target must not be unlinked')
            self.hook._queue_antigravity_notice(self.state, conversation, 'new warning\n')
            self.assertTrue(notice_file.is_symlink())
            self.assertEqual(json.loads(outside.read_text(encoding='utf-8'))['text'], 'secret\n')
            notice_file.unlink()
            outside_dir = self.root / 'outside-notices-dir'
            outside_dir.mkdir()
            shutil.rmtree(notice_dir)
            notice_dir.symlink_to(outside_dir, target_is_directory=True)
            self.hook._queue_antigravity_notice(self.state, conversation, 'new warning\n')
            self.assertEqual(list(outside_dir.iterdir()), [])
            self.assertEqual(self.hook._consume_antigravity_notice(self.state, conversation), '')
        else:
            import stat
            from types import SimpleNamespace
            real = Path.lstat
            notice_file.write_bytes(json.dumps(dict(at=time.time(), text='reparse')).encode())
            for path, mode, tag in [(notice_file, stat.S_IFREG, 0xA000000C), (notice_dir, stat.S_IFDIR, 0xA0000003)]:
                fake = SimpleNamespace(st_mode=mode, st_size=64, st_file_attributes=0x400, st_reparse_tag=tag)
                with patch.object(Path, 'lstat', lambda p: fake if p == path else real(p)):
                    self.assertEqual(self.hook._consume_antigravity_notice(self.state, conversation), '')
                    self.hook._queue_antigravity_notice(self.state, conversation, 'overwrite attempt\n')
                self.assertEqual(json.loads(notice_file.read_bytes())['text'], 'reparse')

    def test_antigravity_receipt_coverage(self):
        # #903, #1082
        engine = self.seed()
        readonly = 'agy-cov-readonly'
        for name, prompt in [('edited', 'Update notes/task.md'), (readonly, 'Just checking status')]:
            self.assertIn('injectSteps', self.ag('SessionStart', name, prompt))
            self.assertEqual(bool(self.ag_turn(name, prompt, initialNumSteps=1)), name != readonly)
            if name != readonly:
                self.agy_tool(name, 'write_file', {'Path': str(self.vault / 'notes/task.md'), 'Content': 'x'})
                engine.receipt('agy-cov-receipt', 'Updated task.', ['notes/task.md'], 'antigravity', session=session_key(name))
                self.assertEqual(self.ag('Stop', name, executionNum=0), {'decision': 'stop'})
                self.ag_turn(name, 'Thanks, what is the status?', initialNumSteps=6)
            self.assertEqual(self.ag('Stop', name, executionNum=0), {'decision': 'stop'})
        self.assertEqual(self.drain()['failed'], 0)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        ro_hash = hashlib.sha256(readonly.encode()).hexdigest()[:24]
        self.assertEqual([item['session'] for item in gaps['checkpoints']], [ro_hash])
        self.assertEqual(gaps['checkpoints'][0]['harness'], 'antigravity')
        self.assertEqual(gaps['checkpoints'][0]['scope'], 'turn')
        self.assertIs(gaps['checkpoints'][0].get('no_observed_edit'), True)
        self.assertEqual((gaps['potential_missing_receipts'], gaps['no_observed_edit']), (1, 1))
        self.assertNotIn('antigravity', gaps['scope_limits'])
        cov = gaps['receipt_coverage']
        self.assertEqual((cov['total'], cov['covered'], cov['missing'], cov['no_observed_edit'], cov['missing_no_observed_edit']),
                         (2, 1, 1, 1, 1))

    def test_skip_guards_only_suppress_the_queue_for_exact_one(self):
        for key in ('BEYIN_V3_INTERNAL', 'BEYIN_V3_SKIP'):
            self.env[key] = '1'
            self.assertEqual(self.invoke(self.payload), {})
            self.assertFalse(list((self.state / 'hook-queue').glob('*.json')))
            del self.env[key]
        for count, value in enumerate(('0', 'false', ''), start=1):
            with self.subTest(value=value):
                self.env['BEYIN_V3_SKIP'] = value
                self.assertEqual(self.invoke(dict(self.payload, event_id='synthetic-skip-%d' % count)), {})
                self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), count)

    def test_install_repeat_preserves_unrelated_configuration_and_trust(self):
        # Literal backslash on POSIX, nested folder on Windows.
        self.vault = self.root / r'Vault\hooks'
        self.vault.mkdir(parents=True)
        unrelated = dict(matcher='other', hooks=[dict(type='command', command='other')])
        originals = {
            '.claude/settings.local.json': dict(hooks=dict(SessionStart=[unrelated]), permissions=dict(allow=['Read'])),
            '.codex/hooks.json': dict(hooks={}, trust={'synthetic-trust': 'unchanged'}),
            '.agents/hooks.json': {'synthetic-other-agent': {'PreInvocation': []}},
        }
        for relative, payload in originals.items():
            path = self.vault / relative
            path.parent.mkdir()
            path.write_bytes(json.dumps(payload).encode())
        (self.vault / 'AGENTS.md').write_text('# Synthetic instructions\nKeep this user content.\n', encoding='utf-8')
        (self.vault / 'CLAUDE.md').write_text('# Claude original\n', encoding='utf-8')
        self.install()
        paths = [self.vault / name for name in originals] + [self.vault / 'AGENTS.md', self.vault / 'CLAUDE.md']
        first = [p.read_bytes() for p in paths]
        self.install()
        self.assertEqual([p.read_bytes() for p in paths], first)
        claude = json.loads(paths[0].read_text(encoding='utf-8'))
        self.assertEqual(claude['permissions'], originals['.claude/settings.local.json']['permissions'])
        self.assertIn(unrelated, claude['hooks']['SessionStart'])
        self.assertEqual(json.loads(paths[1].read_text(encoding='utf-8'))['trust'], {'synthetic-trust': 'unchanged'})
        self.assertIn('synthetic-other-agent', json.loads(paths[2].read_text(encoding='utf-8')))
        self.assertIn('Keep this user content.', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))
        command = json.loads(paths[2].read_bytes())['beyin-v3']['SessionStart'][0]['command']
        self.assertIn('beyin_v3_hook.py', decoded_command(command))
        self.install(uninstall=True)
        self.assertEqual(paths[-2].read_text(encoding='utf-8'), '# Synthetic instructions\nKeep this user content.\n')
        self.assertEqual(paths[-1].read_text(encoding='utf-8'), '# Claude original\n')

    def doctor_report(self):
        args = ['--vault', self.vault, '--state', self.state, 'doctor']
        result = run_python(ROOT / 'scripts/beyin_v3.py', args, self.vault, self.env)
        result.check_returncode()
        return json.loads(result.stdout)

    def test_reinstall_replaces_foreign_hooks_without_losing_user_commands(self):
        # #204. A synced Windows command can arrive before or after the first local install.
        self.enterContext(patch.object(sys, 'path', [str(ROOT / 'scripts'), *sys.path]))
        from install_v3 import commands
        old = self.root / 'old account' / 'Beyin'
        posix, encoded = commands([str(old / 'python.exe'), str(old / '.claude/scripts/beyin_v3_hook.py'),
                                   '--vault', str(old), '--state', str(old.parent / 'state'), '--harness', 'claude'])
        path = self.vault / '.claude/settings.local.json'
        path.parent.mkdir()
        user = {'hooks': [{'type': 'command', 'command': 'echo user-owned'}]}
        data = {'hooks': {'SessionStart': [user]}}
        for stale in ([encoded], [encoded, posix]):
            for command in stale:
                data['hooks']['SessionStart'].append({'hooks': [{'type': 'command', 'command': command, 'timeout': 20}]})
            path.write_text(json.dumps(data), encoding='utf-8')
            if posix in stale:
                report = self.doctor_report()
                self.assertEqual(report['status'], 'needs_attention')
                paths = report['hook_paths']
                self.assertEqual(paths['status'], 'stale')
                reasons = {(item['reason'], item['path']) for item in paths['stale']}
                self.assertIn(('other_vault', str(old)), reasons)
                self.assertIn(('hook_script_missing', str(old / '.claude/scripts/beyin_v3_hook.py')), reasons)
                self.assertIn('--state', paths['hint'])
                # Only the Windows registration arrived in the reported reinstall case.
                data['hooks']['SessionStart'].pop()
                path.write_text(json.dumps(data), encoding='utf-8')
            self.install()
            data = json.loads(path.read_bytes())
            groups = data['hooks']['SessionStart']
            self.assertIn(user, groups)
            found = [h['command'] for group in groups for h in group['hooks']]
            self.assertFalse(set(stale).intersection(found))
            self.assertEqual(sum('beyin_v3_hook.py' in decoded_command(c) for c in found), 1)
            self.assertEqual(self.doctor_report()['hook_paths']['status'], 'ok')

    def test_installed_command_runs_with_spaces_and_unicode(self):
        self.install()
        self.seed()
        config = json.loads((self.vault / '.codex/hooks.json').read_text())
        hook, = [h for group in config['hooks']['SessionStart'] for h in group['hooks']]
        command = [hook['command']] + hook['args'] if hook.get('args') else hook['command']
        payload = json.dumps(dict(self.payload, hook_event_name='SessionStart', prompt='Nebula calibration'))

        def check(cmd, env, shell=False):
            result = subprocess.run(cmd, shell=shell, input=payload.encode(), capture_output=True,
                                    cwd=self.vault, env=env, timeout=HANG_GUARD)
            result.check_returncode()
            self.assertIn('Synthetic Reviewer', json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])

        check(command, self.env, os.name == 'nt' or isinstance(command, str))
        if os.name == 'nt':
            # System32\bash.exe is the WSL launcher; Claude Code uses Git for Windows' bash (#204).
            git_bash = [p for p in (r'C:\Program Files\Git\bin\bash.exe', r'C:\Program Files\Git\usr\bin\bash.exe')
                        if os.path.exists(p)]
            bash = git_bash[0] if git_bash else shutil.which('bash', path=os.environ.get('PATH'))
            self.assertIsNotNone(bash, 'Native Claude Code on Windows requires Git Bash')
            # #204 Keep PATHEXT for PowerShell and isolate noisy login profiles.
            bash_env = dict(self.env, PATHEXT=os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD')
            (Path(bash_env['HOME']) / '.bash_profile').write_text('echo synthetic profile output\n', encoding='utf-8')
            for flag in ('-c', '-lc'):
                check([bash, '--noprofile', flag, str(command)], bash_env)
            launcher = str(command).lower().split(' -noprofile ')[0].strip(chr(34))
            self.assertTrue(launcher.endswith('/windowspowershell/v1.0/powershell.exe'))
            self.assertNotIn('\\', launcher)
            self.assertIn('beyin_v3_hook.py', decoded_command(command))
            self.assertEqual(hook['commandWindows'], command)
        else:
            self.assertNotIn('powershell', str(command).lower())

    @unittest.skipUnless(os.name == 'posix', 'uses POSIX shell command quoting')
    def test_installed_entry_old_python_reports_working_retry(self):
        import shlex
        self.install()
        entry = self.vault / 'beyin.py'
        directory = self.root / 'interpreters with spaces'
        directory.mkdir()
        (directory / 'python3.11').symlink_to(sys.executable)
        env = dict(self.env, PATH=str(directory) + os.pathsep + self.env['PATH'])
        probe = ('import runpy,sys;sys.argv=sys.argv[1:];sys.version_info=(3,9,6);'
                 'runpy.run_path(sys.argv[0],run_name="__main__")')
        old = subprocess.run([sys.executable, '-c', probe, str(entry), 'doctor', '--json'],
                             capture_output=True, text=True, encoding='utf-8', env=env)
        self.assertNotEqual(old.returncode, 0)
        self.assertIn('Python 3.11+', old.stderr)
        retry = shlex.split(old.stderr.splitlines()[-1])
        self.assertEqual(retry, [str(directory / 'python3.11'), str(entry), 'doctor', '--json'])
        result = subprocess.run(retry, capture_output=True, env=env, check=True)
        self.assertIn('lifecycle', json.loads(result.stdout))

    def test_cli_unicode_json_with_non_utf8_redirected_environment(self):
        unicode_state = self.root / 'runtime-ölçüm-🔭'
        args = ['--vault', self.vault, '--state', unicode_state, 'init']
        env = dict(self.env, PYTHONIOENCODING='cp1252')
        result = run_python(ROOT / 'scripts/beyin_v3.py', args, self.vault, env)
        result.check_returncode()
        self.assertEqual(json.loads(result.stdout)['state'], str(unicode_state.resolve()))

    def test_installer_preserves_unicode_json_under_non_utf8_default(self):
        path = self.vault / '.codex/hooks.json'
        path.parent.mkdir(parents=True)
        expected = 'Synthetic ölçüm 🔭 setting'
        path.write_text(json.dumps({'hooks': {}, 'unrelated': expected}, ensure_ascii=False), encoding='utf-8')
        spec = importlib.util.spec_from_file_location('installer_encoding_test_subject', INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        original_read = Path.read_text
        def legacy_default(file, encoding=None, errors=None, **kwargs):
            return original_read(file, encoding=encoding or 'cp1252', errors=errors, **kwargs)
        with patch.object(Path, 'read_text', legacy_default):
            installer.install(self.vault, self.state)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['unrelated'], expected)

    def test_receipt_stdin_preserves_utf8_with_bom_or_cp1252_environment(self):
        self.seed()
        for codec, io_encoding in (('utf-8-sig', 'utf-8'), ('utf-8', 'cp1252')):
            with self.subTest(codec=codec):
                summary = 'Synthetic ölçüm 🔭 ' + codec
                payload = dict(event_id=codec, summary=summary, refs=['notes/task.md'])
                result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                         '--state', str(self.state), 'receipt'], cwd=self.vault, timeout=HANG_GUARD,
                                        input=json.dumps(payload, ensure_ascii=False).encode(codec),
                                        capture_output=True, env=dict(self.env, PYTHONIOENCODING=io_encoding))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(summary, (self.vault / json.loads(result.stdout)['source']).read_text(encoding='utf-8'))

    def test_uninstall_preserves_original_bytes_and_later_edits(self):
        agents, claude = (self.vault / name for name in ('AGENTS.md', 'CLAUDE.md'))
        original = b'# Original instructions  \r\n'
        for path in (agents, claude):
            path.write_bytes(original)
        self.install()
        with agents.open('ab') as f:
            f.write(b'\nMy own instructions.\n')
        self.install(uninstall=True)
        self.assertIn(original.rstrip(), agents.read_bytes())
        self.assertIn(b'My own instructions.', agents.read_bytes())
        self.assertEqual(claude.read_bytes(), original)

    # #130

    def enable(self, **hygiene):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'hygiene.json').write_text(json.dumps(dict(schema=1, **hygiene)), encoding='utf-8')

    def test_hygiene_requires_opt_in_and_respects_profile_and_client(self):
        import beyin_v3_preferences as preferences
        self.seed()
        big = self.vault / 'notes/uzun.md'
        big.write_bytes(b'kelime ' * 60)
        payload = dict(hook_event_name='PostToolUse', session_id='default', tool_input={'file_path': str(big)})
        self.assertEqual(self.invoke(payload, 'claude'), {})
        start = self.invoke(dict(self.payload, hook_event_name='SessionStart'), 'claude')
        self.assertNotIn('Soru sirasi', json.dumps(start))
        self.assertFalse((self.state / 'soruldu').exists())
        self.assertFalse((self.state / 'touch-log.tsv').exists())
        self.enable(word_cap_warning=True, promotion=True, max_words=50)
        for profile, client in ((None, 'claude'), (None, 'codex'), ('economical', 'claude'), ('manual', 'claude')):
            if profile:
                preferences.save(self.vault, {}, profile)
            response = self.invoke(dict(payload, session_id=profile or client), client)
            self.assertIn('10 kelime', response['hookSpecificOutput']['additionalContext'], (profile, client))
        self.assertIn('notes/uzun.md', (self.state / 'touch-log.tsv').read_text(encoding='utf-8'))
        self.assertEqual(self.invoke(dict(payload, session_id='bridge'), 'claude', extra=['--metadata-only']), {})
        command = '*** Begin Patch\n*** Update File: notes/uzun.md\n@@\n-a\n+b\n*** End Patch\n'
        response = self.lifecycle('PostToolUse', 'patch', 'codex', cwd=str(self.vault), tool_name='apply_patch',
                                  tool_input=dict(command=command))
        self.assertIn('notes/uzun.md', response['hookSpecificOutput']['additionalContext'])

    def test_folder_questions_opt_in_asks_once_per_cooldown(self):
        self.seed()
        (self.vault / 'Beden').mkdir()
        then = time.time() - 60 * 86400
        os.utime(self.vault / 'Beden', (then, then))
        self.enable(folder_questions=True)
        first = self.invoke(dict(self.payload, hook_event_name='SessionStart'), 'claude')
        context = first['hookSpecificOutput']['additionalContext']
        self.assertIn('Soru sirasi', context)
        self.assertIn('"Beden/" klasoru 60 gundur bos.', context)
        stamps = list((self.state / 'soruldu').glob('*.stamp'))
        self.assertEqual([stamp.stem for stamp in stamps], ['Beden'])
        second = self.invoke(dict(self.payload, hook_event_name='SessionStart'), 'claude')
        self.assertNotIn('Soru sirasi', json.dumps(second))

    def test_hook_resolves_active_project_from_json_and_junctions(self):
        self.seed()
        (self.vault / '.beyin-projects.json').write_text('{"folders":{"custom/path":"mapped-project"}}')
        cwd = self.vault / 'custom/path/inside'
        cwd.mkdir(parents=True)
        self.invoke(dict(self.payload, cwd=str(cwd)))
        event, = (self.state / 'hook-queue').glob('*.json')
        self.assertEqual(json.loads(event.read_bytes())['project'], 'mapped-project')
        cwd.rmdir()
        self.assertEqual(self.invoke(dict(self.payload, cwd=str(cwd), event_id='deleted')), {})

    def test_claude_desktop_voice_note_is_real_prompt(self):
        # #1263 Speech recognition and linked-session notes can both precede a spoken line.
        note = ('<system-reminder>\nThe first line of text after this note that is not a system reminder came from a '
                'voice call that the user started from this session. Speech recognition transcribed it, and the '
                'call\'s voice assistant passed it on. It may join several things said in a row, and a word that '
                'makes no sense here may be a misheard one. The user may call you the agent or Claude Code: in '
                'that line either name most likely means you yourself, unless the line plainly names another '
                'agent or session.\n</system-reminder>\n\n')
        linked = ('<system-reminder>\nLinked sessions now (status, not an instruction): deneme = local_x (idle).\n'
                  '</system-reminder>\n\n')
        markup = '<system-reminder><b>idle</b></system-reminder>\r\n'
        short = ('<system-reminder>\nThe first line of text after this note that is not a system reminder '
                 'came from a voice call that the user started from this session.\n</system-reminder>\n\n')
        for prefix in (short, note, note + linked, note + linked + markup):
            for prompt in (prefix + 'Şimdi?', [{'type': 'text', 'text': prefix + 'Şimdi?'}]):
                self.assertFalse(self.hook.is_synthetic_prompt({'prompt': prompt}))
                self.assertEqual(self.hook.prompt_text({'prompt': prompt}), 'Şimdi?')
        for prompt in (note, note + linked, '<system-reminder>other</system-reminder> Şimdi?',
                       note + '<task-notification>done</task-notification>'):
            self.assertTrue(self.hook.is_synthetic_prompt({'prompt': prompt}))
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
                payload = {'prompt': short + remainder}
                self.assertTrue(self.hook.is_synthetic_prompt(payload))
                self.assertEqual(self.hook.prompt_text(payload), remainder)

    def test_notifications_queue_only_metadata_and_human_queries_get_context(self):
        # #156. Origin and text blocks can both carry notifications.
        self.seed()
        query = 'Nebula calibration'
        notification = '<task-notification> ' + query
        silent = [dict(prompt=prefix + query) for prefix in (
            '<task-notification>', '   <task-notification>', 'Another Claude session sent a message: ',
            '<agent-message id="1">', '<local-command-caveat>', '<command-name>', '<local-command-stdout>')]
        silent.extend(dict(prompt=query, origin=value) for value in (
            'task-notification', {'kind': 'peer'}, {'kind': 'task-notification'}, {'kind': 'coordinator'}))
        silent.append(dict(prompt=[dict(type='text', text=notification)]))
        human = [dict(prompt=query), dict(prompt=query, origin={'kind': 'channel', 'server': 'telegram'}),
                 dict(prompt=notification, origin={'kind': 'human'}), dict(prompt=query, origin='human')]
        for kind in ('channel', 'bridge', 'remote', 'cli', ''):
            silent.append(dict(prompt=notification, origin={'kind': kind}))
            human.extend(dict(prompt=query, origin=value) for value in (kind, {'kind': kind}))
        for i, fields in enumerate(silent + human):
            with self.subTest(fields=fields):
                answer = self.lifecycle('UserPromptSubmit', f'turn-{i}', **fields)
                if i < len(silent):
                    self.assertEqual(answer, {})
                else:
                    self.assertIn('Synthetic Reviewer', answer['hookSpecificOutput']['additionalContext'])
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), len(silent) + len(human))
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('Synthetic Reviewer', self.prompt('optout', notification))

    def prompt(self, session, prompt='Nebula calibration owner', *, event='UserPromptSubmit', timed=False):
        payload = dict(hook_event_name=event, session_id=session, cwd=str(self.vault), prompt=prompt)
        output = hook_output(self.vault, self.state, self.env, 'claude', payload, timed=timed)
        return json.loads(output)['hookSpecificOutput']['additionalContext']

    def pending(self, wait):
        import beyin_v3_preferences as preferences
        self.env.pop('BEYIN_V3_NO_SPAWN')
        self.enterContext(patch.object(preferences, 'claim_check', return_value=True))
        worker = Mock(pid=None, returncode=None)
        worker.wait.side_effect = wait
        self.enterContext(patch.object(subprocess, 'Popen', return_value=worker))

    def test_pending_sync_answers_from_the_last_commit_if_available(self):
        self.pending(subprocess.TimeoutExpired('worker', 1))
        self.assertIn('V3 source sync is pending', self.prompt('first'))
        self.seed()
        context = self.prompt('pending')
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('previous index', context)

    def test_exclusive_sync_lock_stays_inside_hook_budget(self):
        self.seed()
        db = self.enterContext(closing(sqlite3.connect(self.state / 'memory.sqlite3', isolation_level=None)))

        def exclusive(timeout):
            db.execute('BEGIN EXCLUSIVE')
            raise subprocess.TimeoutExpired('worker', timeout)

        self.pending(exclusive)
        started = time.monotonic()
        context = self.prompt('locked-sync', timed=True)
        self.assertLess(time.monotonic() - started, 8)
        self.assertIn('V3 source sync is pending', context)
        self.assertNotIn('failed or conflicted', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_startup_time_shortens_sync_wait_before_search(self):
        # #1534. Give only the hook a virtual clock and measure both grants on a real lookup.
        from beyin_v3 import MemoryStore
        import beyin_v3_corrections as corrections
        self.seed()
        lookup = MemoryStore.context_for
        clock = Mock(wraps=time)
        self.enterContext(patch.object(self.hook, 'time', clock))

        def record(*args, **kwargs):
            clock.monotonic.return_value += startup

        def wait(timeout):
            timing['wait'] = timeout
            clock.monotonic.return_value += timeout
            raise subprocess.TimeoutExpired('worker', timeout)

        def measured(store, *args, **kwargs):
            timing['search'] = kwargs['deadline'] - clock.monotonic()
            return lookup(store, *args, **dict(kwargs, deadline=time.monotonic() + 60))

        self.pending(wait)
        with patch.object(corrections, 'record_prompt', record), patch.object(MemoryStore, 'context_for', measured):
            for startup, delay, search in ((0, 1.3, 2.5), (1, 0.3, 2.5), (1.8, 0, 2)):
                with self.subTest(startup=startup):
                    timing = {}
                    clock.monotonic.return_value = time.monotonic()
                    context = self.prompt(f'slow-{startup}', timed=True)
                    self.assertAlmostEqual(timing['wait'], delay, places=5)
                    self.assertAlmostEqual(timing['search'], search, places=5)
                    self.assertIn('Synthetic Reviewer', context)
                    self.assertNotIn('süre sınırı', context)

    def test_deferred_and_locked_interval_still_answer_from_the_previous_index(self):
        # #398 A deferred check leaves retrieval available on this turn.
        import beyin_v3_preferences as preferences
        preferences.save(self.vault, {'context_mode': 'turn', 'interval_minutes': 15})
        self.env.pop('BEYIN_V3_NO_SPAWN')
        self.assertTrue(preferences.claim_check(self.state, preferences.read(self.vault), 'UserPromptSubmit'))
        first = self.prompt('first-deferred')
        self.assertIn('deferred by your interval preference', first)
        self.assertNotIn('previous index', first)
        self.seed()
        context = self.prompt('deferred-turn')
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('previous index', context)
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
        with closing(sqlite3.connect(self.state / 'check-cadence.sqlite3', timeout=0)) as holder, holder:
            holder.execute('BEGIN IMMEDIATE')
            context = self.prompt('locked-cadence')
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('cadence record could not be written', context)
        self.assertIn('doctor', context)
        self.assertNotIn('deferred by your interval preference', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_cwd_project_selects_rules_without_narrowing_retrieval(self):
        # #288, #403. A sibling directory and an explicit project query also select the rules.
        from beyin_v3_sync import SyncEngine
        general = self.vault / 'notes/genel.md'
        general.parent.mkdir()
        general.write_text('---\n' + json.dumps({'id': 'genel', 'kind': 'task', 'revision': 1, 'status': 'active',
                                                 'visibility': 'internal'}) +
                           '\n---\nKuzeyrüzgarı kalibrasyonunu Synthetic Reviewer yürütüyor.\n', encoding='utf-8')
        alpha = self.vault / 'projects/alpha'
        alpha.mkdir(parents=True)
        (alpha / 'Kurallar.md').write_text('# Alpha\n- **kural:** ALPHA_ONLY_RULE\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        turn = self.lifecycle('UserPromptSubmit', 'alpha-turn', 'claude', prompt='Kuzeyrüzgarı kalibrasyonunu kim yürütüyor',
                              cwd=str(alpha))
        self.assertIn('Synthetic Reviewer', turn['hookSpecificOutput']['additionalContext'])
        opening = self.lifecycle('SessionStart', 'alpha-open', cwd=str(alpha))['hookSpecificOutput']
        for value in ('ALPHA_ONLY_RULE', 'Synthetic Reviewer'):
            self.assertIn(value, opening['additionalContext'])
        sibling = self.root / 'alpha/sub'
        sibling.mkdir(parents=True)
        for cwd, prompt, expected in ((self.vault, 'root', False), (self.vault, 'alpha projesinde kural', True),
                                      (sibling, 'unscoped prompt', True)):
            response = self.lifecycle('SessionStart', 'alpha-' + prompt, cwd=str(cwd), prompt=prompt)
            self.assertEqual('ALPHA_ONLY_RULE' in response['hookSpecificOutput']['additionalContext'], expected)

    def test_query_alias_loads_canonical_scoped_rules(self):
        engine = self.seed()
        folder = self.vault / 'projects/client'
        folder.mkdir(parents=True)
        (folder / 'Kurallar.md').write_text('# Rules\n- [kapsam: alpha] SCOPED_ALPHA_ALIAS_CANARY\n', encoding='utf-8')
        (self.vault / '.beyin-projects.json').write_text(json.dumps({'folders': {'projects/client': 'alpha'}}), encoding='utf-8')
        engine.sync()
        payload = dict(self.payload, hook_event_name='SessionStart', cwd=str(self.vault), prompt='client projesinde kurallar')
        context = self.invoke(payload, 'claude').get('hookSpecificOutput', {}).get('additionalContext', '')
        self.assertIn('SCOPED_ALPHA_ALIAS_CANARY', context)

    def test_session_start_reports_due_review_count_and_oldest_date_without_sources(self):
        source = self.vault / 'private-review.md'
        source.write_text('---\n' + json.dumps({'id': 'review-item', 'review_at': '2020-01-02',
                           'visibility': 'internal'}) + '\n---\nPrivate review text.\n', encoding='utf-8')
        # A candidate staged in one session must reach the next one, or it never gets distilled (#757).
        from beyin_v3_learning import stage_candidate, resolve_candidates
        for key in 'abc':
            stage_candidate(self.state, 'earlier-session-' + key, 'CANDIDATE_TEXT_CANARY_' + key)
        resolve_candidates(self.state, session='earlier-session-c', target_status='discarded')
        ledger = self.state / 'learning-state.jsonl'
        rows = [json.loads(line) for line in ledger.read_text(encoding='utf-8').splitlines()]
        rows[0]['created_at'] = '2020-03-04T23:30:00+00:00'
        ledger.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        self.seed()
        response = self.invoke(dict(self.payload, hook_event_name='SessionStart'))
        context = response['hookSpecificOutput']['additionalContext']
        oldest = datetime.fromisoformat(rows[0]['created_at']).astimezone().date()  # the local day (#2073)
        self.assertIn('Due reviews: 1; oldest 2020-01-02', context)
        for private in ('private-review.md', 'Private review text.', str(self.vault)):
            self.assertNotIn(private, context)
        self.assertIn(f'Open learning candidates: 2; oldest {oldest}', context)
        self.assertNotIn('CANDIDATE_TEXT_CANARY', context)
        turn = self.invoke(dict(self.payload, hook_event_name='UserPromptSubmit', prompt='nebula calibration'))
        self.assertNotIn('Open learning candidates', json.dumps(turn))
        with ledger.open('ab') as stream:
            stream.write(b'\n' * (512 * 1024))
        oversized = self.invoke(dict(self.payload, hook_event_name='SessionStart'))
        self.assertNotIn('Open learning candidates', oversized['hookSpecificOutput']['additionalContext'])

    # #417. A sandbox may allow reads while refusing queue writes or worker creation.
    def deny_state_writes(self):
        self.state.mkdir(exist_ok=True)
        self.state.chmod(0o555)
        self.addCleanup(self.state.chmod, 0o755)

    @needs_permissions
    def test_read_only_state_uses_previous_index_and_keeps_stop_silent(self):
        self.seed()
        folder = self.state / 'receipt-reminders'
        folder.mkdir(exist_ok=True)
        marker = folder / (hashlib.sha256(b'edited').hexdigest() + '.edited')
        marker.write_text(json.dumps({'at': time.time()}), encoding='utf-8')
        self.deny_state_writes()
        for session in ('plain', 'edited'):
            self.assertEqual(self.lifecycle('Stop', session), {})
        self.assertTrue(marker.exists())
        self.assertFalse(marker.with_suffix('.done').exists())
        for event in ('UserPromptSubmit', 'SessionStart'):
            context = self.prompt(event, event=event)
            self.assertIn('previous index', context)
            self.assertEqual(context.count('state folder is not writable'), 1)
            self.assertNotIn('V3 source sync failed', context)
            if event == 'UserPromptSubmit':
                self.assertIn('Synthetic Reviewer', context)
                self.assertIn('beyin.py sync', context)
        context = self.prompt('unrelated', 'quasar telemetry')
        self.assertIn('state folder is not writable', context)
        self.assertNotIn('Synthetic Reviewer', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    @needs_permissions
    def test_read_only_fallback_rechecks_revoked_source_visibility(self):
        self.seed()
        note = self.vault / 'notes' / 'task.md'
        note.write_text(note.read_text(encoding='utf-8').replace('"internal"', '"private"'),
                        encoding='utf-8')
        self.deny_state_writes()
        for event in ('SessionStart', 'UserPromptSubmit'):
            with self.subTest(event=event):
                context = self.prompt('revoked-' + event, event=event)
                self.assertIn('state folder is not writable', context)
                self.assertNotIn('Synthetic Reviewer', context)

    @needs_permissions
    def test_read_only_state_without_an_index_reports_failure(self):
        self.deny_state_writes()
        context = self.prompt('ro-empty')
        self.assertIn('V3 source sync failed', context)
        self.assertIn('cannot run in this client', context)
        self.assertNotIn('this context comes from the previous index', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_refused_worker_spawn_falls_back_to_the_previous_index(self):
        import beyin_v3_preferences as preferences
        self.seed()
        self.env.pop('BEYIN_V3_NO_SPAWN')
        with patch.object(preferences, 'claim_check', return_value=True), \
                patch.object(subprocess, 'Popen', side_effect=PermissionError(1, 'refused')):
            context = self.prompt('ro-spawn')
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('could not start its sync worker', context)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_sharing_violation_and_full_disk_are_not_sandbox_refusals(self):
        for winerror in (5, 19, 32, 33):
            error = OSError(0, 'synthetic')
            error.winerror = winerror
            self.assertEqual(self.hook.permission_refused(error), winerror in (5, 19), winerror)
        for code in (errno.EROFS, errno.EBUSY, errno.ENOENT, errno.EIO):
            self.assertEqual(self.hook.permission_refused(OSError(code, 'synthetic')), code == errno.EROFS, code)

        self.seed()
        error = OSError(errno.EACCES, 'held')
        error.winerror = 32
        with patch.object(self.hook, 'enqueue_event', side_effect=error):
            context = self.prompt('held')
        self.assertIn('Synthetic Reviewer', context)
        self.assertIn('Another program', context)
        self.assertNotIn('sandbox', context)
        with patch.object(self.hook, 'enqueue_event', side_effect=OSError(errno.ENOSPC, 'full')):
            context = self.prompt('full')
        self.assertIn('V3 source sync failed', context)
        self.assertIn('Run the local CLI doctor', context)
        self.assertNotIn('metadata remains queued', context)
        self.assertFalse(list((self.state / 'hook-queue').glob('*.json')))
        self.assertNotIn('state folder is not writable', context)
        self.assertNotIn('Synthetic Reviewer', context)
        diagnostic = self.doctor_report()['hook-error.json']
        self.assertEqual(set(diagnostic), {'at', 'error', 'errno'})
        self.assertEqual(diagnostic['error'], 'OSError')
        self.assertEqual(diagnostic['errno'], errno.ENOSPC)

    # #169 The isolated home also clears any inherited hook opt-out.
    def run_hook(self, payload, *extra, script=HOOK):
        return subprocess.run([sys.executable, str(script), '--vault', str(self.vault), '--state', str(self.state),
                               '--harness', 'claude', *extra], input=payload, capture_output=True,
                              cwd=self.vault, env=self.env, timeout=HANG_GUARD)

    def test_error_diagnostic_writes_only_numeric_os_metadata(self):
        invalid = OSError('synthetic private message')
        invalid.errno = 'synthetic nonnumeric value'
        for exc in [FileNotFoundError(errno.ENOENT, 'private', 'private.md'), OSError(), invalid, ValueError('private')]:
            self.hook.record_error(self.state, exc)
            diagnostic = json.loads((self.state / 'hook-error.json').read_bytes())
            diagnostic.pop('at')
            expected = {'error': type(exc).__name__}
            if isinstance(exc, FileNotFoundError):
                expected['errno'] = errno.ENOENT
            self.assertEqual(diagnostic, expected)

    def test_malformed_queue_entries_do_not_block_other_checkpoints(self):
        queue = self.state / 'hook-queue'
        queue.mkdir(parents=True)
        event = {'event': 'UserPromptSubmit', 'harness': 'claude', 'session': 'good', 'at': time.time()}
        (queue / ('a' * 64 + '.json')).write_text(json.dumps(event), encoding='utf-8')
        damaged = [json.dumps(dict(event, at=at)).encode() for at in
                   ('damaged', True, None, 10 ** 100, float('nan'), float('inf'))]
        damaged.extend([b'{incomplete', b'[]', bytes([255]), json.dumps(dict(event, session=[])).encode()])
        for index, raw in enumerate(damaged):
            (queue / (f'{index:064x}.json')).write_bytes(raw)

        self.assertEqual(self.drain(), dict(processed=1, failed=0, pending=0, quarantined=len(damaged)))
        self.assertCountEqual((p.read_bytes() for p in queue.glob('*.invalid')), damaged)
        self.assertEqual(len(list((self.state / 'hook-done').glob('*.json'))), 1)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT session,prompt_at FROM receipt_checkpoints').fetchall(),
                             [('good', event['at'])])
        self.assertEqual(self.drain(), dict(processed=0, failed=0, pending=0))
        report = self.doctor_report()
        self.assertEqual(report['quarantined_hook_events'], len(damaged))
        self.assertEqual(report['status'], 'needs_attention')

    def test_failed_drain_keeps_its_exit_code_and_single_result(self):
        self.seed()
        self.enqueue()
        (self.state / 'secret-filter.sqlite3').mkdir()
        result = self.run_hook(b'', '--drain-queue')
        self.assertEqual(result.returncode, 1, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)['failed'], 1)
        self.assertTrue((self.state / 'hook-error.json').exists())


if __name__ == '__main__':
    unittest.main()
