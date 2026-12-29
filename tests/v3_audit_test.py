"""Unit tests for advisory memory auditor (Issue #372 & RFC #368)."""
from contextlib import closing
import itertools
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import tracemalloc
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_SCRIPTS = str(ROOT / 'template/.claude/scripts')
sys.path.insert(0, _TEMPLATE_SCRIPTS)
sys.path.append(str(ROOT / 'scripts'))
import beyin_v3 as runtime
import beyin_v3_audit as audit_module
from beyin_v3_compact import compact as compact_vault
from beyin_v3_projections import recent_receipts
from beyin_v3_sync import SyncEngine, parse as parse_frontmatter
from beyin_entry import human_result
from v3_in_process import install_here, run_here, as_text
from v3_package_helpers import ScratchDirectory, inherited_env, isolated_env


class MemoryAuditorTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.state.mkdir()
        self.knowledge = self.vault / 'knowledge'
        self.knowledge.mkdir(parents=True)

    def audit(self, **options):
        return audit_module.audit_memory(self.vault, state=self.state, **options)

    def test_upper_case_md_note_is_an_audit_candidate_like_sync_reads_it(self):
        for name in ('kurulum.md', 'Kurulum-Eski.MD', '.HiddenDraft.MD', '.taslak.md'):
            (self.knowledge / name).write_text('---\ntitle: Kurulum\n---\nDocker kurulumu tamamlandi.\n',
                                               encoding='utf-8')
        paths = sorted(entry['path'] for entry in audit_module.scan_audit_candidates(self.vault, self.state))
        self.assertEqual(paths, ['knowledge/Kurulum-Eski.MD', 'knowledge/kurulum.md'])

    def test_a_workspace_homepage_never_shows_the_values_of_a_note_turned_private(self):
        import beyin_v3_sync
        from beyin_v3_homepages import create
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        note = self.knowledge / 'gorusme.md'
        note.write_text('---\n{"id": "gorusme", "title": "Mavipusula", "facts": {"tarih": "Altinisan"}}\n---\nZirkon.\n',
                        encoding='utf-8')
        for name in ('Bir', 'Iki'):
            page = create(engine, {'source': f'notes/{name}.md', 'expected_sha256': None, 'title': 'Sayfam',
                                   'project': None, 'selections': [{'source': 'knowledge/gorusme.md', 'fields': [
                                       {'field': 'facts.tarih', 'label': 'Tarih', 'editable': False}]}]})
            self.assertEqual(page['status'], 'written')
        note.write_text('---\n{"id": "gorusme", "title": "Mavipusula", "visibility": "private", '
                        '"facts": {"tarih": "Altinisan"}}\n---\nZirkon.\n', encoding='utf-8')
        report = json.dumps(self.audit(threshold=0.1, min_shared=1))
        self.assertNotIn('mavipusula', report.casefold())
        self.assertNotIn('altinisan', report.casefold())

    def test_near_duplicate_and_target_scope(self):
        for name in ('old', 'new'):
            self._note(f'knowledge/{name}.md', 'Plan ' + name)
        self._write_card('knowledge/other.md', 'Güneş paneli ile bahçe aydınlatma devresi kuruldu.')
        report = self.audit()
        self.assertEqual(report['notes_scanned'], 3)
        finding, = report['findings']
        self.assertEqual((finding['type'], finding['severity']), ('near_duplicate', 'warning'))
        self.assertGreaterEqual(finding['overlap'], 0.85)
        self._note('knowledge/copy.md', 'Plan new')
        report = self.audit(target_file='knowledge/old.md')
        self.assertEqual(report['target'], 'knowledge/old.md')
        self.assertEqual(len(report['findings']), 2)
        self.assertTrue(all(report['target'] in pair for pair in self._overlap_paths(report)))

    def test_target_report_counts_only_the_other_notes(self):
        target = 'knowledge/old.md'
        self._note(target, 'Plan')
        for others in (0, 1):
            if others:
                self._note('knowledge/new.md', 'Yeni plan')
            with self.subTest(others=others):
                report = self.audit(target_file=target)
                self.assertEqual(report['notes_scanned'], others + 1)
                self.assertEqual(report['pairs_compared'], others)
                self.assertIn(f'Karsilastirilan Not: {others} |', audit_module.format_audit_human(report))

    def test_update_dates_override_creation_order(self):
        for key in ('updated', 'last_modified', 'date_modified'):
            with self.subTest(key=key):
                self._dated_pair('2026-12-20', '2026-06-02', key, created=('2026-01-05', '2026-06-01'))
                finding, = self.audit()['findings']
                self.assertEqual(finding['older_note'], 'knowledge/b.md')
                self.assertEqual(finding['conflict']['direction'], 'positive_to_negative')

    def test_day_first_and_tarih_dates_order_a_pair_like_iso_dates(self):
        body = 'Örnek seranın sulama pompası bu sabah yeniden denendi ve pompa şu anda {}. Yedek parça rafta duruyor.\n'
        for older, newer in (('created: 2026-11-01', 'created: 2026-12-20'),
                             ('created: 01.11.2026', 'created: 20.12.2026'),
                             ('date: 01/11/2026', 'date: 20-12-2026'),
                             ('created: 2026-11-01', 'created: 20.12.2026'),
                             ('tarih: 2026-11-01', 'tarih: 2026-12-20')):
            with self.subTest(older=older, newer=newer):
                for name, date, state in (('z', older, 'çalışmıyor'), ('a', newer, 'çalışıyor')):
                    self._write_card(f'knowledge/{name}.md', f'---\ntitle: Pompa\n{date}\n---\n' + body.format(state))
                finding, = self.audit()['findings']
                self.assertEqual((finding['type'], finding['older_note']), ('status_contradiction', 'knowledge/z.md'))

    def test_linked_status_changes_still_count_but_replacements_do_not(self):
        for field, before, after, term in (('status', 'unverified', 'verified', 'verified'),
                                           ('durum', 'çalışıyor', 'çalışmıyor', 'calismiyor')):
            with self.subTest(field=field):
                self._write_card('knowledge/v1.md', f'---\nupdated_at: 2026-09-01\n{field}: {before}\n---\n'
                                 + self.SHARED + 'Yeni not: [[v2]].')
                for replacement in ('', 'supersedes: [knowledge/v1.md]\n'):
                    self._write_card('knowledge/v2.md', f'---\nupdated_at: 2026-10-01\n{field}: {after}\n'
                                     f'{replacement}---\n{self.SHARED}')
                    findings = self.audit(threshold=.50, min_shared=3)['findings']
                    if replacement:
                        self.assertFalse(findings)
                    else:
                        finding, = findings
                        self.assertEqual((finding['type'], finding['severity']), ('status_contradiction', 'warning'))
                        self.assertEqual(finding['conflict']['newer_term'], term)

    _PAIR_TEXT = ("Yedekleme penceresi, replikasyon gecikmesi, geri yukleme tatbikati ve "
                  "kota denetimi adimlari standartlastirildi.")

    def _note(self, rel, title, extra=''):
        return self._write_card(rel, f"---\ntitle: {title}\ncreated: 2026-10-02\n---\n# {title}\n{self._PAIR_TEXT} {extra}\n")

    def _overlap_paths(self, report):
        return [{f['older_note'], f['newer_note']} for f in report['findings']
                if f['type'] in ('near_duplicate', 'substantial_overlap')]

    def test_linked_summary_and_detail_pairs_are_counted_even_in_target_mode(self):
        detail = unicodedata.normalize('NFD', 'knowledge/plan/Şube Özeti (v2).md')
        self._note(detail, 'Plan Detay', 'Komut ornekleri eklendi.')
        for link in ('[x](<../plan/Şube Özeti (v2).md>)', '[[Şube Özeti (v2)]]', '[[plan/Şube Özeti (v2)]]',
                     '[detay](../plan/Şube%20Özeti%20(v2).md)', '[[knowledge/plan/Şube Özeti (v2)|özet]]',
                     '[detay](../plan/Şube%20Özeti%20(v2).md#bolum "Baslik")'):
            self._note('knowledge/concepts/summary.md', 'Plan Özeti', link)
            for target in (None, detail):
                with self.subTest(target=target, link=link):
                    report = self.audit(target_file=target)
                    self.assertEqual((report['findings'], report['linked_pairs_skipped']), ([], 1))
                    self.assertIn('1 cift', audit_module.format_audit_human(report))

    def test_ambiguous_wikilink_name_does_not_silence_either_same_named_note(self):
        self._note('knowledge/ornek-plan.md', 'Ornek Plan Ozeti', 'Tam dokum: [[detay]].')
        self._note('projects/alfa/detay.md', 'Alfa Detay', 'Komut ornekleri eklendi.')
        self._note('projects/beta/detay.md', 'Beta Detay', 'Komut ornekleri eklendi.')
        report = self.audit()
        found = self._overlap_paths(report)
        self.assertIn({'knowledge/ornek-plan.md', 'projects/alfa/detay.md'}, found)
        self.assertIn({'knowledge/ornek-plan.md', 'projects/beta/detay.md'}, found)
        self.assertEqual(report['linked_pairs_skipped'], 0)

    def test_links_in_code_or_outside_the_vault_do_not_count(self):
        self._note('ornek-plan-detay.md', 'Ornek Plan Detay', 'Komut ornekleri eklendi.')
        self._note('knowledge/ornek-plan.md', 'Ornek Plan Ozeti',
                   'Ornek: `[[ornek-plan-detay]]`\n\n````md\n[[ornek-plan-detay]]\n````\n'
                   'Escaped: \\[a](../ornek-plan-detay.md) and broken: [b](../ornek-plan-detay.md\n'
                   'Dis kopya: [dis](../../ornek-plan-detay.md).')
        report = self.audit()
        self.assertEqual(self._overlap_paths(report), [{'knowledge/ornek-plan.md', 'ornek-plan-detay.md'}])
        self.assertEqual(report['linked_pairs_skipped'], 0)

    def test_markdown_link_scan_stays_linear_on_adversarial_lines(self):
        import time
        for line in ('[a](' + '(' * 100000, '[a](' + 'x(' * 50000, '[a](' + '(x)' * 50000 + '('):
            started = time.monotonic()
            audit_module._link_keys_from_body(line, 'knowledge/ornek.md')
            self.assertLess(time.monotonic() - started, 5)

    def test_hidden_untrusted_and_generated_notes_never_enter_report(self):
        self._public_twin()
        for i, front in enumerate(('visibility: private', 'trust: untrusted', 'trusted: false',
                                   'kind: receipt', 'generated: true', 'status: archived', 'status: Arşivlendi')):
            self._write_card(f'knowledge/hidden{i}.md', f'---\n{front}\n---\n{self.SHARED}CANARY')
        self._write_card('🔐 Kasa/finans.md', self.SHARED + 'CANARY')
        (self.knowledge / 'windows.md').write_bytes(
            b'\xef\xbb\xbf---\r\nvisibility: private\r\n---\r\n' + self.SHARED.encode() + b'CANARY\r\n')
        report = self.audit(min_shared=3)
        self.assertEqual((report['notes_scanned'], report['findings']), (1, []))
        self.assertNotIn('CANARY', json.dumps(report))

    def test_maps_of_folders_are_no_notes_to_merge(self):
        from beyin_v3_lint import generate_moc
        for folder in ('ev', 'is'):
            for title in ('Kombi bakım takvimi', 'Fatura ödeme planı', 'Kurallar ve kararlar'):
                self._write_card(f'notes/{folder}/{title} {folder}.md', f'# {title}\n{folder}\n')
            generate_moc(self.vault, f'notes/{folder}', 'MOC.md' if folder == 'ev' else 'Harita.md')
        report = self.audit(threshold=.9)
        self.assertEqual((report['notes_scanned'], report['findings']), (6, []))

    def test_cli_audit_json_and_human(self):
        self._public_twin()
        self._write_card('knowledge/other.md', self.SHARED)
        args = ['audit', '--threshold', '0.50', '--min-shared', '3']
        data, status = self._cli_result(args)
        self.assertEqual((status, data['schema'], len(data['findings'])), (0, 1, 1))
        human = human_result(data, 'audit')
        self.assertIn('Yuksek Tekrar', human)
        self.assertIn('Denetci Siniri', human)

    SHARED = ("Kuyruk servisi yeniden deneme politikasi bekleme suresi zaman asimi "
              "yapilandirmasi uretim ortami izleme panosu alarm esigi.\n")

    def _public_twin(self):
        (self.knowledge / 'kuyruk.md').write_text(
            "---\ntitle: Kuyruk\nupdated_at: 2026-09-01\n---\n" + self.SHARED, encoding='utf-8')

    def test_target_typed_in_another_spelling_is_not_a_duplicate_of_itself(self):
        decomposed = unicodedata.normalize('NFD', 'Görüşme.md')
        for name, text in (('Plan.md', 'Bahçe düzeni, sulama hattı, gübre miktarı, fidan sırası ve çit boyası.'),
                           (decomposed, 'Müşteri fiyat listesi, teslim tarihi, garanti süresi ve ödeme planı.')):
            (self.knowledge / name).write_text(f'# Not\n\n{text}\n', encoding='utf-8')
        spellings = [(typed, disk) for typed, disk in (
            ('knowledge/plan.md', 'knowledge/Plan.md'), ('Knowledge/PLAN.md', 'knowledge/Plan.md'),
            (unicodedata.normalize('NFC', 'knowledge/Görüşme.md'), 'knowledge/' + decomposed))
            if (self.vault / typed).exists()]
        if not spellings:
            self.skipTest('this disk keeps every spelling apart')
        for typed, disk in spellings:
            with self.subTest(typed=ascii(typed)):
                report = self.audit(target_file=typed)
                self.assertEqual(report['findings'], [])
                self.assertEqual(report['target'], disk)

    def test_private_or_kasa_target_is_refused_without_printing_its_terms(self):
        self._public_twin()
        (self.knowledge / 'ozel-plan.md').write_text(
            "---\nvisibility: private\nupdated_at: 2026-10-01\n---\n" + self.SHARED + "zzgizlikelime\n",
            encoding='utf-8')
        kasa = self.vault / 'Kasa'
        kasa.mkdir()
        (kasa / 'not.md').write_text(
            "---\nupdated_at: 2026-10-02\n---\n" + self.SHARED + "zzkasakelime\n", encoding='utf-8')
        outside = self.root / 'outside.md'
        outside.write_text(self.SHARED + "zzdisarikelime\n", encoding='utf-8')
        for target in ('knowledge/ozel-plan.md', 'Kasa/not.md', str(outside)):
            with self.subTest(target=target), self.assertRaises(ValueError) as caught:
                self.audit(target_file=target, min_shared=3)
            self.assertNotIn('zz', str(caught.exception))
        result, code = self._cli_result(['audit', 'knowledge/ozel-plan.md', '--min-shared', '3'])
        self.assertEqual(code, 1)
        self.assertNotIn('zzgizli', json.dumps(result))

    def test_index_excluded_target_is_refused_without_printing_its_terms(self):
        import beyin_v3_index
        self._public_twin()
        for rel, marker in (
            ('client-x/secret-deal.md', 'zzexcludedcanary'),
            ('projects/client-x/nested-secret.md', 'zznestedcanary'),
            ('tmp/draft.md', 'zzrootexcludedcanary'),
            ('projects/tmp/allowed.md', 'zzallowedterm'),
        ):
            path = self.vault / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"---\nupdated_at: 2026-10-01\n---\n{self.SHARED}{marker}\n", encoding='utf-8')
        beyin_v3_index.save(self.state, self.vault, add=('client-x',), root_add=('tmp',))
        for target in ('client-x/secret-deal.md', 'projects/client-x/nested-secret.md', 'tmp/draft.md'):
            with self.subTest(target=target), self.assertRaises(ValueError) as caught:
                self.audit(target_file=target, min_shared=3)
            self.assertNotIn('zz', str(caught.exception))
        result, code = self._cli_result(['audit', 'client-x/secret-deal.md', '--min-shared', '3'])
        self.assertEqual(code, 1)
        self.assertNotIn('zzexcludedcanary', json.dumps(result))
        allowed = self.audit(target_file='projects/tmp/allowed.md', min_shared=3)
        self.assertEqual(allowed['target'], 'projects/tmp/allowed.md')

    def test_hidden_and_non_markdown_targets_are_refused_without_leaking_terms(self):
        self._public_twin()
        for rel, content in (
            ('projects/app/.env', self.SHARED + "zzenvsecretcanary\n"),
            ('projects/app/.hidden.md', "---\nupdated_at: 2026-10-01\n---\n" + self.SHARED + "zzhiddencanary\n"),
            ('.claude/settings.local.json', self.SHARED + "zzsettingsjsoncanary\n"),
            ('.hidden/secret.md', "---\nupdated_at: 2026-10-01\n---\n" + self.SHARED + "zzdotdircanary\n"),
            ('notes/data.json', self.SHARED + "zznonmdcanary\n"),
            ('daily/2026-10-01.md', "---\nupdated_at: 2026-10-01\n---\n" + self.SHARED + "zzdailyallowed\n"),
        ):
            path = self.vault / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')
        for target in (
            'projects/app/.env',
            'projects/app/.hidden.md',
            '.claude/settings.local.json',
            '.hidden/secret.md',
            'notes/data.json',
        ):
            with self.subTest(target=target), self.assertRaises(ValueError) as caught:
                self.audit(target_file=target, min_shared=3)
            self.assertNotIn('zz', str(caught.exception))
        result, code = self._cli_result(['audit', 'projects/app/.env', '--min-shared', '3'])
        self.assertEqual(code, 1)
        self.assertNotIn('zzenvsecretcanary', json.dumps(result))
        allowed = self.audit(target_file='daily/2026-10-01.md', min_shared=3)
        self.assertEqual(allowed['target'], 'daily/2026-10-01.md')

    def test_symlinked_note_is_not_read(self):
        self._public_twin()
        kasa = self.vault / 'Kasa'
        kasa.mkdir()
        secret = kasa / 'gizli.md'
        secret.write_text("---\nupdated_at: 2026-10-02\n---\n" + self.SHARED + "zzkasakelime\n", encoding='utf-8')
        try:
            os.symlink(secret, self.knowledge / 'alias.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available')
        report = self.audit(min_shared=3)
        self.assertEqual(report['notes_scanned'], 1)
        self.assertNotIn('zzkasa', json.dumps(report))
        with self.assertRaises(ValueError):
            self.audit(target_file='knowledge/alias.md', min_shared=3)

    def test_turkish_status_flip_is_found_in_stemmed_text(self):
        """The #372 example in real Turkish spelling, with no frontmatter status to lean on."""
        (self.knowledge / 'baglanti-1.md').write_text(
            "---\nupdated_at: 2026-09-01\n---\n# Bağlantı\nVeritabanı bağlantısı henüz doğrulanmadı. " + self.SHARED,
            encoding='utf-8')
        (self.knowledge / 'baglanti-2.md').write_text(
            "---\nupdated_at: 2026-10-01\n---\n# Bağlantı\nVeritabanı bağlantısı doğrulandı. " + self.SHARED,
            encoding='utf-8')
        findings = self.audit(min_shared=3)['findings']
        self.assertEqual([f['type'] for f in findings], ['status_contradiction'])
        self.assertEqual(findings[0]['conflict'], {'older_term': 'dogrulanmadi', 'newer_term': 'dogrulandi',
                                                   'direction': 'negative_to_positive'})

    def test_both_sides_or_prose_words_are_not_a_status_flip(self):
        """Two test logs that both say "passed" and "failed", or "açık kaynak" against "çalışmıyor"."""
        for old_tail, new_tail in (("12 passed, 0 failed.", "14 passed, 0 failed."),
                                   ("Açık kaynak kütüphane.", "Alarm servisi çalışmıyor.")):
            with self.subTest(old=old_tail):
                (self.knowledge / 'rapor-1.md').write_text(
                    "---\nupdated_at: 2026-09-01\n---\n" + self.SHARED + old_tail, encoding='utf-8')
                (self.knowledge / 'rapor-2.md').write_text(
                    "---\nupdated_at: 2026-10-01\n---\n" + self.SHARED + new_tail, encoding='utf-8')
                findings = self.audit(min_shared=3)['findings']
                self.assertEqual(len(findings), 1)
                self.assertNotEqual(findings[0]['type'], 'status_contradiction')

    def test_special_folders_have_exact_boundaries(self):
        skipped = ['📦 900-Archive/eski.md', '📦 900-Arşiv/eski-tr.md', '📋 Templates/not.md',
                   '📋 Şablonlar/sablon-tr.md', '2024_Arşivler/eski-yil.md', 'daily/entry.md', 'knowledge/raw/raw.md']
        included = ['archive-tools/arac.md', 'template-notes/taslak.md',
                    '14-daily/entry.md', 'knowledge/07-raw/observations.md']
        for rel in skipped + included:
            self._write_card(rel, '---\nstatus: active\n---\n' + self.SHARED)
        paths = {c['path'] for c in audit_module.scan_audit_candidates(self.vault, state=self.state)}
        self.assertEqual(paths, set(included))

    def test_ambiguous_supersedes_does_not_hide_same_named_notes(self):
        alfa, beta = 'projects/alfa/plan.md', 'projects/beta/plan.md'
        newer = 'knowledge/degerlendirme.md'
        for path in (alfa, beta):
            self._write_card(path, '---\ntitle: Plan\nupdated_at: 2026-09-01\nstatus: failed\n---\n' + self.SHARED)
        for ref, expected in (('plan', (alfa, beta)), (alfa, (beta,))):
            self._write_card(newer, '---\ntitle: Plan\nupdated_at: 2026-10-01\nstatus: passed\n'
                             f'supersedes:\n  - {ref}\n---\n' + self.SHARED)
            for target in (None, newer):
                with self.subTest(ref=ref, target=target):
                    report = self.audit(target_file=target)
                    self.assertEqual(report['notes_scanned'], len(expected) + 1)
                    conflicts = [(f['older_note'], f['newer_note']) for f in report['findings']
                                 if f['type'] == 'status_contradiction']
                    self.assertCountEqual(conflicts, [(path, newer) for path in expected])

    def test_supersedes_resolves_like_the_core(self):
        (self.knowledge / 'deploy-v1.md').write_text(
            "---\nid: deployment-v1\nupdated_at: 2026-09-01\nstatus: failed\n---\n" + self.SHARED,
            encoding='utf-8')
        for supersedes in ("supersedes:\n  - deployment-v1", 'supersedes: ["[[deploy-v1]]"]'):
            with self.subTest(supersedes=supersedes):
                (self.knowledge / 'deploy-v2.md').write_text(
                    "---\nupdated_at: 2026-10-01\nstatus: passed\n" + supersedes + "\n---\n" + self.SHARED,
                    encoding='utf-8')
                report = self.audit(min_shared=3)
                self.assertEqual(report['findings'], [])
                self.assertEqual(report['notes_scanned'], 1)

    def test_target_cannot_bypass_retirement_or_generated_note_filters(self):
        self._public_twin()
        target = self.knowledge / 'hedef.md'
        for front in ('status: archived', 'status: Arşivlendi', 'kind: receipt', 'generated: true'):
            with self.subTest(front=front):
                target.write_text('---\n' + front + '\n---\n' + self.SHARED, encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.audit(target_file='knowledge/hedef.md', min_shared=3)

    def test_superseded_target_does_not_reappear_in_findings(self):
        self._public_twin()
        (self.knowledge / 'yeni.md').write_text(
            '---\nsupersedes: [knowledge/kuyruk.md]\n---\n' + self.SHARED, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'retired'):
            self.audit(target_file='knowledge/kuyruk.md', min_shared=3)

    def test_a_private_or_archived_replacement_retires_the_old_note_without_being_named(self):
        import beyin_v3_sync
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        for name in ('old', 'dup'):
            (self.knowledge / f'{name}.md').write_text(f'---\nid: {name}-1\n---\n' + self.SHARED, encoding='utf-8')
        for front in ('visibility: private', 'status: archived'):
            with self.subTest(front=front):
                (self.knowledge / 'zzgizli.md').write_text(
                    f'---\nid: new-1\n{front}\nsupersedes: [old-1]\n---\n' + self.SHARED, encoding='utf-8')
                engine.sync()
                report = self.audit(min_shared=3)
                self.assertEqual((report['notes_scanned'], report['findings']), (1, []))
                self.assertNotIn('zzgizli', json.dumps(report))
                with self.assertRaisesRegex(ValueError, 'audit target is retired by supersedes'):
                    self.audit(target_file='knowledge/old.md')
        # Without a readable index the notes' own links decide, as before the first sync.
        broken = self.root / 'broken'
        broken.mkdir()
        (broken / 'memory.sqlite3').write_bytes(b'not a database' * 100)
        self.assertEqual(len(audit_module.audit_memory(self.vault, state=broken, min_shared=3)['findings']), 1)

    def test_limited_audit_does_not_retain_every_finding(self):
        count = 120
        notes = [audit_module._candidate(Path(f'n{i}.md'), f'n{i}.md', {}, self.SHARED) for i in range(count)]
        with mock.patch.object(audit_module, 'scan_audit_candidates', return_value=notes):
            for limit in (20, 0):
                with self.subTest(limit=limit):
                    tracemalloc.start()
                    try:
                        report = self.audit(limit=limit)
                        peak = tracemalloc.get_traced_memory()[1]
                    finally:
                        tracemalloc.stop()
                    self.assertEqual(report['findings_total'], count * (count - 1) // 2)
                    self.assertEqual(len(report['findings']), limit)
                    self.assertLess(peak, 3_000_000)

    def test_report_says_when_the_limit_cut_findings(self):
        self._public_twin()
        for name in ('ikiz-a', 'ikiz-b', 'ikiz-c'):
            (self.vault / 'knowledge' / (name + '.md')).write_text(self.SHARED, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'limit'):
            self.audit(limit=-1)
        full = self.audit(limit=1000)
        total = len(full['findings'])
        self.assertGreater(total, 2)
        self.assertNotIn('findings_total', full)
        self.assertNotIn('--limit', audit_module.format_audit_human(full))
        for limit in (2, 0):
            with self.subTest(limit=limit):
                cut = self.audit(limit=limit)
                self.assertEqual(cut['findings_total'], total)
                self.assertEqual(cut['findings'], full['findings'][:limit])
                self.assertIn(f'--limit {total}', audit_module.format_audit_human(cut))

    def test_created_dates_determine_status_order_despite_rewritten_mtime(self):
        self._dated_pair('2026-09-01', '2026-10-01', 'created')
        for name, stamp in (('a.md', 2000000000), ('b.md', 1000000000)):
            os.utime(self.knowledge / name, (stamp, stamp))
        finding, = self.audit()['findings']
        self.assertEqual(finding['older_note'], 'knowledge/a.md')
        self.assertEqual(finding['conflict']['direction'], 'negative_to_positive')

    def test_unknown_dates_do_not_claim_a_status_change(self):
        self._dated_pair('', '', 'created')
        self.assertEqual([f['type'] for f in self.audit()['findings']], ['near_duplicate'])

    def test_invalid_timestamp_suffix_does_not_establish_chronology(self):
        for stamp in ('2026-11-11T07:00:00invalid', '2026-11-11T07:00:00+25:00',
                      '2026-11-11T07:00:00+03:99', '2026-11-11T07:00:00.',
                      '2026-02-30', '2026-11-11T25:00:00Z', '', None, 20261111):
            with self.subTest(stamp=stamp):
                self.assertIsNone(audit_module.parse_date_to_timestamp(stamp))

    def _dated_pair(self, first, second, key='updated_at', created=('', '')):
        for name, stamp, status, birth in zip('ab', (first, second), ('failed', 'passed'), created):
            front = f'created: {birth}\n' if birth else ''
            if stamp:
                front += f'{key}: {stamp}\n'
            self._write_card(f'knowledge/{name}.md', f'---\ntitle: Kuyruk\n{front}status: {status}\n---\n' + self.SHARED)

    def test_offsets_order_actual_notes_and_cli_by_instant(self):
        self._dated_pair('2026-11-11T10:00:00+03:00', '2026-11-11T08:00:00Z')
        before = {p.name: p.read_bytes() for p in self.knowledge.glob('*.md')}
        direct = self.audit()
        result, code = self._cli_result(['audit'])
        self.assertEqual(code, 0)
        for report in (direct, result):
            finding = report['findings'][0]
            self.assertEqual(finding['older_note'], 'knowledge/a.md')
            self.assertEqual(finding['newer_note'], 'knowledge/b.md')
            self.assertEqual(finding['conflict']['direction'], 'negative_to_positive')
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.knowledge.glob('*.md')})

    def test_other_time_spellings(self):
        for first, second, changed in (
                ('10:00:00+0300', '08:00:00Z', True), ('01:30-0530', '08:00:00Z', True),
                ('07:00:00.100Z', '07:00:00.900Z', True), ('07:00:00invalid', '08:00:00Z', False),
                ('10:00:00+03:00', '07:00:00Z', False), ('10:00:00.25+03:00', '07:00:00.250Z', False)):
            for key in ('created', 'updated_at', 'modified'):
                with self.subTest(first=first, second=second, key=key):
                    self._dated_pair('2026-11-11T' + first, '2026-11-11T' + second, key)
                    finding, = self.audit()['findings']
                    if changed:
                        self.assertEqual(finding['type'], 'status_contradiction')
                        self.assertEqual(finding['conflict']['direction'], 'negative_to_positive')
                    else:
                        self.assertEqual(finding['type'], 'near_duplicate')
                        self.assertNotIn('conflict', finding)

    def test_asymmetric_size_notes_do_not_produce_false_duplicate_or_body_conflict(self):
        # #466. Stray status words in a tiny extract of a long document.
        vocabulary = [f'parametre{i}x' for i in range(120)]
        large_body = " ".join(vocabulary) + " tamamlandi"
        short_body = " ".join(vocabulary[:8]) + " bekliyor"
        for name, body, date in [('buyuk-not.md', large_body, '2026-08-01'),
                                 ('kucuk-not.md', short_body, '2026-10-01')]:
            (self.knowledge / name).write_text(
                f"---\ntitle: Shared Topic\nupdated_at: {date}\n---\n{body}\n", encoding='utf-8')
        first, second = audit_module.scan_audit_candidates(self.vault, self.state)
        shared = len(first['tokens'] & second['tokens'])
        # Ensure this reaches the changed gate; repeated numbered filler does not.
        self.assertGreaterEqual(shared / min(len(first['tokens']), len(second['tokens'])), 0.80)
        self.assertLess(shared / len(first['tokens'] | second['tokens']), 0.20)
        self.assertEqual(self.audit()['findings'], [])

    def _cli_result(self, args):
        cmd = ['--vault', self.vault, '--state', self.state, *args]
        res = run_here(ROOT / 'scripts/beyin_v3.py', cmd, self.vault, inherited_env())
        text = res.stdout if res.returncode == 0 else res.stderr
        return json.loads(text), res.returncode

    def _write_card(self, rel: str, text: str) -> Path:
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_yakala_cards_of_different_addresses_are_two_records(self):
        def card(name, url, extra='', kind='yakala'):
            self._write_card(f'inbox/{name}.md', (
                f'---\ntur: "{kind}"\ndurum: "islendi"\nbaslik: "{url}"\nurl: "{url}"\n---\n\n# {url}\n\n'
                f'## Neden\n\n_(not yok)_\n\n## Kaynak\n\n{url}\n\n## Islendi\n\n{extra}_(bilgi notu yok)_\n'))
        address = 'https://www.video.example/reel/'
        card('bir', address + 'Abc123', 'Nota programı, bize katkısı yok.\n\n')
        card('iki', address + 'Def456')
        report = self.audit()
        self.assertEqual((report['findings'], report['template_pairs_skipped']), ([], 1))
        # One address captured twice is one record, and another kind of note keeps the ordinary rule.
        card('uc', address + 'Def456')
        card('dort', address + 'Ghi789', kind='alinti')
        found = {frozenset((f['older_note'], f['newer_note'])) for f in self.audit()['findings']}
        self.assertIn(frozenset(('inbox/iki.md', 'inbox/uc.md')), found)
        self.assertIn(frozenset(('inbox/iki.md', 'inbox/dort.md')), found)
        self.assertNotIn(frozenset(('inbox/bir.md', 'inbox/iki.md')), found)

    def test_yakala_cards_of_one_page_in_two_spellings_are_still_flagged(self):
        for label, first, second in (('www', 'https://www.video.example/reel/Abc123/', 'http://video.example/reel/Abc123'),
                                     ('paylasim', 'https://www.video.example/reel/Xyz/?igsh=aaa', 'https://www.video.example/reel/Xyz/?igsh=bbb'),
                                     ('youtube', 'https://youtu.be/Abc12345678', 'https://www.youtube.com/watch?v=Abc12345678')):
            with self.subTest(label):
                for name, url in ((label + '-1', first), (label + '-2', second)):
                    self._write_card(f'inbox/{name}.md', (
                        f'---\ntur: "yakala"\ndurum: "islendi"\nbaslik: "Ekmek tarifi"\nurl: "{url}"\n---\n\n# Ekmek tarifi\n\n'
                        f'## Neden\n\n_(not yok)_\n\n## Kaynak\n\n{url}\n\n## Islendi\n\nMayalı ekmek için uzun bekletme.\n'))
                pairs = [{f['older_note'], f['newer_note']} for f in self.audit()['findings']]
                self.assertIn({f'inbox/{label}-1.md', f'inbox/{label}-2.md'}, pairs)

    def test_customer_cards_issue_953(self):
        # Only distinct records sharing a form are quiet. Copies and revisions still need attention.
        for style in ('- {label}: {value}', '- **{label}:** {value}', '- **{label}**: {value}', '{label}:: {value}'):
            for title_source in ('front', 'h1', 'file'):
                with self.subTest(style=style, title=title_source):
                    def card(name, city, sector, day, status, extra='', title=None):
                        title = name if title is None else title
                        header = f'title: {title}\n' if title_source == 'front' else ''
                        text = f'---\n{header}created: 2026-10-{day}\nstatus: {status}\n---\n'
                        if title_source != 'file':
                            text += f'# {title}\n\n'
                        fields = {'Ünvan': name, 'Şehir': city, 'Sektör': sector, 'Web sitesi': '',
                                  'Vergi numarası': '', 'Teslimat adresi': '', 'İletişim kişisi': '',
                                  'Telefon': '', 'E-posta': '', 'Alınan ürünler': '', 'Ödeme koşulları': ''}
                        return text + '## Şirket Bilgileri\n' + ''.join(
                            style.format(label=k, value=v) + '\n' for k, v in fields.items()) + '## Notlar\n' + extra

                    first, other = ('Kuzey Fırın', 'İzmir', 'gıda'), ('Liman Boya', 'Bursa', 'kimya')
                    # Reuse the same two slots, including the Obsidian copy suffix.
                    original = 'notes/kuzey-fırın.md'
                    self._write_card(original, card(*first, '01', 'active'))
                    sibling = self._write_card('notes/liman-boya.md', card(*other, '05', 'inactive'))
                    for target in (None, original):
                        report = self.audit(target_file=target)
                        self.assertEqual((report['findings'], report['template_pairs_skipped']), ([], 1))
                        self.assertIn('1 cift', audit_module.format_audit_human(report))
                    sibling.unlink()
                    copy = 'notes/kuzey-fırın 2.md'
                    for values, status, extra, expected in (
                            (first, 'active', '', 'near_duplicate'),
                            (first, 'inactive', 'Yeni teslimat.', 'status_contradiction'),
                            ((first[0], 'Manisa', 'üretim'), 'inactive', '', 'status_contradiction')):
                        self._write_card(copy, card(*values, '05', status, extra))
                        report = self.audit()
                        self.assertEqual([f['type'] for f in report['findings']], [expected])
                        self.assertEqual(report['template_pairs_skipped'], 0)
                    if title_source == 'front':
                        self._write_card(original, card(*first, '01', 'active', title='Müşteri kartı'))
                        self._write_card(copy, card(*other, '05', 'inactive', title='Müşteri kartı'))
                        self.assertEqual(self.audit()['findings'][0]['type'], 'status_contradiction')
                    (self.vault / copy).unlink()

    def test_plain_prose_and_empty_templates_keep_duplicates(self):
        for shape in ('', '# Mimari\n', '# Mimari\n## Özet\n', '# Mimari\nDurum: tamamlandı\n',
                      '## Company\nCity:\nSector:\n## Contact\nPhone:\nEmail:\n## Trade\nPayment terms:\n'):
            with self.subTest(shape=shape):
                for name in ('a', 'b'):
                    self._write_card(f'notes/{name}.md', shape + ('' if 'Company' in shape else self.SHARED))
                self.assertEqual([f['type'] for f in self.audit()['findings']], ['near_duplicate'])

    def test_fenced_code_key_values_are_not_discounted_as_template_fields(self):
        for host, port in (('one', 8080), ('two', 9090)):
            self._write_card(f'knowledge/cfg-{host}.md', f"```yaml\nhost: app-{host}\nport: {port}\n"
                             "mode: cluster\nregion: eu-west\nstorage: nvme\nworkers: four\n```\n")
        report = self.audit()
        self.assertEqual(len(report['findings']), 1, report)
        self.assertEqual(report['template_pairs_skipped'], 0)

    def test_equal_findings_keep_one_order_and_selection_across_runs(self):
        # One note shares five words with each half of the others, so every pair overlaps by 5/8 and
        # only the order decides which 20 findings the limit shows.
        halves = 'elma armut kiraz vişne ceviz', 'deniz kumsal dalga martı yelken'
        for i in range(24):
            words = ' '.join(halves) if i == 0 else f'{halves[i % 2]} tek{i}a tek{i}b'
            (self.knowledge / f'n{i:02}.md').write_text(
                f'---\ntitle: ad{i}x\ncreated: 2026-01-01\n---\n{words}\n', encoding='utf-8')
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_audit as a; '
                'print(json.dumps([(f["older_note"], f["newer_note"]) for f in a.audit_memory(sys.argv[2])["findings"]]))')
        runs = []
        for seed in ('1', '2', '3'):
            result = subprocess.run([sys.executable, '-c', code, _TEMPLATE_SCRIPTS, str(self.vault)], capture_output=True,
                                    env={**inherited_env(), 'PYTHONHASHSEED': seed, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
            runs.append(json.loads(result.stdout))
        self.assertEqual(len(runs[0]), 20)
        self.assertEqual(runs[0], sorted(runs[0]))
        self.assertEqual(runs[1:], [runs[0]] * 2)

    def test_limit_keeps_a_copy_before_notes_contained_in_a_larger_one(self):
        # Six short notes sit inside one large note and two notes are near copies: every pair has
        # overlap 1.0, only jaccard tells them apart, and the copies come last by path.
        blocks = [[f'k{b}{i}x' for i in range(10)] for b in range(4)]
        copy = [f'z{i}y' for i in range(30)]
        notes = {'a-buyuk': sum(blocks, []), 'z-kopya1': copy, 'z-kopya2': copy + ['z30y', 'z31y']}
        for i, (one, two) in enumerate(itertools.combinations(blocks, 2)):
            notes[f'b-kucuk{i}'] = one + two
        for name, words in notes.items():
            (self.knowledge / f'{name}.md').write_text(
                f'---\ntitle: {words[0]}\ncreated: 2026-01-01\n---\n{" ".join(words)}\n', encoding='utf-8')
        every = self.audit()['findings']
        self.assertEqual([f['overlap'] for f in every], [1.0] * 7)
        kept = self.audit(limit=5)['findings']
        self.assertEqual((kept[0]['older_note'], kept[0]['newer_note']),
                         ('knowledge/z-kopya1.md', 'knowledge/z-kopya2.md'))

    def test_batch_counts_equal_direct_token_intersections(self):
        # Groups share either the full vocabulary or just the common words, across block boundaries.
        for i in range(23):
            words = ' '.join(f'g{i%4}w{j}x' for j in range(6))
            self._write_card(f'notes/{i}.md', f'ortak kelime {words}')
        for block in (1, 7, 4096):
            with self.subTest(block=block), mock.patch.object(audit_module, '_BLOCK', block):
                report = self.audit(min_shared=4, limit=1000)
                expected = [{f'notes/{i}.md', f'notes/{j}.md'} for i, j in itertools.combinations(range(23), 2)
                            if i % 4 == j % 4]
                self.assertEqual(report['pairs_compared'], len(expected))
                self.assertCountEqual(self._overlap_paths(report), expected)

    def test_status_words_are_read_once_per_note(self):
        """Cards of one template pass the overlap gate in every pair; the work per pair must not read them again."""
        count = 40
        for i in range(count):
            state = 'tamamlandı' if i % 2 else 'bekliyor'
            self._write_card(f'kartlar/{i}.md', f'---\nstatus: {state}\nupdated_at: 2026-10-{i % 28 + 1:02}\n---\n{self.SHARED}{state}')
        with mock.patch.object(audit_module, '_tokens', wraps=audit_module._tokens) as read:
            report = self.audit(min_shared=3, limit=1000)
        self.assertEqual(report['pairs_compared'], count * (count - 1) // 2)
        self.assertIn('status_contradiction', {f['type'] for f in report['findings']})
        self.assertLess(read.call_count, 10 * count)

    def test_pairs_that_only_share_common_words_take_no_memory(self):
        common = ' '.join(f'ortak{k}q' for k in range(6))
        count = 240
        notes = [audit_module._candidate(Path(f'n{i}.md'), f'n{i}.md', {'title': f'Not {i}'},
                                         common + ''.join(f' ozel{i}x{k}q' for k in range(12))) for i in range(count)]
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with mock.patch.object(audit_module, 'scan_audit_candidates', return_value=notes):
            report = self.audit(limit=10**6)
        self.assertEqual((report['pairs_compared'], report['findings']), (count * (count - 1) // 2, []))
        self.assertLess(tracemalloc.get_traced_memory()[1], 3_000_000)

    def test_secrets_are_masked_before_tokenizing_when_secret_filter_is_on(self):
        key_gh = 'gh' + 'p_' + 'A1b2' * 9
        key_aws = 'AKIA' + 'IOSFODNN7EXAMPLE'
        custom = 'Zx9CorpSecretLiteral99'
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        (self.knowledge / 'deploy-1.md').write_text(
            f'---\ntitle: Deploy {key_aws}\nupdated_at: 2026-09-01\n---\n{self.SHARED}anahtar: {key_aws}\n',
            encoding='utf-8')
        (self.knowledge / 'deploy-2.md').write_text(
            f'---\ntitle: Deploy {key_gh}\nupdated_at: 2026-10-01\n---\n{self.SHARED}token: {key_gh} {custom} canarykelime\n',
            encoding='utf-8')
        # Negative control: with secret_filter off (default), raw terms remain unchanged.
        off_report = self.audit(min_shared=3)
        self.assertIn(key_gh[4:].lower(), json.dumps(off_report))

        (self.vault / '.beyin-preferences.json').write_text('{"secret_filter": true}', encoding='utf-8')
        report = self.audit(min_shared=3)
        dumped = json.dumps(report) + audit_module.format_audit_human(report)
        self.assertEqual(len(report['findings']), 1)
        for leaked in (key_gh[4:].lower(), key_aws.lower(), custom.lower()):
            self.assertNotIn(leaked, dumped.lower())
        self.assertIn('canarykel', dumped.lower())
        # Target-file path outside regular scan folders (daily/) must mask secrets too.
        daily = self.vault / 'daily' / '2026-10-02.md'
        daily.parent.mkdir(parents=True, exist_ok=True)
        daily.write_text(f'---\nupdated_at: 2026-10-02\n---\n{self.SHARED}token: {key_gh}\n', encoding='utf-8')
        target_report = self.audit(target_file='daily/2026-10-02.md', min_shared=3)
        self.assertNotIn(key_gh[4:].lower(), json.dumps(target_report).lower())
        # Damaged secret-patterns.txt fails closed instead of exposing unmasked secrets.
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.audit(min_shared=3)


class AuditReadErrorsTest(unittest.TestCase):
    BODY = 'database deployment protocol testing configuration pipeline reliability\n'
    ERROR = {'error': 'OSError', 'message': 'audit source scan failed'}

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.a = self.write('knowledge/a.md', self.BODY)
        self.b = self.write('knowledge/b.md', self.BODY)
        self.env = isolated_env(self.root / 'home')

    def write(self, relative, body):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
        return path

    def block(self, path):
        if os.name == 'nt':
            self.skipTest('POSIX read permissions required; injected failures cover every platform')
        mode = path.stat().st_mode
        is_dir = path.is_dir()
        path.chmod(0)
        self.addCleanup(path.chmod, mode)
        try:
            list(path.iterdir()) if is_dir else path.read_bytes()
        except PermissionError:
            return mode
        self.skipTest('current user bypasses read permissions')

    def assert_scan_error(self, target=None):
        with self.assertRaises(OSError) as caught:
            audit_module.audit_memory(self.vault, target_file=target)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), self.ERROR['message'])

    def check_installed_failure(self, path):
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.a, self.b)}
        mode = self.block(path)
        for flag in ([], ['--json'], ['--human']):
            with self.subTest(flag=flag):
                result = as_text(run_here(self.vault / 'beyin.py', ['audit', *flag], self.vault, self.env))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                if flag == ['--human']:
                    self.assertIn('İşlem tamamlanamadı: audit source scan failed', result.stderr)
                    self.assertNotIn('hafiza durumu dengeli', result.stderr)
                else:
                    self.assertEqual(json.loads(result.stderr), self.ERROR)
                self.assertNotIn(str(path), result.stderr)
                self.assertNotIn('PermissionError', result.stderr)
        path.chmod(mode)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.a, self.b)})
        self.assertEqual(len(audit_module.audit_memory(self.vault)['findings']), 1)

    def test_installed_unreadable_note_is_not_a_healthy_report(self):
        self.check_installed_failure(self.b)

    def test_installed_unreadable_directory_is_not_an_empty_report(self):
        self.check_installed_failure(self.b.parent)

    def test_late_read_or_enumeration_failure_discards_findings_and_sanitizes_errors(self):
        blocked = self.write('knowledge/c.md', self.BODY)
        target = self.write('archive/target.md', self.BODY)

        def denied(original, forbidden):
            def read(path, *args, **kwargs):
                if Path(path) == forbidden:
                    raise PermissionError('PRIVATE-DIRECTORY-AND-CONTENT-CANARY')
                return original(path, *args, **kwargs)
            return read

        walk = [(str(self.a.parent), [], ['a.md', 'b.md', 'c.md'])]
        with mock.patch.object(Path, 'read_bytes', denied(Path.read_bytes, blocked)), mock.patch.object(os, 'walk', return_value=walk):
            self.assert_scan_error()
        with mock.patch.object(os, 'scandir', denied(os.scandir, self.a.parent)):
            self.assert_scan_error()
        with mock.patch.object(Path, 'read_bytes', denied(Path.read_bytes, target)):
            self.assertEqual(len(audit_module.scan_audit_candidates(self.vault)), 3)
            self.assert_scan_error('archive/target.md')

    def test_excluded_directories_remain_unread_and_invalid_frontmatter_is_skipped(self):
        for name in ('.hidden', 'archive', 'receipts', 'daily', 'node_modules'):
            self.write(name + '/canary.md', 'PRIVATE-CANARY\n')
        self.write('knowledge/bad.md', '---\n{broken json}\n---\n' + self.BODY)
        original = os.scandir

        def guarded(path):
            if Path(path).name in ('.hidden', 'archive', 'receipts', 'daily', 'node_modules'):
                raise AssertionError('excluded directory must not be visited')
            return original(path)

        with mock.patch.object(audit_module.os, 'scandir', guarded):
            report = audit_module.audit_memory(self.vault)
        self.assertEqual(report['notes_scanned'], 2)
        self.assertEqual(len(report['findings']), 1)
        self.assertNotIn('PRIVATE-CANARY', json.dumps(report))

    def test_every_note_unreadable_is_an_error_too(self):
        with mock.patch.object(Path, 'read_bytes', side_effect=OSError('PRIVATE-CANARY')):
            self.assert_scan_error()

    def test_missing_target(self):
        with self.assertRaises(FileNotFoundError):
            audit_module.audit_memory(self.vault, target_file='knowledge/missing.md')


