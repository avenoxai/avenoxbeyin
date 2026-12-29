"""Reports from people trying 3.33.0 for the first time."""
import contextlib
from datetime import date
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_line_endings_test import module
from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, py_launcher, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as engine
import beyin_v3_bridge as bridge
import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage

PY = 'py -3' if sys.platform == 'win32' else 'python3'
ROOTED = os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0)

entry = module(ROOT / 'scripts/beyin_entry.py', 'ilk_kullanim_entry')
cli = module(ROOT / 'scripts/beyin_v3.py', 'ilk_kullanim_cli')

def setUpModule():
    unittest.enterModuleContext(py_launcher())

class InstalledCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Beynim', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        self.note('Müşteriler/Selin.md', 'Selin ile sözleşme eylülde yenilenecek.\n')
        self.note('Finans/kira.md', 'Kira gideri.\n')
        self.note('Notlar/kahve.md', 'Kahve tarifi on beş gram.\n')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def run_beyin(self, *args, vault=None, process=False):
        vault = vault or self.vault
        return (run_python if process else run_here)(vault / 'beyin.py', args, vault, self.env)

    def beyin(self, *args, code=0, **options):
        done = self.run_beyin(*args, **options)
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', 'replace'))
        return (done.stdout if code == 0 else done.stderr).decode('utf-8').replace('\r\n', '\n')

    def data(self, *args, code=0):
        return json.loads(self.beyin(*args, code=code))

class UnsearchedFolderTest(InstalledCase):
    def test_an_empty_search_names_the_folders_it_did_not_look_in(self):
        self.note('Projeler/Gizli/plan.md', 'Selin plan.\n')
        for flags in ((), ('--no-sync',)):
            with self.subTest(flags=flags):
                self.beyin('sync')
                found = self.data('context', 'Selin sözleşme', *flags)
                self.assertEqual(found['records'], [])
                # A deeper folder is counted only: this answer reaches agents and its path may say too much.
                self.assertEqual((found['unsearched_folders'], found['unsearched_subfolder_count']), (['Finans', 'Müşteriler'], 1))
                self.assertIn('Aranmayan klasörler: Finans, Müşteriler ve 1 alt klasör.', found['hint'])
                self.assertNotIn('Projeler', json.dumps(found, ensure_ascii=False))
                self.assertIn(found['hint'], self.beyin('context', 'Selin sözleşme', *flags, '--human'))

    def test_other_searches_say_nothing_about_them(self):
        found = self.data('context', 'kahve tarifi')
        self.assertTrue(found['records'])
        public = self.data('context', 'Selin sözleşme', '--audience', 'public')
        for result in (found, public):
            self.assertNotIn('unsearched_folders', result)
            self.assertNotIn('Müşteriler', json.dumps(result, ensure_ascii=False))

        for name in ('Müşteriler', 'Finans'):
            (self.vault / name).rename(self.vault / ('Alan ' + name[:1]))
        found = self.data('context', 'zürafa')
        self.assertEqual(found['records'], [])
        self.assertNotIn('unsearched_folders', found)
        self.assertNotIn('hint', found)

    def test_a_partial_find_names_the_folders_too(self):
        # "Moda Kahve" matched a passing mention, the price sat in Müşteriler, and the agent answered "not in your notes".
        folders = ['Finans', 'Müşteriler']
        for args in (('kahve sözleşme',), ('kahve sözleşme', '--also', 'kahve anlaşma'), ('kahve sözleşme', '--list')):
            with self.subTest(args=args):
                found = self.data('context', *args)
                self.assertEqual([record['source'] for record in found['records']], ['Notlar/kahve.md'])
                self.assertEqual(found['unsearched_folders'], folders)
                self.assertNotIn('hint', found)
                self.assertNotIn('Selin', json.dumps(found, ensure_ascii=False))
        for args in (('kahve sözleşme', '--also', 'kahve tarifi'), ('kahve sözleşme', '--audience', 'public')):
            with self.subTest(args=args):
                self.assertNotIn('unsearched_folders', self.data('context', *args))

    def test_doctor_counts_private_notes_and_says_what_the_folders_mean(self):
        self.note('Notlar/gunluk.md', '---\nvisibility: private\n---\nÖzel.\n')
        self.beyin('sync')
        human = self.beyin('doctor', '--human')
        line = next(line for line in human.splitlines() if line.startswith('Özel: '))
        self.assertIn('1 not, aranmayan klasörler: Finans, Müşteriler', line)
        self.assertIn('aranmaz ve hatırlanmaz', line)
        self.assertNotIn('gunluk', human)
        self.assertEqual(self.data('doctor')['privacy'],
                         {'private_notes': 1, 'remote_only_notes': 0, 'unsearched_folders': ['Finans', 'Müşteriler'],
                          'unsearched_subfolder_count': 0})

    def test_the_include_option_does_not_claim_to_open_a_filtered_folder(self):
        result = self.data('preferences', '--index-include-dir', 'Müşteriler')
        self.assertEqual((result['status'], result['index_include_blocked']), ('current', ['Müşteriler']))
        self.assertFalse((self.state / 'index.json').exists())
        human = self.beyin('preferences', '--index-include-dir', 'Müşteriler', '--human')
        self.assertRegex(human.splitlines()[0], 'yerleşik gizlilik.*Müşteriler.*açamaz')
        self.assertNotIn('kaydedildi', human)
        self.beyin('preferences', '--index-exclude-dir', 'Finans', '--index-exclude-dir', 'taslak')
        result = self.data('preferences', '--index-include-dir', 'Finans')
        self.assertEqual((result['status'], result['index_include_blocked']), ('saved', ['Finans']))
        self.assertEqual(result['index_exclusions']['excluded_dirs'], ['taslak'])
        self.assertNotIn('index_include_blocked', self.data('preferences', '--index-include-dir', 'taslak'))

