"""`beyin.py doctor` on a vault: what it finds, whom it names and which names it keeps to itself. It changes nothing."""
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

from v3_in_process import run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, inherited_env, install, isolated_env, patient_hook,
                                run_python, snapshot)

CLI = ROOT / 'scripts/beyin_v3.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.append(str(ROOT / 'scripts'))  # after the runtime: both folders have a beyin_v3
import beyin_entry as entry
import beyin_v3_companion as companion
import beyin_v3_managed as managed
import beyin_v3_skills as skills
import beyin_v3_sync
import beyin_v3_yakala as yakala

ALL_CLIENTS = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')
CLAUDE, CODEX, AGENTS = '.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json'
COMPANION = '🔮 850-Companion'
SHORT_NOTICE = 'V3 sync needs attention; consult current sources and doctor.\n'


def attention_notice(count):
    """The opening line while the last sync has actionable warnings: a count and where the names are.

    A source the sync could not parse has unknown visibility, so its path never enters the agent
    context (beyin_v3_projections._hidden_ref_sources); doctor, a local command, names it."""
    label = 'warning' if count == 1 else 'warnings'
    return (f'V3 sync needs attention ({count} sync {label}, such as notes it could not read; '
            '`beyin.py doctor --human` names them); consult current sources and doctor.\n')


class VaultCase(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-doctor-vault-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state, self.home = self.root / 'vault', self.root / 'state', self.root / 'home'
        self.vault.mkdir()
        self.env = isolated_env(self.home)

    def install(self):
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def run_script(self, script, *args, process=False, payload=None, code=0):
        done = (run_python if process else run_here)(script, args, self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def beyin(self, *args, **options):
        return self.run_script(self.vault / 'beyin.py', *args, **options)

    def doctor(self, **options):
        return json.loads(self.beyin('doctor', '--json', **options))

    def human(self, **options):
        return self.beyin('doctor', '--human', **options)

    def sync(self, **options):
        return json.loads(self.beyin('sync', '--json', **options))

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode('utf-8'))
        return path

    def observe(self, *clients):
        """Each of these clients has had a session here."""
        folder = self.state / 'hook-done'
        folder.mkdir(parents=True, exist_ok=True)
        for client in clients:
            key = hashlib.sha256(f'{client}:SessionStart'.encode('utf-8')).hexdigest()
            (folder / f'{key}.json').write_text(json.dumps(
                {'harness': client, 'event': 'SessionStart', 'session': 'synthetic', 'at': 1}), encoding='utf-8')


class InstalledVaultTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.install()

    def test_a_new_installation_is_healthy_and_the_report_follows_what_happens(self):
        self.assertEqual(self.sync(process=True)['status'], 'succeeded')
        report = self.doctor(process=True)
        self.assertEqual(report['status'], 'never_seen')
        never = {'status': 'never_seen', 'events': []}
        self.assertEqual(list(report['lifecycle'].items()), [(name, never) for name in ALL_CLIENTS])
        self.assertEqual((report['sync_warnings']['count'], report['sync_warnings']['warnings']), (0, []))
        self.assertEqual((report['companion_sources']['status'], report['companion_sources']['missing']), ('ok', []))
        self.assertEqual(report['companion_hygiene']['over_limit'], [])
        self.assertEqual(report['katman']['diger_hooklar'], [])
        self.assertNotIn('diger_hooklar_notu', report['katman'])
        for key in ('tracked_machine_files', 'jev', 'note_usage'):
            self.assertIn(key, report)
        human = self.human(process=True)
        self.assertEqual(human.splitlines()[0], 'Her şey yolunda; sırada ilk oturumu açmak var.')
        self.assertIn('Henüz oturum gözlenmeyen istemciler: ' + ', '.join(ALL_CLIENTS) + ' (8)', human.splitlines())
        for word in ('Okunamayan', 'Eksik hafıza', 'Başka kancalar', 'makbuz', 'not_git_repository', 'skipped ('):
            self.assertNotIn(word, human)

        self.write(f'{COMPANION}/Threads.md', '# Threads\n\n' + '- Aktif konu satırı.\n' * 500)
        human = self.human()
        self.assertEqual(human.splitlines()[0], 'Bakmanız gereken 1 şey var.')
        self.assertIn('Hafıza hijyeni: Threads.md', human)
        self.assertEqual(self.doctor()['companion_hygiene']['over_limit'], ['Threads.md'])

        self.observe('claude')
        report = self.doctor()
        self.assertEqual(report['status'], 'observed_metadata')
        self.assertEqual(report['lifecycle'], {name: never for name in ALL_CLIENTS} | {
            'claude': {'status': 'observed_metadata', 'events': ['SessionStart']}})
        # A client nobody has opened keeps its line when its hook file is broken.
        self.write(CODEX, '{broken-json')
        report = self.doctor()
        self.assertEqual((report['status'], report['hook_paths']['status']), ('needs_attention', 'stale'))
        self.assertEqual(report['lifecycle']['codex']['status'], 'never_seen')
        self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', self.human().splitlines())

    def test_only_managed_root_bytecode_is_exempt_from_code_directory_warning(self):
        py_compile.compile(str(self.vault / 'beyin.py'))
        cache = self.vault / '__pycache__'
        bytecode, = cache.glob('beyin.cpython-*.pyc')
        clean = self.doctor()['boundary']
        self.assertEqual(clean['code_dirs'], [])
        self.assertFalse(any(finding.startswith('code_inside_vault:') for finding in clean['findings']))
        self.assertTrue(bytecode.is_file())

        self.write(f'notes/__pycache__/{bytecode.name}', '')
        self.assertEqual(self.doctor()['boundary']['code_dirs'], ['notes/__pycache__'])
        (cache / 'other.cpython-314.pyc').touch()
        mixed = self.doctor()['boundary']
        self.assertEqual(mixed['code_dirs'], ['__pycache__', 'notes/__pycache__'])
        self.assertTrue(any(finding.startswith('code_inside_vault:') for finding in mixed['findings']))

    def test_installed_queue_conflict_is_counted_until_dismissed(self):
        # A queued note_create on a path that already exists replays as a conflict; doctor's own
        # status stays never_seen, so only the queue report says something is waiting.
        self.write('notes/conflict.md', '# Conflict\n\nbody\n')
        mutation = self.root / 'mutation.json'
        mutation.write_text(json.dumps({'action': 'note_create', 'source': 'notes/conflict.md',
                                        'payload': {'text': '# New\n'}}), encoding='utf-8')
        self.sync()
        self.beyin('mutation-queue', '--enable')
        self.beyin('mutation-queue', '--enqueue', '--file', mutation)
        pending = self.human()
        self.assertEqual(pending.splitlines()[0], 'Bakmanız gereken 1 şey var.', pending)
        self.assertIn('(1 bekleyen, 0 çakışma, 0 başarısız); kasaya uygulamak için: ', pending)
        self.assertEqual(json.loads(self.beyin('mutation-queue', '--replay'))['conflicts'], 1)
        report = self.doctor()
        self.assertEqual((report['status'], report['mutation_queue']['status']), ('never_seen', 'needs_attention'))
        human = self.human()
        self.assertEqual(human.splitlines()[0], 'Bakmanız gereken 1 şey var.', human)
        self.assertIn('(0 bekleyen, 1 çakışma, 0 başarısız); incelemek için: ', human)
        listed = json.loads(self.beyin('mutation-queue', '--list', '--status', 'conflict'))
        record, = listed['mutations'] if isinstance(listed, dict) else listed
        self.beyin('mutation-queue', '--dismiss', record['mutation_id'])
        self.assertEqual(self.human().splitlines()[0], 'Her şey yolunda; sırada ilk oturumu açmak var.')

    def test_missing_companion_files_are_named(self):
        folder, kept = self.vault / COMPANION, self.root / 'kept'
        shutil.copytree(folder, kept)
        everything = ['Core.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md']
        for missing, identity in ((['Kurallar.md', 'Threads.md'], False), (['Core.md'], True), (everything, True)):
            with self.subTest(missing=missing):
                shutil.rmtree(folder)
                if missing != everything:
                    shutil.copytree(kept, folder, ignore=shutil.ignore_patterns(*missing))
                found = self.doctor()['companion_sources']
                self.assertEqual((found['status'], found['missing'], found['identity_missing']),
                                 ('missing', missing, identity))
                self.assertEqual(bool(found.get('directory_missing')), missing == everything)
                human = self.human()
                line = next(line for line in human.splitlines() if 'Eksik hafıza (companion) dosyaları' in line)
                self.assertEqual('Core.md (veya Soul.md)' in line, identity)
                self.assertEqual('Core.md' in human, identity)
                for name in missing:
                    self.assertIn(name, line)
                self.assertLess(human.index(line), human.index('Akıllı bağlam desteği (Jev): '))

    def test_deleted_hook_file_is_reported_and_reinstall_clears_it(self):
        hooks = self.vault / CLAUDE
        # The user's own lines live in this file, so an edit stays unreported.
        hooks.write_text(json.dumps(dict(json.loads(hooks.read_bytes()), permissions={'allow': ['Read']})),
                         encoding='utf-8')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
        hooks.unlink()
        report = self.doctor()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual([(row['path'], row['reason']) for row in report['katman']['degisen_yonetilen']],
                         [(CLAUDE, 'deleted')])
        self.assertIn(f'Yönetilen dosya silinmiş: {CLAUDE}. Bu istemcide Beyin kancası çalışmaz.', self.human())
        self.install()
        self.assertTrue(hooks.is_file())
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

    def test_the_switch_named_for_a_deleted_hook_file_ends_the_report(self):
        for name in (CLAUDE, CODEX, AGENTS):
            (self.vault / name).unlink()
        rows = {row['path']: row['hint'] for row in self.doctor()['katman']['degisen_yonetilen']}
        self.assertEqual(sorted(rows), sorted((CLAUDE, CODEX, AGENTS)))
        # Two of them share one file: the first is written as shown, the second added to its "parts".
        parts = json.loads(re.search(r'şunu yazın: (\{.*\})$', rows[CLAUDE])[1])
        part, value = re.search(r'bölümünde "(\S+)": "(\w+)" yazsın', rows[CODEX]).groups()
        command = re.search(r'beyin\.py (preferences \S+ \S+) komutunu', rows[AGENTS])[1]
        self.write('.beyin-parts.json', json.dumps({'parts': {part: 'replaced'}}))
        self.assertEqual(sorted(row['path'] for row in self.doctor()['katman']['degisen_yonetilen']),
                         sorted((CLAUDE, AGENTS)))
        parts['parts'][part] = value
        self.write('.beyin-parts.json', json.dumps(parts))
        self.beyin(*command.split())
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])