SHARED_LINK_BODY = (
    'mimari veritabani yedekleme replikasyon performans izleme kuyruk '
    'yapilandirma bellek limiti dagitim sureci'
)


class AuditTurkishLinksTest(unittest.TestCase):
    def test_turkish_links_and_dotless_i_matching(self):
        cases = (
            ('İstanbul-Notu.md', 'İstanbul Notu', 'Detay: [[istanbul-notu]]', 1, 0),
            ('istanbul-notu.md', 'istanbul notu', 'Detay: [[İstanbul-Notu]]', 1, 0),
            ('İzmir-Plan.md', 'İzmir Plan', 'Detay: [plan](izmir-plan.md)', 1, 0),
            ('kır.md', 'Kır', 'Alakasiz: [[kir]]', 0, 1),
        )
        for fname, title, link_line, skipped, findings in cases:
            with self.subTest(fname=fname):
                vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
                (vault / 'notes').mkdir()
                (vault / 'notes' / fname).write_text(f'---\ntitle: {title}\n---\n{SHARED_LINK_BODY}\n', encoding='utf-8')
                (vault / 'notes' / 'Ozet.md').write_text(f'---\ntitle: Özet\n---\n{link_line}\n{SHARED_LINK_BODY}\n', encoding='utf-8')
                report = audit_module.audit_memory(vault)
                self.assertEqual((report['linked_pairs_skipped'], len(report['findings'])), (skipped, findings))