class MovedVaultTest(InstalledCase):
    def test_the_error_names_both_folders_the_simplest_fix_and_one_command(self):
        self.beyin('sync')
        new = self.root / 'Yeni Beynim'
        self.vault.rename(new)
        error = json.loads(self.beyin('context', 'kahve', code=1, vault=new))
        self.assertEqual(error['message'], 'runtime belongs to another vault')
        for text in (str(self.vault), str(new), 'eski adını geri verin ("Beynim")', PY + ' beyin.py update --rebind-state'):
            self.assertIn(text, error['hint'])
        human = self.beyin('doctor', '--human', code=1, vault=new)
        self.assertIn(error['hint'], human)  # with its Turkish letters
        self.assertNotIn('belongs to another', human)

    def test_a_copy_beside_the_original_is_not_told_to_take_the_state_over(self):
        self.assertFalse((self.state / 'memory.sqlite3').exists())
        self.assertIn(str(self.vault), cli.moved_vault_hint(self.state, self.root / 'x'))
        self.beyin('sync')
        hint = cli.moved_vault_hint(self.state, self.root / 'kopya')
        self.assertIn('Eski klasör hala duruyor', hint)
        self.assertNotIn('eski adını geri verin', hint)

    def test_update_hands_the_two_repair_options_to_the_updater(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(vault, state, package=None, check=False, **options):\n'
            '    return {"status": "noop", "version": "3.0.0", "options": options}\n', encoding='utf-8')
        cases = ((('--rebind-state',), {'rebind_state': True}), (('--restore-changed',), {'restore_changed': True}),
                 (('--plan', '--rebind-state', '--restore-changed'),
                  {'preview': True, 'rebind_state': True, 'restore_changed': True}), ((), {}))
        for flags, options in cases:
            self.assertEqual(self.data('update', *flags)['options'], options, flags)
        for args in (('update', '--check', '--rebind-state'), ('rollback', '--rebind-state'), ('recover', '--restore-changed')):
            self.assertEqual(self.run_beyin(*args).returncode, 2, args)

    def test_the_updaters_own_moved_vault_error_gets_the_same_way_out(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(*args, **options):\n    raise ValueError("runtime belongs to another vault")\n', encoding='utf-8')
        self.assertIn('--rebind-state', self.data('update', code=1)['hint'])

class HookGuardTest(unittest.TestCase):
    ARGV = ['/opt/py 3/bin/python3', "/tmp/Ali'nin Kasası/.claude/scripts/beyin_v3_hook.py", '--vault', "/tmp/Ali'nin Kasası",
            '--state', '/tmp/state', '--harness', 'claude']

    def test_guarded_commands_round_trip(self):
        import base64
        posix, windows = cli._hook_commands(self.ARGV, guard=True)
        if os.name != 'nt':
            self.assertEqual(bridge.shell_command(self.ARGV), posix)
            self.assertEqual(bridge.hook_arguments(posix), self.ARGV)
        script = base64.b64decode(windows.rsplit(' ', 1)[1]).decode('utf-16le')
        quoted = "'/tmp/Ali''nin Kasası/.claude/scripts/beyin_v3_hook.py'"
        self.assertTrue(script.startswith('if (-not [IO.File]::Exists(' + quoted + ')) { exit 0 }; & '), script)
        self.assertTrue(script.endswith('; exit $LASTEXITCODE'))
        self.assertEqual(bridge.hook_arguments(windows), self.ARGV)

    @unittest.skipIf(os.name == 'nt', 'runs /bin/sh')
    def test_the_command_ends_quietly_once_the_script_is_gone(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-kanca-') as temp:
            script = Path(temp) / 'kanca.py'
            script.write_text('import sys; sys.exit(3)\n', encoding='utf-8')
            command = cli._hook_commands([sys.executable, script], guard=True)[0]
            self.assertEqual(subprocess.run(['/bin/sh', '-c', command]).returncode, 3)
            script.rename(script.with_name('tasindi.py'))
            done = subprocess.run(['/bin/sh', '-c', command], capture_output=True)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))

    def test_hook_paths_reads_the_old_and_the_new_form(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-yol-') as temp:
            vault, state = Path(temp).resolve() / 'kasa', Path(temp).resolve() / 'state'
            hook = vault / '.claude/scripts/beyin_v3_hook.py'
            hook.parent.mkdir(parents=True)
            hook.write_text('', encoding='utf-8')
            settings = vault / '.claude/settings.local.json'

            def report(owner):
                argv = [sys.executable, str(owner / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(owner), '--state', str(state)]
                found = []
                for command in (shlex.join(argv), cli._hook_commands(argv)[0], cli._hook_commands(argv)[1]):
                    settings.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}),
                                        encoding='utf-8')
                    result = cli.hook_paths(vault, state)
                    found.append((result['status'], result['checked'], sorted(row['reason'] for row in result.get('stale', []))))
                return found

            self.assertEqual(report(vault), [('ok', 1, [])] * 3)
            self.assertEqual(report(vault.with_name('eski')), [('stale', 1, ['hook_script_missing', 'other_vault'])] * 3)