class UnreadableNotesTest(VaultCase):
    """Notes the sync could not read: doctor names them, the opening of a session only counts them.

    Such a note has unknown visibility and its path may say what it is about, so no path reaches the model."""

    def setUp(self):
        super().setUp()
        self.install()
        self.hook_script = self.vault / '.claude/scripts/beyin_v3_hook.py'

    def drain_hook(self, process=False):
        """The hook's own sync; the result is its health record."""
        self.run_script(self.hook_script, '--vault', self.vault, '--state', self.state, '--harness', 'claude',
                        '--drain-queue', process=process)
        return json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']

    def opening(self, harness='claude', event='SessionStart', prompt='Zirkon kayitlari', process=False):
        """Everything a client gets at this event, with the context decoded: a name escaped inside JSON is found too."""
        text = self.run_script(patient_hook(self.root, self.hook_script), '--vault', self.vault, '--state', self.state,
                               '--harness', harness, process=process, payload={
                                   'hook_event_name': event, 'session_id': f'synthetic-{event}-{harness}',
                                   'event_id': f'evt-964-{event}-{harness}', 'prompt': prompt})
        try:
            return json.loads(text)['hookSpecificOutput']['additionalContext'] + text
        except (ValueError, KeyError, TypeError):
            return text

    def assert_no_names(self, opening, sources):
        for source in sources:
            for form in ('NFC', 'NFD'):
                for name in (source, source.rsplit('/', 1)[-1]):
                    self.assertNotIn(unicodedata.normalize(form, name), opening)

    def test_unreadable_notes_are_named_after_a_cli_sync_until_they_are_fixed(self):
        self.assertEqual(self.drain_hook()['status'], 'succeeded')
        notes = {'notes/broken.md': '---\ntitle: Acik kalmis\n\nUNREADABLE_SECRET_BODY_CANARY_1\n',
                 'notes/other-editor-utf16.md': '# Başlık\nUTF-16 içerik\n'.encode('utf-16'),
                 'notes/other-editor-win1254.md': '# Türkçe not: ğüşiöç\n'.encode('cp1254'),
                 'notes/bad-field.md': '---\nvisibility: invalid_scope\n---\nBody.\n'}
        for name, data in notes.items():
            self.write(name, data)
        # The CLI sync is newer than the clean one of the hook.
        sync = self.sync()
        self.assertEqual((sync['status'], len(sync['warnings'])), ('degraded', 4))
        before = snapshot(self.state)
        report = self.doctor()
        self.assertEqual((report['status'], report['sync_warnings']['count']), ('needs_attention', 4))
        self.assertEqual({row['source'] for row in report['sync_warnings']['warnings']}, set(notes))
        human = self.human()
        self.assertEqual(snapshot(self.state), before, 'doctor must remain read-only')
        for part in ('Okunamayan veya indekslenmeyen notlar (4):', *notes, "'---'", 'UTF-8', 'visibility'):
            self.assertIn(part, human)
        self.assertNotIn('UNREADABLE_SECRET_BODY_CANARY_1', human)
        self.assertLess(human.index('Okunamayan veya indekslenmeyen notlar'), human.index('Akıllı bağlam desteği (Jev): '))

        # Fixed after the hook saw them too: the newer clean CLI sync clears both reports.
        self.assertEqual(self.drain_hook()['status'], 'degraded')
        for name in notes:
            self.write(name, '# Temiz\nDuzeltildi.\n')
        self.assertEqual(self.sync()['status'], 'succeeded')
        report = self.doctor()
        self.assertEqual(report['sync_warnings']['count'], 0)
        self.assertNotEqual(report['status'], 'needs_attention')
        human = self.human()
        self.assertNotIn('Okunamayan', human)
        self.assertNotIn('Kaynak eşitlemesinde sorun var', human)

    def test_doctor_names_five_notes_and_a_session_only_their_count(self):
        self.assertEqual(self.drain_hook(process=True)['status'], 'succeeded')
        self.assertNotIn('V3 sync needs attention', self.opening(process=True))
        broken = [f'notes/broken-{number}.md' for number in range(1, 8)]
        for name in broken:
            self.write(name, '---\ntitle: Kapanmadi\nBODY_CANARY\n')
        self.write('notes/devekusu.md', '# Devekusu besleme plani\n\nDevekusu geceleri dari tohumu yer.\n')
        health = self.drain_hook()
        self.assertEqual((health['status'], len(health['warnings'])), ('degraded', 7))
        human = self.human()
        for part in ('Okunamayan veya indekslenmeyen notlar (7):', *broken[:5], '+2 not daha'):
            self.assertIn(part, human)
        self.assert_no_names(human, broken[5:])
        # A turn keeps the short line; the opening gives the count.
        turn = self.opening(event='UserPromptSubmit', prompt='devekusu besleme plani nedir?', process=True)
        self.assertIn('notes/devekusu.md', turn)
        self.assertTrue(turn.startswith(SHORT_NOTICE), turn[:300])
        opening = self.opening()
        self.assertIn(attention_notice(7), opening)
        for text in (turn, opening):
            self.assert_no_names(text, broken)
            self.assertNotIn('BODY_CANARY', text)

    def test_alias_private_note_is_neither_counted_nor_named_beside_a_broken_note(self):
        # A note only a non-standard spelling keeps private is indexed as private, so it is no actionable
        # warning. doctor --human counts it on a line of its own, by number only.
        self.write('notes/Saglik Raporu.md', '---\nprivate: true\n---\nZirkon ALIAS_964_CANARY.\n')
        self.write('notes/broken.md', '---\ntitle: Unclosed\nBROKEN_964_CANARY\n')
        health = self.drain_hook()
        self.assertEqual(health['status'], 'degraded')
        self.assertEqual(sorted(row.get('kind', '') for row in health['warnings']), ['', 'privacy_frontmatter'])
        opening = self.opening()
        self.assertIn(attention_notice(1), opening)
        self.assertNotIn('Saglik Raporu', opening)
        self.drain_hook()  # the SessionStart event itself; no worker runs here (NO_SPAWN)
        report = self.doctor()
        self.assertEqual(report['sync_warnings']['count'], 1)
        self.assertEqual([row['source'] for row in report['sync_warnings']['warnings']], ['notes/broken.md'])
        self.assertEqual(report['hook-health.json']['sync']['privacy_frontmatter_count'], 1)
        human = self.human()
        self.assertEqual(human.splitlines()[0], 'Bakmanız gereken 2 şey var.')  # the sync fault, the spelling
        self.assertIn('Okunamayan veya indekslenmeyen notlar (1):', human)
        self.assertIn('Gizlilik yazımı uyarısı: 1 notun', human)
        for text in (json.dumps(report), human):
            self.assertNotIn('Saglik Raporu', text)
            self.assertNotIn('CANARY', text)
        # The CLI sync row (newer than hook-health) gives the same count.
        self.sync()
        self.assertEqual(self.doctor()['sync_warnings']['count'], 1)

    def test_no_source_of_a_real_sync_is_named_to_a_session(self):
        # The class, not one case: whatever made a source unreadable or invalid (private or
        # workspace-scoped metadata, a validation error on a note that parses, another encoding,
        # a Turkish name, a file-sync clash copy), its path stays out of the opening.
        self.write('notlar/gizli.md', '---\nvisibility: private\n---\nGizli not.\n')
        self.drain_hook()
        self.beyin('receipt', '--event-id', 'synthetic-private-964', '--summary', 'Zirkongizli ayrinti kaydi.',
                   '--ref', 'notlar/gizli.md', '--json')
        cases = {
            'notlar/gizli.md': '---\nvisibility: private\ninvalid: [\n---\nGizli not.\n',
            'notlar/okurlar.md': '---\nworkspace_readers: [ekip-a]\ninvalid: [\n---\nKisitli not.\n',
            'notlar/gecersiz-revizyon.md': '---\nvisibility: private\nrevision: 0\n---\nGizli not.\n',
            'notlar/kapanmamis.md': '---\ntitle: Acik kalmis\n\nGovde.\n',
            'notlar/baska-duzenleyici.md': '# Başlık\nUTF-16 içerik\n'.encode('utf-16'),
            'notlar/Çığ kırık.md': '---\ntitle: Kapanmadı\n',
            'notlar/gizli.sync-conflict-20261128-101010-ABCDEF1.md': '---\nvisibility: private\n---\nGizli kopya.\n',
        }
        for name, data in cases.items():
            self.write(name, data)
        warned = {unicodedata.normalize('NFC', row.get('source', '')) for row in self.drain_hook()['warnings']}
        self.assertLessEqual({unicodedata.normalize('NFC', name) for name in cases}, warned)
        count = self.doctor()['sync_warnings']['count']
        self.assertGreaterEqual(count, len(cases))
        for harness in ('claude', 'codex'):
            with self.subTest(harness):
                opening = self.opening(harness)
                self.assert_no_names(opening, cases)
                self.assertNotIn('Zirkongizli', opening)
                self.assertIn(attention_notice(count), opening)
        self.assertIn('notlar/gizli.md', self.human())

    def test_a_session_names_no_source_of_a_stored_sync_result(self):
        self.drain_hook()  # a valid index, so that a session gets context
        path = self.state / 'hook-health.json'
        health = json.loads(path.read_text(encoding='utf-8'))
        broken = 'unterminated frontmatter'
        # (what the hook's last sync stored, the line a session starts with)
        for sync, notice in (
                ({'status': 'degraded', 'conflicts': [], 'warnings': [
                    {'source': 'notes/bad\nINJECTED: line\u202ename.md', 'reason': broken},
                    {'source': 'Kasa/secret-note.md', 'reason': broken},
                    {'source': 'notes/ok-name.md', 'reason': broken}]}, attention_notice(3)),
                # No warning the user can act on, and a conflict: the short line.
                ({'status': 'degraded', 'conflicts': [], 'warnings': [
                    {'source': 'notlar/kopya 2.md', 'reason': 'possible file sync copy; compare it with the original'},
                    {'source': 'receipts/abc.md', 'reason': 'missing source', 'kind': 'missing_receipt_source'}],
                  'workspace_homepages': {'warnings': [{'reason': 'homepage refresh failed'}]}}, SHORT_NOTICE),
                ({'status': 'conflict', 'warnings': [], 'conflicts': [
                    {'id': 'md-1', 'source': 'notlar/gizli-cakisma.md', 'reason': 'revision conflict'}]}, SHORT_NOTICE),
                (None, SHORT_NOTICE)):  # a damaged record
            with self.subTest(sync=sync):
                path.write_text(json.dumps(dict(health, sync=sync)) if sync else '{not valid json', encoding='utf-8')
                opening = self.opening()
                self.assertEqual([line for line in opening.splitlines() if line.startswith('V3 sync needs attention')],
                                 [notice.rstrip('\n')], opening)
                for name in ('ok-name.md', 'secret-note.md', 'INJECTED', '\u202e', 'name.md', 'kopya 2.md',
                             'gizli-cakisma.md'):
                    self.assertNotIn(name, opening)

    def test_duplicate_note_ids_are_named_so_they_can_be_fixed(self):
        for name, extra in (('asil.md', ''), ('kopya.md', ''), ('gizli-kopya.md', 'visibility: private\n')):
            self.write(name, f'---\nid: ayni\n{extra}---\nMetin.\n')
        shown = run_here(self.vault / 'beyin.py', ['sync', '--json'], self.vault, self.env)
        self.assertEqual(json.loads(shown.stdout)['conflicts'], [])  # the copies wait, the rest stays usable
        report = self.doctor()
        self.assertEqual(report['sync_status'], 'degraded')
        self.assertNotIn('gizli-kopya.md', json.dumps(report))
        human = self.human()
        self.assertIn('  - asil.md: başka bir notla aynı kimliği', human)
        self.assertIn('  - kopya.md: başka bir notla aynı kimliği', human)
        self.assertNotIn('gizli-kopya.md', human)
        for name in ('kopya.md', 'gizli-kopya.md'):
            self.write(name, 'Metin.\n')
        self.sync()
        self.assertNotIn('aynı kimliği', self.human())

    def test_an_id_that_only_private_notes_share_stays_out_of_doctor(self):
        # An id is often the title as a slug, and doctor output reaches agents. The user's own sync still says it.
        for name in ('tasks/bir.md', 'tasks/iki.md'):
            self.write(name, '---\nid: gizli-dava\nkind: note\nvisibility: private\n---\nDava.\n')
        self.assertEqual([row['id'] for row in self.sync()['warnings'] if row.get('kind') == 'duplicate_id'],
                         ['gizli-dava'] * 2)
        self.assertNotIn('gizli-dava', json.dumps(self.doctor(), ensure_ascii=False))
        human = self.human()
        self.assertNotIn('gizli-dava', human)
        self.assertIn('Adı ? görünen notun adını sync yazar', human)

    def test_doctor_human_survives_cp1252_console_with_unicode_paths(self):
        self.write('notes/Çığ-bozuk.md', '---\ntitle: Unclosed\n')
        self.sync()
        self.env['PYTHONIOENCODING'] = 'cp1252:replace'
        self.assertIn('notes/Çığ-bozuk.md', self.human(process=True))

    def test_newer_cli_sync_keeps_homepage_degradation_reported_by_the_hook(self):
        # sync() refreshes homepages after its row is committed: a newer CLI row of a release that did not
        # store what the refresh left open must not hide the degraded status the hook recorded for them.
        self.sync()
        health_path = self.state / 'hook-health.json'
        health_path.write_text(json.dumps({'at': 1.0, 'sync': {
            'status': 'degraded', 'indexed': 1, 'deleted': 0, 'warnings': [], 'conflicts': [],
            'workspace_homepages': {'updated': 0, 'conflicts': [], 'warnings': [{'reason': 'homepage refresh failed'}]},
        }}), encoding='utf-8')
        os.utime(health_path, (1.0, 1.0))
        self.assertEqual(self.sync()['status'], 'succeeded')
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute("DELETE FROM metadata WHERE key='homepage_open_rows'")
        report = self.doctor()
        self.assertEqual((report['sync_warnings']['count'], report['status'], report['sync_status']),
                         (0, 'needs_attention', 'degraded'))
        self.assertIn('Kaynak eşitlemesinde sorun var', self.human())
        # This release stores it, so a refresh that found nothing open ends the report.
        self.sync()
        self.assertEqual(self.doctor()['sync_status'], 'succeeded')


