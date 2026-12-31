"""Doctor human output and SessionStart notices for unreadable notes and missing companion files (#964)."""
import contextlib, json, os
from pathlib import Path
import re, sqlite3, sys, unittest
from unittest import mock
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, patient_hook, run_python, snapshot
CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY_PATH = ROOT / 'scripts/beyin_entry.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
SHORT_NOTICE = 'V3 sync needs attention; consult current sources and doctor.\n'

def attention_notice(count):
    label = 'warning' if count == 1 else 'warnings'
    return (f'V3 sync needs attention ({count} sync {label}, such as notes it could not read; '
            '`beyin.py doctor --human` names them); consult current sources and doctor.\n')
from v3_entry_test import InstalledCase, load_entry
from v3_in_process import run_here

class DoctorUnreadableAndCompanionTest(InstalledCase):
    def notes(self):
        path = self.vault / 'notes'
        path.mkdir()
        return path
    def hook(self, harness='claude', event='SessionStart', prompt='Zirkon kayitlari'):
        payload = dict(hook_event_name=event, session_id=f'synthetic-964-{harness}',
                       event_id=f'evt-{event}-{harness}', prompt=prompt)
        done = run_here(patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py'),
                        ['--vault', self.vault, '--state', self.state, '--harness', harness],
                        self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode()
    def context(self, **options):
        return json.loads(self.hook(**options))['hookSpecificOutput']['additionalContext']
    def drain_hook(self):
        done = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                        ['--vault', self.vault, '--state', self.state, '--harness', 'claude', '--drain-queue'],
                        self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_unreadable_notes_surfaced_in_doctor_human_after_cli_sync_and_cleared_when_fixed(self):
        self.drain_hook()
        notes = self.notes()
        damaged = {'broken.md': b'---\ntitle: Acik kalmis\nUNREADABLE_SECRET_BODY_CANARY_1\n',
                   'other-editor-utf16.md': '# Başlık'.encode('utf-16'),
                   'other-editor-win1254.md': '# Türkçe'.encode('cp1254'),
                   'bad-field.md': b'---\nvisibility: invalid_scope\n---\nBody.\n'}
        for name, raw in damaged.items():
            (notes / name).write_bytes(raw)
        sync = self.beyin_json('sync')
        self.assertEqual((sync['status'], len(sync['warnings'])), ('degraded', 4))
        state_before, doc_json = snapshot(self.state), self.doctor()
        self.assertEqual((doc_json['status'], doc_json['sync_warnings']['count']), ('needs_attention', 4))
        warn_sources = {w['source'] for w in doc_json['sync_warnings']['warnings']}
        named = [name for name in damaged if name != 'bad-field.md']  # its visibility value was refused: only sync names it
        self.assertEqual(warn_sources, {None, *('notes/' + name for name in named)})
        self.assertIn('notes/bad-field.md', str(sync['warnings']))
        human = self.beyin('doctor', '--human')
        self.assertEqual(snapshot(self.state), state_before, 'doctor must remain read-only')
        for fragment in (*named, "'---'", 'UTF-8', 'visibility', '(4)'):
            self.assertIn(fragment, human)
        self.assertNotIn('bad-field.md', human)
        self.assertNotIn('UNREADABLE_SECRET_BODY_CANARY_1', human)
        self.drain_hook()
        for name in damaged:
            (notes / name).write_bytes(b'# Temiz\nDuzeltildi.\n')
        self.assertEqual(self.beyin_json('sync')['status'], 'succeeded')
        clean_doc = self.doctor()
        self.assertEqual((clean_doc['sync_warnings']['warnings'], clean_doc['sync_warnings']['count']), ([], 0))
        self.assertNotEqual(clean_doc['status'], 'needs_attention')
        self.assertEqual(clean_doc['companion_sources']['missing'], [])
        human = self.beyin('doctor', '--human')
        self.assertNotIn('Okunamayan', human)
        self.assertNotIn('Eksik hafıza', human)
        self.assertNotIn('Kaynak eşitlemesinde sorun var', human)
        self.drain_hook()
        self.assertNotIn('V3 sync needs attention', self.context())

    def test_an_index_last_synced_by_an_older_release_still_names_its_unreadable_note(self):
        from beyin_v3_projections import LAST_SYNC_WARNINGS_ROW
        (self.notes() / 'broken.md').write_bytes(b'# Bozuk\n\xff\xfe')
        self.beyin_json('sync')
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('DELETE FROM metadata WHERE key=?', (LAST_SYNC_WARNINGS_ROW,))  # 3.18.0 kept only the names
        report = self.doctor()
        self.assertEqual((report['status'], report['sync_status'], report['sync_warnings']['count']), ('needs_attention', 'degraded', 1))
        self.assertIn('notes/broken.md', self.beyin('doctor', '--human'))

    def test_unreadable_notes_bounded_to_five_in_doctor_human_and_session_start(self):
        notes = self.notes()
        for idx in range(1, 8):
            raw = 'Türkçe'.encode('cp1254') if idx == 1 else f'---\ntitle: B{idx}\nBODY_CANARY_{idx}'.encode()
            (notes / f'broken-{idx}.md').write_bytes(raw)
        self.drain_hook()
        human = self.beyin('doctor', '--human')
        self.assertIn('Okunamayan veya indekslenmeyen notlar (7):', human)
        for idx in range(1, 6):
            self.assertIn(f'notes/broken-{idx}.md', human)
        self.assertNotIn('notes/broken-6.md', human)
        self.assertNotIn('notes/broken-7.md', human)
        self.assertIn('+2 not daha', human)
        ctx = self.context()
        self.assertIn(attention_notice(7), ctx)
        for idx in range(1, 8):
            self.assertNotIn(f'broken-{idx}.md', ctx)
            self.assertNotIn(f'BODY_CANARY_{idx}', ctx)

    def test_alias_private_note_is_neither_counted_nor_named_beside_a_broken_note(self):
        # #988 and #977 protect nonstandard spellings of private metadata.
        notes = self.notes()
        (notes / 'Saglik Raporu.md').write_text('---\nprivate: true\n---\nZirkon ALIAS_964_CANARY.\n',
                                                encoding='utf-8', newline='\n')
        (notes / 'broken.md').write_text('---\ntitle: Unclosed\nBROKEN_964_CANARY\n', encoding='utf-8', newline='\n')
        self.drain_hook()
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        self.assertEqual(health['sync']['status'], 'degraded')
        self.assertEqual(sorted(w.get('kind', '') for w in health['sync']['warnings']), ['', 'privacy_frontmatter'])
        ctx = self.context()
        self.assertIn(attention_notice(1), ctx)
        self.assertNotIn('Saglik Raporu', ctx)
        self.drain_hook()  # the SessionStart event itself; no worker runs here (NO_SPAWN)
        doc_json = self.doctor()
        self.assertEqual(doc_json['sync_warnings']['count'], 1)
        self.assertEqual([w['source'] for w in doc_json['sync_warnings']['warnings']], ['notes/broken.md'])
        self.assertEqual(doc_json['hook-health.json']['sync']['privacy_frontmatter_count'], 1)
        human = self.beyin('doctor', '--human')
        self.assertEqual(human.splitlines()[0], 'Bakmanız gereken 2 şey var.')  # the sync fault, the spelling
        self.includes(human, 'Okunamayan veya indekslenmeyen notlar (1):', 'Gizlilik yazımı uyarısı: 1 notun')
        for text in (json.dumps(doc_json), human):
            self.assertNotIn('Saglik Raporu', text)
            self.assertNotIn('CANARY', text)
        self.beyin_json('sync')
        self.assertEqual(self.doctor()['sync_warnings']['count'], 1)

    def test_session_start_names_no_crafted_warning_source(self):
        self.drain_hook()
        health_path = self.state / 'hook-health.json'
        health_data = json.loads(health_path.read_text(encoding='utf-8'))
        health_data['sync'] = {'status': 'degraded', 'warnings': [
                {'source': 'notes/bad\nINJECTED: line\u202ename.md', 'reason': 'unterminated frontmatter'},
                {'source': 'Kasa/secret-note.md', 'reason': 'unterminated frontmatter'},
                {'source': 'notes/ok-name.md', 'reason': 'unterminated frontmatter'}], 'conflicts': []}
        health_path.write_text(json.dumps(health_data), encoding='utf-8', newline='\n')
        ctx = self.context()
        notice_lines = [line for line in ctx.splitlines() if line.startswith('V3 sync needs attention')]
        self.assertEqual(notice_lines, [attention_notice(3).rstrip('\n')], ctx)
        for fragment in ('ok-name.md', 'secret-note.md', 'INJECTED', '\u202e', 'name.md'):
            self.assertNotIn(fragment, ctx)
    def test_missing_companion_files(self):
        for name in ('Core.md', 'Threads.md'):
            path = self.vault / '🔮 850-Companion' / name
            original = path.read_bytes()
            path.unlink()
            comp = self.doctor()['companion_sources']
            self.assertEqual((comp['status'], comp['missing']), ('missing', [name]))
            self.assertEqual(comp['identity_missing'], name == 'Core.md')
            human = self.beyin('doctor', '--human')
            self.assertIn(name, human)
            self.assertEqual('veya Soul.md' in human, name == 'Core.md')
            path.write_bytes(original)
    def test_deleted_hook_file_is_reported_and_reinstall_clears_it(self):
        hooks = self.vault / '.claude/settings.local.json'
        original = hooks.read_bytes()
        data = json.loads(original)
        data['permissions'] = {'allow': ['Read']}
        hooks.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
        hooks.unlink()
        report = self.doctor()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual([(row['path'], row['reason']) for row in report['katman']['degisen_yonetilen']],
                         [('.claude/settings.local.json', 'deleted')])
        self.assertIn('silinmiş: .claude/settings.local.json', self.beyin('doctor', '--human'))
        self.install()
        self.assertTrue(hooks.is_file())
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
    def test_the_switch_named_for_a_deleted_hook_file_ends_the_report(self):
        names = ('.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json')
        for name in names:
            (self.vault / name).unlink()
        rows = {row['path']: row['hint'] for row in self.doctor()['katman']['degisen_yonetilen']}
        self.assertEqual(sorted(rows), sorted(names))
        parts = json.loads(re.search(r'şunu yazın: (\{.*\})$', rows[names[0]])[1])
        part, value = re.search(r'bölümünde "(\S+)": "(\w+)" yazsın', rows[names[1]]).groups()
        parts['parts'][part] = value
        (self.vault / '.beyin-parts.json').write_text(json.dumps(parts), encoding='utf-8')
        self.beyin(*re.search(r'beyin\.py (preferences \S+ \S+) komutunu', rows[names[2]])[1].split())
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
    def test_duplicate_note_ids_are_named_so_they_can_be_fixed(self):
        for name, extra in (('asil.md', ''), ('kopya.md', ''), ('gizli-kopya.md', 'visibility: private\n')):
            (self.vault / name).write_text(f'---\nid: ayni\n{extra}---\nMetin.\n', encoding='utf-8', newline='\n')
        self.assertEqual(self.beyin_json('sync')['conflicts'], [])
        report = self.doctor()
        self.assertEqual(report['sync_status'], 'degraded')
        self.assertNotIn('gizli-kopya.md', json.dumps(report))
        human = self.beyin('doctor', '--human')
        self.includes(human, '  - asil.md: başka bir notla aynı kimliği', '  - kopya.md: başka bir notla aynı kimliği')
        self.assertNotIn('gizli-kopya.md', human)
        for name in ('kopya.md', 'gizli-kopya.md'):
            (self.vault / name).write_text('Metin.\n', encoding='utf-8', newline='\n')
        self.beyin_json('sync')
        self.assertNotIn('aynı kimliği', self.beyin('doctor', '--human'))
    def test_doctor_human_survives_cp1252_console_with_unicode_paths(self):
        notes = self.notes()
        (notes / 'Çığ-bozuk.md').write_text('---\ntitle: Unclosed\n', encoding='utf-8', newline='\n')
        (self.vault / '🔮 850-Companion/Core.md').unlink()
        self.beyin_json('sync')
        cp1252_env = dict(self.env, PYTHONIOENCODING='cp1252:replace')
        done = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, cp1252_env)
        self.assertEqual(done.returncode, 0, done.stderr)
        text = done.stdout.decode()
        self.includes(text, 'notes/Çığ-bozuk.md', 'Core.md')
    def test_corrupt_hook_health_fails_open_in_session_start(self):
        self.drain_hook()
        (self.state / 'hook-health.json').write_text('{not valid json', encoding='utf-8', newline='\n')
        ctx = self.context()
        self.assertIn('V3 sync needs attention; consult current sources and doctor.', ctx)
    def test_an_id_that_only_private_notes_share_stays_out_of_doctor(self):
        tasks = self.vault / 'tasks'
        tasks.mkdir()
        for name in ('bir.md', 'iki.md'):
            (tasks / name).write_text('---\nid: gizli-dava\nkind: note\nvisibility: private\n---\nDava.\n',
                                      encoding='utf-8', newline='\n')
        self.assertEqual([w['id'] for w in self.beyin_json('sync')['warnings'] if w.get('kind') == 'duplicate_id'],
                         ['gizli-dava'] * 2)
        self.assertNotIn('gizli-dava', json.dumps(self.doctor(), ensure_ascii=False))
        human = self.beyin('doctor', '--human')
        self.assertNotIn('gizli-dava', human)
        self.assertIn('Adı ? görünen notun adını sync yazar', human)
    def test_hook_warnings_hide_private_copies_even_without_a_spelling_warning(self):
        for name in ('Velayet', 'Velayet 1'):
            (self.vault / (name + '.md')).write_text(
                '---\nid: aile-davasi\nvisibility: private\n---\nDuruşma salı.\n', encoding='utf-8')
        self.drain_hook()
        report = self.beyin_json('doctor')
        self.assertEqual(report['sync_warnings']['count'], 2)
        self.assertNotIn('aile-davasi', str(report))
        self.assertNotIn('Velayet', str(report) + self.beyin('doctor', '--human'))
    def test_prompt_turn_keeps_the_short_sync_line_without_filenames(self):
        notes = self.notes()
        for idx in range(1, 4):
            (notes / f'kirik-not-{idx}.md').write_text('---\ntitle: Kapanmadi\n', encoding='utf-8', newline='\n')
        (notes / 'devekusu.md').write_text('# Devekusu besleme plani\n\nDevekusu geceleri dari tohumu yer.\n',
                                           encoding='utf-8', newline='\n')
        self.drain_hook()
        ctx = self.context(event='UserPromptSubmit', prompt='devekusu besleme plani nedir?')
        self.assertIn('notes/devekusu.md', ctx)
        self.assertTrue(ctx.startswith('V3 sync needs attention; consult current sources and doctor.\n'), ctx[:300])
        self.assertNotIn('kirik-not-', ctx)
        opening = self.context()
        self.assertIn(attention_notice(3), opening)
        self.assertNotIn('kirik-not-', opening)
    def test_newer_cli_sync_keeps_homepage_degradation_reported_by_the_hook(self):
        self.beyin_json('sync')
        health_path = self.state / 'hook-health.json'
        health_path.write_text(json.dumps({'at': 1.0, 'sync': {
            'status': 'degraded', 'indexed': 1, 'deleted': 0, 'warnings': [], 'conflicts': [],
            'workspace_homepages': {'updated': 0, 'conflicts': [], 'warnings': [{'reason': 'homepage refresh failed'}]},
        }}), encoding='utf-8', newline='\n')
        os.utime(health_path, (1.0, 1.0))
        self.assertEqual(self.beyin_json('sync')['status'], 'succeeded')
        with contextlib.closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute("DELETE FROM metadata WHERE key='homepage_open_rows'")
        doc = self.doctor()
        self.assertEqual((doc['sync_warnings']['count'], doc['status'], doc['sync_status']),
                         (0, 'needs_attention', 'degraded'))
        self.assertIn('Kaynak eşitlemesinde sorun var', self.beyin('doctor', '--human'))
        # This release stores it, so a refresh that found nothing open ends the report.
        self.beyin_json('sync')
        self.assertEqual(self.doctor()['sync_status'], 'succeeded')

    def session_start_output(self, harness):
        text = self.hook(harness)
        try:  # the decoded context, so a name escaped inside JSON is still found
            data = json.loads(text)
            text += data['hookSpecificOutput']['additionalContext']
        except (ValueError, KeyError, TypeError):
            pass
        return text
    def assert_no_names(self, opening, sources):
        import unicodedata
        for source in sources:
            for form in ('NFC', 'NFD'):
                for name in (source, source.rsplit('/', 1)[-1]):
                    self.assertNotIn(unicodedata.normalize(form, name), opening)

    def test_broken_private_note_is_not_named_when_the_hook_syncs(self):
        private = self.vault / 'notlar/gizli.md'
        private.parent.mkdir()
        private.write_text('---\nvisibility: private\n---\nGizli not.\n', encoding='utf-8', newline='\n')
        self.drain_hook()
        self.beyin('receipt', '--event-id', 'synthetic-private-964', '--summary', 'Zirkongizli ayrinti kaydi.',
                   '--ref', 'notlar/gizli.md', '--json')
        private.write_text('---\nvisibility: private\ninvalid: [\n---\nGizli not.\n', encoding='utf-8', newline='\n')
        self.drain_hook()
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        self.assertIn('notlar/gizli.md', [w.get('source') for w in health['sync']['warnings']])
        for harness in ('claude', 'codex'):
            opening = self.session_start_output(harness)
            self.assertNotIn('gizli.md', opening, harness)
            self.assertNotIn('Zirkongizli', opening, harness)
            self.assertIn(attention_notice(1), opening, harness)
        self.assertNotIn('notlar/gizli.md', self.beyin('doctor', '--human') + str(self.beyin_json('doctor')))

    def test_session_start_names_no_sync_warning_source_of_a_real_sync(self):
        cases = {'notlar/gizli.md': b'---\nvisibility: private\ninvalid: [\n---\nGizli not.\n',
            'notlar/okurlar.md': b'---\nworkspace_readers: [ekip-a]\ninvalid: [\n---\nKisitli not.\n',
            'notlar/gecersiz-revizyon.md': b'---\nvisibility: private\nrevision: 0\n---\nGizli not.\n',
            'notlar/kapanmamis.md': b'---\ntitle: Acik kalmis\n\nGovde.\n',
            'notlar/baska-duzenleyici.md': '# Başlık\nUTF-16 içerik\n'.encode('utf-16'),
            'notlar/Çığ kırık.md': '---\ntitle: Kapanmadı\n'.encode(),
            'notlar/gizli.sync-conflict-20261128-101010-ABCDEF1.md': b'---\nvisibility: private\n---\nGizli kopya.\n'}
        (self.vault / 'notlar').mkdir()
        for relative, data in cases.items():
            (self.vault / relative).write_bytes(data)
        self.drain_hook()
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        import unicodedata
        warned = {unicodedata.normalize('NFC', w.get('source', '')) for w in health['sync']['warnings']}
        self.assertLessEqual({unicodedata.normalize('NFC', name) for name in cases}, warned)
        count = self.doctor()['sync_warnings']['count']
        self.assertGreaterEqual(count, len(cases))
        for harness in ('claude', 'codex'):
            opening = self.session_start_output(harness)
            self.assert_no_names(opening, cases)
            self.assertIn(attention_notice(count), opening, harness)
        human = self.beyin('doctor', '--human')
        self.assertNotIn('notlar/gizli.md', human)
        self.assertIn('notlar/kapanmamis.md', human)

    def test_session_start_without_actionable_warnings_keeps_the_3_18_line(self):
        self.drain_hook()
        health_path = self.state / 'hook-health.json'
        for sync in ({'status': 'degraded', 'conflicts': [], 'warnings': [
                {'source': 'notlar/kopya 2.md', 'reason': 'possible file sync copy; compare it with the original'},
                {'source': 'receipts/abc.md', 'reason': 'missing source', 'kind': 'missing_receipt_source'}],
             'workspace_homepages': {'warnings': [{'reason': 'homepage refresh failed'}]}},
            {'status': 'conflict', 'warnings': [],
             'conflicts': [{'id': 'md-1', 'source': 'notlar/gizli-cakisma.md', 'reason': 'revision conflict'}]},):
            data = json.loads(health_path.read_text(encoding='utf-8'))
            data['sync'] = sync
            health_path.write_text(json.dumps(data), encoding='utf-8', newline='\n')
            opening = self.session_start_output('claude')
            self.assertIn(SHORT_NOTICE, opening)
            self.assertNotIn('V3 sync needs attention (', opening)
            self.assert_no_names(opening, ['notlar/kopya 2.md', 'notlar/gizli-cakisma.md'])
    def test_deleted_bootstrapped_companion_directory_reports_all_missing_sources(self):
        import shutil
        shutil.rmtree(self.vault / '🔮 850-Companion')
        doc_json = self.doctor()
        comp = doc_json['companion_sources']
        self.assertEqual(comp['status'], 'missing')
        self.assertTrue(comp.get('directory_missing'))
        self.assertEqual(comp['missing'], ['Core.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md'])
        human = self.beyin('doctor', '--human')
        for fragment in ('Eksik hafıza (companion) dosyaları', 'Core.md (veya Soul.md)', 'Journal.md'):
            self.assertIn(fragment, human)

