import ctypes
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from v3_yakala_helpers import YakalaCase, yakala

class StorageFiles(YakalaCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='yakala-storage-review-'))).resolve()
        self.vault = self.base / 'Ornek Beyin'
        self.vault.mkdir()
        self.state, self.local_state = self.base / 'selected-state', self.base / 'default-state'
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.local_state))

    def note(self, relative, body='Ordinary text'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8', newline='')
        return path

    def saved_job(self, job):
        folder = yakala._agent_job_dir(self.vault, self.state, job['id'])
        return json.loads((folder / 'job.json').read_text(encoding='utf-8'))

    def job(self, url='https://example.com/source'):
        result = yakala.capture(self.vault, url=url, state=self.state)
        return {'id': str(uuid.uuid4()), 'card_id': result['id'], 'card_path': result['path'],
                'state': 'running', 'client': 'claude', 'url': url,
                'config': dict(yakala._agent_defaults(self.vault), client='claude',
                               downloads_dir=str(self.base / 'Downloads'))}

class PublicationFallbackTest(StorageFiles):
    def no_links(self):
        return patch.object(yakala.os, 'link', side_effect=OSError(errno.ENOTSUP, 'No hard links'))

    def test_destination_created_during_fallback_is_not_replaced(self):
        target = self.vault / 'racing.md'
        rename = yakala._agent_rename_noreplace
        def competing_writer(source, destination):
            with destination.open('xb') as output:
                output.write(b'OTHER WRITER')
            return rename(source, destination)
        with self.no_links(), patch.object(yakala, '_agent_rename_noreplace', side_effect=competing_writer):
            self.assertRaises(FileExistsError, yakala._agent_create_bytes, target, b'agent result')
        with self.no_links(), self.assertRaises(FileExistsError):
            yakala._agent_create_bytes(target, b'retry')
        self.assertEqual((target.read_bytes(), list(self.vault.glob('.ajan-new-*'))), (b'OTHER WRITER', []))

    def test_existing_directory_is_not_replaced(self):
        target = self.vault / 'existing'
        target.mkdir()
        (target / 'keep.txt').write_bytes(b'KEEP')
        with self.no_links(), self.assertRaises(OSError):
            yakala._agent_create_bytes(target, b'agent result')
        self.assertEqual((target / 'keep.txt').read_bytes(), b'KEEP')

    def test_symlink_target_and_linked_parent_are_refused(self):
        outside = self.base / 'outside'
        outside.mkdir()
        target = outside / 'keep.md'
        target.write_bytes(b'OUTSIDE')
        self.link(self.vault / 'link.md', target)
        self.link(self.vault / 'linked-dir', outside, folder=True)
        with self.no_links():
            for path in (self.vault / 'link.md', self.vault / 'linked-dir/new.md'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    yakala._agent_create_bytes(path, b'agent result')
        self.assertEqual(target.read_bytes(), b'OUTSIDE')
        self.assertFalse((outside / 'new.md').exists())

    def test_failed_publication_never_leaves_a_partial_result_or_stage(self):
        for failure in (patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'disk full')),
                        patch.object(yakala, '_agent_rename_noreplace', side_effect=OSError(errno.ENOTSUP, 'rename'))):
            with self.no_links(), failure, self.assertRaises(OSError):
                yakala._agent_create_bytes(self.vault / 'result.json', b'partial result')
            self.assertEqual(list(self.vault.iterdir()), [])

    def test_permission_failure_is_not_treated_as_filesystem_capability_failure(self):
        with patch.object(yakala.os, 'link', side_effect=PermissionError(errno.EACCES, 'Denied')), \
                patch.object(yakala, '_agent_rename_noreplace') as rename:
            self.assertRaises(PermissionError, yakala._agent_create_bytes, self.vault / 'result.json', b'data')
        rename.assert_not_called()
        self.assertEqual(list(self.vault.iterdir()), [])  # neither a partial result nor its stage

    def test_changed_stage_is_not_published_or_removed_as_our_private_file(self):
        target = self.vault / 'result.json'
        replaced = []
        def swap(source, destination, **options):
            source.rename(source.with_suffix('.owned'))  # Retain the inode to preclude reuse.
            source.write_bytes(b'REPLACEMENT OWNED BY ANOTHER WRITER')
            replaced.append(source)
            raise OSError(errno.ENOTSUP, 'No links')
        with patch.object(yakala.os, 'link', side_effect=swap):
            with self.assertRaisesRegex(ValueError, 'Gecici yayin dosyasi degisti'):
                yakala._agent_create_bytes(target, b'original result')
        self.assertFalse(target.exists())
        self.assertEqual(replaced[0].read_bytes(), b'REPLACEMENT OWNED BY ANOTHER WRITER')

    def test_windows_publication_never_replaces(self):
        source, target = self.vault / 'stage', self.vault / 'user'
        with patch.object(sys, 'platform', 'win32'), patch.object(yakala, 'os') as win:
            win.name = 'nt'
            yakala._agent_rename_noreplace(source, target)
            win.rename.assert_called_once_with(source, target)

    def test_mac_publication_requires_exclusive_rename(self):
        source, target = self.vault / 'stage', self.vault / 'user'
        with patch.object(sys, 'platform', 'darwin'), patch.object(ctypes, 'CDLL') as lib:
            rename = lib.return_value.renamex_np
            rename.return_value = 0
            yakala._agent_rename_noreplace(source, target)
            rename.assert_called_once_with(os.fsencode(source), os.fsencode(target), 4)

    def test_missing_native_symbol_does_not_fall_back_to_overwriting_rename(self):
        with patch.object(sys, 'platform', 'linux'), patch.object(ctypes, 'CDLL', return_value=object()), \
                patch.object(yakala.os, 'replace') as replace, patch.object(yakala.os, 'rename') as rename:
            self.assertRaises(OSError, yakala._agent_rename_noreplace, self.vault / 'source', self.vault / 'target')
        replace.assert_not_called()
        rename.assert_not_called()

    def test_only_one_concurrent_publication_wins_without_hard_links(self):
        gate = Barrier(2, timeout=15)
        target = self.vault / 'winner.md'
        def publish(value):
            gate.wait()
            try:
                yakala._agent_create_bytes(target, value)
            except FileExistsError:
                return False
            return True

        values = [b'A' * 200000, b'B' * 200000]
        with self.no_links(), ThreadPoolExecutor(2) as pool:
            result = list(pool.map(publish, values))
        self.assertCountEqual(result, [False, True])
        self.assertEqual(target.read_bytes(), values[result.index(True)])
        self.assertEqual(list(self.vault.glob('.ajan-new-*')), [])

