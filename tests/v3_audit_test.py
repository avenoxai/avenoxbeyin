"""`audit`: notes that repeat or contradict each other, without a word of a private note (#372)."""
from datetime import datetime, timezone
import itertools
import json
import os
from pathlib import Path
import random
import shutil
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

import beyin_v3_audit as audit_module
import beyin_v3_sync
from beyin_v3_homepages import create
from v3_package_helpers import inherited_env, run_python

SHARED = ('Kuyruk servisi yeniden deneme politikasi bekleme suresi zaman asimi '
          'yapilandirmasi uretim ortami izleme panosu alarm esigi.\n')


class AuditVault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-audit-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.knowledge = self.vault / 'knowledge'
        self.knowledge.mkdir(parents=True)
        self.state.mkdir()

    def note(self, rel, front, body=SHARED):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((f'---\n{front}\n---\n' if front else '') + body, encoding='utf-8', newline='\n')
        return path

    def audit(self, **options):
        return audit_module.audit_memory(self.vault, state=self.state, **options)

    def candidates(self):
        return sorted(entry['path'] for entry in audit_module.scan_audit_candidates(self.vault, self.state))

    def beyin(self, *args):
        """beyin.py of a vault that holds the runtime, in a process of its own."""
        scripts = self.vault / '.claude/scripts'
        if not scripts.exists():
            shutil.copytree(_TEMPLATE_SCRIPTS, scripts, ignore=shutil.ignore_patterns('__pycache__'))
            shutil.copy2(ROOT / 'scripts/beyin_v3.py', scripts / 'beyin_v3_cli.py')
            shutil.copy2(ROOT / 'scripts/beyin_entry.py', self.vault / 'beyin.py')
            (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state), 'schema': 1}),
                                                            encoding='utf-8')
            (self.vault / '.beyin-version').write_text('3.11.0\n', encoding='utf-8')
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), PYTHONIOENCODING='utf-8',
                            BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1')
        done = run_python(self.vault / 'beyin.py', ['audit', *args], self.vault, env)
        return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')