class BareVaultTest(VaultCase):
    """Folders no installer has touched."""

    def test_companion_folders_of_every_kind(self):
        rest = ('Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
        is_symlink = Path.is_symlink
        # (label, folder, files in it, what Core.md is, status, missing)
        for label, folder, names, core, status, missing in (
                ('no companion folder', None, (), None, 'absent', []),
                ('Soul.md of V2', 'Echo', ('Soul.md', *rest), None, 'ok', []),
                ('own folder without Core.md', 'MyBuddy', rest, None, 'missing', ['Core.md']),
                ('Core.md is a folder', COMPANION, rest, 'folder', 'missing', ['Core.md']),
                ('Core.md is a link', COMPANION, rest, 'link', 'missing', ['Core.md']),
                ('Core.md reads as a link anywhere', COMPANION, ('Core.md', *rest), 'mocked', 'missing', ['Core.md'])):
            with self.subTest(label):
                self.vault, self.state = self.root / label / 'vault', self.root / label / 'state'
                self.state.mkdir(parents=True)
                self.write('notes/plain.md', '# Plain\nHello.\n')
                for name in names:
                    self.write(f'{folder}/{name}', f'# {name}\nBody.\n')
                if folder == 'MyBuddy':
                    (self.state / 'companion-bootstrap.json').write_text(
                        json.dumps({'schema': 1, 'directory': folder}), encoding='utf-8')
                if core == 'folder':
                    (self.vault / folder / 'Core.md').mkdir()
                elif core == 'link':
                    outside = self.root / 'outside.md'
                    outside.write_text('# Outside\n', encoding='utf-8')
                    try:
                        (self.vault / folder / 'Core.md').symlink_to(outside)
                    except OSError as error:
                        if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                            raise
                        self.skipTest(f'symlink not permitted here: {error}')
                if core == 'mocked':
                    with mock.patch.object(Path, 'is_symlink', lambda path: path.name == 'Core.md' or is_symlink(path)):
                        found = companion.sources_health(self.vault, self.state)
                else:
                    report = json.loads(self.run_script(CLI, '--vault', self.vault, '--state', self.state, 'doctor',
                                                        process=label == 'no companion folder'))
                    found = report['companion_sources']
                    self.assertEqual('Eksik hafıza' in entry.human_result(report, 'doctor', '3.18.0'), bool(missing))
                self.assertEqual((found['status'], found['missing']), (status, missing))
                if folder == 'MyBuddy':
                    self.assertEqual(found['directory'], folder)

    def test_a_warning_source_that_is_not_utf8_does_not_abort_the_sync(self):
        # On Linux os.walk returns a file name that is not UTF-8 with lone surrogates. A file-sync clash
        # copy is only warned about, never read; the stored warnings must not abort every sync.
        self.write('notes/plain.md', '# Plain\nHello.\n')
        clash = '\udcff (conflicted copy).md'
        real_walk = os.walk

        def walk(top, *args, **kwargs):
            for directory, dirs, files in real_walk(top, *args, **kwargs):
                yield directory, dirs, (files + [clash] if Path(directory) == self.vault / 'notes' else files)

        with mock.patch.object(beyin_v3_sync.os, 'walk', walk):
            result = beyin_v3_sync.SyncEngine(self.vault, self.state).sync()
        self.assertEqual(result['status'], 'degraded')
        # Shown with the original byte escaped: the raw surrogate cannot be written as UTF-8.
        shown = 'notes/\\xff (conflicted copy).md'
        self.assertIn(shown, [row.get('source') for row in result['warnings']])
        json.dumps(result, ensure_ascii=False).encode('utf-8')
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            stored, = db.execute("SELECT value FROM metadata WHERE key='last_sync_warnings'").fetchone()
        stored = json.loads(stored)
        self.assertEqual((stored['count'], stored['warnings'][0]['source']), (1, shown))


def edited(text, change):
    """A hook file with its commands changed, also inside a Windows -EncodedCommand."""
    def encoded(match):
        script = change(base64.b64decode(match[2]).decode('utf-16le'))
        return match[1] + base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return re.sub(r'(-EncodedCommand )([A-Za-z0-9+/=]+)', encoded, change(text))


def as_bridge(command):
    return command.replace('beyin_v3_hook.py', 'beyin_v3_bridge.py')


def with_project_root(command):
    if "'--vault'" in command:  # PowerShell
        return command.replace("'--vault'", "'--project-root' '/x/beyin_v3_ornek' '--vault'")
    return command.replace('--vault', '--project-root /x/beyin_v3_ornek --vault')


class HookRegistrationTest(VaultCase):
    """Doctor reports a client whose hook registration was deleted, and only that client."""

    KEY = 'hook_registrations_missing'

    def setUp(self):
        super().setUp()
        self.install()

    def missing(self):
        """What doctor puts under KEY once these three clients have worked here."""
        record = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        lifecycle = {client: {'events': ['SessionStart']} for client in ('claude', 'codex', 'antigravity')}
        with mock.patch.dict(os.environ, self.env, clear=True):
            return [(row['client'], row['reason'])
                    for row in managed.missing_registrations(self.vault, record, lifecycle, set())]

    def reported_while_moved_away(self, name):
        kept = (self.vault / name).rename(self.vault / (name + '.tasindi'))
        rows = self.doctor()['katman']['degisen_yonetilen']
        kept.rename(self.vault / name)
        return [row['path'] for row in rows]

    def test_a_deleted_registration_is_reported_and_the_advice_restores_it(self):
        for name in (CLAUDE, CODEX, AGENTS):
            self.write(name, '{}')
        self.assertNotIn(self.KEY, self.doctor())  # no client has worked here
        self.observe('claude', 'codex', 'antigravity')
        (self.vault / CLAUDE).unlink()
        report = self.doctor()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual([(row['client'], row['file'], row['part'], row['reason']) for row in report[self.KEY]],
                         [('claude', CLAUDE, 'hooks/claude', 'deleted'), ('codex', CODEX, 'hooks/codex', 'removed'),
                          ('antigravity', AGENTS, 'harnesses/antigravity', 'removed')])
        self.assertEqual(report['katman']['degisen_yonetilen'], [])  # one deleted file is one problem, not two
        human = self.human()
        for name in (CLAUDE, CODEX):  # one line each, with the command that puts the entries back
            line, = [line for line in human.splitlines() if name in line and 'kaydı silinmiş' in line]
            self.assertIn('beyin.py hook-reconcile', line)
        self.assertIn('--exclude-component harnesses/antigravity', human)
        # The user's own dispatcher may still start Beyin: no certain claim, and its value is named.
        self.assertIn('otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir', human)
        self.assertIn('hooks/codex için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced"', human)
        self.assertNotIn('Her şey yolunda', human)
        self.assertIn('kanca kaydı eksik', next(line for line in human.splitlines() if line.startswith('claude: ')))
        # The printed way back: move the two files that are still there, run the installer again.
        for name in (CODEX, AGENTS):
            (self.vault / name).rename(self.vault / (name + '.eski'))
        self.install()
        self.assertNotIn(self.KEY, self.doctor())

    def test_a_registration_that_was_moved_or_switched_off_is_silent(self):
        self.observe('claude', 'codex', 'antigravity')
        self.assertNotIn(self.KEY, self.doctor())
        # The shared Claude settings file.
        original = (self.vault / CLAUDE).read_text(encoding='utf-8')
        self.write(CLAUDE, '{}')
        self.assertEqual(self.missing(), [('claude', 'removed')])
        shared = self.vault / '.claude/settings.json'
        before = shared.read_bytes() if shared.exists() else None
        shared.write_text(original, encoding='utf-8')
        self.assertEqual(self.missing(), [])
        self.assertEqual(self.reported_while_moved_away(CLAUDE), [])
        shared.unlink() if before is None else shared.write_bytes(before)
        self.write(CLAUDE, original)
        # The home folder, for this vault only.
        for client, name, target in (('claude', CLAUDE, '.claude/settings.json'),
                                     ('codex', CODEX, '.codex/hooks.json'),
                                     ('antigravity', AGENTS, '.gemini/config/hooks.json')):
            with self.subTest(client):
                original = (self.vault / name).read_text(encoding='utf-8')
                self.write(name, '{}')
                self.assertIn((client, 'removed'), self.missing())
                path = self.home / target
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(original, encoding='utf-8')
                self.assertNotIn((client, 'removed'), self.missing())
                self.assertEqual(self.reported_while_moved_away(name), [])
                # The bridge serves other projects, never the vault: it does not replace the vault's own hook.
                bridge = edited(original, as_bridge)
                self.assertNotEqual(bridge, original)
                for text in (bridge, edited(bridge, with_project_root), '{}'):
                    path.write_text(text, encoding='utf-8')
                    self.assertIn((client, 'removed'), self.missing())
                # Settings that cannot be read say nothing about a file that is gone: it stays reported.
                path.write_text('{bozuk', encoding='utf-8')
                self.assertEqual(self.reported_while_moved_away(name), [name])
                path.write_text('{}', encoding='utf-8')
        # The user's own decisions.
        self.write('.beyin-parts.json', json.dumps(
            {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'off'}}))
        self.assertEqual([row['client'] for row in self.doctor()[self.KEY]], ['antigravity'])
        self.write('.beyin-exclusions.json', json.dumps({'excluded_components': ['harnesses/antigravity']}))
        self.assertNotIn(self.KEY, self.doctor())

    def test_an_unreadable_hook_file_stays_the_other_check_s_finding(self):
        self.observe('claude')
        self.write(CLAUDE, '{broken')
        report = self.doctor()
        self.assertNotIn(self.KEY, report)
        self.assertEqual(report['hook_paths']['status'], 'stale')