class SyncMessageTest(InstalledCase):
    BROKEN = {'Notlar/sayi.md': '---\nvisibility: gizli\n---\nBir.\n', 'Notlar/acik.md': '---\nbaslik: x\n',
              'Notlar/ic.md': '---\nmeta:\n  visibility: private\n---\nX.\n', 'Notlar/bozuk.md': '---\n{"id": }\n---\nX.\n'}

    def test_the_first_line_counts_the_notes_that_stayed_out_and_names_them(self):
        for name, text in self.BROKEN.items():
            self.note(name, text)
        self.note('Notlar/Adsız.md', 'Bir.\n')
        self.note('Notlar/Adsız 2.md', 'İki.\n')
        lines = self.beyin('sync', '--human').splitlines()
        self.assertIn('4 not', lines[0])
        for name in self.BROKEN:
            self.assertTrue(any(name in row for row in lines[1:5]), name)
        self.assertIn('beyin.py sync', lines[5])

    def test_a_clean_sync_counts_notes_and_flags_an_unreadable_date(self):
        self.assertIn(f"{self.data('sync')['indexed']} not", self.beyin('sync', '--human', process=True))
        self.note('tasks/fatura.md', '---\nid: fatura\nkind: task\nstatus: active\nowner: ben\ndue_at: yarin\n---\nÖde.\n')
        warning = self.beyin('sync', '--human').splitlines()[0]
        self.assertRegex(warning, r'tasks/fatura.md.*due_at.*31\.12\.2026')

    def test_more_than_five_notes_are_counted_not_listed(self):
        for number in range(7):
            self.note(f'Notlar/n{number}.md', '---\nbaslik: x\n')
        text = self.beyin('sync', '--human')
        self.assertTrue(text.startswith('7 not okunamadı'))
        self.assertEqual(text.count('  - Notlar/n'), 5)
        self.assertIn('+2 not daha', text)

    def test_a_shared_id_names_every_file_once(self):
        for name in ('Teklif', 'Teklif kopyası'):
            self.note(f'Görevler/{name}.md', '---\nid: teklif\n---\nBir.\n')
        text = self.beyin('sync', '--human')
        self.assertIn('2 not okunamadı; aranmaz ve hatırlanmaz', text)
        self.assertIn('birinin id satırını silin ya da değiştirin', text)
        for fragment in ('Teklif.md', 'Teklif kopyası.md', 'id: teklif'):
            self.assertEqual(text.count(fragment), 1, text)

    def test_privacy_warnings_are_turkish_and_a_send_only_mark_is_explained(self):
        for name, fields in zip('abcdefg', ('görünürlük: gizli', 'private: true', 'tags: [private]',
                                            'Visibility: Private', 'Remote_Allowed: false', 'sensitivity: sensitive',
                                            'remote_allowed: false\nvisibility: private')):
            self.note(f'Notlar/{name}.md', f'---\n{fields}\n---\n{name}.\n')
        text = self.beyin('sync', '--human')
        self.assertRegex(text, 'Notlar/a.md.*görünürlük.*gizlemiyor.*visibility: private')
        for english in ('does not', 'treating', 'non-standard', 'instead', 'spelling'):
            self.assertNotIn(english, text)
        line = next(line for line in text.splitlines() if line.startswith('Uzak gönderim (bilgi): '))
        self.assertRegex(line, '2 notta.*Notlar/e.md.*Notlar/f.md')
        doctor = self.beyin('doctor', '--human')
        # The mark also closes the web bridge and dream research: someone told "only Jev" may delete it.
        for text in (line, doctor):
            self.assertRegex(text, r'Jev.*web köprüsü.*saklar.*Claude.*Codex.*notu yine görür')
            self.assertNotIn('yalnız Jev', text)
        self.assertIn('Uzak gönderim (bilgi): 2 notta', doctor)
        self.assertNotIn('Notlar/e.md', doctor)

class PrivacyMessageTest(unittest.TestCase):
    def test_every_privacy_warning_of_the_engine_has_a_turkish_text(self):
        headers = ({'private': True}, {'tags': ['private/x']}, {'Visibility': 'private', 'visibility': 'public'},
                   {'Visibility': 'private', 'visibility': 'private'}, {'visibility': 'Private'}, {'Sensitivity': 'public'})
        reasons = [reason for header in headers for reason in engine.normalize_privacy_metadata(header)[1]]
        reasons += engine.normalize_trust_metadata({'Trust': 'untrusted'})[1]
        self.assertEqual(len(reasons), len(headers) + 1)
        for reason in reasons:
            self.assertNotEqual(entry._human_texts().privacy_reason_text(reason), reason, reason)

    def test_a_privacy_line_in_the_wrong_place_is_explained(self):
        for where, label in [('line 3', '3. satır'), ('a field', 'bir alan')]:
            reason = f'unsupported YAML metadata: {where} may mean that this note is private'
            self.assertRegex(entry._human_texts().unreadable_note_reason(reason), label + '.*gizlemek')
        for reason in ('the header starts below an empty line, so it does not keep this note private - delete the empty lines',
                       "a visibility line outside the header does not keep this note private - write 'visibility: private'"):
            self.assertIn('için notu gizlemiyor', entry._human_texts().privacy_reason_text(reason), reason)