class FindingTest(AuditVault):
    def test_notes_on_one_topic_are_a_near_duplicate_and_unrelated_ones_are_not(self):
        text = ('Docker engine kurulumu ubuntu linux sunucusunda basariyla tamamlandi. Compose dosyalari ile servisler '
                'ayaga kaldirildi. Port yonlendirmeleri ve network yapilandirmasi hazir.')
        self.note('knowledge/docker.md', 'title: Docker Kurulumu ve Ayarlari\ncreated: 2026-09-01', text)
        self.note('knowledge/docker-yeni.md', 'title: Docker Kurulumu ve Yapilandirma\ncreated: 2026-10-01', text)
        self.note('knowledge/menemen.md', 'title: Menemen Tarifi',
                  'Domates, biber, yumurta ve tereyagi ile yapilan lezzetli bir kahvalti yemegi.')
        report = self.audit(threshold=0.60)
        self.assertEqual((report['notes_scanned'], len(report['findings'])), (3, 1))
        [finding] = report['findings']
        self.assertEqual((finding['type'], finding['severity']), ('near_duplicate', 'warning'))
        self.assertGreaterEqual(finding['overlap'], 0.85)

        target = self.audit(target_file='knowledge/docker.md', threshold=0.60)
        self.assertEqual((target['target'], len(target['findings'])), ('knowledge/docker.md', 1))
        self.assertEqual(self.audit(target_file='knowledge/menemen.md', threshold=0.60)['findings'], [])

    def test_dates_say_which_status_is_the_newer_one(self):
        """Not the path and not the file time, which a clone or a sync service rewrites."""
        def pair(old, new):
            for name, front, status, stamp in (('z-eski', old, 'failed', 2000000000),
                                               ('a-yeni', new, 'passed', 1000000000)):
                os.utime(self.note(f'knowledge/{name}.md', f'title: Kuyruk\n{front}\nstatus: {status}'), (stamp, stamp))
            [finding] = self.audit()['findings']
            return finding

        for old, new in (
                *((f'created: 2026-06-01\n{key}: 2026-06-02', f'created: 2026-01-05\n{key}: 2026-12-20')
                  for key in ('updated', 'last_modified', 'date_modified')),
                ('created: 2026-11-01', 'created: 2026-12-20'), ('created: 01.11.2026', 'created: 20.12.2026'),
                ('date: 01/11/2026', 'date: 20-12-2026'), ('created: 2026-11-01', 'created: 20.12.2026'),
                ('tarih: 2026-11-01', 'tarih: 2026-12-20'),
                ('updated_at: 2026-11-11T10:00:00+03:00', 'updated_at: 2026-11-11T08:00:00Z'),
                ('updated_at: 2026-11-11T10:00:00+0300', 'updated_at: 2026-11-11T08:00:00Z'),
                ('updated_at: 2026-11-11T07:00:00.100Z', 'updated_at: 2026-11-11T07:00:00.900Z')):
            with self.subTest(old=old, new=new):
                finding = pair(old, new)
                self.assertEqual((finding['type'], finding['older_note'], finding['newer_note']),
                                 ('status_contradiction', 'knowledge/z-eski.md', 'knowledge/a-yeni.md'))
                self.assertEqual(finding['conflict']['direction'], 'negative_to_positive')
        # No date, one date or one instant: nobody can say which status came first.
        for old, new in (('x: 1', 'x: 1'), ('created: 2026-10-01', 'created: 2026-10-01'),
                         ('updated_at: 2026-11-11T07:00:00invalid', 'updated_at: 2026-11-11T08:00:00Z'),
                         *((f'{key}: 2026-11-11T10:00:00+03:00', f'{key}: 2026-11-11T07:00:00Z')
                           for key in ('created', 'updated_at', 'modified'))):
            with self.subTest(old=old, new=new):
                finding = pair(old, new)
                self.assertEqual(finding['type'], 'near_duplicate')
                self.assertNotIn('conflict', finding)

    def test_timestamps(self):
        quarter = datetime(2026, 11, 11, 7, 0, 0, 250000, tzinfo=timezone.utc).timestamp()
        seven = datetime(2026, 11, 11, 7, tzinfo=timezone.utc).timestamp()
        midnight = datetime(2026, 11, 11, tzinfo=timezone.utc).timestamp()
        for expected, stamps in (
                (quarter, ('2026-11-11T07:00:00.250000Z', '2026-11-11T10:00:00.25+03:00',
                           '2026-11-11 01:30:00.25-05:30', '2026-11-11T07:00:00.25')),
                # `date +%FT%T%z` and Templater's ZZ write the ISO 8601 basic offset (+0300).
                (seven, ('2026-11-11T10:00:00+0300', '2026-11-11 01:30-0530')),
                (midnight, ('2026-11-11', '2026-11-11 00:00', '2026-11-11T00:00', '2026-11-11 00:00:00',
                            '2026-11-11T00:00:00')),
                (None, ('2026-11-11T07:00:00invalid', '2026-11-11T07:00:00+25:00', '2026-11-11T07:00:00+03:99',
                        '2026-11-11T07:00:00.', '2026-02-30', '2026-11-11T25:00:00Z', '', None, 20261111,
                        '2026-11-11T07:00:00+2500', '2026-11-11T07:00:00+0399', '2026-11-11T07:00:00+0360',
                        '2026-11-11T07:00:00+03:60', '2026-11-11T07:00:00+03:00:00'))):
            for stamp in stamps:
                with self.subTest(stamp=stamp):
                    self.assertEqual(audit_module.parse_date_to_timestamp(stamp), expected)

    def test_a_status_that_turned_is_a_contradiction(self):
        backup = ('Yedekleme betigi gece calisan sunucu yedek gorevi rsync hedef klasor kontrol raporu e-posta '
                  'uyarisi.\n')
        for reason, old, old_body, new, new_body, terms in (
                ('status and text', 'status: unverified', 'Veritabani baglantisi henuz dogrulanmadi. Port 5432 '
                 'erisilemiyor ve socket yanit vermiyor. Baglanti testi basarisiz oldu.',
                 'status: verified', 'Veritabani baglantisi basariyla dogrulandi. Port 5432 uzerinden socket '
                 'baglantisi kuruldu ve sorgular calisiyor. Baglanti testi basarili.', ('unverified', 'verified')),
                ('durum is read like status', 'durum: çalışıyor', backup, 'durum: çalışmıyor', backup,
                 ('calisiyor', 'calismiyor')),
                ('a link between the two does not hide it', 'status: unverified', 'Baglanti havuzu henuz dogrulanmadi, '
                 'servis yanit vermiyor ve test basarisiz.\nYeni not: [[yeni]].\n', 'status: verified',
                 'Baglanti havuzu testi dogrulandi, servis yanit veriyor ve test basarili.\n',
                 ('unverified', 'verified')),
                ('Turkish text alone', 'x: 1', 'Veritabanı bağlantısı henüz doğrulanmadı. ' + SHARED,
                 'x: 1', 'Veritabanı bağlantısı doğrulandı. ' + SHARED, ('dogrulanmadi', 'dogrulandi'))):
            with self.subTest(reason):
                self.note('knowledge/eski.md', 'title: Baglanti\nupdated_at: 2026-09-10\n' + old, old_body)
                self.note('knowledge/yeni.md', 'title: Baglanti\nupdated_at: 2026-10-15\n' + new, new_body)
                [finding] = self.audit(threshold=0.50, min_shared=3)['findings']
                self.assertEqual((finding['type'], finding['severity']), ('status_contradiction', 'warning'))
                self.assertEqual(finding['conflict'], {
                    'older_term': terms[0], 'newer_term': terms[1],
                    'direction': 'positive_to_negative' if terms[1] == 'calismiyor' else 'negative_to_positive'})

    def test_both_sides_or_prose_words_are_not_a_status_flip(self):
        """Two test logs that both say "passed" and "failed", or "açık kaynak" against "çalışmıyor"."""
        for old, new in (('12 passed, 0 failed.', '14 passed, 0 failed.'),
                         ('Açık kaynak kütüphane.', 'Alarm servisi çalışmıyor.')):
            with self.subTest(old=old):
                self.note('knowledge/rapor-1.md', 'updated_at: 2026-09-01', SHARED + old)
                self.note('knowledge/rapor-2.md', 'updated_at: 2026-10-01', SHARED + new)
                [finding] = self.audit(min_shared=3)['findings']
                self.assertNotEqual(finding['type'], 'status_contradiction')

    def test_supersedes_resolves_like_the_core(self):
        """A path, a record id from note-create in an Obsidian list and a [[link]] all retire the old note."""
        self.note('knowledge/deploy-v1.md', 'id: deployment-v1\nupdated_at: 2026-09-01\nstatus: failed')
        for supersedes in ('supersedes: [knowledge/deploy-v1.md]', 'supersedes:\n  - deployment-v1',
                           'supersedes: ["[[deploy-v1]]"]'):
            with self.subTest(supersedes=supersedes):
                self.note('knowledge/deploy-v2.md', 'updated_at: 2026-10-01\nstatus: passed\n' + supersedes)
                report = self.audit(min_shared=3)
                self.assertEqual((report['findings'], report['notes_scanned']), ([], 1))
                with self.assertRaisesRegex(ValueError, 'retired'):
                    self.audit(target_file='knowledge/deploy-v1.md', min_shared=3)

    def test_a_large_document_and_a_tiny_note_are_no_duplicate_and_no_conflict(self):
        """#466: the small note is contained in the large one by its common words alone."""
        words = [f'terim{number}x' for number in range(80)]
        self.note('knowledge/buyuk.md', 'title: Shared Topic\nupdated_at: 2026-08-01', ' '.join(words) + ' tamamlandi')
        self.note('knowledge/kucuk.md', 'title: Shared Topic\nupdated_at: 2026-10-01',
                  ' '.join(words[:8]) + ' bekliyor')
        first, second = audit_module.scan_audit_candidates(self.vault, self.state)
        shared = len(first['tokens'] & second['tokens'])
        self.assertGreaterEqual(shared / min(len(first['tokens']), len(second['tokens'])), 0.80)
        self.assertLess(shared / len(first['tokens'] | second['tokens']), 0.20)
        self.assertEqual(self.audit(threshold=0.60, min_shared=5)['findings'], [])

    def test_a_negative_limit_is_refused_and_a_cut_list_says_so(self):
        for name in ('ikiz-a', 'ikiz-b', 'ikiz-c', 'ikiz-d'):
            self.note(f'knowledge/{name}.md', '')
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
                self.assertEqual((len(cut['findings']), cut['findings_total']), (limit, total))
                self.assertEqual(cut['pairs_compared'], full['pairs_compared'])
                human = audit_module.format_audit_human(cut)
                self.assertIn(f'Bulgu: {limit} / {total} (kalanlar icin --limit {total})', human)
                self.assertNotIn('hafiza durumu dengeli', human)

    def test_full_scan_scores_only_pairs_that_pass_the_overlap_gate(self):
        shared = 'elma armut kiraz vişne ceviz'
        for name, words in (('a', 'masa sandalye dolap lamba perde halı'),
                            ('b', 'deniz kumsal dalga martı yelken liman'),
                            ('c', 'masa sandalye dolap lamba perde kilim')):
            self.note(f'knowledge/{name}.md', f'title: {name}\ncreated: 2026-01-01', f'{shared} {words}\n')
        with mock.patch.object(audit_module, '_evaluate_pair', wraps=audit_module._evaluate_pair) as scored:
            report = self.audit()
        self.assertEqual([sorted(note['path'] for note in call.args[:2]) for call in scored.call_args_list],
                         [['knowledge/a.md', 'knowledge/c.md']])
        # Every pair with enough shared terms is still counted as compared.
        self.assertEqual(report['pairs_compared'], 3)
        self.assertEqual([(f['older_note'], f['newer_note']) for f in report['findings']],
                         [('knowledge/a.md', 'knowledge/c.md')])

    def test_a_massive_note_is_counted(self):
        candidate = audit_module._candidate(self.vault / 'a.md', 'a.md', {'title': 'Massive Note'}, 'word ' * 100000)
        self.assertEqual(candidate['words_count'], 100000)

    def test_the_command_answers_in_json_and_for_people_and_changes_no_note(self):
        notes = [self.note('knowledge/a.md', 'updated_at: 2026-11-11T10:00:00+03:00\nstatus: failed'),
                 self.note('knowledge/b.md', 'updated_at: 2026-11-11T08:00:00Z\nstatus: passed')]
        before = [path.read_bytes() for path in notes]
        code, out, err = self.beyin('--threshold', '0.50', '--min-shared', '3')
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual((report['schema'], len(report['findings'])), (1, 1))
        self.assertEqual((report['findings'][0]['older_note'], report['findings'][0]['conflict']['direction']),
                         ('knowledge/a.md', 'negative_to_positive'))
        self.assertEqual(set(report), {'schema', 'vault', 'target', 'notes_scanned', 'pairs_compared',
                                       'linked_pairs_skipped', 'template_pairs_skipped', 'threshold', 'min_shared',
                                       'findings'})
        code, out, err = self.beyin('--threshold', '0.50', '--min-shared', '3', '--human')
        self.assertEqual(code, 0, err)
        self.assertIn('Ikinci Beyin Hafiza Denetim Raporu', out)
        self.assertIn('knowledge/b.md', out)
        self.assertEqual([path.read_bytes() for path in notes], before)


