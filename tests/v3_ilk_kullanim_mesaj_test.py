"""What doctor, sync, search, update and help say to a person who has just started.

Each case was reported by someone who tried 3.33.0 for the first time and got a message that was
wrong, silent or led nowhere. Synthetic notes, a private HOME and no network.
"""
import argparse
import contextlib
from datetime import date
import importlib.util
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

from v3_package_helpers import install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
PY = 'py -3' if sys.platform == 'win32' else 'python3'
ROOTED = os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = load('ilk_kullanim_entry', ROOT / 'scripts/beyin_entry.py')
cli = load('ilk_kullanim_cli', ROOT / 'scripts/beyin_v3.py')


class InstalledCase(unittest.TestCase):
    """One installed vault with ordinary notes and two folders the built-in privacy filter holds."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-ilk-kullanim-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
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

    def run_beyin(self, *args, vault=None):
        vault = vault or self.vault
        return run_python(vault / 'beyin.py', args, vault, self.env)

    def beyin(self, *args, code=0, vault=None):
        done = self.run_beyin(*args, vault=vault)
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

    def test_a_search_that_finds_something_or_a_public_one_says_nothing_about_them(self):
        found = self.data('context', 'kahve tarifi')
        self.assertTrue(found['records'])
        public = self.data('context', 'Selin sözleşme', '--audience', 'public')
        for result in (found, public):
            self.assertNotIn('unsearched_folders', result)
            self.assertNotIn('Müşteriler', json.dumps(result, ensure_ascii=False))

    def test_a_vault_without_such_folders_keeps_its_answer(self):
        for name in ('Müşteriler', 'Finans'):
            (self.vault / name).rename(self.vault / ('Alan ' + name[:1]))
        found = self.data('context', 'zürafa')
        self.assertEqual(found['records'], [])
        self.assertNotIn('unsearched_folders', found)
        self.assertNotIn('hint', found)

    def test_doctor_counts_private_notes_and_says_what_the_folders_mean(self):
        self.note('Notlar/gunluk.md', '---\nvisibility: private\n---\nÖzel.\n')
        self.beyin('sync')
        human = self.beyin('doctor', '--human')
        line = next(line for line in human.splitlines() if line.startswith('Özel: '))
        self.assertTrue(line.startswith('Özel: 1 not, aranmayan klasörler: Finans, Müşteriler (bilgi).'), line)
        self.assertIn('aranmaz ve hatırlanmaz', line)
        self.assertNotIn('hijyen taramaları', human)
        self.assertNotIn('gunluk', human)
        self.assertEqual(self.data('doctor')['privacy'],
                         {'private_notes': 1, 'remote_only_notes': 0, 'unsearched_folders': ['Finans', 'Müşteriler'],
                          'unsearched_subfolder_count': 0})

    def test_the_include_option_does_not_claim_to_open_a_filtered_folder(self):
        result = self.data('preferences', '--index-include-dir', 'Müşteriler')
        self.assertEqual((result['status'], result['index_include_blocked']), ('current', ['Müşteriler']))
        self.assertFalse((self.state / 'index.json').exists())
        human = self.beyin('preferences', '--index-include-dir', 'Müşteriler', '--human')
        self.assertIn('yerleşik gizlilik süzgecinde: Müşteriler. Bu seçenek onu aramaya açamaz', human.splitlines()[0])
        self.assertNotIn('kaydedildi', human)
        # Taken off the user's own list it is saved, and still said to stay closed.
        self.beyin('preferences', '--index-exclude-dir', 'Finans', '--index-exclude-dir', 'taslak')
        result = self.data('preferences', '--index-include-dir', 'Finans')
        self.assertEqual((result['status'], result['index_include_blocked']), ('saved', ['Finans']))
        self.assertEqual(result['index_exclusions']['excluded_dirs'], ['taslak'])
        # An ordinary name is saved as before.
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
        self.beyin('sync')
        hint = cli.moved_vault_hint(self.state, self.root / 'kopya')
        self.assertIn('Eski klasör hala duruyor', hint)
        self.assertNotIn('eski adını geri verin', hint)

    def test_before_the_first_sync_the_install_record_names_the_old_folder(self):
        self.assertFalse((self.state / 'memory.sqlite3').exists())
        self.assertIn(str(self.vault), cli.moved_vault_hint(self.state, self.root / 'x'))

    def test_update_hands_the_two_repair_options_to_the_updater(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(vault, state, package=None, check=False, **options):\n'
            '    return {"status": "noop", "version": "3.0.0", "options": options}\n', encoding='utf-8')
        cases = ((('--rebind-state',), {'rebind_state': True}), (('--restore-changed',), {'restore_changed': True}),
                 (('--plan', '--rebind-state', '--restore-changed'),
                  {'preview': True, 'rebind_state': True, 'restore_changed': True}), ((), {}))
        for flags, options in cases:
            with self.subTest(flags=flags):
                self.assertEqual(self.data('update', *flags)['options'], options)
        for args in (('update', '--check', '--rebind-state'), ('rollback', '--rebind-state'), ('recover', '--restore-changed')):
            with self.subTest(args=args):
                self.assertEqual(self.run_beyin(*args).returncode, 2)

    def test_the_updaters_own_moved_vault_error_gets_the_same_way_out(self):
        (self.vault / '.claude/scripts/beyin_v3_update.py').write_text(
            'def update(*args, **options):\n    raise ValueError("runtime belongs to another vault")\n', encoding='utf-8')
        self.assertIn('--rebind-state', self.data('update', code=1)['hint'])


class HookGuardTest(unittest.TestCase):
    ARGV = ['/opt/py 3/bin/python3', "/tmp/Ali'nin Kasası/.claude/scripts/beyin_v3_hook.py", '--vault', "/tmp/Ali'nin Kasası",
            '--state', '/tmp/state', '--harness', 'claude']

    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_bridge
        self.bridge = beyin_v3_bridge

    @unittest.skipIf(os.name == 'nt', 'the POSIX form')
    def test_the_posix_command_has_the_guard_of_the_installer_and_the_bridge(self):
        posix, _ = cli._hook_commands(self.ARGV, guard=True)
        self.assertEqual(posix, 'test -f ' + shlex.quote(self.ARGV[1]) + ' && exec ' + shlex.join(self.ARGV) + ' ; exit 0')
        self.assertEqual(posix, self.bridge.shell_command(self.ARGV))
        self.assertEqual(self.bridge.hook_arguments(posix), self.ARGV)

    def test_the_windows_command_has_the_guard_of_the_bridge(self):
        import base64
        _, windows = cli._hook_commands(self.ARGV, guard=True)
        script = base64.b64decode(windows.rsplit(' ', 1)[1]).decode('utf-16le')
        quoted = "'/tmp/Ali''nin Kasası/.claude/scripts/beyin_v3_hook.py'"
        self.assertTrue(script.startswith('if (-not [IO.File]::Exists(' + quoted + ')) { exit 0 }; & '), script)
        self.assertTrue(script.endswith('; exit $LASTEXITCODE'))
        self.assertEqual(self.bridge.hook_arguments(windows), self.ARGV)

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
        self.assertEqual(lines[0], '4 not okunamadı; aranmaz ve hatırlanmaz:')
        for name in self.BROKEN:
            self.assertTrue(any(line.startswith('  - ' + name + ': ') for line in lines[1:5]), (name, lines))
        self.assertEqual(lines[5], 'Düzelttikten sonra çalıştırın: ' + PY + ' beyin.py sync')
        self.assertTrue(lines[6].startswith('Eşitleme bitti: '))
        self.assertNotIn('degraded', '\n'.join(lines))

    def test_a_clean_sync_says_how_many_notes_it_read(self):
        text = self.beyin('sync', '--human')
        self.assertEqual(text, f"Eşitleme bitti: {self.data('sync')['indexed']} not okundu.\n")

    def test_more_than_five_notes_are_counted_not_listed(self):
        for number in range(7):
            self.note(f'Notlar/n{number}.md', '---\nbaslik: x\n')
        text = self.beyin('sync', '--human')
        self.assertTrue(text.startswith('7 not okunamadı'))
        self.assertEqual(text.count('  - Notlar/n'), 5)
        self.assertIn('+2 not daha', text)

    def test_a_shared_id_names_every_file_once(self):
        reason = 'duplicate source id; every note that has it is out of the index'
        copies = ['Görevler/Teklif.md', 'Görevler/Teklif kopyası.md']
        shapes = (  # one conflict, or one warning per copy
            {'status': 'conflict', 'indexed': 3, 'warnings': [], 'conflicts': [{'id': 'teklif', 'reason': reason, 'sources': copies}]},
            {'status': 'degraded', 'indexed': 3, 'conflicts': [], 'warnings': [
                {'source': name, 'kind': 'duplicate_id', 'id': 'teklif', 'sources': copies, 'reason': reason} for name in copies]})
        for result in shapes:
            with self.subTest(status=result['status']):
                lines = entry.human_result(result, 'sync').splitlines()
                self.assertEqual(lines[0], '2 not okunamadı; aranmaz ve hatırlanmaz:')
                self.assertEqual(lines[1], '  - Görevler/Teklif.md ve Görevler/Teklif kopyası.md: aynı kimliği taşıyor '
                                           '(id: teklif); birinin id satırını silin ya da değiştirin')
                self.assertEqual(len(lines), 4, lines)

    def test_privacy_warnings_are_turkish_and_a_send_only_mark_is_explained(self):
        self.note('Notlar/a.md', '---\ngörünürlük: gizli\n---\nA.\n')
        self.note('Notlar/b.md', '---\nprivate: true\n---\nB.\n')
        self.note('Notlar/c.md', '---\ntags: [private]\n---\nC.\n')
        self.note('Notlar/d.md', '---\nVisibility: Private\n---\nD.\n')
        self.note('Notlar/e.md', '---\nRemote_Allowed: false\n---\nE.\n')
        self.note('Notlar/f.md', '---\nsensitivity: sensitive\n---\nF.\n')
        self.note('Notlar/g.md', '---\nremote_allowed: false\nvisibility: private\n---\nG.\n')
        text = self.beyin('sync', '--human')
        self.assertIn("Gizlilik uyarısı (Notlar/a.md): 'görünürlük' alanı bu notu gizlemiyor. Gizlemek için üst bilgiye "
                      'visibility: private yazın.', text)
        for english in ('does not', 'treating', 'non-standard', 'instead', 'spelling'):
            self.assertNotIn(english, text)
        line = next(line for line in text.splitlines() if line.startswith('Uzak gönderim (bilgi): '))
        self.assertIn('2 notta', line)
        self.assertIn('(Notlar/e.md, Notlar/f.md)', line)
        doctor = self.beyin('doctor', '--human')
        # The mark also closes the web bridge and dream research: someone told "only Jev" may delete it.
        for text in (line, doctor):
            self.assertIn('isteğe bağlı parçalardan (Jev, web köprüsü gibi) saklar', text)
            self.assertIn('AI istemcisi (Claude, Codex) notu yine görür', text)
            self.assertNotIn('yalnız Jev', text)
        self.assertIn('Uzak gönderim (bilgi): 2 notta', doctor)
        self.assertNotIn('Notlar/e.md', doctor)

    def test_every_privacy_warning_of_the_engine_has_a_turkish_text(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3 as engine
        headers = ({'private': True}, {'tags': ['private/x']}, {'Visibility': 'private', 'visibility': 'public'},
                   {'Visibility': 'private', 'visibility': 'private'}, {'visibility': 'Private'}, {'Sensitivity': 'public'})
        reasons = [reason for header in headers for reason in engine.normalize_privacy_metadata(header)[1]]
        reasons += engine.normalize_trust_metadata({'Trust': 'untrusted'})[1]
        self.assertEqual(len(reasons), len(headers) + 1)
        for reason in reasons:
            with self.subTest(reason=reason):
                self.assertNotEqual(entry.privacy_reason_text(reason), reason)
        self.assertEqual(entry.privacy_reason_text('a text of a later release'), 'a text of a later release')

    def test_a_refusal_that_names_its_line_keeps_the_line_and_the_fix(self):
        prefix = 'unsupported YAML metadata: '
        cases = (('line 4; put the value in double quotes, as in `name: "value"`', '4. satır: değeri çift tırnak içine alın'),
                 ("line 3 may mean that this note is private; write 'visibility: private' to hide it or 'visibility: internal' "
                  'to keep it in memory', '3. satır: notu gizlemek istediğinizi söylüyor olabilir'),
                 ("a field may mean that this note is private or untrusted; write 'visibility: private' to hide it or rename "
                  'the property', 'bir alan: notu gizlemek istediğinizi söylüyor olabilir'),
                 ('line 2; write one value as text, as in `id: "value"`', '2. satır: tek bir metin yazın'))
        for reason, text in cases:
            with self.subTest(reason=reason):
                self.assertTrue(entry.unreadable_note_reason(prefix + reason).startswith('üst bilgide ' + text))
        self.assertIn('desteklenmeyen', entry.unreadable_note_reason(prefix + 'line 4; a form of a later release'))
        self.assertIn('iki kez', entry.unreadable_note_reason(prefix + 'line 4 repeats the field of line 2; keep the right one'))

    def test_a_warning_about_an_indexed_task_is_not_counted_as_an_unread_note(self):
        result = {'status': 'succeeded', 'indexed': 2, 'conflicts': [], 'warnings': [
            {'source': 'Görevler/fatura.md', 'kind': 'task_date', 'reason': 'due_at is not a date'}]}
        self.assertEqual(entry.human_result(result, 'sync').splitlines(), [
            'Son tarihi okunamayan görev: Görevler/fatura.md. due_at alanını 2026-12-31 ya da 31.12.2026 gibi yazın.',
            'Eşitleme bitti: 2 not okundu.'])

    def test_a_privacy_line_in_the_wrong_place_is_explained(self):
        for reason in ('the header starts below an empty line, so it does not keep this note private - delete the empty lines',
                       "a visibility line outside the header does not keep this note private - write 'visibility: private'"):
            with self.subTest(reason=reason):
                self.assertIn('için notu gizlemiyor', entry.privacy_reason_text(reason))

    def test_a_note_beyin_wrote_with_that_mark_is_not_reported(self):
        records = [{'source': 'a.md', 'remote_allowed': False, 'chat_trace': 1}, {'source': 'H/b.md', 'remote_allowed': False},
                   {'source': 'c.md', 'remote_allowed': False, 'workspace_homepage': True}, {'source': 'd.md', 'sensitivity': 'internal'}]
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        self.assertEqual(cli.privacy_records(records, 'H'), (0, []))
        self.assertEqual(cli.privacy_records(records, None), (0, ['H/b.md']))


class DoctorMessageTest(InstalledCase):
    def test_manual_profile_does_not_promise_a_skill_sync_on_session_start(self):
        self.beyin('ayarlar', '--profile', 'manual')
        self.note('.agents/skills/kahve/SKILL.md', 'Öğütme ayarı.\n')
        line = next(line for line in self.beyin('doktor', '--human').splitlines() if 'kahve' in line)
        self.assertIn('beyin.py skill-sync', line)
        self.assertNotIn('bir sonraki oturum', line)

    def test_before_the_first_sync_the_notes_are_not_called_fine(self):
        lines = self.beyin('doctor', '--human').splitlines()
        self.assertEqual(lines[0], 'Notlarınız henüz okunmadı. Okumak için: ' + PY + ' beyin.py sync')
        self.assertIn('/hooks', lines[1])
        self.assertIn('Settings > Hooks', lines[1])
        report = self.data('doctor')
        self.assertIs(report['first_sync_done'], False)
        self.assertEqual((report['privacy']['private_notes'], report['privacy']['remote_only_notes']), (None, None))
        self.assertNotIn('Özel: 0 not', '\n'.join(lines))  # nothing was counted yet
        self.assertIn('Özel: aranmayan klasörler: Finans, Müşteriler', '\n'.join(lines))
        self.beyin('sync')
        lines = self.beyin('doctor', '--human').splitlines()
        self.assertEqual(lines[0], 'Her şey yolunda; sırada ilk oturumu açmak var.')
        self.assertTrue(lines[1].startswith('İlk adım: bu klasörü Claude Code ya da Codex ile açıp'), lines[1])
        self.assertIs(self.data('doctor')['first_sync_done'], True)

    def session(self):
        """One acknowledged client event, as the hook leaves it."""
        done = self.state / 'hook-done'
        done.mkdir(exist_ok=True)
        (done / ('a' * 64 + '.json')).write_text(json.dumps({'harness': 'claude', 'event': 'SessionStart', 'at': 1}), encoding='utf-8')

    def test_a_vault_that_had_a_session_is_simply_fine(self):
        self.beyin('sync')
        self.session()
        lines = self.beyin('doctor', '--human').splitlines()
        self.assertEqual(lines[0], 'Her şey yolunda; yapmanız gereken bir şey yok.')
        self.assertNotIn('İlk adım', '\n'.join(lines))

    def test_a_damaged_index_is_not_read_as_a_vault_nobody_opened(self):
        self.beyin('sync')
        self.session()
        (self.state / 'memory.sqlite3').write_bytes(b'not a database ' * 400)
        report = self.data('doctor')
        self.assertEqual((report['acknowledged_events'], report['first_sync_done']), (0, None))
        human = self.beyin('doctor', '--human')
        self.assertTrue(human.startswith('Bakmanız gereken '), human)
        self.assertNotIn('İlk adım', human)
        self.assertNotIn('henüz okunmadı', human)
        self.assertNotIn('Özel: 0 not', human)
        self.assertIn('memory.sqlite3', human)

    def test_a_folder_that_cannot_be_written_promises_no_search_before_the_first_sync(self):
        for first_sync, promised in ((True, True), (False, False), (None, False)):
            with self.subTest(first_sync_done=first_sync):
                first = entry.doctor_opening_lines({'state_writable': False, 'first_sync_done': first_sync}, 0, PY)[0]
                self.assertEqual('son okunan notlarla' in first, promised)
                self.assertIn('sync ve kayıt burada çalışmaz', first)

    def test_a_note_only_an_edit_can_fix_is_not_sent_back_to_sync(self):
        self.note('Notlar/acik.md', '---\nbaslik: x\n')
        self.beyin('sync')
        human = self.beyin('doctor', '--human')
        self.assertNotIn('durumu düzeltmek için', human)
        self.assertIn('Önce notu düzeltin, sonra çalıştırın: ' + PY + ' beyin.py sync', human)
        self.assertIn('İlk adım: ', '\n'.join(human.splitlines()[:2]))

    def test_sync_is_offered_where_it_can_help(self):
        def lines(reason, source='a.md'):
            return entry.unreadable_notes_lines({'sync_warnings': {'count': 1, 'warnings': [{'source': source, 'reason': reason}]}})
        self.assertIn('Yeniden denemek için: ' + PY + ' beyin.py sync', lines('source changed while scanning')[-1])
        self.assertIn('Önce notu düzeltin', lines('record id required')[-1])
        self.assertIn('tırnak içine alın (ör. id: "2024")', lines('record id required')[1])
        unnamed = lines('invalid visibility', source=None)
        self.assertIn('  - ?: ', unnamed[1])
        self.assertIn('önce ' + PY + ' beyin.py sync', unnamed[2])
        self.assertIn('sonra yeniden ' + PY + ' beyin.py doctor', unnamed[2])

    def test_a_conflict_points_to_the_command_that_names_the_files(self):
        human = entry.human_result({'status': 'needs_attention', 'sync_status': 'conflict'}, 'doctor')
        self.assertIn('Hangileri olduğunu ve ne yapacağınızı görmek için: ' + PY + ' beyin.py sync', human)
        self.assertNotIn('durumu düzeltmek için', human)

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
        self.assertIn('Gizlilik yazımı uyarısı: 1 notun', human)
        self.assertIn('Gizlilik uyarısı: 1 notta', human)
        hook(4000000000, 3)
        self.assertEqual(self.data('doctor')['sync_privacy'],
                         {'privacy_frontmatter_count': 3, 'privacy_open_count': 0, 'source': 'hook'})

    def test_no_human_line_points_to_a_docs_file_that_is_not_installed(self):
        human = self.beyin('doctor', '--human')
        self.assertIn('https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/BACKUP.md', human)
        source = (ROOT / 'scripts/beyin_entry.py').read_text(encoding='utf-8')
        bare = [line.strip() for line in source.splitlines()
                if re.search(r'(?<!blob/main/)docs/v3', line.partition('  # ')[0]) and not line.strip().startswith('#')]
        self.assertEqual(bare, [])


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

    def test_a_rebound_vault_is_not_called_an_update_to_the_same_version(self):
        text = entry.human_result({'status': 'updated', 'from_version': '3.34.0', 'version': '3.34.0',
                                   'rebound': {'from': '/a/Eski', 'to': '/a/Yeni', 'backup': '/s/yedek.sqlite3'}}, 'update')
        self.assertIn('Kayıtlar bu klasöre bağlandı: /a/Eski -> /a/Yeni', text)
        self.assertNotIn('3.34.0 -> 3.34.0', text)

    def test_the_launcher_note_of_a_rebind_is_shown(self):
        text = entry.human_result({'status': 'updated', 'from_version': '3.34.0', 'version': '3.34.0', 'launcher': {
            'status': 'needs_attention', 'message': 'beyin komutu yenilenemedi'}}, 'update')
        self.assertIn('beyin komutu yenilenemedi', text)

    def test_a_preview_names_what_the_two_repair_options_will_do(self):
        text = entry.human_result({'status': 'plan', 'current_version': '3.34.0', 'version': '3.34.0', 'files': {},
                                   'rebind': {'from': '/a/Eski', 'to': '/a/Yeni'}, 'restore_changed': ['AGENTS.md'],
                                   'restored_deleted': ['beyin.py']}, 'update')
        for part in ('Kayıtlar bu klasöre bağlanacak: /a/Eski -> /a/Yeni', 'Kurulumdaki haline dönecek: AGENTS.md. Sizin',
                     'Silinmiş, geri konacak: beyin.py'):
            self.assertIn(part, text)

    def test_restored_files_name_where_the_users_version_is(self):
        text = entry.human_result({'status': 'updated', 'from_version': '3.34.0', 'version': '3.34.0', 'restored_changed': {
            'folder': '/s/changed-files/1', 'files': ['AGENTS.md'], 'put_back': ['beyin.py']}}, 'update')
        self.assertIn('Kurulumdaki haline döndü: AGENTS.md. Sizin değiştirdiğiniz hali duruyor: /s/changed-files/1', text)
        self.assertIn('Silinmisti, geri kondu: beyin.py', text)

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
        self.assertIn('Üzerine yazıldı: .agents/skills/beyin (yeni içerik: .kiro/skills/beyin). Eski hali: .agents/.skill-backups/', human)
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
    def test_bugun_help_explains_its_json_default(self):
        help_text = ' '.join(self.beyin('bugün', '--help').split())
        self.assertIn('bugün yerel saate göre yalnızca bugünü', help_text)
        self.assertIn('JSON çıktısında son 7 UTC gününü', help_text)

    def test_help_is_a_short_turkish_list_and_the_full_one_stays_reachable(self):
        for args in (('--help',), ('-h',), ('yardım',), ('--vault', self.vault, '--help'), ('--human', '--help')):
            with self.subTest(args=args):
                text = self.beyin(*args)
                for command in ('ara', 'bugün', 'eşitle', 'doktor', 'ayarlar', 'güncelle', 'web', 'yakala', 'kapi', 'launcher',
                                'rollback', 'recover', 'kaldir'):
                    self.assertRegex(text, r'(?m)^  ' + re.escape(PY) + r' beyin\.py ' + command + r'\b')
                self.assertIn('--help --tum', text)
                self.assertLess(len(text.splitlines()), 22)
                self.assertNotIn('homepage-create', text)
        full = self.beyin('--help', '--tum')
        for command in ('homepage-create', 'rehber', 'update / rollback / recover', 'launcher', 'usage:'):
            self.assertIn(command, full)
        self.assertIn('--package', self.beyin('update', '--help'))  # a command's own help is untouched

    def test_a_mistyped_command_gets_the_closest_one_and_exit_2(self):
        for typed, meant in (('serach', 'ara'), ('docter', 'doktor'), ('eşitlee', 'eşitle'), ('onar', 'doktor'), ('rolback', 'rollback'), ('receit', 'receipt')):
            with self.subTest(typed=typed):
                done = self.run_beyin(typed)
                text = done.stderr.decode('utf-8')
                self.assertEqual((done.returncode, done.stdout), (2, b''))
                self.assertIn("'" + typed + "' diye bir komut yok. Bunu mu demek istediniz: " + PY + ' beyin.py ' + meant, text)
                self.assertNotIn('homepage-create', text)
        self.assertNotIn('demek istediniz', self.beyin('qqqqqq', code=2))

    def test_the_turkish_names_run_the_same_commands(self):
        for typed, command in (('ara', 'context'), ('eşitle', 'sync'), ('esitle', 'sync'), ('es\u0327itle', 'sync'),
                               ('DOKTOR', 'doctor'), ('ayarlar', 'preferences'), ('güncelle', 'update')):
            with self.subTest(typed=typed):
                self.assertEqual(self.beyin(typed, '--help'), self.beyin(command, '--help'))
        self.assertIn('kahve', self.beyin('ara', 'kahve').lower())
        # Only the command position is a name: a query, a folder and an old command stay what they are.
        self.assertEqual(entry._with_command_name(['--state', 'ara', 'ara', 'bugün'], 'ara', True),
                         ['--state', 'ara', 'context', 'bugün'])
        self.assertEqual(entry._with_command_name(['--v', 'ara', '--state', 'x', 'sync'], 'ara', True), ['--v', 'ara', '--state', 'x', 'sync'])
        self.assertEqual(entry._with_command_name(['--', 'ara', 'kahve'], 'ara', True), ['--', 'context', 'kahve'])
        for command in (*entry._CLI_COMMANDS, *entry._ENTRY_COMMANDS):
            self.assertEqual(entry._with_command_name([command], command, True), [command])

    def test_bugun_is_the_local_day_also_through_a_pipe(self):
        before = date.today().isoformat()
        result = self.data('bugün', '--json')
        self.assertIn(result['from'], (before, date.today().isoformat()))
        self.assertEqual((result['through'], result['timezone']), (result['from'], 'local'))
        self.assertEqual(self.data('bugün', '--limit', '5', '--json')['timezone'], 'local')
        self.assertEqual(self.data('bugün', '--days', '3', '--json')['timezone'], 'UTC')
        self.assertIn('Bugün yapılanlar', self.beyin('bugun', '--human'))
        self.assertEqual(self.data('recap', '--json')['timezone'], 'UTC')  # recap itself is as before

    def test_the_json_forms_keep_their_contract(self):
        self.assertIn('invalid choice', self.data('--json', 'serach', code=2)['message'])
        self.assertIn('usage:', self.beyin('--json', '--help'))

    def test_the_listed_commands_are_the_ones_the_parser_has(self):
        choices = next(action.choices for action in cli.parser()._actions if isinstance(action, argparse._SubParsersAction))
        self.assertEqual(entry._CLI_COMMANDS, frozenset(choices))
        meant = set(entry._MEANT.values()) - entry._CLI_COMMANDS
        self.assertLessEqual(meant, entry._ENTRY_COMMANDS | {'kaldir'})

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

    def test_the_printed_removal_command_removes_beyin_and_keeps_the_notes(self):
        line = next(line for line in self.beyin('kaldir').splitlines() if 'install_v3.py' in line)
        arguments = line.split('install_v3.py ', 1)[1]
        arguments = shlex.split(arguments.replace('\\', '\\\\') if os.name == 'nt' else arguments)
        done = run_python(ROOT / 'scripts/install_v3.py', arguments, ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertTrue((self.vault / 'Notlar/kahve.md').is_file())


class RollbackMessageTest(InstalledCase):
    def test_a_rollback_of_the_first_install_says_it_removes_beyin(self):
        self.assertTrue(entry.rollback_removes_beyin(self.state))
        done = self.run_beyin('rollback')
        self.assertEqual(done.returncode, 0, done.stderr)
        notice = done.stderr.decode('utf-8')
        self.assertIn("Beyin'i bu klasörden kaldırır", notice)
        self.assertIn('Yeniden kurmak için: https://github.com/avenoxai/avenoxbeyin', notice)
        result = json.loads(done.stdout)
        self.assertEqual((result['status'], result['reinstall'], result['state_folder']),
                         ('uninstalled', entry.INSTALL_URL, str(self.state)))
        for text in (notice, entry.human_result(result, 'rollback')):  # before the removal and after it
            self.assertIn('içinde notlarınızın bir kopyası olabilir: ' + str(self.state), text)
        self.assertTrue(self.state.is_dir())

    def test_a_removal_that_took_kapi_along_says_so(self):
        text = entry.human_result({'status': 'uninstalled', 'kapi': {
            'hooks': ['claude'], 'skills': 1, 'links': [], 'kept': ['/h/.codex/hooks.json']}}, 'rollback')
        self.assertIn('Kapı da istemcilerden kaldırıldı.', text)
        self.assertIn('/h/.codex/hooks.json', text)

    def test_json_mode_keeps_stderr_empty(self):
        done = self.run_beyin('rollback', '--json')
        self.assertEqual((done.returncode, done.stderr), (0, b''))

    def test_rollback_with_devnull_stdin_removes_beyin_without_asking(self):
        done = subprocess.run([sys.executable, 'beyin.py', 'rollback', '--human'], cwd=self.vault, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        shown = (done.stdout + done.stderr).decode('utf-8')
        self.assertEqual(done.returncode, 0, shown)
        self.assertNotIn('[e/H]', shown)
        self.assertIn("Beyin'i bu klasörden kaldırır", shown)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertTrue((self.vault / 'Notlar/kahve.md').is_file())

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
    """The state is readable and not writable, as a sandboxed client sees it."""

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
            with self.subTest(args=args):
                self.assertEqual(self.data(*args, code=1)['hint'], cli.STATE_WRITE_REFUSED_HINT)

    def test_a_refused_folder_is_named_by_preferences_and_by_the_entry_commands(self):
        locked = self.root / 'kilitli'
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        state = locked / 'state'
        self.assertEqual(self.data('--state', state, 'preferences', '--parallel-sessions', 'on', code=1)['hint'],
                         cli.STATE_WRITE_REFUSED_HINT)
        self.assertEqual(self.data('--state', state, 'recover', code=1)['hint'], cli.STATE_WRITE_REFUSED_HINT)

    def test_without_an_index_the_refusal_itself_is_reported(self):
        self.database.chmod(0o600)
        locked = self.root / 'bos'
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        error = self.data('--state', locked / 'state', 'context', 'kahve', code=1)
        self.assertEqual((error['error'], error['hint']), ('PermissionError', cli.STATE_WRITE_REFUSED_HINT))


if __name__ == '__main__':
    unittest.main()