class DoctorMessageTest(InstalledCase):
    def test_manual_profile_does_not_promise_a_skill_sync_on_session_start(self):
        self.beyin('ayarlar', '--profile', 'manual')
        self.note('.agents/skills/kahve/SKILL.md', 'Öğütme ayarı.\n')
        line = next(line for line in self.beyin('doktor', '--human').splitlines() if 'kahve' in line)
        self.assertIn('beyin.py skill-sync', line)
        self.assertNotIn('bir sonraki oturum', line)

    def test_before_the_first_sync_the_notes_are_not_called_fine(self):
        lines = self.beyin('doctor', '--human').splitlines()
        self.assertRegex(lines[0], r'henüz okunmadı.*beyin\.py sync')
        self.assertRegex(lines[1], r'/hooks.*Settings > Hooks')
        report = self.data('doctor')
        self.assertFalse(report['first_sync_done'])
        self.assertEqual((report['privacy']['private_notes'], report['privacy']['remote_only_notes']), (None, None))
        for text in ('blob/main/docs/v3/BACKUP.md', 'Finans, Müşteriler'):
            self.assertIn(text, '\n'.join(lines))
        self.assertNotIn('Özel: 0 not', '\n'.join(lines))

        self.beyin('sync')
        self.assertIs(self.data('doctor')['first_sync_done'], True)
        self.assertIn('İlk adım', self.beyin('doctor', '--human'))
        done = self.state / 'hook-done'
        done.mkdir(exist_ok=True)
        (done / ('a' * 64 + '.json')).write_text(json.dumps(dict(harness='claude', event='SessionStart', at=1)), encoding='utf-8')
        human = self.beyin('doctor', '--human')
        self.assertIn('Her şey yolunda', human)
        self.assertNotIn('ilk oturumu açmak', human)
        self.assertNotIn('İlk adım', human)

        (self.state / 'memory.sqlite3').write_bytes(b'not a database ' * 400)
        report = self.data('doctor')
        self.assertEqual((report['acknowledged_events'], report['first_sync_done']), (0, None))
        human = self.beyin('doctor', '--human')
        self.assertIn('memory.sqlite3', human)
        for misleading in ('İlk adım', 'henüz okunmadı', 'Özel: 0 not'):
            self.assertNotIn(misleading, human)

    def test_a_folder_that_cannot_be_written_promises_no_search_before_the_first_sync(self):
        for first_sync, promised in ((True, True), (False, False), (None, False)):
            with self.subTest(first_sync_done=first_sync):
                first = entry._human_texts().doctor_opening_lines({'state_writable': False, 'first_sync_done': first_sync}, 0, PY)[0]
                self.assertEqual('son okunan notlarla' in first, promised)
                self.assertIn('sync ve kayıt burada çalışmaz', first)

    def test_a_note_only_an_edit_can_fix_is_not_sent_back_to_sync(self):
        self.note('Notlar/acik.md', '---\nbaslik: x\n')
        self.beyin('sync')
        human = self.beyin('doctor', '--human')
        self.assertNotIn('durumu düzeltmek için', human)
        self.assertRegex(human, 'notu düzeltin.*beyin.py sync')
        self.assertIn('İlk adım: ', '\n'.join(human.splitlines()[:2]))

    def test_privacy_counts_come_from_the_newer_of_the_hook_and_the_manual_sync(self):
        health = self.state / 'hook-health.json'

        def hook(at, count):
            health.write_text(json.dumps({'at': at, 'sync': {'status': 'succeeded', 'conflicts': [], 'warnings': [
                {'source': 'x.md', 'kind': 'privacy_frontmatter', 'reason': 'r'}] * count}}), encoding='utf-8')
            os.utime(health, (at, at))

        hook(1000, 0)
        self.note('Notlar/a.md', '---\nis_private: true\n---\nA.\n')
        self.note('Notlar/b.md', '---\nprivate: true\n---\nB.\n')
        self.beyin('sync')
        self.assertEqual(self.data('doctor')['sync_privacy'],
                         {'privacy_frontmatter_count': 2, 'privacy_open_count': 1, 'source': 'cli'})
        human = self.beyin('doctor', '--human')
        self.assertRegex(human, r'(?s)Gizlilik yazımı.*1 not.*Gizlilik uyarısı.*1 not')
        hook(4000000000, 3)
        self.assertEqual(self.data('doctor')['sync_privacy'],
                         {'privacy_frontmatter_count': 3, 'privacy_open_count': 0, 'source': 'hook'})