class AuditNestedGitTest(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.vault / '.git').mkdir()
        (self.vault / 'notes').mkdir()

    def test_scan_and_target_skip_nested_git_directory_and_git_file_worktree(self):
        (self.vault / 'notes/gercek.md').write_text(f'# Gercek\n{SHARED_LINK_BODY}\n', encoding='utf-8')
        (self.vault / 'clone/.git').mkdir(parents=True)
        (self.vault / 'clone/copy.md').write_text(f'# Clone\n{SHARED_LINK_BODY}\n', encoding='utf-8')
        (self.vault / 'worktree').mkdir()
        (self.vault / 'worktree/.git').write_text('gitdir: ../clone/.git/worktrees/wt\n', encoding='utf-8')
        (self.vault / 'worktree/wt.md').write_text(f'# Worktree\n{SHARED_LINK_BODY}\n', encoding='utf-8')
        report = audit_module.audit_memory(self.vault)
        self.assertEqual((report['notes_scanned'], report['findings']), (1, []))
        for rel in ('clone/copy.md', 'worktree/wt.md'):
            with self.subTest(target=rel), self.assertRaisesRegex(ValueError, 'nested git'):
                audit_module.audit_memory(self.vault, target_file=rel)

    def test_git_tracked_vault_still_audits_normal_notes(self):
        for name in ('ilk', 'ikinci'):
            (self.vault / f'notes/{name}.md').write_text(f'# {name}\n{SHARED_LINK_BODY}\n', encoding='utf-8')
        report = audit_module.audit_memory(self.vault)
        self.assertEqual((report['notes_scanned'], len(report['findings'])), (2, 1))


