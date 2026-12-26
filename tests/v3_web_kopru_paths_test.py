"""extras/web-kopru: folders the user excluded from the index stay out of the summary, and `~` in every path option."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'extras/web-kopru/web_kopru.py'


class WebKopruExcludedDirsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.out, self.config = root / 'BEYIN-OZET.md', root / 'kopru-config.json'
        self.state.mkdir()
        self.note('🔮 850-Companion/Core.md', 'public', 'Ornek kimlik metni.')
        self.note('gunluk-notlar/ic-not.md', 'internal', 'GIZLI-HARIC-ICERIK-12345')
        self.note('public-notes/acik.md', 'public', 'PAYLASILABILIR-ICERIK-67890')

    def note(self, source, visibility, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\nvisibility: {visibility}\n---\n{text}\n', encoding='utf-8')

    def summary(self, *extra_notes, index=None):
        """The exit code, report and text of `ozet` with these notes chosen and these index settings."""
        for name, data in (index or {}).items():
            (self.state / name).write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
        self.config.write_text(json.dumps({'ek_notlar': extra_notes}), encoding='utf-8')
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location('web_kopru_paths_subject', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = module.cmd_ozet(types.SimpleNamespace(
                vault=str(self.vault), out=str(self.out), config=str(self.config), state=str(self.state),
                dry_run=False, json=True))
        return code, json.loads(output.getvalue()), self.out.read_text(encoding='utf-8') if self.out.exists() else None

    def test_a_note_in_an_excluded_folder_is_skipped_whatever_the_letter_case(self):
        self.note('KİŞİSEL/gunluk.md', 'internal', 'TURKCE-HARIC-ICERIK-54321')
        for folder, source, secret in (('gunluk-notlar', 'gunluk-notlar/ic-not.md', 'GIZLI-HARIC-ICERIK-12345'),
                                       ('kişisel', 'KİŞİSEL/gunluk.md', 'TURKCE-HARIC-ICERIK-54321')):
            with self.subTest(folder=folder):
                code, report, text = self.summary(source, 'public-notes/acik.md', index={
                    'index.json': {'excluded_dirs': [folder]}})
                self.assertEqual(code, 0)
                self.assertNotIn(secret, text)
                self.assertIn('PAYLASILABILIR-ICERIK-67890', text)
                self.assertIn({'source': source, 'reason': 'excluded_dir'}, report['skipped'])
                self.assertNotIn(source, report['included'])

    def test_root_only_exclusion_keeps_the_same_name_deeper(self):
        self.note('public-notes/gunluk-notlar/derin.md', 'public', 'DERIN-ICERIK-24680')
        code, report, text = self.summary('gunluk-notlar/ic-not.md', 'public-notes/gunluk-notlar/derin.md', index={
            'index-root.json': {'root_excluded_dirs': ['gunluk-notlar']}})
        self.assertEqual(code, 0, report)
        self.assertNotIn('GIZLI-HARIC-ICERIK-12345', text)
        self.assertIn('DERIN-ICERIK-24680', text)

    def test_unusable_index_settings_write_no_summary(self):
        self.note('tasks/gizli-gorev.md', 'internal', '# GIZLI-GOREV-99999')
        for index, error in (({'excluded_dirs': ['tasks']}, 'index_exclusions_invalid'), ('{broken-json', '')):
            with self.subTest(index=index):
                code, report, text = self.summary('gunluk-notlar/ic-not.md', 'public-notes/acik.md',
                                                  index={'index.json': index})
                self.assertEqual((code, report['status'], text), (1, 'error', None))
                self.assertIn(error, report['error'])


class WebKopruTildeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home, self.work = Path(temp.name) / 'home', Path(temp.name) / 'work'
        self.vault = self.home / 'kasa-Şule'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.work.mkdir()

    def run_script(self, *args):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                   APPDATA=str(self.home / 'AppData/Roaming'), PYTHONUTF8='1')
        proc = subprocess.run([sys.executable, str(SCRIPT), *args, '--json'], cwd=self.work, env=env,
                              capture_output=True, text=True, encoding='utf-8', timeout=20)
        return json.loads(proc.stdout)

    def test_kontrol_expands_tilde_vault_and_config(self):
        (self.home / 'kopru-config.json').write_text('{}', encoding='utf-8')
        data = self.run_script('kontrol', '--vault', '~/kasa-Şule', '--config', '~/kopru-config.json')
        self.assertTrue(data['vault_ok'], data)
        self.assertEqual(data['config'], 'valid', data)

    def test_unknown_user_home_is_still_answered_as_json(self):
        self.assertEqual(self.run_script('ozet', '--vault', '~yokboylebiri/kasa', '--dry-run'),
                         {'status': 'error', 'error': 'invalid_vault'})

    def test_a_core_that_cannot_load_is_answered_as_json(self):
        (self.vault / '.claude/scripts/beyin_v3.py').write_text("raise RuntimeError('bozuk')\n", encoding='utf-8')
        self.assertEqual(self.run_script('ozet', '--vault', '~/kasa-Şule'),
                         {'status': 'error', 'error': 'core_load_error:bozuk'})

    def test_ayristir_expands_tilde_file_and_dir(self):
        note = self.home / 'gelen notlar/not.md'
        note.parent.mkdir()
        note.write_text('icerik', encoding='utf-8')
        for option, path in (('--file', '~/gelen notlar/not.md'), ('--dir', '~/gelen notlar')):
            data = self.run_script('ayristir', option, path)
            self.assertEqual((data['status'], data['files_scanned']), ('ok', 1), data)

    def test_ozet_expands_tilde_vault_state_and_out(self):
        (self.home / 'state-dir').mkdir()
        (self.home / 'cikti').mkdir()
        data = self.run_script('ozet', '--vault', '~/kasa-Şule', '--state', '~/state-dir', '--out', '~/cikti/ozet.md')
        self.assertEqual(data['status'], 'written', data)
        self.assertTrue((self.home / 'cikti/ozet.md').is_file())
        self.assertEqual(list(self.work.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