class RenderMessageTest(unittest.TestCase):
    def test_bad_headers_keep_the_line_number_and_the_fix(self):
        for reason, expected in [('line 4; put the value in double quotes', '4. satır.*çift tırnak'),
                                 ('line 2; write one value as text', '2. satır.*tek bir metin'),
                                 ('line 4 repeats the field of line 2', 'iki kez.*4. satır'),
                                 ('line 4; unknown syntax', 'desteklenmeyen.*YAML')]:
            self.assertRegex(entry._human_texts().unreadable_note_reason('unsupported YAML metadata: ' + reason), expected)

    def test_a_note_beyin_wrote_with_that_mark_is_not_reported(self):
        records = [{'source': 'a.md', 'remote_allowed': False, 'chat_trace': 1}, {'source': 'H/b.md', 'remote_allowed': False},
                   {'source': 'c.md', 'remote_allowed': False, 'workspace_homepage': True}, {'source': 'd.md', 'sensitivity': 'internal'}]
        self.assertEqual(cli.privacy_records(records, 'H'), (0, []))
        self.assertEqual(cli.privacy_records(records, None), (0, ['H/b.md']))

    def test_sync_is_offered_where_it_can_help(self):
        def lines(reason, source='a.md'):
            return entry._human_texts().unreadable_notes_lines({'sync_warnings': {'count': 1, 'warnings': [{'source': source, 'reason': reason}]}})
        self.assertIn('Yeniden denemek için: ' + PY + ' beyin.py sync', lines('source changed while scanning')[-1])
        self.assertIn('Önce notu düzeltin', lines('record id required')[-1])
        self.assertIn('tırnak içine alın', lines('record id required')[1])
        unnamed = lines('invalid visibility', source=None)
        self.assertRegex(' '.join(unnamed), r'\?.*beyin.py sync.*beyin.py doctor')

    def test_a_conflict_points_to_the_command_that_names_the_files(self):
        human = entry.human_result({'status': 'needs_attention', 'sync_status': 'conflict'}, 'doctor')
        self.assertIn(PY + ' beyin.py sync', human)
        self.assertNotIn('durumu düzeltmek için', human)

    def test_a_removal_that_took_kapi_along_says_so(self):
        text = entry.human_result({'status': 'uninstalled', 'kapi': {
            'hooks': ['claude'], 'skills': 1, 'links': [], 'kept': ['/h/.codex/hooks.json']}}, 'rollback')
        self.assertIn('Kapı da istemcilerden kaldırıldı.', text)
        self.assertIn('/h/.codex/hooks.json', text)

class UpdateMessageTest(unittest.TestCase):
    NOTES = 'https://github.com/avenoxai/avenoxbeyin/releases/tag/v3.34.0'

    def test_an_update_links_its_notes_and_names_a_privacy_fix_first(self):
        result = {'status': 'updated', 'from_version': '3.33.0', 'version': '3.34.0', 'after_update_steps': [
            {'id': 'refresh-yakala', 'text': 'Yakala dinleyicisini yenile.', 'command': 'beyin.py yakala kur'},
            {'id': 'privacy-remote-flags', 'text': 'Büyük harfle yazılmış işaretleri kontrol et.'}]}
        lines = entry.human_result(result, 'update').splitlines()
        self.assertEqual(lines[1], 'Gizlilik düzeltmesi: Büyük harfle yazılmış işaretleri kontrol et.')
        self.assertEqual(lines[2], 'Bu sürümde neler değişti: ' + self.NOTES)
        self.assertEqual(lines[3:], ['Güncelleme sonrası adımlar:', '  - Yakala dinleyicisini yenile. (beyin.py yakala kur)'])

    def test_the_available_message_has_the_link_and_a_command_that_runs(self):
        text = entry.human_result({'status': 'available', 'current_version': '3.33.0', 'version': '3.34.0'}, 'update')
        self.assertIn(self.NOTES, text)
        self.assertIn('Güncellemek için: ' + PY + ' beyin.py update', text)
        self.assertNotIn(' python beyin.py', text)

    def test_a_repair_at_the_same_version_says_what_it_did(self):
        result = {'status': 'updated', 'from_version': '3.34.0', 'version': '3.34.0',
                  'rebound': {'from': '/a/Eski', 'to': '/a/Yeni', 'backup': '/s/yedek.sqlite3'},
                  'launcher': {'status': 'needs_attention', 'message': 'beyin komutu yenilenemedi'},
                  'restored_changed': {'folder': '/s/changed-files/1', 'files': ['AGENTS.md'], 'put_back': ['beyin.py']}}
        text = entry.human_result(result, 'update')
        self.assertNotIn('3.34.0 -> 3.34.0', text)
        for part in ('Kayıtlar bu klasöre bağlandı: /a/Eski -> /a/Yeni', 'beyin komutu yenilenemedi', 'Kurulumdaki haline döndü: AGENTS.md',
                     'Sizin değiştirdiğiniz hali duruyor: /s/changed-files/1', 'Silinmisti, geri kondu: beyin.py'):
            self.assertIn(part, text)

    def test_a_preview_names_what_the_two_repair_options_will_do(self):
        text = entry.human_result({'status': 'plan', 'current_version': '3.34.0', 'version': '3.34.0', 'files': {},
                                   'rebind': {'from': '/a/Eski', 'to': '/a/Yeni'}, 'restore_changed': ['AGENTS.md'],
                                   'restored_deleted': ['beyin.py']}, 'update')
        for part in ('Kayıtlar bu klasöre bağlanacak: /a/Eski -> /a/Yeni', 'Kurulumdaki haline dönecek: AGENTS.md. Sizin',
                     'Silinmiş, geri konacak: beyin.py'):
            self.assertIn(part, text)

    def test_an_address_outside_the_project_is_never_printed(self):
        self.assertEqual(entry.release_notes_url({'version': '3.34.0', 'release_url': 'https://example.invalid/x'}), self.NOTES)
        self.assertTrue(entry.release_notes_url({'version': 'x'}).endswith('/releases/latest'))