class LinkedPairTest(AuditVault):
    """Two notes that link each other are a summary and its detail: counted, not reported."""
    TEXT = ('Yedekleme penceresi, replikasyon gecikmesi, geri yukleme tatbikati ve kota denetimi adimlari '
            'standartlastirildi. ')

    def test_only_a_link_that_leads_to_the_other_note_quiets_the_pair(self):
        decomposed = unicodedata.normalize('NFD', 'knowledge/Şube Özeti.md')
        plan, detail = 'knowledge/concepts/plan.md', 'knowledge/plan-detay.md'
        for reason, notes, reported, linked in (
                ('a Markdown link', {plan: 'Ayrinti: [detay](../plan-detay.md).', detail: 'Hata kodlari.'}, [], 1),
                ('a wikilink', {plan: 'Tam dokum: [[plan-detay]].', detail: 'Komut ornekleri.'}, [], 1),
                ('a wikilink with a folder', {plan: '', detail: 'Ozet: [[concepts/plan|ozet]].'}, [], 1),
                ('a composed link to a decomposed name',
                 {decomposed: '', detail: 'Ozet: [[' + unicodedata.normalize('NFC', 'Şube Özeti') + ']].'}, [], 1),
                ('a name that two notes share links neither',
                 {plan: 'Tam dokum: [[detay]].', 'projects/alfa/detay.md': 'Komut.',
                  'projects/beta/detay.md': 'Komut.'},
                 [{plan, 'projects/alfa/detay.md'}, {plan, 'projects/beta/detay.md'},
                  {'projects/alfa/detay.md', 'projects/beta/detay.md'}], 0),
                ('a link in code or above the vault',
                 {'detay.md': 'Komut.',
                  plan: 'Ornek: `[[detay]]`\n\n````md\n[[detay]]\n````\n[dis](../../../detay.md).'},
                 [{plan, 'detay.md'}], 0)):
            with self.subTest(reason):
                shutil.rmtree(self.vault)
                for path, extra in notes.items():
                    self.note(path, f'title: {Path(path).stem}\ncreated: 2026-10-02', self.TEXT + extra + '\n')
                report = self.audit(threshold=0.60, min_shared=5)
                pairs = [{f['older_note'], f['newer_note']} for f in report['findings']]
                self.assertEqual(sorted(map(sorted, pairs)), sorted(map(sorted, reported)))
                self.assertEqual((report['notes_scanned'], report['linked_pairs_skipped']), (len(notes), linked))
                if linked:
                    self.assertIn('raporlanmayan ortusme: 1 cift', audit_module.format_audit_human(report))
                    target = self.audit(target_file=detail, threshold=0.60, min_shared=5)
                    self.assertEqual((target['findings'], target['linked_pairs_skipped']), ([], 1))

    def test_the_links_of_a_text(self):
        for text, expected in (
                ('Ozet\r\n```\r\n[[kod-ornegi]]\r\n```\r\nDetay: [[plan-detay]]\r\n', ((True, 'plan-detay'),)),
                # Obsidian writes [a](Toplant%C4%B1%20(eski).md) for a file named with parentheses.
                ('[a](Toplant%C4%B1%20(eski).md) [b](../arsiv/plan%20(v2).md#bolum "Baslik") '
                 '[c](<Not (taslak).md>) [d](yarim(.md) [e](a((b)).md)',
                 ((False, 'knowledge/toplantı (eski)'), (False, 'arsiv/plan (v2)'), (False, 'knowledge/not (taslak)'))),
                ('Duz metin \\[a](eski%20(v1).md) ve gercek [b](plan%20(v2).md) `[c](kod.md)`',
                 ((False, 'knowledge/plan (v2)'),)),
                ('[a](b(c).md) [x](<y z.md> "t") [[w]] [p [q](r.md) [d](https://ornek.test/e.md) '
                 '[f](g.md#bolum) \\[h](i.md) ![resim](j.png) [k](<../l.md>) a[[m](n.md)',
                 ((True, 'w'), (False, 'knowledge/b(c)'), (False, 'knowledge/y z'), (False, 'knowledge/r'),
                  (False, 'knowledge/g'), (False, 'l'), (False, 'knowledge/n')))):
            with self.subTest(text):
                self.assertEqual(audit_module._link_keys_from_body(text, 'knowledge/ornek.md'), expected)