class TestV3EdgeCasesAndResilience(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')

    def test_frontmatter(self):
        for header in ('title:\n\t- value', 'metadata:\n\tkey: value', 'title:\n\tvalue',
                       'nested:\n  deep:\n    level: 3', 'title: "unclosed', 'key' + ' ' * 50000 + ': value'):
            with self.assertRaises(ValueError):
                parse_frontmatter(f'---\n{header}\n---')
        self.assertEqual(parse_frontmatter('---\ntitle: "A\\tB"\n---')[0]['title'], 'A\tB')

    def test_context_budget_and_mixed_paths(self):
        records = [dict(id='a', source=r'notes\İstanbul.md', text='İstanbul ı İ ğ ş'),
                   dict(id='b', source=r'notes/b\c.md', text='Emoji: 😀')]
        with self.assertRaises(ValueError):
            runtime.pack_context(records, limit=2, budget_chars=-1)
        for budget in (0, 1):
            result = runtime.pack_context(records, limit=2, budget_chars=budget)
            self.assertEqual((result['records'], result['truncated']), ([], True))
        self.assertEqual(len(runtime.pack_context(records, limit=2, budget_chars=8000)['records']), 2)

    def test_decomposed_query(self):
        (self.vault / 'İstanbul_projesi.md').write_text('---\ntitle: İstanbul NFC\n---\nÖzel Türkçe içerik ve projesi.\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        self.assertGreaterEqual(len(engine.store.retrieve(unicodedata.normalize('NFD', 'İstanbul'), limit=5)['records']), 1)

    def test_05_recent_receipts_corrupted_payload_tolerance(self):
        for rid, payload in (('r1', '{invalid}'), ('r2', '{"event_id": "r2", "summary": "test"'), ('r3', '{"event_id": "r3", "summary": "no date"}')):
            self.db.execute('INSERT INTO receipts VALUES (?,?)', (rid, payload))
        result = recent_receipts(self.db, days=7, limit=20)
        self.assertEqual((result['undated_omitted'], len(result['items'])), (3, 0))

    def test_06_malformed_tasks_and_trailing_whitespace(self):
        (self.vault / 'tasks').mkdir(exist_ok=True)
        task_file = self.root / 'task.json'
        task_file.write_text(json.dumps({'source': 'tasks/t1.md', 'text': 'This is a task body.',
                                         'metadata': {'id': 't1', 'status': 'inbox', 'owner': 'jules', 'project': 'test'}}), encoding='utf-8')
        res = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', str(self.vault), '--state', str(self.state), 'task-create', '--file', str(task_file)],
                       self.vault, inherited_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        task_path = self.vault / 'tasks/t1.md'
        self.assertTrue(task_path.exists())
        task_path.write_text(task_path.read_text(encoding='utf-8') + '\n- [ ] Missing date task with trailing whitespace   \n\n- [x] Done missing date task\n', encoding='utf-8')
        self.assertGreaterEqual(SyncEngine(self.vault, self.state).sync()['indexed'], 1)

    def test_08_concurrency_torture_on_compaction(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir(exist_ok=True)
        last_session = companion / 'Last-Session.md'
        (self.state / 'companion-limits.json').write_text(json.dumps({'schema': 1, 'Last-Session.md': 2000, 'Threads.md': 8000}), encoding='utf-8')
        last_session.write_text('# Son oturum\n\n' + '\n\n'.join(
            f'## 2026-10-01 10:{i:02d} · session-{i} · {i:08x}\n- Long summary description for session {i}.' for i in range(40)), encoding='utf-8')
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _: compact_vault(self.vault, self.state, dry_run=False), range(10)))
        self.assertLessEqual(len(last_session.read_text(encoding='utf-8')), 2500)
        self.assertTrue(list((companion / 'Arşiv').glob('*.md')))

    def test_09_disaster_recovery_rebuild_from_markdown(self):
        engine = SyncEngine(self.vault, self.state)
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'tasks').mkdir(exist_ok=True)
        for i in range(15):
            (self.vault / f'notes/note_{i}.md').write_text(f'---\ntitle: Note {i}\ntags: [research, test]\n---\nBody content for note {i}\n', encoding='utf-8')
        for i in range(5):
            (self.vault / f'tasks/task_{i}.md').write_text(f'---\nkind: task\nid: task-{i}\ntitle: Task {i}\nstatus: active\n---\nTask text {i}\n', encoding='utf-8')
        engine.sync()
        db_path = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM records').fetchone()[0], 20)
        db_path.unlink()
        SyncEngine(self.vault, self.state).sync()
        with closing(sqlite3.connect(db_path)) as db2:
            self.assertEqual(db2.execute('SELECT count(*) FROM records').fetchone()[0], 20)

    def test_10_multi_agent_concurrency_revision_and_receipt_conflicts(self):
        store = runtime.MemoryStore(self.state, self.vault)
        (self.vault / 'tasks').mkdir(exist_ok=True)
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'tasks/shared_task.md').write_text('Task body content', encoding='utf-8')
        task = store.ingest({'id': 'shared-task', 'source': 'tasks/shared_task.md', 'kind': 'task',
                             'text': 'Task body content', 'title': 'Shared Task', 'status': 'active', 'revision': 1})
        self.assertEqual(task['revision'], 1)
        self.assertEqual(store.update_task('shared-task', 1, {'status': 'done'})['revision'], 2)
        with self.assertRaises(runtime.RevisionConflict):
            store.update_task('shared-task', 1, {'status': 'inbox'})
        (self.vault / 'notes/reference_note.md').write_text('Common reference note content', encoding='utf-8')
        store.ingest({'id': 'ref-note', 'source': 'notes/reference_note.md', 'kind': 'note', 'text': 'Common reference note content'})
        for harness in runtime.HARNESSES:
            self.assertEqual(store.submit_receipt(f'evt-{harness}', f'Summary by {harness}', ['notes/reference_note.md'], harness).get('status'), 'succeeded')
        with self.assertRaises(runtime.ReceiptConflict):
            store.submit_receipt('evt-claude', 'TAMPERED DIFFERENT SUMMARY', ['notes/reference_note.md'], 'claude')

    def test_11_project_scopes_strict_cross_project_isolation(self):
        (self.vault / 'alpha').mkdir(exist_ok=True)
        (self.vault / 'beta').mkdir(exist_ok=True)
        (self.vault / 'alpha/plan.md').write_text('Alpha secret roadmap and strategy.', encoding='utf-8')
        (self.vault / 'beta/plan.md').write_text('Beta unrelated documentation.', encoding='utf-8')
        (self.vault / runtime.PROJECT_SCOPES_FILE).write_text(
            json.dumps({'folders': {'alpha': 'project-alpha', 'beta': 'project-beta'}, 'shared_unscoped': False}), encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        sources_found = [r['source'] for r in engine.store.retrieve('roadmap documentation', project='project-alpha', limit=5)['records']]
        self.assertIn('alpha/plan.md', sources_found)
        self.assertNotIn('beta/plan.md', sources_found)


if __name__ == '__main__':
    unittest.main()