class SkillSyncMessageTest(InstalledCase):
    def test_replaced_copies_their_source_and_the_backup_are_named(self):
        self.beyin('skill-sync')
        edited = self.vault / '.kiro/skills/beyin/SKILL.md'
        edited.write_text(edited.read_text(encoding='utf-8') + '\nBenim kuralım.\n', encoding='utf-8', newline='\n')
        before = (self.vault / '.agents/skills/beyin/SKILL.md').read_bytes()
        result = self.data('skill-sync')
        rows = {row['copy']: row for row in result['overwritten']}
        self.assertIn('.agents/skills/beyin', rows)
        for row in rows.values():
            self.assertEqual((row['skill'], row['source']), ('beyin', '.kiro/skills/beyin'))
            self.assertEqual((self.vault / row['backup'] / 'SKILL.md').read_bytes(), before)
        human = entry.human_result(result, 'skill-sync')
        self.assertRegex(human, r'Üzerine yazıldı.*\.agents/skills/beyin.*\.kiro/skills/beyin.*\.agents/\.skill-backups/')
        self.assertNotIn('overwritten', self.data('skill-sync'))  # nothing left to replace

    def test_a_skill_that_was_not_synced_is_named(self):
        self.beyin('skill-sync')
        for root in ('.agents', '.claude'):
            path = self.vault / root / 'skills/veri-cek/SKILL.md'
            path.write_text(path.read_text(encoding='utf-8') + root, encoding='utf-8', newline='\n')
        human = self.beyin('skill-sync', '--human')
        self.assertIn('Eşitlenmedi: veri-cek.', human)
        self.assertIn('.claude/skills/veri-cek', human)
        self.assertNotIn('tamamlandi', human)

    def test_parts_names_what_lives_outside_the_vault(self):
        last = self.beyin('parts', '--human').splitlines()[-1]
        for command in ('kapi kaldir', 'yakala kaldir', 'launcher uninstall', 'bridge --harness claude --uninstall'):
            self.assertIn(PY + ' beyin.py ' + command, last)