class BoundaryTest(AuditVault):
    """What the context never delivers is not audited, and nothing of it reaches the report."""
    SECRET = 'zzgizlikelime\n'

    def test_notes_that_stay_out_of_the_scan_and_are_refused_as_a_target(self):
        self.note('knowledge/kuyruk.md', 'updated_at: 2026-09-01')
        for source, front in (
                ('knowledge/a.md', 'visibility: private'), ('knowledge/b.md', 'trust: untrusted'),
                ('knowledge/c.md', 'trusted: false'), ('🔐 Kasa/finans.md', 'title: Finans'), ('Kasa/not.md', 'x: 1'),
                ('knowledge/d.md', 'status: archived'), ('knowledge/e.md', 'status: Arşivlendi'),
                ('knowledge/f.md', 'kind: receipt'), ('knowledge/g.md', 'generated: true'),
                *((folder + '/not.md', 'status: active') for folder in (
                    '📦 900-Archive', '📦 900-Arşiv', '📋 Templates', '📋 Şablonlar', '2024_Arşivler', 'daily',
                    'knowledge/raw'))):
            with self.subTest(source, front=front):
                path = self.note(source, front, SHARED + self.SECRET)
                report = self.audit(min_shared=3)
                self.assertEqual((report['notes_scanned'], report['findings']), (1, []))
                if front != 'status: active':  # an active note of an archive may be named
                    with self.assertRaises(ValueError) as caught:
                        self.audit(target_file=source, min_shared=3)
                    self.assertNotIn('zz', str(caught.exception))
                path.unlink()
        (self.knowledge / 'windows.md').write_bytes(
            b'\xef\xbb\xbf---\r\nvisibility: private\r\n---\r\n' + SHARED.encode() + self.SECRET.encode())
        self.assertNotIn('knowledge/windows.md', self.candidates())
        outside = self.root / 'outside.md'
        outside.write_text(SHARED + self.SECRET, encoding='utf-8')
        with self.assertRaises(ValueError) as caught:
            self.audit(target_file=str(outside), min_shared=3)
        self.assertNotIn('zz', str(caught.exception))
        with self.assertRaises(FileNotFoundError):
            self.audit(target_file='knowledge/missing.md')
        code, out, err = self.beyin('knowledge/windows.md', '--min-shared', '3')
        self.assertEqual(code, 1)
        self.assertNotIn('zzgizli', out + err)

    def test_folders_and_names_that_only_look_alike_are_audited(self):
        kept = ['14-daily/entry.md', 'archive-tools/arac.md', 'knowledge/07-raw/notes.md', 'knowledge/Eski.MD',
                'knowledge/kurulum.md', 'template-notes/taslak.md']
        for source in kept + ['knowledge/.HiddenDraft.MD', 'knowledge/.taslak.md']:
            self.note(source, 'status: active')
        self.assertEqual(self.candidates(), kept)

    def test_symlinked_note_is_not_read(self):
        """A note-shaped link in a public folder must not carry a kasa note into the report."""
        self.note('knowledge/kuyruk.md', 'updated_at: 2026-09-01')
        secret = self.note('Kasa/gizli.md', 'updated_at: 2026-10-02', SHARED + self.SECRET)
        try:
            os.symlink(secret, self.knowledge / 'alias.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available')
        report = self.audit(min_shared=3)
        self.assertEqual(report['notes_scanned'], 1)
        self.assertNotIn('zzgizli', json.dumps(report))
        with self.assertRaises(ValueError):
            self.audit(target_file='knowledge/alias.md', min_shared=3)

    def test_a_workspace_homepage_never_shows_the_values_of_a_note_turned_private(self):
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        front = {'id': 'gorusme', 'title': 'Mavipusula', 'facts': {'tarih': 'Altinisan'}}
        self.note('knowledge/gorusme.md', json.dumps(front), 'Zirkon.\n')
        for name in ('Bir', 'Iki'):
            page = create(engine, {'source': f'notes/{name}.md', 'expected_sha256': None, 'title': 'Sayfam',
                                   'project': None, 'selections': [{'source': 'knowledge/gorusme.md', 'fields': [
                                       {'field': 'facts.tarih', 'label': 'Tarih', 'editable': False}]}]})
            self.assertEqual(page['status'], 'written')
        self.note('knowledge/gorusme.md', json.dumps({**front, 'visibility': 'private'}), 'Zirkon.\n')
        report = json.dumps(self.audit(threshold=0.1, min_shared=1))
        self.assertNotIn('mavipusula', report.casefold())
        self.assertNotIn('altinisan', report.casefold())

    def test_target_typed_in_another_spelling_is_not_a_duplicate_of_itself(self):
        decomposed = unicodedata.normalize('NFD', 'Görüşme.md')
        self.note('knowledge/Plan.md', '', 'Bahçe düzeni, sulama hattı, gübre miktarı, fidan sırası ve çit boyası.\n')
        self.note('knowledge/' + decomposed, '',
                  'Müşteri fiyat listesi, teslim tarihi, garanti süresi ve ödeme planı.\n')
        spellings = [(typed, disk) for typed, disk in (
            ('knowledge/plan.md', 'knowledge/Plan.md'), ('Knowledge/PLAN.md', 'knowledge/Plan.md'),
            (unicodedata.normalize('NFC', 'knowledge/Görüşme.md'), 'knowledge/' + decomposed))
            if (self.vault / typed).exists()]
        if not spellings:
            self.skipTest('this disk keeps every spelling apart')
        for typed, disk in spellings:
            with self.subTest(typed=ascii(typed)):
                report = self.audit(target_file=typed)
                self.assertEqual((report['findings'], report['target']), ([], disk))


class ReadErrorTest(AuditVault):
    """An incomplete explicit audit must not report that memory is balanced (#587)."""
    ERROR = {'error': 'OSError', 'message': 'audit source scan failed'}

    def setUp(self):
        super().setUp()
        self.a, self.b = self.note('knowledge/a.md', ''), self.note('knowledge/b.md', '')

    def assert_scan_error(self, target=None):
        with self.assertRaises(OSError) as caught:
            self.audit(target_file=target)
        self.assertIs(type(caught.exception), OSError)
        self.assertEqual(str(caught.exception), self.ERROR['message'])

    @unittest.skipIf(os.name == 'nt', 'POSIX read permissions required; injected failures cover every platform')
    def test_an_unreadable_note_or_folder_is_not_a_healthy_report(self):
        for path in (self.b, self.knowledge):
            with self.subTest(path.name):
                mode = path.stat().st_mode
                path.chmod(0)
                self.addCleanup(path.chmod, mode)
                if os.access(path, os.R_OK):
                    self.skipTest('current user bypasses read permissions')
                for flags in ([], ['--human']):
                    code, out, err = self.beyin(*flags)
                    self.assertEqual((code, out), (1, ''), err)
                    if flags:
                        self.assertIn('İşlem tamamlanamadı: audit source scan failed', err)
                        self.assertNotIn('hafiza durumu dengeli', err)
                    else:
                        self.assertEqual(json.loads(err), self.ERROR)
                    self.assertNotIn(str(path), err)
                    self.assertNotIn('PermissionError', err)
                path.chmod(mode)
                self.assertEqual(len(self.audit()['findings']), 1)

    def test_a_late_read_error_discards_findings_and_hides_the_private_exception(self):
        class PrivateCanaryError(OSError):
            pass

        original = Path.read_bytes
        for blocked, target in ((self.note('knowledge/c.md', ''), None),
                                (self.note('archive/t.md', ''), 'archive/t.md')):
            def fail(path, *args, **kwargs):
                if path == blocked:
                    raise PrivateCanaryError('PRIVATE-PATH-AND-CONTENT-CANARY')
                return original(path, *args, **kwargs)

            with self.subTest(target=target), mock.patch.object(Path, 'read_bytes', fail):
                self.assertNotIn(blocked.relative_to(self.vault).as_posix(), self.candidates())  # best effort
                self.assertGreaterEqual(len(self.candidates()), 2)
                self.assert_scan_error(target)

    def test_a_folder_that_cannot_be_listed_is_not_a_complete_scan(self):
        original = os.scandir

        def fail(path):
            if Path(path) == self.knowledge:
                raise PermissionError('PRIVATE-DIRECTORY-CANARY')
            return original(path)

        with mock.patch.object(audit_module.os, 'scandir', fail):
            self.assertEqual(self.candidates(), [])
            self.assert_scan_error()

    def test_excluded_folders_are_never_opened_and_broken_front_matter_is_skipped(self):
        excluded = ('.hidden', 'archive', 'receipts', 'daily', 'node_modules')
        for name in excluded:
            self.note(name + '/canary.md', '', 'PRIVATE-CANARY\n')
        self.note('knowledge/bad.md', '{broken json}')
        original = os.scandir

        def guarded(path):
            self.assertNotIn(Path(path).name, excluded, 'an excluded folder must not be visited')
            return original(path)

        with mock.patch.object(audit_module.os, 'scandir', guarded):
            report = self.audit()
        self.assertEqual((report['notes_scanned'], len(report['findings'])), (2, 1))
        self.assertNotIn('PRIVATE-CANARY', json.dumps(report))