TOKEN = 'sk-test-canary-0123456789'


def engine(event):
    # The shape of a vault's own engine: one runner on every event, a token in its environment.
    return {'type': 'command', 'command': f"MEMORY_TOKEN={TOKEN} python3 '/opt/own engine/scripts/vault_runtime.py' "
                                          f"hook --event {event} --api-key {TOKEN}", 'timeout': 30}


CLAUDE_EVENTS = ('SessionStart', 'PreCompact', 'SessionEnd', 'UserPromptSubmit', 'Stop', 'PostToolUse')
ANTIGRAVITY_EVENTS = ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop')


def seed_engine(vault):
    """Three hook files as a customized vault keeps them, plus a guard on an event Beyin does not use."""
    claude = {'permissions': {'allow': []}, 'hooks': {
        event: [dict({'hooks': [engine(event)]}, **({'matcher': 'Edit|Write'} if event == 'PostToolUse' else {}))]
        for event in CLAUDE_EVENTS}}
    claude['hooks']['PreToolUse'] = [{'matcher': '*', 'hooks': [{'type': 'command', 'command': '/opt/guard/check-tool'}]}]
    codex = {'description': 'own engine', 'hooks': {event: [{'hooks': [engine(event)]}] for event in CLAUDE_EVENTS}}
    antigravity = {'own-vault': {event: ([{'matcher': 'edit_file', 'hooks': [engine(event)]}] if event == 'PostToolUse'
                                         else [engine(event)]) for event in ANTIGRAVITY_EVENTS}}
    for name, data in (('.claude/settings.local.json', claude), ('.codex/hooks.json', codex),
                       ('.agents/hooks.json', antigravity)):
        path = vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding='utf-8')