class CaptureStoreScopeTest(StorageFiles):
    def assert_private(self, relative, canary):
        self.assertRaises(ValueError, yakala._agent_safe_note, self.vault, relative, state=self.state)
        self.assertEqual(yakala._agent_note_search(self.vault, canary, self.state)['matches'], [])

    def test_unrelated_case_variants_of_dosyalar_are_readable_and_searchable(self):
        job = self.job()
        self.note('knowledge/example.md', '---\ntitle: example\n---\nExample:\ntur: yakala\n')
        self.note('knowledge/DOSYALAR/.gitignore', '*.tmp\n')
        for relative in ('Dosyalar/ordinary.md', 'knowledge/DOSYALAR/plan.md', 'projects/Dosyalar/notes/idea.md'):
            self.note(relative, 'NORMAL_FOLDER_CANARY')
            safe = yakala._agent_safe_note(self.vault, relative, job, state=self.state)
            self.assertEqual(yakala._agent_read_note(safe), 'NORMAL_FOLDER_CANARY')
        matches = yakala._agent_note_search(self.vault, 'NORMAL_FOLDER_CANARY', self.state)['matches']
        self.assertEqual(len(matches), 3)

    def test_custom_configured_store_is_protected_before_first_card_commit(self):
        self.state.mkdir()
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': 'work/collect'}))
        path = 'work/collect/DOSYALAR/copied.md'
        self.note(path, 'COPY_IN_PROGRESS_CANARY')
        self.assert_private(path, 'COPY_IN_PROGRESS_CANARY')

    def test_historical_moved_store_stays_private_after_inbox_change(self):
        job = self.job()
        parent = (self.vault / job['card_path']).parent
        self.note((parent.relative_to(self.vault) / 'dosyalar/nested/private.md').as_posix(), 'OLD_STORE_CANARY')
        moved = self.vault / 'old-collection'
        parent.rename(moved)
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': 'current-collection'}))
        (self.vault / 'current-collection').mkdir()
        self.assertFalse((moved / 'dosyalar/.gitignore').exists())
        self.assert_private('old-collection/dosyalar/nested/private.md', 'OLD_STORE_CANARY')

    def test_orphaned_captured_files_remain_private_after_their_cards_move_away(self):
        incoming = self.base / 'incoming.md'
        incoming.write_text('ORPHAN_CAPTURE_CANARY', encoding='utf-8')
        self.state.mkdir()
        setting = self.state / 'yakala.json'
        setting.write_text(json.dumps({'klasor': 'original-capture'}))
        (self.vault / 'original-capture').mkdir()
        captured = yakala.capture(self.vault, files=[incoming], state=self.state)
        card = self.vault / captured['path']
        original = card.parent
        card.rename(self.vault / 'moved-card.md')
        (self.vault / 'new-capture').mkdir()
        setting.write_text(json.dumps({'klasor': 'new-capture'}))
        self.assertEqual((original / 'dosyalar/.gitignore').read_text(), '*\n')
        self.assert_private('original-capture/dosyalar/incoming.md', 'ORPHAN_CAPTURE_CANARY')

    def test_private_metadata_inside_ordinary_dosyalar_is_still_respected(self):
        path = self.note('knowledge/Dosyalar/personal.md', '---\nvisibility: private\n---\nPRIVATE_CANARY')
        safe = yakala._agent_safe_note(self.vault, path.relative_to(self.vault).as_posix())
        self.assertRaises(ValueError, yakala._agent_read_note, safe)
        self.assertEqual(yakala._agent_note_search(self.vault, 'PRIVATE_CANARY', self.state)['matches'], [])