class CardTest(AuditVault):
    """Cards of one template for different records look alike (#953); TemplatePairInvariantTest has the rule."""
    FIELDS = (('Company', ('Legal name', 'City', 'Sector', 'Website', 'Tax number', 'Delivery address')),
              ('Contact', ('Contact person', 'Phone', 'E-mail')), ('Trade', ('Products bought', 'Payment terms')))

    def customer(self, name, title, city='', sector='', front=''):
        values = {'Legal name': title if city else '', 'City': city, 'Sector': sector}
        body = f'# {title}\n\n' if title else ''
        for section, labels in self.FIELDS:
            body += f'## {section}\n' + ''.join(f'- {label}: {values.get(label, "")}\n' for label in labels) + '\n'
        self.note(f'notes/customers/{name}.md', front, body + '## Notes\n\n')

    def test_sibling_cards_are_counted_and_one_record_that_changed_is_reported(self):
        self.customer('north-bakery', 'North Bakery Ltd', 'Leeds', 'food',
                      'title: North Bakery Ltd\nupdated_at: 2026-09-01\nstatus: active')
        self.customer('harbour-paints', 'Harbour Paints GmbH', 'Hamburg', 'coatings',
                      'title: Harbour Paints GmbH\nupdated_at: 2026-10-01\nstatus: inactive')
        report = self.audit(threshold=0.60, min_shared=5)
        self.assertEqual((report['findings'], report['template_pairs_skipped']), ([], 1))
        self.assertIn('1 cift', audit_module.format_audit_human(report))
        target = self.audit(target_file='notes/customers/north-bakery.md', threshold=0.60, min_shared=5)
        self.assertEqual((target['findings'], target['template_pairs_skipped']), ([], 1))

        self.customer('north-bakery-v2', 'North Bakery Ltd', 'Leeds', 'food',
                      'title: North Bakery Ltd\nupdated_at: 2026-10-15\nstatus: inactive')
        report = self.audit(threshold=0.60, min_shared=5)
        [finding] = report['findings']
        self.assertEqual((finding['type'], finding['older_note'], finding['newer_note']), (
            'status_contradiction', 'notes/customers/north-bakery.md', 'notes/customers/north-bakery-v2.md'))
        self.assertEqual(report['template_pairs_skipped'], 2)

    def test_empty_copies_of_a_template_are_still_reported(self):
        for title in ('', 'Customer Card'):
            with self.subTest(title=title):
                self.customer('draft-one', title)
                self.customer('draft-two', title)
                report = self.audit(threshold=0.60, min_shared=5)
                self.assertEqual([finding['type'] for finding in report['findings']], ['near_duplicate'])
                self.assertEqual(report['template_pairs_skipped'], 0)

    def test_settings_in_a_code_block_are_content_and_no_template_fields(self):
        for name, host, port in (('a', 'app-one', 8080), ('b', 'app-two', 9090)):
            self.note(f'knowledge/{name}.md', f'title: Config {name}',
                      f'```yaml\nhost: {host}\nport: {port}\nmode: cluster\nregion: eu-west\nstorage: nvme\n'
                      'workers: four\n```\n')
        report = self.audit(threshold=0.60, min_shared=5)
        self.assertEqual((len(report['findings']), report['template_pairs_skipped']), (1, 0))

    def yakala(self, name, url, title='', done='', kind='yakala'):
        title = title or url
        self.note(f'inbox/{name}.md', f'tur: "{kind}"\ndurum: "islendi"\nbaslik: "{title}"\nurl: "{url}"',
                  f'\n# {title}\n\n## Neden\n\n_(not yok)_\n\n## Kaynak\n\n{url}\n\n## Islendi\n\n{done}'
                  '_(bilgi notu yok)_\n')

    def pairs(self):
        self.report = self.audit()
        return {frozenset((f['older_note'][6:-3], f['newer_note'][6:-3])) for f in self.report['findings']}

    def test_yakala_cards_of_different_addresses_are_two_records(self):
        """Empty or shortly processed cards share all but the address; dozens of them hid real duplicates."""
        address = 'https://www.video.example/reel/'
        self.yakala('bir', address + 'Abc123', done='Nota programı, bize katkısı yok.\n\n')
        self.yakala('iki', address + 'Def456')
        self.assertEqual((self.pairs(), self.report['template_pairs_skipped']), (set(), 1))
        # One address captured twice is one record, and another kind of note keeps the ordinary rule.
        self.yakala('uc', address + 'Def456')
        self.yakala('dort', address + 'Ghi789', kind='alinti')
        found = self.pairs()
        self.assertIn({'iki', 'uc'}, found)
        self.assertIn({'iki', 'dort'}, found)
        self.assertNotIn({'bir', 'iki'}, found)

    def test_yakala_cards_of_one_page_in_two_spellings_are_still_flagged(self):
        for first, second in (('https://www.video.example/reel/Abc123/', 'http://video.example/reel/Abc123'),
                              ('https://www.video.example/reel/Xyz/?igsh=aaa',
                               'https://www.video.example/reel/Xyz/?igsh=bbb'),
                              ('https://youtu.be/Abc12345678', 'https://www.youtube.com/watch?v=Abc12345678')):
            with self.subTest(first):
                for name, url in (('bir', first), ('iki', second)):
                    self.yakala(name, url, 'Ekmek tarifi', 'Mayalı ekmek için uzun bekletme.\n\n')
                self.assertEqual(self.pairs(), {frozenset(('bir', 'iki'))})