def expected_rows():
    rows = [{'file': '.claude/settings.local.json', 'event': event, 'handler': 'vault_runtime.py'} for event in CLAUDE_EVENTS]
    rows += [{'file': '.codex/hooks.json', 'event': event, 'handler': 'vault_runtime.py'} for event in CLAUDE_EVENTS]
    rows += [{'file': '.agents/hooks.json', 'event': event, 'handler': 'vault_runtime.py'} for event in ANTIGRAVITY_EVENTS]
    return rows


def readable(command):
    """The command as written, with a PowerShell -EncodedCommand payload decoded next to it."""
    marker = ' -EncodedCommand '
    if marker not in command:
        return command
    return command + ' ' + base64.b64decode(command.split(marker, 1)[1].split()[0]).decode('utf-16le')


def by_key(rows):
    return sorted(rows, key=lambda row: (row['file'], row['event'], row['handler']))


class OtherHooksTest(VaultCase):
    """Other tools' hook handlers on Beyin's events: named by the install plan and doctor, never changed."""

    def test_label_names_the_script_or_program_and_never_an_argument(self):
        # Only the program, or the script an interpreter or shell -c is told to run, names a handler.
        cases = (
            (engine('Stop'), 'vault_runtime.py'),
            ({'command': f'API_TOKEN={TOKEN} node /a/b/run.mjs --key {TOKEN}'}, 'run.mjs'),
            ({'command': f'/usr/local/bin/othermem --token {TOKEN}'}, 'othermem'),
            ({'command': f'sh -c "TOKEN={TOKEN} python3 ~/mem/hook.py"'}, 'hook.py'),
            ({'command': f'env TOKEN={TOKEN} C:\\Tools\\mem\\hook.ps1 -Key {TOKEN}'}, 'hook.ps1'),
            ({'command': 'npx', 'args': ['-y', 'memory-hook', TOKEN]}, 'npx'),
            ({'type': 'prompt', 'prompt': TOKEN}, 'prompt'),
            ({'type': 'http', 'url': f'https://example.invalid/hook?token={TOKEN}'}, 'http'),
            ({'command': f'"$(cat {TOKEN})"'}, 'komut'),
            ({'command': ''}, 'komut'),
            ({'command': 'othermem --token gizli.py'}, 'othermem'),
            ({'command': '/opt/bin/othermem --config /home/u/notes/Musteri-Borclari.md --hook stop.sh'}, 'othermem'),
            ({'command': 'node --require ./gizli.js run.mjs'}, 'node'),
            ({'command': 'python3 -X importtime -W gizli.py hook.py'}, 'python3'),
            ({'command': 'python3 -u ~/mem/hook.py --secret-file key.py'}, 'hook.py'),
            ({'command': 'python3 -m othermem.hook --token gizli.py'}, 'othermem.hook'),
            ({'command': 'sh -c "othermem --token gizli.py"'}, 'othermem'),
            ({'command': 'nice -n 10 othermem gizli.py'}, 'nice'),
            ({'command': 'npx', 'args': ['-y', 'memory-hook', 'gizli.py']}, 'npx'),
            ({'command': 'pwsh -NoProfile -ExecutionPolicy Bypass -File C:\\mem\\hook.ps1 -Key gizli.ps1'}, 'hook.ps1'),
            ({'command': 'test -f /opt/mem/x && othermem --token gizli.py'}, 'othermem'),
        )
        for handler, expected in cases:
            with self.subTest(handler=handler):
                self.assertEqual(managed.hook_label(handler), expected)

    def test_beyin_handlers_and_kept_runners_are_not_other_hooks(self):
        beyin = {'type': 'command', 'command': "test -f '/v/.claude/scripts/beyin_v3_hook.py' && exec python3 "
                                               "'/v/.claude/scripts/beyin_v3_hook.py' --harness claude ; exit 0"}
        moved = {'type': 'command', 'command': 'python3 /old/place/.claude/scripts/beyin_v3_hook.py --harness codex'}
        kept = {'type': 'command', 'command': 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/session-end.sh"'}
        other = {'file': CLAUDE, 'event': 'Stop', 'handler': 'vault_runtime.py'}
        files = {CLAUDE: {'hooks': {
            'Stop': [{'hooks': [beyin, engine('Stop')]}],
            'SessionEnd': [{'hooks': [moved]}, {'hooks': [kept]}],
            'Notification': [{'hooks': [engine('Notification')]}]}}}
        self.assertEqual(managed.other_hooks(files, [], ['.claude/hooks/session-end.sh']), [other])
        # Without the keep record the V2 runner is another handler on SessionEnd, where Beyin runs too.
        self.assertIn({'file': CLAUDE, 'event': 'SessionEnd', 'handler': 'session-end.sh'},
                      managed.other_hooks(files, [], []))
        # The checked-in Claude settings share Beyin's events; Codex without a Beyin handler does not.
        files = {CLAUDE: {'hooks': {'Stop': [{'hooks': [beyin]}]}},
                 '.claude/settings.json': {'hooks': {'Stop': [{'hooks': [engine('Stop')]}]}},
                 CODEX: {'hooks': {'Stop': [{'hooks': [engine('Stop')]}]}}}
        self.assertEqual(managed.other_hooks(files), [dict(other, file='.claude/settings.json')])

    def plan(self, *args, process=False):
        before = snapshot(self.vault), self.state.exists() and snapshot(self.state)
        shown = self.run_script(INSTALLER, '--vault', self.vault, '--state', self.state, '--version', '3.0.0', '--plan',
                                *args, process=process)
        self.assertEqual((snapshot(self.vault), self.state.exists() and snapshot(self.state)), before)
        self.assertNotIn(TOKEN, shown)
        return json.loads(shown)

    def test_other_handlers_are_named_by_plan_and_doctor_and_kept_by_the_installation(self):
        plan = self.plan()
        self.assertEqual(plan['diger_hooklar'], [])
        self.assertNotIn('diger_hooklar_notu', plan)

        seed_engine(self.vault)
        plan = self.plan(process=True)
        self.assertEqual(by_key(plan['diger_hooklar']), by_key(expected_rows()))
        # Claude Code and Codex registrations can be switched off or handed over since hooks/*.
        for part in ('Stop iki kez', 'harnesses/antigravity', '.beyin-parts.json', 'hooks/claude', 'hooks/codex',
                     '"off"', '"replaced"'):
            self.assertIn(part, plan['diger_hooklar_notu'])
        self.assertNotIn('henüz yok', plan['diger_hooklar_notu'])
        # Beyin's own Antigravity handlers are left out of that file, so nothing runs twice there.
        plan = self.plan('--exclude-component', 'harnesses/antigravity')
        self.assertEqual(by_key(plan['diger_hooklar']),
                         by_key([row for row in expected_rows() if row['file'] != AGENTS]))

        self.assertNotIn('diger_hooklar', self.install())
        # The default install still keeps the other engine next to Beyin's handler on every event.
        settings = json.loads((self.vault / CLAUDE).read_text(encoding='utf-8'))
        for event in CLAUDE_EVENTS:
            commands = [h['command'] for group in settings['hooks'][event] for h in group['hooks']]
            self.assertEqual(len(commands), 2, event)
            self.assertTrue(any('vault_runtime.py' in command for command in commands))
            # On Windows the runner is inside powershell.exe -EncodedCommand, never in the command text.
            self.assertTrue(any('beyin_v3_hook.py' in readable(command) for command in commands))
        before = snapshot(self.vault), snapshot(self.state)
        report, human = self.doctor(), self.human()
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        self.assertEqual(by_key(report['katman']['diger_hooklar']), by_key(expected_rows()))
        self.assertIn('Stop iki kez', report['katman']['diger_hooklar_notu'])
        self.assertNotEqual(report['status'], 'needs_attention')
        for part in ('Başka kancalar (bilgi): ', '.codex/hooks.json Stop (vault_runtime.py)',
                     '.agents/hooks.json PreInvocation (vault_runtime.py)'):
            self.assertIn(part, human)
        self.assertNotIn('PreToolUse', human)
        self.assertNotIn(TOKEN, json.dumps(report) + human)
        # A rerun plan over the installed vault sees the same handlers and none of Beyin's.
        self.assertEqual(by_key(self.plan()['diger_hooklar']), by_key(expected_rows()))


class SkillCopiesBehindTest(VaultCase):
    """Doctor names a shared skill whose copies have not caught up with the last edit."""

    def skill(self, side, text, name='ornek'):
        return self.write(f'{side}/skills/{name}/SKILL.md',
                          f'---\nname: {name}\ndescription: Deneme.\n---\n{text}\n')

    def test_edit_is_named_until_the_copies_catch_up(self):
        self.install()
        self.skill('.agents', 'ilk')
        self.skill('.agents', 'ilk', 'cift')
        # Copies on every system: a link (the POSIX default) can never fall behind.
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        before = self.doctor()
        self.assertEqual(before['skill_copies_behind'], [])
        self.skill('.agents', 'ikinci')
        self.sync()  # Notes only; it leaves the copies to the mirroring step.
        report = self.doctor()
        self.assertEqual((report['skill_copies_behind'], report['status'], report['skill_conflicts']),
                         (['ornek'], before['status'], []))
        human = self.human()
        self.assertIn('Kopyası geride kalan beceriler (bilgi): ornek.', human)
        self.assertIn('beyin.py skill-sync', human)
        self.assertIn('ilk', (self.vault / '.claude/skills/ornek/SKILL.md').read_text(encoding='utf-8'))
        # A new skill has no copies yet; one edited on two sides is a conflict and not this report's.
        self.skill('.agents', 'yeni', 'baska')
        self.skill('.agents', 'bir', 'cift')
        self.skill('.claude', 'iki', 'cift')
        self.assertEqual(sorted(self.doctor()['skill_copies_behind']), ['baska', 'ornek'])
        # The user switched the mirroring off.
        parts = self.write('.beyin-parts.json', json.dumps({'version': 1, 'parts': {'jobs/skill-mirror': 'off'}}))
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
        parts.unlink()
        run_here(self.vault / 'beyin.py', ['skill-sync'], self.vault, self.env)
        self.assertEqual(self.doctor()['skill_copies_behind'], [])
        self.assertNotIn('Kopyası geride', self.human())


SECRET = 'gizlikonu'  # in every private path and id, in no public one
REJECTED = 'validity: rejected\nrejected_reason: Yanlış.\nrejected_at: 2026-09-24\n'


class PrivateNamesTest(VaultCase):
    """doctor counts private notes and tasks in its reports, never names them.

    An agent runs it, so what it prints reaches the model provider. In Obsidian a path is the note's
    title: `tasks/psikiyatri.md` says what the private task is about."""

    def note(self, source, front, body='Metin.'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + front + '---\n' + body + '\n', encoding='utf-8')
        return path

    def pair(self, folder, name, front, body='Metin.', private='visibility: private\n'):
        """The same note twice: a private one doctor may only count and a shared one it names."""
        return (self.note(f'{folder}/{SECRET}-{name}.md', front + private, body),
                self.note(f'{folder}/{name}.md', front, body))

    def cli(self, *args):
        return json.loads(self.run_script(CLI, '--vault', self.vault, '--state', self.state, *args))

    def human(self, report):
        return entry.human_result(report, 'doctor', '3.4.0') + '\n'

    def test_every_report_counts_a_private_note_and_names_only_the_shared_one(self):
        self.pair('tasks', 'biten', 'kind: task\nstatus: done\n')
        self.pair('tasks', 'kati', 'kind: task\nstatus: done\ncompletion_contract: strict\n')
        self.pair('notes', 'bakilacak', 'review_at: 2026-01-02\n', private='private: true\n')
        self.pair('notes', 'bozuk-tarih', 'review_at: yakında\n', private='tags: [gizli]\n')
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        self.pair('notes', 'etkisiz-ret', REJECTED)
        self.pair('Makaleler', 'uzun', 'kind: note\n', 'kelime ' * 900)
        for path in self.pair('tasks', 'eski', 'kind: task\nstatus: done\n'):
            os.utime(path, (time.time() - 60 * 86400,) * 2)
        self.assertEqual(self.cli('preferences', '--word-cap-warning', 'on')['hygiene']['word_cap_warning'], True)
        self.cli('sync')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        for section, key, count, private, sources in (
                ('task_completion', 'legacy_done', 'legacy_done', 2, ['tasks/biten.md', 'tasks/eski.md']),
                ('task_completion', 'strict_issues', 'strict_issue', 1, ['tasks/kati.md']),
                ('review', 'due', 'due', 1, ['notes/bakilacak.md']),
                ('review', 'invalid', 'invalid', 1, ['notes/bozuk-tarih.md']),
                ('supersedes', 'dead', 'dead', 1, ['notes/yerine.md']),
                ('validity', 'ignored_rejections', 'ignored_rejection', 1, ['notes/etkisiz-ret.md']),
                ('word_cap', 'over', 'over', 1, ['Makaleler/uzun.md']),
                ('closed_tasks', 'closed', 'closed', 1, ['tasks/eski.md'])):
            with self.subTest(report=section, rows=key):
                rows = report[section]
                self.assertEqual(sorted(row.get('source', row.get('file')) for row in rows[key]), sources)
                self.assertEqual((rows[count + '_count'], rows[count + '_private_count'], rows['truncated']),
                                 (len(sources) + private, private, False))
        text = self.human(report)
        self.assertNotIn(SECRET, text)
        for line in ('review_at, bilgi): notes/bakilacak.md (', ' gün), 1 özel not.\n',
                     'Gerçek tarih olmayan review_at (bilgi): notes/bozuk-tarih.md, 1 özel not.\n',
                     'Makaleler/uzun.md (900 kelime), 1 özel not.\n', '1 referans özel notlarda; o notların adını sync yazar.'):
            self.assertIn(line, text)
        self.assertNotIn('tane daha', text)
        self.assertNotIn('referans daha', text)

    def test_a_link_to_a_private_rejected_note_does_not_say_where_it_is(self):
        self.note(f'{SECRET}/iddia.md', 'kind: inference\nvisibility: private\n' + REJECTED)
        self.note('notes/dayanan.md', '', 'Kaynak: [[iddia]]')
        self.note(f'notes/{SECRET}-dayanan.md', 'visibility: private\n', 'Kaynak: [[iddia]]')
        self.note(f'{SECRET}/ortak.md', 'visibility: private\n')
        self.note('a/ortak.md', 'kind: inference\n' + REJECTED)
        self.note('notes/belirsiz.md', '', 'Kaynak: [[ortak]]')
        self.cli('sync')
        report = self.cli('doctor')['validity']
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        self.assertEqual([(row['source'], row['link']) for row in report['rejected_dependents']], [('notes/dayanan.md', '[[iddia]]')])
        self.assertEqual((report['rejected_dependent_count'], report['rejected_dependent_private_count']), (2, 1))
        self.assertEqual([(row['source'], row['candidates']) for row in report['ambiguous_rejected_links']],
                         [('notes/belirsiz.md', ['a/ortak.md'])])

    def test_the_stored_sync_result_and_the_latest_knowledge_note_follow_the_same_rule(self):
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        for name in ('kopya', f'{SECRET}-kopya'):
            front = 'visibility: private\n' if SECRET in name else 'kind: note\n'
            self.note(f'notes/{name}.md', front)
            self.note(f'notes/{name} 2.md', front)
        os.utime(self.note('knowledge/concepts/kavram.md', 'kind: concept\n'), (time.time() - 5 * 86400,) * 2)
        os.utime(self.note(f'knowledge/concepts/{SECRET}.md', 'visibility: private\n'), (time.time() - 3 * 86400,) * 2)
        subprocess.run([sys.executable, '-B', str(ROOT / 'template/.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                        '--state', str(self.state), '--harness', 'claude', '--worker'], env=self.env, cwd=self.vault, check=True, capture_output=True, timeout=300)
        stored = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']
        self.assertIn(SECRET, json.dumps(stored), 'the state file keeps what sync found')
        # Homepage rows carry the values of both notes. A note the index no longer holds may have been private.
        conflict = {'reason': 'choose_value', 'field': 'facts.sonuc', 'source_value': 'a', 'homepage_value': 'b'}
        stored['workspace_homepages'] = {'updated': 0, 'warnings': [{'homepage': f'notes/{SECRET}-silinen.md', 'reason': 'x'}],
                                         'conflicts': [dict(conflict, homepage=f'notes/{SECRET}-yerine.md', source='notes/yerine.md'),
                                                       dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]}
        (self.state / 'hook-health.json').write_text(json.dumps({'at': time.time(), 'sync': stored}), encoding='utf-8')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        sync = report['hook-health.json']['sync']
        self.assertEqual(([row['source'] for row in sync['supersedes_issues']], sync['supersedes_issues_private_count']),
                         (['notes/yerine.md'], 1))
        self.assertEqual(([row['source'] for row in sync['sync_copy_candidates']], sync['sync_copy_candidates_private_count']),
                         (['notes/kopya 2.md'], 1))
        self.assertEqual(sorted(row.get('source', '') for row in sync['warnings']), ['', 'notes/kopya 2.md'])
        self.assertEqual(sync['workspace_homepages'], {
            'updated': 0, 'warnings': [{'reason': 'x', 'private': True}],
            'conflicts': [{'reason': 'choose_value', 'private': True}, dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]})
        self.assertEqual((report['knowledge_freshness']['days_ago'], report['knowledge_freshness']['latest_source']), (3, None))

    def test_a_vault_without_private_notes_keeps_the_report_it_had(self):
        self.note('tasks/biten.md', 'id: g1\nkind: task\nstatus: done\n')
        self.note('notes/bakilacak.md', 'id: n1\nreview_at: 2026-01-02\n')
        self.cli('sync')
        report = self.cli('doctor')
        self.assertEqual(report['task_completion'], {
            'strict_issue_count': 0, 'strict_issues': [], 'legacy_done_count': 1,
            'legacy_done': [{'id': 'g1', 'source': 'tasks/biten.md'}], 'truncated': False})
        self.assertEqual(sorted(report['review']), ['due', 'due_count', 'invalid', 'invalid_count', 'truncated'])
        self.assertNotIn('özel not', self.human(report))


GIT = shutil.which('git')
_spec = importlib.util.spec_from_file_location('beyin_v3_cli_doctor_git', CLI)
cli_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli_module)
# Only the vault's own config is in play: no user or system Git config on this machine.
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


@unittest.skipUnless(GIT, 'git is not installed')
class GitProbesTest(unittest.TestCase):
    """The Git questions doctor asks run neither a planted git nor a program the vault's Git config names.

    Git starts by an absolute path from the absolute PATH entries, never from the vault or the current
    folder (Windows looks a bare name up there first), and without `core.fsmonitor` of the vault."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-doctor-git-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.vault, self.state = (self.tmp / name for name in ('home', 'vault', 'state'))
        for folder in (self.home, self.vault, self.state):
            folder.mkdir()
        self.marker = self.tmp / 'PWNED'

    def git(self, *args):
        env = {key: value for key, value in inherited_env(**GIT_ENV).items()
               if not key.upper().startswith('GIT_') or key in GIT_ENV}
        done = subprocess.run([GIT, '-C', str(self.vault), *args], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def marker_program(self, path):
        path.write_text(f"#!/bin/sh\ntouch '{self.marker}'\nexit 1\n", encoding='utf-8')
        path.chmod(0o755)
        return str(path)

    def work_in_the_vault(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.vault)

    @unittest.skipIf(os.name == 'nt', 'the marker program is a POSIX shell script; argv is checked on every OS below')
    def test_no_program_of_the_repository_or_the_environment_runs(self):
        # A vault whose `.git/config` the user did not write (a handed-over folder with its .git).
        self.git('init', '-q')
        (self.vault / 'note.md').write_text('# note\n', encoding='utf-8')
        self.git('add', 'note.md')
        self.git('config', 'core.autocrlf', 'true')  # reaches the check-attr branch
        self.git('config', 'core.fsmonitor', self.marker_program(self.tmp / 'fsmonitor.sh'))
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING='utf-8',
                            BEYIN_V3_NO_SPAWN='1', BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1',
                            PYTHONDONTWRITEBYTECODE='1', **GIT_ENV)
        done = run_python(CLI, ['--vault', self.vault, '--state', self.state, 'doctor'], self.tmp, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.marker.exists(), "doctor ran the vault's core.fsmonitor program")
        # The probe still answers the question it exists for.
        self.assertEqual(json.loads(done.stdout)['receipt_line_endings']['status'], 'warning')

        # Nor does the environment redirect it.
        trace, index = self.tmp / 'trace', self.tmp / 'wrong-index'
        with mock.patch.dict(os.environ, GIT_ENV, GIT_DIR=str(self.tmp / 'wrong.git'), GIT_INDEX_FILE=str(index),
                             GIT_TRACE=str(trace), GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='core.fsmonitor',
                             GIT_CONFIG_VALUE_0=self.marker_program(self.tmp / 'env-fsmonitor.sh')):
            report = cli_module.receipt_line_endings(self.vault)
        self.assertEqual(report['status'], 'warning')
        for path in (self.marker, trace, index):
            self.assertFalse(path.exists())

    @unittest.skipIf(os.name == 'nt', 'the marker program is a POSIX shell script; argv is checked on every OS below')
    def test_a_git_only_in_the_vault_is_never_started(self):
        # The current folder is the vault and PATH names it (as `.` and absolutely): no git is
        # found outside the vault, so every probe reports Git as unavailable and runs nothing.
        self.marker_program(self.vault / 'git')
        self.work_in_the_vault()
        with mock.patch.dict(os.environ, dict(GIT_ENV, PATH=os.pathsep.join(('.', str(self.vault))))):
            backup = cli_module.backup_advisory(self.vault)
            tracked = cli_module.tracked_machine_files(self.vault)
            receipts = cli_module.receipt_line_endings(self.vault)
        self.assertFalse(self.marker.exists(), 'a git inside the vault was started')
        self.assertEqual((backup['status'], backup['reason']), ('unavailable', 'git_unavailable'))
        self.assertEqual((tracked['status'], tracked['reason']), ('skipped', 'git_unavailable'))
        self.assertEqual(receipts['status'], 'unavailable')

    def record(self, calls, answers=()):
        answers = list(answers)

        def run(argv, *args, **kwargs):
            calls.append(list(argv))
            out = answers.pop(0) if answers else b''
            if kwargs.get('text') or kwargs.get('encoding'):
                out = out.decode()
            return subprocess.CompletedProcess(argv, 0, out, type(out)())
        return run

    def assert_absolute_outside_vault(self, program):
        self.assertTrue(os.path.isabs(program), f'starts a bare {program!r}')
        resolved = Path(program).resolve()
        self.assertNotIn(self.vault, (resolved, *resolved.parents), 'starts a program in the vault')

    def test_doctor_probes_start_an_absolute_git(self):
        self.work_in_the_vault()
        for probe, answers in (
                (cli_module.backup_advisory, [b'true\n']),
                (cli_module.tracked_machine_files, [b'true\n']),
                # Inside a work tree with core.autocrlf=true, so check-attr runs too.
                (cli_module.receipt_line_endings, [b'true\n', b'true\n', b''])):
            calls = []
            with self.subTest(probe.__name__), \
                    mock.patch.object(cli_module.subprocess, 'run', self.record(calls, answers)):
                probe(self.vault)
                self.assertTrue(calls)
                for argv in calls:
                    self.assert_absolute_outside_vault(str(argv[0]))
                    self.assertIn('core.fsmonitor=false', argv)
                if probe is cli_module.receipt_line_endings:
                    self.assertIn('check-attr', calls[-1])

    def test_windows_shortcut_starts_powershell_from_system32(self):
        calls, system_root = [], str(self.tmp / 'Windows')
        with mock.patch.dict(os.environ, {'SystemRoot': system_root}), \
                mock.patch.object(yakala.subprocess, 'run', self.record(calls)):
            with self.assertRaises(OSError):  # nothing ran, so no link was produced
                yakala._windows_shortcut(self.tmp / 'out' / 'Beyne At.lnk', 'pythonw.exe', 'pencere')
        (program, *_), = calls
        self.assert_absolute_outside_vault(str(program))
        expected = os.path.join(system_root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        self.assertEqual(os.path.normcase(str(program)), os.path.normcase(expected))


if __name__ == '__main__':
    unittest.main()