class AgentJournalTest(StorageFiles):
    def journal_job(self):
        # A fresh source per job: capturing the same URL again returns the existing card instead.
        job = self.job('https://example.com/j/' + uuid.uuid4().hex[:6])
        job.update(session_id=str(uuid.uuid4()), journal_time='2026-10-20T12:34:56+03:00',
                   outcome=(Path(job['card_path']).parent / 'Ajan' / job['id'] / '__host-result.md').as_posix(),
                   receipt='memory/receipt-' + job['id'] + '.md')
        self.note(job['outcome'], '---\nvisibility: private\n---\nPRIVATE_RESULT_CANARY')
        self.note(job['receipt'], '# Receipt\n')
        return job

    def write(self, job, terminal='completed'):
        return yakala._agent_write_journal(self.vault, self.state, job, terminal)

    def test_configured_capture_folder_is_used_without_companion_scan(self):
        self.state.mkdir(parents=True)
        (self.state / yakala.STATE_FILE).write_text(json.dumps({'klasor': 'Custom/Captures'}), encoding='utf-8')
        (self.vault / 'Custom/Captures').mkdir(parents=True)
        job = self.journal_job()
        unrelated = [self.note(path, '# User session\n') for path in (
            '850-Companion/Last-Session.md', '850-Echo/Last-Session.md',
            'archive/850-Companion/Last-Session.md', 'projects/docs/Last-Session.md')]
        before = [path.read_bytes() for path in unrelated]
        with patch.object(yakala.os, 'scandir', side_effect=AssertionError('No companion discovery')):
            journal = self.write(job)
        self.assertEqual(journal, self.vault / 'Custom/Captures/Ajan/Gunluk-2026-10.md')
        self.assertEqual([path.read_bytes() for path in unrelated], before)
        self.assertEqual(job['journal'], 'Custom/Captures/Ajan/Gunluk-2026-10.md')

    def test_new_journal_is_searchable_and_retry_after_rollover_is_idempotent(self):
        job = self.journal_job()
        journal = self.write(job)
        before = journal.read_bytes()
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))
        matches = yakala._agent_note_search(self.vault, 'Gunluk-2026-10', self.state)['matches']
        self.assertEqual([item['path'] for item in matches], [job['journal']])
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 11, 1)):
            self.assertEqual(self.write(self.saved_job(job)), journal)
        self.assertEqual(journal.read_bytes(), before)
        self.assertFalse(journal.with_name('Gunluk-2026-11.md').exists())

    def test_first_attempt_pins_month_before_publication_even_when_write_fails(self):
        job = self.journal_job()
        job.pop('journal_time')
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 10, 31, 23, 59)), \
                patch.object(yakala, '_agent_create_bytes', side_effect=OSError('Disk full')), \
                self.assertRaises(OSError):
            self.write(job)
        saved = self.saved_job(job)
        self.assertEqual(saved['journal_time'], '2026-10-31T23:59:00')
        self.assertNotIn('journal', saved)
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 11, 1)):
            journal = self.write(saved)
        self.assertEqual(journal.name, 'Gunluk-2026-10.md')
        self.assertEqual(journal.read_text(encoding='utf-8').count('<!-- yakala-ajan:'), 1)

    def test_newest_first_preserves_frontmatter_earlier_bytes_and_crlf(self):
        first = self.journal_job()
        journal = self.write(first)
        before = journal.read_bytes().replace(b'\n', b'\r\n')
        journal.write_bytes(before)
        second = self.journal_job()
        second['journal_time'] = '2026-10-20T12:35:00+03:00'
        self.write(second, 'approval_required')
        text = journal.read_bytes()
        split = before.index(b'- 2026-10-20')
        self.assertTrue(text.startswith(before[:split]))
        self.assertTrue(text.endswith(before[split:]))
        self.assertLess(text.index(second['id'].encode()), text.index(first['id'].encode()))
        self.assertEqual(text.count(b'\n'), text.count(b'\r\n'))
        self.assertEqual(text.count(b'# Yakala ajan gunlugu'), 1)
        self.assertEqual(text.count(b'<!-- yakala-ajan:'), 2)
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))

    def test_bom_stays_above_the_frontmatter(self):
        journal = self.write(self.journal_job())
        before = b'\xef\xbb\xbf' + journal.read_bytes()
        journal.write_bytes(before)
        self.write(self.journal_job())
        text = journal.read_bytes()
        split = before.index(b'- 2026-10-20')
        self.assertTrue(text.startswith(before[:split]), text[:200])
        self.assertTrue(text.endswith(before[split:]))
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))

    def test_journal_links_cannot_redirect_writes(self):
        job = self.journal_job()
        outside = self.note('elsewhere/user.md', 'USER BYTES')
        directory = self.vault / Path(job['outcome']).parent.parent
        self.link(directory / 'Gunluk-2026-10.md', outside)
        self.assertRaises(ValueError, self.write, job)
        self.assertEqual(outside.read_bytes(), b'USER BYTES')
        job['card_path'] = 'Other/card.md'
        self.note(job['card_path'])
        self.link(self.vault / 'Other/Ajan', outside.parent, folder=True)
        self.assertRaises(ValueError, self.write, job)
        self.assertFalse((outside.parent / 'Gunluk-2026-10.md').exists())

    def test_journal_write_rejects_name_race_and_partial_corruption(self):
        job = self.journal_job()
        journal = self.vault / Path(job['outcome']).parent.parent / 'Gunluk-2026-10.md'
        original = yakala._agent_create_bytes
        def publish(path, data):
            if race:
                path.write_bytes(b'OTHER WRITER')
            return original(path, data.replace(b'completed', b'CORRUPTED'))

        for race, error in ((True, FileExistsError), (False, ValueError)):
            with patch.object(yakala, '_agent_create_bytes', publish), self.assertRaises(error):
                self.write(job)
            self.assertNotIn('journal', job)
            if race:
                self.assertEqual(journal.read_bytes(), b'OTHER WRITER')
                journal.unlink()

    def test_oversized_journal_is_preserved(self):
        job = self.journal_job()
        journal = self.vault / Path(job['outcome']).parent.parent / 'Gunluk-2026-10.md'
        before = b'x' * (2 * 1024 * 1024 + 1)
        journal.write_bytes(before)
        self.assertRaisesRegex(ValueError, 'cok buyuk', self.write, job)
        self.assertEqual(journal.read_bytes(), before)