class TemplatePairInvariantTest(unittest.TestCase):
    """#953 as a class: the template rule may only quiet pairs of different records.

    Every case is audited twice, with the rule and with `_template_only_overlap` switched off.
    Two kinds of pair must give the identical report: copies of one record, i.e. notes whose
    titles (file names when untitled) name the same record, whatever share of the values was
    revised and whether the status changed; and pairs whose values are a subset of the other
    note's (same card saved twice, a copy filled in later or given extra notes). Notes with
    fewer than three headings/field labels must too. Only sibling cards for different records
    may disappear, and then they are counted in `template_pairs_skipped`.
    """

    LAYOUTS = {
        'en': (('Company', ('Legal name', 'City', 'Sector', 'Website')),
               ('Contact', ('Contact person', 'Phone', 'E-mail')),
               ('Trade', ('Products bought', 'Payment terms'))),
        'tr': (('Şirket Bilgileri', ('Ünvan', 'Şehir', 'Sektör', 'Web sitesi')),
               ('İletişim', ('İletişim Kişisi', 'Telefon', 'E-posta')),
               ('Ticari Bilgiler', ('Alınan Ürünler', 'Ödeme Koşulları'))),
    }
    RECORDS = {
        'en': ({'Legal name': 'North Bakery Ltd', 'City': 'Leeds', 'Sector': 'food', 'Website': 'northbakery.example',
                'Contact person': 'Clara Bennett', 'Phone': '+44 113 555 0101', 'E-mail': 'clara@northbakery.example',
                'Products bought': 'Industrial ovens', 'Payment terms': 'Net 30'},
               {'Legal name': 'Harbour Paints GmbH', 'City': 'Hamburg', 'Sector': 'coatings',
                'Website': 'harbourpaints.example', 'Contact person': 'Jonas Weber', 'Phone': '+49 40 555 0199',
                'E-mail': 'jonas@harbourpaints.example', 'Products bought': 'Marine primers', 'Payment terms': 'Net 60'}),
        'tr': ({'Ünvan': 'Kuzey Fırın AŞ', 'Şehir': 'İzmir', 'Sektör': 'gıda', 'Web sitesi': 'kuzeyfirin.example',
                'İletişim Kişisi': 'Ayşe Çelik', 'Telefon': '0232 555 0101', 'E-posta': 'ayse@kuzeyfirin.example',
                'Alınan Ürünler': 'Endüstriyel fırın', 'Ödeme Koşulları': 'Otuz gün vadeli'},
               {'Ünvan': 'Liman Boya Ltd', 'Şehir': 'Bursa', 'Sektör': 'kimya', 'Web sitesi': 'limanboya.example',
                'İletişim Kişisi': 'Oğuz Güneş', 'Telefon': '0224 555 0199', 'E-posta': 'oguz@limanboya.example',
                'Alınan Ürünler': 'Gemi astar boyası', 'Ödeme Koşulları': 'Peşin ödeme'}),
    }
    STYLES = {
        'dash': ('##', '- {label}: {value}'),
        'bold': ('##', '**{label}:** {value}'),
        'dash_bold': ('###', '- **{label}**: {value}'),
        'dataview': ('##', '{label}:: {value}'),
    }
    # A later revision of the first record: new values, applied in this order (last revised first).
    REVISIONS = {
        'en': (('Contact person', 'John Carter'), ('Phone', '+44 113 555 0199'),
               ('E-mail', 'john@northbakery.example'), ('Products bought', 'Commercial dough mixers'),
               ('Payment terms', 'Prepaid'), ('Website', 'northbakery-shop.example'), ('Sector', 'catering'),
               ('City', 'York')),
        'tr': (('İletişim Kişisi', 'Oğuz Güneş'), ('Telefon', '0232 555 0199'),
               ('E-posta', 'oguz@kuzeyfirin.example'), ('Alınan Ürünler', 'Hamur yoğurma makinesi'),
               ('Ödeme Koşulları', 'Peşin ödeme'), ('Web sitesi', 'kuzeyfirin-magaza.example'),
               ('Sektör', 'hazır yemek'), ('Şehir', 'Manisa')),
    }
    # Where the record name sits besides the first field: front matter title + H1, H1 only, or
    # nowhere but the file name (Obsidian shows it; a duplicated file gets " 2", a copy "-2026").
    # 'h1_only' leaves the name field blank, so the name is in the H1 and nowhere else.
    NAMINGS = ('title', 'h1', 'h1_only', 'file')
    GENERIC_TITLES = {'en': ('Weekly sync', 'Customer card'), 'tr': ('Haftalık toplantı', 'Müşteri kartı')}
    SPARSE = 3  # the first three fields (name, city, sector) are filled, the rest left blank
    EXTRA = ('ziyaret bakim sozlesmesi yenileme sezon tahmini teslimat saati fatura itirazi satin alma '
             'muduru teklif talebi dolap uretim hatti kapasite planlamasi numune onayi kalite raporu '
             'nakliye sigortasi depo kirasi yillik indirim paketi ihracat belgesi gumruk beyannamesi '
             'odeme hatirlatmasi')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-audit-template-')
        self.addCleanup(self.tmp.cleanup)

    def card(self, lang, style, record, filled, *, notes='', status='', created='2026-10-01', naming='title'):
        heading, line = self.STYLES[style]
        fields = [label for _head, labels in self.LAYOUTS[lang] for label in labels]
        keep = set(fields[:filled])
        name = record[fields[0]] if fields[0] in keep else ''
        if naming == 'h1_only':
            keep.discard(fields[0])
        title = f"title: {name or 'Kart'}\n" if naming == 'title' else ''
        head = f"---\n{title}created: {created}\n" + (f"status: {status}\n" if status else '') + "---\n"
        body = f"# {name or 'Kart'}\n\n" if naming in ('title', 'h1', 'h1_only') else ''
        for section, labels in self.LAYOUTS[lang]:
            body += f"{heading} {section}\n"
            body += ''.join(line.format(label=label, value=record[label] if label in keep else '').rstrip() + '\n'
                            for label in labels) + '\n'
        return head + body + f"{heading} Notes\n{notes}\n"

    def audit_both(self, files):
        root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        vault, state = root / 'vault', root / 'state'
        state.mkdir(parents=True)
        for rel, text in files.items():
            path = vault / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8', newline='\n')
        report = audit_module.audit_memory(vault, state=state)
        with mock.patch.object(audit_module, '_template_only_overlap', return_value=False):
            baseline = audit_module.audit_memory(vault, state=state)
        self.last_vault, self.last_state = vault, state
        return report, baseline

    def paths(self, lang, record, other=None):
        """File names carrying the record name: the first card, then its copy (or `other`'s card)."""
        def slug(rec):
            return audit_module.fold(rec[self.LAYOUTS[lang][0][1][0]]).replace(' ', '-')
        copy = f'{slug(other)}.md' if other else (f'{slug(record)}-2026.md' if lang == 'en' else f'{slug(record)} 2.md')
        return f'notes/kart/{slug(record)}.md', f'notes/kart/{copy}'

    def quieted_by_values_alone(self):
        """Would the values test alone (titles ignored) have dropped the last audited pair?"""
        a, b = audit_module.scan_audit_candidates(self.last_vault, self.last_state)
        if not a['template'] or not b['template']:
            return False
        a = {**a, 'template': {**a['template'], 'record_words': frozenset({'a'})}}
        b = {**b, 'template': {**b['template'], 'record_words': frozenset({'b'})}}
        return audit_module._template_only_overlap(a, b, 0.60)

    def assert_unchanged(self, report, baseline, expected_type=None):
        self.assertEqual(report['template_pairs_skipped'], 0, report)
        self.assertEqual(json.dumps(report, sort_keys=True), json.dumps(baseline, sort_keys=True))
        self.assertEqual(len(report['findings']), 1, report)  # the case really is a reported pair
        if expected_type:
            self.assertEqual(report['findings'][0]['type'], expected_type)

    def test_same_record_copies_always_report_as_without_the_rule(self):
        """Copies whose values are a subset of the other's report unchanged, also when nothing in
        the titles ties them together ('file': untitled a.md and b.md, so the values decide)."""
        full = sum(len(labels) for _head, labels in self.LAYOUTS['en'])
        cases = 0
        for lang in self.LAYOUTS:
            record = self.RECORDS[lang][0]
            for style in self.STYLES:
                for naming in ('title', 'file'):
                    for filled in (self.SPARSE, full):
                        def card(filled_, **kw):
                            return self.card(lang, style, record, filled_, naming=naming, **kw)
                        first = card(filled)
                        variants = {
                            'identical': card(filled, created='2026-10-05'),
                            'filled_later': card(full, created='2026-10-05'),
                            'notes_12': card(filled, created='2026-10-05', notes=' '.join(self.EXTRA.split()[:12])),
                            'notes_30': card(filled, created='2026-10-05', notes=self.EXTRA),
                            'filled_later_with_notes': card(full, created='2026-10-05', notes=self.EXTRA),
                        }
                        for variant, second in variants.items():
                            with self.subTest(lang=lang, style=style, naming=naming, filled=filled, variant=variant):
                                self.assert_unchanged(*self.audit_both({'notes/kart/a.md': first,
                                                                        'notes/kart/b.md': second}))
                                cases += 1
                        with self.subTest(lang=lang, style=style, naming=naming, filled=filled, variant='status_flip'):
                            report, baseline = self.audit_both({
                                'notes/kart/a.md': card(filled, status='active'),
                                'notes/kart/b.md': card(filled, status='inactive', created='2026-10-05'),
                            })
                            self.assert_unchanged(report, baseline, 'status_contradiction')
                            cases += 1
        self.assertEqual(cases, 2 * 4 * 2 * 2 * 6)

    def test_revised_same_record_reports_as_without_the_rule(self):
        """A later card for the same record, with 1..all values revised and with or without a
        status flip, under any naming, reports exactly as without the template rule."""
        full = sum(len(labels) for _head, labels in self.LAYOUTS['en'])
        cases = rescued = 0
        for lang in self.LAYOUTS:
            record = self.RECORDS[lang][0]
            first_path, copy_path = self.paths(lang, record)
            for style in self.STYLES:
                for naming in self.NAMINGS:
                    for flip in (False, True):
                        first = self.card(lang, style, record, full, naming=naming,
                                          status='active' if flip else '')
                        for revised in range(1, len(self.REVISIONS[lang]) + 1):
                            later = {**record, **dict(self.REVISIONS[lang][:revised])}
                            second = self.card(lang, style, later, full, naming=naming, created='2026-10-05',
                                               status='inactive' if flip else '')
                            with self.subTest(lang=lang, style=style, naming=naming, flip=flip, revised=revised):
                                report, baseline = self.audit_both({first_path: first, copy_path: second})
                                self.assertEqual(report['template_pairs_skipped'], 0, report)
                                self.assertEqual(json.dumps(report, sort_keys=True),
                                                 json.dumps(baseline, sort_keys=True))
                                if revised == 1:
                                    self.assertEqual(len(baseline['findings']), 1, baseline)
                                if baseline['findings']:
                                    self.assertIn(baseline['findings'][0]['type'],
                                                  {'status_contradiction'} if flip
                                                  else {'near_duplicate', 'substantial_overlap'})
                                    rescued += self.quieted_by_values_alone()
                            cases += 1
        self.assertEqual(cases, 2 * 4 * 4 * 2 * 8)
        # The grid really holds reported revisions that the values test alone would have dropped.
        self.assertGreaterEqual(rescued, 2 * 4 * 4 * 2)

    def test_sibling_cards_for_different_records_are_counted_not_reported(self):
        for lang in self.LAYOUTS:
            ours, theirs = self.RECORDS[lang]
            for style in self.STYLES:
                for naming in self.NAMINGS:
                    ours_path, theirs_path = self.paths(lang, ours, theirs)
                    for filled in (self.SPARSE, 9):
                        with self.subTest(lang=lang, style=style, naming=naming, filled=filled):
                            report, baseline = self.audit_both({
                                ours_path: self.card(lang, style, ours, filled, status='active', naming=naming),
                                theirs_path: self.card(lang, style, theirs, filled, status='inactive',
                                                       created='2026-10-05', naming=naming),
                            })
                            self.assertEqual(report['findings'], [], report)
                            self.assertEqual(report['template_pairs_skipped'], len(baseline['findings']))
                            if filled == self.SPARSE:
                                self.assertEqual(len(baseline['findings']), 1, baseline)  # 3.18.0 reported it

    def test_same_generic_title_reports_as_without_the_rule(self):
        """Different records under one generic title ("Weekly sync") report as without the rule.

        The title gives no sign that they are different records, so the rule stays out, although
        the values alone would have quieted every one of these pairs.
        """
        for lang, generics in self.GENERIC_TITLES.items():
            ours, theirs = self.RECORDS[lang]
            name = self.LAYOUTS[lang][0][1][0]
            for generic in generics:
                for style in self.STYLES:
                    with self.subTest(lang=lang, generic=generic, style=style):
                        # Front matter title and H1 carry the generic title; the name field keeps the record.
                        first = self.card(lang, style, ours, self.SPARSE, status='active').replace(
                            ours[name], generic, 2)
                        second = self.card(lang, style, theirs, self.SPARSE, status='inactive',
                                           created='2026-10-05').replace(theirs[name], generic, 2)
                        report, baseline = self.audit_both({'notes/kart/a.md': first, 'notes/kart/b.md': second})
                        self.assert_unchanged(report, baseline, 'status_contradiction')
                        self.assertTrue(self.quieted_by_values_alone())

    def test_notes_without_three_template_slots_report_as_without_the_rule(self):
        prose = ('Konteyner orkestrasyonu katmaninda servis kesfi, saglik yoklamasi, gunluk dondurme politikasi '
                 've olcekleme esikleri belgelendi. Yuk dengeleyici ayarlari ve sertifika yenileme takvimi eklendi.')
        shapes = {
            'plain': prose,
            'h1': '# Mimari Notu\n\n' + prose,
            'two_headings': '# Mimari Notu\n\n## Ozet\n\n' + prose,
            'heading_and_field': '# Mimari Notu\n\nDurum: tamamlandı\n\n' + prose,
            'two_fields': 'Sonuç: kabul edildi\nKaynak: toplanti\n\n' + prose,
            'colons_in_prose': 'Saat 10:30 toplantisinda https://ornek.example adresi konusuldu.\n\n' + prose,
        }
        for shape, body in shapes.items():
            with self.subTest(shape=shape):
                files = {'notes/prose/a.md': f"---\ntitle: Mimari\ncreated: 2026-10-01\n---\n{body}\n",
                         'notes/prose/b.md': f"---\ntitle: Mimari\ncreated: 2026-10-05\n---\n{body}\n"}
                report, baseline = self.audit_both(files)
                self.assert_unchanged(report, baseline, 'near_duplicate')
                meta, text = audit_module.parse_frontmatter_and_body(files['notes/prose/a.md'])
                self.assertIsNone(audit_module._extract_template_structure(text, 'Mimari', set()))

    def test_equal_findings_keep_one_order_and_selection_across_runs(self):
        # One note shares five words with each half of the others, so every pair overlaps by 5/8 and
        # only the order decides which 20 findings the limit shows.
        tmp = tempfile.TemporaryDirectory(prefix='v3-audit-order-')
        self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name).resolve()
        (vault / 'knowledge').mkdir()
        halves = 'elma armut kiraz vişne ceviz', 'deniz kumsal dalga martı yelken'
        for i in range(24):
            words = ' '.join(halves) if i == 0 else f'{halves[i % 2]} tek{i}a tek{i}b'
            (vault / 'knowledge' / f'n{i:02}.md').write_text(
                f'---\ntitle: ad{i}x\ncreated: 2026-01-01\n---\n{words}\n', encoding='utf-8')
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_audit as a; '
                'print(json.dumps([(f["older_note"], f["newer_note"]) for f in a.audit_memory(sys.argv[2])["findings"]]))')
        runs = []
        for seed in ('1', '2', '3'):
            result = subprocess.run([sys.executable, '-c', code, _TEMPLATE_SCRIPTS, str(vault)], capture_output=True,
                                    env={**inherited_env(), 'PYTHONHASHSEED': seed, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
            runs.append(json.loads(result.stdout))
        self.assertEqual(len(runs[0]), 20)
        self.assertEqual(runs[0], sorted(runs[0]))
        self.assertEqual(runs[1:], [runs[0]] * 2)

    def test_limit_keeps_a_copy_before_notes_contained_in_a_larger_one(self):
        # Six short notes sit inside one large note and two notes are near copies: every pair has
        # overlap 1.0, only jaccard tells them apart, and the copies come last by path.
        tmp = tempfile.TemporaryDirectory(prefix='v3-audit-copy-')
        self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name).resolve()
        (vault / 'knowledge').mkdir()
        blocks = [[f'k{b}{i}x' for i in range(10)] for b in range(4)]
        copy = [f'z{i}y' for i in range(30)]
        notes = {'a-buyuk': sum(blocks, []), 'z-kopya1': copy, 'z-kopya2': copy + ['z30y', 'z31y']}
        for i, (one, two) in enumerate(itertools.combinations(blocks, 2)):
            notes[f'b-kucuk{i}'] = one + two
        for name, words in notes.items():
            (vault / 'knowledge' / f'{name}.md').write_text(
                f'---\ntitle: {words[0]}\ncreated: 2026-01-01\n---\n{" ".join(words)}\n', encoding='utf-8')
        every = audit_module.audit_memory(vault)['findings']
        self.assertEqual([f['overlap'] for f in every], [1.0] * 7)
        kept = audit_module.audit_memory(vault, limit=5)['findings']
        self.assertEqual((kept[0]['older_note'], kept[0]['newer_note']),
                         ('knowledge/z-kopya1.md', 'knowledge/z-kopya2.md'))


class SharedWordCountTest(unittest.TestCase):
    """The audit counts shared words for a block of notes at once: it must count what a walk over all pairs counts."""

    @staticmethod
    def notes(count, words, seed):
        chooser = random.Random(seed)
        notes = []
        for i in range(count):
            text = ' '.join(f'soz{chooser.randrange(words)}q' for _ in range(chooser.randrange(0, 40)))
            if notes and i % 9 == 0:
                text = notes[-1][1] + ' ek'
            notes.append((f'notes/{i:04d}.md', text))
        return [audit_module._candidate(Path(name), name, {'title': f'Not {i}', 'created': f'2026-01-{1 + i % 28:02d}'}, text)
                for i, (name, text) in enumerate(notes)]

    def report(self, notes, **options):
        with tempfile.TemporaryDirectory(prefix='v3-audit-pairs-') as folder, \
                mock.patch.object(audit_module, 'scan_audit_candidates', return_value=notes):
            return audit_module.audit_memory(folder, limit=10 ** 6, **options)

    def test_every_pair_is_counted_as_a_walk_over_all_pairs_counts_it(self):
        for block, (seed, threshold, min_shared) in itertools.product(
                (1, 7, 4096), ((1, .6, 5), (2, 0.0, 1), (3, 1.0, 3), (4, .35, 2), (5, .6, 60))):
            with self.subTest(block=block, seed=seed), mock.patch.object(audit_module, '_BLOCK', block):
                notes = self.notes(60, 70, seed)
                report = self.report(notes, threshold=threshold, min_shared=min_shared)
                shared = [(a, b) for a, b in itertools.combinations(notes, 2)
                          if len(a['tokens'] & b['tokens']) >= min_shared]
                answers = [audit_module._evaluate_pair(a, b, threshold, min_shared) for a, b in shared]
                expected = {(f['older_note'], f['newer_note'], f['type'], f['overlap'])
                            for f in answers if isinstance(f, dict)}
                self.assertEqual(report['pairs_compared'], len(shared))
                self.assertEqual({(f['older_note'], f['newer_note'], f['type'], f['overlap'])
                                  for f in report['findings']}, expected)
                self.assertEqual(len(report['findings']), len(expected))

    def test_a_pair_without_supersedes_builds_no_path(self):
        older, newer = (audit_module._candidate(Path(name), name, {'title': 'Fırın', 'created': day}, 'kil sır fırın ısı raf sepet')
                        for name, day in (('a.md', '2026-01-01'), ('b.md', '2026-01-02')))
        with mock.patch.object(audit_module, 'Path', side_effect=AssertionError('a path for nothing')):
            self.assertEqual(audit_module._evaluate_pair(older, newer, .6, 5)['type'], 'near_duplicate')
        newer['supersedes'] = ['a']
        self.assertIsNone(audit_module._evaluate_pair(older, newer, .6, 5))

    def test_pairs_that_only_share_common_words_take_no_memory(self):
        common = ' '.join(f'ortak{k}q' for k in range(6))
        notes = [audit_module._candidate(Path(f'n{i}.md'), f'n{i}.md', {'title': f'Not {i}'},
                                         common + ''.join(f' ozel{i}x{k}q' for k in range(12))) for i in range(500)]
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        report = self.report(notes)
        self.assertEqual((report['pairs_compared'], report['findings']), (500 * 499 // 2, []))
        self.assertLess(tracemalloc.get_traced_memory()[1], 6_000_000)


if __name__ == '__main__':
    unittest.main()
