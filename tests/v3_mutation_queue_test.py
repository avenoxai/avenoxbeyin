import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_mutation as mutation
from beyin_v3_sync import SyncEngine, _hash, render
from v3_package_helpers import inherited_env
CLI = ROOT / "scripts/beyin_v3.py"


class Crash(BaseException):
    """Stands in for a killed process: no except-Exception handler may absorb it."""


class MutationQueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-mqueue-test-"))
        self.vault = self.tmp / "vault"
        self.vault.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.sync = SyncEngine(self.vault, self.state)
        self.sync.sync()
        mutation.set_enabled(self.state, True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_enqueue_after_an_unterminated_last_line_keeps_every_record_apart(self):
        first = mutation.enqueue_mutation(self.state, 'note_create', 'notes/a.md', {'text': 'A'})
        queue = self.state / mutation.MUTATION_QUEUE_FILE
        queue.write_bytes(queue.read_bytes().rstrip(b'\n'))
        second = mutation.enqueue_mutation(self.state, 'note_create', 'notes/b.md', {'text': 'B'})
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/b2.md', {'text': 'B2'})
        self.assertNotIn(b'\n\n', queue.read_bytes())  # a complete last line gets no blank line after it
        queue.write_bytes(b''.join(queue.read_bytes().splitlines(keepends=True)[:2]))
        self.assertEqual([item['mutation_id'] for item in mutation.list_mutations(self.state)],
                         [first['mutation_id'], second['mutation_id']])
        # A torn row still stops the queue, but repairing that one line loses nothing queued after it.
        with queue.open('ab') as handle:
            handle.write(b'{"schema": 1, "mutation_')
        third = mutation.enqueue_mutation(self.state, 'note_create', 'notes/c.md', {'text': 'C'})
        with self.assertRaisesRegex(ValueError, 'invalid mutation queue line 3; preserve and repair it'):
            mutation.list_mutations(self.state)
        lines = queue.read_bytes().splitlines(keepends=True)
        self.assertEqual(lines[2], b'{"schema": 1, "mutation_\n')
        queue.write_bytes(b''.join(lines[:2] + lines[3:]))
        self.assertEqual([item['mutation_id'] for item in mutation.list_mutations(self.state)],
                         [first['mutation_id'], second['mutation_id'], third['mutation_id']])

    def test_empty_note_update_uses_guarded_writer_and_preserves_backup(self):
        import base64
        path = self.vault / 'notes/empty.md'
        path.parent.mkdir()
        path.write_bytes(b'')
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/empty.md',
            {'text': 'Recovered note', 'expected_hash': _hash(b'')})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(result['applied'], 1, result)
        self.assertEqual(result['failed'], 0, result)
        self.assertIn('Recovered note', path.read_text(encoding='utf-8'))
        backups = list((self.vault / '.beyin-note-write/backups').glob('*.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(base64.b64decode(json.loads(backups[0].read_text())['bytes_base64']), b'')

    def test_empty_note_update_preserves_an_intervening_write(self):
        from unittest.mock import patch
        path = self.vault / 'notes/empty.md'
        path.parent.mkdir()
        path.write_bytes(b'')
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/empty.md',
            {'text': 'Queued update', 'expected_hash': _hash(b'')})
        original = self.sync.note_edit
        def intervening_edit(request):
            path.write_text('Newer live note', encoding='utf-8')
            return original(request)
        with patch.object(self.sync, 'note_edit', side_effect=intervening_edit):
            result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(result['conflicts'], 1, result)
        self.assertEqual(path.read_text(encoding='utf-8'), 'Newer live note')

    def test_note_update_without_metadata_keeps_the_frontmatter_as_written(self):
        folder = self.vault / 'notes'
        folder.mkdir()
        header = b"---\r\n# hand comment\r\ntitle: 'Plan'\r\ntags:\r\n  - a\r\n---\r\n"
        cases = {'notes/plain.md': (b'# Title\n\nold\n', b''),
                 'notes/yaml.md': (header + b'old\r\n', header),
                 'notes/bare.md': (b'---\ntitle: Bare\n---', b'---\ntitle: Bare\n---\n')}
        for source, (before, _) in cases.items():
            (self.vault / source).write_bytes(before)
        self.sync.sync()
        for source, (before, _) in cases.items():
            mutation.enqueue_mutation(self.state, 'note_update', source,
                {'text': 'new\n', 'expected_hash': _hash(before)})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['failed']), (3, 0), result)
        for source, (_, kept) in cases.items():
            new = b'new\r\n' if b'\r\n' in kept else b'new\n'  # the note keeps its own line ends
            self.assertEqual((self.vault / source).read_bytes(), kept + new, source)

    def test_note_update_text_behind_a_bom_never_becomes_frontmatter(self):
        from beyin_v3_sync import parse
        texts = {'notes/rule.md': '\ufeff---\nhr', 'notes/open.md': '\ufeff---\nvisibility: public\n---\nb',
                 'notes/nbsp.md': '\xa0---\nvisibility: public\n---\nb'}
        (self.vault / 'notes').mkdir()
        for source in texts:
            (self.vault / source).write_bytes(b'old\n')
        self.sync.sync()
        for source, text in texts.items():
            mutation.enqueue_mutation(self.state, 'note_update', source,
                {'text': text, 'expected_hash': _hash(b'old\n')})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['failed'], result['conflicts']), (3, 0, 0), result)
        for source, text in texts.items():
            raw = (self.vault / source).read_bytes().decode('utf-8')
            self.assertEqual(parse(raw), ({}, text + '\n'), source)
            # A replay after a lost acknowledgement finds its own result.
            self.assertEqual(mutation._updated_note(self.sync, raw, {'text': text}), raw)

    def test_empty_edit_anchor_cannot_insert_into_nonempty_source(self):
        path = self.vault / 'notes/live.md'
        path.parent.mkdir()
        path.write_bytes(b'Live note')
        with self.assertRaisesRegex(ValueError, 'nonempty old'):
            self.sync.note_edit({'source': 'notes/live.md', 'expected_sha256': _hash(b'Live note'),
                'edits': [{'old': '', 'new': 'Unanchored insert'}]})
        self.assertEqual(path.read_bytes(), b'Live note')

    def test_malformed_queue_is_not_silently_rewritten(self):
        queue = self.state / mutation.MUTATION_QUEUE_FILE
        original = b'{broken JSON\n'
        queue.write_bytes(original)
        for operation in (lambda: mutation.replay_mutations(self.vault, self.state, self.sync),
                          lambda: mutation.clear_applied(self.state)):
            with self.assertRaises(ValueError):
                operation()
            self.assertEqual(queue.read_bytes(), original)

    def test_replay_isolates_pending_entry_missing_action(self):
        self._assert_missing_field_isolated('action')

    def test_replay_isolates_pending_entry_missing_source(self):
        self._assert_missing_field_isolated('source')

    def _assert_missing_field_isolated(self, missing):
        broken_source = f'notes/broken-{missing}.md'
        valid_source = f'notes/valid-{missing}.md'
        broken = mutation.enqueue_mutation(self.state, 'note_create', broken_source,
            {'text': 'Malformed queued note'})
        valid = mutation.enqueue_mutation(self.state, 'note_create', valid_source,
            {'text': 'Independent queued note'})
        queue = self.state / mutation.MUTATION_QUEUE_FILE
        rows = mutation.list_mutations(self.state)
        next(row for row in rows if row['mutation_id'] == broken['mutation_id']).pop(missing)
        queue.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

        proc = subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault),
            '--state', str(self.state), 'mutation-queue', '--replay'],
            capture_output=True, text=True, env=inherited_env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual((result['replayed'], result['applied'], result['failed']), (2, 1, 1))
        saved = {row['mutation_id']: row for row in mutation.list_mutations(self.state)}
        self.assertEqual(saved[broken['mutation_id']]['status'], 'failed')
        self.assertIn(missing, saved[broken['mutation_id']]['error'])
        self.assertNotIn(missing, saved[broken['mutation_id']])
        self.assertEqual(saved[broken['mutation_id']]['payload'], broken['payload'])
        self.assertEqual(saved[valid['mutation_id']]['status'], 'applied')
        self.assertFalse((self.vault / broken_source).exists())
        self.assertIn('Independent queued note', (self.vault / valid_source).read_text())
        replay = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(replay['replayed'], 0)

    def test_doctor_does_not_create_identity_or_state(self):
        empty = self.tmp / 'absent-state'
        self.assertEqual(mutation.doctor(empty), {'enabled': False})
        self.assertFalse(mutation.status(empty)['identity'])
        self.assertFalse(empty.exists())

    def test_update_requires_full_hash_and_preserves_private_metadata(self):
        from beyin_v3_sync import parse
        self.sync.note_create('notes/private.md', 'original', {'visibility': 'private', 'project': 'restricted'})
        path = self.vault / 'notes/private.md'
        original = path.read_bytes()
        for expected in ('', _hash(original)[:1]):
            with self.assertRaisesRegex(ValueError, 'full SHA-256'):
                mutation.enqueue_mutation(self.state, 'note_update', 'notes/private.md',
                    {'text': 'stale', 'expected_hash': expected})
            # Replay rechecks a record that reached the queue file some other way.
            item = mutation.enqueue_mutation(self.state, 'note_update', 'notes/private.md',
                {'text': 'stale', 'expected_hash': 'c' * 64})
            item['payload']['expected_hash'] = expected
            mutation._save_all_mutations(self.state, [item])
            self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['failed'], 1)
            self.assertEqual(path.read_bytes(), original)
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/private.md',
            {'text': 'updated', 'expected_hash': _hash(original)})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(result['applied'], 1, result)
        metadata, body = parse(path.read_text())
        self.assertEqual(metadata['visibility'], 'private')
        self.assertEqual(metadata['project'], 'restricted')
        self.assertEqual(body, 'updated\n')

    def test_replay_revalidates_source_even_for_tampered_queue(self):
        outside = self.tmp / 'victim.md'
        outside.write_text('preserve')
        item = mutation.enqueue_mutation(self.state, 'note_update', 'notes/valid.md',
            {'text': 'overwrite', 'expected_hash': _hash(b'preserve')})
        item['source'] = '../victim.md'
        mutation._save_all_mutations(self.state, [item])
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(outside.read_text(), 'preserve')

    def test_queued_update_masks_its_own_fields_and_never_rewrites_a_field_the_person_wrote(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': True})
        token = 'ghp_' + 'B' * 36
        path = self.vault / 'notes/ag.md'
        path.parent.mkdir()
        for field, outcome in ((f'aciklama: Depo {token}\n', 'failed'), ('aciklama: Depo\n', 'applied')):
            path.write_text(f'---\n{field}---\nEski.\n', encoding='utf-8')
            before = path.read_bytes()
            mutation.enqueue_mutation(self.state, 'note_update', 'notes/ag.md', {
                'text': 'Yeni.', 'metadata': {'summary': f'Yeni {token}'}, 'expected_hash': _hash(before)})
            result = mutation.replay_mutations(self.vault, self.state, self.sync)
            self.assertEqual(result[outcome], 1, result)
            if outcome == 'failed':
                self.assertEqual(path.read_bytes(), before)
        self.assertNotIn(token, path.read_text(encoding='utf-8'))
        self.assertIn('Yeni [REDACTED]', path.read_text(encoding='utf-8'))

    def test_queued_update_refuses_a_nested_secret_of_the_person_that_the_text_does_not_show(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': True})
        secret, note = 'Xy7kL9am2pQ4zR8w', self.vault / 'notes/ag.md'
        note.parent.mkdir()
        words = 'legal winner thank year wave sausage worth useful legal winner thank yellow'.split()
        phrase = {f'kelime{number}': word for number, word in enumerate(words, 1)}
        half = dict(list(phrase.items())[:6])
        for own, brought, outcome in (
                ({'facts': {'parola': [secret]}}, {}, 'failed'),
                ({'facts': phrase}, {'summary': 'Yeni'}, 'failed'),
                (phrase, {}, 'failed'),
                (half, {name: word for name, word in phrase.items() if name not in half}, 'failed'),
                ({'facts': {'parola': [secret]}}, {'facts': {'renk': 'mavi'}}, 'applied'),  # it takes the secret out
                ({'facts': {'parola': ['[REDACTED]']}}, {}, 'applied'),
                ({'aciklama': 'Depo'}, {'facts': {'parola': [secret]}, 'mnemonic': words}, 'applied')):  # its own, masked
            with self.subTest(own=own, brought=brought):
                note.write_text(render(own, 'Eski.\n'), encoding='utf-8')
                before = note.read_bytes()
                mutation.enqueue_mutation(self.state, 'note_update', 'notes/ag.md', {
                    'text': 'Yeni.', 'metadata': brought, 'expected_hash': _hash(before)})
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual(result[outcome], 1, result)
                if outcome == 'failed':
                    self.assertEqual(note.read_bytes(), before)
                    self.assertIn('secret_filter rejected', result['mutations'][0]['error'])
                else:
                    self.assertNotIn(secret, note.read_text(encoding='utf-8'))
                    self.assertNotIn('sausage', note.read_text(encoding='utf-8'))

    def test_update_and_conflict_redact_secrets_and_keep_distinct_copies(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': True})
        token = 'sk-' + 'SyntheticOnly' * 3
        self.sync.note_create('notes/redact.md', 'original')
        path = self.vault / 'notes/redact.md'
        # Distinct texts: an update the note already reflects is acknowledged, not copied.
        for number, expected in enumerate((_hash(path.read_bytes()), 'a' * 64, 'b' * 64)):
            mutation.enqueue_mutation(self.state, 'note_update', 'notes/redact.md',
                {'text': f'{token} {number}', 'expected_hash': expected})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (1, 2), result)
        copies = list(path.parent.glob('*.sync-conflict-*.md'))
        self.assertEqual(len(copies), 2)
        for note in [path] + copies:
            self.assertNotIn(token, note.read_text())
            self.assertIn('[REDACTED]', note.read_text())

    def test_note_and_task_create_replay_are_idempotent(self):
        for action, source, payload in [
            ('note_create', 'notes/repeat.md', {'text': 'same'}),
            ('task_create', 'tasks/repeat.md', {'text': 'same', 'metadata':
                {'id': 'repeat', 'owner': 'test', 'status': 'active'}})]:
            for _ in range(2):
                mutation.enqueue_mutation(self.state, action, source, payload)
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual((result['applied'], result['conflicts']), (1, 0), result)

    def test_enqueue_during_replay_is_preserved(self):
        import threading
        from unittest.mock import patch
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/first.md', {'text': 'first'})
        original = self.sync.note_create
        appended = threading.Event()
        errors = []
        def enqueue():
            try:
                mutation.enqueue_mutation(self.state, 'note_create', 'notes/second.md', {'text': 'second'})
            except Exception as exc:
                errors.append(exc)
            finally:
                appended.set()
        thread = threading.Thread(target=enqueue)
        def interleave(*args, **kwargs):
            thread.start()
            appended.wait(0.2)
            return original(*args, **kwargs)
        with patch.object(self.sync, 'note_create', side_effect=interleave):
            mutation.replay_mutations(self.vault, self.state, self.sync)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({m['source'] for m in mutation.list_mutations(self.state)},
                         {'notes/first.md', 'notes/second.md'})

    def test_machine_id_generation_and_persistence(self):
        mid1 = mutation.get_machine_id(self.state)
        self.assertRegex(mid1, r"^[0-9a-f]{32}$")

        mid2 = mutation.get_machine_id(self.state)
        self.assertEqual(mid1, mid2)

        # Reuses parallel presence device if present
        other_state = self.tmp / "other_state"
        other_state.mkdir()
        presence_file = other_state / "parallel-presence-device.json"
        presence_file.write_text(json.dumps({"schema": 1, "device": "abcdef0123456789abcdef0123456789"}), encoding="utf-8")
        mid3 = mutation.get_machine_id(other_state)
        self.assertEqual(mid3, "abcdef0123456789abcdef0123456789")

    def test_enqueue_and_list_mutations(self):
        m1 = mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/first.md",
            {"text": "First note body", "metadata": {"title": "First"}},
        )
        self.assertEqual(m1["status"], "pending")
        self.assertEqual(m1["action"], "note_create")
        self.assertEqual(m1["source"], "notes/first.md")

        m2 = mutation.enqueue_mutation(
            self.state,
            "receipt",
            "receipts/rec1.md",
            {"event_id": "rec1", "summary": "Did work", "refs": ["notes/first.md"]},
        )
        self.assertEqual(m2["status"], "pending")

        items = mutation.list_mutations(self.state)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["mutation_id"], m1["mutation_id"])
        self.assertEqual(items[1]["mutation_id"], m2["mutation_id"])

        pending_items = mutation.list_mutations(self.state, status="pending")
        self.assertEqual(len(pending_items), 2)

        applied_items = mutation.list_mutations(self.state, status="applied")
        self.assertEqual(len(applied_items), 0)

    def test_replay_mutations_applies_note_and_receipt(self):
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/test-note.md",
            {"text": "Hello offline world", "metadata": {"title": "Offline Note"}},
        )
        mutation.enqueue_mutation(
            self.state,
            "receipt",
            "receipts/rec-test.md",
            {"event_id": "rec-test-1", "summary": "Offline receipt", "refs": ["notes/test-note.md"]},
        )

        res = mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["applied"], 2)
        self.assertEqual(res["conflicts"], 0)
        self.assertEqual(res["failed"], 0)

        # Verify files on disk
        note_file = self.vault / "notes/test-note.md"
        self.assertTrue(note_file.is_file())
        self.assertIn("Hello offline world", note_file.read_text(encoding="utf-8"))

        receipt_file = self.vault / "receipts" / f"{_hash('rec-test-1')}.md"
        self.assertTrue(receipt_file.is_file())

        # Verify queue status updated
        applied = mutation.list_mutations(self.state, status="applied")
        self.assertEqual(len(applied), 2)

        # Idempotent replay: enqueuing exact same note_create
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/test-note.md",
            {"text": "Hello offline world", "metadata": {"title": "Offline Note"}},
        )
        res2 = mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)
        self.assertEqual(res2["applied"], 1)
        self.assertEqual(res2["conflicts"], 0)
        applied2 = mutation.list_mutations(self.state, status="applied")
        self.assertTrue(any(m.get("idempotent") for m in applied2))

    def test_replay_task_create_and_update(self):
        task_meta = {
            "id": "offline-task-1",
            "title": "Offline Task",
            "status": "inbox",
            "owner": "test-agent",
            "project": "core",
            "visibility": "internal",
        }
        mutation.enqueue_mutation(
            self.state,
            "task_create",
            "tasks/offline-task.md",
            {"text": "Task description", "metadata": task_meta},
        )
        res = mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)
        self.assertEqual(res["applied"], 1)
        self.assertTrue((self.vault / "tasks/offline-task.md").is_file())

        # Update task status to active
        mutation.enqueue_mutation(
            self.state,
            "task_update",
            "tasks/offline-task.md",
            {"id": "offline-task-1", "expected_revision": 1, "changes": {"status": "active"}},
        )
        res2 = mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)
        self.assertEqual(res2["applied"], 1)
        content = (self.vault / "tasks/offline-task.md").read_text(encoding="utf-8")
        self.assertIn('"status": "active"', content)
        self.assertIn('"revision": 2', content)

    def test_conflict_isolation_preserves_original_and_creates_stamped_copy(self):
        # Create an existing note in the vault
        note_path = self.vault / "notes/conflict.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        original_text = "---\n{\n  \"title\": \"Original\"\n}\n---\nOriginal content that must not be lost\n"
        note_path.write_text(original_text, encoding="utf-8")
        self.sync.sync()

        # Enqueue a conflicting note_create with different content
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/conflict.md",
            {"text": "Conflicting incoming content", "metadata": {"title": "Incoming"}},
        )

        res = mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["conflicts"], 1)
        self.assertEqual(res["applied"], 0)

        # Original note is UNTOUCHED
        self.assertEqual(note_path.read_text(encoding="utf-8"), original_text)

        # Conflicted copy is created
        mut = mutation.list_mutations(self.state, status="conflict")[0]
        conflict_rel = mut.get("conflict_path")
        self.assertIsNotNone(conflict_rel)
        conflict_file = self.vault / conflict_rel
        self.assertTrue(conflict_file.is_file())
        self.assertIn("Conflicting incoming content", conflict_file.read_text(encoding="utf-8"))

        # Regex check: adheres to _STAMPED_COPY format
        self.assertRegex(conflict_file.name, r"^conflict\.sync-conflict-\d{8}-\d{6}-[0-9a-f]{8}\.md$")

        # Sync recognizes the conflict copy and warns without overwriting
        sync_res = self.sync.sync()
        self.assertEqual(sync_res["status"], "degraded")
        self.assertTrue(any("file sync conflict copy" in w.get("reason", "") for w in sync_res["warnings"]))

    def test_clear_applied_prunes_queue(self):
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/n1.md",
            {"text": "Note 1"},
        )
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/n2.md",
            {"text": "Note 2"},
        )
        mutation.replay_mutations(self.vault, self.state, sync_engine=self.sync)

        # Add one more pending
        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/n3.md",
            {"text": "Note 3"},
        )

        all_muts = mutation.list_mutations(self.state)
        self.assertEqual(len(all_muts), 3)

        pruned_info = mutation.clear_applied(self.state)
        self.assertEqual(pruned_info["pruned"], 2)
        self.assertEqual(pruned_info["remaining"], 1)

        remaining = mutation.list_mutations(self.state)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["source"], "notes/n3.md")

    def test_doctor_diagnostics(self):
        diag1 = mutation.doctor(self.state)
        self.assertEqual(diag1["status"], "ok")
        self.assertEqual(diag1["queue_exists"], False)

        mutation.enqueue_mutation(
            self.state,
            "note_create",
            "notes/pending.md",
            {"text": "Pending note"},
        )
        diag2 = mutation.doctor(self.state)
        self.assertEqual(diag2["status"], "pending")
        self.assertEqual(diag2["pending_count"], 1)
        self.assertEqual(diag2["queue_exists"], True)

    def replay_cli(self, session, expected_marker, *flags):
        proc = subprocess.run([sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(self.state),
                               'mutation-queue', *(flags or ('--replay',))], cwd=self.vault,
                              capture_output=True, text=True, env=inherited_env(CLAUDE_CODE_SESSION_ID=session))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        base = self.state / 'receipt-reminders' / _hash(session)
        for suffix in ('.edited', '.cli'):
            self.assertEqual(base.with_suffix(suffix).exists(), expected_marker, (session, suffix))
        return json.loads(proc.stdout)

    def test_replay_window_for_a_new_conflict_copy_and_its_reconciled_retry(self):
        source = 'notes/shared.md'
        self.sync.note_create(source, 'initial')
        mutation_id = mutation.enqueue_mutation(self.state, 'note_create', source, {'text': 'queued'})['mutation_id']
        conflict = self.replay_cli('conflict-only', True)
        self.assertEqual((conflict['applied'], conflict['conflicts']), (0, 1))
        saved = conflict['mutations'][0]['conflict_path']
        self.assertTrue((self.vault / saved).is_file())

        self.sync.note_edit({'source': source, 'expected_sha256': _hash((self.vault / source).read_bytes()),
                             'edits': [{'old': 'initial', 'new': 'queued'}]})
        self.replay_cli('retry-only', False, '--retry', mutation_id)
        reconciled = self.replay_cli('reconciled-copy', False)
        self.assertEqual((reconciled['applied'], reconciled['conflicts']), (1, 0))
        self.assertTrue(reconciled['mutations'][0]['idempotent'])
        self.assertEqual(reconciled['mutations'][0]['conflict_path'], saved)
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def test_mixed_replay_window_follows_writes_even_when_receipts_or_notes_already_match(self):
        source = 'notes/existing.md'
        self.sync.note_create(source, 'same')
        receipt = {'event_id': 'queue-window', 'summary': 'done', 'refs': [source]}
        receipt_source = 'receipts/' + _hash(receipt['event_id']) + '.md'

        mutation.enqueue_mutation(self.state, 'receipt', receipt_source, receipt)
        self.assertEqual(self.replay_cli('new-receipt', True)['applied'], 1)
        original_receipt = (self.vault / receipt_source).read_bytes()
        mutation.enqueue_mutation(self.state, 'receipt', receipt_source, receipt)
        mutation.enqueue_mutation(self.state, 'note_update', source,
                                  {'text': 'same', 'expected_hash': _hash((self.vault / source).read_bytes())})
        mutation.enqueue_mutation(self.state, 'note_update', source, {'text': 'same', 'expected_hash': '0' * 64})
        unchanged = self.replay_cli('unchanged-mixed', False)
        self.assertEqual(unchanged['applied'], 3)
        self.assertEqual((self.vault / receipt_source).read_bytes(), original_receipt)

        mutation.enqueue_mutation(self.state, 'receipt', receipt_source, receipt)
        mutation.enqueue_mutation(self.state, 'note_create', source, {'text': 'same'})
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/fresh.md', {'text': 'new source'})
        self.assertEqual(self.replay_cli('mixed-with-write', True)['applied'], 3)
        self.assertTrue((self.vault / 'notes/fresh.md').is_file())
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        self.assertEqual(self.replay_cli('empty-replay', False)['replayed'], 0)

    def test_cli_mutation_queue_commands(self):
        def run_cli(*args):
            cmd = [sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state)] + list(args)
            proc = subprocess.run(cmd, capture_output=True, text=True, env=inherited_env(BEYIN_UPDATES_OFF="1"))
            try:
                data = json.loads(proc.stdout)
            except Exception:
                data = proc.stdout
            return data, proc.returncode

        # 1. doctor status via CLI
        res, code = run_cli("mutation-queue")
        self.assertEqual(code, 0)
        self.assertTrue(res["enabled"])
        self.assertNotIn("machine_id", res)
        self.assertEqual(res["pending_count"], 0)

        # 2. enqueue via CLI
        payload_file = self.tmp / "enqueue.json"
        payload_file.write_text(json.dumps({
            "action": "note_create",
            "source": "notes/cli-note.md",
            "payload": {"text": "From CLI", "metadata": {"title": "CLI Note"}}
        }), encoding="utf-8")

        res_enq, code_enq = run_cli("mutation-queue", "--enqueue", "--file", str(payload_file))
        self.assertEqual(code_enq, 0)
        self.assertEqual(res_enq["status"], "pending")
        self.assertEqual(res_enq["source"], "notes/cli-note.md")

        # 3. list via CLI
        res_list, code_list = run_cli("mutation-queue", "--list")
        self.assertEqual(code_list, 0)
        self.assertEqual(len(res_list), 1)

        # 4. replay via CLI
        res_rep, code_rep = run_cli("mutation-queue", "--replay")
        self.assertEqual(code_rep, 0)
        self.assertEqual(res_rep["applied"], 1)
        self.assertTrue((self.vault / "notes/cli-note.md").is_file())

        # 5. clear-applied via CLI
        res_clr, code_clr = run_cli("mutation-queue", "--clear-applied")
        self.assertEqual(code_clr, 0)
        self.assertEqual(res_clr["pruned"], 1)

    # Opt-in switch (#409 maintainer decision): off by default, machine-local, nothing written while off.

    def test_queue_is_off_by_default_and_writes_nothing(self):
        state = self.tmp / 'fresh-state'
        state.mkdir()
        for operation in (
                lambda: mutation.enqueue_mutation(state, 'note_create', 'notes/off.md', {'text': 'off'}),
                lambda: mutation.replay_mutations(self.vault, state, self.sync)):
            with self.assertRaisesRegex(ValueError, 'mutation queue is off'):
                operation()
        self.assertEqual(mutation.doctor(state), {'enabled': False})
        self.assertEqual(mutation.clear_applied(state)['pruned'], 0)
        self.assertEqual(mutation.list_mutations(state), [])
        self.assertEqual(list(state.iterdir()), [])
        self.assertFalse((self.vault / 'notes/off.md').exists())

    def test_switch_lives_in_state_and_never_in_vault_preferences(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': False})
        preferences = (self.vault / '.beyin-preferences.json').read_bytes()
        mutation.set_enabled(self.state, False)
        mutation.set_enabled(self.state, True)
        self.assertEqual(json.loads((self.state / mutation.SETTINGS_FILE).read_text()), {'schema': 1, 'enabled': True})
        self.assertEqual((self.vault / '.beyin-preferences.json').read_bytes(), preferences)
        mutation.set_enabled(self.state, False)
        with self.assertRaisesRegex(ValueError, 'mutation queue is off'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/off.md', {'text': 'off'})

    def test_invalid_switch_reads_off_and_is_not_rewritten(self):
        settings = self.state / mutation.SETTINGS_FILE
        for broken in (b'{broken', b'{"schema": 1, "enabled": "yes"}', b'{"schema": 1, "enabled": true, "x": 1}'):
            settings.write_bytes(broken)
            with self.assertRaisesRegex(ValueError, 'invalid'):
                mutation.enqueue_mutation(self.state, 'note_create', 'notes/off.md', {'text': 'off'})
            with self.assertRaisesRegex(ValueError, 'invalid'):
                mutation.set_enabled(self.state, True)
            report = mutation.doctor(self.state)
            self.assertEqual((report['enabled'], report['valid'], report['status']), (False, False, 'needs_attention'))
            self.assertEqual(settings.read_bytes(), broken)

    def test_cli_queue_is_off_by_default(self):
        state = self.tmp / 'cli-state'
        payload_file = self.tmp / 'off.json'
        payload_file.write_text(json.dumps({'action': 'note_create', 'source': 'notes/off.md',
                                            'payload': {'text': 'off'}}), encoding='utf-8')
        def run_cli(*args):
            cmd = [sys.executable, str(CLI), '--vault', str(self.vault), '--state', str(state)] + list(args)
            return subprocess.run(cmd, capture_output=True, text=True, env=inherited_env(BEYIN_UPDATES_OFF='1'))
        for args in (('--enqueue', '--file', str(payload_file)), ('--replay',)):
            proc = run_cli('mutation-queue', *args)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn('mutation queue is off', json.loads(proc.stderr)['message'])
        status = json.loads(run_cli('mutation-queue').stdout)
        self.assertEqual((status['enabled'], status['queue_exists'], status['identity']), (False, False, False))
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, mutation.SETTINGS_FILE, '.beyin-note-write'):
            self.assertFalse((state / name).exists(), name)
        self.assertFalse((self.vault / 'notes/off.md').exists())
        proc = run_cli('mutation-queue', '--enqueue', '--replay')
        self.assertEqual(proc.returncode, 2)

    # Crash consistency: an interrupted replay is reconciled, never double-applied or misreported.

    def test_crash_after_task_create_with_canonicalized_evidence_is_reconciled(self):
        from unittest.mock import patch
        from beyin_v3_sync import parse
        notes = self.vault / 'notes'
        notes.mkdir()
        (notes / 'e.md').write_text('Synthetic evidence\n', encoding='utf-8')
        payload = {'text': 'Task body', 'metadata': {
            'id': 'evidence-task', 'owner': 'test', 'status': 'inbox',
            'evidence_refs': ['notes/./e.md']}}
        source = 'tasks/evidence.md'
        mutation.enqueue_mutation(self.state, 'task_create', source, payload, vault=self.vault)
        with patch.object(mutation, '_save_all_mutations', side_effect=Crash):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        path = self.vault / source
        written = path.read_bytes()
        self.assertEqual(parse(written.decode('utf-8'))[0]['evidence_refs'], ['notes/e.md'])
        pending = mutation.list_mutations(self.state)[0]
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(pending['payload'], payload)
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
        item = mutation.list_mutations(self.state)[0]
        self.assertEqual((item['status'], item['idempotent']), ('applied', True))
        self.assertEqual(item['payload'], payload)
        self.assertEqual(path.read_bytes(), written)
        self.assertFalse(list(path.parent.glob('*.sync-conflict-*.md')))
        self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['replayed'], 0)

    def test_task_create_with_different_evidence_remains_a_conflict(self):
        notes = self.vault / 'notes'
        notes.mkdir()
        for name in ('first', 'second'):
            (notes / (name + '.md')).write_text('Synthetic evidence\n', encoding='utf-8')
        metadata = {'id': 'different-evidence', 'owner': 'test', 'status': 'inbox',
                    'evidence_refs': ['notes/./first.md']}
        source = 'tasks/different-evidence.md'
        mutation.enqueue_mutation(self.state, 'task_create', source,
                                  {'text': 'Task body', 'metadata': metadata}, vault=self.vault)
        self.sync.task_create(source, 'Task body', dict(metadata, evidence_refs=['notes/second.md']))
        written = (self.vault / source).read_bytes()
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (0, 1, 0), result)
        self.assertEqual((self.vault / source).read_bytes(), written)
        self.assertEqual(len(list((self.vault / 'tasks').glob('*.sync-conflict-*.md'))), 1)

    def _task(self):
        self.sync.task_create('tasks/crash.md', 'Crash body', {'id': 'crash-task', 'owner': 'test', 'status': 'inbox'})
        mutation.enqueue_mutation(self.state, 'task_update', 'tasks/crash.md',
            {'id': 'crash-task', 'expected_revision': 1, 'changes': {'status': 'active'}})
        return self.vault / 'tasks/crash.md'

    def test_crash_between_task_update_and_queue_ack_is_reconciled(self):
        from unittest.mock import patch
        from beyin_v3_sync import parse
        path = self._task()
        with patch.object(mutation, '_save_all_mutations', side_effect=Crash):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(parse(path.read_text(encoding='utf-8'))[0]['revision'], 2)
        self.assertEqual(mutation.list_mutations(self.state)[0]['status'], 'pending')
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
        item = mutation.list_mutations(self.state)[0]
        self.assertEqual((item['status'], item.get('reconciled')), ('applied', True))
        metadata = parse(path.read_text(encoding='utf-8'))[0]
        self.assertEqual((metadata['revision'], metadata['status']), (2, 'active'))

    def test_crash_inside_task_write_before_sync_is_recovered_and_reconciled(self):
        from unittest.mock import patch
        from beyin_v3_sync import parse
        path = self._task()
        # The source and the engine's write journal are on disk; the projection is not.
        with patch.object(self.sync, 'sync', side_effect=Crash):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(parse(path.read_text(encoding='utf-8'))[0]['revision'], 2)
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
        self.assertTrue(mutation.list_mutations(self.state)[0]['reconciled'])
        with self.sync.store._connect() as db:
            record = json.loads(db.execute("SELECT payload FROM records WHERE id='crash-task'").fetchone()[0])
        self.assertEqual((record['revision'], record['status']), (2, 'active'))

    def test_task_update_lost_to_another_writer_stays_a_conflict(self):
        path = self._task()
        self.sync.update_task('crash-task', 1, {'status': 'waiting'})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (0, 1), result)
        self.assertIn('"status": "waiting"', path.read_text(encoding='utf-8'))
        self.assertFalse(list(path.parent.glob('*.sync-conflict-*.md')))

    def test_crash_between_note_update_and_queue_ack_leaves_no_conflict_copy(self):
        from unittest.mock import patch
        self.sync.note_create('notes/crash.md', 'before')
        path = self.vault / 'notes/crash.md'
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/crash.md',
            {'text': 'after', 'expected_hash': _hash(path.read_bytes())})
        with patch.object(mutation, '_save_all_mutations', side_effect=Crash):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        written = path.read_bytes()
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (1, 0), result)
        self.assertTrue(mutation.list_mutations(self.state)[0]['reconciled'])
        self.assertEqual(path.read_bytes(), written)
        self.assertFalse(list(path.parent.glob('*.sync-conflict-*.md')))

    def test_crash_between_note_update_and_queue_ack_on_crlf_note_is_reconciled(self):
        # A queued note_update replaces the whole note; on a CRLF note the written bytes must stay
        # the ones the replay predicts, or an interrupted update becomes a conflict copy (#951).
        from unittest.mock import patch
        path = self.vault / 'notes/crlf-crash.md'
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'# Title\r\n\r\nbefore line\r\n')
        self.sync.sync()
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/crlf-crash.md',
            {'text': 'after\nsecond', 'expected_hash': _hash(path.read_bytes())})
        with patch.object(mutation, '_save_all_mutations', side_effect=Crash):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        written = path.read_bytes()
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (1, 0), result)
        self.assertEqual(path.read_bytes(), written)
        self.assertFalse(list(path.parent.glob('*.sync-conflict-*.md')))

    def test_note_update_keeps_the_persons_comments_bom_and_line_endings(self):
        path = self.vault / 'notes/plan.md'
        path.parent.mkdir(exist_ok=True)
        header = '\ufeff---\r\n# belgeler Drive klasöründe\r\ntitle: Plan  # geçici ad\r\ntags: [iş]\r\n---\r\n'
        path.write_bytes((header + 'önce\r\n').encode('utf-8'))
        self.sync.sync()
        mutation.enqueue_mutation(self.state, 'note_update', 'notes/plan.md', {
            'text': 'bir\niki', 'metadata': {'title': 'Yeni plan'}, 'expected_hash': _hash(path.read_bytes())})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (1, 0), result)
        self.assertEqual(path.read_bytes().decode('utf-8'),
                         header.replace('title: Plan ', 'title: "Yeni plan" ') + 'bir\r\niki\r\n')

    def test_note_update_uses_header_crlf_only_when_body_has_no_line_break(self):
        source = 'notes/plan.md'
        path = self.vault / source
        path.parent.mkdir()
        header = '\ufeff---\r\ntitle: Plan  # başlık\r\n---\r\n'
        for body, metadata, ending in (('önce', {}, '\r\n'),
                                       ('önce', {'title': 'İş'}, '\r\n'),
                                       ('önce\n', {}, '\n')):
            with self.subTest(body=body, metadata=metadata):
                before = (header + body).encode('utf-8')
                path.write_bytes(before)
                self.sync.sync()
                payload = {'text': 'İlk\nÖlçü', 'metadata': metadata, 'expected_hash': _hash(before)}
                mutation.enqueue_mutation(self.state, 'note_update', source, payload)
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual((result['applied'], result['failed'], result['conflicts']), (1, 0, 0), result)
                expected = header.replace('Plan', '"İş"') if metadata else header
                self.assertEqual(path.read_bytes().decode('utf-8'), expected + 'İlk' + ending + 'Ölçü' + ending)

    def test_note_update_below_a_bare_header_and_with_windows_text_is_applied_once(self):
        path = self.vault / 'notes/plan.md'
        path.parent.mkdir(exist_ok=True)
        for before, text, after in (('---\ntitle: Plan\n---', 'yeni\nmetin', '---\ntitle: Plan\n---\nyeni\nmetin\n'),
                                    ('---\ntitle: Plan\n---\nönce\n', 'a\r\nb', '---\ntitle: Plan\n---\na\nb\n')):
            with self.subTest(before=before):
                path.write_bytes(before.encode('utf-8'))
                self.sync.sync()
                payload = {'text': text, 'metadata': {}, 'expected_hash': _hash(path.read_bytes())}
                mutation.enqueue_mutation(self.state, 'note_update', 'notes/plan.md', payload)
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual((result['applied'], result['failed']), (1, 0), result)
                self.assertEqual(path.read_bytes().decode('utf-8'), after)
                # After a crash the replay must see its own work in the note, not a conflict.
                self.assertEqual(mutation._updated_note(self.sync, after, payload), after)

    def test_crash_after_note_create_with_retry_key_or_evidence_is_reconciled(self):
        # note_create drops a metadata idempotency_key and stores evidence_refs canonically (#443);
        # the replay's byte prediction must match, or an interrupted create becomes a conflict copy.
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/ev.md').write_text('evidence\n', encoding='utf-8')
        for name, metadata in (('key', {'idempotency_key': 'retry-1'}),
                               ('refs', {'evidence_refs': ['notes/./ev.md']}),
                               ('both', {'idempotency_key': 'retry-2', 'evidence_refs': ['notes/ev.md'], 'title': 'T'})):
            with self.subTest(name=name):
                source = 'notes/created-' + name + '.md'
                mutation.enqueue_mutation(self.state, 'note_create', source, {'text': 'body', 'metadata': metadata})
                self.sync.note_create(source, 'body', dict(metadata))  # written, queue not yet acknowledged
                written = (self.vault / source).read_bytes()
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
                self.assertEqual((self.vault / source).read_bytes(), written)
        self.assertFalse(list((self.vault / 'notes').glob('*.sync-conflict-*.md')))
        # A different note at the same source is still isolated as a conflict.
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/other.md',
                                  {'text': 'body', 'metadata': {'idempotency_key': 'retry-3'}})
        (self.vault / 'notes/other.md').write_text('someone else\n', encoding='utf-8')
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts']), (0, 1), result)

    def test_crash_after_task_write_with_noncanonical_evidence_is_reconciled(self):
        # task_create and update_task store evidence_refs canonically (notes/./e.md -> notes/e.md);
        # the reconciliation after a crash before the queue acknowledgement must compare that form,
        # or the write becomes a false conflict (and, for a create, a task conflict copy).
        from unittest.mock import patch
        from beyin_v3_sync import parse
        (self.vault / 'notes').mkdir()
        for name in ('e', 'f'):
            (self.vault / f'notes/{name}.md').write_text('evidence\n', encoding='utf-8')
        path = self.vault / 'tasks/evidence.md'
        for action, payload, stored in (
                ('task_create', {'text': 'Evidence task', 'metadata': {
                    'id': 'evidence-task', 'owner': 'test', 'status': 'active', 'evidence_refs': ['notes/./e.md']}},
                 ['notes/e.md']),
                ('task_update', {'id': 'evidence-task', 'expected_revision': 1,
                                 'changes': {'evidence_refs': ['notes/./e.md', 'notes//f.md']}},
                 ['notes/e.md', 'notes/f.md'])):
            with self.subTest(action=action):
                mutation.enqueue_mutation(self.state, action, 'tasks/evidence.md', payload)
                with patch.object(mutation, '_save_all_mutations', side_effect=Crash):
                    with self.assertRaises(Crash):
                        mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual(parse(path.read_text(encoding='utf-8'))[0]['evidence_refs'], stored)
                written = path.read_bytes()
                result = mutation.replay_mutations(self.vault, self.state, self.sync)
                self.assertEqual((result['applied'], result['conflicts'], result['failed']), (1, 0, 0), result)
                self.assertEqual(mutation.list_mutations(self.state)[-1]['status'], 'applied')
                self.assertEqual(path.read_bytes(), written)
        self.assertFalse(list((self.vault / 'tasks').glob('*.sync-conflict-*.md')))

    def test_each_mutation_is_acknowledged_before_the_next_one(self):
        from unittest.mock import patch
        for name in ('first', 'second'):
            mutation.enqueue_mutation(self.state, 'note_create', f'notes/{name}.md', {'text': name})
        original = self.sync.note_create
        def die_on_second(source, *args, **kwargs):
            if source == 'notes/second.md':
                raise Crash
            return original(source, *args, **kwargs)
        with patch.object(self.sync, 'note_create', side_effect=die_on_second):
            with self.assertRaises(Crash):
                mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual([m['status'] for m in mutation.list_mutations(self.state)], ['applied', 'pending'])
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['replayed'], result['applied']), (1, 1), result)

    # Bounded, anonymous, Windows-safe local state.

    def test_queue_records_stay_bounded(self):
        notes = self.vault / 'notes'
        notes.mkdir()
        for number in range(20):
            (notes / f'x{number}.sync-conflict-20260101-000000-abc.md').write_text('x', encoding='utf-8')
        self.sync.task_create('tasks/bounded.md', 'Private task body', {'id': 'bounded', 'owner': 'test', 'status': 'inbox'})
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/bounded.md', {'text': 'bounded'})
        mutation.enqueue_mutation(self.state, 'task_update', 'tasks/bounded.md',
            {'id': 'bounded', 'expected_revision': 1, 'changes': {'status': 'active'}})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(result['applied'], 2, result)
        for item in mutation.list_mutations(self.state):
            self.assertLessEqual(set(item['result']), set(mutation._RESULT_FIELDS))
        queue = (self.state / mutation.MUTATION_QUEUE_FILE).read_text(encoding='utf-8')
        self.assertNotIn('sync-conflict', queue)
        self.assertNotIn('Private task body', queue)

    def test_identity_is_anonymous_and_stays_out_of_vault_and_doctor(self):
        import getpass
        import socket
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/anon.md', {'text': 'anon'})
        mutation.replay_mutations(self.vault, self.state, self.sync)
        device = json.loads((self.state / mutation.DEVICE_FILE).read_text(encoding='utf-8'))
        self.assertEqual(set(device), {'schema', 'device'})
        machine_id = device['device']
        self.assertEqual(mutation.list_mutations(self.state)[0]['machine_id'], machine_id)
        local = (self.state / mutation.DEVICE_FILE).read_text(encoding='utf-8') + \
            (self.state / mutation.MUTATION_QUEUE_FILE).read_text(encoding='utf-8')
        try:
            names = [getpass.getuser(), socket.gethostname()]
        except Exception:
            names = [socket.gethostname()]
        for name in names:
            if len(name) >= 4:
                self.assertNotIn(name, local)
        self.assertNotIn(str(Path.home()), local)
        self.assertNotIn(str(self.vault), local)
        for path in self.vault.rglob('*'):
            if path.is_file():
                self.assertNotIn(machine_id.encode(), path.read_bytes(), path)
        self.assertNotIn(machine_id, json.dumps(mutation.doctor(self.state)))

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_queue_file_is_owner_only_from_the_first_append(self):
        import stat
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/private-text.md', {'text': 'private text'})
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, mutation.SETTINGS_FILE):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)

    def test_identity_is_stable_after_presence_appears(self):
        first = mutation.get_machine_id(self.state)
        (self.state / mutation.PRESENCE_DEVICE_FILE).write_text(
            json.dumps({'schema': 1, 'device': 'f' * 32}), encoding='utf-8')
        self.assertEqual(mutation.get_machine_id(self.state), first)

    def test_queue_rewrite_retries_windows_sharing_violations(self):
        from unittest.mock import patch
        import beyin_v3_sync
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/win.md', {'text': 'win'})
        with patch.object(os, 'replace', wraps=os.replace) as safe:
            mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertIn(self.state / mutation.MUTATION_QUEUE_FILE, [Path(call.args[1]) for call in safe.call_args_list])
        self.assertFalse(list(self.state.glob('.mqueue-*')))

    def test_human_output_names_the_switch_and_counts(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        try:
            import beyin_entry
        finally:
            sys.path.remove(str(ROOT / 'scripts'))
        off = beyin_entry.human_result(mutation.status(self.tmp / 'absent-state'), 'mutation-queue')
        self.assertIn('kapalı (açmak için: beyin.py mutation-queue --enable)', off)
        item = mutation.enqueue_mutation(self.state, 'task_update', 'tasks/missing.md',
            {'id': 'missing', 'expected_revision': 1, 'changes': {'status': 'active'}})
        mutation.replay_mutations(self.vault, self.state, self.sync)
        dismissed = beyin_entry.human_result(mutation.resolve(self.state, item['mutation_id']), 'mutation-queue')
        self.assertEqual(dismissed, 'Kuyruk kaydı ' + item['mutation_id'] + ': dismissed.')
        lines = beyin_entry.human_result({'status': 'observed_metadata', 'mutation_queue': mutation.doctor(self.state)},
                                         'doctor').splitlines()
        self.assertIn('Çevrimdışı işlem kuyruğu: açık (0 bekleyen, 0 çakışma, 0 başarısız)', lines)
        quiet = beyin_entry.human_result({'status': 'observed_metadata', 'mutation_queue': {'enabled': False}}, 'doctor')
        self.assertNotIn('kuyruğ', quiet)

    # Input checks and review exits.

    def test_enqueue_refuses_another_vault_before_queue_or_identity_writes(self):
        other = self.tmp / 'other-vault'
        other.mkdir()
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/from-other.md',
                                      {'text': 'Other vault content'}, vault=other)
        for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE, '.beyin-note-write'):
            self.assertFalse((self.state / name).exists(), name)
        self.assertEqual(mutation.replay_mutations(self.vault, self.state)['applied'], 0)
        self.assertFalse((self.vault / 'notes/from-other.md').exists())

    def test_first_enqueue_binds_fresh_state_and_rejects_a_different_vault(self):
        state = self.tmp / 'queue-only-state'
        mutation.set_enabled(state, True)
        payload = {'text': 'Once'}
        mutation.enqueue_mutation(state, 'note_create', 'notes/bound.md', payload,
                                  vault=self.vault / '.', mutation_id='client-bound-1')
        before = {name: (state / name).read_bytes()
                  for name in (mutation.MUTATION_QUEUE_FILE, mutation.DEVICE_FILE)}
        other = self.tmp / 'other-vault'
        other.mkdir()
        # Even a duplicate client id must not accept the wrong vault.
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            mutation.enqueue_mutation(state, 'note_create', 'notes/bound.md', payload,
                                      vault=other, mutation_id='client-bound-1')
        for name, content in before.items():
            self.assertEqual((state / name).read_bytes(), content)
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            mutation.replay_mutations(other, state)
        result = mutation.replay_mutations(self.vault, state)
        self.assertEqual((result['applied'], result['failed']), (1, 0), result)
        self.assertFalse((other / 'notes/bound.md').exists())

    def test_enqueue_refuses_state_inside_supplied_vault(self):
        state = self.vault / 'queue-state'
        mutation.set_enabled(state, True)
        with self.assertRaisesRegex(ValueError, 'runtime must be outside vault'):
            mutation.enqueue_mutation(state, 'note_create', 'notes/inside.md',
                                      {'text': 'Private queued content'}, vault=self.vault)
        self.assertEqual({path.name for path in state.iterdir()}, {mutation.SETTINGS_FILE})

    def test_concurrent_first_enqueues_cannot_mix_vaults(self):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from threading import Barrier
        from unittest.mock import patch
        from beyin_v3 import MemoryStore
        state = self.tmp / 'racing-state'
        mutation.set_enabled(state, True)
        other = self.tmp / 'other-vault'
        other.mkdir()
        barrier = Barrier(2)
        original_connect = MemoryStore._connect

        class BindingCursor:
            def __init__(self, cursor):
                self.cursor = cursor

            def fetchone(self):
                row = self.cursor.fetchone()
                if row is None:
                    # Both initializers observed an unbound database before either claims it.
                    barrier.wait(timeout=10)
                return row

        class Database:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *args):
                cursor = self.db.execute(sql, *args)
                return BindingCursor(cursor) if sql == "SELECT value FROM metadata WHERE key='vault_root'" else cursor

            def __getattr__(self, name):
                return getattr(self.db, name)

        @contextmanager
        def connect(store):
            with original_connect(store) as db:
                yield Database(db)

        def enqueue(vault):
            try:
                mutation.enqueue_mutation(state, 'note_create', 'notes/' + vault.name + '.md',
                                          {'text': vault.name}, vault=vault)
                return vault, None
            except ValueError as exc:
                return vault, str(exc)

        with patch.object(MemoryStore, '_connect', connect), ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(enqueue, (self.vault, other)))
        accepted = [vault for vault, error in outcomes if error is None]
        rejected = [(vault, error) for vault, error in outcomes if error is not None]
        self.assertEqual(len(accepted), 1, outcomes)
        self.assertEqual(len(rejected), 1, outcomes)
        self.assertIn('runtime belongs to another vault', rejected[0][1])
        self.assertEqual(len(mutation.list_mutations(state)), 1)
        result = mutation.replay_mutations(accepted[0], state)
        self.assertEqual((result['applied'], result['failed']), (1, 0), result)
        self.assertTrue((accepted[0] / ('notes/' + accepted[0].name + '.md')).is_file())
        self.assertFalse((accepted[0] / ('notes/' + rejected[0][0].name + '.md')).exists())
        self.assertFalse((rejected[0][0] / 'notes').exists())

    def test_cli_enqueue_refuses_state_bound_to_another_vault(self):
        other = self.tmp / 'other-vault'
        other.mkdir()
        payload_file = self.tmp / 'wrong-vault.json'
        payload_file.write_text(json.dumps({'action': 'note_create', 'source': 'notes/other.md',
                                            'payload': {'text': 'Other vault content'}}), encoding='utf-8')
        proc = subprocess.run([sys.executable, str(CLI), '--vault', str(other), '--state', str(self.state),
                               'mutation-queue', '--enqueue', '--file', str(payload_file)],
                              capture_output=True, text=True, env=inherited_env(BEYIN_UPDATES_OFF='1'))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn('runtime belongs to another vault', json.loads(proc.stderr)['message'])
        self.assertEqual(mutation.list_mutations(self.state), [])
        self.assertFalse((self.state / mutation.DEVICE_FILE).exists())

    def test_enqueue_rejects_malformed_payloads_before_queueing(self):
        for action, source, payload in [
                ('note_create', 'notes/a.md', {'text': ''}),
                ('note_create', 'notes/a.md', {'text': 'a', 'metadata': []}),
                ('note_create', 'C:/notes/a.md', {'text': 'a'}),
                ('note_create', 'notes/a:stream.md', {'text': 'a'}),
                ('task_create', 'tasks/a.md', {'text': 'a'}),
                ('task_update', 'tasks/a.md', {'id': 'a', 'expected_revision': True, 'changes': {'status': 'active'}}),
                ('task_update', 'tasks/a.md', {'id': 'a', 'expected_revision': 1, 'changes': {}}),
                ('receipt', 'receipts/a.md', {'event_id': 'a', 'summary': 'a', 'refs': []}),
                ('delete', 'notes/a.md', {})]:
            with self.assertRaises(ValueError, msg=(action, payload)):
                mutation.enqueue_mutation(self.state, action, source, payload)
        self.assertFalse((self.state / mutation.MUTATION_QUEUE_FILE).exists())

    def test_client_mutation_id_makes_a_resend_a_no_op(self):
        payload = {'text': 'once'}
        first = mutation.enqueue_mutation(self.state, 'note_create', 'notes/once.md', payload, mutation_id='client-0001')
        again = mutation.enqueue_mutation(self.state, 'note_create', 'notes/once.md', payload, mutation_id='client-0001')
        self.assertEqual(first['mutation_id'], 'client-0001')
        self.assertTrue(again['duplicate'])
        self.assertEqual(len(mutation.list_mutations(self.state)), 1)
        with self.assertRaisesRegex(ValueError, 'different mutation'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/other.md', payload, mutation_id='client-0001')
        with self.assertRaisesRegex(ValueError, 'mutation_id'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/once.md', payload, mutation_id='../x')

    def test_client_mutation_id_stays_a_no_op_after_clear_applied(self):
        payload = {'text': 'first version'}
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/a.md', payload, mutation_id='client-0001')
        self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['applied'], 1)
        self.assertEqual(mutation.clear_applied(self.state)['pruned'], 1)
        (self.vault / 'notes/a.md').unlink()  # The person deletes the note after the first replay.
        self.sync.sync()
        again = mutation.enqueue_mutation(self.state, 'note_create', 'notes/a.md', payload, mutation_id='client-0001')
        self.assertTrue(again.get('duplicate'))
        self.assertEqual(again['status'], 'applied')
        self.assertEqual(mutation.list_mutations(self.state), [])
        self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['applied'], 0)
        self.assertFalse((self.vault / 'notes/a.md').exists())
        with self.assertRaisesRegex(ValueError, 'different mutation'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/a.md', {'text': 'other'},
                                      mutation_id='client-0001')

    def test_a_retried_clear_keeps_every_distinct_pruned_id(self):
        from unittest.mock import patch
        older = [{'mutation_id': f'older-{n:04d}', 'action': 'note_create', 'source': f'notes/o{n}.md',
                  'status': 'applied', 'payload_sha256': mutation._payload_digest({'text': f'o{n}'})}
                 for n in range(mutation.TOMBSTONE_MAX_RECORDS - 1)]
        (self.state / mutation.TOMBSTONE_FILE).write_text(json.dumps(older), encoding='utf-8')
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/new.md', {'text': 'new'}, mutation_id='client-new1')
        mutation.replay_mutations(self.vault, self.state, self.sync)
        with patch.object(mutation, '_save_all_mutations', side_effect=OSError('queue replace failed')):
            with self.assertRaises(OSError):
                mutation.clear_applied(self.state)
        self.assertEqual(mutation.clear_applied(self.state)['pruned'], 1)
        again = mutation.enqueue_mutation(self.state, 'note_create', 'notes/o0.md', {'text': 'o0'},
                                          mutation_id='older-0000')
        self.assertTrue(again.get('duplicate'), 'the retried clear must not evict the oldest distinct id')
        self.assertEqual(mutation.list_mutations(self.state), [])

    def test_status_reports_a_damaged_tombstone_file(self):
        (self.state / mutation.TOMBSTONE_FILE).write_text('{broken', encoding='utf-8')
        self.assertEqual(mutation.doctor(self.state)['status'], 'invalid')
        with self.assertRaisesRegex(ValueError, 'preserve and repair'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/x.md', {'text': 'x'}, mutation_id='client-x001')

    def test_retried_note_update_conflict_reuses_its_copy_and_lists_every_copy(self):
        path = self.vault / 'notes/b.md'
        self.sync.note_edit({'source': 'notes/b.md', 'expected_sha256': None, 'content': 'one\n'})
        old = _hash(path.read_bytes())
        path.write_bytes(b'two\n')  # Another device changed the note before this update replays.
        item = mutation.enqueue_mutation(self.state, 'note_update', 'notes/b.md',
                                         {'text': 'offline text', 'expected_hash': old})
        first = mutation.replay_mutations(self.vault, self.state, self.sync)['mutations'][0]
        self.assertEqual(first['status'], 'conflict')
        for _ in range(2):
            mutation.resolve(self.state, item['mutation_id'], retry=True)
            self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['conflicts'], 1)
        copies = lambda: sorted(p.relative_to(self.vault).as_posix() for p in path.parent.glob('b.sync-conflict-*.md'))
        self.assertEqual(copies(), [first['conflict_path']], 'a retry with the same offline text adds no copy')
        path.write_bytes(b'---\nproject: nebula\n---\nthree\n')  # Now the copy carries other metadata.
        mutation.resolve(self.state, item['mutation_id'], retry=True)
        mutation.replay_mutations(self.vault, self.state, self.sync)
        record, = mutation.list_mutations(self.state)
        self.assertEqual(len(copies()), 2)
        self.assertEqual(record['conflict_paths'][0], first['conflict_path'])
        self.assertEqual(sorted(record['conflict_paths']), copies())
        self.assertEqual(record['conflict_path'], record['conflict_paths'][-1])

    def _conflicted_update(self):
        path = self.vault / 'notes/b.md'
        self.sync.note_edit({'source': 'notes/b.md', 'expected_sha256': None, 'content': 'one\n'})
        old = _hash(path.read_bytes())
        path.write_bytes(b'---\nproject: alpha\n---\ntwo\n')
        item = mutation.enqueue_mutation(self.state, 'note_update', 'notes/b.md',
                                         {'text': 'offline text', 'expected_hash': old})
        first = mutation.replay_mutations(self.vault, self.state, self.sync)['mutations'][0]
        self.assertEqual(first['status'], 'conflict')
        return path, item['mutation_id'], first['conflict_path']

    def _copies(self, path):
        return sorted(p.name for p in path.parent.glob(path.stem + '.sync-conflict-*.md'))

    def _retry(self, mutation_id):
        mutation.resolve(self.state, mutation_id, retry=True)
        return mutation.replay_mutations(self.vault, self.state, self.sync)['mutations'][0]

    def test_a_retry_reuses_any_recorded_copy_with_the_same_bytes(self):
        path, mutation_id, first = self._conflicted_update()
        path.write_bytes(b'---\nproject: beta\n---\ntwo\n')
        self.assertEqual(self._retry(mutation_id)['status'], 'conflict')
        path.write_bytes(b'---\nproject: alpha\n---\nthree\n')  # Back to the first metadata.
        again = self._retry(mutation_id)
        self.assertEqual(again['conflict_path'], first)
        self.assertEqual(len(self._copies(path)), 2)
        (self.vault / first).unlink()  # A copy the person deleted is not a read error.
        self.assertEqual(self._retry(mutation_id)['status'], 'conflict')
        self.assertEqual(len(self._copies(path)), 2)

    def test_a_copy_that_cannot_be_read_does_not_add_another(self):
        from unittest.mock import patch
        path, mutation_id, first = self._conflicted_update()
        open_file = Path.open
        def locked_copy(target, *args, **kwargs):
            if target.name == Path(first).name:
                raise PermissionError(13, 'held by another program')
            return open_file(target, *args, **kwargs)
        with patch.object(Path, 'open', locked_copy):
            self.assertEqual(self._retry(mutation_id)['status'], 'failed')
        self.assertEqual(self._copies(path), [Path(first).name])

    def test_damaged_copy_history_is_refused_before_any_write(self):
        path, mutation_id, first = self._conflicted_update()
        (self.vault / 'notes/other.md').write_bytes((self.vault / first).read_bytes())
        queue = self.state / mutation.MUTATION_QUEUE_FILE
        for history in ({'conflict_path': 'notes/other.md', 'conflict_paths': ['notes/other.md']},
                        {'conflict_paths': first}):
            with self.subTest(history=history):
                record = json.loads(queue.read_text(encoding='utf-8'))
                record.update(history)
                queue.write_text(json.dumps(record) + '\n', encoding='utf-8')
                done = self._retry(mutation_id)
                self.assertEqual(done['status'], 'failed')
                self.assertIn('conflict copy history', done['error'])
                self.assertEqual(self._copies(path), [Path(first).name])

    def test_enqueue_and_replay_keep_the_runtime_vault_binding(self):
        # An enqueue for another vault is refused like an ordinary write, so a replay from this
        # vault cannot write that vault's content here (review on #409).
        other = self.tmp / 'other-vault'
        other.mkdir()
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            mutation.enqueue_mutation(self.state, 'note_create', 'notes/other.md', {'text': 'other'}, vault=other)
        payload_file = self.tmp / 'other.json'
        payload_file.write_text(json.dumps({'action': 'note_create', 'source': 'notes/other.md',
                                            'payload': {'text': 'other'}}), encoding='utf-8')
        proc = subprocess.run([sys.executable, str(CLI), '--vault', str(other), '--state', str(self.state),
                               'mutation-queue', '--enqueue', '--file', str(payload_file)],
                              capture_output=True, text=True, env=inherited_env(BEYIN_UPDATES_OFF='1'))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn('runtime belongs to another vault', json.loads(proc.stderr)['message'])
        self.assertEqual(mutation.list_mutations(self.state), [])
        # An unbound runtime is bound by its first enqueue, as by an ordinary write.
        fresh = self.tmp / 'fresh-state'
        mutation.set_enabled(fresh, True)
        mutation.enqueue_mutation(fresh, 'note_create', 'notes/other.md', {'text': 'other'}, vault=other)
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            SyncEngine(self.vault, fresh)
        # A record keeps a digest of its binding, never the path. One bound to another vault
        # (a runtime reset after it was queued) fails without writing; an older record without
        # the field replays against this runtime's vault as before.
        bound = mutation.enqueue_mutation(self.state, 'note_create', 'notes/bound.md', {'text': 'bound'},
                                          vault=self.vault)
        queue = (self.state / mutation.MUTATION_QUEUE_FILE).read_text(encoding='utf-8')
        for path in (self.vault, self.vault.resolve()):
            self.assertNotIn(str(path), queue)
        foreign = dict(bound, mutation_id='foreign-01', source='notes/foreign.md',
                       vault_binding=mutation._vault_binding(other.resolve()))
        legacy = {key: value for key, value in bound.items() if key != 'vault_binding'}
        legacy.update(mutation_id='legacy-01', source='notes/legacy.md')
        mutation._save_all_mutations(self.state, [bound, foreign, legacy])
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (2, 0, 1), result)
        items = {item['mutation_id']: item for item in mutation.list_mutations(self.state)}
        self.assertEqual((items['foreign-01']['status'], items['foreign-01']['error']),
                         ('failed', 'ValueError: queued mutation belongs to another vault'))
        self.assertTrue((self.vault / 'notes/bound.md').is_file())
        self.assertTrue((self.vault / 'notes/legacy.md').is_file())
        self.assertFalse((self.vault / 'notes/foreign.md').exists())
        self.assertFalse((other / 'notes').exists())

    def test_reviewed_conflicts_and_failures_can_be_retried_or_dismissed(self):
        item = mutation.enqueue_mutation(self.state, 'task_update', 'tasks/missing.md',
            {'id': 'missing', 'expected_revision': 1, 'changes': {'status': 'active'}})
        self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['failed'], 1)
        self.assertEqual(mutation.doctor(self.state)['status'], 'needs_attention')
        self.assertEqual(mutation.resolve(self.state, item['mutation_id'], retry=True)['status'], 'pending')
        self.assertEqual(mutation.replay_mutations(self.vault, self.state, self.sync)['failed'], 1)
        self.assertEqual(mutation.resolve(self.state, item['mutation_id'])['status'], 'dismissed')
        with self.assertRaisesRegex(ValueError, 'only conflict or failed'):
            mutation.resolve(self.state, item['mutation_id'], retry=True)
        with self.assertRaisesRegex(ValueError, 'unknown mutation id'):
            mutation.resolve(self.state, 'not-a-real-id')
        self.assertEqual(mutation.doctor(self.state)['status'], 'ok')
        self.assertEqual(mutation.clear_applied(self.state), {'status': 'succeeded', 'pruned': 1, 'remaining': 0})

    def _pending_written_note(self, source='notes/recovered.md'):
        # Model a create interrupted after writing Markdown, before indexing and queue ack.
        payload = {'text': 'Synthetic recovered note'}
        mutation.enqueue_mutation(self.state, 'note_create', source, payload)
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(mutation._created_note(self.sync, payload))
        return path

    def test_replay_reports_final_sync_lock_without_replaying_applied_writes(self):
        import sqlite3
        path = self._pending_written_note()
        written, modified = path.read_bytes(), path.stat().st_mtime_ns
        self.sync.store.busy_timeout = .01
        blocker = sqlite3.connect(self.sync.store.database)
        try:
            blocker.execute('BEGIN IMMEDIATE')
            result = mutation.replay_mutations(self.vault, self.state, self.sync)
        finally:
            blocker.rollback()
            blocker.close()
        self.assertEqual((result['status'], result['applied'], result['failed']), ('succeeded', 1, 0))
        self.assertEqual(result['source_sync']['status'], 'error')
        self.assertEqual(result['source_sync']['error'], 'OperationalError')
        self.assertIn('beyin.py sync', result['source_sync']['hint'])
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (written, modified))
        self.assertEqual(mutation.list_mutations(self.state)[0]['status'], 'applied')
        self.assertNotIn('source_sync', mutation.list_mutations(self.state)[0])
        with self.sync.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM markdown_sources WHERE source=?',
                                        ('notes/recovered.md',)).fetchone()[0], 0)
        # An empty replay is not a resync command. The reported recovery step indexes the note.
        again = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual(again['replayed'], 0)
        self.assertNotIn('source_sync', again)
        with self.sync.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM markdown_sources WHERE source=?',
                                        ('notes/recovered.md',)).fetchone()[0], 0)
        self.assertEqual(self.sync.sync()['status'], 'succeeded')
        with self.sync.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM markdown_sources WHERE source=?',
                                        ('notes/recovered.md',)).fetchone()[0], 1)
        self.assertEqual(path.read_bytes(), written)

    def test_replay_preserves_bounded_final_sync_warnings(self):
        self._pending_written_note()
        for index in range(25):
            (self.vault / f'notes/unreadable-{index}.md').write_bytes(b'\xff')
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        details = result['source_sync']
        self.assertEqual(details['status'], 'degraded')
        self.assertEqual(details['warning_count'], 25)
        self.assertEqual(len(details['warnings']), 20)
        self.assertTrue(details['truncated'])
        self.assertNotIn('source_sync', (self.state / mutation.MUTATION_QUEUE_FILE).read_text())

    def test_replay_preserves_bounded_final_sync_conflicts(self):
        from beyin_v3_sync import render
        self._pending_written_note()
        for index in range(25):
            for copy in ('a', 'b'):
                (self.vault / f'notes/duplicate-{index}-{copy}.md').write_text(
                    render({'id': f'duplicate-{index}'}, 'Synthetic duplicate\n'), encoding='utf-8')
        for index in range(25):  # an id another writer owns is a conflict; a copied id is not
            (self.vault / f'notes/taken-{index}.md').write_text(
                render({'id': f'taken-{index}'}, 'Synthetic taken id\n'), encoding='utf-8')
            self.sync.store.ingest({'id': f'taken-{index}', 'text': 'Another writer.', 'source': 'notes/duplicate-0-a.md'})
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        details = result['source_sync']
        self.assertEqual(details['status'], 'conflict')
        self.assertEqual(details['warning_count'], 50)
        self.assertEqual(details['conflict_count'], 25)
        self.assertEqual(len(details['conflicts']), 20)
        self.assertTrue(details['truncated'])
        self.assertEqual((result['applied'], result['conflicts']), (1, 0))

    def test_replay_clean_sync_and_human_counts_stay_unchanged(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        try:
            import beyin_entry
        finally:
            sys.path.remove(str(ROOT / 'scripts'))
        self._pending_written_note()
        result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertNotIn('source_sync', result)
        self.assertEqual(beyin_entry.human_result(result, 'mutation-queue'),
                         'Kuyruk yeniden çalıştırıldı: 1 uygulandi, 0 cakisma, 0 basarisiz.')
        for status in ('error', 'degraded', 'conflict'):
            with self.subTest(status=status):
                human = beyin_entry.human_result(dict(result, source_sync={'status': status}), 'mutation-queue')
                self.assertIn('Kaynak eşitlemesi', human)
                self.assertIn('beyin.py sync', human)

    def test_installed_replay_reports_sync_error_without_exception_contents(self):
        from v3_package_helpers import install, isolated_env
        env = isolated_env(self.tmp / 'home')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        with self.sync.store._connect() as db:
            db.execute("""CREATE TRIGGER synthetic_sync_failure BEFORE INSERT ON metadata
                WHEN NEW.key='last_sync_time' BEGIN
                SELECT RAISE(FAIL, 'synthetic private source text'); END""")
        sources = {}
        for mode in ('--json', '--human'):
            with self.subTest(mode=mode):
                path = self._pending_written_note('notes/' + mode[2:] + '.md')
                written = path.read_bytes()
                sources[path] = written
                proc = subprocess.run([sys.executable, str(self.vault / 'beyin.py'),
                    'mutation-queue', '--replay', mode], cwd=self.vault, env=env,
                    text=True, encoding='utf-8', capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn('synthetic private source text', proc.stdout + proc.stderr)
                self.assertIn('beyin.py sync', proc.stdout)
                if mode == '--json':
                    result = json.loads(proc.stdout)
                    self.assertEqual(result['source_sync']['error'], 'IntegrityError')
                    self.assertEqual((result['applied'], result['failed']), (1, 0))
                else:
                    self.assertIn('Kaynak eşitlemesi', proc.stdout)
                self.assertEqual(path.read_bytes(), written)
                with self.sync.store._connect() as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM markdown_sources WHERE source=?',
                        (path.relative_to(self.vault).as_posix(),)).fetchone()[0], 0)
        with self.sync.store._connect() as db:
            db.execute('DROP TRIGGER synthetic_sync_failure')
        proc = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'sync', '--json'],
            cwd=self.vault, env=env, text=True, encoding='utf-8', capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)['status'], 'succeeded')
        with self.sync.store._connect() as db:
            indexed = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
        for path, written in sources.items():
            self.assertIn(path.relative_to(self.vault).as_posix(), indexed)
            self.assertEqual(path.read_bytes(), written)

    def test_note_and_task_create_replay_reconcile_crlf_files(self):
        (self.vault / 'notes').mkdir(exist_ok=True)
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/crlf-create.md',
                                  {'text': 'Line 1\nLine 2', 'metadata': {'kind': 'note'}})
        self.sync.note_create('notes/crlf-create.md', 'Line 1\nLine 2', {'kind': 'note'})
        note_path = self.vault / 'notes/crlf-create.md'
        crlf_note = note_path.read_bytes().replace(b'\n', b'\r\n')
        note_path.write_bytes(crlf_note)
        res_note = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((res_note['applied'], res_note['conflicts'], res_note['failed']), (1, 0, 0), res_note)
        self.assertTrue(res_note['mutations'][0]['idempotent'])
        self.assertEqual(note_path.read_bytes(), crlf_note)
        self.assertFalse(list((self.vault / 'notes').glob('*.sync-conflict-*.md')))

        meta = {'id': 't-crlf', 'title': 'CRLF Task', 'status': 'active', 'owner': 'dev'}
        mutation.enqueue_mutation(self.state, 'task_create', 'tasks/t-crlf.md',
                                  {'text': 'Task line 1\nTask line 2', 'metadata': meta})
        self.sync.task_create('tasks/t-crlf.md', 'Task line 1\nTask line 2', dict(meta))
        task_path = self.vault / 'tasks/t-crlf.md'
        crlf_task = task_path.read_bytes().replace(b'\n', b'\r\n')
        task_path.write_bytes(crlf_task)
        res_task = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((res_task['applied'], res_task['conflicts'], res_task['failed']), (1, 0, 0), res_task)
        self.assertTrue(res_task['mutations'][0]['idempotent'])
        self.assertEqual(task_path.read_bytes(), crlf_task)
        self.assertFalse(list((self.vault / 'tasks').glob('*.sync-conflict-*.md')))

        conflict_note = self.vault / 'notes/crlf-conflict.md'
        conflict_note.write_bytes(b'Different note\r\n')
        mutation.enqueue_mutation(self.state, 'note_create', 'notes/crlf-conflict.md',
                                  {'text': 'Line 1\nLine 2', 'metadata': {'kind': 'note'}})
        conflict_source = 'tasks/t-conflict.md'
        conflict_meta = dict(meta, id='t-conflict')
        self.sync.task_create(conflict_source, 'Different body\nLine 2', conflict_meta)
        conflict_task = self.vault / conflict_source
        conflict_task_bytes = conflict_task.read_bytes().replace(b'\n', b'\r\n')
        conflict_task.write_bytes(conflict_task_bytes)
        mutation.enqueue_mutation(self.state, 'task_create', conflict_source,
                                  {'text': 'Expected body\nLine 2', 'metadata': conflict_meta})
        res_conflict = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((res_conflict['applied'], res_conflict['conflicts'], res_conflict['failed']), (0, 2, 0),
                         res_conflict)
        self.assertEqual(len(list((self.vault / 'notes').glob('crlf-conflict.sync-conflict-*.md'))), 1)
        self.assertEqual(len(list((self.vault / 'tasks').glob('t-conflict.sync-conflict-*.md'))), 1)
        self.assertEqual(conflict_note.read_bytes(), b'Different note\r\n')
        self.assertEqual(conflict_task.read_bytes(), conflict_task_bytes)

    def test_note_create_replay_reports_source_disappearing_before_read(self):
        from unittest.mock import patch

        source = 'notes/disappearing.md'
        path = (self.vault / source).resolve()
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'Existing note\n')
        mutation.enqueue_mutation(self.state, 'note_create', source,
                                  {'text': 'Queued note', 'metadata': {'evidence_refs': 'invalid'}})
        is_file = Path.is_file

        def remove_after_check(candidate):
            exists = is_file(candidate)
            if exists and candidate.resolve() == path:
                candidate.unlink()
            return exists

        with patch.object(Path, 'is_file', remove_after_check):
            result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (0, 0, 1), result)
        self.assertTrue(result['mutations'][0]['error'].startswith('FileNotFoundError:'))
        self.assertFalse(list(path.parent.glob('disappearing.sync-conflict-*.md')))

    def test_note_create_replay_checks_source_after_rendering_expected_bytes(self):
        from unittest.mock import patch

        source = 'notes/intervening-edit.md'
        text = 'First line\nSecond line'
        self.sync.note_create(source, text)
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        mutation.enqueue_mutation(self.state, 'note_create', source, {'text': text})
        created_note = mutation._created_note

        def render_during_external_edit(*args):
            expected = created_note(*args)
            path.write_bytes(b'Edited externally\r\n')
            return expected

        with patch.object(mutation, '_created_note', render_during_external_edit):
            result = mutation.replay_mutations(self.vault, self.state, self.sync)
        self.assertEqual((result['applied'], result['conflicts'], result['failed']), (0, 1, 0), result)
        self.assertEqual(path.read_bytes(), b'Edited externally\r\n')

    def test_installed_replay_reconciles_task_create_ending_with_cr(self):
        from v3_package_helpers import install, isolated_env

        env = isolated_env(self.tmp / 'home')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        meta = {'id': 't-trailing-cr', 'title': 'Trailing CR Task', 'status': 'active', 'owner': 'dev'}
        text = 'Task line 1\nTask line 2\r'
        mutation.enqueue_mutation(self.state, 'task_create', 'tasks/t-trailing-cr.md',
                                  {'text': text, 'metadata': meta})
        self.sync.task_create('tasks/t-trailing-cr.md', text, dict(meta))
        task_path = self.vault / 'tasks/t-trailing-cr.md'
        before_bytes = task_path.read_bytes()
        self.assertTrue(before_bytes.endswith(b'\r\n'))

        proc = subprocess.run(
            [sys.executable, str(self.vault / 'beyin.py'), 'mutation-queue', '--replay', '--json'],
            cwd=self.vault, env=env, text=True, encoding='utf-8', capture_output=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual((res['applied'], res['conflicts'], res['failed']), (1, 0, 0), res)
        self.assertTrue(res['mutations'][0]['idempotent'])
        self.assertEqual(task_path.read_bytes(), before_bytes)
        self.assertEqual(list((self.vault / 'tasks').glob('t-trailing-cr.sync-conflict-*.md')), [])


if __name__ == "__main__":
    unittest.main()
