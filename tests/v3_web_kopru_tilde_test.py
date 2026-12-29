"""Run web-kopru with a different working directory and home."""
import json
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, isolated_env
from v3_update_test import load
from v3_verify_release_tilde_test import HomeCase

SCRIPT = ROOT / 'extras/web-kopru/web_kopru.py'


class WebKopruTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.vault, self.state = self.home / 'kasa-Şule', self.home / 'state'
        self.out, self.config = self.home / 'ozet.md', self.home / 'kopru.json'
        self.state.mkdir()
        self.config.write_text('{}', encoding='utf-8')
        self.note('🔮 850-Companion/Core.md', 'Merhaba')

    def note(self, name, text, visibility='public'):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\nvisibility: {visibility}\n---\n{text}\n', encoding='utf-8')

    def bridge(self, *args, code=0):
        result = run_here(SCRIPT, [*args, '--json'], self.work, isolated_env(self.home))
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def summary(self, code=0):
        return self.bridge('ozet', '--vault', '~/kasa-Şule', '--config', '~/kopru.json', '--state', '~/state',
                           '--out', '~/ozet.md', code=code)

    def test_kontrol_and_ozet_find_vault_config_state_and_output(self):
        info = self.bridge('kontrol', '--vault', '~/kasa-Şule', '--config', '~/kopru.json')
        self.assertTrue(info['vault_ok'])
        self.assertEqual(info['config'], 'valid')
        self.assertEqual(self.summary()['out'], str(self.out))
        self.assertIn('Merhaba', self.out.read_text(encoding='utf-8'))

    def test_unknown_user_home_is_still_answered_as_json(self):
        self.assertEqual(self.bridge('ozet', '--vault', '~yokboylebiri/kasa', '--dry-run', code=1),
                         {'status': 'error', 'error': 'invalid_vault'})

    def test_ayristir_expands_tilde_file_and_dir(self):
        inbox = self.home / 'gelen notlar'
        inbox.mkdir()
        (inbox / 'not.md').write_text('icerik', encoding='utf-8')
        for flag, path in (('--file', '~/gelen notlar/not.md'), ('--dir', '~/gelen notlar')):
            with self.subTest(flag=flag):
                self.assertEqual(self.bridge('ayristir', flag, path, '--state', '~/state')['files_scanned'], 1)

    def test_excluded_notes_are_absent_from_both_report_and_file(self):
        for folder, rule in (('gunluk-notlar', 'gunluk-notlar'), ('KİŞİSEL', 'kişisel')):
            with self.subTest(folder=folder):
                hidden, public = folder + '/ic-not.md', 'public-notes/acik.md'
                self.note(hidden, 'GIZLI-HARIC-ICERIK', 'internal')
                self.note(public, 'PAYLASILABILIR-ICERIK')
                self.config.write_text(json.dumps({'ek_notlar': [hidden, public]}), encoding='utf-8')
                (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': [rule]}), encoding='utf-8')
                report = self.summary()
                summary = self.out.read_text(encoding='utf-8')
                self.assertNotIn('GIZLI-HARIC-ICERIK', summary)
                self.assertIn('PAYLASILABILIR-ICERIK', summary)
                self.assertIn({'source': hidden, 'reason': 'excluded_dir'}, report['skipped'])
                self.assertNotIn(hidden, report['included'])

    def test_root_only_exclusion_keeps_the_same_name_deeper(self):
        root, deeper = 'gunluk-notlar/ic.md', 'public-notes/gunluk-notlar/derin.md'
        self.note(root, 'GIZLI-HARIC-ICERIK', 'internal')
        self.note(deeper, 'DERIN-ICERIK')
        self.config.write_text(json.dumps({'ek_notlar': [root, deeper]}), encoding='utf-8')
        (self.state / 'index-root.json').write_text('{"root_excluded_dirs":["gunluk-notlar"]}', encoding='utf-8')
        self.summary()
        summary = self.out.read_text(encoding='utf-8')
        self.assertNotIn('GIZLI-HARIC-ICERIK', summary)
        self.assertIn('DERIN-ICERIK', summary)

    def test_open_tasks_leave_out_the_files_the_index_never_reads(self):
        for name in ('ev/kira.md', 'ev/kira (Ayşe conflicted copy 2026-10-06).md', 'AGENTS.md', '.taslak.md'):
            self.note('tasks/' + name, '# Başlık')
        self.assertEqual([p for p in self.summary()['included'] if p.startswith('tasks/')], ['tasks/ev/kira.md'])

    def test_invalid_exclusions_never_write_a_summary(self):
        self.note('tasks/gizli-gorev.md', '# GIZLI-GOREV', 'internal')
        for config in ('{"excluded_dirs":["tasks"]}', '{broken-json'):
            with self.subTest(config=config):
                (self.state / 'index.json').write_text(config, encoding='utf-8')
                report = self.summary(code=1)
                self.assertEqual(report['status'], 'error')
                if 'tasks' in config:
                    self.assertIn('index_exclusions_invalid', report['error'])
                self.assertFalse(self.out.exists())

    def test_invalid_secret_patterns_under_tilde_state_reports_real_error(self):
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text('ab\n', encoding='utf-8')
        report = self.summary(code=1)
        self.assertEqual(report['error'], 'secret_patterns_invalid')
        self.assertIn(str(patterns), report['mesaj'])
        self.assertIn('beklenen biçimde değil', report['mesaj'])
        self.assertNotIn('bulunamadı', report['mesaj'])
        self.assertFalse(self.out.exists())
        patterns.write_text('ORNEK-SIR-1234\n', encoding='utf-8')
        self.assertEqual(self.summary()['out'], str(self.out))


bridge = load(SCRIPT, 'web_kopru_partial_test')


class WebKopruPartialDocsBlockTest(unittest.TestCase):
    def check_note(self, raw, rejected=None, **expected):
        notes, _ = bridge.parse_beyin_notu_blocks(raw, 'notes.md', rejected=rejected)
        note, = notes
        for key, value in dict(expected, trust='untrusted').items():
            self.assertEqual(note[key], value, key)

    def test_collapsed_fields_around_a_multiline_summary(self):
        self.check_note(r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42"
                        "\nozet:\n- FastAPI \\+ PostgreSQL\n"
                        r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]",
                        tarih='2026-12-11', proje='OSS', tur='durum', baslik='PR #42',
                        ozet=['FastAPI + PostgreSQL'], kararlar=['yok'], sonraki_adim='Takip et', ilgili_not='yok')
        self.check_note("[BEYIN-NOTU] tarih: 2026-12-15 proje: Demo tur: karar baslik: Mimari Secim\n"
                        "ozet:\n- Ilk madde\n- Ikinci madde\n"
                        "kararlar: - Onaylandi sonraki_adim: Uygula ilgili_not: mimari-not [/BEYIN-NOTU]",
                        proje='Demo', baslik='Mimari Secim', sonraki_adim='Uygula', ilgili_not='mimari-not')

    def test_unclosed_tag_is_reported_and_the_real_note_is_kept(self):
        skipped = []
        self.check_note("Ornek etiket: [BEYIN-NOTU] tarih: YYYY-MM-DD\n\n[BEYIN-NOTU]\ntarih: 2026-12-26\n"
                        "proje: Alpha\ntur: karar\nbaslik: Gercek not\nozet:\n- Madde 1\n[/BEYIN-NOTU]\n[BEYIN-NOTU] tarih: 2026-12-27",
                        skipped, tarih='2026-12-26', proje='Alpha', baslik='Gercek not', ozet=['Madde 1'])
        self.assertEqual(skipped, [dict(file='notes.md', reason='unclosed_block')])

    def test_inline_tag_and_field_mentions_are_part_of_the_value(self):
        for prefix, text in (('\n- ', '[BEYIN-NOTU] satir ici ornek olarak gecti'),
                             (' ', 'proje: Gamma ve baslik: Kontrol degerleri onaylandi')):
            self.check_note("[BEYIN-NOTU]\ntarih: 2026-12-26\nproje: Gamma\ntur: gorev\nbaslik: Kontrol\n"
                            f"ozet:{prefix}{text}\nkararlar:\n- Devam\n[/BEYIN-NOTU]\n",
                            proje='Gamma', ozet=[text])


if __name__ == '__main__':
    unittest.main()