class HelpTest(InstalledCase):
    def test_help_is_a_short_turkish_list_and_the_full_one_stays_reachable(self):
        for args in (('--help',), ('-h',), ('yardım',), ('--vault', self.vault, '--help'), ('--human', '--help')):
            text = self.beyin(*args)
            self.assertIn('--help --tum', text)
            self.assertLess(len(text.splitlines()), 22)
            self.assertNotIn('homepage-create', text)
        for command in ('ara', 'bugün', 'doktor', 'güncelle', 'rollback', 'recover', 'kaldir'):
            self.assertIn(f'{PY} beyin.py {command}', text)
        self.assertIn('homepage-create', self.beyin('--help', '--tum'))
        self.assertIn('--package', self.beyin('update', '--help'))
        self.assertRegex(' '.join(self.beyin('bugün', '--help').split()), 'yerel.*JSON.*son 7 UTC')

    def test_a_mistyped_command_gets_the_closest_one_and_exit_2(self):
        for typed, meant in (('serach', 'ara'), ('docter', 'doktor'), ('eşitlee', 'eşitle'), ('onar', 'doktor'), ('rolback', 'rollback'), ('receit', 'receipt')):
            with self.subTest(typed=typed):
                done = self.run_beyin(typed, process=typed == 'eşitlee')
                text = done.stderr.decode('utf-8')
                self.assertEqual((done.returncode, done.stdout), (2, b''))
                self.assertIn(f'{PY} beyin.py {meant}', text)
                self.assertNotIn('homepage-create', text)
        self.assertIn('beyin.py homepage-create', self.run_beyin('homepage-creat').stderr.decode('utf-8').splitlines()[0])
        self.assertNotIn('demek istediniz', self.beyin('qqqqqq', code=2))

    def test_the_turkish_names_run_the_same_commands(self):
        for typed, command in (('ara', 'context'), ('eşitle', 'sync'), ('esitle', 'sync'), ('es\u0327itle', 'sync'),
                               ('DOKTOR', 'doctor'), ('ayarlar', 'preferences'), ('güncelle', 'update')):
            self.assertEqual(self.beyin(typed, '--help'), self.beyin(command, '--help'), typed)
        for prefix in (['--state', 'ara'], ['--']):
            self.assertEqual(entry._with_command_name([*prefix, 'ara', 'bugün'], 'ara', True), [*prefix, 'context', 'bugün'])
        self.assertIn('kahve', self.beyin('ara', 'kahve', process=True).lower())

    def test_bugun_is_the_local_day_also_through_a_pipe(self):
        before = date.today().isoformat()
        result = json.loads(self.beyin('bugün', '--json', process=True))
        self.assertIn(result['from'], (before, date.today().isoformat()))
        self.assertEqual((result['through'], result['timezone']), (result['from'], 'local'))
        self.assertEqual(self.data('bugün', '--limit', '5', '--json')['timezone'], 'local')
        self.assertEqual(self.data('bugün', '--days', '3', '--json')['timezone'], 'UTC')
        self.assertIn('Bugün yapılanlar', self.beyin('bugun', '--human'))
        self.assertEqual(self.data('recap', '--json')['timezone'], 'UTC')  # recap itself is as before

    def test_the_json_forms_keep_their_contract(self):
        self.assertIn('serach', self.data('--json', 'serach', code=2)['message'])
        self.assertIn('usage:', self.beyin('--json', '--help'))

    def test_the_removal_words_print_the_steps_and_remove_nothing(self):
        for word in ('kaldir', 'kaldır', 'uninstall'):
            with self.subTest(word=word):
                text = self.beyin(word)
                self.assertIn('hiçbir şeyi kaldırmaz', text)
                self.assertRegex(text, r'install_v3\.py --vault .*Beynim.* --state .*state.* --uninstall')
                self.assertLess(text.index('kapi kaldir'), text.index('install_v3.py'))
                self.assertIn('içinde notlarınızın bir kopyası olabilir: ' + str(self.state), text)
        self.assertIn('--uninstall', self.data('kaldir', '--json')['message'])
        self.assertTrue((self.vault / 'beyin.py').is_file())

        line = next(line for line in text.splitlines() if 'install_v3.py' in line)
        arguments = line.split('install_v3.py ', 1)[1]
        arguments = shlex.split(arguments.replace('\\', '\\\\') if os.name == 'nt' else arguments)
        done = run_python(ROOT / 'scripts/install_v3.py', arguments, ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertTrue((self.vault / 'Notlar/kahve.md').is_file())

class RollbackMessageTest(InstalledCase):
    def test_a_rollback_of_the_first_install_says_it_removes_beyin(self):
        done = self.run_beyin('rollback', process=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        notice = done.stderr.decode('utf-8')
        self.assertIn("Beyin'i bu klasörden kaldırır", notice)
        self.assertIn('Notlarınız silinmez', notice)
        self.assertIn(entry.INSTALL_URL, notice)
        result = json.loads(done.stdout)
        self.assertEqual((result['status'], result['reinstall'], result['state_folder']),
                         ('uninstalled', entry.INSTALL_URL, str(self.state)))
        for text in (notice, entry.human_result(result, 'rollback')):  # before the removal and after it
            self.assertIn('içinde notlarınızın bir kopyası olabilir: ' + str(self.state), text)
        self.assertTrue(self.state.is_dir())

    def test_json_mode_keeps_stderr_empty(self):
        done = self.run_beyin('rollback', '--json', process=True)
        self.assertEqual((done.returncode, done.stderr), (0, b''))

    def test_a_person_in_a_terminal_is_asked_first(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        for answer, goes_on in (('', False), ('h', False), ('E', True), ('evet', True), (EOFError, False), (KeyboardInterrupt, False)):
            with self.subTest(answer=answer), patch.object(sys, 'stdin', Terminal()), \
                    patch('builtins.input', side_effect=[answer]), contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertIs(entry._confirm_removal(True, self.state), goes_on)
                self.assertEqual('hiçbir şey değişmedi' in said.getvalue(), not goes_on)

    def test_a_rollback_to_an_earlier_release_asks_nothing(self):
        record = self.state / 'last-update.json'
        for direction, old, new, removes in (('update', 'My4zMy4w', 'x', False), ('update', None, 'x', True),
                                             ('rollback', 'x', None, True), ('rollback', 'x', 'y', False)):
            record.write_text(json.dumps({'direction': direction, 'operations': [
                {'name': '.beyin-version', 'old': old, 'new': new}]}), encoding='utf-8')
            self.assertIs(entry.rollback_removes_beyin(self.state), removes, (direction, old, new))
            record.write_bytes(b'\xef\xbb\xbf' + record.read_bytes())  # the rollback itself reads it with a BOM too
            self.assertIs(entry.rollback_removes_beyin(self.state), removes, 'BOM')
        record.write_text('{', encoding='utf-8')
        self.assertFalse(entry.rollback_removes_beyin(self.state))

@unittest.skipIf(ROOTED, 'POSIX permissions and a non-root user')
class SandboxMessageTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.beyin('sync')
        self.database = self.state / 'memory.sqlite3'
        self.database.chmod(0o400)
        self.addCleanup(self.database.chmod, 0o600)

    def test_context_answers_from_the_index_it_has_and_says_so(self):
        result = self.data('context', 'kahve tarifi')
        self.assertEqual([row['source'] for row in result['records']], ['Notlar/kahve.md'])
        self.assertEqual(result['source_sync'], {'status': 'skipped', 'reason': 'state_not_writable'})
        self.assertIn('son okunan notlarla', result['hint'])
        human = self.beyin('context', 'kahve tarifi', '--human')
        self.assertIn('Kahve tarifi', human)
        self.assertIn(result['hint'], human)

    def test_doctor_reports_the_folder_before_any_verdict(self):
        self.assertIs(self.data('doctor')['state_writable'], False)
        lines = self.beyin('doctor', '--human').splitlines()
        self.assertTrue(lines[0].startswith("Bu ortamda Beyin'in kayıt klasörüne yazılamıyor"), lines[0])
        self.assertNotIn('Her şey yolunda', '\n'.join(lines))
        self.database.chmod(0o600)
        self.assertIs(self.data('doctor')['state_writable'], True)

    def test_every_command_that_may_not_write_the_state_says_why(self):
        for args in (('recap',), ('journey',), ('history', 'x'), ('sync',)):
            self.assertEqual(self.data(*args, code=1)['hint'], cli.STATE_WRITE_REFUSED_HINT, args)

    def test_missing_index_in_locked_folder(self):
        locked = self.root / 'kilitli'
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        for args in (('preferences', '--parallel-sessions', 'on'), ('recover',), ('context', 'kahve')):
            with self.subTest(args=args):
                error = self.data('--state', locked / 'state', *args, code=1)
                self.assertEqual(error['hint'], cli.STATE_WRITE_REFUSED_HINT)
                if args[0] == 'context':
                    self.assertEqual(error['error'], 'PermissionError')

class InboxFileErrorsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.inbox = self.vault / 'inbox'
        self.inbox.mkdir(parents=True)
        self.state.mkdir()
        self.good = self.inbox / 'readable.md'
        self.good.write_text('# Readable capture\n', encoding='utf-8')
        self.blocked = self.inbox / 'blocked.md'
        self.blocked.write_text('---\ntur: yakala\ndurum: islendi\ncreated: 2020-01-01\n---\n# Processed\n',
                                encoding='utf-8')

    def assert_incomplete(self):
        report = hygiene.inbox_report(self.vault, state=self.state)
        row = report['folders'][0]
        self.assertEqual(row['notes'], 1, row)
        self.assertEqual(row.get('error'), 'PermissionError', row)
        self.assertTrue(report['attention'])
        summary = triage.scan_inbox(self.vault, self.good.stat().st_mtime, self.state)
        self.assertEqual(summary.get('status'), 'partial', summary)
        self.assertEqual(summary['count'], 1)
        human = triage.format_human({'inbox': summary})
        self.assertIn('Taranabilen bekleyen kaynak: 1 (eksik tarama)', human)
        self.assertNotIn('PRIVATE-CANARY', json.dumps(report) + json.dumps(summary) + human)

    def test_open_or_read_failure_never_guesses_pending_state_from_mtime(self):
        original = Path.open
        before = self.blocked.read_bytes()

        class FailedStream:
            def read(self, *args):
                raise PermissionError('PRIVATE-CANARY')

        def open_file(path, *args, **kwargs):
            if path.resolve() != self.blocked:
                return original(path, *args, **kwargs)
            if fail_open:
                raise PermissionError('PRIVATE-CANARY')
            return contextlib.nullcontext(FailedStream())

        for fail_open in (True, False):
            with self.subTest(open=fail_open), patch.object(Path, 'open', open_file):
                self.assert_incomplete()
            self.assertEqual(self.blocked.read_bytes(), before)

    def test_only_the_pending_card_counts_and_a_bad_date_uses_mtime(self):
        (self.inbox / 'Inbox.md').write_bytes(b'# Inbox index')
        self.good.write_text('---\ncreated: not-a-date\n---\n# Readable capture\n', encoding='utf-8')
        with patch.object(hygiene, 'read_head', wraps=hygiene.read_head) as read:
            report = hygiene.inbox_report(self.vault, state=self.state, now=self.good.stat().st_mtime)
        self.assertNotIn('Inbox.md', [call.args[0].name for call in read.call_args_list])
        self.assertEqual((report['folders'][0]['notes'], report['folders'][0]['oldest_days']), (1, 0))
        self.assertNotIn('error', report['folders'][0])
        self.assertFalse(report['attention'])

class InstalledInboxFileErrorsTest(InstalledCase):
    @unittest.skipIf(os.name == 'nt', 'POSIX file permissions required')
    def test_permission_loss_is_partial_in_cli_and_recovers_without_writes(self):
        vault, state, cli = self.vault, self.state, self.beyin
        cli('preferences', '--inbox-report', 'on')
        cli('doctor')
        inbox = vault / 'inbox'
        inbox.mkdir(exist_ok=True)
        (inbox / 'readable.md').write_text('# Waiting\n', encoding='utf-8')
        blocked = inbox / 'blocked.md'
        for front, restored_count in (('tur: yakala\ndurum: islendi\n', 1), ('', 2)):
            with self.subTest(processed=bool(front)):
                blocked.write_text('---\n' + front + 'created: 2020-01-01\n---\n# PRIVATE-CANARY\n',
                                   encoding='utf-8')
                before_vault, before_state = snapshot(vault), snapshot(state)
                before_times = {p: p.stat().st_mtime_ns for p in vault.rglob('*.md')}
                blocked.chmod(0)
                try:
                    if os.access(blocked, os.R_OK):
                        self.skipTest('current user bypasses file permissions')
                    for flags in ((), ('--json',)):
                        report = json.loads(cli('triage', *flags))['inbox']
                        self.assertEqual(report.get('status'), 'partial', report)
                        self.assertEqual((report['count'], report['folders'][0]['error']), (1, 'PermissionError'))
                        self.assertNotIn('PRIVATE-CANARY', json.dumps(report))
                    self.assertIn('Taranabilen bekleyen kaynak: 1 (eksik tarama)', cli('triage', '--human'))
                    doctor = json.loads(cli('doctor'))['inbox']
                    self.assertEqual(doctor['folders'][0]['notes'], 1)
                    self.assertEqual(doctor['folders'][0]['error'], 'PermissionError')
                    self.assertTrue(doctor['attention'])
                    self.assertIn('inbox (okunamadı: PermissionError)', cli('doctor', '--human'))
                finally:
                    blocked.chmod(0o600)
                self.assertEqual(snapshot(vault), before_vault)
                self.assertEqual(snapshot(state), before_state)
                self.assertEqual({p: p.stat().st_mtime_ns for p in before_times}, before_times)
                recovered = json.loads(cli('triage'))['inbox']
                self.assertEqual(recovered['count'], restored_count)
                self.assertNotIn('status', recovered)

if __name__ == '__main__':
    unittest.main()