class LocalDiskPathTest(unittest.TestCase):
    def test_long_path_prefix_on_a_drive_is_local(self):
        for text in ('C:\\Users\\a\\state', '\\\\?\\C:\\Users\\a\\state', '\\\\?\\d:\\x', '//?/C:/Users/a'):
            self.assertTrue(yakala._agent_local_path(text), text)

    def test_shares_devices_and_bare_prefixes_stay_refused(self):
        for text in ('\\\\server\\share\\x', '//server/share/x', '\\\\?\\UNC\\server\\share\\x',
                     '\\\\.\\C:\\x', '\\\\.\\pipe\\x', '\\\\?\\Volume{0}\\x', '\\\\?\\C:', '\\\\?\\', '\\\\?\\1:\\x'):
            self.assertFalse(yakala._agent_local_path(text), text)

    @unittest.skipUnless(os.name == 'nt', 'Windows long-path prefix')
    def test_agent_paths_under_a_long_path_state_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            long = Path('\\\\?\\' + str(Path(folder).resolve()))
            self.assertEqual(yakala._agent_no_links(long / 'yakala' / 'ajan'), long / 'yakala' / 'ajan')
            created = yakala._agent_private_dir(long / 'yakala' / 'ajan' / 'jobs')
            self.assertTrue(Path(folder, 'yakala', 'ajan', 'jobs').is_dir())
            self.assertEqual(created, long / 'yakala' / 'ajan' / 'jobs')
        with self.assertRaisesRegex(ValueError, 'yerel diskte'):
            yakala._agent_no_links(Path('\\\\?\\UNC\\server\\share\\state'))