class SyncWarningsRowTest(unittest.TestCase):
    def test_a_warning_source_that_is_not_utf8_does_not_abort_the_sync(self):
        # #964 A sync copy can have a name SQLite cannot encode.
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import beyin_v3_sync
        import sqlite3
        tmp = ScratchDirectory(prefix='v3-sync-warning-row-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/plain.md').write_text('# Plain\nHello.\n', encoding='utf-8', newline='\n')
        clash, real_walk = '\udcff (conflicted copy).md', os.walk

        def walk(top, *args, **kwargs):
            for directory, dirs, files in real_walk(top, *args, **kwargs):
                yield directory, dirs, (files + [clash] if Path(directory) == vault / 'notes' else files)
        with mock.patch.object(beyin_v3_sync.os, 'walk', walk):
            result = beyin_v3_sync.SyncEngine(vault, state).sync()
        self.assertEqual(result['status'], 'degraded')
        shown = 'notes/\\xff (conflicted copy).md'
        self.assertIn(shown, [w.get('source') for w in result['warnings']])
        json.dumps(result, ensure_ascii=False).encode()
        with contextlib.closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='last_sync_warnings'").fetchone()
        stored = json.loads(row[0])
        self.assertEqual((stored['count'], stored['warnings'][0]['source']), (1, shown))

class CompanionEdgeCasesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.env = isolated_env(self.root / 'home')
    def run_doctor(self):
        done = run_here(CLI, ['--vault', self.vault, '--state', self.state, 'doctor'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)
    def companion(self, name):
        folder = self.vault / name
        folder.mkdir()
        for file in ('Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md'):
            (folder / file).write_bytes(b'# Body.\n')
        return folder
    def check_sources(self, status, missing):
        doc = self.run_doctor()
        sources = doc['companion_sources']
        self.assertEqual((sources['status'], sources['missing']), (status, missing))
        self.assertEqual('Eksik hafıza' in load_entry().human_result(doc, 'doctor'), bool(missing))
        return sources

    def test_no_false_alarm_in_bare_and_v2_vaults(self):
        (self.vault / 'plain.md').write_bytes(b'# Plain\n')
        self.check_sources('absent', [])
        (self.companion('Echo') / 'Soul.md').write_bytes(b'# Soul\n')
        self.check_sources('ok', [])
    def test_missing_custom_core(self):
        self.companion('MyBuddy')
        (self.state / 'companion-bootstrap.json').write_bytes(b'{"schema": 1, "directory": "MyBuddy"}')
        self.assertEqual(self.check_sources('missing', ['Core.md'])['directory'], 'MyBuddy')
    def test_directory_named_core_md_is_treated_as_missing(self):
        (self.companion('🔮 850-Companion') / 'Core.md').mkdir()
        self.check_sources('missing', ['Core.md'])
    def test_symlinked_core_md_is_treated_as_missing(self):
        comp = self.companion('🔮 850-Companion')
        outside = self.root / 'outside.md'
        outside.write_text('# Outside\n', encoding='utf-8', newline='\n')
        try:
            (comp / 'Core.md').symlink_to(outside)
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest(f'symlink not permitted here: {error}')
        self.check_sources('missing', ['Core.md'])
    def test_human_entry_fallback_reads_hook_health_and_ignores_info_and_receipt_view_warnings(self):
        entry = load_entry()
        doc = {'status': 'needs_attention', 'hook-health.json': {'sync': {'status': 'degraded', 'warnings': [
                        {'source': 'notes/copy 2.md', 'reason': 'possible file sync copy; compare it with the original'},
                        {'source': 'receipts/abc.md', 'reason': 'missing source', 'kind': 'missing_receipt_source'},
                        {'source': 'knowledge/v3/outcomes.md', 'reason': 'manual receipt view edit preserved', 'kind': 'receipt_view'},
                        {'source': 'notes/unclosed.md', 'reason': 'unterminated frontmatter'}]}}}
        human = entry.human_result(doc, 'doctor', '3.18.0')
        self.assertIn('Okunamayan veya indekslenmeyen notlar (1):', human)
        self.assertIn('notes/unclosed.md', human)
        self.assertNotIn('notes/copy 2.md', human)
        self.assertNotIn('knowledge/v3/outcomes.md', human)
    def test_unreadable_note_reason_sanitizes_fallback(self):
        entry = load_entry()
        self.assertIn('izin', entry._human_texts().unreadable_note_reason('Permission denied'))
        self.assertIn('JSON', entry._human_texts().unreadable_note_reason('Expecting property name enclosed in double quotes'))
        self.assertIn('git çakışma', entry._human_texts().unreadable_note_reason('unresolved git conflict markers'))
        self.assertIn('.diverged', entry._human_texts().unreadable_note_reason(
            'interrupted receipt of an earlier version cannot be read back (unresolved git conflict markers)'))
        fallback = entry._human_texts().unreadable_note_reason('custom\nline\u202e\x1b[31merror')
        for fragment in ('\n', '\u202e', '\x1b'):
            self.assertNotIn(fragment, fallback)
